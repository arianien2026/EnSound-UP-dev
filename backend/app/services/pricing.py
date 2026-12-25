import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


PRODUCT_CODE = "ensound_up_web_full_access"


@dataclass(frozen=True)
class Price:
    amount: int
    currency: str
    pricing_code: str


REGULAR_PRICE = Price(199, "TWD", "regular")
PROMO_PRICE = Price(99, "TWD", "launch_promo")
FIRST10_PRICE = Price(88, "TWD", "launch_promo")
FIRST10_LIMIT = 10
# Dedicated transaction advisory lock, shared by allocation and checkout.
FIRST10_LOCK = 875223061088


def _parse_aware_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        return None
    return timestamp.astimezone(timezone.utc)


def get_price(now: datetime | None = None) -> Price:
    """Price a new order from backend time and a valid seven-day launch window."""
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Pricing time must be timezone-aware")

    start = _parse_aware_timestamp(os.environ.get("LAUNCH_PROMO_START_AT"))
    end = _parse_aware_timestamp(os.environ.get("LAUNCH_PROMO_END_AT"))
    if start is None or end is None or end - start != timedelta(days=7):
        return REGULAR_PRICE
    return PROMO_PRICE if start <= now.astimezone(timezone.utc) < end else REGULAR_PRICE


def first10_enabled() -> bool:
    return os.environ.get("LAUNCH_FIRST10_ENABLED") == "1"


def lock_first10(session) -> datetime:
    """Serialize pricing reservations against checkout issuance across processes."""
    from sqlalchemy import text
    if session.get_bind().dialect.name != "postgresql":
        raise ValueError("Limited launch promotion requires PostgreSQL")
    if session.execute(text("SHOW transaction_isolation")).scalar_one() != "read committed":
        raise ValueError("Limited launch promotion requires READ COMMITTED")
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": FIRST10_LOCK})
    return session.execute(text("SELECT clock_timestamp()")).scalar_one()


def first10_remaining(session, environment: str, now: datetime) -> int:
    from sqlalchemy import and_, func, or_, select
    from app.models import Order
    # A signed checkout form may be paid after local expiry. Never recycle a
    # slot once a form has been issued without authoritative cancellation.
    used = session.scalar(select(func.count()).select_from(Order).where(
        Order.product_code == PRODUCT_CODE,
        Order.payment_environment == environment,
        Order.currency == "TWD", Order.amount == FIRST10_PRICE.amount,
        Order.pricing_code == FIRST10_PRICE.pricing_code,
        or_(Order.checkout_started_at.is_not(None),
            Order.status.in_(("paid", "refund_pending", "refunded")),
            and_(Order.status == "pending", Order.expires_at > now)),
    ))
    return max(0, FIRST10_LIMIT - used)


def get_order_price(session, environment: str, now: datetime) -> tuple[Price, datetime]:
    price = get_price(now)
    if price != PROMO_PRICE or not first10_enabled():
        return price, now
    now = lock_first10(session)
    price = get_price(now)  # Waiting for the lock may cross the campaign end.
    if price == PROMO_PRICE and first10_remaining(session, environment, now):
        price = FIRST10_PRICE
    return price, now


def public_price_quote(session, environment: str, now: datetime) -> dict:
    price = get_price(now)
    remaining = None
    if price == PROMO_PRICE and first10_enabled():
        from sqlalchemy import text
        if session.get_bind().dialect.name != "postgresql":
            raise ValueError("Limited launch promotion requires PostgreSQL")
        now = session.execute(text("SELECT clock_timestamp()")).scalar_one()
        price = get_price(now)
        if price == PROMO_PRICE:
            remaining = first10_remaining(session, environment, now)
            if remaining:
                price = FIRST10_PRICE
    end = _parse_aware_timestamp(os.environ.get("LAUNCH_PROMO_END_AT"))
    return {"amount": price.amount, "currency": price.currency,
            "first10_remaining": remaining,
            "ends_at": end.isoformat() if price != REGULAR_PRICE else None}

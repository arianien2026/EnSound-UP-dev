from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Header, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.database import get_session_factory
from app.dev_e2e import require_scoped_order
from app.models import Order
from app.services.controlled_buyer import authorize_purchase, require_purchase_scope
from app.services.ecpay_stage import (
    PRODUCTION_ENVIRONMENT,
    STAGE_ENVIRONMENT,
    checkout_enabled,
    checkout_fields,
    get_payment_config,
    merchant_trade_no,
)
from app.services.email_verification import is_payment_eligible
from app.services.pricing import FIRST10_PRICE, lock_first10


router = APIRouter()


class CheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CheckoutResponse(BaseModel):
    checkout_url: str
    fields: dict[str, str]


@router.post("/orders/{order_id}/checkout", response_model=CheckoutResponse)
def create_stage_checkout(
    order_id: UUID, request: CheckoutRequest | None = Body(default=None),
    authorization: Annotated[str | None, Header()] = None
) -> CheckoutResponse:
    # An optional empty body allows callers to send just the order ID while
    # rejecting attempted price, product, credential, or URL overrides.
    try:
        config = get_payment_config()
        if not checkout_enabled(config.environment):
            raise HTTPException(status_code=503, detail="Checkout unavailable")
        authorized_email = authorize_purchase(config.environment, authorization)
    except ValueError:
        raise HTTPException(status_code=503, detail="Checkout unavailable") from None

    try:
        with get_session_factory()() as session:
            try:
                order = session.execute(
                    select(Order).where(Order.id == order_id).with_for_update()
                ).scalar_one_or_none()
                now = datetime.now(timezone.utc)
                if order is not None and order.amount == FIRST10_PRICE.amount and order.pricing_code == FIRST10_PRICE.pricing_code:
                    now = lock_first10(session)
                if (not is_payment_eligible(order, now)
                        or (order.payment_environment or STAGE_ENVIRONMENT) != config.environment
                        or order.checkout_merchant_id not in (None, config.merchant_id)):
                    raise HTTPException(status_code=409, detail="Order is not eligible for checkout")
                if config.environment == PRODUCTION_ENVIRONMENT:
                    require_purchase_scope(authorized_email, order.entitlement_email, order.purchase_key)
                require_scoped_order(order.entitlement_email, order.purchase_key)
                # A returned form may already have reached ECPay, even after a timeout.
                # Never issue another form for an existing attempt. Preserve callback identity.
                if order.checkout_started_at is not None or order.provider_order_id is not None:
                    raise HTTPException(status_code=409, detail="Payment already initiated; check original order")
                trade_no = merchant_trade_no(order)
                if order.checkout_started_at is None:
                    order.checkout_started_at = now
                    order.checkout_merchant_id = config.merchant_id
                    order.payment_environment = config.environment
                    order.provider_order_id = trade_no
                started = order.checkout_started_at
                if started.tzinfo is None:  # SQLite fixtures strip timezone offsets.
                    started = started.replace(tzinfo=timezone.utc)
                fields = checkout_fields(order, trade_no, started, config)
                session.commit()
            except SQLAlchemyError:
                session.rollback()
                raise
    except (SQLAlchemyError, RuntimeError, ValueError):
        raise HTTPException(status_code=503, detail="Checkout unavailable") from None
    return CheckoutResponse(checkout_url=config.checkout_url, fields=fields)


@router.post("/orders/{order_id}/stage-inquiry")
def stage_inquiry(order_id: UUID, x_ensound_e2e_key: Annotated[str | None, Header()] = None):
    """One operator-initiated inquiry, no automatic retry or state change."""
    import hmac
    from app.dev_e2e import configured_scope
    from app.services.ecpay_query import query_stage_order
    try:
        scope = configured_scope()
        config = get_payment_config()
        if (not scope or not scope.purchase_key or config.environment != STAGE_ENVIRONMENT
                or not hmac.compare_digest((x_ensound_e2e_key or "").encode(), scope.key.encode())):
            raise HTTPException(status_code=403, detail="Inquiry unavailable")
        with get_session_factory()() as session:
            order = session.get(Order, order_id)
            if order is None:
                raise HTTPException(status_code=404, detail="Inquiry unavailable")
            require_scoped_order(order.entitlement_email, order.purchase_key)
            result = query_stage_order(order, config, datetime.now(timezone.utc))
        # Provider observations never mutate the order or grant access.
        return {"result": result}
    except (SQLAlchemyError, RuntimeError, ValueError):
        raise HTTPException(status_code=503, detail="Inquiry unavailable") from None

import hmac
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import HTMLResponse, Response
from pydantic import AliasChoices, BaseModel, ConfigDict, EmailStr, Field, UUID4, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.database import get_session_factory
from app.dev_e2e import require_scoped_email
from app.dev_e2e import configured_scope, require_scoped_order
from app.services.email_claim import _count_request, _rate_key, get_rate_limit_key
from app.dev_frontend import payment_frontend_url
from html import escape
from app.models import Order
from app.services.controlled_buyer import authorize_purchase, require_purchase_scope
from app.services.email_delivery import (
    EmailDeliveryError,
    get_email_config,
    email_language,
    send_verification_email,
)
from app.services.email_verification import consume_verification_token, issue_verification_token
from app.services.ecpay_stage import (
    PRODUCTION_ENVIRONMENT, STAGE_ENVIRONMENT, checkout_enabled, get_payment_config, payment_environment,
)
from app.services.pricing import PRODUCT_CODE, get_order_price, public_price_quote


router = APIRouter()


class CreateOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    idempotency_key: UUID4 | None = None

    @field_validator("email", mode="before")
    @classmethod
    def trim_email(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class CreateOrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    order_id: UUID = Field(validation_alias=AliasChoices("order_id", "id"))
    entitlement_email: str
    product_code: str
    amount: int
    currency: str
    pricing_code: str
    status: str
    created_at: datetime
    expires_at: datetime


class VerifyEmailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]+$")


def _order_replay(session, request: CreateOrderRequest, environment: str) -> CreateOrderResponse | None:
    if request.idempotency_key is None:
        return None
    existing = session.scalar(select(Order).where(Order.purchase_key == request.idempotency_key))
    if existing is None:
        return None
    if (existing.entitlement_email != str(request.email)
            or (existing.payment_environment or STAGE_ENVIRONMENT) != environment):
        raise HTTPException(status_code=409, detail="Purchase attempt conflicts with existing order")
    return CreateOrderResponse.model_validate(existing)


@router.post("/orders", response_model=CreateOrderResponse, status_code=201)
def create_order(
    request: CreateOrderRequest, authorization: Annotated[str | None, Header()] = None,
    accept_language: Annotated[str | None, Header()] = None
) -> CreateOrderResponse:
    require_scoped_email(str(request.email))
    scope = configured_scope()
    if scope and scope.purchase_key is not None:
        request = request.model_copy(update={"idempotency_key": scope.purchase_key})
    try:
        environment = payment_environment()
        if not checkout_enabled(environment):
            raise HTTPException(status_code=503, detail="Checkout unavailable")
        if environment == PRODUCTION_ENVIRONMENT:
            authorized_email = authorize_purchase(environment, authorization)
            require_purchase_scope(authorized_email, str(request.email), request.idempotency_key)
            if request.idempotency_key is None:
                raise HTTPException(status_code=422, detail="Purchase attempt key required")
            get_payment_config()
        email_config = replace(get_email_config(), language=email_language(accept_language))
        with get_session_factory()() as session:
            replay = _order_replay(session, request, environment)
            if replay is not None:
                return replay
            created_at = datetime.now(timezone.utc)
            price, created_at = get_order_price(session, environment, created_at)
            order = Order(
                entitlement_email=str(request.email), product_code=PRODUCT_CODE,
                amount=price.amount, currency=price.currency, pricing_code=price.pricing_code,
                status="pending", created_at=created_at, expires_at=created_at + timedelta(hours=2),
                purchase_key=request.idempotency_key, payment_environment=environment,
            )
            token = issue_verification_token(order, created_at)
            session.add(order)
            try:
                # Acquire the unique key before spending the email allowance.
                session.flush()
            except IntegrityError:
                session.rollback()
                replay = _order_replay(session, request, environment)
                if replay is not None:
                    return replay
                raise
            scope = configured_scope()
            if scope and scope.buyer and not _count_request(session,
                _rate_key(get_rate_limit_key(), "buyer_order", scope.email), created_at, 3):
                raise HTTPException(status_code=429, detail="Try again later")
            response = CreateOrderResponse.model_validate(order)
            try:
                session.commit()
            except SQLAlchemyError:
                session.rollback()
                raise
    except EmailDeliveryError:
        raise HTTPException(status_code=503, detail="Verification email unavailable") from None
    except (SQLAlchemyError, RuntimeError, ValueError):
        raise HTTPException(status_code=503, detail="Order service unavailable") from None
    try:
        send_verification_email(response.entitlement_email, token, email_config)
    except EmailDeliveryError:
        # The outcome may be uncertain. Replay the same order without another send.
        raise HTTPException(status_code=503, detail="Verification email unavailable") from None
    return response


@router.get("/stage-test/status")
def stage_test_status(authorization: Annotated[str | None, Header()] = None) -> Response:
    """Read-only invitation preflight; never create an order or send a message."""
    from fastapi.responses import JSONResponse
    headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
    try:
        if payment_environment() != STAGE_ENVIRONMENT:
            raise HTTPException(status_code=404, detail="Not available")
        scope = configured_scope()
        if scope is None:
            # A supplied invitation must never silently fall back to unscoped testing.
            if authorization:
                raise HTTPException(status_code=403, detail="Development invitation no longer active")
            # Ordinary Development without a scoped window keeps its original behavior.
            return JSONResponse({"status": "unscoped"}, headers=headers)
        if (not scope.buyer or not scope.invite or scope.purchase_key is None
                or not hmac.compare_digest((authorization or "").encode(), ("Bearer " + scope.invite).encode())):
            raise HTTPException(status_code=403, detail="Development invitation required")
        with get_session_factory()() as session:
            order = session.scalar(select(Order).where(Order.purchase_key == scope.purchase_key))
            if order is not None and (order.entitlement_email != scope.email
                    or order.payment_environment != STAGE_ENVIRONMENT):
                raise HTTPException(status_code=409, detail="Development order unavailable")
            return JSONResponse({"status": "ready", "order_id": str(order.id) if order else None}, headers=headers)
    except (SQLAlchemyError, RuntimeError, ValueError):
        raise HTTPException(status_code=503, detail="Development invitation unavailable") from None


@router.get("/pricing")
def pricing_quote() -> Response:
    from fastapi.responses import JSONResponse
    try:
        environment = payment_environment()
        with get_session_factory()() as session:
            quote = public_price_quote(session, environment, datetime.now(timezone.utc))
        return JSONResponse(quote, headers={"Cache-Control": "no-store"})
    except (SQLAlchemyError, RuntimeError, ValueError):
        raise HTTPException(status_code=503, detail="Pricing unavailable") from None


@router.get("/orders/{order_id}/status")
def order_status(order_id: UUID) -> Response:
    from fastapi.responses import JSONResponse
    try:
        with get_session_factory()() as session:
            order = session.get(Order, order_id)
            if order is None:
                raise HTTPException(status_code=404, detail="Order unavailable")
            require_scoped_order(order.entitlement_email, order.purchase_key)
            now = datetime.now(timezone.utc)
            expiry = order.expires_at if order.expires_at.tzinfo else order.expires_at.replace(tzinfo=timezone.utc)
            status = "expired" if order.status == "pending" and expiry <= now else order.status
            return JSONResponse({"status": status, "email_verified": order.email_verified_at is not None,
                                 "amount": order.amount, "currency": order.currency,
                                 "checkout_issued": order.checkout_started_at is not None or order.provider_order_id is not None},
                                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    except (SQLAlchemyError, RuntimeError, ValueError):
        raise HTTPException(status_code=503, detail="Order status unavailable") from None


_VERIFY_PAGE = """<!doctype html><html lang="__LANG__"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>EnSound UP</title>
<link rel="stylesheet" href="/orders/verify-email.css"></head><body>
<main><h1>EnSound UP</h1><h2 id="result">__WAIT__</h2>
<p id="detail" class="verify-status info" role="status" aria-live="polite"></p>
__RETURN_LINK__</main><script src="/orders/verify-email.js" defer></script></body></html>"""

_VERIFY_STYLE = """body{font:16px/1.6 system-ui,sans-serif;background:#f4f5fb;color:#18284c;margin:0;padding:24px}
main{max-width:460px;margin:8vh auto;background:white;padding:28px;border-radius:20px;box-shadow:0 12px 32px #15244b15}
h1{font-size:22px;color:#6252e8}h2{font-size:24px}a{display:block;padding:14px;text-align:center;background:#6252e8;color:white;font-weight:700;border-radius:10px;text-decoration:none}
.verify-status{padding:14px;border-radius:12px;background:#e0f1ff;color:#154e78}.verify-status.success{background:#dcf4e5;color:#185b37}.verify-status.warning{background:#fff0c2;color:#734900}.verify-status.error{background:#ffe1e6;color:#8b2339}"""

_VERIFY_SCRIPT = """(async () => {
  const token = new URLSearchParams(location.hash.slice(1)).get('token');
  history.replaceState(null, '', location.pathname + location.search);
  const isEn = document.documentElement.lang === 'en';
  const heading = document.getElementById('result');
  const detail = document.getElementById('detail');
  const link = document.getElementById('return');
  const show = (zh, en, zhDetail, enDetail, tone) => {
    heading.textContent = isEn ? en : zh;
    detail.textContent = isEn ? enDetail : zhDetail;
    detail.className = 'verify-status ' + tone;
  };
  const invalid = () => show('驗證連結無效或已過期','Verification link is invalid or expired',
    '請回原購買頁確認驗證狀態。若尚未驗證，請聯絡客服。','Return to EnSound UP to check verification. Contact support if needed.', 'error');
  if (!token) { invalid(); return; }
  try {
    const response = await fetch('/orders/verify-email', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({token}), cache: 'no-store'
    });
    if (response.ok) {
      show('Email 驗證完成','Email verified','您的 Email 已確認，正在此視窗接續原訂單。','Your email is verified. Continuing your original order in this tab.', 'success');
      const data = await response.json();
      if (link && /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(data.order_id)) {
        const destination = new URL(link.href);
        destination.hash = new URLSearchParams({resume_order: data.order_id}).toString();
        link.href = destination.href;
        link.textContent = isEn ? 'Continue to payment' : '返回 EnSound UP 繼續付款';
        location.replace(destination.href);
      } else if (link) {
        link.textContent = isEn ? 'Continue to payment' : '返回 EnSound UP 繼續付款';
      }
    } else { invalid(); }
  } catch (_) {
    show('目前無法完成驗證','Verification unavailable','請回原購買頁確認狀態。','Return to EnSound UP to check status.', 'warning');
  }
})();"""

_PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
}


@router.get("/orders/verify-email", response_class=HTMLResponse)
def verification_page(lang: str = "zh-Hant") -> HTMLResponse:
    try:
        destination = payment_frontend_url()
    except ValueError:
        destination = None
    english = lang == "en"
    label = "Return to EnSound UP" if english else "返回 EnSound UP"
    link = (f'<p><a id="return" href="{escape(destination, quote=True)}">{label}</a></p>'
            if destination else "")
    page = _VERIFY_PAGE.replace("__LANG__", "en" if english else "zh-Hant").replace(
        "__WAIT__", "Verifying your email…" if english else "正在驗證 Email…").replace("__RETURN_LINK__", link)
    return HTMLResponse(page, headers=_PAGE_HEADERS)


@router.get("/orders/verify-email.css")
def verification_style() -> Response:
    return Response(_VERIFY_STYLE, media_type="text/css", headers=_PAGE_HEADERS)


@router.get("/orders/verify-email.js")
def verification_script() -> Response:
    return Response(_VERIFY_SCRIPT, media_type="application/javascript", headers=_PAGE_HEADERS)


@router.post("/orders/verify-email")
def verify_email(request: VerifyEmailRequest) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    try:
        with get_session_factory()() as session:
            try:
                order_id = consume_verification_token(session, request.token, now)
                if order_id is None:
                    raise HTTPException(status_code=400, detail="Invalid or expired verification link")
                session.commit()
            except SQLAlchemyError:
                session.rollback()
                raise
    except (SQLAlchemyError, RuntimeError, ValueError):
        raise HTTPException(status_code=503, detail="Verification unavailable") from None
    return {"status": "email_verified", "order_id": str(order_id)}

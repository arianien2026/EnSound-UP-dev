"""Opt-in, short-lived operator gate for one synthetic Development mailbox.

Does not enable database writes. Deployment/configuration require separate approval.
Never place the operator key in a learner build, URL, email, or log.
"""
import hmac
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.engine import make_url
from email_validator import validate_email

from app.database import get_database_url
from app.services.ecpay_stage import get_stage_config
from app.dev_frontend import dev_frontend_url


DEV_HOST = "ep-sparkling-smoke-b80uupgp.c-14.us-east-1.aws.neon.tech"
DEV_CALLBACK = "https://ensound-up-dev.onrender.com/payments/ecpay/return"


@dataclass(frozen=True, repr=False)
class DevE2EScope:
    email: str
    run_id: str
    key: str
    expires_at: datetime
    buyer: bool = False
    invite: str = ""
    purchase_key: UUID | None = None


def configured_scope() -> DevE2EScope | None:
    flag = os.environ.get("ENSOUND_DEV_E2E_ENABLED", "0")
    if flag == "0":
        return None
    if flag != "1":
        raise ValueError("Development E2E scope unavailable")
    try:
        run_id = os.environ["ENSOUND_DEV_E2E_RUN_ID"]
        email = os.environ["ENSOUND_DEV_E2E_EMAIL"]
        key = os.environ["ENSOUND_DEV_E2E_KEY"]
        expiry = datetime.fromisoformat(os.environ["ENSOUND_DEV_E2E_EXPIRES_AT"])
        now = datetime.now(timezone.utc)
        url = make_url(get_database_url())
        stage = get_stage_config()
        # A fixed test mailbox cannot contain a per-run alias. Keep its exact
        # opt-in when moving from Resend's sandbox to an approved domain sender.
        # Provider domain verification is a separate release prerequisite;
        # this setting is an exact sender pin, not proof of DNS ownership.
        resend_owner = os.environ.get("ENSOUND_DEV_E2E_RESEND_OWNER_EMAIL", "")
        approved_sender = os.environ.get("ENSOUND_DEV_E2E_APPROVED_FROM_EMAIL", "")
        sender = os.environ.get("GMAIL_FROM_EMAIL" if os.environ.get("EMAIL_TRANSPORT", "resend") == "gmail_api" else "RESEND_FROM_EMAIL", "")
        if approved_sender:
            validate_email(approved_sender, check_deliverability=False)
            domain = approved_sender.rsplit("@", 1)[1].lower()
            if (approved_sender != approved_sender.strip() or sender != approved_sender
                    or not resend_owner or email != resend_owner
                    or domain == "resend.dev" or domain.endswith(".resend.dev")):
                raise ValueError()
        if os.environ.get("EMAIL_TRANSPORT", "resend") == "gmail_api" and (not approved_sender or not resend_owner):
            raise ValueError()
        owner_scope = bool(resend_owner) and email == resend_owner and (
            bool(approved_sender) or sender == "onboarding@resend.dev")
        if resend_owner and not owner_scope:
            raise ValueError()
        buyer_flag = os.environ.get("ENSOUND_DEV_E2E_BUYER_ENABLED", "0")
        if buyer_flag not in {"0", "1"} or (buyer_flag == "1" and not dev_frontend_url()):
            raise ValueError()
        invite = os.environ.get("ENSOUND_DEV_E2E_BUYER_INVITE", "")
        purchase_key_raw = os.environ.get("ENSOUND_DEV_E2E_BUYER_PURCHASE_KEY", "")
        purchase_key = UUID(purchase_key_raw) if purchase_key_raw else None
        if invite or purchase_key:
            if (buyer_flag != "1" or not owner_scope or not re.fullmatch(r"[0-9a-f]{64}", invite)
                    or invite == key or purchase_key is None or purchase_key.version != 4):
                raise ValueError()
        if (not re.fullmatch(r"E2E-[a-zA-Z0-9]{12,32}", run_id)
                or email != email.strip() or email.count("@") != 1 or len(email) > 254
                or not (run_id.lower() in email.split("@")[0].lower() or owner_scope)
                or not re.fullmatch(r"[a-zA-Z0-9_-]{32,256}", key)
                or expiry.tzinfo is None or not now < expiry <= now + timedelta(hours=24)
                or os.environ.get("ENSOUND_DEV_DATABASE_HOST") != DEV_HOST
                or os.environ.get("ENSOUND_DEV_DATABASE_NAME") != "neondb"
                or url.host != DEV_HOST or url.database != "neondb"
                or (url.port or 5432) != 5432 or url.query.get("sslmode") != "verify-full"
                or "options" in url.query
                or stage.merchant_id not in {"3002607", "2000132"}
                or stage.return_url != DEV_CALLBACK):
            raise ValueError()
    except Exception:
        raise ValueError("Development E2E scope unavailable") from None
    return DevE2EScope(email, run_id, key, expiry, buyer_flag == "1", invite, purchase_key)


def require_scoped_email(email: str) -> None:
    scope = configured_scope()
    if scope and email != scope.email:
        raise HTTPException(status_code=403, detail="Outside Development E2E scope")


def require_scoped_order(email: str, purchase_key: UUID | None) -> None:
    require_scoped_email(email)
    scope = configured_scope()
    if scope and scope.purchase_key is not None and scope.purchase_key != purchase_key:
        raise HTTPException(status_code=403, detail="Outside Development E2E order scope")


async def development_e2e_gate(request: Request, call_next):
    try:
        scope = configured_scope()
    except ValueError:
        # Health remains readable; every business route fails closed after expiry.
        if request.method == "GET" and request.url.path in {"/health", "/health/db"}:
            return await call_next(request)
        return JSONResponse({"detail": "Development E2E scope unavailable"}, status_code=503)
    if scope and request.method not in {"GET", "HEAD", "OPTIONS"}:
        if request.method == "POST" and request.url.path == "/payments/ecpay/return":
            # Provider cannot send the operator header. Existing MAC verification
            # plus the order-email scope check in the callback remain mandatory.
            return await call_next(request)
        supplied = request.headers.get("X-EnSound-E2E-Key", "")
        operator = hmac.compare_digest(supplied.encode(), scope.key.encode())
        buyer_paths = {"/orders", "/orders/verify-email", "/access/email-links",
                       "/access/email-links/redeem", "/access/devices"}
        release_proof = bool(scope.invite) and (request.url.path == "/access/device-release/email-links/redeem"
            or bool(re.fullmatch(r"/access/device-release/devices/[0-9a-fA-F-]{36}", request.url.path)))
        if scope.invite:
            buyer_paths.update({"/access/device-release/email-links", "/access/device-profile", "/access/renew"})
        checkout = bool(re.fullmatch(r"/orders/[0-9a-fA-F-]{36}/checkout", request.url.path))
        frontend = dev_frontend_url()
        from urllib.parse import urlsplit
        front_origin = (f"{urlsplit(frontend).scheme}://{urlsplit(frontend).netloc}" if frontend else "")
        proof_path = release_proof or request.url.path in {"/orders/verify-email", "/access/email-links/redeem"}
        allowed_origins = {front_origin} | ({"https://ensound-up-dev.onrender.com"} if proof_path else set())
        buyer = (scope.buyer and request.method == "POST" and
                 (request.url.path in buyer_paths or checkout or release_proof) and
                 request.headers.get("Origin", "") in allowed_origins)
        # The account-owner exception must not become a public mail trigger.
        # Allow an independent, short-lived buyer invitation only on mail initiation.
        # All email proofs retain their original validations.
        owner_mail_request = (bool(os.environ.get("ENSOUND_DEV_E2E_RESEND_OWNER_EMAIL"))
                              and request.url.path in {"/orders", "/access/email-links", "/access/device-release/email-links"})
        direct_invite = (buyer and bool(scope.invite) and hmac.compare_digest(
            request.headers.get("Authorization", "").encode(), ("Bearer " + scope.invite).encode()))
        if owner_mail_request and not (operator or direct_invite):
            return JSONResponse({"detail": "Development E2E operator required"}, status_code=403)
        if not operator and not buyer:
            return JSONResponse({"detail": "Development E2E operator required"}, status_code=403)
        if request.url.path in {"/orders", "/access/email-links", "/access/device-release/email-links"}:
            try:
                body = await request.json()
                if not isinstance(body, dict) or body.get("email", "").strip() != scope.email:
                    raise ValueError()
            except Exception:
                return JSONResponse({"detail": "Outside Development E2E scope"}, status_code=403)
    return await call_next(request)

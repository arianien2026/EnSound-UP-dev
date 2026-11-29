"""Production purchase authorization for a single durable controlled order."""
import hmac
import os
import re
from datetime import datetime, timedelta, timezone
from uuid import UUID

from email_validator import EmailNotValidError, validate_email
from fastapi import HTTPException

from app.services.ecpay_stage import PRODUCTION_ENVIRONMENT

# Reserve one purchase key for the whole controlled acceptance run. Replacing
# credentials, changing the expiry, or restarting cannot allocate a new slot.
CONTROLLED_PURCHASE_KEY = UUID("4bd96fa6-f1e5-48a9-a585-b4a289c71045")


def authorize_purchase(environment: str, authorization: str | None) -> str | None:
    if environment != PRODUCTION_ENVIRONMENT:
        return None
    mode = os.environ.get("ENSOUND_PRODUCTION_CONTROLLED_BUYER_ENABLED")
    if mode == "0":
        return None
    key = os.environ.get("ENSOUND_PRODUCTION_CONTROLLED_BUYER_KEY", "")
    email = os.environ.get("ENSOUND_PRODUCTION_CONTROLLED_BUYER_EMAIL", "")
    try:
        expires = datetime.fromisoformat(os.environ.get("ENSOUND_PRODUCTION_CONTROLLED_BUYER_EXPIRES_AT", ""))
        normalized = validate_email(email, check_deliverability=False).normalized
        now = datetime.now(timezone.utc)
        valid = (mode == "1" and email == normalized and expires.utcoffset() is not None
                 and now < expires <= now + timedelta(minutes=30)
                 and re.fullmatch(r"[0-9a-f]{64}", key) is not None)
    except (ValueError, OverflowError, EmailNotValidError):
        valid = False
    if not valid:
        raise HTTPException(status_code=503, detail="Checkout unavailable")
    if (not authorization or not authorization.isascii()
            or not hmac.compare_digest(authorization, f"Bearer {key}")):
        raise HTTPException(status_code=403, detail="Purchase not authorized")
    return email


def require_purchase_scope(
    authorized_email: str | None, email: str, purchase_key: UUID | None
) -> None:
    if authorized_email is None:
        allowed = purchase_key != CONTROLLED_PURCHASE_KEY
    else:
        allowed = email == authorized_email and purchase_key == CONTROLLED_PURCHASE_KEY
    if not allowed:
        raise HTTPException(status_code=403, detail="Purchase not authorized")

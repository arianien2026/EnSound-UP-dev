"""Opt-in Stage-only transaction exception for one existing device replacement."""
import hashlib
import json
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url

from app.database import get_database_url
from app.dev_e2e import DEV_HOST, DEV_CALLBACK
from app.models import AuthorizedDevice, EmailClaimSession, EmailClaimToken, Entitlement, Order
from app.services.ecpay_stage import get_stage_config, payment_environment

ENV = "ENSOUND_DEV_DEVICE_WINDOW"


def _scope():
    raw = os.environ.get(ENV, "")
    if not raw:
        return None
    try:
        cfg = json.loads(raw)
        if set(cfg) != {"entitlement", "device", "start", "expires"}:
            raise ValueError()
        start, expires = (datetime.fromisoformat(cfg[k]) for k in ("start", "expires"))
        now = datetime.now(timezone.utc)
        url = make_url(get_database_url())
        if (os.environ.get("RENDER_SERVICE_ID") != "srv-db33dsm7bikc73bhukug"
                or os.environ.get("ENSOUND_DEV_DATABASE_HOST") != DEV_HOST
                or url.host != DEV_HOST or url.database != "neondb" or (url.port or 5432) != 5432
                or os.environ.get("ENSOUND_DEV_DATABASE_NAME") != "neondb"
                or url.query.get("sslmode") != "verify-full" or "options" in url.query
                or payment_environment() != "ecpay_stage"
                or get_stage_config().merchant_id not in {"3002607", "2000132"}
                or get_stage_config().return_url != DEV_CALLBACK
                or not start <= now < expires or expires - start > timedelta(hours=2)):
            raise ValueError()
        return UUID(cfg["entitlement"]), UUID(cfg["device"]), start
    except Exception:
        raise ValueError("Development device window unavailable") from None


def _deny():
    raise ValueError("Development device window unavailable")


def _proof(session, model, field, credential, entitlement_id, purpose, start):
    digest = hashlib.sha256(credential.encode("ascii")).hexdigest()
    kind = model.purpose if model is EmailClaimToken else model.scope
    proof = session.scalar(select(model).where(
        field == digest, model.entitlement_id == entitlement_id,
        kind == purpose, model.created_at >= start,
        model.consumed_at.is_(None), model.expires_at > datetime.now(timezone.utc),
    ))
    if proof is None:
        _deny()


@contextmanager
def device_transaction(factory, action, *, email=None, credential=None, device_id=None):
    scope = _scope()
    with factory.begin() as session:
        if scope is None:
            yield session
            return
        entitlement_id, target_id, start = scope
        # The exception is transaction-local; the startup/default guard stays on.
        session.execute(text("SET TRANSACTION READ WRITE"))
        if session.scalar(text("SHOW default_transaction_read_only")) != "on":
            _deny()
        # Serialize all six mutation paths, including competing issuance attempts.
        session.execute(text("SELECT pg_advisory_xact_lock(872601337)"))
        if _scope() != scope:
            _deny()
        entitlement = session.get(Entitlement, entitlement_id)
        target = session.scalar(select(AuthorizedDevice).where(
            AuthorizedDevice.entitlement_id == entitlement_id,
            AuthorizedDevice.device_id == target_id,
        ))
        if entitlement is None or target is None or entitlement.status != "active":
            _deny()
        order = session.get(Order, entitlement.source_order_id)
        if (order is None or order.status != "paid" or order.payment_environment != "ecpay_stage"
                or order.email_verified_at is None or order.entitlement_email != entitlement.entitlement_email):
            _deny()
        occupied = session.scalar(select(func.count()).select_from(AuthorizedDevice).where(
            AuthorizedDevice.entitlement_id == entitlement_id, AuthorizedDevice.revoked_at.is_(None)))
        release = action.startswith("release_")
        if release:
            if target.revoked_at is not None or occupied != 3:
                _deny()
        elif target.revoked_at is None or target.revoked_at < start or occupied != 2:
            _deny()
        purpose = "device_release" if release else "device_claim"
        if action.endswith("_request"):
            if email != entitlement.entitlement_email:
                _deny()
            # The original issuer chooses the newest eligible entitlement.
            # Deny if any other active entitlement shares this mailbox.
            if session.scalar(select(func.count()).select_from(Entitlement).where(
                Entitlement.entitlement_email == email, Entitlement.status == "active")) != 1:
                _deny()
            if session.scalar(select(func.count()).select_from(EmailClaimToken).where(
                EmailClaimToken.entitlement_id == entitlement_id,
                EmailClaimToken.purpose == purpose, EmailClaimToken.created_at >= start)):
                _deny()
        elif action.endswith("_redeem"):
            _proof(session, EmailClaimToken, EmailClaimToken.token_hash, credential,
                   entitlement_id, purpose, start)
        elif action in {"release_list", "release_device", "claim_device"}:
            _proof(session, EmailClaimSession, EmailClaimSession.session_hash, credential,
                   entitlement_id, purpose, start)
            if action == "release_device" and device_id != target_id:
                _deny()
            if action == "claim_device" and session.scalar(select(AuthorizedDevice.id).where(
                AuthorizedDevice.entitlement_id == entitlement_id, AuthorizedDevice.device_id == device_id)):
                _deny()
        else:
            _deny()
        yield session
        if _scope() != scope:
            _deny()

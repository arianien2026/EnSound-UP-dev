"""Explicit Stage-only, bounded metadata update window. No payment or slot writes."""
import hashlib
import json
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.engine import make_url

from app.database import get_database_url
from app.dev_e2e import DEV_HOST, DEV_CALLBACK
from app.models import AuthorizedDevice
from app.services.ecpay_stage import get_stage_config, payment_environment

ENV = "ENSOUND_DEV_PROFILE_WINDOW"


def _scope():
    raw = os.environ.get(ENV, "")
    if not raw:
        return None
    try:
        cfg = json.loads(raw)
        if set(cfg) != {"entitlement", "devices", "start", "expires"}:
            raise ValueError()
        start, expires = (datetime.fromisoformat(cfg[k]) for k in ("start", "expires"))
        now = datetime.now(timezone.utc)
        url = make_url(get_database_url())
        devices = frozenset(UUID(x) for x in cfg["devices"])
        if (not isinstance(cfg["devices"], list) or not 1 <= len(devices) <= 3
                or len(devices) != len(cfg["devices"])
                or os.environ.get("RENDER_SERVICE_ID") != "srv-db33dsm7bikc73bhukug"
                or os.environ.get("ENSOUND_DEV_DATABASE_HOST") != DEV_HOST
                or os.environ.get("ENSOUND_DEV_DATABASE_NAME") != "neondb"
                or url.host != DEV_HOST or url.database != "neondb" or (url.port or 5432) != 5432
                or url.query.get("sslmode") != "verify-full" or "options" in url.query
                or payment_environment() != "ecpay_stage"
                or get_stage_config().merchant_id not in {"3002607", "2000132"}
                or get_stage_config().return_url != DEV_CALLBACK
                or not start <= now < expires or expires - start > timedelta(hours=2)):
            raise ValueError()
        return UUID(cfg["entitlement"]), devices, start, expires
    except Exception:
        raise ValueError("Development metadata window unavailable") from None


@contextmanager
def profile_transaction(factory, device_id, credential):
    scope = _scope()
    with factory.begin() as session:
        if scope is None:
            yield session
            return
        entitlement_id, devices, _, _ = scope
        if device_id not in devices:
            raise ValueError("Development metadata window unavailable")
        # Retain read-only default; only this authenticated metadata transaction
        # can write, only when explicitly enabled for the specified Stage ID.
        session.execute(text("SET TRANSACTION READ WRITE"))
        if session.scalar(text("SHOW default_transaction_read_only")) != "on":
            raise ValueError("Development metadata window unavailable")
        if _scope() != scope:
            raise ValueError("Development metadata window unavailable")
        if not session.scalar(select(AuthorizedDevice.id).where(
            AuthorizedDevice.device_id == device_id,
            AuthorizedDevice.entitlement_id == entitlement_id,
            AuthorizedDevice.credential_hash == hashlib.sha256(credential.encode("ascii")).hexdigest(),
            AuthorizedDevice.revoked_at.is_(None),
        )):
            raise ValueError("Development metadata window unavailable")
        yield session
        if _scope() != scope:
            raise ValueError("Development metadata window unavailable")

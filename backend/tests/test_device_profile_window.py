import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from app.dev_profile_window import ENV, _scope
from app.dev_e2e import DEV_HOST, DEV_CALLBACK


def test_metadata_window_only_exact_stage_and_bounded_scope():
    now = datetime.now(timezone.utc)
    entitlement, device = uuid4(), uuid4()
    cfg = {"entitlement":str(entitlement), "devices":[str(device)],
           "start":(now-timedelta(minutes=1)).isoformat(), "expires":(now+timedelta(minutes=30)).isoformat()}
    env = {ENV:json.dumps(cfg), "RENDER_SERVICE_ID":"srv-db33dsm7bikc73bhukug",
           "ENSOUND_DEV_DATABASE_HOST":DEV_HOST, "ENSOUND_DEV_DATABASE_NAME":"neondb"}
    with patch.dict(os.environ,env,clear=True), patch("app.dev_profile_window.get_database_url",
            return_value=f"postgresql+psycopg://synthetic:only@{DEV_HOST}/neondb?sslmode=verify-full"), patch(
            "app.dev_profile_window.payment_environment",return_value="ecpay_stage"), patch(
            "app.dev_profile_window.get_stage_config",return_value=SimpleNamespace(merchant_id="3002607",return_url=DEV_CALLBACK)):
        assert _scope()[:2] == (entitlement,frozenset({device}))
        for key,value in [("RENDER_SERVICE_ID","wrong"),("ENSOUND_DEV_DATABASE_NAME","wrong"),
                          (ENV,json.dumps({**cfg,"expires":(now+timedelta(hours=3)).isoformat()})),
                          (ENV,json.dumps({**cfg,"devices":[str(device),str(device)]}))]:
            with patch.dict(os.environ,{key:value}):
                with pytest.raises(ValueError): _scope()
        with patch("app.dev_profile_window.payment_environment",return_value="ecpay_production"):
            with pytest.raises(ValueError): _scope()
        with patch.dict(os.environ,{ENV:""}): assert _scope() is None

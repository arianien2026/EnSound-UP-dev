"""Synthetic scope gate checks; never connect to any real database."""
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app import dev_device_window as window


class DeviceWindowScopeTests(unittest.TestCase):
    def test_only_pinned_development_stage_and_valid_time(self):
        now = datetime.now(timezone.utc)
        entitlement, device = uuid4(), uuid4()
        cfg = {"entitlement": str(entitlement), "device": str(device),
               "start": (now - timedelta(minutes=1)).isoformat(),
               "expires": (now + timedelta(minutes=60)).isoformat()}
        env = {"RENDER_SERVICE_ID": "srv-db33dsm7bikc73bhukug",
               "ENSOUND_DEV_DATABASE_HOST": window.DEV_HOST,
               "ENSOUND_DEV_DATABASE_NAME": "neondb",
               "ECPAY_PAYMENT_ENV": "stage", window.ENV: json.dumps(cfg)}
        url = f"postgresql+psycopg://synthetic:fake@{window.DEV_HOST}/neondb?sslmode=verify-full"
        stage = SimpleNamespace(merchant_id="3002607", return_url=window.DEV_CALLBACK)
        with patch.dict(os.environ, env, clear=True), patch.object(window, "get_database_url", return_value=url), patch.object(window, "get_stage_config", return_value=stage):
            self.assertEqual(window._scope()[:2], (entitlement, device))
            for key, value in (("RENDER_SERVICE_ID", "wrong"),
                               ("ENSOUND_DEV_DATABASE_HOST", "wrong"),
                               ("ENSOUND_DEV_DATABASE_NAME", "wrong"),
                               ("ECPAY_PAYMENT_ENV", "production")):
                with self.subTest(key=key), patch.dict(os.environ, {key: value}), self.assertRaises(ValueError):
                    window._scope()
            for changed in ({"expires": (now - timedelta(seconds=1)).isoformat()},
                            {"expires": (now + timedelta(hours=3)).isoformat()},
                            {"device": "not-a-uuid"}):
                with self.subTest(changed=changed), patch.dict(os.environ, {window.ENV: json.dumps(cfg | changed)}), self.assertRaises(ValueError):
                    window._scope()
            with patch.object(window, "get_database_url", return_value=url.replace("verify-full", "require")), self.assertRaises(ValueError):
                window._scope()
            with patch.dict(os.environ, {window.ENV: ""}):
                self.assertIsNone(window._scope())

"""Exercise the operator-scoped HTTP chain with SQLite and blocked outbound I/O."""
import io
import os
import secrets
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import func, select

from app.dev_e2e import DEV_CALLBACK, DEV_HOST, configured_scope
from app.models import Order, Entitlement, AuthorizedDevice
from scripts import check_neon_readonly
import test_ecpay_http_chain as existing


class ControlledE2EHttpTests(existing.ECPayHttpChainTests):
    def setUp(self):
        self.run_id = "E2E-" + uuid4().hex[:16]
        self.email = self.run_id.lower() + "@example.com"
        super().setUp()
        self.key = secrets.token_urlsafe(32)
        self.enterContext(patch.dict(os.environ, {
            "ENSOUND_DEV_E2E_ENABLED": "1", "ENSOUND_DEV_E2E_KEY": self.key,
            "ENSOUND_DEV_E2E_RUN_ID": self.run_id, "ENSOUND_DEV_E2E_EMAIL": self.email,
            "ENSOUND_DEV_E2E_EXPIRES_AT": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            "ENSOUND_DEV_DATABASE_HOST": DEV_HOST, "ENSOUND_DEV_DATABASE_NAME": "neondb",
            "ECPAY_STAGE_RETURN_URL": DEV_CALLBACK,
            "ECPAY_STAGE_MERCHANT_ID": "3002607",
        }))
        self.enterContext(patch("app.dev_e2e.get_database_url", return_value=(
            f"postgresql+psycopg://synthetic:dummy@{DEV_HOST}/neondb?sslmode=verify-full&sslrootcert=system")))
        self.client.headers["X-EnSound-E2E-Key"] = self.key

    def test_gmail_fixed_mailbox_requires_sender_pin_and_operator(self):
        env = {"EMAIL_TRANSPORT":"gmail_api", "GMAIL_FROM_EMAIL":"uptools.support@gmail.com",
               "ENSOUND_DEV_E2E_APPROVED_FROM_EMAIL":"uptools.support@gmail.com",
               "ENSOUND_DEV_E2E_RESEND_OWNER_EMAIL":"uptools.support@gmail.com",
               "ENSOUND_DEV_E2E_EMAIL":"uptools.support@gmail.com"}
        with patch.dict(os.environ, env):
            self.assertEqual(configured_scope().email,"uptools.support@gmail.com")
            self.assertEqual(self.client.post("/access/email-links",json={"email":"other@example.com"}).status_code,403)
            self.assertEqual(self.client.post("/access/email-links",json={"email":"uptools.support@gmail.com"},headers={"X-EnSound-E2E-Key":""}).status_code,403)
            for name in ("ENSOUND_DEV_E2E_APPROVED_FROM_EMAIL","ENSOUND_DEV_E2E_RESEND_OWNER_EMAIL"):
                with patch.dict(os.environ,{name:""}):
                    with self.assertRaises(ValueError): configured_scope()
            with patch.dict(os.environ,{"GMAIL_FROM_EMAIL":"other@gmail.com"}):
                with self.assertRaises(ValueError): configured_scope()
        self.delivery.assert_not_called()

    def test_direct_buyer_invite_fixed_order_and_no_operator_secret(self):
        email = "buyer@example.com"
        invite = secrets.token_hex(32)
        origin = "https://arianien2026.github.io"
        purchase = uuid4()
        env = {"ENSOUND_DEV_E2E_EMAIL": email, "ENSOUND_DEV_E2E_RESEND_OWNER_EMAIL": email,
               "RESEND_FROM_EMAIL": "support@example.com",
               "ENSOUND_DEV_E2E_APPROVED_FROM_EMAIL": "support@example.com",
               "ENSOUND_DEV_E2E_BUYER_ENABLED": "1",
               "ENSOUND_DEV_FRONTEND_URL": origin + "/EnSound-UP-dev/",
               "ENSOUND_DEV_E2E_BUYER_INVITE": invite,
               "ENSOUND_DEV_E2E_BUYER_PURCHASE_KEY": str(purchase)}
        # A previous failed purchase for the same address must not be replayed or changed.
        prior_env = {k:v for k,v in env.items() if k not in {"ENSOUND_DEV_E2E_BUYER_INVITE","ENSOUND_DEV_E2E_BUYER_PURCHASE_KEY"}}
        with patch.dict(os.environ, prior_env):
            previous = self.client.post("/orders",json={"email":email,"idempotency_key":str(uuid4())})
            self.assertEqual(previous.status_code,201,previous.text)
            old_token = self.delivered_token()
        self.delivery.reset_mock()
        with patch.dict(os.environ, env):
            headers = {"X-EnSound-E2E-Key": "", "Origin": origin, "Authorization": "Bearer " + invite}
            self.assertEqual(self.client.get("/orders/" + previous.json()["order_id"] + "/status").status_code,403)
            for bad in ("", "Bearer bad"):
                self.assertEqual(self.client.get("/stage-test/status", headers={"Authorization":bad}).status_code,403)
            ready = self.client.get("/stage-test/status", headers=headers)
            self.assertEqual(ready.status_code,200)
            self.assertEqual(ready.json(),{"status":"ready","order_id":None})
            self.assertEqual(ready.headers["cache-control"],"no-store")
            self.assertNotIn(invite,ready.text)
            self.assertNotIn(email,ready.text)
            self.delivery.assert_not_called()
            self.assertEqual(self.client.post("/orders/verify-email",json={"token":old_token},headers=headers).status_code,403)
            body = {"email": email, "idempotency_key": str(uuid4())}
            for changes in ({"Authorization": ""}, {"Origin": "https://other.invalid"}, {"Authorization":"Bearer bad"}):
                self.assertEqual(self.client.post("/orders", json=body, headers={**headers, **changes}).status_code, 403)
            self.assertEqual(self.client.post("/orders", json={**body, "email":"other@example.com"}, headers=headers).status_code,403)
            self.delivery.assert_not_called()
            first = self.client.post("/orders",json=body,headers=headers)
            self.assertEqual(first.status_code,201,first.text)
            token = self.delivered_token()
            replay = self.client.post("/orders",json={**body,"idempotency_key":str(uuid4())},headers=headers)
            self.assertEqual(replay.json()["order_id"], first.json()["order_id"])
            self.delivery.assert_called_once()
            for _ in range(3):
                recovered = self.client.get("/stage-test/status", headers=headers)
                self.assertEqual(recovered.json(),{"status":"ready","order_id":first.json()["order_id"]})
            self.delivery.assert_called_once()
            with self.factory() as session:
                self.assertEqual(session.scalar(select(Order).where(Order.purchase_key==purchase)).purchase_key,purchase)
                self.assertEqual(session.scalar(select(func.count()).select_from(Order)),2)
            self.assertEqual(self.client.post("/orders/verify-email",json={"token":token},headers={"X-EnSound-E2E-Key":"","Origin":origin}).status_code,200)
            result = self.client.post("/orders/" + first.json()["order_id"] + "/checkout",json={},headers={"X-EnSound-E2E-Key":"","Origin":origin})
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(self.callback(result.json()["fields"]).text,"1|OK")
            self.assertEqual(self.client.post("/access/email-links",json={"email":email},headers=headers).status_code,202)
            self.assertEqual(self.delivery.call_count,2)
            claim = self.client.post("/access/email-links/redeem",json={"token":self.delivered_token()},
                headers={"X-EnSound-E2E-Key":"","Origin":"https://ensound-up-dev.onrender.com"})
            self.assertEqual(claim.status_code,200,claim.text)
            device_id = str(uuid4())
            device = self.client.post("/access/devices",json={"claim_session":claim.json()["claim_session"],"device_id":device_id},
                                      headers={"X-EnSound-E2E-Key":"","Origin":origin})
            self.assertEqual(device.status_code,201,device.text)
            device_headers={"X-EnSound-E2E-Key":"","Origin":origin,"Authorization":"Bearer "+device.json()["device_credential"],"X-Device-Id":device_id}
            updated = self.client.post("/access/device-profile",json={"device_type":"windows","browser_name":"chrome","nickname":"Test computer"},headers=device_headers)
            self.assertEqual(updated.status_code,200,updated.text)
            self.assertEqual(updated.json()["device_management"]["devices"][0]["nickname"],"Test computer")
            self.assertEqual(self.client.post("/access/renew",json={},headers=device_headers).status_code,200)
            with patch("app.api.access.datetime") as clock:
                clock.now.return_value = datetime.now(timezone.utc) + timedelta(minutes=11)
                self.assertEqual(self.client.post("/access/device-release/email-links",json={"email":email},headers=headers).status_code,202)
                self.assertEqual(self.delivery.call_count,3)
                rel = self.client.post("/access/device-release/email-links/redeem",json={"token":self.delivered_token()},
                   headers={"X-EnSound-E2E-Key":"","Origin":"https://ensound-up-dev.onrender.com"})
                self.assertEqual(rel.status_code,200,rel.text)
                rel_headers={"X-EnSound-E2E-Key":"","Origin":"https://ensound-up-dev.onrender.com","Authorization":"Bearer "+rel.json()["release_session"]}
                self.assertEqual(self.client.get("/access/device-release/devices",headers=rel_headers).json()["devices"][0]["device_id"],device_id)
                self.assertEqual(self.client.post("/access/device-release/devices/"+device_id,json={},headers=rel_headers).status_code,200)
            self.assertEqual(self.client.post("/access/device-release/email-links",json={"email":email},headers={**headers,"Authorization":""}).status_code,403)
            with patch.dict(os.environ, {"ENSOUND_DEV_E2E_EXPIRES_AT":"2000-01-01T00:00:00+00:00"}):
                self.assertEqual(self.client.post("/orders",json=body,headers=headers).status_code,503)
                self.assertEqual(self.client.get("/stage-test/status",headers=headers).status_code,503)

    def test_stage_preflight_does_not_fall_back_when_invitation_window_closed(self):
        with patch.dict(os.environ, {"ENSOUND_DEV_E2E_ENABLED":"0"}):
            self.assertEqual(self.client.get("/stage-test/status", headers={"Authorization":"Bearer " + secrets.token_hex(32)}).status_code,403)
            self.assertEqual(self.client.get("/stage-test/status").json(),{"status":"unscoped"})
        self.delivery.assert_not_called()

    def test_stage_preflight_never_available_in_production(self):
        with patch("app.api.orders.payment_environment", return_value="ecpay_production"):
            response = self.client.get("/stage-test/status")
            self.assertEqual(response.status_code,404)
        self.delivery.assert_not_called()

    def test_unkeyed_or_wrong_mailbox_requests_write_nothing(self):
        self.assertEqual(self.client.post("/orders", json={"email": self.email},
                         headers={"X-EnSound-E2E-Key": ""}).status_code, 403)
        self.assertEqual(self.client.post("/orders", json={"email": "other@example.com"}).status_code, 403)
        self.assertEqual(self.client.post("/access/email-links", json={"email": "other@example.com"}).status_code, 403)
        with self.factory() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(Order)), 0)
        self.delivery.assert_not_called()

    def test_provider_callback_does_not_require_operator_key(self):
        _, fields = self.verified_checkout()
        self.client.headers.pop("X-EnSound-E2E-Key")
        self.assertEqual(self.callback(fields).text, "1|OK")

    def test_resend_owner_without_explicit_opt_in_stays_blocked(self):
        with patch.dict(os.environ, {"ENSOUND_DEV_E2E_EMAIL": "owner@example.com"}):
            self.assertEqual(self.client.post("/orders", json={"email": "owner@example.com"}).status_code, 503)
        self.delivery.assert_not_called()

    def test_resend_owner_opt_in_requires_exact_mailbox_and_test_sender(self):
        for changes in (
            {"ENSOUND_DEV_E2E_RESEND_OWNER_EMAIL": "other@example.com"},
            {"RESEND_FROM_EMAIL": "support@example.com"},
        ):
            with patch.dict(os.environ, {"ENSOUND_DEV_E2E_EMAIL": "owner@example.com",
                    "ENSOUND_DEV_E2E_RESEND_OWNER_EMAIL": "owner@example.com",
                    "RESEND_FROM_EMAIL": "onboarding@resend.dev", **changes}):
                self.assertEqual(self.client.post("/orders", json={"email": "owner@example.com"}).status_code, 503)
        self.delivery.assert_not_called()

    def test_resend_owner_chain_preserves_mailbox_key_expiry_and_stage_guards(self):
        self.email = "owner@example.com"
        with patch.dict(os.environ, {"ENSOUND_DEV_E2E_EMAIL": self.email,
                "ENSOUND_DEV_E2E_RESEND_OWNER_EMAIL": self.email,
                "RESEND_FROM_EMAIL": "onboarding@resend.dev"}):
            self.assertEqual(self.client.post("/orders", json={"email": "other@example.com"}).status_code, 403)
            self.assertEqual(self.client.post("/orders", json={"email": self.email},
                headers={"X-EnSound-E2E-Key": ""}).status_code, 403)
            self.test_expired_or_wrong_target_scope_fails_closed()
            super().test_order_email_checkout_callback_claim_device_full_access()

    def test_domain_sender_requires_exact_explicit_sender_and_fixed_mailbox(self):
        baseline = {"ENSOUND_DEV_E2E_EMAIL": "owner@example.com",
                    "ENSOUND_DEV_E2E_RESEND_OWNER_EMAIL": "owner@example.com",
                    "RESEND_FROM_EMAIL": "access@mail.example.com",
                    "ENSOUND_DEV_E2E_APPROVED_FROM_EMAIL": "access@mail.example.com"}
        with patch.dict(os.environ, baseline):
            self.assertEqual(configured_scope().email, "owner@example.com")
        for change in (
            {"ENSOUND_DEV_E2E_APPROVED_FROM_EMAIL": ""},
            {"ENSOUND_DEV_E2E_APPROVED_FROM_EMAIL": "other@mail.example.com"},
            {"ENSOUND_DEV_E2E_APPROVED_FROM_EMAIL": "invalid-sender"},
            {"ENSOUND_DEV_E2E_RESEND_OWNER_EMAIL": ""},
            {"ENSOUND_DEV_E2E_EMAIL": "other@example.com"},
            {"ENSOUND_DEV_E2E_KEY": ""},
            {"ENSOUND_DEV_E2E_EXPIRES_AT": "2000-01-01T00:00:00+00:00"},
            {"ENSOUND_DEV_DATABASE_HOST": "other.invalid"},
            {"ECPAY_STAGE_MERCHANT_ID": "9999999"},
            {"RESEND_FROM_EMAIL": "onboarding@resend.dev",
             "ENSOUND_DEV_E2E_APPROVED_FROM_EMAIL": "onboarding@resend.dev"},
        ):
            with self.subTest(change=list(change)), patch.dict(os.environ, {**baseline, **change}):
                with self.assertRaises(ValueError):
                    configured_scope()
        self.delivery.assert_not_called()

    def test_callback_outside_mailbox_scope_cannot_mark_paid(self):
        order_id, fields = self.verified_checkout()
        with self.factory.begin() as session:
            session.get(Order, order_id).entitlement_email = "not-this-run@example.com"
        self.assertEqual(self.callback(fields).status_code, 403)
        with self.factory() as session:
            self.assertEqual(session.get(Order, order_id).status, "pending")
            self.assertEqual(session.scalar(select(func.count()).select_from(Entitlement)), 0)

    def test_expired_or_wrong_target_scope_fails_closed(self):
        for changes in (
            {"ENSOUND_DEV_E2E_EXPIRES_AT": "2000-01-01T00:00:00+00:00"},
            {"ENSOUND_DEV_DATABASE_HOST": "other.invalid"},
            {"ECPAY_STAGE_RETURN_URL": "https://other.invalid/callback"},
            {"ECPAY_STAGE_MERCHANT_ID": "9999999"},
            {"ENSOUND_DEV_E2E_ENABLED": "true"},
        ):
            with self.subTest(keys=list(changes)), patch.dict(os.environ, changes):
                self.assertEqual(self.client.post("/orders", json={"email": self.email}).status_code, 503)
        self.delivery.assert_not_called()

    def test_startup_requires_explicit_valid_scope_and_never_enables_writes(self):
        with patch("sys.argv", ["probe", "--expected-host", DEV_HOST, "--controlled-e2e"]), \
             patch.object(check_neon_readonly, "probe", return_value={"status": "PASS"}) as run, \
             redirect_stdout(io.StringIO()):
            self.assertEqual(check_neon_readonly.main(), 0)
            self.assertFalse(run.call_args.kwargs["require_read_only_default"])
        with patch.dict(os.environ, {"ENSOUND_DEV_E2E_KEY": ""}), \
             patch("sys.argv", ["probe", "--expected-host", DEV_HOST, "--controlled-e2e"]), \
             patch.object(check_neon_readonly, "probe") as run, redirect_stdout(io.StringIO()):
            self.assertEqual(check_neon_readonly.main(), 2)
            run.assert_not_called()
        with patch("sys.argv", ["probe", "--expected-host", DEV_HOST,
                                 "--controlled-e2e", "--require-read-only-default"]), \
             patch.object(check_neon_readonly, "probe") as run, redirect_stdout(io.StringIO()):
            self.assertEqual(check_neon_readonly.main(), 2)
            run.assert_not_called()

    def test_expiry_stops_callback_before_any_payment_write(self):
        order_id, fields = self.verified_checkout()
        with patch.dict(os.environ, {"ENSOUND_DEV_E2E_EXPIRES_AT": "2000-01-01T00:00:00+00:00"}):
            reply = self.callback(fields)
            self.assertEqual(reply.status_code, 503)
            self.assertNotIn(self.key, reply.text)
            self.assertEqual(self.client.get("/health/db").status_code, 200)
        with self.factory() as session:
            self.assertEqual(session.get(Order, order_id).status, "pending")
            self.assertEqual(session.scalar(select(func.count()).select_from(Entitlement)), 0)

    def test_three_device_limit_over_http_and_revocation(self):
        order_id, fields = self.verified_checkout()
        self.assertEqual(self.callback(fields).text, "1|OK")
        headers = []
        now = datetime.now(timezone.utc)
        # Respect the existing real cooldown and hourly quota by advancing only
        # the test clock. No rate-limit behavior is disabled.
        for i in range(3):
            with patch("app.api.access.datetime") as clock:
                clock.now.return_value = now + timedelta(hours=i)
                headers.append(self.activate()[0])
        with patch("app.api.access.datetime") as clock:
            clock.now.return_value = now + timedelta(hours=3)
            self.assertEqual(self.client.post("/access/email-links", json={"email": self.email}).status_code, 202)
            token = self.delivered_token()
            proof = self.client.post("/access/email-links/redeem", json={"token": token}).json()["claim_session"]
            self.assertEqual(self.client.post("/access/devices", json={"claim_session": proof,
                             "device_id": str(uuid4())}).status_code, 409)
        with self.factory.begin() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(AuthorizedDevice)), 3)
            session.get(Order, order_id).status = "refund_pending"
        with patch("app.api.access.datetime") as clock:
            clock.now.return_value = now + timedelta(hours=3)
            self.assertEqual(self.client.post("/access/devices", json={"claim_session": proof,
                              "device_id": str(uuid4())}).status_code, 403)
        for item in headers:
            self.assertEqual(self.client.get("/access/status", headers=item).status_code, 401)
        # Synthetic confirmed refund only: never an ECPay refund API request.
        with self.factory.begin() as session:
            session.get(Order, order_id).status = "refunded"
            entitlement = session.scalar(select(Entitlement))
            entitlement.status = "revoked"
            entitlement.revoked_at = now
            entitlement.revocation_reason = "synthetic_confirmed_refund"
        for item in headers:
            self.assertEqual(self.client.get("/access/status", headers=item).status_code, 401)

    def test_unverified_order_signed_callback_stays_pending(self):
        order_id, _ = self.new_order()
        with self.factory.begin() as session:
            session.get(Order, order_id).provider_order_id = "ES" + order_id.hex[:18]
        fields = {"MerchantID": "3002607", "MerchantTradeNo": "ES" + order_id.hex[:18], "TotalAmount": "199"}
        self.assertEqual(self.callback(fields).status_code, 409)
        with self.factory() as session:
            self.assertEqual(session.get(Order, order_id).status, "pending")
            self.assertEqual(session.scalar(select(func.count()).select_from(Entitlement)), 0)

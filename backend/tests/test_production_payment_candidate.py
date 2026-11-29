"""Synthetic HTTP checkout and signed notifications. No provider or mail calls."""
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import func, select

from app.models import Entitlement, Order
from app.services.controlled_buyer import CONTROLLED_PURCHASE_KEY
from app.services.ecpay_stage import (
    PRODUCTION_CALLBACK, PRODUCTION_CHECKOUT_URL, STAGE_CALLBACK,
    check_mac_value, get_payment_config,
)
import test_ecpay_http_chain as http_fixture

PROD_ENV = {
    "ECPAY_PAYMENT_ENV": "production",
    "ENSOUND_PRODUCTION_CONTROLLED_BUYER_ENABLED": "0",
    "ECPAY_PRODUCTION_CHECKOUT_ENABLED": "1",
    "ECPAY_PRODUCTION_MERCHANT_ID": "9876543210",
    "ECPAY_PRODUCTION_HASH_KEY": "SyntheticKey1234",
    "ECPAY_PRODUCTION_HASH_IV": "SyntheticIV12345",
    "ECPAY_PRODUCTION_RETURN_URL": "https://payment.example.test" + PRODUCTION_CALLBACK,
    "ENSOUND_PRODUCTION_FRONTEND_URL": "https://buyer.example.test/",
    "EMAIL_VERIFY_BASE_URL": "https://payment.example.test",
}


CONTROLLED_KEY = "0123456789abcdef" * 4


def controlled_environment(email):
    return {
        "ENSOUND_PRODUCTION_CONTROLLED_BUYER_ENABLED": "1",
        "ENSOUND_PRODUCTION_CONTROLLED_BUYER_EMAIL": email,
        "ENSOUND_PRODUCTION_CONTROLLED_BUYER_KEY": CONTROLLED_KEY,
        "ENSOUND_PRODUCTION_CONTROLLED_BUYER_EXPIRES_AT": (
            datetime.now(timezone.utc) + timedelta(minutes=20)
        ).isoformat(),
    }


class ProductionPaymentTests(unittest.TestCase):
    def setUp(self):
        self.fixture = http_fixture.ECPayHttpChainTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.client = self.fixture.client
        stage_keys = ["ECPAY_STAGE_" + key for key in ("MERCHANT_ID", "HASH_KEY", "HASH_IV", "RETURN_URL")]
        self.enterContext(patch.dict(os.environ, {**dict.fromkeys(stage_keys, ""), **PROD_ENV}))

    def checkout(self):
        payload = {"email": self.fixture.email, "idempotency_key": str(uuid4())}
        order = self.client.post("/orders", json=payload)
        self.assertEqual(order.status_code, 201)
        self.assertEqual(self.client.post("/orders", json=payload).json(), order.json())
        self.assertEqual(self.fixture.delivery.call_count, 1)
        self.assertEqual(self.client.post("/orders", json=payload | {"email": "other@example.com"}).status_code, 409)
        endpoint = f"/orders/{order.json()['order_id']}/checkout"
        self.assertEqual(self.client.post(endpoint, json={}).status_code, 409)
        self.assertEqual(self.client.post("/orders/verify-email", json={"token": self.fixture.delivered_token()}).status_code, 200)
        result = self.client.post(endpoint, json={}).json()
        self.assertEqual(self.client.post(endpoint, json={}).json(), result)
        self.assertEqual(result["checkout_url"], PRODUCTION_CHECKOUT_URL)
        self.assertEqual(result["fields"]["ReturnURL"], PROD_ENV["ECPAY_PRODUCTION_RETURN_URL"])
        self.assertEqual(result["fields"]["ClientBackURL"], PROD_ENV["ENSOUND_PRODUCTION_FRONTEND_URL"])
        self.assertFalse({"HashKey", "HashIV"} & result["fields"].keys())
        return result["fields"]

    def callback(self, fields, path=PRODUCTION_CALLBACK, forged=False, **changes):
        payload = {
            "MerchantID": fields["MerchantID"], "MerchantTradeNo": fields["MerchantTradeNo"],
            "TradeAmt": fields["TotalAmount"], "RtnCode": "1", "TradeNo": "SyntheticProd01",
            "PaymentType": "Credit_CreditCard", "PaymentDate": "2026/11/03 12:00:00",
            "SimulatePaid": "0",
        } | changes
        payload["CheckMacValue"] = "0" * 64 if forged else check_mac_value(payload, get_payment_config())
        return self.client.post(path, data=payload)

    def test_production_configuration_and_callback_acceptance(self):
        self.assertEqual(self.client.post("/orders", json={"email": self.fixture.email}).status_code, 422)
        fields = self.checkout()
        self.assertEqual(self.callback(fields, path=STAGE_CALLBACK).status_code, 404)
        self.assertEqual(self.callback(fields, forged=True).status_code, 403)
        for changes, expected in (({"MerchantID": "111111"}, 400), ({"Currency": "USD"}, 400),
                                  ({"TradeAmt": "1"}, 409), ({"MerchantTradeNo": "UnknownOrder"}, 409)):
            self.assertEqual(self.callback(fields, **changes).status_code, expected)
        self.assertEqual(self.callback(fields, SimulatePaid="1").text, "1|OK")
        with self.fixture.factory() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(Entitlement)), 0)
        with patch.dict(os.environ, {"ECPAY_PRODUCTION_CHECKOUT_ENABLED": "0"}):
            self.assertEqual(self.client.post("/orders", json={"email": self.fixture.email}).status_code, 503)
            with self.fixture.factory() as session:
                order_id = session.scalar(select(Order.id))
            self.assertEqual(self.client.post(f"/orders/{order_id}/checkout", json={}).status_code, 503)
            # Paused sales still honor authentic payments already submitted.
            self.assertEqual(self.callback(fields).text, "1|OK")
        self.assertEqual(self.callback(fields).text, "1|OK")
        self.assertEqual(self.callback(fields, TradeNo="DifferentTrade").status_code, 409)
        with self.fixture.factory() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(Entitlement)), 1)
            order = session.scalar(select(Order))
            self.assertEqual((order.status, order.payment_environment), ("paid", "ecpay_production"))
        with patch.dict(os.environ, {"ECPAY_PAYMENT_ENV": "stage"}):
            self.assertEqual(self.client.post(PRODUCTION_CALLBACK, data={}).status_code, 404)

    def test_stage_order_rejected_even_with_a_valid_production_signature(self):
        fields = self.checkout()
        with self.fixture.factory.begin() as session:
            order = session.scalar(select(Order))
            order.payment_environment = "ecpay_stage"
            order.checkout_merchant_id = None
        self.assertEqual(self.callback(fields).status_code, 409)
        with self.fixture.factory() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(Entitlement)), 0)

    def test_production_is_fail_closed_on_development_target_or_mixed_credentials(self):
        for config in ({"RENDER_SERVICE_ID": "srv-db33dsm7bikc73bhukug"},
                       {"ENSOUND_DEV_DATABASE_HOST": "dev.example.test"},
                       {"ECPAY_STAGE_MERCHANT_ID": "3002607"},
                       {"ECPAY_PRODUCTION_MERCHANT_ID": "3002607"},
                       {"ECPAY_PRODUCTION_RETURN_URL": "https://payment.example.test" + STAGE_CALLBACK}):
            with self.subTest(config=config), patch.dict(os.environ, config), self.assertRaises(ValueError):
                get_payment_config()


    def test_database_lock_requires_separate_production_target_and_tls(self):
        from sqlalchemy.engine import make_url
        from app.database import get_database_url
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://test:fixture@pg.example.test/commerce"}):
            with self.assertRaises(ValueError):
                get_database_url()
            with patch.dict(os.environ, {"ENSOUND_PRODUCTION_DATABASE_HOST": "pg.example.test",
                                         "ENSOUND_PRODUCTION_DATABASE_NAME": "commerce"}):
                self.assertEqual(make_url(get_database_url()).query["sslmode"], "verify-full")
                with patch.dict(os.environ, {"DATABASE_URL": "postgresql://test:fixture@other.example.test/commerce"}):
                    with self.assertRaises(ValueError):
                        get_database_url()


    def test_production_verification_links_cannot_use_another_origin(self):
        from app.services.email_delivery import EmailDeliveryError, get_email_config
        self.assertEqual(get_email_config().base_url, "https://payment.example.test")
        with patch.dict(os.environ, {"EMAIL_VERIFY_BASE_URL": "https://wrong.example.test"}):
            with self.assertRaises(EmailDeliveryError):
                get_email_config()


    def test_controlled_configuration_and_authorization(self):
        from fastapi.testclient import TestClient

        config = controlled_environment(self.fixture.email)
        payload = {"email": self.fixture.email, "idempotency_key": str(CONTROLLED_PURCHASE_KEY)}
        headers = {"Authorization": "Bearer " + CONTROLLED_KEY}
        prefix = "ENSOUND_PRODUCTION_CONTROLLED_BUYER_"
        with patch.dict(os.environ, config):
            for override in (
                {"ECPAY_PRODUCTION_CHECKOUT_ENABLED": "0"},
                {prefix + "ENABLED": ""},
                {prefix + "KEY": ""},
                {prefix + "KEY": "short"},
                {prefix + "EMAIL": ""},
                {prefix + "EMAIL": "not-an-email"},
                {prefix + "EXPIRES_AT": ""},
                {prefix + "EXPIRES_AT": "invalid"},
                {prefix + "EXPIRES_AT": "2026-11-29T10:00:00"},
                {prefix + "EXPIRES_AT": "2000-01-01T00:00:00+00:00"},
                {prefix + "EXPIRES_AT": "2099-01-01T00:00:00+00:00"},
            ):
                with self.subTest(override=override), patch.dict(os.environ, override):
                    self.assertEqual(self.client.post("/orders", json=payload, headers=headers).status_code, 503)
            for attempted_payload, attempted_headers in (
                (payload, {}),
                (payload, {"Authorization": "Bearer wrong", "Origin": "https://buyer.example.test",
                           "Referer": "https://buyer.example.test/"}),
                (payload | {"email": "other@example.com"}, headers),
                (payload | {"idempotency_key": str(uuid4())}, headers),
            ):
                with self.subTest(payload=attempted_payload):
                    denied = self.client.post("/orders", json=attempted_payload, headers=attempted_headers)
                    self.assertEqual(denied.status_code, 403)
                    self.assertNotIn(CONTROLLED_KEY, denied.text)
            created = self.client.post("/orders", json=payload, headers=headers)
            self.assertEqual(created.status_code, 201)
            self.assertNotIn(CONTROLLED_KEY, created.text)
            endpoint = f"/orders/{created.json()['order_id']}/checkout"
            self.assertNotIn(CONTROLLED_KEY, self.fixture.delivery.call_args.args[0]["text"])
            self.assertEqual(self.client.post("/orders/verify-email", json={"token": self.fixture.delivered_token()}).status_code, 200)
            with TestClient(self.client.app) as second_browser:
                self.assertEqual(second_browser.post(endpoint, json={}).status_code, 403)
                self.assertEqual(second_browser.post("/orders", json=payload, headers=headers).json(), created.json())
                form = second_browser.post(endpoint, json={}, headers=headers)
            self.assertEqual(form.status_code, 200)
            self.assertNotIn(CONTROLLED_KEY, form.text)
            self.assertEqual(self.client.post(endpoint, json={}, headers=headers).json(), form.json())
            with patch.dict(os.environ, {prefix + "EXPIRES_AT": "2000-01-01T00:00:00+00:00"}):
                self.assertEqual(self.client.post(endpoint, json={}, headers=headers).status_code, 503)
                with patch.dict(os.environ, {"ECPAY_PRODUCTION_CHECKOUT_ENABLED": "0"}):
                    self.assertEqual(self.callback(form.json()["fields"]).text, "1|OK")
            self.assertEqual(self.callback(form.json()["fields"]).text, "1|OK")
            self.fixture.delivery.assert_called_once()
        self.assertEqual(self.client.post(endpoint, json={}).status_code, 409)
        self.assertEqual(self.client.post("/orders", json=payload).status_code, 403)
        with self.fixture.factory() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(Entitlement)), 1)

    def test_expired_controlled_order_does_not_release_slot(self):
        from app.services.email_delivery import EmailDeliveryError

        payload = {"email": self.fixture.email, "idempotency_key": str(CONTROLLED_PURCHASE_KEY)}
        headers = {"Authorization": "Bearer " + CONTROLLED_KEY}
        with patch.dict(os.environ, controlled_environment(self.fixture.email)):
            self.fixture.delivery.side_effect = EmailDeliveryError("synthetic send failure")
            self.assertEqual(self.client.post("/orders", json=payload, headers=headers).status_code, 503)
            with self.fixture.factory.begin() as session:
                order = session.scalar(select(Order))
                order.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
                order.created_at = order.expires_at - timedelta(hours=2)
                order_id = order.id
            self.assertEqual(self.client.post("/orders", json=payload, headers=headers).json()["order_id"], str(order_id))
            self.assertEqual(self.client.post("/orders", json=payload | {"idempotency_key": str(uuid4())}, headers=headers).status_code, 403)
            self.assertEqual(self.client.post(f"/orders/{order_id}/checkout", json={}, headers=headers).status_code, 409)
            self.fixture.delivery.assert_called_once()

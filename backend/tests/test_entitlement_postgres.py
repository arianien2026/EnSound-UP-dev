"""Opt-in integration check against a fresh, dedicated local PostgreSQL DB only.

Set ENSOUND_3A_ISOLATED_POSTGRES_URL to a PostgreSQL/psycopg URL for a
*pristine* localhost database named ensound_3a_isolated_test, using the
ensound_isolated_test role. Never point a localhost tunnel at a remote DB.
This test never uses DATABASE_URL and skips when no URL is supplied.
"""

import asyncio
import hashlib
import ipaddress
import os
import secrets
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch
from urllib.parse import urlencode
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

from app.database import Base
from app.api.ecpay_return import receive_ecpay_stage_result
from app.models import AuthorizedDevice, EmailClaimSession, EmailClaimToken, Entitlement, Order
from app.services.email_claim import EMAIL_MIN_INTERVAL, _count_request, issue_claim_if_eligible, redeem_claim
from app.services.device_access import DeviceLimitReached, register_device, verify_online_access, renew_online_access
from app.services.device_release import ReleaseCooldown, release_device
from app.services.ecpay_stage import check_mac_value, get_stage_config
from app.services.entitlement_grant import EntitlementGrantUnavailable, grant_paid_order
from app.services.entitlement_reconcile import _issue_recovery_permit, recovery_candidates, reconcile_order_ids
from app.services.pricing import PRODUCT_CODE
from test_ecpay_checkout import STAGE_ENV
from app.services.email_delivery import EmailConfig as FixtureEmailConfig


TEST_DATABASE = "ensound_3a_isolated_test"
TEST_ROLE = "ensound_isolated_test"
MARKER_TABLE = "ensound_fixture_marker"
TEST_PORT = 55432


def _validated_test_url(raw_url):
    url = make_url(raw_url)
    if (url.drivername != "postgresql+psycopg" or
        url.host not in ("localhost", "127.0.0.1") or
        url.database != TEST_DATABASE or url.username != TEST_ROLE or
        url.query or not url.password or url.port != TEST_PORT):
        raise ValueError("Refusing non-isolated PostgreSQL integration target")
    return url


def _assert_local_test_connection(connection):
    database, role, address, schema, port = connection.execute(text(
        "SELECT current_database(), current_user, inet_server_addr()::text, current_schema(), inet_server_port()"
    )).one()
    try:
        server = ipaddress.ip_interface(address)
        local_server = (server.ip in (ipaddress.IPv4Address("127.0.0.1"),
                                      ipaddress.IPv6Address("::1")) and
                        server.network.prefixlen == server.max_prefixlen)
    except (ValueError, TypeError):
        local_server = False
    if (database != TEST_DATABASE or role != TEST_ROLE or
        not local_server or schema != "public" or port != TEST_PORT):
        raise ValueError("Refusing non-local or non-test PostgreSQL connection")


class IsolatedPostgresGrantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raw_url = os.environ.get("ENSOUND_3A_ISOLATED_POSTGRES_URL")
        if not raw_url:
            raise unittest.SkipTest("No isolated local PostgreSQL URL configured")
        url = _validated_test_url(raw_url)
        cls.engine = create_engine(url)
        cls.marker = secrets.token_hex(32)
        cls.marker_created = False
        try:
            with cls.engine.begin() as connection:
                _assert_local_test_connection(connection)
                if connection.scalar(text(
                    "SELECT count(*) FROM pg_catalog.pg_tables "
                    "WHERE schemaname NOT LIKE 'pg%' "
                    "AND schemaname != 'information_schema'"
                )):
                    raise ValueError("Isolated PostgreSQL integration database must be empty")
                connection.execute(text(f"CREATE TABLE {MARKER_TABLE} (run_id text NOT NULL)"))
                connection.execute(text(f"INSERT INTO {MARKER_TABLE} (run_id) VALUES (:run_id)"),
                                   {"run_id": cls.marker})
            cls.marker_created = True
            cls.config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
            with patch("app.database.get_database_url", return_value=raw_url):
                command.upgrade(cls.config, "4a_payment_release")
                # Simulate one preexisting paid device before the additive migration.
                now, oid, eid, did, rid = datetime.now(timezone.utc), uuid4(), uuid4(), uuid4(), uuid4()
                credential = secrets.token_urlsafe(32)
                with sessionmaker(bind=cls.engine).begin() as session:
                    session.add(Order(id=oid, entitlement_email="migration@example.com", product_code=PRODUCT_CODE,
                        currency="TWD", amount=199, pricing_code="regular", status="paid",
                        created_at=now, expires_at=now+timedelta(hours=2), paid_at=now, email_verified_at=now,
                        provider_order_id="ES"+oid.hex[:18], provider_trade_no=oid.hex[:20], payment_environment="ecpay_stage",
                        provider_payment_type="Credit_CreditCard", provider_paid_at=now))
                    session.flush()
                    session.add(Entitlement(id=eid, source_order_id=oid, product_code=PRODUCT_CODE,
                        entitlement_email="migration@example.com", status="active", activated_at=now, updated_at=now))
                    session.flush()
                    session.execute(text("INSERT INTO authorized_devices (id, entitlement_id, device_id, credential_hash, registered_at, updated_at, credential_expires_at) VALUES (:id,:e,:d,:h,:n,:n,:x)"),
                        {"id":rid,"e":eid,"d":did,"h":hashlib.sha256(credential.encode()).hexdigest(),"n":now,"x":now+timedelta(days=30)})
                    before = session.execute(text("SELECT id, entitlement_id, device_id, credential_hash, registered_at, updated_at, credential_expires_at, revoked_at FROM authorized_devices WHERE id=:id"), {"id":rid}).one()
                command.upgrade(cls.config, "head")
                with sessionmaker(bind=cls.engine).begin() as session:
                    row = session.get(AuthorizedDevice,rid)
                    assert (row.id,row.entitlement_id,row.device_id,row.credential_hash,row.registered_at,row.updated_at,row.credential_expires_at,row.revoked_at) == tuple(before)
                    assert (row.device_type,row.browser_name,row.nickname) == (None,None,None)
                    assert verify_online_access(session,did,credential,now).occupied == 1
                    session.delete(row)
                    session.flush()
                    session.delete(session.get(Entitlement,eid))
                    session.flush()
                    session.delete(session.get(Order,oid))
                cls.profile_migration_preserved = True
            cls.factory = sessionmaker(bind=cls.engine)
        except BaseException:
            try:
                if cls.marker_created:
                    cls._clean_test_tables()
            finally:
                cls.engine.dispose()
            raise

    @classmethod
    def _clean_test_tables(cls):
        # No Alembic downgrade: a successful device release intentionally
        # prevents removal of its 30-day cooldown history in real databases.
        with cls.engine.begin() as connection:
            _assert_local_test_connection(connection)
            found = set(inspect(connection).get_table_names())
            expected = set(Base.metadata.tables) | {"alembic_version", MARKER_TABLE}
            if not found <= expected or MARKER_TABLE not in found:
                raise ValueError("Unexpected tables in isolated PostgreSQL database")
            rows = connection.execute(text(f"SELECT run_id FROM {MARKER_TABLE}")).scalars().all()
            if rows != [cls.marker]:
                raise ValueError("Isolated PostgreSQL fixture identity mismatch")
            Base.metadata.drop_all(bind=connection)
            connection.execute(text("DROP TABLE IF EXISTS alembic_version"))
            connection.execute(text(f"DROP TABLE {MARKER_TABLE}"))

    @classmethod
    def tearDownClass(cls):
        try:
            if cls.marker_created:
                cls._clean_test_tables()
        finally:
            cls.engine.dispose()


    def test_launch_first10_concurrency_reservation_release_and_refund(self):
        from app.api.orders import CreateOrderRequest, create_order, pricing_quote
        from app.api.checkout import create_stage_checkout
        from app.services.pricing import first10_remaining
        import json
        now = datetime.now(timezone.utc)
        promo_start = now - timedelta(minutes=1)
        env = {**STAGE_ENV, "LAUNCH_PROMO_START_AT": promo_start.isoformat(),
               "LAUNCH_PROMO_END_AT": (promo_start + timedelta(days=7)).isoformat(),
               "LAUNCH_FIRST10_ENABLED": "1"}
        with patch.dict(os.environ, env, clear=True), patch(
            "app.api.orders.get_session_factory", return_value=self.factory
        ), patch("app.api.orders.get_email_config", return_value=FixtureEmailConfig("synthetic","sender@example.com","https://dev.invalid")), patch(
            "app.api.orders.send_verification_email"
        ), patch("app.api.checkout.get_session_factory", return_value=self.factory):
            def attempt(index):
                return create_order(CreateOrderRequest(
                    email=f"launch{index}@example.com", idempotency_key=uuid4()))
            with ThreadPoolExecutor(max_workers=16) as pool:
                orders = list(pool.map(attempt, range(20)))
            self.assertEqual(sum(o.amount == 88 for o in orders), 10)
            self.assertEqual(sum(o.amount == 99 for o in orders), 10)
            quote = json.loads(pricing_quote().body)
            self.assertEqual((quote["amount"], quote["first10_remaining"]), (99, 0))
            selected = [o for o in orders if o.amount == 88]
            unissued, issued, refunded = (o.order_id for o in selected[:3])
            with self.factory.begin() as session:
                session.get(Order, issued).email_verified_at = now
            form = create_stage_checkout(issued)
            self.assertEqual(form.fields["TotalAmount"], "88")
            # Expire both reservations; only the never-issued one is recyclable.
            with self.factory.begin() as session:
                for oid in (unissued, issued):
                    row = session.get(Order, oid)
                    row.created_at = now - timedelta(hours=3)
                    row.expires_at = now - timedelta(hours=1)
                row = session.get(Order, refunded)
                row.status = "refunded"
            quote = json.loads(pricing_quote().body)
            self.assertEqual((quote["amount"], quote["first10_remaining"]), (88, 1))
            replacement = attempt(100)
            self.assertEqual(replacement.amount, 88)
            self.assertEqual(attempt(101).amount, 99)
            with self.factory() as session:
                self.assertEqual(first10_remaining(session, "ecpay_stage", now), 0)
                self.assertEqual(first10_remaining(session, "ecpay_production", now), 10)
            with patch.dict(os.environ, {"LAUNCH_PROMO_START_AT": (now-timedelta(days=8)).isoformat(),
                                         "LAUNCH_PROMO_END_AT": (now-timedelta(days=1)).isoformat()}):
                self.assertEqual(attempt(102).amount, 199)
                self.assertEqual(json.loads(pricing_quote().body)["amount"], 199)

    def test_migration_constraints_and_two_concurrent_grants(self):
        inspector = inspect(self.engine)
        self.assertEqual(
            {"uq_entitlements_source_order_id"},
            {entry["name"] for entry in inspector.get_unique_constraints("entitlements")},
        )
        self.assertTrue({"ck_entitlements_status", "ck_entitlements_activation",
                         "ck_entitlements_grant_failure", "ck_entitlements_revocation"} <=
                        {entry["name"] for entry in inspector.get_check_constraints("entitlements")})
        now = datetime.now(timezone.utc)
        order_id = uuid4()
        with self.factory.begin() as session:
            session.add(Order(
                id=order_id, entitlement_email="pg-test@example.com", product_code=PRODUCT_CODE,
                currency="TWD", amount=199, pricing_code="regular", status="paid",
                created_at=now, expires_at=now + timedelta(hours=2), paid_at=now,
                email_verified_at=now, provider_order_id="ES" + order_id.hex[:18],
                provider_trade_no=order_id.hex[:20], payment_environment="ecpay_stage",
                provider_payment_type="Credit_CreditCard", provider_paid_at=now,
            ))
        start = Event()

        def attempt():
            start.wait()
            return grant_paid_order(order_id, self.factory)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(attempt) for _ in range(2)]
            start.set()
            first, second = [future.result(timeout=20) for future in futures]
        self.assertEqual(first.id, second.id)
        self.assertEqual(first.status, "active")
        with self.factory() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(Entitlement).where(
                Entitlement.source_order_id == order_id)), 1)

    def test_concurrent_authenticated_callbacks_commit_one_payment_and_one_active_grant(self):
        now, order_id = datetime.now(timezone.utc), uuid4()
        trade_no = "ES" + order_id.hex[:18]
        with self.factory.begin() as session:
            session.add(Order(
                id=order_id, entitlement_email="callback-pg@example.com",
                product_code=PRODUCT_CODE, currency="TWD", amount=199,
                pricing_code="regular", status="pending", created_at=now,
                expires_at=now + timedelta(hours=2), email_verified_at=now,
                provider_order_id=trade_no,
            ))
        with patch.dict(os.environ, STAGE_ENV):
            fields = {
                "MerchantID": STAGE_ENV["ECPAY_STAGE_MERCHANT_ID"],
                "MerchantTradeNo": trade_no, "TradeAmt": "199", "RtnCode": "1",
                "TradeNo": order_id.hex[:20], "PaymentType": "Credit_CreditCard",
                "PaymentDate": "2024/12/31 12:26:09", "SimulatePaid": "0",
            }
            fields["CheckMacValue"] = check_mac_value(fields, get_stage_config())
            body = urlencode(fields).encode("utf-8")
            start = Event()

            def attempt():
                async def receive():
                    return {"type": "http.request", "body": body, "more_body": False}

                request = Request({
                    "type": "http", "method": "POST", "path": "/payments/ecpay/return",
                    "headers": [(b"content-type", b"application/x-www-form-urlencoded")],
                }, receive)
                start.wait()
                return asyncio.run(receive_ecpay_stage_result(request)).body

            with (patch("app.api.ecpay_return.get_session_factory", return_value=self.factory),
                  patch("app.api.ecpay_return.grant_paid_order",
                        side_effect=lambda id: grant_paid_order(id, self.factory))):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures = [pool.submit(attempt) for _ in range(2)]
                    start.set()
                    responses = [future.result(timeout=20) for future in futures]
        self.assertEqual(responses, [b"1|OK", b"1|OK"])
        with self.factory() as session:
            order = session.get(Order, order_id)
            self.assertEqual(order.status, "paid")
            self.assertEqual(order.provider_trade_no, order_id.hex[:20])
            entitlements = session.execute(select(Entitlement).where(
                Entitlement.source_order_id == order_id)).scalars().all()
            self.assertEqual(len(entitlements), 1)
            self.assertEqual(entitlements[0].status, "active")

    def test_callback_grant_failure_and_operator_recovery_are_durable(self):
        now, order_id = datetime.now(timezone.utc), uuid4()
        trade_no = "ES" + order_id.hex[:18]
        with self.factory.begin() as session:
            session.add(Order(
                id=order_id, entitlement_email="recovery-pg@example.com",
                product_code=PRODUCT_CODE, currency="TWD", amount=199,
                pricing_code="regular", status="pending", created_at=now,
                expires_at=now + timedelta(hours=2), email_verified_at=now,
                provider_order_id=trade_no,
            ))

        with patch.dict(os.environ, STAGE_ENV):
            fields = {
                "MerchantID": STAGE_ENV["ECPAY_STAGE_MERCHANT_ID"],
                "MerchantTradeNo": trade_no, "TradeAmt": "199", "RtnCode": "1",
                "TradeNo": order_id.hex[:20], "PaymentType": "Credit_CreditCard",
                "PaymentDate": "2024/12/31 12:26:09", "SimulatePaid": "0",
            }
            fields["CheckMacValue"] = check_mac_value(fields, get_stage_config())
            body = urlencode(fields).encode("utf-8")

            def callback():
                async def receive():
                    return {"type": "http.request", "body": body, "more_body": False}

                request = Request({
                    "type": "http", "method": "POST", "path": "/payments/ecpay/return",
                    "headers": [(b"content-type", b"application/x-www-form-urlencoded")],
                }, receive)
                return asyncio.run(receive_ecpay_stage_result(request))

            with patch("app.api.ecpay_return.get_session_factory", return_value=self.factory), \
                 patch("app.services.entitlement_grant.get_session_factory", return_value=self.factory):
                with patch("app.api.ecpay_return.grant_paid_order",
                           side_effect=EntitlementGrantUnavailable("test failure")):
                    with self.assertRaises(HTTPException) as failure:
                        callback()
                self.assertEqual(failure.exception.status_code, 503)
                with self.factory() as session:
                    order = session.get(Order, order_id)
                    self.assertEqual(order.status, "paid")
                    self.assertEqual(order.provider_trade_no, order_id.hex[:20])
                    self.assertEqual(session.scalar(select(func.count()).select_from(Entitlement).where(
                        Entitlement.source_order_id == order_id)), 0)
                self.assertEqual(recovery_candidates(self.factory, order_id=order_id), [order_id])
                permit = _issue_recovery_permit(self.factory, [order_id])
                outcome = reconcile_order_ids([order_id], self.factory, permit=permit)
                self.assertEqual((outcome.activated, outcome.failed), (1, 0))
                self.assertEqual(callback().body, b"1|OK")

        with self.factory() as session:
            entitlement = session.scalar(select(Entitlement).where(
                Entitlement.source_order_id == order_id))
            self.assertEqual(entitlement.status, "active")
            self.assertEqual(session.scalar(select(func.count()).select_from(Entitlement).where(
                Entitlement.source_order_id == order_id)), 1)
        self.assertEqual(recovery_candidates(self.factory, order_id=order_id), [])

    def test_recovery_excludes_refunded_and_revoked_records(self):
        now = datetime.now(timezone.utc)
        refunded_id, revoked_id = uuid4(), uuid4()
        for order_id, status in ((refunded_id, "refunded"), (revoked_id, "paid")):
            with self.factory.begin() as session:
                session.add(Order(
                    id=order_id, entitlement_email="blocked-pg@example.com",
                    product_code=PRODUCT_CODE, currency="TWD", amount=199,
                    pricing_code="regular", status=status, created_at=now,
                    expires_at=now + timedelta(hours=2), paid_at=now,
                    email_verified_at=now, provider_order_id="ES" + order_id.hex[:18],
                    provider_trade_no=order_id.hex[:20], payment_environment="ecpay_stage",
                    provider_payment_type="Credit_CreditCard", provider_paid_at=now,
                ))
        with self.factory.begin() as session:
            session.add(Entitlement(
                source_order_id=revoked_id, product_code=PRODUCT_CODE,
                entitlement_email="blocked-pg@example.com", status="revoked",
                activated_at=now, revoked_at=now, revocation_reason="confirmed_refund",
                updated_at=now,
            ))
        self.assertEqual(recovery_candidates(self.factory, order_id=refunded_id), [])
        self.assertEqual(recovery_candidates(self.factory, order_id=revoked_id), [])
        with self.factory() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(Entitlement).where(
                Entitlement.source_order_id == refunded_id)), 0)
            self.assertEqual(session.scalar(select(Entitlement.status).where(
                Entitlement.source_order_id == revoked_id)), "revoked")

    def test_invalid_and_simulated_callbacks_never_grant(self):
        now, order_id = datetime.now(timezone.utc), uuid4()
        trade_no = "ES" + order_id.hex[:18]
        with self.factory.begin() as session:
            session.add(Order(
                id=order_id, entitlement_email="invalid-pg@example.com",
                product_code=PRODUCT_CODE, currency="TWD", amount=199,
                pricing_code="regular", status="pending", created_at=now,
                expires_at=now + timedelta(hours=2), email_verified_at=now,
                provider_order_id=trade_no,
            ))

        with patch.dict(os.environ, STAGE_ENV), patch(
            "app.api.ecpay_return.get_session_factory", return_value=self.factory
        ), patch("app.api.ecpay_return.grant_paid_order") as grant:
            fields = {
                "MerchantID": STAGE_ENV["ECPAY_STAGE_MERCHANT_ID"],
                "MerchantTradeNo": trade_no, "TradeAmt": "199", "RtnCode": "1",
                "TradeNo": order_id.hex[:20], "PaymentType": "Credit_CreditCard",
                "PaymentDate": "2024/12/31 12:26:09", "SimulatePaid": "0",
            }

            def send(fields):
                async def receive():
                    return {"type": "http.request", "body": urlencode(fields).encode(),
                            "more_body": False}

                request = Request({
                    "type": "http", "method": "POST", "path": "/payments/ecpay/return",
                    "headers": [(b"content-type", b"application/x-www-form-urlencoded")],
                }, receive)
                return asyncio.run(receive_ecpay_stage_result(request))

            for changed, status in (({"MerchantID": "wrong"}, 400),
                                    ({"TradeAmt": "1"}, 409)):
                signed = {**fields, **changed}
                signed["CheckMacValue"] = check_mac_value(signed, get_stage_config())
                with self.assertRaises(HTTPException) as rejection:
                    send(signed)
                self.assertEqual(rejection.exception.status_code, status)

            bad_mac = {**fields, "CheckMacValue": "0" * 64}
            with self.assertRaises(HTTPException) as rejection:
                send(bad_mac)
            self.assertEqual(rejection.exception.status_code, 403)

            for changed in ({"SimulatePaid": "1"}, {"RtnCode": "10300066"}):
                signed = {**fields, **changed}
                signed["CheckMacValue"] = check_mac_value(signed, get_stage_config())
                self.assertEqual(send(signed).body, b"1|OK")
            grant.assert_not_called()

        with self.factory() as session:
            self.assertEqual(session.get(Order, order_id).status, "pending")
            self.assertEqual(session.scalar(select(func.count()).select_from(Entitlement).where(
                Entitlement.source_order_id == order_id)), 0)

    def test_concurrent_email_claim_redemption_is_one_time(self):
        now = datetime.now(timezone.utc)
        order_id = uuid4()
        with self.factory.begin() as session:
            session.add(Order(
                id=order_id, entitlement_email="claim-pg@example.com", product_code=PRODUCT_CODE,
                currency="TWD", amount=199, pricing_code="regular", status="paid",
                created_at=now, expires_at=now + timedelta(hours=2), paid_at=now,
                email_verified_at=now, provider_order_id="ES" + order_id.hex[:18],
                provider_trade_no=order_id.hex[:20], payment_environment="ecpay_stage",
                provider_payment_type="Credit_CreditCard", provider_paid_at=now,
            ))
            session.flush()
            session.add(Entitlement(
                source_order_id=order_id, product_code=PRODUCT_CODE,
                entitlement_email="claim-pg@example.com", status="active",
                activated_at=now, updated_at=now,
            ))
        with self.factory.begin() as session:
            token = issue_claim_if_eligible(session, "claim-pg@example.com",
                                            "127.0.0.1", now, b"isolated-test-rate-limit-key-32-bytes")
        self.assertIsNotNone(token)
        barrier = Event()

        def attempt():
            barrier.wait()
            with self.factory.begin() as session:
                return redeem_claim(session, token, now + timedelta(seconds=1))

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(attempt) for _ in range(2)]
            barrier.set()
            results = [future.result(timeout=20) for future in futures]
        self.assertEqual(sum(result is not None for result in results), 1)
        with self.factory() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(EmailClaimSession)), 1)
            self.assertIsNotNone(session.scalar(select(EmailClaimToken).where(
                EmailClaimToken.entitlement_id == session.scalar(select(Entitlement.id).where(
                    Entitlement.source_order_id == order_id))
            )).consumed_at)

    def test_concurrent_first_request_respects_email_cooldown(self):
        now = datetime.now(timezone.utc)
        key = "a" * 64
        start = Event()

        def attempt():
            start.wait()
            with self.factory.begin() as session:
                return _count_request(session, key, now, 3, EMAIL_MIN_INTERVAL)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(attempt) for _ in range(2)]
            start.set()
            results = [future.result(timeout=20) for future in futures]
        self.assertEqual(sorted(results), [False, True])

    def test_two_concurrent_claims_cannot_fill_one_remaining_slot_twice(self):
        now, order_id, entitlement_id = datetime.now(timezone.utc), uuid4(), uuid4()
        claims = [secrets.token_urlsafe(32), secrets.token_urlsafe(32)]
        with self.factory.begin() as session:
            session.add(Order(
                id=order_id, entitlement_email="device-pg@example.com", product_code=PRODUCT_CODE,
                currency="TWD", amount=199, pricing_code="regular", status="paid",
                created_at=now, expires_at=now + timedelta(hours=2), paid_at=now,
                email_verified_at=now, provider_order_id="ES" + order_id.hex[:18],
                provider_trade_no=order_id.hex[:20], payment_environment="ecpay_stage",
                provider_payment_type="Credit_CreditCard", provider_paid_at=now,
            ))
            session.flush()
            session.add(Entitlement(
                id=entitlement_id, source_order_id=order_id, product_code=PRODUCT_CODE,
                entitlement_email="device-pg@example.com", status="active",
                activated_at=now, updated_at=now,
            ))
            session.flush()
            for _ in range(2):
                session.add(AuthorizedDevice(
                    entitlement_id=entitlement_id, device_id=uuid4(),
                    credential_hash=hashlib.sha256(secrets.token_bytes(32)).hexdigest(),
                    registered_at=now, updated_at=now,
                    credential_expires_at=now + timedelta(days=30),
                ))
            for token in claims:
                session.add(EmailClaimSession(
                    entitlement_id=entitlement_id,
                    session_hash=hashlib.sha256(token.encode()).hexdigest(),
                    scope="device_claim", created_at=now,
                    expires_at=now + timedelta(minutes=10),
                ))
        start = Event()

        def attempt(token):
            start.wait()
            try:
                with self.factory.begin() as session:
                    register_device(session, token, uuid4(), now + timedelta(seconds=1))
                return "registered"
            except DeviceLimitReached:
                return "limited"

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(attempt, token) for token in claims]
            start.set()
            results = [future.result(timeout=20) for future in futures]
        self.assertEqual(sorted(results), ["limited", "registered"])
        with self.factory() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(AuthorizedDevice).where(
                AuthorizedDevice.entitlement_id == entitlement_id)), 3)
            self.assertEqual(session.scalar(select(func.count()).select_from(EmailClaimSession).where(
                EmailClaimSession.entitlement_id == entitlement_id,
                EmailClaimSession.consumed_at.is_not(None))), 1)

    def test_concurrent_renewal_is_idempotent_and_refund_cannot_be_reversed(self):
        now, order_id, entitlement_id = datetime.now(timezone.utc), uuid4(), uuid4()
        device_id, secret = uuid4(), secrets.token_urlsafe(32)
        with self.factory.begin() as session:
            session.add(Order(id=order_id, entitlement_email="renew-pg@example.com", product_code=PRODUCT_CODE,
                currency="TWD", amount=199, pricing_code="regular", status="paid",
                created_at=now, expires_at=now+timedelta(hours=2), paid_at=now, email_verified_at=now,
                provider_order_id="ES"+order_id.hex[:18], provider_trade_no=order_id.hex[:20],
                payment_environment="ecpay_stage", provider_payment_type="Credit_CreditCard", provider_paid_at=now))
            session.flush()
            session.add(Entitlement(id=entitlement_id, source_order_id=order_id, product_code=PRODUCT_CODE,
                entitlement_email="renew-pg@example.com", status="active", activated_at=now, updated_at=now))
            session.flush()
            session.add(AuthorizedDevice(entitlement_id=entitlement_id, device_id=device_id,
                credential_hash=hashlib.sha256(secret.encode()).hexdigest(), registered_at=now,
                updated_at=now, credential_expires_at=now+timedelta(days=1)))
        def renew():
            with self.factory.begin() as session:
                return renew_online_access(session, device_id, secret, now)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: renew(), range(8)))
        self.assertTrue(all(result is not None for result in results))
        self.assertEqual(len({result.credential_expires_at for result in results}), 1)
        self.assertTrue(all(result.occupied == 1 for result in results))
        with self.factory.begin() as session:
            session.get(Order, order_id).status = "refund_pending"
        self.assertIsNone(renew())
        with self.factory() as session:
            self.assertIsNone(verify_online_access(session, device_id, secret, now))
            self.assertEqual(session.scalar(select(func.count()).select_from(AuthorizedDevice).where(
                AuthorizedDevice.entitlement_id == entitlement_id)), 1)

    def test_concurrent_release_cooldown_and_registration_limit(self):
        now, order_id, entitlement_id = datetime.now(timezone.utc), uuid4(), uuid4()
        devices = [(uuid4(), secrets.token_urlsafe(32)) for _ in range(3)]
        releases = [secrets.token_urlsafe(32), secrets.token_urlsafe(32)]
        claim = secrets.token_urlsafe(32)
        with self.factory.begin() as session:
            session.add(Order(
                id=order_id, entitlement_email="release-pg@example.com", product_code=PRODUCT_CODE,
                currency="TWD", amount=199, pricing_code="regular", status="paid",
                created_at=now, expires_at=now + timedelta(hours=2), paid_at=now,
                email_verified_at=now, provider_order_id="ES" + order_id.hex[:18],
                provider_trade_no=order_id.hex[:20], payment_environment="ecpay_stage",
                provider_payment_type="Credit_CreditCard", provider_paid_at=now,
            ))
            session.flush()
            session.add(Entitlement(
                id=entitlement_id, source_order_id=order_id, product_code=PRODUCT_CODE,
                entitlement_email="release-pg@example.com", status="active",
                activated_at=now, updated_at=now,
            ))
            session.flush()
            for device_id, credential in devices:
                session.add(AuthorizedDevice(
                    entitlement_id=entitlement_id, device_id=device_id,
                    credential_hash=hashlib.sha256(credential.encode()).hexdigest(),
                    registered_at=now, updated_at=now,
                    credential_expires_at=now + timedelta(days=30),
                ))
            for proof in releases:
                session.add(EmailClaimSession(
                    entitlement_id=entitlement_id,
                    session_hash=hashlib.sha256(proof.encode()).hexdigest(),
                    scope="device_release", created_at=now,
                    expires_at=now + timedelta(minutes=10),
                ))
            session.add(EmailClaimSession(
                entitlement_id=entitlement_id,
                session_hash=hashlib.sha256(claim.encode()).hexdigest(),
                scope="device_claim", created_at=now,
                expires_at=now + timedelta(minutes=10),
            ))
        start = Event()

        def release_attempt(index):
            start.wait()
            try:
                with self.factory.begin() as session:
                    release_device(session, releases[index], devices[index][0], now)
                return "released"
            except ReleaseCooldown:
                return "cooldown"

        def register_attempt():
            start.wait()
            try:
                with self.factory.begin() as session:
                    register_device(session, claim, uuid4(), now + timedelta(seconds=1))
                return "registered"
            except DeviceLimitReached:
                return "limited"

        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(release_attempt, index) for index in range(2)]
            registration = pool.submit(register_attempt)
            start.set()
            self.assertEqual(sorted(future.result(timeout=20) for future in futures),
                             ["cooldown", "released"])
            registration_result = registration.result(timeout=20)
        self.assertIn(registration_result, ("limited", "registered"))
        with self.factory() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(AuthorizedDevice).where(
                AuthorizedDevice.entitlement_id == entitlement_id,
                AuthorizedDevice.revoked_at.is_(None))), 2 if registration_result == "limited" else 3)
            self.assertIsNotNone(session.get(Entitlement, entitlement_id).last_device_released_at)
            for device_id, credential in devices:
                if session.scalar(select(AuthorizedDevice.revoked_at).where(
                    AuthorizedDevice.entitlement_id == entitlement_id,
                    AuthorizedDevice.device_id == device_id)) is not None:
                    self.assertIsNone(verify_online_access(session, device_id, credential, now))
        if registration_result == "limited":
            with self.factory.begin() as session:
                register_device(session, claim, uuid4(), now + timedelta(seconds=2))
        with self.factory() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(AuthorizedDevice).where(
                AuthorizedDevice.entitlement_id == entitlement_id,
                AuthorizedDevice.revoked_at.is_(None))), 3)


    def test_production_concurrent_retry_and_operator_refund_rehearsal(self):
        import contextlib
        import io
        import json
        import tempfile
        from threading import Barrier
        from zoneinfo import ZoneInfo

        from app.api.checkout import create_stage_checkout
        from app.api.ecpay_return import receive_ecpay_production_result
        from app.api.orders import CreateOrderRequest, VerifyEmailRequest, create_order, verify_email
        from app.models import RefundEvent
        from app.services.ecpay_stage import get_payment_config
        from app.services.refund_reconcile import RefundEvidence
        from scripts import reconcile_refund
        from test_production_payment_candidate import CONTROLLED_KEY, PROD_ENV, controlled_environment
        from app.services.controlled_buyer import CONTROLLED_PURCHASE_KEY

        def concurrent(action, n=8):
            start = Barrier(n)
            def run():
                start.wait(timeout=15)
                return action()
            with ThreadPoolExecutor(max_workers=n) as pool:
                futures = [pool.submit(run) for _ in range(n)]
                return [f.result(timeout=25) for f in futures]

        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, PROD_ENV | controlled_environment("launch-pg@example.com"), clear=True))
            for module in ("app.api.orders", "app.api.checkout", "app.api.ecpay_return",
                           "app.services.entitlement_grant", "scripts.reconcile_refund"):
                stack.enter_context(patch(module + ".get_session_factory", return_value=self.factory))
            stack.enter_context(patch("app.api.orders.get_email_config", return_value=FixtureEmailConfig("synthetic","sender@example.com","https://dev.invalid")))
            delivery = stack.enter_context(patch("app.api.orders.send_verification_email"))
            stack.enter_context(patch("scripts.reconcile_refund.get_database_url",
                                      return_value=self.engine.url.render_as_string(hide_password=False)))

            request = CreateOrderRequest(email="launch-pg@example.com", idempotency_key=CONTROLLED_PURCHASE_KEY)
            auth = "Bearer " + CONTROLLED_KEY
            attempts = concurrent(lambda: create_order(request, auth))
            order_id = attempts[0].order_id
            self.assertEqual({item.order_id for item in attempts}, {order_id})
            # A second interpreter reopens the fixture and has no in-memory state.
            import subprocess
            import sys
            verify_restart = """
import os
import sys
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.api.orders import CreateOrderRequest, create_order
from app.services.email_delivery import EmailConfig as FixtureEmailConfig

engine = create_engine(os.environ["ENSOUND_3A_ISOLATED_POSTGRES_URL"])
try:
    with patch("app.api.orders.get_session_factory", return_value=sessionmaker(bind=engine)), \
         patch("app.api.orders.get_email_config", return_value=FixtureEmailConfig("synthetic","sender@example.com","https://dev.invalid")), \
         patch("app.api.orders.send_verification_email") as send:
        result = create_order(CreateOrderRequest.model_validate_json(sys.argv[1]), sys.argv[2])
        send.assert_not_called()
        print(result.order_id)
finally:
    engine.dispose()
"""
            child = subprocess.run(
                [sys.executable, "-c", verify_restart, request.model_dump_json(), auth],
                env={**os.environ, "ENSOUND_3A_ISOLATED_POSTGRES_URL":
                     self.engine.url.render_as_string(hide_password=False)},
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(child.returncode, 0, child.stderr)
            self.assertEqual(child.stdout.strip(), str(order_id))
            with self.assertRaises(HTTPException) as second_order:
                create_order(request.model_copy(update={"idempotency_key": uuid4()}), auth)
            self.assertEqual(second_order.exception.status_code, 403)
            delivery.assert_called_once()
            with self.assertRaises(HTTPException) as conflict:
                create_order(request.model_copy(update={"email": "other@example.com"}), auth)
            self.assertEqual(conflict.exception.status_code, 403)
            with self.factory() as session:
                self.assertEqual(session.scalar(select(func.count()).select_from(Order).where(
                    Order.purchase_key == request.idempotency_key)), 1)
            verify_email(VerifyEmailRequest(token=delivery.call_args.args[1]))
            def issue_once():
                try:
                    return create_stage_checkout(order_id, authorization=auth)
                except HTTPException as exc:
                    return exc.status_code
            results = concurrent(issue_once)
            forms = [form for form in results if not isinstance(form, int)]
            self.assertEqual(len(forms), 1)
            self.assertEqual(results.count(409), 7)
            self.assertEqual(forms[0].fields["MerchantTradeNo"][:2], "EP")

            config = get_payment_config()
            now = datetime.now(timezone.utc)
            provider_paid_at = now - timedelta(days=19)
            fields = {
                "MerchantID": config.merchant_id, "MerchantTradeNo": forms[0].fields["MerchantTradeNo"],
                "TradeAmt": str(attempts[0].amount), "TradeNo": "SyntheticProdPG1",
                "RtnCode": "1", "PaymentType": "Credit_CreditCard", "SimulatePaid": "0",
                "PaymentDate": provider_paid_at.astimezone(ZoneInfo("Asia/Taipei")).strftime("%Y/%m/%d %H:%M:%S"),
            }
            fields["CheckMacValue"] = check_mac_value(fields, config)
            def confirm_payment():
                async def receive():
                    return {"type": "http.request", "body": urlencode(fields).encode(), "more_body": False}
                req = Request({"type": "http", "method": "POST",
                               "headers": [(b"content-type", b"application/x-www-form-urlencoded")]}, receive)
                return asyncio.run(receive_ecpay_production_result(req)).body
            with patch.dict(os.environ, {
                "ECPAY_PRODUCTION_CHECKOUT_ENABLED": "0",
                "ENSOUND_PRODUCTION_CONTROLLED_BUYER_EXPIRES_AT": "2000-01-01T00:00:00+00:00",
            }):
                self.assertEqual(concurrent(confirm_payment), [b"1|OK"] * 8)
            with self.factory.begin() as session:
                order = session.get(Order, order_id)
                self.assertEqual((order.status, order.payment_environment), ("paid", config.environment))
                self.assertEqual(session.scalar(select(func.count()).select_from(Entitlement).where(
                    Entitlement.source_order_id == order_id)), 1)
                entitlement = session.scalar(select(Entitlement).where(Entitlement.source_order_id == order_id))
                device = self._synthetic_refund_device(session, entitlement.id, now)

            def access_status():
                with self.factory() as session:
                    return verify_online_access(session, device[0], device[1], now)

            evidence = RefundEvidence(
                order_id=order_id, merchant_id=config.merchant_id,
                merchant_trade_no=fields["MerchantTradeNo"], provider_trade_no=fields["TradeNo"],
                amount=attempts[0].amount, currency="TWD", reference="synthetic-request-001",
                outcome="pending", requested_at=now - timedelta(days=18), evidence_at=now - timedelta(days=18),
            )
            with tempfile.TemporaryDirectory() as folder:
                evidence_path = Path(folder) / "evidence.json"
                def operate(item=None, apply=False, followups=False):
                    args = ["refund", "--expected-host", "127.0.0.1", "--expected-database", TEST_DATABASE]
                    if followups:
                        args += ["--follow-ups"]
                    else:
                        evidence_path.write_text(item.model_dump_json(), encoding="utf-8")
                        args += ["--actor", "synthetic_operator", "--evidence", str(evidence_path)]
                        if apply:
                            args += ["--apply"]
                    log = io.StringIO()
                    with patch("sys.argv", args), contextlib.redirect_stdout(log):
                        status = reconcile_refund.main()
                    return status, json.loads(log.getvalue())

                self.assertEqual(operate(evidence), (0, {"result": "eligible_dry_run"}))
                with self.factory() as session:
                    self.assertEqual(session.get(Order, order_id).status, "paid")
                    self.assertEqual(session.scalar(select(func.count()).select_from(RefundEvent)), 0)
                for changes in ({"amount": 1}, {"merchant_id": "123"}, {"provider_trade_no": "Other"},
                                {"requested_at": now - timedelta(days=10), "evidence_at": now}):
                    self.assertEqual(operate(evidence.model_copy(update=changes), apply=True)[0], 1)
                self.assertEqual(operate(evidence, apply=True), (0, {"result": "refund_pending"}))
                self.assertIsNone(access_status())
                self.assertEqual(operate(followups=True), (0, {"manual_follow_up_order_ids": [str(order_id)]}))
                for outcome in ("failed", "uncertain"):
                    item = evidence.model_copy(update={"outcome": outcome, "reference": outcome, "evidence_at": now})
                    self.assertEqual(operate(item, apply=True), (0, {"result": "refund_pending"}))
                    self.assertIsNone(access_status())
                confirmed = evidence.model_copy(update={
                    "outcome": "confirmed", "reference": "provider-confirmed-001", "evidence_at": now,
                })
                self.assertEqual(operate(confirmed, apply=True), (0, {"result": "refunded"}))
                self.assertEqual(operate(confirmed, apply=True), (0, {"result": "already_recorded"}))
                self.assertEqual(operate(confirmed.model_copy(update={"outcome": "uncertain"}), apply=True)[0], 1)
                self.assertIsNone(access_status())
                self.assertEqual(confirm_payment(), b"1|OK")
                self.assertEqual(operate(followups=True), (0, {"manual_follow_up_order_ids": []}))
            with self.factory() as session:
                audit = session.scalars(select(RefundEvent).where(RefundEvent.order_id == order_id)).all()
                self.assertEqual({event.outcome for event in audit}, {"pending", "failed", "uncertain", "confirmed"})
                self.assertEqual(len(audit), 4)
                self.assertTrue(all(event.actor == "synthetic_operator" and len(event.evidence_digest) == 64
                                    and event.requested_at <= event.evidence_at <= event.recorded_at for event in audit))
                entitlement = session.scalar(select(Entitlement).where(Entitlement.source_order_id == order_id))
                self.assertEqual(entitlement.status, "revoked")
                self.assertEqual(entitlement.revocation_reason, "provider_refund_confirmed")

    def test_profile_migration_and_controlled_metadata_write(self):
        from app.dev_profile_window import profile_transaction
        from app.services.device_access import update_device_profile
        self.assertTrue(self.profile_migration_preserved)
        now, oid, eid = datetime.now(timezone.utc), uuid4(), uuid4()
        with self.factory.begin() as session:
            session.add(Order(id=oid, entitlement_email="profile-pg@example.com", product_code=PRODUCT_CODE,
                currency="TWD", amount=199, pricing_code="regular", status="paid",
                created_at=now, expires_at=now+timedelta(hours=2), paid_at=now, email_verified_at=now,
                provider_order_id="ES"+oid.hex[:18], provider_trade_no=oid.hex[:20], payment_environment="ecpay_stage",
                provider_payment_type="Credit_CreditCard", provider_paid_at=now))
            session.flush()
            session.add(Entitlement(id=eid, source_order_id=oid, product_code=PRODUCT_CODE,
                entitlement_email="profile-pg@example.com", status="active", activated_at=now, updated_at=now))
            session.flush()
            devices = [self._synthetic_refund_device(session,eid,now) for _ in range(3)]
        ro = create_engine(self.engine.url, connect_args={"options":"-c default_transaction_read_only=on"})
        self.addCleanup(ro.dispose)
        factory = sessionmaker(bind=ro)
        scope = (eid, frozenset(d[0] for d in devices[:2]), now, now+timedelta(hours=1))
        name = {"device_type":"ipad","browser_name":"safari","nickname":"My iPad"}
        with patch("app.dev_profile_window._scope",return_value=scope):
            with self.assertRaises(ValueError):
                with profile_transaction(factory,*devices[2]): self.fail("outside device scope")
            with self.assertRaises(ValueError):
                with profile_transaction(factory,devices[0][0],devices[1][1]): self.fail("wrong credential")
            with profile_transaction(factory,*devices[0]) as session:
                access = update_device_profile(session,*devices[0],now,name)
                self.assertEqual(access.occupied,3)
                self.assertTrue(any(r["current"] and r["nickname"]=="My iPad" for r in access.devices))
        with factory.begin() as session:
            self.assertEqual(session.scalar(text("SHOW transaction_read_only")), "on")
            self.assertEqual(session.scalar(text("SHOW default_transaction_read_only")), "on")
            self.assertEqual(verify_online_access(session,*devices[0],now).credential_expires_at,now+timedelta(days=1))
            self.assertEqual(verify_online_access(session,*devices[1],now).occupied,3)

    def test_controlled_device_window_with_read_only_default(self):
        from app.dev_device_window import device_transaction
        from app.services.email_claim import issue_release_if_eligible, redeem_release_claim
        now, order_id, entitlement_id = datetime.now(timezone.utc), uuid4(), uuid4()
        email = "window-pg@example.com"
        with self.factory.begin() as session:
            session.add(Order(
                id=order_id, entitlement_email=email, product_code=PRODUCT_CODE,
                currency="TWD", amount=199, pricing_code="regular", status="paid",
                created_at=now, expires_at=now + timedelta(hours=2), paid_at=now,
                email_verified_at=now, provider_order_id="ES" + order_id.hex[:18],
                provider_trade_no=order_id.hex[:20], payment_environment="ecpay_stage",
                provider_payment_type="Credit_CreditCard", provider_paid_at=now,
            ))
            session.flush()
            session.add(Entitlement(id=entitlement_id, source_order_id=order_id,
                product_code=PRODUCT_CODE, entitlement_email=email, status="active",
                activated_at=now, updated_at=now))
            session.flush()
            devices = [self._synthetic_refund_device(session, entitlement_id, now) for _ in range(3)]
        ro = create_engine(self.engine.url, connect_args={"options": "-c default_transaction_read_only=on"})
        self.addCleanup(ro.dispose)
        factory = sessionmaker(bind=ro)
        scope = (entitlement_id, devices[0][0], now)
        key = b"synthetic-rate-limiter-key-for-local-tests"
        with patch("app.dev_device_window._scope", return_value=scope):
            with self.assertRaises(ValueError):
                with device_transaction(factory, "release_request", email="other@example.com"):
                    self.fail("wrong mailbox")
            with device_transaction(factory, "release_request", email=email) as session:
                token = issue_release_if_eligible(session, email, "local", now, key)
                self.assertIsNotNone(token)
            with self.assertRaises(ValueError):
                with device_transaction(factory, "release_request", email=email):
                    self.fail("duplicate issuance")
            with self.assertRaises(ValueError):
                with device_transaction(factory, "claim_request", email=email):
                    self.fail("claim before release")
            with device_transaction(factory, "release_redeem", credential=token) as session:
                proof = redeem_release_claim(session, token, now)
                self.assertIsNotNone(proof)
            with self.assertRaises(ValueError):
                with device_transaction(factory, "release_device", credential=proof, device_id=devices[1][0]):
                    self.fail("wrong device")
            with device_transaction(factory, "release_device", credential=proof, device_id=devices[0][0]) as session:
                release_device(session, proof, devices[0][0], now)
            # Shared resend interval applies even after the release.
            with device_transaction(factory, "claim_request", email=email) as session:
                token = issue_claim_if_eligible(session, email, "local", now + timedelta(minutes=11), key)
                self.assertIsNotNone(token)
            with device_transaction(factory, "claim_redeem", credential=token) as session:
                claim = redeem_claim(session, token, now + timedelta(minutes=11))
                self.assertIsNotNone(claim)
            with self.assertRaises(ValueError):
                with device_transaction(factory, "claim_device", credential=claim, device_id=devices[1][0]):
                    self.fail("existing device rotation")
            replacement = uuid4()
            with device_transaction(factory, "claim_device", credential=claim, device_id=replacement) as session:
                registered = register_device(session, claim, replacement, now + timedelta(minutes=11))
            with self.assertRaises(ValueError):
                with device_transaction(factory, "claim_request", email=email):
                    self.fail("window must close after replacement")
        with factory.begin() as session:
            self.assertEqual(session.scalar(text("SHOW transaction_read_only")), "on")
            self.assertEqual(session.scalar(text("SHOW default_transaction_read_only")), "on")
            self.assertIsNotNone(verify_online_access(session, replacement, registered.credential, now + timedelta(minutes=11)))
            self.assertIsNone(verify_online_access(session, *devices[0], now))
            for device in devices[1:]:
                self.assertIsNotNone(verify_online_access(session, *device, now))
            self.assertEqual(session.scalar(select(func.count()).select_from(AuthorizedDevice).where(
                AuthorizedDevice.entitlement_id == entitlement_id, AuthorizedDevice.revoked_at.is_(None))), 3)

    def _synthetic_refund_device(self, session, entitlement_id, now):
        device_id, credential = uuid4(), secrets.token_urlsafe(32)
        session.add(AuthorizedDevice(
            entitlement_id=entitlement_id, device_id=device_id,
            credential_hash=hashlib.sha256(credential.encode()).hexdigest(),
            registered_at=now, updated_at=now, credential_expires_at=now + timedelta(days=1),
        ))
        return device_id, credential


class IsolatedPostgresFixtureSafetyTests(unittest.TestCase):
    def test_rejects_non_test_url_and_connection_options(self):
        good = f"postgresql+psycopg://{TEST_ROLE}:fake@127.0.0.1:{TEST_PORT}/{TEST_DATABASE}"
        self.assertEqual(_validated_test_url(good).database, TEST_DATABASE)
        for bad in (
            good.replace("127.0.0.1", "render.example.com"),
            good.replace(TEST_DATABASE, "development"),
            good.replace(TEST_ROLE, "postgres"),
            good + "?host=render.example.com",
            good.replace("postgresql+psycopg", "postgresql"),
            good.replace(f":{TEST_PORT}/", "/"),
            good.replace(f":{TEST_PORT}/", ":55433/"),
        ):
            with self.subTest(case=bad.rsplit("@", 1)[-1]), self.assertRaises(ValueError):
                _validated_test_url(bad)

    def test_rejects_non_local_or_wrong_database_identity(self):
        connection = Mock()
        for identity in (
            ("development", TEST_ROLE, "127.0.0.1", "public", TEST_PORT),
            (TEST_DATABASE, "postgres", "127.0.0.1", "public", TEST_PORT),
            (TEST_DATABASE, TEST_ROLE, "10.0.0.1", "public", TEST_PORT),
            (TEST_DATABASE, TEST_ROLE, "127.0.0.1", "other", TEST_PORT),
            (TEST_DATABASE, TEST_ROLE, "127.0.0.1", "public", 55433),
        ):
            connection.execute.return_value.one.return_value = identity
            with self.subTest(identity=identity), self.assertRaises(ValueError):
                _assert_local_test_connection(connection)
        for address in ("127.0.0.1", "127.0.0.1/32", "::1", "::1/128"):
            connection.execute.return_value.one.return_value = (
                TEST_DATABASE, TEST_ROLE, address, "public", TEST_PORT
            )
            with self.subTest(address=address):
                _assert_local_test_connection(connection)
        for address in (None, "", "not-an-address", "127.0.0.1/24",
                        "::1/64", "127.0.0.2/32", "10.0.0.1/32", "2001:db8::1/128"):
            connection.execute.return_value.one.return_value = (
                TEST_DATABASE, TEST_ROLE, address, "public", TEST_PORT
            )
            with self.subTest(address=address), self.assertRaises(ValueError):
                _assert_local_test_connection(connection)


if __name__ == "__main__":
    unittest.main()

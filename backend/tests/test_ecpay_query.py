from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, parse_qs
from unittest.mock import patch, MagicMock
import unittest

from app.services.ecpay_stage import StageConfig, check_mac_value
from app.services.ecpay_query import query_stage_order

class StageInquiryTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.config = StageConfig("3002607", "0123456789ABCDEF", "FEDCBA9876543210", "https://dev.invalid/pay")
        self.order = SimpleNamespace(payment_environment="ecpay_stage", checkout_merchant_id="3002607",
            provider_order_id="ESsynthetic", checkout_started_at=self.now-timedelta(minutes=11), amount=199)

    def test_wait_and_reject_cross_environment(self):
        with patch("app.services.ecpay_query.build_opener") as net:
            self.order.checkout_started_at = self.now - timedelta(minutes=9)
            self.assertEqual(query_stage_order(self.order,self.config,self.now),"wait")
            self.order.payment_environment = "ecpay_production"
            with self.assertRaises(ValueError): query_stage_order(self.order,self.config,self.now)
            net.assert_not_called()

    def test_signed_provider_states_never_write_or_grant(self):
        for status, expected in [("0","unpaid"),("1","paid_provider"),("10200095","not_established"),("bad","unknown")]:
            with self.subTest(status=status), patch("app.services.ecpay_query.build_opener") as net:
                response = {"MerchantID":"3002607","MerchantTradeNo":"ESsynthetic","TradeAmt":"199","TradeStatus":status}
                response["CheckMacValue"] = check_mac_value(response,self.config)
                net.return_value.open.return_value.__enter__.return_value.read.return_value = urlencode(response).encode()
                self.assertEqual(query_stage_order(self.order,self.config,self.now),expected)
                req = net.return_value.open.call_args.args[0]
                self.assertEqual(req.full_url,"https://payment-stage.ecpay.com.tw/Cashier/QueryTradeInfo/V5")
                self.assertEqual(parse_qs(req.data.decode())["MerchantTradeNo"],["ESsynthetic"])
                self.assertEqual(net.return_value.open.call_count,1)

    def test_forged_or_mismatched_response_and_timeout(self):
        for change in [{"CheckMacValue":"FORGED"},{"TradeAmt":"1"},{"MerchantTradeNo":"ESother"},{"MerchantID":"2000132"}]:
            with self.subTest(change=change), patch("app.services.ecpay_query.build_opener") as net:
                response = {"MerchantID":"3002607","MerchantTradeNo":"ESsynthetic","TradeAmt":"199","TradeStatus":"1"}
                response.update(change)
                if "CheckMacValue" not in change: response["CheckMacValue"] = check_mac_value(response,self.config)
                net.return_value.open.return_value.__enter__.return_value.read.return_value = urlencode(response).encode()
                self.assertEqual(query_stage_order(self.order,self.config,self.now),"unknown")
        with patch("app.services.ecpay_query.build_opener") as net:
            net.return_value.open.side_effect = TimeoutError()
            self.assertEqual(query_stage_order(self.order,self.config,self.now),"unknown")
            self.assertEqual(net.return_value.open.call_count,1)

    def test_inquiry_endpoint_requires_scope_and_exact_operator_key(self):
        from app.api.checkout import stage_inquiry
        from fastapi import HTTPException
        from uuid import uuid4
        with patch("app.dev_e2e.configured_scope", return_value=None), patch(
                "app.api.checkout.get_payment_config", return_value=self.config), patch(
                "app.api.checkout.get_session_factory") as db:
            with self.assertRaises(HTTPException) as denied:
                stage_inquiry(uuid4(), "synthetic")
            self.assertEqual(denied.exception.status_code,403)
            db.assert_not_called()
        scope = SimpleNamespace(key="synthetic-operator",purchase_key=uuid4())
        with patch("app.dev_e2e.configured_scope", return_value=scope), patch(
                "app.api.checkout.get_payment_config", return_value=self.config), patch(
                "app.api.checkout.get_session_factory") as db:
            with self.assertRaises(HTTPException) as denied:
                stage_inquiry(uuid4(), "wrong")
            self.assertEqual(denied.exception.status_code,403)
            db.assert_not_called()

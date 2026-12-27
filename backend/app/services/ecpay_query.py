"""Read-only Stage operator inquiry. No payment, reissue or entitlement writes."""
import hmac
from datetime import datetime, timezone, timedelta
from urllib.parse import parse_qsl, urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler

from app.services.ecpay_stage import STAGE_ENVIRONMENT, StageConfig, check_mac_value


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def query_stage_order(order, config: StageConfig, now: datetime) -> str:
    if (config.environment != STAGE_ENVIRONMENT or config.merchant_id not in {"3002607", "2000132"}
            or order.payment_environment != STAGE_ENVIRONMENT
            or order.checkout_merchant_id != config.merchant_id or not order.provider_order_id
            or not order.checkout_started_at):
        raise ValueError("Inquiry unavailable")
    started = order.checkout_started_at
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    if now - started < timedelta(minutes=10):
        return "wait"
    fields = {"MerchantID": config.merchant_id, "MerchantTradeNo": order.provider_order_id,
              "TimeStamp": str(int(now.timestamp()))}
    fields["CheckMacValue"] = check_mac_value(fields, config)
    request = Request("https://payment-stage.ecpay.com.tw/Cashier/QueryTradeInfo/V5",
                      data=urlencode(fields).encode(), method="POST",
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with build_opener(_NoRedirect()).open(request, timeout=10) as response:
            raw = response.read(16385)
        if len(raw) > 16384:
            return "unknown"
        pairs = parse_qsl(raw.decode("utf-8"), keep_blank_values=True, strict_parsing=True, max_num_fields=80)
        data = dict(pairs)
        if len(pairs) != len(data) or not hmac.compare_digest(data.get("CheckMacValue", ""), check_mac_value(data, config)):
            return "unknown"
        if data.get("MerchantID") != config.merchant_id or data.get("MerchantTradeNo") != order.provider_order_id:
            return "unknown"
        status = data.get("TradeStatus")
        if status == "10200095":
            # An old form might still be present in a browser. No automatic reissue.
            return "not_established" if data.get("TradeAmt") in (None, "", "0", str(order.amount)) else "unknown"
        if data.get("TradeAmt") != str(order.amount):
            return "unknown"
        return {"0": "unpaid", "1": "paid_provider"}.get(status, "unknown")
    except (OSError, ValueError, UnicodeError):
        return "unknown"

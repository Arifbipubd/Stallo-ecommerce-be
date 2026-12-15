"""
SSLCommerz payment gateway helpers (initiate session + validate transaction).

Credentials live in env: SSLCOMMERZ_STORE_ID, SSLCOMMERZ_STORE_PASSWD.
Set SSLCOMMERZ_IS_SANDBOX=true for the sandbox hosts (default when unset in DEBUG).
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal

from django.conf import settings

logger = logging.getLogger(__name__)


class SslcommerzError(Exception):
    """Gateway refused the session or returned an unexpected payload."""

    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


def configured() -> bool:
    return bool(settings.SSLCOMMERZ_STORE_ID and settings.SSLCOMMERZ_STORE_PASSWD)


def _gateway_base() -> str:
    if settings.SSLCOMMERZ_IS_SANDBOX:
        return "https://sandbox.sslcommerz.com"
    return "https://securepay.sslcommerz.com"


def _api_public_url() -> str:
    return (settings.API_PUBLIC_URL or "").rstrip("/")


def _site_public_url() -> str:
    return (settings.SITE_PUBLIC_URL or "").rstrip("/")


def initiate_payment(order) -> str:
    """
    Open a payment session for `order` and return the GatewayPageURL to redirect the customer to.
    Raises SslcommerzError when credentials are missing or SSLCommerz rejects the request.
    """
    if not configured():
        raise SslcommerzError("Online payment is not configured yet. Please pay cash on delivery, or call us.")

    api_base = _api_public_url()
    if not api_base:
        raise SslcommerzError("API_PUBLIC_URL is not set — cannot build SSLCommerz callback URLs.")

    amount = f"{Decimal(order.total):.2f}"
    payload = {
        "store_id": settings.SSLCOMMERZ_STORE_ID,
        "store_passwd": settings.SSLCOMMERZ_STORE_PASSWD,
        "total_amount": amount,
        "currency": "BDT",
        "tran_id": order.public_id,
        "product_category": "food",
        "product_name": f"Stallo order {order.public_id}",
        "product_profile": "general",
        "success_url": f"{api_base}/api/payments/sslcommerz/success/",
        "fail_url": f"{api_base}/api/payments/sslcommerz/fail/",
        "cancel_url": f"{api_base}/api/payments/sslcommerz/cancel/",
        "ipn_url": f"{api_base}/api/payments/sslcommerz/ipn/",
        "cus_name": order.customer_name[:50],
        "cus_email": (order.email or "noreply@stallofriedchicken.com")[:50],
        "cus_phone": order.phone[:20],
        "cus_add1": (
            order.address
            or (order.outlet.name if order.outlet_id else "")
            or "Dhaka"
        )[:50],
        "cus_city": "Dhaka",
        "cus_country": "Bangladesh",
        "shipping_method": "NO",
        "num_of_item": str(max(1, order.items.count())),
        "value_a": order.public_id,
    }

    url = f"{_gateway_base()}/gwprocess/v4/api.php"
    body = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        logger.exception("SSLCommerz initiate HTTP error for %s", order.public_id)
        raise SslcommerzError("Could not start online payment. Please try again, or choose cash on delivery.") from exc
    except urllib.error.URLError as exc:
        logger.exception("SSLCommerz initiate network error for %s", order.public_id)
        raise SslcommerzError("Could not reach the payment gateway. Please try again in a moment.") from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.error("SSLCommerz initiate returned non-JSON: %s", raw[:300])
        raise SslcommerzError("Payment gateway returned an unexpected response.") from exc

    if str(data.get("status", "")).upper() != "SUCCESS" or not data.get("GatewayPageURL"):
        reason = data.get("failedreason") or data.get("failedReason") or "session rejected"
        logger.error("SSLCommerz initiate failed for %s: %s", order.public_id, reason)
        raise SslcommerzError(f"Could not start online payment ({reason}).")

    sessionkey = data.get("sessionkey") or ""
    if sessionkey:
        order.ssl_sessionkey = sessionkey[:100]
        order.save(update_fields=["ssl_sessionkey", "updated_at"])

    return data["GatewayPageURL"]


def validate_payment(val_id: str) -> dict:
    """Ask SSLCommerz whether `val_id` is a successful payment. Returns the JSON payload."""
    if not configured():
        raise SslcommerzError("Online payment is not configured.")
    query = urllib.parse.urlencode(
        {
            "val_id": val_id,
            "store_id": settings.SSLCOMMERZ_STORE_ID,
            "store_passwd": settings.SSLCOMMERZ_STORE_PASSWD,
            "format": "json",
        }
    )
    url = f"{_gateway_base()}/validator/api/validationserverAPI.php?{query}"
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
    except (urllib.error.HTTPError, urllib.error.URLError) as exc:
        logger.exception("SSLCommerz validate failed for val_id=%s", val_id)
        raise SslcommerzError("Could not verify payment with the gateway.") from exc
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SslcommerzError("Payment verification returned an unexpected response.") from exc


def mark_order_paid(order, *, val_id: str = "", amount: str = "") -> bool:
    """
    Mark an SSL order paid after validation. Returns True when this call newly marked it paid
    (so the caller can send emails once). Idempotent.
    """
    from .models import Order

    if order.payment_method != Order.Payment.SSL:
        return False
    if order.payment_status == Order.PaymentStatus.PAID:
        return False

    # Amount check when the gateway sent one (ignore float noise by comparing as Decimal).
    if amount:
        try:
            paid = Decimal(str(amount))
            expected = Decimal(order.total)
            if abs(paid - expected) > Decimal("0.5"):
                logger.error(
                    "SSLCommerz amount mismatch for %s: paid=%s expected=%s",
                    order.public_id,
                    paid,
                    expected,
                )
                return False
        except Exception:
            logger.exception("SSLCommerz amount parse failed for %s", order.public_id)
            return False

    order.payment_status = Order.PaymentStatus.PAID
    # Revive a shell abandoned at the gateway, then paid via IPN.
    if order.status in (Order.Status.CANCELLED, Order.Status.UNFINISHED):
        order.status = Order.Status.PENDING
    if val_id:
        order.ssl_val_id = val_id[:100]
    order.save(update_fields=["payment_status", "status", "ssl_val_id", "updated_at"])
    return True


def mark_order_failed(order) -> bool:
    """
    Customer left SSLCommerz without paying (cancel / fail / expired).
    Mark payment failed and status Unfinished so it is not a live kitchen ticket.
    Notifies ORDERS_NOTIFY_EMAIL once (not the customer confirmation mail).
    Returns True when this call newly marked the order unfinished.
    """
    from .models import Order

    if order.payment_method != Order.Payment.SSL:
        return False
    if order.payment_status == Order.PaymentStatus.PAID:
        return False
    if order.status == Order.Status.UNFINISHED and order.payment_status == Order.PaymentStatus.FAILED:
        return False
    order.payment_status = Order.PaymentStatus.FAILED
    order.status = Order.Status.UNFINISHED
    order.save(update_fields=["payment_status", "status", "updated_at"])
    try:
        from .emails import send_unfinished_order_email

        send_unfinished_order_email(order)
    except Exception:
        logger.exception("Failed unfinished-order email for %s", order.public_id)
    return True


def expire_stale_ssl_orders(minutes: int | None = None) -> int:
    """
    Close SSL shells that stayed Pending + Unpaid because the customer closed the
    gateway tab (no cancel/fail/IPN). Safe to call often from admin list/alerts.
    Late IPN can still revive via mark_order_paid. Emails kitchen once per order.
    """
    from datetime import timedelta

    from django.conf import settings
    from django.utils import timezone

    from .models import Order

    window = minutes if minutes is not None else int(getattr(settings, "SSL_PAYMENT_TIMEOUT_MINUTES", 30))
    if window < 1:
        return 0
    cutoff = timezone.now() - timedelta(minutes=window)
    stale = list(
        Order.objects.filter(
            payment_method=Order.Payment.SSL,
            payment_status=Order.PaymentStatus.UNPAID,
            status=Order.Status.PENDING,
            created_at__lt=cutoff,
        ).prefetch_related("items").select_related("outlet")
    )
    if not stale:
        return 0
    now = timezone.now()
    Order.objects.filter(pk__in=[o.pk for o in stale]).update(
        payment_status=Order.PaymentStatus.FAILED,
        status=Order.Status.UNFINISHED,
        updated_at=now,
    )
    from .emails import send_unfinished_order_email

    for order in stale:
        order.payment_status = Order.PaymentStatus.FAILED
        order.status = Order.Status.UNFINISHED
        try:
            send_unfinished_order_email(order)
        except Exception:
            logger.exception("Failed unfinished-order email for %s", order.public_id)
    return len(stale)


def frontend_redirect(path: str, **params) -> str:
    """Build an absolute storefront URL, e.g. /checkout/success?order=ST-XXXXXX."""
    base = _site_public_url() or "http://localhost:3000"
    qs = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None and v != ""})
    return f"{base}{path}" + (f"?{qs}" if qs else "")

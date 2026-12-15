"""SSLCommerz browser + IPN callback views."""

from __future__ import annotations

import logging

from django.http import HttpResponse, HttpResponseRedirect
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import sslcommerz
from .models import Order

logger = logging.getLogger(__name__)


def _payload(request):
    """SSLCommerz may POST form fields; some environments fall back to GET."""
    if request.method == "POST" and request.POST:
        return request.POST
    return request.GET


def _find_order(data) -> Order | None:
    tran_id = (data.get("tran_id") or data.get("value_a") or "").strip()
    if not tran_id:
        return None
    return Order.objects.filter(public_id=tran_id, payment_method=Order.Payment.SSL).first()


def _confirm_paid(order: Order, data) -> bool:
    """Validate with SSLCommerz and mark paid. Returns True if newly paid (emails should fire)."""
    val_id = (data.get("val_id") or "").strip()
    amount = str(data.get("amount") or data.get("currency_amount") or "")
    status = str(data.get("status") or "").upper()

    # Prefer the validation API whenever we have a val_id (success redirect + IPN).
    if val_id:
        try:
            verified = sslcommerz.validate_payment(val_id)
        except sslcommerz.SslcommerzError:
            logger.exception("SSL validate failed for %s", order.public_id)
            return False
        vstatus = str(verified.get("status") or "").upper()
        if vstatus not in ("VALID", "VALIDATED"):
            logger.warning("SSL validate rejected %s: %s", order.public_id, vstatus)
            return False
        amount = str(verified.get("amount") or amount)
        if verified.get("tran_id") and verified["tran_id"] != order.public_id:
            logger.error("SSL tran_id mismatch for %s: %s", order.public_id, verified.get("tran_id"))
            return False
        val_id = str(verified.get("val_id") or val_id)
        return sslcommerz.mark_order_paid(order, val_id=val_id, amount=amount)

    # Rare: IPN without val_id but status already VALID — still require amount match.
    if status in ("VALID", "VALIDATED"):
        return sslcommerz.mark_order_paid(order, val_id="", amount=amount)
    return False


def _send_paid_emails(order: Order) -> None:
    from .emails import send_order_emails

    try:
        send_order_emails(order)
    except Exception:
        logger.exception("Failed sending emails after SSL payment %s", order.public_id)


@csrf_exempt
@require_http_methods(["GET", "POST"])
def ssl_success(request):
    data = _payload(request)
    order = _find_order(data)
    if not order:
        return HttpResponseRedirect(sslcommerz.frontend_redirect("/checkout/payment-failed"))

    newly_paid = _confirm_paid(order, data)
    if newly_paid:
        _send_paid_emails(order)

    if order.payment_status == Order.PaymentStatus.PAID:
        return HttpResponseRedirect(
            sslcommerz.frontend_redirect("/checkout/success", order=order.public_id, total=str(order.total))
        )
    sslcommerz.mark_order_failed(order)
    return HttpResponseRedirect(
        sslcommerz.frontend_redirect("/checkout/payment-failed", order=order.public_id)
    )


@csrf_exempt
@require_http_methods(["GET", "POST"])
def ssl_fail(request):
    data = _payload(request)
    order = _find_order(data)
    if order:
        sslcommerz.mark_order_failed(order)
        return HttpResponseRedirect(
            sslcommerz.frontend_redirect("/checkout/payment-failed", order=order.public_id)
        )
    return HttpResponseRedirect(sslcommerz.frontend_redirect("/checkout/payment-failed"))


@csrf_exempt
@require_http_methods(["GET", "POST"])
def ssl_cancel(request):
    data = _payload(request)
    order = _find_order(data)
    if order:
        sslcommerz.mark_order_failed(order)
        return HttpResponseRedirect(
            sslcommerz.frontend_redirect("/checkout/payment-cancelled", order=order.public_id)
        )
    return HttpResponseRedirect(sslcommerz.frontend_redirect("/checkout/payment-cancelled"))


@csrf_exempt
@require_http_methods(["POST", "GET"])
def ssl_abandon(request):
    """
    Storefront calls this when the customer hits the browser Back button from SSLCommerz
    (no cancel callback). Same outcome as ssl_cancel: Unfinished + kitchen email.
    Accepts JSON, form POST, or GET ?order= (sendBeacon / keepalive friendly).
    """
    import json

    from django.http import JsonResponse

    order_id = ""
    if request.method == "POST":
        raw = (request.body or b"").decode("utf-8", errors="ignore").strip()
        if raw:
            try:
                body = json.loads(raw)
                if isinstance(body, dict):
                    order_id = str(body.get("order") or body.get("tran_id") or "").strip()
            except Exception:
                order_id = ""
        if not order_id:
            order_id = (request.POST.get("order") or request.POST.get("tran_id") or "").strip()
    if not order_id:
        order_id = (request.GET.get("order") or request.GET.get("tran_id") or "").strip()
    if not order_id:
        return JsonResponse({"detail": "Missing order id.", "abandoned": False}, status=400)

    order = Order.objects.filter(public_id=order_id, payment_method=Order.Payment.SSL).first()
    if not order:
        return JsonResponse({"detail": "Order not found.", "abandoned": False}, status=404)

    newly = sslcommerz.mark_order_failed(order)
    order.refresh_from_db()
    return JsonResponse(
        {
            "order": order.public_id,
            "abandoned": newly,
            "status": order.status,
            "payment_status": order.payment_status,
        }
    )


@csrf_exempt
@require_http_methods(["POST", "GET"])
def ssl_ipn(request):
    """
    Server-to-server notification. Always return 200 so SSLCommerz does not retry forever
    when the order is unknown; still validate and mark paid when we can.
    """
    data = _payload(request)
    order = _find_order(data)
    if not order:
        return HttpResponse("order not found", status=200)

    status = str(data.get("status") or "").upper()
    if status in ("VALID", "VALIDATED"):
        newly_paid = _confirm_paid(order, data)
        if newly_paid:
            _send_paid_emails(order)
    elif status in ("FAILED", "CANCELLED", "UNATTEMPTED", "EXPIRED"):
        sslcommerz.mark_order_failed(order)

    return HttpResponse("ok", status=200)

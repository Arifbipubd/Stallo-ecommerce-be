"""Order confirmation emails — customer copy + kitchen/company notify."""

from __future__ import annotations

import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.utils import timezone

from .models import Order

logger = logging.getLogger(__name__)


def _money(n: int) -> str:
    return f"৳ {n:,}"


def _lines_text(order: Order) -> str:
    rows = []
    for item in order.items.all():
        rows.append(f"  • {item.quantity} × {item.name} — {_money(item.line_total)}")
    return "\n".join(rows)


def _lines_html(order: Order) -> str:
    rows = []
    for item in order.items.all():
        rows.append(
            f"<tr><td style='padding:6px 0'>{item.quantity} × {item.name}</td>"
            f"<td style='padding:6px 0;text-align:right'>{_money(item.line_total)}</td></tr>"
        )
    return "".join(rows)


def _fulfillment(order: Order) -> str:
    if order.mode == Order.Mode.DELIVERY:
        parts = [order.address]
        if order.landmark:
            parts.append(f"Landmark: {order.landmark}")
        return "Delivery to " + " — ".join(parts)
    outlet = order.outlet.name if order.outlet_id else "outlet"
    if order.pickup_time:
        when = timezone.localtime(order.pickup_time).strftime("%a %d %b, %I:%M %p")
        return f"Takeaway from {outlet} at {when}"
    return f"Takeaway from {outlet} — as soon as possible"


def _customer_bodies(order: Order) -> tuple[str, str]:
    fulfill = _fulfillment(order)
    text = (
        f"Hi {order.customer_name.split()[0]},\n\n"
        f"Thanks for ordering from Stallo Fried Chicken.\n\n"
        f"Order {order.public_id}\n"
        f"{fulfill}\n"
        f"Payment: Cash on delivery\n\n"
        f"Items:\n{_lines_text(order)}\n\n"
        f"Subtotal: {_money(order.subtotal)}\n"
        f"Delivery: {_money(order.delivery_fee)}\n"
        f"Total: {_money(order.total)}\n\n"
        f"We'll call {order.phone} shortly to confirm.\n\n"
        f"— Stallo Fried Chicken\n"
        f"{settings.SITE_PUBLIC_URL}\n"
    )
    html = f"""
    <div style="font-family:system-ui,sans-serif;max-width:560px;margin:0 auto;color:#17110d">
      <h1 style="font-size:22px;margin:0 0 12px">Order placed, {order.customer_name.split()[0]}!</h1>
      <p style="margin:0 0 16px;color:#5f5045">Thanks for choosing Stallo Fried Chicken.</p>
      <p style="margin:0 0 8px"><strong>Order</strong> {order.public_id}</p>
      <p style="margin:0 0 16px;color:#5f5045">{fulfill}<br/>Payment: Cash on delivery</p>
      <table style="width:100%;border-collapse:collapse;margin:0 0 16px">{_lines_html(order)}</table>
      <p style="margin:0 0 4px">Subtotal: {_money(order.subtotal)}</p>
      <p style="margin:0 0 4px">Delivery: {_money(order.delivery_fee)}</p>
      <p style="margin:0 0 16px;font-size:18px"><strong>Total: {_money(order.total)}</strong></p>
      <p style="margin:0;color:#5f5045">We'll call {order.phone} shortly to confirm.</p>
    </div>
    """
    return text, html


def _company_bodies(order: Order) -> tuple[str, str]:
    fulfill = _fulfillment(order)
    text = (
        f"New Stallo order {order.public_id}\n\n"
        f"Customer: {order.customer_name}\n"
        f"Phone: {order.phone}\n"
        f"Email: {(order.email or '').strip() or 'Not provided'}\n"
        f"Mode: {order.get_mode_display()}\n"
        f"{fulfill}\n"
        f"Notes: {order.notes or '—'}\n\n"
        f"Items:\n{_lines_text(order)}\n\n"
        f"Total: {_money(order.total)} (COD)\n"
    )
    html = f"""
    <div style="font-family:system-ui,sans-serif;max-width:560px;margin:0 auto;color:#17110d">
      <h1 style="font-size:22px;margin:0 0 12px">New order {order.public_id}</h1>
      <p style="margin:0 0 8px"><strong>{order.customer_name}</strong> · {order.phone}</p>
      <p style="margin:0 0 8px">Email: {(order.email or "").strip() or "Not provided"}</p>
      <p style="margin:0 0 16px;color:#5f5045">{order.get_mode_display()} · {fulfill}</p>
      <p style="margin:0 0 16px">Notes: {order.notes or "—"}</p>
      <table style="width:100%;border-collapse:collapse;margin:0 0 16px">{_lines_html(order)}</table>
      <p style="margin:0;font-size:18px"><strong>Total {_money(order.total)}</strong> · COD</p>
    </div>
    """
    return text, html


def _send(subject: str, text: str, html: str, to: list[str]) -> None:
    if not to:
        return
    msg = EmailMultiAlternatives(
        subject=subject,
        body=text,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=to,
    )
    msg.attach_alternative(html, "text/html")
    msg.send(fail_silently=False)


def send_order_emails(order: Order) -> None:
    """Email the customer and the company. Failures are logged; they never fail the order.

    Each recipient is sent independently so a sandbox reject on the customer
    address does not block the company notify mail.
    """
    try:
        order = Order.objects.prefetch_related("items").select_related("outlet").get(pk=order.pk)
    except Exception:
        logger.exception("Failed to load order for emails %s", getattr(order, "public_id", order.pk))
        return

    company = (getattr(settings, "ORDERS_NOTIFY_EMAIL", "") or "").strip()
    customer = (order.email or "").strip()

    if customer:
        try:
            text, html = _customer_bodies(order)
            _send(f"Stallo order {order.public_id} confirmed", text, html, [customer])
        except Exception:
            logger.exception("Failed to send customer email for %s to %s", order.public_id, customer)

    if company:
        try:
            text, html = _company_bodies(order)
            _send(f"New Stallo order {order.public_id}", text, html, [company])
        except Exception:
            logger.exception("Failed to send company email for %s to %s", order.public_id, company)

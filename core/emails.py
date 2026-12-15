"""Order confirmation emails — customer copy + kitchen/company notify."""

from __future__ import annotations

import html
import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.utils import timezone

from .models import Order

logger = logging.getLogger(__name__)

# Stallo brand colors (match storefront / admin)
_INK = "#17110d"
_MUTED = "#5f5045"
_FLAME = "#f05d23"
_CREAM = "#fff5ea"
_PAPER = "#fffcf7"
_LINE = "#ecd9c4"


def _money(n: int) -> str:
    return f"৳ {n:,}"


def _esc(s: str) -> str:
    return html.escape(s or "", quote=True)


def _lines_text(order: Order) -> str:
    rows = []
    for item in order.items.all():
        rows.append(f"  • {item.quantity} × {item.name} — {_money(item.line_total)}")
    return "\n".join(rows)


def _lines_html(order: Order) -> str:
    rows = []
    for item in order.items.all():
        rows.append(
            "<tr>"
            f"<td style='padding:12px 0;border-bottom:1px solid {_LINE};color:{_INK};font-size:15px'>"
            f"{item.quantity} × {_esc(item.name)}</td>"
            f"<td style='padding:12px 0;border-bottom:1px solid {_LINE};text-align:right;"
            f"color:{_INK};font-size:15px;white-space:nowrap'>{_money(item.line_total)}</td>"
            "</tr>"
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


def _shell(title: str, body_html: str, footer: str) -> str:
    site = _esc(getattr(settings, "SITE_PUBLIC_URL", "https://stallofood.com"))
    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:{_CREAM};color:{_INK}">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:{_CREAM};padding:24px 12px">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:560px;background:{_PAPER};border:1px solid {_LINE};border-radius:16px;overflow:hidden">
          <tr>
            <td style="background:{_INK};padding:20px 24px">
              <p style="margin:0;font-family:Arial,Helvetica,sans-serif;font-size:13px;letter-spacing:0.14em;text-transform:uppercase;color:#ffffff;opacity:0.7">Stallo Fried Chicken</p>
              <h1 style="margin:8px 0 0;font-family:Arial,Helvetica,sans-serif;font-size:24px;line-height:1.25;font-weight:700;color:#ffffff">{_esc(title)}</h1>
            </td>
          </tr>
          <tr>
            <td style="padding:24px;font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:1.5;color:{_INK}">
              {body_html}
            </td>
          </tr>
          <tr>
            <td style="padding:16px 24px 22px;border-top:1px solid {_LINE};font-family:Arial,Helvetica,sans-serif;font-size:13px;color:{_MUTED}">
              {_esc(footer)}<br/>
              <a href="{site}" style="color:{_FLAME};text-decoration:none">{site}</a>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def _totals_html(order: Order) -> str:
    return f"""
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="margin-top:8px">
      <tr>
        <td style="padding:6px 0;color:{_MUTED};font-size:14px">Items subtotal</td>
        <td style="padding:6px 0;text-align:right;color:{_MUTED};font-size:14px">{_money(order.subtotal)}</td>
      </tr>
      <tr>
        <td style="padding:6px 0;color:{_MUTED};font-size:14px">Delivery fee</td>
        <td style="padding:6px 0;text-align:right;color:{_MUTED};font-size:14px">{_money(order.delivery_fee)}</td>
      </tr>
      <tr>
        <td style="padding:12px 0 0;border-top:1px solid {_LINE};font-size:17px;font-weight:700;color:{_INK}">Total</td>
        <td style="padding:12px 0 0;border-top:1px solid {_LINE};text-align:right;font-size:17px;font-weight:700;color:{_INK}">{_money(order.total)}</td>
      </tr>
    </table>
    """


def _payment_label(order: Order) -> str:
    if order.payment_method == Order.Payment.SSL:
        if order.payment_status == Order.PaymentStatus.PAID:
            return "Paid online (SSLCommerz)"
        return "Online payment (SSLCommerz)"
    return "Cash on delivery"


def _customer_bodies(order: Order) -> tuple[str, str]:
    first = (order.customer_name or "there").split()[0]
    fulfill = _fulfillment(order)
    pay = _payment_label(order)
    text = (
        f"Hi {first},\n\n"
        f"Thanks for ordering from Stallo Fried Chicken.\n\n"
        f"Order {order.public_id}\n"
        f"{fulfill}\n"
        f"Payment: {pay}\n\n"
        f"Items:\n{_lines_text(order)}\n\n"
        f"Items subtotal: {_money(order.subtotal)}\n"
        f"Delivery fee: {_money(order.delivery_fee)}\n"
        f"Total: {_money(order.total)}\n\n"
        f"We'll call {order.phone} shortly to confirm.\n\n"
        f"— Stallo Fried Chicken\n"
        f"{settings.SITE_PUBLIC_URL}\n"
    )
    body = f"""
      <p style="margin:0 0 16px;color:{_MUTED}">Thanks for choosing Stallo Fried Chicken.</p>
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:{_CREAM};border-radius:12px;margin:0 0 20px">
        <tr>
          <td style="padding:14px 16px">
            <p style="margin:0 0 4px;font-size:12px;color:{_MUTED};text-transform:uppercase;letter-spacing:0.08em">Order</p>
            <p style="margin:0;font-size:18px;font-weight:700;color:{_INK}">{_esc(order.public_id)}</p>
            <p style="margin:10px 0 0;color:{_MUTED}">{_esc(fulfill)}</p>
            <p style="margin:4px 0 0;color:{_MUTED}">Payment: {_esc(pay)}</p>
          </td>
        </tr>
      </table>
      <p style="margin:0 0 8px;font-size:12px;color:{_MUTED};text-transform:uppercase;letter-spacing:0.08em">Items</p>
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0">{_lines_html(order)}</table>
      {_totals_html(order)}
      <p style="margin:20px 0 0;padding:14px 16px;background:{_CREAM};border-radius:12px;color:{_MUTED}">
        We'll call <strong style="color:{_INK}">{_esc(order.phone)}</strong> shortly to confirm.
      </p>
    """
    html = _shell(f"Order placed, {_esc(first)}!", body, "Stallo Fried Chicken")
    return text, html


def _company_bodies(order: Order) -> tuple[str, str]:
    fulfill = _fulfillment(order)
    email = (order.email or "").strip() or "Not provided"
    pay = _payment_label(order)
    text = (
        f"Stallo New Order {order.public_id}\n\n"
        f"Customer: {order.customer_name}\n"
        f"Phone: {order.phone}\n"
        f"Email: {email}\n"
        f"Mode: {order.get_mode_display()}\n"
        f"{fulfill}\n"
        f"Notes: {order.notes or '—'}\n\n"
        f"Items:\n{_lines_text(order)}\n\n"
        f"Items subtotal: {_money(order.subtotal)}\n"
        f"Delivery fee: {_money(order.delivery_fee)}\n"
        f"Total: {_money(order.total)} ({pay})\n"
    )
    body = f"""
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:{_CREAM};border-radius:12px;margin:0 0 20px">
        <tr>
          <td style="padding:14px 16px">
            <p style="margin:0 0 4px;font-size:12px;color:{_MUTED};text-transform:uppercase;letter-spacing:0.08em">Order</p>
            <p style="margin:0;font-size:18px;font-weight:700;color:{_INK}">{_esc(order.public_id)}</p>
            <p style="margin:12px 0 0;font-size:16px;font-weight:700;color:{_INK}">{_esc(order.customer_name)}</p>
            <p style="margin:4px 0 0;color:{_MUTED}">{_esc(order.phone)}</p>
            <p style="margin:4px 0 0;color:{_MUTED}">Email: {_esc(email)}</p>
            <p style="margin:10px 0 0;color:{_MUTED}">{_esc(order.get_mode_display())} · {_esc(fulfill)}</p>
            <p style="margin:4px 0 0;color:{_MUTED}">Notes: {_esc(order.notes or "—")}</p>
          </td>
        </tr>
      </table>
      <p style="margin:0 0 8px;font-size:12px;color:{_MUTED};text-transform:uppercase;letter-spacing:0.08em">Items</p>
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0">{_lines_html(order)}</table>
      {_totals_html(order)}
      <p style="margin:16px 0 0;font-size:13px;color:{_MUTED}">Payment: {_esc(pay)}</p>
    """
    html = _shell("Stallo New Order", body, "Kitchen notify · Stallo Fried Chicken")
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
            _send(f"Stallo Order Confirmed · {order.public_id}", text, html, [customer])
        except Exception:
            logger.exception("Failed to send customer email for %s to %s", order.public_id, customer)

    if company:
        try:
            text, html = _company_bodies(order)
            _send(f"Stallo New Order · {order.public_id}", text, html, [company])
        except Exception:
            logger.exception("Failed to send company email for %s to %s", order.public_id, company)


def _unfinished_bodies(order: Order) -> tuple[str, str]:
    fulfill = _fulfillment(order)
    email = (order.email or "").strip() or "Not provided"
    note = (
        "This customer started checkout / online payment but did not finish — "
        "payment failed, was cancelled, or they left the page. "
        "Please contact them to see if they still want the order."
    )
    text = (
        f"Stallo Unfinished order {order.public_id}\n\n"
        f"{note}\n\n"
        f"Customer: {order.customer_name}\n"
        f"Phone: {order.phone}\n"
        f"Email: {email}\n"
        f"Mode: {order.get_mode_display()}\n"
        f"{fulfill}\n"
        f"Notes: {order.notes or '—'}\n\n"
        f"Items:\n{_lines_text(order)}\n\n"
        f"Items subtotal: {_money(order.subtotal)}\n"
        f"Delivery fee: {_money(order.delivery_fee)}\n"
        f"Total: {_money(order.total)} (online payment not completed)\n"
    )
    body = f"""
      <p style="margin:0 0 16px;padding:14px 16px;background:#fff1e8;border:1px solid {_LINE};border-radius:12px;color:{_INK};font-size:14px;line-height:1.45">
        <strong style="color:{_FLAME}">Action needed.</strong> {_esc(note)}
      </p>
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:{_CREAM};border-radius:12px;margin:0 0 20px">
        <tr>
          <td style="padding:14px 16px">
            <p style="margin:0 0 4px;font-size:12px;color:{_MUTED};text-transform:uppercase;letter-spacing:0.08em">Order</p>
            <p style="margin:0;font-size:18px;font-weight:700;color:{_INK}">{_esc(order.public_id)}</p>
            <p style="margin:12px 0 0;font-size:16px;font-weight:700;color:{_INK}">{_esc(order.customer_name)}</p>
            <p style="margin:4px 0 0;color:{_MUTED}">Call: <strong style="color:{_INK}">{_esc(order.phone)}</strong></p>
            <p style="margin:4px 0 0;color:{_MUTED}">Email: {_esc(email)}</p>
            <p style="margin:10px 0 0;color:{_MUTED}">{_esc(order.get_mode_display())} · {_esc(fulfill)}</p>
            <p style="margin:4px 0 0;color:{_MUTED}">Notes: {_esc(order.notes or "—")}</p>
          </td>
        </tr>
      </table>
      <p style="margin:0 0 8px;font-size:12px;color:{_MUTED};text-transform:uppercase;letter-spacing:0.08em">Items they tried to order</p>
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0">{_lines_html(order)}</table>
      {_totals_html(order)}
      <p style="margin:16px 0 0;font-size:13px;color:{_MUTED}">Payment: online — not completed</p>
    """
    html = _shell("Unfinished order — please contact customer", body, "Stallo notify · unfinished checkout")
    return text, html


def send_unfinished_order_email(order: Order) -> None:
    """Notify the kitchen/company that a customer abandoned online checkout. Customer is not emailed."""
    company = (getattr(settings, "ORDERS_NOTIFY_EMAIL", "") or "").strip()
    if not company:
        return
    try:
        order = Order.objects.prefetch_related("items").select_related("outlet").get(pk=order.pk)
    except Exception:
        logger.exception("Failed to load unfinished order for email %s", getattr(order, "public_id", order.pk))
        return
    try:
        text, html = _unfinished_bodies(order)
        _send(f"Stallo Unfinished order · {order.public_id} — contact customer", text, html, [company])
    except Exception:
        logger.exception("Failed to send unfinished-order email for %s to %s", order.public_id, company)

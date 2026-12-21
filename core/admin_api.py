"""
Staff-only JSON API for the Stallo admin panel (Next.js).

Auth: Django staff users log in with username + password and get a DRF token
(`Authorization: Token <key>`). Panel roles:

- superuser: full access + create/edit/delete panel users
- admin: full ops access + user list (read-only users)
- staff: orders / categories / menu / offers / add-ons; order status only
  (cannot change completed or unfinished orders)
"""

from __future__ import annotations

import json

from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.models import Group
from django.db.models import Count, Max, Q, Sum
from django.db.models.functions import ExtractHour, TruncDate
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import generics, permissions, serializers, status
from rest_framework.authtoken.models import Token
from rest_framework.exceptions import PermissionDenied
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from .models import (
    AddOn,
    Category,
    CustomerFeedback,
    JobApplication,
    JobPost,
    MenuItem,
    Order,
    OrderItem,
    Outlet,
    PanelActivity,
    TodaysOffer,
    apply_completion_payment,
    clean_weekdays,
    log_order_activity,
    log_panel_activity,
    make_unique_slug,
)

User = get_user_model()

ROLE_SUPERUSER = "superuser"
ROLE_ADMIN = "admin"
ROLE_STAFF = "staff"
GROUP_PANEL_STAFF = "panel_staff"
GROUP_PANEL_ADMIN = "panel_admin"

# Statuses that never count as active kitchen work / sales.
_DEAD_STATUSES = (Order.Status.COMPLETED, Order.Status.CANCELLED, Order.Status.UNFINISHED)
_NON_SALE_STATUSES = (Order.Status.CANCELLED, Order.Status.UNFINISHED)


class IsStaff(permissions.IsAdminUser):
    """Any panel login (staff role, admin role, or superuser)."""


class IsAdminRole(permissions.BasePermission):
    """Dashboard / outlets / customers — admin and superuser only."""

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.is_active and user.is_staff and is_admin_or_above(user))


class RequireAdminWriteMixin:
    """Staff may read catalog pages; only admin/superuser may create/edit/delete."""

    def check_permissions(self, request):
        super().check_permissions(request)
        if request.method not in permissions.SAFE_METHODS and not is_admin_or_above(request.user):
            self.permission_denied(request, message="Only admin or superuser can change this.")


def ensure_panel_groups() -> tuple[Group, Group]:
    staff_g, _ = Group.objects.get_or_create(name=GROUP_PANEL_STAFF)
    admin_g, _ = Group.objects.get_or_create(name=GROUP_PANEL_ADMIN)
    return staff_g, admin_g


def panel_role(user) -> str:
    if not user or not getattr(user, "is_authenticated", False):
        return ""
    if user.is_superuser:
        return ROLE_SUPERUSER
    if user.groups.filter(name=GROUP_PANEL_STAFF).exists():
        return ROLE_STAFF
    return ROLE_ADMIN


def is_admin_or_above(user) -> bool:
    return panel_role(user) in (ROLE_SUPERUSER, ROLE_ADMIN)


def require_admin_or_above(request) -> None:
    if not is_admin_or_above(request.user):
        raise PermissionDenied("Only admin or superuser can do this.")


def require_superuser(request) -> None:
    if not request.user.is_superuser:
        raise PermissionDenied("Only a superuser can manage panel users.")


def _client_ip(request) -> str:
    forwarded = (request.META.get("HTTP_X_FORWARDED_FOR") or "").split(",")[0].strip()
    return forwarded or (request.META.get("REMOTE_ADDR") or "")[:64]


def _actor_name(request) -> str:
    user = getattr(request, "user", None)
    if user and getattr(user, "is_authenticated", False):
        return (user.get_username() or "").strip()
    return ""


def _audit(request, *, action: str, message: str, target: str = "") -> None:
    """Write one row to the superuser Activity feed."""
    log_panel_activity(
        action=action,
        actor_username=_actor_name(request),
        target_username=target,
        message=message,
        ip_address=_client_ip(request),
    )


_DAY_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _fmt_weekdays(days) -> str:
    if not days:
        return "every day"
    labels = [_DAY_SHORT[d] for d in days if isinstance(d, int) and 0 <= d <= 6]
    return ", ".join(labels) if labels else "every day"


def _fmt_audit_value(key: str, value) -> str:
    if key in ("is_active", "is_available", "featured"):
        return "on" if value else "off"
    if key == "weekdays":
        return _fmt_weekdays(value or [])
    if key in ("price", "offer_price"):
        return "—" if value is None else f"৳{value}"
    if value is None or value == "":
        return "—"
    text = str(value).strip()
    if len(text) > 48:
        return text[:45] + "…"
    return text


def _diff_audit(subject: str, before: dict, after: dict, labels: dict[str, str], extra: list[str] | None = None) -> str:
    """Build a human activity line: what changed, with before → after."""
    bits: list[str] = list(extra or [])
    for key, label in labels.items():
        if key not in after:
            continue
        old, new = before.get(key), after.get(key)
        if old != new:
            bits.append(f"{label} {_fmt_audit_value(key, old)} → {_fmt_audit_value(key, new)}")
    if not bits:
        return f"{subject}: saved (no visible field changes)"
    return f"{subject}: " + "; ".join(bits)


def _admin_search(qs, request, fields: list[str]):
    """Filter a queryset by `?q=` across the given icontains fields."""
    q = (request.query_params.get("q") or "").strip()
    if not q or not fields:
        return qs
    query = Q()
    for field in fields:
        query |= Q(**{f"{field}__icontains": q})
    return qs.filter(query)


# --- auth --------------------------------------------------------------------

class StaffLoginSerializer(serializers.Serializer):
    username = serializers.CharField()
    password = serializers.CharField(write_only=True)

    def validate(self, attrs):
        user = authenticate(
            username=attrs["username"].strip(),
            password=attrs["password"],
        )
        if user is None or not user.is_active or not user.is_staff:
            raise serializers.ValidationError("Invalid staff username or password.")
        attrs["user"] = user
        return attrs


class StaffUserSerializer(serializers.Serializer):
    username = serializers.CharField()
    first_name = serializers.CharField()
    last_name = serializers.CharField()
    is_superuser = serializers.BooleanField()
    role = serializers.CharField()


class StaffAuthResponseSerializer(serializers.Serializer):
    token = serializers.CharField()
    user = StaffUserSerializer()


def _user_public(user) -> dict:
    return {
        "username": user.username,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "is_superuser": user.is_superuser,
        "role": panel_role(user),
    }


def _staff_payload(user):
    token, _ = Token.objects.get_or_create(user=user)
    return {
        "token": token.key,
        "user": _user_public(user),
    }


@extend_schema(tags=["Admin"], request=StaffLoginSerializer, responses={200: StaffAuthResponseSerializer})
class StaffLoginView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def post(self, request):
        serializer = StaffLoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.validated_data["user"]
        log_panel_activity(
            action=PanelActivity.Action.LOGIN,
            actor_username=user.get_username(),
            message=f"{user.get_username()} logged in",
            ip_address=_client_ip(request),
        )
        return Response(_staff_payload(user))


@extend_schema(tags=["Admin"], responses={200: StaffAuthResponseSerializer})
class StaffMeView(APIView):
    permission_classes = [IsStaff]

    def get(self, request):
        return Response(_staff_payload(request.user))


@extend_schema(tags=["Admin"], request=None, responses={204: None})
class StaffLogoutView(APIView):
    permission_classes = [IsStaff]

    def post(self, request):
        username = request.user.get_username()
        Token.objects.filter(user=request.user).delete()
        log_panel_activity(
            action=PanelActivity.Action.LOGOUT,
            actor_username=username,
            message=f"{username} logged out",
            ip_address=_client_ip(request),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class StaffChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password = serializers.CharField(min_length=6, max_length=128, write_only=True, trim_whitespace=False)

    def validate_current_password(self, value):
        if not self.context["request"].user.check_password(value):
            raise serializers.ValidationError("That isn't your current password.")
        return value


@extend_schema(tags=["Admin"], request=StaffChangePasswordSerializer, responses={204: None})
class StaffChangePasswordView(APIView):
    """Logged-in panel user (including superuser) changes their own password."""

    permission_classes = [IsStaff]

    def post(self, request):
        serializer = StaffChangePasswordSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        user = request.user
        user.set_password(serializer.validated_data["new_password"])
        user.save(update_fields=["password"])
        # Keep this session: rotate token instead of wiping all.
        Token.objects.filter(user=user).delete()
        token = Token.objects.create(user=user)
        log_panel_activity(
            action=PanelActivity.Action.PASSWORD_CHANGE,
            actor_username=user.get_username(),
            message=f"{user.get_username()} changed their password",
            ip_address=_client_ip(request),
        )
        return Response({"token": token.key}, status=status.HTTP_200_OK)


# --- dashboard ---------------------------------------------------------------

@extend_schema(tags=["Admin"])
class AdminDashboardView(APIView):
    """Kitchen ops snapshot: what needs action now, and how today is going."""

    permission_classes = [IsAdminRole]

    def get(self, request):
        from collections import defaultdict
        from datetime import timedelta

        today = timezone.localdate()
        week_ago = today - timedelta(days=6)
        orders = Order.objects.all()
        # Placed today (Dhaka calendar day).
        today_qs = orders.filter(created_at__date=today)
        # Sales = real tickets placed in the period (COD counted when the ticket is taken).
        today_sales_qs = today_qs.exclude(status__in=_NON_SALE_STATUSES)
        # Completed today — used for kitchen completion counts / top sellers.
        completed_today_qs = orders.filter(status=Order.Status.COMPLETED, updated_at__date=today)
        active_qs = orders.exclude(status__in=_DEAD_STATUSES)

        status_counts = {
            row["status"]: row["c"] for row in active_qs.values("status").annotate(c=Count("id"))
        }
        today_by_status = {
            row["status"]: row["c"] for row in today_qs.values("status").annotate(c=Count("id"))
        }
        today_by_mode = {
            row["mode"]: row["c"] for row in today_sales_qs.values("mode").annotate(c=Count("id"))
        }

        revenue_today = int(today_sales_qs.aggregate(s=Sum("total"))["s"] or 0)
        sales_today = today_sales_qs.count()
        completed_today = completed_today_qs.count()
        avg_ticket = int(round(revenue_today / sales_today)) if sales_today else 0

        yesterday = today - timedelta(days=1)
        yesterday_qs = orders.filter(created_at__date=yesterday)
        revenue_yesterday = int(
            yesterday_qs.exclude(status__in=_NON_SALE_STATUSES).aggregate(s=Sum("total"))["s"] or 0
        )
        orders_yesterday = yesterday_qs.count()
        active_orders = active_qs.count()
        # Snapshot proxy: open tickets placed that day (still open now for today; still open for yesterday).
        active_yesterday = yesterday_qs.exclude(status__in=_DEAD_STATUSES).count()

        def _pct_change(current: int, previous: int) -> float:
            if previous <= 0:
                return 100.0 if current > 0 else 0.0
            return round(((current - previous) / previous) * 100, 1)

        daily_rows = (
            orders.filter(created_at__date__gte=week_ago)
            .exclude(status__in=_NON_SALE_STATUSES)
            .annotate(day=TruncDate("created_at"))
            .values("day")
            .annotate(orders=Count("id"), revenue=Sum("total"))
            .order_by("day")
        )
        by_day = {row["day"]: row for row in daily_rows}
        trend = []
        for i in range(6, -1, -1):
            day = today - timedelta(days=i)
            row = by_day.get(day)
            trend.append(
                {
                    "date": day.isoformat(),
                    "label": day.strftime("%a"),
                    "orders": row["orders"] if row else 0,
                    "revenue": int(row["revenue"] or 0) if row else 0,
                }
            )

        seller_qty: dict[str, int] = defaultdict(int)
        seller_rev: dict[str, int] = defaultdict(int)
        for line in OrderItem.objects.filter(
            order__status=Order.Status.COMPLETED,
            order__updated_at__date=today,
        ).values("name", "unit_price", "quantity"):
            seller_qty[line["name"]] += line["quantity"]
            seller_rev[line["name"]] += line["unit_price"] * line["quantity"]
        top_sellers = [
            {"name": name, "qty": seller_qty[name], "revenue": seller_rev[name]}
            for name in sorted(seller_qty, key=lambda n: seller_qty[n], reverse=True)[:5]
        ]

        def _peak_hour(qs):
            row = (
                qs.exclude(status__in=_NON_SALE_STATUSES)
                .annotate(hour=ExtractHour("created_at"))
                .values("hour")
                .annotate(c=Count("id"))
                .order_by("-c", "hour")
                .first()
            )
            if not row or row["hour"] is None:
                return None
            h = int(row["hour"])
            suffix = "AM" if h < 12 else "PM"
            hour12 = h % 12 or 12
            return f"{hour12}:00 {suffix}"

        def _mode_revenue(qs):
            rows = {
                row["mode"]: int(row["s"] or 0)
                for row in qs.values("mode").annotate(s=Sum("total"))
            }
            delivery = rows.get(Order.Mode.DELIVERY, 0)
            takeaway = rows.get(Order.Mode.TAKEAWAY, 0)
            return delivery, takeaway

        week_placed_qs = orders.filter(created_at__date__gte=week_ago, created_at__date__lte=today)
        week_sales_qs = week_placed_qs.exclude(status__in=_NON_SALE_STATUSES)
        revenue_week = int(week_sales_qs.aggregate(s=Sum("total"))["s"] or 0)
        sales_week = week_sales_qs.count()
        avg_ticket_week = int(round(revenue_week / sales_week)) if sales_week else 0
        delivery_rev_today, takeaway_rev_today = _mode_revenue(today_sales_qs)
        delivery_rev_week, takeaway_rev_week = _mode_revenue(week_sales_qs)

        recent_orders = []
        for order in orders.prefetch_related("items").order_by("-created_at")[:8]:
            items = list(order.items.all())
            if len(items) == 1:
                item_label = items[0].name
            elif items:
                item_label = f"{items[0].name} +{len(items) - 1}"
            else:
                item_label = "Items"
            recent_orders.append(
                {
                    "order_id": order.public_id,
                    "customer_name": order.customer_name,
                    "item_label": item_label,
                    "total": order.total,
                    "status": order.status,
                    "created_at": order.created_at,
                }
            )

        orders_today_count = today_qs.count()
        orders_total = orders.count()
        revenue_total = int(
            orders.filter(status=Order.Status.COMPLETED).aggregate(s=Sum("total"))["s"] or 0
        )

        return Response(
            {
                "orders_today": orders_today_count,
                "orders_total": orders_total,
                "revenue_today": revenue_today,
                "revenue_total": revenue_total,
                "avg_ticket_today": avg_ticket,
                "active_orders": active_orders,
                "revenue_change_pct": _pct_change(revenue_today, revenue_yesterday),
                "orders_change_pct": _pct_change(orders_today_count, orders_yesterday),
                "active_change_pct": _pct_change(active_orders, active_yesterday),
                "pending_orders": Order.objects.filter(status=Order.Status.PENDING)
                .exclude(payment_method=Order.Payment.SSL, payment_status=Order.PaymentStatus.UNPAID)
                .count(),
                "confirmed_orders": status_counts.get(Order.Status.CONFIRMED, 0),
                "preparing_orders": status_counts.get(Order.Status.PREPARING, 0),
                "out_for_delivery": status_counts.get(Order.Status.OUT_FOR_DELIVERY, 0),
                "completed_today": completed_today,
                "cancelled_today": today_by_status.get(Order.Status.CANCELLED, 0),
                "placed_completed_today": today_by_status.get(Order.Status.COMPLETED, 0),
                "delivery_today": today_by_mode.get(Order.Mode.DELIVERY, 0),
                "takeaway_today": today_by_mode.get(Order.Mode.TAKEAWAY, 0),
                "menu_items": MenuItem.objects.count(),
                "available_items": MenuItem.objects.filter(is_available=True).count(),
                "inactive_items": MenuItem.objects.filter(is_available=False).count(),
                "active_offers": TodaysOffer.objects.filter(is_active=True).count(),
                "outlets": Outlet.objects.filter(is_active=True).count(),
                "trend": trend,
                "top_sellers": top_sellers,
                "recent_orders": recent_orders,
                "pos": {
                    "today": {
                        "bills": sales_today,
                        "avg_value": avg_ticket,
                        "peak_hour": _peak_hour(today_qs),
                        "total_payment": revenue_today,
                        "delivery_revenue": delivery_rev_today,
                        "takeaway_revenue": takeaway_rev_today,
                    },
                    "week": {
                        "bills": sales_week,
                        "avg_value": avg_ticket_week,
                        "peak_hour": _peak_hour(week_placed_qs),
                        "total_payment": revenue_week,
                        "delivery_revenue": delivery_rev_week,
                        "takeaway_revenue": takeaway_rev_week,
                    },
                },
            }
        )


# --- orders ------------------------------------------------------------------

class AdminOrderItemSerializer(serializers.Serializer):
    name = serializers.CharField()
    quantity = serializers.IntegerField()
    unit_price = serializers.IntegerField()
    line_total = serializers.IntegerField()


class AdminOrderSerializer(serializers.ModelSerializer):
    order_id = serializers.CharField(source="public_id", read_only=True)
    outlet = serializers.SerializerMethodField()
    items = serializers.SerializerMethodField()
    activity = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            "order_id",
            "status",
            "mode",
            "payment_method",
            "payment_status",
            "customer_name",
            "phone",
            "email",
            "address",
            "landmark",
            "outlet",
            "pickup_time",
            "notes",
            "subtotal",
            "delivery_fee",
            "total",
            "items",
            "activity",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [f for f in fields if f != "status"]

    def get_outlet(self, obj):
        return obj.outlet.name if obj.outlet_id else None

    def get_items(self, obj):
        request = self.context.get("request")
        rows = []
        for i in obj.items.select_related("menu_item", "addon"):
            image = None
            pic = None
            if i.menu_item_id and i.menu_item.image:
                pic = i.menu_item.image
            elif i.addon_id and i.addon.image:
                pic = i.addon.image
            if pic:
                url = pic.url
                image = request.build_absolute_uri(url) if request and url.startswith("/") else url
            rows.append(
                {
                    "name": i.name,
                    "quantity": i.quantity,
                    "unit_price": i.unit_price,
                    "line_total": i.line_total,
                    "image": image,
                }
            )
        return rows

    def get_activity(self, obj):
        rows = []
        for event in obj.activities.all():
            rows.append(
                {
                    "id": event.pk,
                    "from_status": event.from_status,
                    "to_status": event.to_status,
                    "message": event.message,
                    "actor": event.actor,
                    "created_at": event.created_at,
                }
            )
        return rows


class AdminOrderStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=Order.Status.choices)
    reason = serializers.CharField(required=False, allow_blank=True, max_length=500)

    def validate(self, attrs):
        if attrs.get("status") == Order.Status.CANCELLED:
            reason = (attrs.get("reason") or "").strip()
            if len(reason) < 3:
                raise serializers.ValidationError(
                    {"reason": "Write a short reason when cancelling an order (at least 3 characters)."}
                )
            attrs["reason"] = reason
        return attrs


class AdminPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 100


@extend_schema(tags=["Admin"])
class AdminOrderListView(generics.ListAPIView):
    permission_classes = [IsStaff]
    serializer_class = AdminOrderSerializer
    pagination_class = AdminPagination

    def get_queryset(self):
        from . import sslcommerz

        sslcommerz.expire_stale_ssl_orders()
        qs = Order.objects.prefetch_related("items__menu_item", "activities").select_related("outlet")
        status_filter = self.request.query_params.get("status")
        if status_filter:
            qs = qs.filter(status=status_filter)
        return _admin_search(qs, self.request, ["public_id", "customer_name", "phone", "email"])


def _order_alert_row(order, request) -> dict:
    items = list(order.items.all())
    image = None
    for line in items:
        menu = getattr(line, "menu_item", None)
        if menu is not None and menu.image:
            url = menu.image.url
            image = request.build_absolute_uri(url) if url.startswith("/") else url
            break
    if len(items) == 1:
        item_label = items[0].name
    elif items:
        item_label = f"{items[0].name} +{len(items) - 1}"
    else:
        item_label = "Items"
    return {
        "order_id": order.public_id,
        "customer_name": order.customer_name,
        "phone": order.phone or "",
        "mode": order.mode,
        "total": order.total,
        "created_at": order.created_at,
        "item_label": item_label,
        "image": image,
    }


@extend_schema(tags=["Admin"])
class AdminOrderAlertsView(APIView):
    """
    Lightweight feed for the admin notification bell:
    pending orders + unfinished (abandoned SSL) + unread feedback.
    """

    permission_classes = [IsStaff]

    def get(self, request):
        from datetime import timedelta

        from django.utils import timezone

        from . import sslcommerz

        sslcommerz.expire_stale_ssl_orders()
        # Hide online orders still waiting on SSLCommerz so the kitchen is not called early.
        pending_qs = Order.objects.filter(status=Order.Status.PENDING).exclude(
            payment_method=Order.Payment.SSL,
            payment_status=Order.PaymentStatus.UNPAID,
        )
        pending_total = pending_qs.count()
        orders = pending_qs.prefetch_related("items__menu_item").order_by("-created_at")[:15]
        results = [_order_alert_row(order, request) for order in orders]

        # Recent unfinished checkouts — contact the customer (same story as the kitchen email).
        unfinished_since = timezone.now() - timedelta(hours=48)
        unfinished_qs = (
            Order.objects.filter(status=Order.Status.UNFINISHED, updated_at__gte=unfinished_since)
            .prefetch_related("items__menu_item")
            .order_by("-updated_at")[:20]
        )
        unfinished = [_order_alert_row(order, request) for order in unfinished_qs]

        feedback = []
        feedback_unread = 0
        if is_admin_or_above(request.user):
            fb_qs = CustomerFeedback.objects.filter(is_read=False)
            feedback_unread = fb_qs.count()
            for row in fb_qs.order_by("-created_at")[:15]:
                feedback.append(
                    {
                        "id": row.pk,
                        "name": row.name,
                        "phone": row.phone or "",
                        "message": (row.message or "")[:160],
                        "image": _feedback_image_url(row, request),
                        "created_at": row.created_at,
                    }
                )

        return Response(
            {
                "count": pending_total,
                "results": results,
                "unfinished_count": len(unfinished),
                "unfinished": unfinished,
                "feedback_unread": feedback_unread,
                "feedback": feedback,
            }
        )


@extend_schema(tags=["Admin"], request=AdminOrderStatusSerializer, responses={200: AdminOrderSerializer})
class AdminOrderDetailView(APIView):
    permission_classes = [IsStaff]

    def get_object(self, order_id: str):
        return (
            Order.objects.prefetch_related("items__menu_item", "activities")
            .select_related("outlet")
            .filter(public_id=order_id)
            .first()
        )

    def get(self, request, order_id: str):
        from . import sslcommerz

        sslcommerz.expire_stale_ssl_orders()
        order = self.get_object(order_id)
        if not order:
            return Response({"detail": "Order not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(AdminOrderSerializer(order, context={"request": request}).data)

    def patch(self, request, order_id: str):
        order = self.get_object(order_id)
        if not order:
            return Response({"detail": "Order not found."}, status=status.HTTP_404_NOT_FOUND)
        serializer = AdminOrderStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        new_status = serializer.validated_data["status"]
        cancel_reason = (serializer.validated_data.get("reason") or "").strip()
        old_status = order.status
        role = panel_role(request.user)

        # Staff: kitchen pipeline only — never touch completed / unfinished, and cannot set unfinished.
        if role == ROLE_STAFF:
            if old_status == Order.Status.COMPLETED:
                raise PermissionDenied("Staff cannot change a completed order.")
            if old_status == Order.Status.UNFINISHED or new_status == Order.Status.UNFINISHED:
                raise PermissionDenied("Only admin or superuser can manage unfinished orders.")
            if new_status == Order.Status.CANCELLED and old_status == Order.Status.COMPLETED:
                raise PermissionDenied("Staff cannot change a completed order.")

        if new_status != old_status:
            actor = (request.user.get_username() if request.user.is_authenticated else "") or "staff"
            # Older orders may have no timeline yet — seed a placed event first.
            if not order.activities.exists():
                log_order_activity(
                    order,
                    to_status=old_status,
                    message="Order placed",
                    actor="",
                )

            update_fields = ["status", "updated_at"]
            order.status = new_status
            activity_message = None

            # Completing an order: mark cash as paid. Failed/unpaid online → treat as COD paid.
            if new_status == Order.Status.COMPLETED:
                pay_fields, pay_note = apply_completion_payment(order)
                update_fields.extend(pay_fields)
                if pay_note:
                    activity_message = pay_note

            order.save(update_fields=update_fields)
            label = dict(Order.Status.choices).get(new_status, new_status)
            if new_status == Order.Status.CANCELLED and cancel_reason:
                activity_message = f"Cancelled: {cancel_reason}"
            elif activity_message is None:
                activity_message = f"Status changed to {label}"
            log_order_activity(
                order,
                from_status=old_status,
                to_status=new_status,
                message=activity_message,
                actor=actor,
            )
            old_label = dict(Order.Status.choices).get(old_status, old_status)
            detail = f"Changed order {order.public_id} from {old_label} to {label}"
            if new_status == Order.Status.CANCELLED and cancel_reason:
                detail += f" · reason: {cancel_reason}"
            elif activity_message and activity_message != f"Status changed to {label}":
                detail += f" · {activity_message}"
            _audit(
                request,
                action=PanelActivity.Action.ORDER_STATUS,
                target=order.public_id,
                message=detail,
            )
            order = self.get_object(order_id)
        return Response(AdminOrderSerializer(order, context={"request": request}).data)


# --- categories --------------------------------------------------------------

class AdminCategorySerializer(serializers.ModelSerializer):
    id = serializers.CharField(source="slug", read_only=True)

    class Meta:
        model = Category
        fields = ["id", "name", "sort_order", "is_active"]


class AdminCategoryWriteSerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["name", "sort_order", "is_active"]


@extend_schema(tags=["Admin"])
class AdminCategoryListView(RequireAdminWriteMixin, generics.ListCreateAPIView):
    permission_classes = [IsStaff]
    pagination_class = AdminPagination
    queryset = Category.objects.all()

    def get_serializer_class(self):
        if self.request.method == "POST":
            return AdminCategoryWriteSerializer
        return AdminCategorySerializer

    def get_queryset(self):
        qs = Category.objects.all()
        # Menu forms can request only active categories.
        if self.request.query_params.get("active") == "1":
            qs = qs.filter(is_active=True)
        return _admin_search(qs, self.request, ["name", "slug"])

    def create(self, request, *args, **kwargs):
        serializer = AdminCategoryWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        category = serializer.save()
        _audit(
            request,
            action=PanelActivity.Action.CATEGORY_CREATE,
            target=category.slug,
            message=f"Added menu category “{category.name}” (sort {category.sort_order}, {'active' if category.is_active else 'hidden'})",
        )
        return Response(AdminCategorySerializer(category).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["Admin"], request=AdminCategoryWriteSerializer, responses={200: AdminCategorySerializer})
class AdminCategoryDetailView(RequireAdminWriteMixin, APIView):
    permission_classes = [IsStaff]

    def patch(self, request, slug: str):
        category = Category.objects.filter(slug=slug).first()
        if not category:
            return Response({"detail": "Category not found."}, status=status.HTTP_404_NOT_FOUND)
        before = {
            "name": category.name,
            "sort_order": category.sort_order,
            "is_active": category.is_active,
        }
        serializer = AdminCategoryWriteSerializer(category, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        after = {
            "name": category.name,
            "sort_order": category.sort_order,
            "is_active": category.is_active,
        }
        _audit(
            request,
            action=PanelActivity.Action.CATEGORY_UPDATE,
            target=category.slug,
            message=_diff_audit(
                f"Category “{before['name']}”",
                before,
                after,
                {"name": "name", "sort_order": "sort order", "is_active": "visibility"},
            ),
        )
        return Response(AdminCategorySerializer(category).data)

    def delete(self, request, slug: str):
        category = Category.objects.filter(slug=slug).first()
        if not category:
            return Response({"detail": "Category not found."}, status=status.HTTP_404_NOT_FOUND)
        if category.items.exists():
            return Response(
                {"detail": "Remove or reassign menu items in this category first."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        name = category.name
        cat_slug = category.slug
        category.delete()
        _audit(
            request,
            action=PanelActivity.Action.CATEGORY_DELETE,
            target=cat_slug,
            message=f"Deleted menu category “{name}”",
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


# --- menu --------------------------------------------------------------------

class AdminMenuItemSerializer(serializers.ModelSerializer):
    id = serializers.CharField(source="slug", read_only=True)
    category = serializers.CharField(source="category.slug", read_only=True)
    category_name = serializers.CharField(source="category.name", read_only=True)
    image = serializers.SerializerMethodField()
    offer_price = serializers.IntegerField(read_only=True, allow_null=True)
    # True when customers can order it today: switched on, category shown, and scheduled for today.
    on_menu_today = serializers.SerializerMethodField()

    class Meta:
        model = MenuItem
        fields = [
            "id",
            "name",
            "price",
            "offer_price",
            "category",
            "category_name",
            "blurb",
            "image",
            "featured",
            "is_available",
            "weekdays",
            "on_menu_today",
            "sort_order",
        ]

    def get_on_menu_today(self, obj):
        return obj.is_on_menu()

    def get_image(self, obj):
        if not obj.image:
            return None
        url = obj.image.url
        request = self.context.get("request")
        return request.build_absolute_uri(url) if request and url.startswith("/") else url


class WeekdaysField(serializers.Field):
    """
    A list of weekdays (0=Mon … 6=Sun), where empty means every day. Accepts a JSON list, or a JSON string such as
    "[0, 2]": a multipart form (used when a photo is uploaded) can't carry an empty list, so it sends a string.
    """

    def to_internal_value(self, data):
        if isinstance(data, str):
            try:
                data = json.loads(data) if data.strip() else []
            except ValueError:
                raise serializers.ValidationError("Weekdays must be a list of integers (0=Mon … 6=Sun).")
        if data is None:
            return []
        if not isinstance(data, list) or any(isinstance(d, bool) or not isinstance(d, int) for d in data):
            raise serializers.ValidationError("Weekdays must be a list of integers (0=Mon … 6=Sun).")
        return _validate_weekdays(data)

    def to_representation(self, value):
        return clean_weekdays(value)


class AdminMenuItemWriteSerializer(serializers.ModelSerializer):
    category = serializers.SlugRelatedField(slug_field="slug", queryset=Category.objects.all())
    image = serializers.ImageField(required=False, allow_null=True)
    # Empty = every day.
    weekdays = WeekdaysField(required=False)

    class Meta:
        model = MenuItem
        fields = [
            "name",
            "price",
            "category",
            "blurb",
            "image",
            "featured",
            "is_available",
            "weekdays",
            "sort_order",
        ]

    def validate(self, attrs):
        creating = self.instance is None
        image = attrs.get("image", serializers.empty)
        if creating and (image is serializers.empty or image in (None, "")):
            raise serializers.ValidationError({"image": "A product photo is required."})
        return attrs


@extend_schema(tags=["Admin"])
class AdminMenuListView(RequireAdminWriteMixin, generics.ListCreateAPIView):
    permission_classes = [IsStaff]
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    pagination_class = AdminPagination
    queryset = MenuItem.objects.select_related("category", "offer").all()

    def get_serializer_class(self):
        if self.request.method == "POST":
            return AdminMenuItemWriteSerializer
        return AdminMenuItemSerializer

    def get_queryset(self):
        qs = MenuItem.objects.select_related("category", "offer").all()
        category = (self.request.query_params.get("category") or "").strip()
        if category:
            qs = qs.filter(category__slug=category)
        return _admin_search(qs, self.request, ["name", "blurb", "slug", "category__name"])

    def create(self, request, *args, **kwargs):
        serializer = AdminMenuItemWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = serializer.save()
        cat = item.category.name if item.category_id else "uncategorised"
        _audit(
            request,
            action=PanelActivity.Action.MENU_CREATE,
            target=item.slug,
            message=(
                f"Added menu item “{item.name}” in {cat} at ৳{item.price}"
                f" · available {_fmt_audit_value('is_available', item.is_available)}"
                f" · schedule {_fmt_weekdays(item.weekdays or [])}"
            ),
        )
        return Response(
            AdminMenuItemSerializer(item, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


@extend_schema(tags=["Admin"], request=AdminMenuItemWriteSerializer, responses={200: AdminMenuItemSerializer})
class AdminMenuDetailView(RequireAdminWriteMixin, APIView):
    permission_classes = [IsStaff]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get_object(self, slug: str):
        return MenuItem.objects.select_related("category", "offer").filter(slug=slug).first()

    def get(self, request, slug: str):
        item = self.get_object(slug)
        if not item:
            return Response({"detail": "Menu item not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(AdminMenuItemSerializer(item, context={"request": request}).data)

    def patch(self, request, slug: str):
        item = self.get_object(slug)
        if not item:
            return Response({"detail": "Menu item not found."}, status=status.HTTP_404_NOT_FOUND)
        before = {
            "name": item.name,
            "price": item.price,
            "category": item.category.name if item.category_id else "",
            "is_available": item.is_available,
            "featured": item.featured,
            "weekdays": list(item.weekdays or []),
            "blurb": item.blurb or "",
            "sort_order": item.sort_order,
        }
        photo_changed = bool(request.FILES.get("image") or ("image" in request.data and request.data.get("image") not in (None, "")))
        serializer = AdminMenuItemWriteSerializer(item, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        # Re-read with category/offer so the list payload isn't stale after a change.
        item = self.get_object(slug) or item
        after = {
            "name": item.name,
            "price": item.price,
            "category": item.category.name if item.category_id else "",
            "is_available": item.is_available,
            "featured": item.featured,
            "weekdays": list(item.weekdays or []),
            "blurb": item.blurb or "",
            "sort_order": item.sort_order,
        }
        _audit(
            request,
            action=PanelActivity.Action.MENU_UPDATE,
            target=item.slug,
            message=_diff_audit(
                f"Menu item “{before['name']}”",
                before,
                after,
                {
                    "name": "name",
                    "price": "price",
                    "category": "category",
                    "is_available": "available",
                    "featured": "featured",
                    "weekdays": "schedule",
                    "blurb": "blurb",
                    "sort_order": "sort order",
                },
                extra=["photo updated"] if photo_changed else None,
            ),
        )
        return Response(AdminMenuItemSerializer(item, context={"request": request}).data)

    def delete(self, request, slug: str):
        item = self.get_object(slug)
        if not item:
            return Response({"detail": "Menu item not found."}, status=status.HTTP_404_NOT_FOUND)
        name, item_slug = item.name, item.slug
        price = item.price
        item.delete()
        _audit(
            request,
            action=PanelActivity.Action.MENU_DELETE,
            target=item_slug,
            message=f"Deleted menu item “{name}” (was ৳{price})",
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


# --- offers / outlets --------------------------------------------------------

def _validate_weekdays(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise serializers.ValidationError("Weekdays must be a list of integers (0=Mon … 6=Sun).")
    out = sorted({int(d) for d in value})
    if any(d < 0 or d > 6 for d in out):
        raise serializers.ValidationError("Weekdays must be between 0 (Mon) and 6 (Sun).")
    return out


def _fmt_time(value) -> str:
    if value is None or value == "":
        return ""
    if hasattr(value, "strftime"):
        return value.strftime("%H:%M")
    text = str(value).strip()
    return text[:5] if text else ""


def _parse_hhmm(value):
    """Accept null/blank or HH:MM / HH:MM:SS → time | None."""
    from datetime import datetime, time as time_cls

    if value is None or value == "":
        return None
    if isinstance(value, time_cls):
        return value.replace(microsecond=0)
    text = str(value).strip()
    if not text:
        return None
    text = text.split(".")[0]  # drop fractional seconds if any
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    if len(text) >= 5:
        try:
            return datetime.strptime(text[:5], "%H:%M").time()
        except ValueError:
            pass
    raise serializers.ValidationError("Use HH:MM (e.g. 11:00).")


def _fmt_offer_window(offer) -> str:
    start = _fmt_time(getattr(offer, "start_time", None))
    end = _fmt_time(getattr(offer, "end_time", None))
    if start and end:
        return f"{start}–{end}"
    if start:
        return f"from {start}"
    if end:
        return f"until {end}"
    return "all day"


class AdminOfferSerializer(serializers.ModelSerializer):
    menu_item_id = serializers.CharField(source="menu_item.slug", read_only=True)
    menu_item_name = serializers.CharField(source="menu_item.name", read_only=True)
    menu_item_available = serializers.BooleanField(source="menu_item.is_available", read_only=True)
    regular_price = serializers.IntegerField(source="menu_item.price", read_only=True)
    offer_price = serializers.IntegerField(required=False, allow_null=True)
    weekdays = serializers.ListField(
        child=serializers.IntegerField(min_value=0, max_value=6),
        required=False,
        allow_empty=True,
    )
    # CharField so browsers / JSON always round-trip as "HH:MM" (TimeField was dropping on some clients).
    start_time = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    end_time = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    live_today = serializers.SerializerMethodField()

    class Meta:
        model = TodaysOffer
        fields = [
            "id",
            "menu_item_id",
            "menu_item_name",
            "menu_item_available",
            "regular_price",
            "offer_price",
            "sort_order",
            "is_active",
            "weekdays",
            "start_time",
            "end_time",
            "live_today",
        ]
        read_only_fields = [
            "id",
            "menu_item_id",
            "menu_item_name",
            "menu_item_available",
            "regular_price",
            "live_today",
        ]

    def get_live_today(self, obj):
        # Match storefront rules: schedule + time window + active offer + item on today's menu.
        return obj.menu_item.is_on_menu() and obj.runs_on()

    def validate_weekdays(self, value):
        return _validate_weekdays(value)

    def validate_start_time(self, value):
        return _parse_hhmm(value)

    def validate_end_time(self, value):
        return _parse_hhmm(value)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["start_time"] = _fmt_time(instance.start_time) or None
        data["end_time"] = _fmt_time(instance.end_time) or None
        return data

    def update(self, instance, validated_data):
        if "weekdays" in validated_data:
            validated_data["weekdays"] = _validate_weekdays(validated_data["weekdays"])
        if "start_time" in validated_data:
            instance.start_time = validated_data.pop("start_time")
        if "end_time" in validated_data:
            instance.end_time = validated_data.pop("end_time")
        return super().update(instance, validated_data)


class AdminOfferCreateSerializer(serializers.Serializer):
    menu_item_id = serializers.CharField()
    offer_price = serializers.IntegerField(required=False, allow_null=True)
    sort_order = serializers.IntegerField(required=False, default=0)
    is_active = serializers.BooleanField(required=False, default=True)
    weekdays = serializers.ListField(
        child=serializers.IntegerField(min_value=0, max_value=6),
        required=False,
        allow_empty=True,
        default=list,
    )
    start_time = serializers.CharField(required=False, allow_null=True, allow_blank=True, default=None)
    end_time = serializers.CharField(required=False, allow_null=True, allow_blank=True, default=None)

    def validate_menu_item_id(self, value):
        item = MenuItem.objects.filter(slug=value).first()
        if not item:
            raise serializers.ValidationError("Menu item not found.")
        if TodaysOffer.objects.filter(menu_item=item).exists():
            raise serializers.ValidationError("That item is already an offer.")
        return value

    def validate_weekdays(self, value):
        return _validate_weekdays(value)

    def validate_start_time(self, value):
        return _parse_hhmm(value)

    def validate_end_time(self, value):
        return _parse_hhmm(value)

    def validate(self, attrs):
        item = MenuItem.objects.get(slug=attrs["menu_item_id"])
        offer_price = attrs.get("offer_price")
        if offer_price is not None and offer_price >= item.price:
            raise serializers.ValidationError(
                {"offer_price": f"Offer price must be lower than the regular price (৳{item.price})."}
            )
        attrs["menu_item"] = item
        return attrs

    def create(self, validated_data):
        return TodaysOffer.objects.create(
            menu_item=validated_data["menu_item"],
            offer_price=validated_data.get("offer_price"),
            sort_order=validated_data.get("sort_order", 0),
            is_active=validated_data.get("is_active", True),
            weekdays=validated_data.get("weekdays") or [],
            start_time=validated_data.get("start_time"),
            end_time=validated_data.get("end_time"),
        )


@extend_schema(tags=["Admin"])
class AdminOfferListView(RequireAdminWriteMixin, generics.ListCreateAPIView):
    permission_classes = [IsStaff]
    pagination_class = AdminPagination
    queryset = TodaysOffer.objects.select_related("menu_item").all()

    def get_serializer_class(self):
        if self.request.method == "POST":
            return AdminOfferCreateSerializer
        return AdminOfferSerializer

    def get_queryset(self):
        qs = TodaysOffer.objects.select_related("menu_item").all()
        return _admin_search(qs, self.request, ["menu_item__name", "menu_item__slug"])

    def create(self, request, *args, **kwargs):
        serializer = AdminOfferCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        offer = serializer.save()
        item = offer.menu_item if offer.menu_item_id else None
        item_name = item.name if item else "item"
        regular = item.price if item else None
        price_bit = (
            f"offer ৳{offer.offer_price}"
            + (f" (regular ৳{regular})" if regular is not None else "")
            if offer.offer_price is not None
            else "no special price"
        )
        _audit(
            request,
            action=PanelActivity.Action.OFFER_CREATE,
            target=getattr(item, "slug", "") or str(offer.pk),
            message=(
                f"Added today's offer for “{item_name}”: {price_bit}"
                f" · {'active' if offer.is_active else 'hidden'}"
                f" · schedule {_fmt_weekdays(offer.weekdays or [])}"
                f" · {_fmt_offer_window(offer)}"
            ),
        )
        return Response(AdminOfferSerializer(offer).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["Admin"], request=AdminOfferSerializer, responses={200: AdminOfferSerializer})
class AdminOfferDetailView(RequireAdminWriteMixin, APIView):
    permission_classes = [IsStaff]

    def patch(self, request, pk: int):
        offer = TodaysOffer.objects.select_related("menu_item").filter(pk=pk).first()
        if not offer:
            return Response({"detail": "Offer not found."}, status=status.HTTP_404_NOT_FOUND)
        item_name = offer.menu_item.name if offer.menu_item_id else "item"
        before = {
            "offer_price": offer.offer_price,
            "is_active": offer.is_active,
            "weekdays": list(offer.weekdays or []),
            "sort_order": offer.sort_order,
            "start_time": _fmt_time(offer.start_time) or None,
            "end_time": _fmt_time(offer.end_time) or None,
        }
        serializer = AdminOfferSerializer(offer, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        after = {
            "offer_price": offer.offer_price,
            "is_active": offer.is_active,
            "weekdays": list(offer.weekdays or []),
            "sort_order": offer.sort_order,
            "start_time": _fmt_time(offer.start_time) or None,
            "end_time": _fmt_time(offer.end_time) or None,
        }
        _audit(
            request,
            action=PanelActivity.Action.OFFER_UPDATE,
            target=getattr(offer.menu_item, "slug", "") or str(offer.pk),
            message=_diff_audit(
                f"Today's offer · “{item_name}”",
                before,
                after,
                {
                    "offer_price": "offer price",
                    "is_active": "visibility",
                    "weekdays": "schedule",
                    "sort_order": "sort order",
                    "start_time": "starts",
                    "end_time": "ends",
                },
            ),
        )
        return Response(AdminOfferSerializer(offer).data)

    def delete(self, request, pk: int):
        offer = TodaysOffer.objects.select_related("menu_item").filter(pk=pk).first()
        if not offer:
            return Response({"detail": "Offer not found."}, status=status.HTTP_404_NOT_FOUND)
        item_name = offer.menu_item.name if offer.menu_item_id else "item"
        target = getattr(offer.menu_item, "slug", "") or str(offer.pk)
        price = offer.offer_price
        offer.delete()
        _audit(
            request,
            action=PanelActivity.Action.OFFER_DELETE,
            target=target,
            message=f"Removed today's offer for “{item_name}”"
            + (f" (was ৳{price})" if price is not None else ""),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


# --- add-ons -----------------------------------------------------------------

class AdminAddOnSerializer(serializers.ModelSerializer):
    image = serializers.SerializerMethodField()

    class Meta:
        model = AddOn
        fields = ["id", "slug", "name", "price", "blurb", "image", "sort_order", "is_active"]
        read_only_fields = ["id", "slug", "image"]

    def get_image(self, obj):
        if not obj.image:
            return None
        url = obj.image.url
        request = self.context.get("request")
        return request.build_absolute_uri(url) if request and url.startswith("/") else url


class AdminAddOnWriteSerializer(serializers.ModelSerializer):
    image = serializers.ImageField(required=False, allow_null=True)

    class Meta:
        model = AddOn
        fields = ["name", "price", "blurb", "image", "sort_order", "is_active"]


@extend_schema(tags=["Admin"])
class AdminAddOnListView(RequireAdminWriteMixin, generics.ListCreateAPIView):
    permission_classes = [IsStaff]
    pagination_class = AdminPagination
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    queryset = AddOn.objects.all()

    def get_serializer_class(self):
        if self.request.method == "POST":
            return AdminAddOnWriteSerializer
        return AdminAddOnSerializer

    def get_queryset(self):
        return _admin_search(AddOn.objects.all(), self.request, ["name", "slug", "blurb"])

    def create(self, request, *args, **kwargs):
        serializer = AdminAddOnWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        addon = serializer.save()
        _audit(
            request,
            action=PanelActivity.Action.ADDON_CREATE,
            target=addon.slug or str(addon.pk),
            message=(
                f"Added add-on “{addon.name}” at ৳{addon.price}"
                f" · {'active' if addon.is_active else 'hidden'}"
            ),
        )
        return Response(
            AdminAddOnSerializer(addon, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


@extend_schema(tags=["Admin"], request=AdminAddOnWriteSerializer, responses={200: AdminAddOnSerializer})
class AdminAddOnDetailView(RequireAdminWriteMixin, APIView):
    permission_classes = [IsStaff]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def patch(self, request, pk: int):
        addon = AddOn.objects.filter(pk=pk).first()
        if not addon:
            return Response({"detail": "Add-on not found."}, status=status.HTTP_404_NOT_FOUND)
        before = {
            "name": addon.name,
            "price": addon.price,
            "is_active": addon.is_active,
            "blurb": addon.blurb or "",
            "sort_order": addon.sort_order,
        }
        photo_changed = bool(request.FILES.get("image") or ("image" in request.data and request.data.get("image") not in (None, "")))
        serializer = AdminAddOnWriteSerializer(addon, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        after = {
            "name": addon.name,
            "price": addon.price,
            "is_active": addon.is_active,
            "blurb": addon.blurb or "",
            "sort_order": addon.sort_order,
        }
        _audit(
            request,
            action=PanelActivity.Action.ADDON_UPDATE,
            target=addon.slug or str(addon.pk),
            message=_diff_audit(
                f"Add-on “{before['name']}”",
                before,
                after,
                {
                    "name": "name",
                    "price": "price",
                    "is_active": "visibility",
                    "blurb": "blurb",
                    "sort_order": "sort order",
                },
                extra=["photo updated"] if photo_changed else None,
            ),
        )
        return Response(AdminAddOnSerializer(addon, context={"request": request}).data)

    def delete(self, request, pk: int):
        addon = AddOn.objects.filter(pk=pk).first()
        if not addon:
            return Response({"detail": "Add-on not found."}, status=status.HTTP_404_NOT_FOUND)
        name, target = addon.name, addon.slug or str(addon.pk)
        price = addon.price
        addon.delete()
        _audit(
            request,
            action=PanelActivity.Action.ADDON_DELETE,
            target=target,
            message=f"Deleted add-on “{name}” (was ৳{price})",
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class AdminOutletSerializer(serializers.ModelSerializer):
    id = serializers.CharField(source="slug", read_only=True)

    class Meta:
        model = Outlet
        fields = [
            "id",
            "name",
            "phone",
            "address",
            "latitude",
            "longitude",
            "delivery_areas",
            "is_active",
            "sort_order",
        ]


class RoundedCoordField(serializers.DecimalField):
    """Accept pasted GPS values (many decimals) and round to 6 dp before max_digits check."""

    def to_internal_value(self, data):
        if data is None or data == "":
            return None
        from .geo import parse_coord

        rounded = parse_coord(data)
        if rounded is None:
            self.fail("invalid")
        return super().to_internal_value(rounded)


class AdminOutletWriteSerializer(serializers.ModelSerializer):
    latitude = RoundedCoordField(max_digits=9, decimal_places=6, required=False, allow_null=True)
    longitude = RoundedCoordField(max_digits=9, decimal_places=6, required=False, allow_null=True)

    class Meta:
        model = Outlet
        fields = [
            "name",
            "phone",
            "address",
            "latitude",
            "longitude",
            "delivery_areas",
            "is_active",
            "sort_order",
        ]

    def create(self, validated_data):
        outlet = Outlet(**validated_data)
        outlet.slug = make_unique_slug(outlet, outlet.name, "outlet")
        outlet.save()
        return outlet


@extend_schema(tags=["Admin"])
class AdminOutletListView(generics.ListCreateAPIView):
    permission_classes = [IsAdminRole]
    pagination_class = AdminPagination
    queryset = Outlet.objects.all()

    def get_serializer_class(self):
        if self.request.method == "POST":
            return AdminOutletWriteSerializer
        return AdminOutletSerializer

    def get_queryset(self):
        return _admin_search(Outlet.objects.all(), self.request, ["name", "address", "phone", "slug"])

    def create(self, request, *args, **kwargs):
        serializer = AdminOutletWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        outlet = serializer.save()
        pin = "map pin set" if outlet.latitude is not None and outlet.longitude is not None else "no map pin"
        areas = len([ln for ln in (outlet.delivery_areas or "").splitlines() if ln.strip()])
        _audit(
            request,
            action=PanelActivity.Action.OUTLET_CREATE,
            target=outlet.slug,
            message=(
                f"Added outlet “{outlet.name}” · {pin}"
                f" · {areas} delivery area{'s' if areas != 1 else ''}"
                f" · {'active' if outlet.is_active else 'hidden'}"
            ),
        )
        return Response(AdminOutletSerializer(outlet).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["Admin"], request=AdminOutletWriteSerializer, responses={200: AdminOutletSerializer})
class AdminOutletDetailView(APIView):
    permission_classes = [IsAdminRole]

    def patch(self, request, slug: str):
        outlet = Outlet.objects.filter(slug=slug).first()
        if not outlet:
            return Response({"detail": "Outlet not found."}, status=status.HTTP_404_NOT_FOUND)
        before_areas = len([ln for ln in (outlet.delivery_areas or "").splitlines() if ln.strip()])
        before = {
            "name": outlet.name,
            "phone": outlet.phone or "",
            "address": outlet.address or "",
            "is_active": outlet.is_active,
            "latitude": str(outlet.latitude) if outlet.latitude is not None else "",
            "longitude": str(outlet.longitude) if outlet.longitude is not None else "",
            "areas_count": before_areas,
            "sort_order": outlet.sort_order,
        }
        serializer = AdminOutletWriteSerializer(outlet, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        after_areas = len([ln for ln in (outlet.delivery_areas or "").splitlines() if ln.strip()])
        after = {
            "name": outlet.name,
            "phone": outlet.phone or "",
            "address": outlet.address or "",
            "is_active": outlet.is_active,
            "latitude": str(outlet.latitude) if outlet.latitude is not None else "",
            "longitude": str(outlet.longitude) if outlet.longitude is not None else "",
            "areas_count": after_areas,
            "sort_order": outlet.sort_order,
        }
        _audit(
            request,
            action=PanelActivity.Action.OUTLET_UPDATE,
            target=outlet.slug,
            message=_diff_audit(
                f"Outlet “{before['name']}”",
                before,
                after,
                {
                    "name": "name",
                    "phone": "phone",
                    "address": "address",
                    "is_active": "visibility",
                    "latitude": "latitude",
                    "longitude": "longitude",
                    "areas_count": "delivery areas",
                    "sort_order": "sort order",
                },
            ),
        )
        return Response(AdminOutletSerializer(outlet).data)

    def delete(self, request, slug: str):
        outlet = Outlet.objects.filter(slug=slug).first()
        if not outlet:
            return Response({"detail": "Outlet not found."}, status=status.HTTP_404_NOT_FOUND)
        name, out_slug = outlet.name, outlet.slug
        outlet.delete()
        _audit(
            request,
            action=PanelActivity.Action.OUTLET_DELETE,
            target=out_slug,
            message=f"Deleted outlet “{name}”",
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


# --- customers (aggregated from orders by unique phone) ----------------------

class AdminCustomerListView(APIView):
    """One row per phone: latest name / email / address from orders."""

    permission_classes = [IsAdminRole]
    pagination_class = AdminPagination

    def get(self, request):
        q = (request.query_params.get("q") or "").strip()
        base = Order.objects.exclude(phone="")
        if q:
            base = base.filter(
                Q(phone__icontains=q)
                | Q(customer_name__icontains=q)
                | Q(email__icontains=q)
                | Q(address__icontains=q)
            )
        latest = (
            base.values("phone")
            .annotate(last_order_at=Max("created_at"), orders_count=Count("id"))
            .order_by("-last_order_at")
        )

        # Materialize phones then hydrate profile fields from the newest order each.
        rows = list(latest)
        phones = [r["phone"] for r in rows]
        newest_by_phone: dict[str, Order] = {}
        if phones:
            for order in Order.objects.filter(phone__in=phones).order_by("-created_at"):
                if order.phone not in newest_by_phone:
                    newest_by_phone[order.phone] = order

        results = []
        for row in rows:
            order = newest_by_phone.get(row["phone"])
            if not order:
                continue
            results.append(
                {
                    "phone": order.phone,
                    "name": order.customer_name,
                    "email": order.email or "",
                    "address": order.address or "",
                    "landmark": order.landmark or "",
                    "orders_count": row["orders_count"],
                    "last_order_at": row["last_order_at"],
                }
            )

        paginator = AdminPagination()
        page = paginator.paginate_queryset(results, request, view=self)
        return paginator.get_paginated_response(page)


@extend_schema(tags=["Admin"])
class AdminCustomerDetailView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request, phone: str):
        phone = (phone or "").strip()
        orders = Order.objects.filter(phone=phone).order_by("-created_at")
        if not orders.exists():
            return Response({"detail": "Customer not found."}, status=status.HTTP_404_NOT_FOUND)
        latest = orders.first()
        return Response(
            {
                "phone": latest.phone,
                "name": latest.customer_name,
                "email": latest.email or "",
                "address": latest.address or "",
                "landmark": latest.landmark or "",
                "orders_count": orders.count(),
                "last_order_at": latest.created_at,
                "orders": [
                    {
                        "order_id": o.public_id,
                        "status": o.status,
                        "mode": o.mode,
                        "total": o.total,
                        "payment_method": o.payment_method,
                        "payment_status": o.payment_status,
                        "created_at": o.created_at,
                    }
                    for o in orders[:50]
                ],
            }
        )


# --- panel users -------------------------------------------------------------

class PanelUserSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    username = serializers.CharField()
    first_name = serializers.CharField()
    last_name = serializers.CharField()
    role = serializers.CharField()
    is_active = serializers.BooleanField()
    is_superuser = serializers.BooleanField()
    date_joined = serializers.DateTimeField()


class PanelUserCreateSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    password = serializers.CharField(write_only=True, min_length=6)
    first_name = serializers.CharField(required=False, allow_blank=True, default="")
    last_name = serializers.CharField(required=False, allow_blank=True, default="")
    role = serializers.ChoiceField(choices=[ROLE_ADMIN, ROLE_STAFF])

    def validate_username(self, value):
        username = value.strip()
        if User.objects.filter(username__iexact=username).exists():
            raise serializers.ValidationError("That username is already taken.")
        return username


class PanelUserUpdateSerializer(serializers.Serializer):
    first_name = serializers.CharField(required=False, allow_blank=True)
    last_name = serializers.CharField(required=False, allow_blank=True)
    role = serializers.ChoiceField(choices=[ROLE_ADMIN, ROLE_STAFF], required=False)
    is_active = serializers.BooleanField(required=False)
    password = serializers.CharField(required=False, allow_blank=True, min_length=6, write_only=True)


def _assign_panel_role(user, role: str) -> None:
    staff_g, admin_g = ensure_panel_groups()
    user.groups.remove(staff_g, admin_g)
    user.is_staff = True
    if role == ROLE_STAFF:
        user.groups.add(staff_g)
    else:
        user.groups.add(admin_g)
    user.save()


def _panel_user_row(user) -> dict:
    return {
        "id": user.pk,
        "username": user.username,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "role": panel_role(user),
        "is_active": user.is_active,
        "is_superuser": user.is_superuser,
        "date_joined": user.date_joined,
    }


@extend_schema(tags=["Admin"])
class AdminPanelUserListView(APIView):
    permission_classes = [IsStaff]

    def get(self, request):
        if not is_admin_or_above(request.user):
            raise PermissionDenied("Only admin or superuser can view users.")
        qs = User.objects.filter(is_staff=True).order_by("username")
        q = (request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(
                Q(username__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q)
            )
        paginator = AdminPagination()
        page = paginator.paginate_queryset(list(qs), request, view=self)
        return paginator.get_paginated_response([_panel_user_row(u) for u in page])

    def post(self, request):
        require_superuser(request)
        serializer = PanelUserCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = User.objects.create_user(
            username=data["username"],
            password=data["password"],
            first_name=data.get("first_name") or "",
            last_name=data.get("last_name") or "",
            is_staff=True,
        )
        _assign_panel_role(user, data["role"])
        actor = request.user.get_username()
        log_panel_activity(
            action=PanelActivity.Action.USER_CREATE,
            actor_username=actor,
            target_username=user.username,
            message=f"{actor} created {data['role']} user {user.username}",
            ip_address=_client_ip(request),
        )
        return Response(_panel_user_row(user), status=status.HTTP_201_CREATED)


@extend_schema(tags=["Admin"])
class AdminPanelUserDetailView(APIView):
    permission_classes = [IsStaff]

    def patch(self, request, user_id: int):
        require_superuser(request)
        user = User.objects.filter(pk=user_id, is_staff=True).first()
        if not user:
            return Response({"detail": "User not found."}, status=status.HTTP_404_NOT_FOUND)
        if user.is_superuser:
            return Response({"detail": "Cannot edit a superuser here."}, status=status.HTTP_400_BAD_REQUEST)
        if user.pk == request.user.pk:
            return Response({"detail": "Cannot edit your own account here."}, status=status.HTTP_400_BAD_REQUEST)

        serializer = PanelUserUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if "first_name" in data:
            user.first_name = data["first_name"]
        if "last_name" in data:
            user.last_name = data["last_name"]
        if "is_active" in data:
            user.is_active = data["is_active"]
        password = (data.get("password") or "").strip()
        if password:
            user.set_password(password)
        user.save()
        if "role" in data:
            _assign_panel_role(user, data["role"])
        actor = request.user.get_username()
        # Force re-login after a password reset.
        if password:
            Token.objects.filter(user=user).delete()
            log_panel_activity(
                action=PanelActivity.Action.PASSWORD_RESET,
                actor_username=actor,
                target_username=user.username,
                message=f"{actor} reset password for {user.username}",
                ip_address=_client_ip(request),
            )
        else:
            log_panel_activity(
                action=PanelActivity.Action.USER_UPDATE,
                actor_username=actor,
                target_username=user.username,
                message=f"{actor} updated user {user.username}",
                ip_address=_client_ip(request),
            )
        return Response(_panel_user_row(user))

    def delete(self, request, user_id: int):
        require_superuser(request)
        user = User.objects.filter(pk=user_id, is_staff=True).first()
        if not user:
            return Response({"detail": "User not found."}, status=status.HTTP_404_NOT_FOUND)
        if user.is_superuser or user.pk == request.user.pk:
            return Response({"detail": "Cannot delete this user."}, status=status.HTTP_400_BAD_REQUEST)
        username = user.username
        actor = request.user.get_username()
        user.delete()
        log_panel_activity(
            action=PanelActivity.Action.USER_DELETE,
            actor_username=actor,
            target_username=username,
            message=f"{actor} deleted user {username}",
            ip_address=_client_ip(request),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class IsSuperuserOnly(permissions.BasePermission):
    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.is_active and user.is_staff and user.is_superuser)


@extend_schema(tags=["Admin"])
class AdminPanelActivityListView(APIView):
    """Superuser-only audit log of panel actions (orders, menu, users, auth, …)."""

    permission_classes = [IsSuperuserOnly]

    def get(self, request):
        qs = PanelActivity.objects.all()
        action = (request.query_params.get("action") or "").strip()
        if action:
            qs = qs.filter(action=action)
        q = (request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(
                Q(actor_username__icontains=q)
                | Q(target_username__icontains=q)
                | Q(message__icontains=q)
            )
        paginator = AdminPagination()
        page = paginator.paginate_queryset(list(qs), request, view=self)
        rows = [
            {
                "id": row.pk,
                "action": row.action,
                "action_label": row.get_action_display(),
                "actor_username": row.actor_username,
                "target_username": row.target_username,
                "message": row.message,
                "ip_address": row.ip_address,
                "created_at": row.created_at,
            }
            for row in page
        ]
        return paginator.get_paginated_response(rows)


# --- customer feedback -------------------------------------------------------

def _feedback_image_url(feedback, request):
    if not feedback.image:
        return None
    url = feedback.image.url
    return request.build_absolute_uri(url) if request and url.startswith("/") else url


def _feedback_row(feedback, request) -> dict:
    return {
        "id": feedback.pk,
        "name": feedback.name,
        "phone": feedback.phone or "",
        "email": feedback.email or "",
        "message": feedback.message,
        "rating": feedback.rating,
        "image": _feedback_image_url(feedback, request),
        "is_read": feedback.is_read,
        "created_at": feedback.created_at,
    }


@extend_schema(tags=["Admin"])
class AdminFeedbackListView(APIView):
    """Admin/superuser inbox of website feedback submissions."""

    permission_classes = [IsAdminRole]
    pagination_class = AdminPagination

    def get(self, request):
        qs = CustomerFeedback.objects.all()
        unread = request.query_params.get("unread")
        if unread == "1":
            qs = qs.filter(is_read=False)
        q = (request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(
                Q(name__icontains=q)
                | Q(phone__icontains=q)
                | Q(email__icontains=q)
                | Q(message__icontains=q)
            )
        paginator = AdminPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        rows = [_feedback_row(row, request) for row in page]
        return paginator.get_paginated_response(rows)


@extend_schema(tags=["Admin"])
class AdminFeedbackDetailView(APIView):
    permission_classes = [IsAdminRole]

    def get_object(self, pk: int):
        return CustomerFeedback.objects.filter(pk=pk).first()

    def get(self, request, pk: int):
        feedback = self.get_object(pk)
        if not feedback:
            return Response({"detail": "Feedback not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(_feedback_row(feedback, request))

    def patch(self, request, pk: int):
        feedback = self.get_object(pk)
        if not feedback:
            return Response({"detail": "Feedback not found."}, status=status.HTTP_404_NOT_FOUND)
        if "is_read" in request.data:
            feedback.is_read = bool(request.data.get("is_read"))
            feedback.save(update_fields=["is_read"])
        return Response(_feedback_row(feedback, request))

    def delete(self, request, pk: int):
        feedback = self.get_object(pk)
        if not feedback:
            return Response({"detail": "Feedback not found."}, status=status.HTTP_404_NOT_FOUND)
        feedback.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# --- careers -----------------------------------------------------------------

JOB_ROLES = {c[0] for c in JobPost.Role.choices}


def _job_row(job) -> dict:
    return {
        "id": job.pk,
        "role": job.role,
        "role_label": job.get_role_display(),
        "title": job.title,
        "blurb": job.blurb,
        "description": job.description,
        "is_active": job.is_active,
        "sort_order": job.sort_order,
        "applications_count": getattr(job, "applications_count", None)
        if getattr(job, "applications_count", None) is not None
        else job.applications.count(),
        "created_at": job.created_at,
    }


def _cv_url(application, request):
    if not application.cv:
        return None
    name = application.cv.name or ""
    if not name:
        return None
    from django.conf import settings

    # applicants/cv is not public — hand admin a short-lived signed URL on S3.
    if getattr(settings, "USE_S3", False):
        import os

        import boto3

        region = os.getenv("AWS_S3_REGION_NAME") or None
        client = boto3.client("s3", region_name=region)
        return client.generate_presigned_url(
            "get_object",
            Params={"Bucket": settings.AWS_STORAGE_BUCKET_NAME, "Key": name},
            ExpiresIn=3600,
        )
    url = application.cv.url
    return request.build_absolute_uri(url) if request and url.startswith("/") else url


def _application_row(row, request) -> dict:
    job = row.job
    return {
        "id": row.pk,
        "job_id": row.job_id,
        "job_title": job.title if job else "",
        "role": job.role if job else "",
        "role_label": job.get_role_display() if job else "",
        "name": row.name,
        "phone": row.phone,
        "cv": _cv_url(row, request),
        "cv_name": (row.cv.name or "").rsplit("/", 1)[-1] if row.cv else "",
        "is_read": row.is_read,
        "created_at": row.created_at,
    }


class AdminJobWriteSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=JobPost.Role.choices)
    title = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    blurb = serializers.CharField(max_length=800, required=False, allow_blank=True, default="")
    description = serializers.CharField(max_length=8000, required=False, allow_blank=True, default="")
    is_active = serializers.BooleanField(required=False, default=True)
    sort_order = serializers.IntegerField(required=False, default=0, min_value=0)


@extend_schema(tags=["Admin"])
class AdminJobListView(APIView):
    permission_classes = [IsAdminRole]
    pagination_class = AdminPagination

    def get(self, request):
        qs = JobPost.objects.annotate(applications_count=Count("applications"))
        q = (request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(
                Q(title__icontains=q)
                | Q(blurb__icontains=q)
                | Q(description__icontains=q)
                | Q(role__icontains=q)
            )
        paginator = AdminPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response([_job_row(row) for row in page])

    def post(self, request):
        serializer = AdminJobWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        job = JobPost.objects.create(
            role=data["role"],
            title=(data.get("title") or "").strip(),
            blurb=(data.get("blurb") or "").strip(),
            description=(data.get("description") or "").strip(),
            is_active=data.get("is_active", True),
            sort_order=data.get("sort_order") or 0,
        )
        _audit(
            request,
            action=PanelActivity.Action.JOB_CREATE,
            target=str(job.pk),
            message=f"Added job “{job.title}” ({job.get_role_display()})",
        )
        return Response(_job_row(job), status=status.HTTP_201_CREATED)


@extend_schema(tags=["Admin"])
class AdminJobDetailView(APIView):
    permission_classes = [IsAdminRole]

    def get_object(self, pk: int):
        return JobPost.objects.filter(pk=pk).first()

    def patch(self, request, pk: int):
        job = self.get_object(pk)
        if not job:
            return Response({"detail": "Job not found."}, status=status.HTTP_404_NOT_FOUND)
        serializer = AdminJobWriteSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if "role" in data:
            job.role = data["role"]
        if "title" in data:
            job.title = (data.get("title") or "").strip() or job.get_role_display()
        if "blurb" in data:
            job.blurb = (data.get("blurb") or "").strip()
        if "description" in data:
            job.description = (data.get("description") or "").strip()
        if "is_active" in data:
            job.is_active = bool(data["is_active"])
        if "sort_order" in data:
            job.sort_order = data["sort_order"] or 0
        job.save()
        _audit(
            request,
            action=PanelActivity.Action.JOB_UPDATE,
            target=str(job.pk),
            message=f"Updated job “{job.title}”",
        )
        return Response(_job_row(job))

    def delete(self, request, pk: int):
        job = self.get_object(pk)
        if not job:
            return Response({"detail": "Job not found."}, status=status.HTTP_404_NOT_FOUND)
        title = job.title
        job.delete()
        _audit(
            request,
            action=PanelActivity.Action.JOB_DELETE,
            target=str(pk),
            message=f"Deleted job “{title}”",
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Admin"])
class AdminJobApplicationListView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        qs = JobApplication.objects.select_related("job")
        unread = request.query_params.get("unread")
        if unread == "1":
            qs = qs.filter(is_read=False)
        job_id = request.query_params.get("job")
        if job_id:
            qs = qs.filter(job_id=job_id)
        q = (request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(
                Q(name__icontains=q)
                | Q(phone__icontains=q)
                | Q(job__title__icontains=q)
            )
        paginator = AdminPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response([_application_row(row, request) for row in page])


@extend_schema(tags=["Admin"])
class AdminJobApplicationDetailView(APIView):
    permission_classes = [IsAdminRole]

    def get_object(self, pk: int):
        return JobApplication.objects.select_related("job").filter(pk=pk).first()

    def get(self, request, pk: int):
        row = self.get_object(pk)
        if not row:
            return Response({"detail": "Application not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(_application_row(row, request))

    def patch(self, request, pk: int):
        row = self.get_object(pk)
        if not row:
            return Response({"detail": "Application not found."}, status=status.HTTP_404_NOT_FOUND)
        if "is_read" in request.data:
            row.is_read = bool(request.data.get("is_read"))
            row.save(update_fields=["is_read"])
        return Response(_application_row(row, request))

    def delete(self, request, pk: int):
        row = self.get_object(pk)
        if not row:
            return Response({"detail": "Application not found."}, status=status.HTTP_404_NOT_FOUND)
        row.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

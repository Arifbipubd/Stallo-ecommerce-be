from django.contrib import admin
from django.utils.html import format_html

from django.db.models import Count

from .models import (
    AddOn,
    Address,
    Category,
    Customer,
    CustomerFeedback,
    JobApplication,
    JobPost,
    MenuItem,
    Order,
    OrderActivity,
    OrderItem,
    Outlet,
    TodaysOffer,
)


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "item_count", "sort_order", "is_active")
    list_editable = ("sort_order", "is_active")
    search_fields = ("name",)
    fields = ("name", "slug", "sort_order", "is_active")
    readonly_fields = ("slug",)  # generated from the name on creation

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_items=Count("items"))

    @admin.display(description="Products", ordering="_items")
    def item_count(self, obj):
        return obj._items


def _thumb(item, height=44):
    if not item.image:
        return "-"
    return format_html(
        '<img src="{}" alt="" style="height:{}px;width:{}px;object-fit:cover;border-radius:8px">',
        item.image.url,
        height,
        round(height * 1.25),
    )


@admin.register(MenuItem)
class MenuItemAdmin(admin.ModelAdmin):
    list_display = ("thumb", "name", "category", "price", "is_available", "weekdays", "featured", "sort_order")
    list_display_links = ("thumb", "name")
    list_editable = ("price", "is_available", "featured", "sort_order")
    list_filter = ("category", "is_available", "featured")
    list_select_related = ("category",)
    search_fields = ("name", "slug")
    fields = (
        "name", "category", "price", "blurb", "image", "preview", "is_available", "weekdays", "featured", "sort_order", "slug",
    )
    readonly_fields = ("slug", "preview")  # slug: generated from the name on creation, never changed afterwards

    @admin.display(description="Picture")
    def thumb(self, obj):
        return _thumb(obj)

    @admin.display(description="Current picture")
    def preview(self, obj):
        return _thumb(obj, height=160)


@admin.register(TodaysOffer)
class TodaysOfferAdmin(admin.ModelAdmin):
    """Pick which menu items appear under "Today's offers"."""

    list_display = (
        "menu_item",
        "price",
        "offer_price",
        "discount",
        "category",
        "sort_order",
        "is_active",
        "weekdays",
        "start_time",
        "end_time",
        "available",
    )
    list_editable = ("offer_price", "sort_order", "is_active")
    fields = ("menu_item", "offer_price", "sort_order", "is_active", "weekdays", "start_time", "end_time")
    list_select_related = ("menu_item", "menu_item__category")
    autocomplete_fields = ("menu_item",)  # search the whole menu by name

    @admin.display(description="Regular price (৳)", ordering="menu_item__price")
    def price(self, obj):
        return obj.menu_item.price

    @admin.display(description="You save")
    def discount(self, obj):
        item = obj.menu_item
        if obj.offer_price is None or obj.offer_price >= item.price:
            return "-"
        return f"৳{item.price - obj.offer_price} ({round(100 * (item.price - obj.offer_price) / item.price)}% off)"

    @admin.display(description="Category", ordering="menu_item__category__name")
    def category(self, obj):
        return obj.menu_item.category

    @admin.display(description="On the menu", boolean=True)
    def available(self, obj):
        # an offer on an item that is switched off (or in a hidden category, or not scheduled today) is not shown
        return obj.menu_item.is_on_menu()


@admin.register(AddOn)
class AddOnAdmin(admin.ModelAdmin):
    """Standalone extras suggested when something is added to the cart."""

    list_display = ("name", "price", "sort_order", "is_active")
    list_editable = ("sort_order", "is_active")
    search_fields = ("name", "slug")
    fields = ("name", "price", "blurb", "image", "sort_order", "is_active")


@admin.register(Outlet)
class OutletAdmin(admin.ModelAdmin):
    list_display = ("name", "phone", "latitude", "longitude", "is_active", "sort_order")
    list_editable = ("is_active", "sort_order")
    fields = (
        "name",
        "slug",
        "address",
        "phone",
        "latitude",
        "longitude",
        "delivery_areas",
        "is_active",
        "sort_order",
    )


class AddressInline(admin.TabularInline):
    model = Address
    extra = 0
    fields = ("label", "address", "landmark", "is_default")


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ("name", "phone", "order_count", "created_at")
    search_fields = ("name", "phone")
    readonly_fields = ("user", "phone", "created_at")
    inlines = [AddressInline]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_orders=Count("orders"))

    @admin.display(description="Orders", ordering="_orders")
    def order_count(self, obj):
        return obj._orders

    def has_add_permission(self, request):
        return False  # customers sign up on the website


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    can_delete = False
    readonly_fields = ("menu_item", "addon", "name", "unit_price", "quantity", "line_total")
    fields = readonly_fields

    def has_add_permission(self, request, obj=None):
        return False


class OrderActivityInline(admin.TabularInline):
    model = OrderActivity
    extra = 0
    can_delete = False
    readonly_fields = ("created_at", "from_status", "to_status", "message", "actor")
    fields = readonly_fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = (
        "public_id",
        "customer_name",
        "phone",
        "email",
        "account",
        "mode",
        "pickup_time",
        "total",
        "payment_method",
        "payment_status",
        "status",
        "created_at",
    )
    list_filter = ("status", "mode", "payment_method", "payment_status", "created_at")
    search_fields = ("public_id", "customer_name", "phone", "email")
    date_hierarchy = "created_at"
    inlines = [OrderItemInline, OrderActivityInline]
    readonly_fields = (
        "public_id",
        "customer",
        "mode",
        "payment_method",
        "payment_status",
        "ssl_sessionkey",
        "ssl_val_id",
        "subtotal",
        "delivery_fee",
        "total",
        "created_at",
        "updated_at",
    )
    actions = ["mark_confirmed", "mark_preparing", "mark_out_for_delivery", "mark_completed", "mark_cancelled"]

    @admin.display(description="Account", boolean=True)
    def account(self, obj):
        return obj.customer_id is not None

    def _set(self, request, queryset, status):
        from .models import apply_completion_payment, log_order_activity

        count = 0
        actor = request.user.get_username()
        label = dict(Order.Status.choices).get(status, status)
        for order in queryset:
            old = order.status
            if old == status:
                continue
            order.status = status
            update_fields = ["status", "updated_at"]
            message = f"Status changed to {label}"
            if status == Order.Status.COMPLETED:
                pay_fields, pay_note = apply_completion_payment(order)
                update_fields.extend(pay_fields)
                if pay_note:
                    message = pay_note
            order.save(update_fields=update_fields)
            log_order_activity(
                order,
                from_status=old,
                to_status=status,
                message=message,
                actor=actor,
            )
            count += 1
        self.message_user(request, f"{count} order(s) updated.")

    @admin.action(description="Mark as confirmed")
    def mark_confirmed(self, request, queryset):
        self._set(request, queryset, Order.Status.CONFIRMED)

    @admin.action(description="Mark as preparing")
    def mark_preparing(self, request, queryset):
        self._set(request, queryset, Order.Status.PREPARING)

    @admin.action(description="Mark as out for delivery")
    def mark_out_for_delivery(self, request, queryset):
        self._set(request, queryset, Order.Status.OUT_FOR_DELIVERY)

    @admin.action(description="Mark as completed")
    def mark_completed(self, request, queryset):
        self._set(request, queryset, Order.Status.COMPLETED)

    @admin.action(description="Mark as cancelled")
    def mark_cancelled(self, request, queryset):
        self._set(request, queryset, Order.Status.CANCELLED)


@admin.register(CustomerFeedback)
class CustomerFeedbackAdmin(admin.ModelAdmin):
    list_display = ("name", "rating", "is_read", "phone", "created_at")
    list_filter = ("is_read", "rating", "created_at")
    search_fields = ("name", "phone", "email", "message")
    readonly_fields = ("created_at",)

    def _allowed(self, request) -> bool:
        from .admin_api import is_admin_or_above

        return bool(request.user.is_active and request.user.is_staff and is_admin_or_above(request.user))

    def has_module_permission(self, request):
        return self._allowed(request)

    def has_view_permission(self, request, obj=None):
        return self._allowed(request)

    def has_change_permission(self, request, obj=None):
        return self._allowed(request)

    def has_delete_permission(self, request, obj=None):
        return self._allowed(request)

    def has_add_permission(self, request):
        return False


@admin.register(JobPost)
class JobPostAdmin(admin.ModelAdmin):
    list_display = ("title", "role", "is_active", "sort_order", "created_at")
    list_filter = ("role", "is_active")
    search_fields = ("title", "blurb", "description")

    def _allowed(self, request) -> bool:
        from .admin_api import is_admin_or_above

        return bool(request.user.is_active and request.user.is_staff and is_admin_or_above(request.user))

    def has_module_permission(self, request):
        return self._allowed(request)

    def has_view_permission(self, request, obj=None):
        return self._allowed(request)

    def has_change_permission(self, request, obj=None):
        return self._allowed(request)

    def has_delete_permission(self, request, obj=None):
        return self._allowed(request)

    def has_add_permission(self, request):
        return self._allowed(request)


@admin.register(JobApplication)
class JobApplicationAdmin(admin.ModelAdmin):
    list_display = ("name", "phone", "job", "is_read", "created_at")
    list_filter = ("is_read", "job__role", "created_at")
    search_fields = ("name", "phone", "job__title")
    readonly_fields = ("created_at",)

    def _allowed(self, request) -> bool:
        from .admin_api import is_admin_or_above

        return bool(request.user.is_active and request.user.is_staff and is_admin_or_above(request.user))

    def has_module_permission(self, request):
        return self._allowed(request)

    def has_view_permission(self, request, obj=None):
        return self._allowed(request)

    def has_change_permission(self, request, obj=None):
        return self._allowed(request)

    def has_delete_permission(self, request, obj=None):
        return self._allowed(request)

    def has_add_permission(self, request):
        return False

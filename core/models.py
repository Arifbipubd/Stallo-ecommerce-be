import secrets

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils.text import slugify

from .images import (
    addon_image_path,
    cv_file_path,
    feedback_image_path,
    menu_image_path,
    optimize,
    validate_cv_file,
    validate_image_size,
)

# No 0/O/1/I so order numbers are easy to read out over the phone.
_ORDER_ID_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def clean_weekdays(days) -> list[int]:
    """The valid weekdays (0=Mon … 6=Sun) in a stored schedule, sorted. Empty means "every day"."""
    if not isinstance(days, list):
        return []
    return sorted({d for d in days if isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6})


def _new_public_id() -> str:
    return "ST-" + "".join(secrets.choice(_ORDER_ID_ALPHABET) for _ in range(6))


def make_unique_slug(instance, source: str, fallback: str) -> str:
    """
    Slug from `source` (e.g. the name), made unique within the model: "wings", "wings-2", "wings-3"…
    Only used when an object is first created; an existing slug never changes, because the
    storefront cart and past orders refer to it.
    """
    model = type(instance)
    base = (slugify(source) or fallback)[:50].strip("-") or fallback
    slug, n = base, 2
    while model.objects.filter(slug=slug).exclude(pk=instance.pk).exists():
        suffix = f"-{n}"
        slug = f"{base[: 50 - len(suffix)]}{suffix}"
        n += 1
    return slug


class Category(models.Model):
    """A menu section (Burgers, Combos…). Manage these in the admin panel."""

    slug = models.SlugField(unique=True, blank=True, editable=False, help_text="Made from the name automatically.")
    name = models.CharField(max_length=80, unique=True)
    sort_order = models.PositiveIntegerField(default=0, help_text="Smaller numbers show first.")
    is_active = models.BooleanField(default=True, help_text="Untick to hide the category and all its items.")

    class Meta:
        ordering = ["sort_order", "id"]
        verbose_name_plural = "categories"

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = make_unique_slug(self, self.name, "category")
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class MenuItem(models.Model):
    # Same id the storefront uses (e.g. "bucket-26"), so cart lines map 1:1.
    # Generated from the name when a product is created; never changed afterwards.
    slug = models.SlugField(unique=True, blank=True, editable=False, help_text="Made from the name automatically.")
    name = models.CharField(max_length=120)
    price = models.PositiveIntegerField(help_text="Price in BDT (whole taka).")
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="items")
    blurb = models.CharField(max_length=300, blank=True)
    image = models.ImageField(
        upload_to=menu_image_path,
        validators=[validate_image_size],
        help_text="Required. Any photo up to 8 MB: it is resized and stored for you.",
    )
    featured = models.BooleanField(default=False)
    is_available = models.BooleanField(default=True, help_text="Untick to take it off the menu completely.")
    # Empty list = every day. Otherwise it is only on the menu (and orderable) on these weekdays (0=Mon … 6=Sun).
    weekdays = models.JSONField(
        default=list,
        blank=True,
        help_text="Weekdays this item is on the menu (0=Mon … 6=Sun). Empty = every day.",
    )
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def clean(self):
        super().clean()
        days = self.weekdays if isinstance(self.weekdays, list) else []
        if any(isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 6 for d in days):
            raise ValidationError({"weekdays": "Weekdays must be integers from 0 (Mon) to 6 (Sun)."})

    def normalized_weekdays(self) -> list[int]:
        return clean_weekdays(self.weekdays)

    def runs_on(self, weekday: int | None = None) -> bool:
        """True if the schedule allows this item on the given weekday (local today if omitted)."""
        from django.utils import timezone

        day = timezone.localdate().weekday() if weekday is None else weekday
        days = self.normalized_weekdays()
        return not days or day in days

    def is_on_menu(self, weekday: int | None = None) -> bool:
        """
        True if customers can see and order this item: switched on, its category shown, and scheduled for
        the given weekday (local today if omitted). This is the one rule the menu, offers, extras and orders share.
        """
        return self.is_available and self.category.is_active and self.runs_on(weekday)

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = make_unique_slug(self, self.name, "item")
        old_image = ""
        if self.pk:
            old_image = MenuItem.objects.filter(pk=self.pk).values_list("image", flat=True).first() or ""
        if self.image and not self.image._committed:  # a new upload: shrink it before it is stored
            self.image = optimize(self.image)
        super().save(*args, **kwargs)
        if old_image and old_image != (self.image.name or ""):  # replaced or removed: don't leave the old file behind
            self.image.storage.delete(old_image)

    @property
    def offer_price(self):
        """
        The lower price while this item is one of today's active offers, else None.
        An offer price that is not below the regular price (say the menu price was cut later) is ignored.
        """
        try:
            offer = self.offer
        except ObjectDoesNotExist:
            return None
        if offer.runs_on() and offer.offer_price is not None and offer.offer_price < self.price:
            return offer.offer_price
        return None

    @property
    def current_price(self) -> int:
        """What a customer pays per piece right now: the offer price if there is one, else the menu price."""
        offer_price = self.offer_price
        return self.price if offer_price is None else offer_price

    def __str__(self):
        return f"{self.name} (৳{self.price})"


@receiver(post_delete, sender=MenuItem)
def _delete_picture_with_item(sender, instance, **kwargs):
    if instance.image:
        instance.image.storage.delete(instance.image.name)


class TodaysOffer(models.Model):
    """
    A menu item the admin has picked for "Today's offers". The item itself (name, price,
    category) is still managed under Menu items: this only says which ones to show.
    """

    # Matches datetime.date.weekday(): Monday=0 … Sunday=6.
    WEEKDAY_LABELS = (
        (0, "Monday"),
        (1, "Tuesday"),
        (2, "Wednesday"),
        (3, "Thursday"),
        (4, "Friday"),
        (5, "Saturday"),
        (6, "Sunday"),
    )

    menu_item = models.OneToOneField(MenuItem, on_delete=models.CASCADE, related_name="offer")
    # Empty means "listed as an offer but no special price": it sells at the regular price.
    offer_price = models.PositiveIntegerField(
        null=True, blank=False, help_text="What the customer pays today (৳). Must be lower than the regular price."
    )
    sort_order = models.PositiveIntegerField(default=0, help_text="Smaller numbers show first.")
    is_active = models.BooleanField(default=True, help_text="Untick to hide it today without removing it.")
    # Empty list = every day. Otherwise only these weekdays (0=Mon … 6=Sun).
    weekdays = models.JSONField(
        default=list,
        blank=True,
        help_text="Weekdays this offer runs (0=Mon … 6=Sun). Empty = every day.",
    )
    # Both blank = all day. Otherwise customers only see the deal inside this local-time window.
    start_time = models.TimeField(
        null=True,
        blank=True,
        help_text="Local time the offer becomes live (blank = from the start of the day).",
    )
    end_time = models.TimeField(
        null=True,
        blank=True,
        help_text="Local time the offer stops (blank = until the end of the day).",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sort_order", "id"]
        verbose_name = "today's offer"
        verbose_name_plural = "today's offers"

    def clean(self):
        super().clean()
        item = getattr(self, "menu_item", None) if self.menu_item_id else None
        if item is not None and self.offer_price is not None and self.offer_price >= item.price:
            raise ValidationError(
                {"offer_price": f"The offer price must be lower than the regular price (৳{item.price})."}
            )
        days = self.weekdays if isinstance(self.weekdays, list) else []
        bad = [d for d in days if not isinstance(d, int) or d < 0 or d > 6]
        if bad:
            raise ValidationError({"weekdays": "Weekdays must be integers from 0 (Mon) to 6 (Sun)."})

    def normalized_weekdays(self) -> list[int]:
        return clean_weekdays(self.weekdays)

    def in_time_window(self, at_time=None) -> bool:
        """True if local time is inside start_time–end_time (empty bounds = all day)."""
        if self.start_time is None and self.end_time is None:
            return True
        from django.utils import timezone

        now = at_time if at_time is not None else timezone.localtime().time().replace(microsecond=0)
        start = self.start_time
        end = self.end_time
        if start is not None and end is not None:
            if start <= end:
                return start <= now <= end
            # Overnight window (e.g. 22:00 → 02:00).
            return now >= start or now <= end
        if start is not None:
            return now >= start
        return now <= end

    def runs_on(self, weekday: int | None = None) -> bool:
        """
        True if this offer should show now (or on a given weekday).
        When weekday is omitted, also requires the current local time to be in the window.
        """
        if not self.is_active:
            return False
        from django.utils import timezone

        day = timezone.localdate().weekday() if weekday is None else weekday
        days = self.normalized_weekdays()
        if days and day not in days:
            return False
        if weekday is None:
            return self.in_time_window()
        return True

    def __str__(self):
        return self.menu_item.name


class AddOn(models.Model):
    """
    A standalone extra ("Make it a meal") suggested when a customer adds something to the cart.
    Managed on its own in admin — not linked to a menu item.
    """

    slug = models.SlugField(unique=True, blank=True, editable=False, help_text="Made from the name automatically.")
    name = models.CharField(max_length=120)
    price = models.PositiveIntegerField(help_text="Price in BDT (whole taka).")
    blurb = models.CharField(max_length=300, blank=True, default="")
    image = models.ImageField(
        upload_to=addon_image_path,
        blank=True,
        validators=[validate_image_size],
        help_text="Optional photo up to 8 MB; resized before storage.",
    )
    sort_order = models.PositiveIntegerField(default=0, help_text="Smaller numbers show first.")
    is_active = models.BooleanField(default=True, help_text="Untick to stop suggesting it without removing it.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sort_order", "id"]
        verbose_name = "add-on"
        verbose_name_plural = "add-ons"

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = make_unique_slug(self, self.name, "addon")
        old_image = ""
        if self.pk:
            old_image = AddOn.objects.filter(pk=self.pk).values_list("image", flat=True).first() or ""
        if self.image and not self.image._committed:
            self.image = optimize(self.image)
        super().save(*args, **kwargs)
        if old_image and old_image != (self.image.name or ""):
            self.image.storage.delete(old_image)

    def __str__(self):
        return self.name


@receiver(post_delete, sender=AddOn)
def _delete_picture_with_addon(sender, instance, **kwargs):
    if instance.image:
        instance.image.storage.delete(instance.image.name)


class Outlet(models.Model):
    slug = models.SlugField(unique=True)
    name = models.CharField(max_length=120)
    address = models.CharField(max_length=300)
    phone = models.CharField(max_length=20)
    # Used to enforce the delivery radius. Leave empty until set in the admin panel.
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    # One area name per line. Delivery needs a match here AND ≤ DELIVERY_RADIUS_KM by road.
    delivery_areas = models.TextField(
        blank=True,
        default="",
        help_text="Neighbourhoods this outlet delivers to, one per line. Required together with the map pin radius.",
    )
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.name

    @property
    def has_coordinates(self) -> bool:
        return self.latitude is not None and self.longitude is not None

    def delivery_area_list(self) -> list[str]:
        return [line.strip() for line in (self.delivery_areas or "").splitlines() if line.strip()]


class Customer(models.Model):
    """
    A customer account. Log in with phone number + password (the phone is also the Django
    username, so passwords are hashed and managed by django.contrib.auth).
    """

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="customer")
    phone = models.CharField(max_length=11, unique=True, help_text="Normalised 01XXXXXXXXX.")
    name = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} · {self.phone}"


class Address(models.Model):
    """A saved delivery address (Home, Office…). One per customer is the default."""

    MAX_PER_CUSTOMER = 2

    customer = models.ForeignKey(Customer, on_delete=models.CASCADE, related_name="addresses")
    label = models.CharField(max_length=30, default="Home")
    address = models.TextField()
    landmark = models.CharField(max_length=200, blank=True)
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-is_default", "-created_at"]
        verbose_name_plural = "addresses"

    def __str__(self):
        return f"{self.label}: {self.address[:40]}"


class Order(models.Model):
    class Mode(models.TextChoices):
        DELIVERY = "delivery", "Delivery"
        TAKEAWAY = "takeaway", "Takeaway"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending (needs confirmation call)"
        CONFIRMED = "confirmed", "Confirmed"
        PREPARING = "preparing", "Preparing"
        OUT_FOR_DELIVERY = "out_for_delivery", "Out for delivery"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"
        UNFINISHED = "unfinished", "Unfinished"

    class Payment(models.TextChoices):
        COD = "cod", "Cash on delivery"
        SSL = "ssl", "Online payment (SSLCommerz)"

    class PaymentStatus(models.TextChoices):
        UNPAID = "unpaid", "Unpaid"
        PAID = "paid", "Paid"
        FAILED = "failed", "Failed"

    public_id = models.CharField(max_length=12, unique=True, editable=False)
    mode = models.CharField(max_length=10, choices=Mode.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    payment_method = models.CharField(max_length=10, choices=Payment.choices, default=Payment.COD)
    payment_status = models.CharField(
        max_length=10,
        choices=PaymentStatus.choices,
        default=PaymentStatus.UNPAID,
        help_text="Online: unpaid until SSLCommerz confirms. COD becomes paid when the order is completed.",
    )
    ssl_sessionkey = models.CharField(max_length=100, blank=True, default="")
    ssl_val_id = models.CharField(max_length=100, blank=True, default="")

    # Set when the customer was logged in; guest orders leave this empty.
    customer = models.ForeignKey(Customer, null=True, blank=True, on_delete=models.SET_NULL, related_name="orders")
    customer_name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20)
    email = models.EmailField(blank=True, default="", help_text="Customer email for the order confirmation.")
    address = models.TextField(blank=True)
    landmark = models.CharField(max_length=200, blank=True)
    outlet = models.ForeignKey(Outlet, null=True, blank=True, on_delete=models.SET_NULL, related_name="orders")
    notes = models.TextField(blank=True)
    # Takeaway only. Empty means "as soon as possible".
    pickup_time = models.DateTimeField(null=True, blank=True, help_text="When the customer will collect (takeaway). Empty = as soon as possible.")

    subtotal = models.PositiveIntegerField(help_text="Items total, before delivery.")
    delivery_fee = models.PositiveIntegerField(default=0, help_text="Flat delivery charge. 0 for takeaway.")
    total = models.PositiveIntegerField(help_text="Subtotal + delivery fee: what the customer pays in cash.")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if not self.public_id:
            for _ in range(10):
                candidate = _new_public_id()
                if not Order.objects.filter(public_id=candidate).exists():
                    self.public_id = candidate
                    break
            else:  # pragma: no cover - astronomically unlikely
                raise RuntimeError("Could not generate a unique order id")
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.public_id} · {self.customer_name} · ৳{self.total}"


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    menu_item = models.ForeignKey(MenuItem, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    addon = models.ForeignKey(AddOn, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    # Snapshot so old orders keep their name/price if the menu changes later.
    name = models.CharField(max_length=120)
    unit_price = models.PositiveIntegerField()
    quantity = models.PositiveIntegerField()

    @property
    def line_total(self) -> int:
        return self.unit_price * self.quantity

    @property
    def catalog_id(self) -> str:
        if self.menu_item_id:
            return self.menu_item.slug
        if self.addon_id:
            return self.addon.slug
        return ""

    def __str__(self):
        return f"{self.quantity} × {self.name}"


class OrderActivity(models.Model):
    """Status / lifecycle events for an order (kitchen activity log)."""

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="activities")
    from_status = models.CharField(max_length=20, blank=True, default="")
    to_status = models.CharField(max_length=20)
    message = models.CharField(max_length=240)
    actor = models.CharField(max_length=120, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.order.public_id}: {self.message}"


def log_order_activity(
    order: Order,
    *,
    to_status: str,
    message: str,
    from_status: str = "",
    actor: str = "",
) -> OrderActivity:
    return OrderActivity.objects.create(
        order=order,
        from_status=from_status or "",
        to_status=to_status,
        message=message,
        actor=(actor or "").strip()[:120],
    )


def apply_completion_payment(order: Order) -> tuple[list[str], str | None]:
    """
    When an order is completed: mark COD as paid. Unpaid/failed SSL is treated as
    cash collected → COD + paid. Returns (extra update_fields, optional activity note).
    """
    update_fields: list[str] = []
    note: str | None = None
    ssl_not_paid = (
        order.payment_method == Order.Payment.SSL
        and order.payment_status
        in (Order.PaymentStatus.UNPAID, Order.PaymentStatus.FAILED)
    )
    if ssl_not_paid:
        order.payment_method = Order.Payment.COD
        order.payment_status = Order.PaymentStatus.PAID
        update_fields.extend(["payment_method", "payment_status"])
        note = "Completed as COD · Paid (online payment was not completed)"
    elif order.payment_method == Order.Payment.COD and order.payment_status != Order.PaymentStatus.PAID:
        order.payment_status = Order.PaymentStatus.PAID
        update_fields.append("payment_status")
    return update_fields, note


class PanelActivity(models.Model):
    """Audit trail of panel actions (auth, users, orders, menu, outlets, …)."""

    class Action(models.TextChoices):
        LOGIN = "login", "Logged in"
        LOGOUT = "logout", "Logged out"
        PASSWORD_CHANGE = "password_change", "Changed own password"
        PASSWORD_RESET = "password_reset", "Reset another user's password"
        USER_CREATE = "user_create", "Created user"
        USER_UPDATE = "user_update", "Updated user"
        USER_DELETE = "user_delete", "Deleted user"
        ORDER_STATUS = "order_status", "Changed order status"
        MENU_CREATE = "menu_create", "Added menu item"
        MENU_UPDATE = "menu_update", "Updated menu item"
        MENU_DELETE = "menu_delete", "Deleted menu item"
        CATEGORY_CREATE = "category_create", "Added category"
        CATEGORY_UPDATE = "category_update", "Updated category"
        CATEGORY_DELETE = "category_delete", "Deleted category"
        OFFER_CREATE = "offer_create", "Added offer"
        OFFER_UPDATE = "offer_update", "Updated offer"
        OFFER_DELETE = "offer_delete", "Deleted offer"
        ADDON_CREATE = "addon_create", "Added add-on"
        ADDON_UPDATE = "addon_update", "Updated add-on"
        ADDON_DELETE = "addon_delete", "Deleted add-on"
        OUTLET_CREATE = "outlet_create", "Added outlet"
        OUTLET_UPDATE = "outlet_update", "Updated outlet"
        OUTLET_DELETE = "outlet_delete", "Deleted outlet"
        JOB_CREATE = "job_create", "Added job"
        JOB_UPDATE = "job_update", "Updated job"
        JOB_DELETE = "job_delete", "Deleted job"

    action = models.CharField(max_length=32, choices=Action.choices)
    actor_username = models.CharField(max_length=150, blank=True, default="")
    # Username, order id, menu name, outlet name, etc.
    target_username = models.CharField(max_length=150, blank=True, default="")
    message = models.CharField(max_length=400)
    ip_address = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "panel activities"

    def __str__(self):
        return f"{self.actor_username}: {self.message}"


def log_panel_activity(
    *,
    action: str,
    message: str,
    actor_username: str = "",
    target_username: str = "",
    ip_address: str = "",
) -> PanelActivity:
    return PanelActivity.objects.create(
        action=action,
        actor_username=(actor_username or "").strip()[:150],
        target_username=(target_username or "").strip()[:150],
        message=(message or "").strip()[:400],
        ip_address=(ip_address or "").strip()[:64],
    )


class CustomerFeedback(models.Model):
    """Website /feedback submissions (optional photo stored on S3 under menu/)."""

    name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    message = models.TextField(max_length=2000)
    rating = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Optional 1–5 stars.",
    )
    image = models.ImageField(
        upload_to=feedback_image_path,
        blank=True,
        validators=[validate_image_size],
        help_text="Optional photo up to 8 MB; resized before storage.",
    )
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "customer feedback"
        verbose_name_plural = "customer feedback"

    def clean(self):
        if self.rating is not None and (self.rating < 1 or self.rating > 5):
            raise ValidationError({"rating": "Rating must be between 1 and 5."})

    def save(self, *args, **kwargs):
        old_image = ""
        if self.pk:
            old_image = (
                CustomerFeedback.objects.filter(pk=self.pk).values_list("image", flat=True).first() or ""
            )
        if self.image and not self.image._committed:
            self.image = optimize(self.image)
        super().save(*args, **kwargs)
        if old_image and old_image != (self.image.name or ""):
            self.image.storage.delete(old_image)

    def __str__(self):
        return f"{self.name}: {self.message[:40]}"


@receiver(post_delete, sender=CustomerFeedback)
def _delete_feedback_picture(sender, instance, **kwargs):
    if instance.image:
        instance.image.storage.delete(instance.image.name)


class JobPost(models.Model):
    """A vacancy shown on the public /career page. Managed by admin / superuser."""

    class Role(models.TextChoices):
        TEAM_MEMBER = "team_member", "Team Member"
        IN_CHARGE = "in_charge", "In-charge"
        RIDER = "rider", "Rider"
        CASHIER = "cashier", "Cashier"

    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        blank=True,
        default="",
        help_text="Unused. Applicants pick positions on the website.",
    )
    title = models.CharField(max_length=120)
    blurb = models.TextField(max_length=800, blank=True, default="")
    description = models.TextField(
        blank=True,
        default="",
        help_text="Full job description shown on the website vacancy page.",
    )
    is_active = models.BooleanField(default=True, help_text="Untick to hide from the website without deleting.")
    sort_order = models.PositiveIntegerField(default=0, help_text="Smaller numbers show first.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sort_order", "-created_at"]
        verbose_name = "job post"
        verbose_name_plural = "job posts"

    def save(self, *args, **kwargs):
        self.title = (self.title or "").strip()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.title


class JobApplication(models.Model):
    """A career application: name, phone, and CV stored on S3 under applicants/cv/."""

    job = models.ForeignKey(JobPost, on_delete=models.CASCADE, related_name="applications")
    name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20)
    positions = models.JSONField(default=list, blank=True)
    note = models.TextField(max_length=2000, blank=True, default="")
    cv = models.FileField(upload_to=cv_file_path, validators=[validate_cv_file])
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "job application"
        verbose_name_plural = "job applications"
        constraints = [
            models.UniqueConstraint(fields=["job", "phone"], name="uniq_job_application_phone"),
        ]

    def position_labels(self):
        labels = dict(JobPost.Role.choices)
        return [labels.get(value, value) for value in (self.positions or [])]

    def __str__(self):
        return f"{self.name} · {self.job_id}"


@receiver(post_delete, sender=JobApplication)
def _delete_application_cv(sender, instance, **kwargs):
    if instance.cv:
        instance.cv.storage.delete(instance.cv.name)

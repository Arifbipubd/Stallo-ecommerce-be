import re

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.db import transaction
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from . import hours
from .models import AddOn, Address, Category, Customer, MenuItem, Order, OrderItem, Outlet

_PHONE_RE = re.compile(r"^(?:\+?88)?(01[3-9]\d{8})$")

def normalize_phone(value: str) -> str:
    match = _PHONE_RE.match(re.sub(r"[\s-]", "", value))
    if not match:
        raise serializers.ValidationError("Enter a valid Bangladeshi mobile number, e.g. 01719 517 242.")
    return match.group(1)


MAX_LINES = 30
MAX_QTY = 50


class CategorySerializer(serializers.ModelSerializer):
    id = serializers.CharField(source="slug")

    class Meta:
        model = Category
        fields = ["id", "name"]


class MenuItemSerializer(serializers.ModelSerializer):
    id = serializers.CharField(source="slug")
    # the category's id (slug); its display name is available from /api/categories/
    category = serializers.CharField(source="category.slug")
    category_name = serializers.CharField(source="category.name")
    # price is the regular price; offer_price is the lower price today when it is one of today's offers
    # (otherwise null). Orders are charged offer_price when there is one.
    offer_price = serializers.IntegerField(read_only=True, allow_null=True)
    # the product's own picture (a full URL, normally on S3), or null: the storefront then shows a placeholder
    image = serializers.SerializerMethodField()

    class Meta:
        model = MenuItem
        fields = ["id", "name", "price", "offer_price", "category", "category_name", "blurb", "image", "featured"]

    @extend_schema_field(OpenApiTypes.URI)
    def get_image(self, obj):
        if not obj.image:
            return None
        url = obj.image.url
        request = self.context.get("request")
        # S3 gives a full address already; local files give "/media/..." which needs this server's address
        return request.build_absolute_uri(url) if request and url.startswith("/") else url


class PublicAddOnSerializer(serializers.ModelSerializer):
    """Same shape as MenuItemSerializer so the storefront can reuse extras UI."""

    id = serializers.CharField(source="slug")
    offer_price = serializers.SerializerMethodField()
    category = serializers.SerializerMethodField()
    category_name = serializers.SerializerMethodField()
    featured = serializers.SerializerMethodField()
    image = serializers.SerializerMethodField()

    class Meta:
        model = AddOn
        fields = ["id", "name", "price", "offer_price", "category", "category_name", "blurb", "image", "featured"]

    def get_offer_price(self, obj):
        return None

    def get_category(self, obj):
        return "addons"

    def get_category_name(self, obj):
        return "Add-ons"

    def get_featured(self, obj):
        return False

    @extend_schema_field(OpenApiTypes.URI)
    def get_image(self, obj):
        if not obj.image:
            return None
        url = obj.image.url
        request = self.context.get("request")
        return request.build_absolute_uri(url) if request and url.startswith("/") else url


class PickupSlotSerializer(serializers.Serializer):
    """Documentation only: one bookable pickup time."""

    value = serializers.CharField(help_text="Send this as `pickup_time`.")
    label = serializers.CharField(help_text="For display, e.g. 3:45 pm.")


class PickupDaySerializer(serializers.Serializer):
    date = serializers.DateField()
    label = serializers.CharField(help_text="Today or Tomorrow.")
    slots = PickupSlotSerializer(many=True)


class PickupSlotsSerializer(serializers.Serializer):
    open_now = serializers.BooleanField(help_text="False when the outlets are closed, so 'as soon as possible' is not on offer.")
    opens_at = serializers.CharField(required=False, help_text="Next opening time label when closed.")
    lead_minutes = serializers.IntegerField(help_text="Earliest pickup is this many minutes from now.")
    days = PickupDaySerializer(many=True)


class OutletSerializer(serializers.ModelSerializer):
    id = serializers.CharField(source="slug")

    class Meta:
        model = Outlet
        fields = ["id", "name", "address", "phone"]


class OrderLineInputSerializer(serializers.Serializer):
    id = serializers.CharField(max_length=60)
    qty = serializers.IntegerField(min_value=1, max_value=MAX_QTY)


class OrderCreateSerializer(serializers.Serializer):
    """
    Validates a checkout payload and creates the order.

    Prices are never taken from the client: every line is priced from the menu in the
    database at the moment the order is placed.
    """

    mode = serializers.ChoiceField(choices=Order.Mode.choices)
    name = serializers.CharField(min_length=2, max_length=120)
    phone = serializers.CharField(max_length=20, allow_blank=False, trim_whitespace=True)
    email = serializers.EmailField(required=False, allow_blank=True, max_length=254, default="")
    address = serializers.CharField(required=False, allow_blank=True, max_length=500, default="")
    landmark = serializers.CharField(required=False, allow_blank=True, max_length=200, default="")
    outlet = serializers.CharField(required=False, allow_blank=True, max_length=60, default="")
    notes = serializers.CharField(required=False, allow_blank=True, max_length=500, default="")
    pickup_time = serializers.DateTimeField(
        required=False, allow_null=True, default=None,
        help_text="Takeaway only: when you'll collect (ISO 8601). Leave out for as soon as possible. "
        "Get the choices from GET /api/pickup-slots/.",
    )
    payment_method = serializers.ChoiceField(
        choices=Order.Payment.choices,
        default=Order.Payment.COD,
        required=False,
        help_text="`cod` (cash) or `ssl` (SSLCommerz online). Online needs store credentials on the server.",
    )
    items = OrderLineInputSerializer(many=True, allow_empty=False)

    def validate_payment_method(self, value):
        from . import sslcommerz

        if value == Order.Payment.SSL and not sslcommerz.configured():
            raise serializers.ValidationError(
                "Online payment is not available right now. Please choose cash on delivery."
            )
        return value

    def validate_phone(self, value):
        if not value or not str(value).strip():
            raise serializers.ValidationError("Mobile number is required.")
        return normalize_phone(value)

    def validate_email(self, value):
        return (value or "").strip().lower()

    def validate_items(self, value):
        merged: dict[str, int] = {}
        for line in value:
            merged[line["id"]] = merged.get(line["id"], 0) + line["qty"]
        if len(merged) > MAX_LINES:
            raise serializers.ValidationError(f"An order can have at most {MAX_LINES} different items.")
        if any(qty > MAX_QTY for qty in merged.values()):
            raise serializers.ValidationError(f"You can order at most {MAX_QTY} of one item.")

        found_menu = {
            m.slug: m for m in MenuItem.objects.select_related("category", "offer").filter(slug__in=merged.keys())
        }
        found_addons = {
            a.slug: a for a in AddOn.objects.filter(slug__in=merged.keys(), is_active=True)
        }
        lines = []
        missing = []
        unavailable = []
        for slug, qty in merged.items():
            if slug in found_menu:
                item = found_menu[slug]
                if not item.is_on_menu():
                    unavailable.append(item.name)
                else:
                    lines.append({"kind": "menu", "item": item, "qty": qty})
            elif slug in found_addons:
                lines.append({"kind": "addon", "item": found_addons[slug], "qty": qty})
            else:
                missing.append(slug)
        if missing:
            raise serializers.ValidationError(f"Unknown menu item: {', '.join(missing)}.")
        if unavailable:
            raise serializers.ValidationError(f"Sorry, not available right now: {', '.join(unavailable)}.")
        return lines

    def validate(self, attrs):
        if not hours.is_open_now():
            raise serializers.ValidationError(hours.closed_order_message())
        mode = attrs["mode"]
        if mode == Order.Mode.DELIVERY:
            if len(attrs.get("address", "").strip()) < 8:
                raise serializers.ValidationError({"address": "Add your full delivery address."})
            from . import geo

            address = attrs.get("address", "").strip()
            if not Outlet.objects.filter(is_active=True, latitude__isnull=False, longitude__isnull=False).exists():
                raise serializers.ValidationError(
                    {
                        "address": "Delivery is temporarily unavailable. Please choose takeaway, or call us to order."
                    }
                )
            nearest, _distance_km = geo.nearest_outlet_within_radius(address)
            if nearest is None:
                # Distinguish "could not find address" vs "too far" when possible.
                if geo.geocode_address(address) is None:
                    raise serializers.ValidationError(
                        {
                            "address": "We couldn't find that address. Add more detail (area, road, landmark), or choose takeaway."
                        }
                    )
                radius = geo.delivery_radius_km()
                raise serializers.ValidationError(
                    {
                        "address": (
                            f"Sorry, we only deliver within {radius:g} km of our outlets. "
                            "Please choose takeaway, or use an address closer to a branch."
                        )
                    }
                )
            attrs["outlet"] = nearest
            attrs["pickup_time"] = None  # only meaningful for takeaway
        else:
            slug = attrs.get("outlet", "")
            outlet = Outlet.objects.filter(slug=slug, is_active=True).first() if slug else None
            if outlet is None:
                raise serializers.ValidationError({"outlet": "Choose the outlet you'll collect from."})
            attrs["outlet"] = outlet
            attrs["address"] = ""
            attrs["landmark"] = ""
            if attrs.get("pickup_time"):
                problem = hours.check_pickup_time(attrs["pickup_time"])
                if problem:
                    raise serializers.ValidationError({"pickup_time": problem})
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        lines = validated_data["items"]
        request = self.context.get("request")
        user = getattr(request, "user", None)
        customer = getattr(user, "customer", None) if user and user.is_authenticated else None
        def unit_price(line):
            item = line["item"]
            return item.current_price if line["kind"] == "menu" else item.price

        subtotal = sum(unit_price(l) * l["qty"] for l in lines)
        # delivery orders pay a flat fee; takeaway is free. Decided here, never by the client.
        delivery_fee = settings.DELIVERY_FEE if validated_data["mode"] == Order.Mode.DELIVERY else 0
        method = validated_data.get("payment_method") or Order.Payment.COD
        order = Order.objects.create(
            mode=validated_data["mode"],
            customer_name=validated_data["name"].strip(),
            phone=validated_data["phone"],
            email=validated_data["email"],
            address=validated_data["address"].strip(),
            landmark=validated_data["landmark"].strip(),
            outlet=validated_data["outlet"],
            notes=validated_data["notes"].strip(),
            pickup_time=validated_data.get("pickup_time"),
            payment_method=method,
            payment_status=Order.PaymentStatus.UNPAID,
            subtotal=subtotal,
            delivery_fee=delivery_fee,
            total=subtotal + delivery_fee,
            customer=customer,
        )
        if customer and order.mode == Order.Mode.DELIVERY and not customer.addresses.exists():
            # First delivery order: remember the address (as their default) for next time.
            Address.objects.create(
                customer=customer, label="Home", address=order.address, landmark=order.landmark, is_default=True
            )
        OrderItem.objects.bulk_create(
            OrderItem(
                order=order,
                menu_item=l["item"] if l["kind"] == "menu" else None,
                addon=l["item"] if l["kind"] == "addon" else None,
                name=l["item"].name,
                unit_price=unit_price(l),
                quantity=l["qty"],
            )
            for l in lines
        )
        from .models import log_order_activity

        log_order_activity(
            order,
            to_status=order.status,
            message="Order placed",
            actor=order.customer_name,
        )
        return order


class ReceiptLineSerializer(serializers.Serializer):
    """Shape of one line in the receipt (documentation only)."""

    id = serializers.CharField()
    name = serializers.CharField()
    qty = serializers.IntegerField()
    unit_price = serializers.IntegerField()
    line_total = serializers.IntegerField()


class OrderReceiptSerializer(serializers.ModelSerializer):
    """What the customer gets back after placing an order."""

    order_id = serializers.CharField(source="public_id")
    outlet = serializers.CharField(source="outlet.name", default=None)
    items = serializers.SerializerMethodField()
    payment_url = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            "order_id",
            "status",
            "mode",
            "payment_method",
            "payment_status",
            "payment_url",
            "outlet",
            "pickup_time",
            "subtotal",
            "delivery_fee",
            "total",
            "items",
        ]

    def get_payment_url(self, order):
        return self.context.get("payment_url")

    @extend_schema_field(ReceiptLineSerializer(many=True))
    def get_items(self, order):
        return [
            {
                "id": i.catalog_id,
                "name": i.name,
                "qty": i.quantity,
                "unit_price": i.unit_price,
                "line_total": i.line_total,
            }
            for i in order.items.select_related("menu_item", "addon")
        ]


class OrderHistorySerializer(OrderReceiptSerializer):
    """A past order in the customer's account."""

    class Meta(OrderReceiptSerializer.Meta):
        fields = OrderReceiptSerializer.Meta.fields + ["created_at", "address", "landmark", "notes"]


# ---- Customer accounts -------------------------------------------------------------------

MIN_PASSWORD = 6  # short on purpose: our customers are often not comfortable with long passwords


class RegisterSerializer(serializers.Serializer):
    name = serializers.CharField(min_length=2, max_length=120)
    phone = serializers.CharField(max_length=20)
    password = serializers.CharField(
        min_length=MIN_PASSWORD, max_length=128, write_only=True, trim_whitespace=False,
        error_messages={"min_length": f"Use at least {MIN_PASSWORD} characters."},
    )

    def validate_phone(self, value):
        phone = normalize_phone(value)
        if get_user_model().objects.filter(username=phone).exists():
            raise serializers.ValidationError("An account with this number already exists. Please log in.")
        return phone

    @transaction.atomic
    def create(self, validated_data):
        user = get_user_model().objects.create_user(
            username=validated_data["phone"],
            password=validated_data["password"],
            first_name=validated_data["name"].strip()[:150],
        )
        return Customer.objects.create(user=user, phone=validated_data["phone"], name=validated_data["name"].strip())


class LoginSerializer(serializers.Serializer):
    phone = serializers.CharField(max_length=20)
    password = serializers.CharField(max_length=128, write_only=True, trim_whitespace=False)

    def validate_phone(self, value):
        return normalize_phone(value)

    def validate(self, attrs):
        user = authenticate(username=attrs["phone"], password=attrs["password"])
        customer = getattr(user, "customer", None) if user else None
        if customer is None:
            # Same message for "no such number" and "wrong password".
            raise serializers.ValidationError({"password": "Phone number or password is not right."})
        attrs["customer"] = customer
        return attrs


class CustomerSerializer(serializers.ModelSerializer):
    orders_count = serializers.IntegerField(source="orders.count", read_only=True)

    class Meta:
        model = Customer
        fields = ["name", "phone", "orders_count", "created_at"]
        read_only_fields = ["phone", "created_at"]
        extra_kwargs = {"name": {"min_length": 2}}


class AddressSerializer(serializers.ModelSerializer):
    label = serializers.CharField(max_length=30, required=False, default="Home")
    address = serializers.CharField(min_length=8, max_length=500, error_messages={
        "min_length": "Add your full delivery address.",
        "blank": "Add your full delivery address.",
    })
    landmark = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")

    class Meta:
        model = Address
        fields = ["id", "label", "address", "landmark", "is_default"]
        read_only_fields = ["id"]

    def validate(self, attrs):
        customer = self.context["request"].user.customer
        if self.instance is None and customer.addresses.count() >= Address.MAX_PER_CUSTOMER:
            raise serializers.ValidationError(
                f"You can save up to {Address.MAX_PER_CUSTOMER} addresses. Please remove one first."
            )
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        customer = self.context["request"].user.customer
        # the first address is always the default
        make_default = validated_data.get("is_default") or not customer.addresses.exists()
        if make_default:
            customer.addresses.update(is_default=False)
        validated_data["is_default"] = make_default
        return Address.objects.create(customer=customer, **validated_data)

    @transaction.atomic
    def update(self, instance, validated_data):
        if validated_data.get("is_default"):
            instance.customer.addresses.exclude(pk=instance.pk).update(is_default=False)
        elif validated_data.get("is_default") is False and instance.is_default:
            # can't un-default the only default; pick another via "make default"
            validated_data["is_default"] = True
        return super().update(instance, validated_data)


class ChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password = serializers.CharField(
        min_length=MIN_PASSWORD, max_length=128, write_only=True, trim_whitespace=False,
        error_messages={"min_length": f"Use at least {MIN_PASSWORD} characters."},
    )

    def validate_current_password(self, value):
        if not self.context["request"].user.check_password(value):
            raise serializers.ValidationError("That isn't your current password.")
        return value


class AuthResponseSerializer(serializers.Serializer):
    """Documentation only: what register/login return."""

    token = serializers.CharField()
    customer = CustomerSerializer()

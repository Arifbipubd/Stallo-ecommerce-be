import re

from drf_spectacular.utils import OpenApiExample, extend_schema, inline_serializer
from rest_framework import generics, permissions, serializers, status
from rest_framework.authtoken.models import Token
from rest_framework.decorators import api_view
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from django.conf import settings
from django.db import IntegrityError
from django.db.models import Q

from . import hours
from .auth import SoftTokenAuthentication
from .models import AddOn, Address, Category, JobApplication, JobPost, MenuItem, Order, Outlet
from .serializers import (
    AddressSerializer,
    AuthResponseSerializer,
    CategorySerializer,
    ChangePasswordSerializer,
    CustomerSerializer,
    LoginSerializer,
    OrderHistorySerializer,
    PublicAddOnSerializer,
    RegisterSerializer,
    MenuItemSerializer,
    OrderCreateSerializer,
    OrderReceiptSerializer,
    OutletSerializer,
    PickupSlotsSerializer,
    normalize_phone,
)


@extend_schema(
    tags=["System"],
    responses=inline_serializer(
        "Health",
        {"status": serializers.CharField(), "service": serializers.CharField()},
    ),
)
@api_view(["GET"])
def health(request):
    """Simple liveness check the storefront (or a monitor) can call."""
    return Response({"status": "ok", "service": "stallo-backend"})


@extend_schema(tags=["Menu"], summary="List orderable menu items")
class MenuListView(generics.ListAPIView):
    """All menu items that can currently be ordered."""

    queryset = MenuItem.objects.filter(is_available=True, category__is_active=True).select_related("category", "offer")
    serializer_class = MenuItemSerializer
    pagination_class = None

    def list(self, request, *args, **kwargs):
        # Honor each item's weekday schedule (empty weekdays = every day).
        items = [m for m in self.get_queryset() if m.runs_on()]
        return Response(self.get_serializer(items, many=True).data)


@extend_schema(tags=["Menu"], summary="List menu categories (in display order)")
class CategoryListView(generics.ListAPIView):
    queryset = Category.objects.filter(is_active=True)
    serializer_class = CategorySerializer
    pagination_class = None


@extend_schema(
    tags=["Menu"],
    summary="Today's offers",
    description=(
        "The menu items the admin picked for today's offers, in order. Same shape as /api/menu/: `price` is the "
        "regular price and `offer_price` the lower price today (null when no special price was set)."
    ),
)
class TodaysOffersView(generics.ListAPIView):
    serializer_class = MenuItemSerializer
    pagination_class = None

    def get_queryset(self):
        return (
            MenuItem.objects.filter(offer__is_active=True, is_available=True, category__is_active=True)
            .select_related("category", "offer")
            .order_by("offer__sort_order", "offer__id")
        )

    def list(self, request, *args, **kwargs):
        # Honor per-offer weekday + time window (empty weekdays/times = always on when active).
        items = [m for m in self.get_queryset() if m.runs_on() and m.offer.runs_on()]
        serializer = self.get_serializer(items, many=True)
        return Response(serializer.data)


@extend_schema(
    tags=["Menu"],
    summary="Add-ons (extras suggested with an item)",
    description=(
        "Standalone extras the admin created, in order. Same shape as /api/menu/. To buy one, add it to the "
        "order like any other item (send its `id` as a line)."
    ),
)
class AddOnsView(generics.ListAPIView):
    serializer_class = PublicAddOnSerializer
    pagination_class = None

    def get_queryset(self):
        return AddOn.objects.filter(is_active=True).order_by("sort_order", "id")


@extend_schema(
    tags=["Orders"],
    summary="Takeaway pickup times",
    description=(
        "The times a customer can still choose to collect a takeaway order today, on the quarter "
        "hour. Send the chosen `value` as `pickup_time` when placing the order; leave it out for as soon as "
        "possible."
    ),
    responses=PickupSlotsSerializer,
)
@api_view(["GET"])
def pickup_slots(request):
    return Response(
        {
            "open_now": hours.is_open_now(),
            "opens_at": hours.next_open_label(),
            "lead_minutes": settings.PICKUP_LEAD_MINUTES,
            "days": hours.pickup_days(),
        }
    )


@extend_schema(tags=["Outlets"], summary="List active outlets")
class OutletListView(generics.ListAPIView):
    queryset = Outlet.objects.filter(is_active=True)
    serializer_class = OutletSerializer
    pagination_class = None


@extend_schema(
    tags=["Orders"],
    summary="Check whether an address is within delivery range",
    description="Geocodes the address and compares it to outlet pins (DELIVERY_RADIUS_KM).",
)
@api_view(["POST"])
def delivery_check(request):
    from . import geo

    address = str(request.data.get("address") or "").strip()
    radius = geo.delivery_radius_km()
    if len(address) < 8:
        return Response(
            {
                "deliverable": False,
                "nearest_outlet": None,
                "distance_km": None,
                "radius_km": radius,
                "message": "Add your full delivery address.",
            }
        )

    ready = Outlet.objects.filter(is_active=True, latitude__isnull=False, longitude__isnull=False).exclude(
        delivery_areas=""
    )
    if not ready.exists():
        return Response(
            {
                "deliverable": False,
                "nearest_outlet": None,
                "distance_km": None,
                "radius_km": radius,
                "message": "Delivery is temporarily unavailable. Please choose takeaway, or call us to order.",
            }
        )

    nearest, distance_km = geo.nearest_outlet_within_radius(address)
    if nearest is not None:
        outlet_name = nearest.name.strip()
        # "Mirpur" → "Mirpur Branch"; leave names that already say Branch/Office alone.
        if not re.search(r"(?i)\b(branch|office|kitchen)\b", outlet_name):
            outlet_name = f"{outlet_name} Branch"
        return Response(
            {
                "deliverable": True,
                "nearest_outlet": {"id": nearest.slug, "name": nearest.name},
                "distance_km": distance_km,
                "radius_km": radius,
                "message": f"We can deliver from {outlet_name}.",
            }
        )

    if geo.geocode_address(address) is None:
        return Response(
            {
                "deliverable": False,
                "nearest_outlet": None,
                "distance_km": None,
                "radius_km": radius,
                "message": "We couldn't find that address. Add more detail, or choose takeaway.",
            }
        )

    return Response(
        {
            "deliverable": False,
            "nearest_outlet": None,
            "distance_km": None,
            "radius_km": radius,
            "message": geo.delivery_reject_message(address, radius_km=radius),
        }
    )


@extend_schema(
    tags=["Orders"],
    summary="Place a cash-on-delivery order",
    description=(
        "Prices come from the menu in the database. Delivery needs an address; "
        "takeaway needs an outlet id and may pick a pickup_time (see /api/pickup-slots/). Errors are 400 with {field: [messages]}; "
        "too many orders from one IP gives 429."
    ),
    request=OrderCreateSerializer,
    auth=[{"tokenAuth": []}, {}],  # login is optional
    responses={
        201: OrderReceiptSerializer,
        400: inline_serializer("OrderValidationError", {"field": serializers.ListField(child=serializers.CharField())}),
        429: None,
    },
    examples=[
        OpenApiExample(
            "Delivery",
            request_only=True,
            value={
                "mode": "delivery",
                "name": "Bipu Das",
                "phone": "01719 517 242",
                "email": "bipu@example.com",
                "address": "House 12, Road 5, Dhanmondi, Dhaka",
                "landmark": "Near the mosque",
                "notes": "Extra spicy please",
                "items": [{"id": "garlic-wings", "qty": 2}],
            },
        ),
        OpenApiExample(
            "Takeaway",
            request_only=True,
            value={
                "mode": "takeaway",
                "name": "Bipu Das",
                "phone": "+8801719517242",
                "email": "bipu@example.com",
                "outlet": "mirpur",
                "items": [{"id": "garlic-wings", "qty": 1}],
            },
        ),
    ],
)
class OrderCreateView(APIView):
    """Place an order (cash on delivery or SSLCommerz online). Anonymous, rate limited per IP."""

    # Optional login: if a valid token is sent the order is linked to that customer's account.
    authentication_classes = [SoftTokenAuthentication]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "orders"

    def post(self, request):
        serializer = OrderCreateSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        order = serializer.save()

        payment_url = None
        if order.payment_method == Order.Payment.SSL:
            from . import sslcommerz

            try:
                payment_url = sslcommerz.initiate_payment(order)
            except sslcommerz.SslcommerzError as exc:
                # Drop the unpaid shell order so the customer can retry cleanly.
                order.delete()
                return Response({"payment_method": [exc.message]}, status=status.HTTP_400_BAD_REQUEST)
        else:
            from .emails import send_order_emails

            send_order_emails(order)

        return Response(
            OrderReceiptSerializer(order, context={"payment_url": payment_url}).data,
            status=status.HTTP_201_CREATED,
        )


def _auth_payload(customer):
    token, _ = Token.objects.get_or_create(user=customer.user)
    return {"token": token.key, "customer": CustomerSerializer(customer).data}


@extend_schema(
    tags=["Account"],
    summary="Create a customer account",
    description="Sign up with name, phone number and password. Returns a token to send as `Authorization: Token <key>`.",
    request=RegisterSerializer,
    responses={201: AuthResponseSerializer},
)
class RegisterView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        customer = serializer.save()
        return Response(_auth_payload(customer), status=status.HTTP_201_CREATED)


@extend_schema(
    tags=["Account"],
    summary="Log in with phone number and password",
    request=LoginSerializer,
    responses={200: AuthResponseSerializer},
)
class LoginView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(_auth_payload(serializer.validated_data["customer"]))


@extend_schema(tags=["Account"], summary="Log out (invalidates the token)", request=None, responses={204: None})
class LogoutView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        Token.objects.filter(user=request.user).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Account"])
class MeView(generics.RetrieveUpdateAPIView):
    """Your profile and saved delivery address."""

    permission_classes = [permissions.IsAuthenticated]
    serializer_class = CustomerSerializer
    http_method_names = ["get", "patch", "head", "options"]

    def get_object(self):
        return self.request.user.customer


@extend_schema(tags=["Account"], summary="My past orders (newest first)")
class MyOrdersView(generics.ListAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = OrderHistorySerializer
    pagination_class = None

    def get_queryset(self):
        return Order.objects.filter(customer=self.request.user.customer).prefetch_related("items").select_related("outlet")[:50]


@extend_schema(tags=["Account"], summary="Change password", request=ChangePasswordSerializer, responses={204: None})
class ChangePasswordView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def post(self, request):
        serializer = ChangePasswordSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        request.user.set_password(serializer.validated_data["new_password"])
        request.user.save(update_fields=["password"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class _MyAddresses:
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = AddressSerializer
    pagination_class = None

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Address.objects.none()
        return Address.objects.filter(customer=self.request.user.customer)


@extend_schema(tags=["Account"])
class AddressListCreateView(_MyAddresses, generics.ListCreateAPIView):
    """My saved delivery addresses (default first). The first one you save becomes the default."""


@extend_schema(tags=["Account"])
class AddressDetailView(_MyAddresses, generics.RetrieveUpdateDestroyAPIView):
    """Edit, set as default (`is_default: true`) or delete a saved address."""

    http_method_names = ["get", "patch", "delete", "head", "options"]

    def perform_destroy(self, instance):
        was_default = instance.is_default
        customer = instance.customer
        instance.delete()
        if was_default:  # hand the default to the newest remaining address
            nxt = customer.addresses.order_by("-created_at").first()
            if nxt:
                nxt.is_default = True
                nxt.save(update_fields=["is_default"])


# --- public feedback ---------------------------------------------------------

class FeedbackCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    phone = serializers.CharField(max_length=20)
    email = serializers.EmailField(required=False, allow_blank=True, default="")
    message = serializers.CharField(max_length=2000)
    image = serializers.ImageField(required=False, allow_null=True)

    def validate_name(self, value):
        name = (value or "").strip()
        if len(name) < 2:
            raise serializers.ValidationError("Please enter your name.")
        return name

    def validate_phone(self, value):
        phone = re.sub(r"\s+", "", (value or "").strip())
        digits = re.sub(r"\D", "", phone)
        if len(digits) < 10:
            raise serializers.ValidationError("Enter a valid mobile number.")
        return phone

    def validate_message(self, value):
        message = (value or "").strip()
        if len(message) < 10:
            raise serializers.ValidationError("Please write a bit more detail (at least 10 characters).")
        return message


@extend_schema(tags=["Feedback"], summary="Submit customer feedback")
class FeedbackCreateView(APIView):
    """Public form: name, phone, and message required; optional email and photo."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "orders"

    def post(self, request):
        from .models import CustomerFeedback

        serializer = FeedbackCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        feedback = CustomerFeedback(
            name=data["name"],
            phone=data["phone"],
            email=(data.get("email") or "").strip(),
            message=data["message"],
            rating=None,
        )
        image = data.get("image")
        if image:
            feedback.image = image
        feedback.save()
        return Response(
            {"id": feedback.pk, "message": "Thanks — we got your feedback."},
            status=status.HTTP_201_CREATED,
        )


# --- public careers ----------------------------------------------------------

class CareerListView(APIView):
    """Active vacancies for the website /career page."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        rows = JobPost.objects.filter(is_active=True)
        return Response(
            [
                {
                    "id": row.pk,
                    "title": row.title,
                    "blurb": row.blurb,
                }
                for row in rows
            ]
        )


class CareerDetailView(APIView):
    """One live vacancy, including the full job description."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get(self, request, pk: int):
        job = JobPost.objects.filter(pk=pk, is_active=True).first()
        if not job:
            return Response({"detail": "That vacancy is no longer open."}, status=status.HTTP_404_NOT_FOUND)
        return Response(
            {
                "id": job.pk,
                "title": job.title,
                "blurb": job.blurb,
                "description": job.description,
                "positions": [
                    {"value": value, "label": label} for value, label in JobPost.Role.choices
                ],
            }
        )


class PositionListField(serializers.ListField):
    """Accept repeated multipart keys or a JSON list of role values."""

    child = serializers.ChoiceField(choices=JobPost.Role.choices)
    default_error_messages = {
        **serializers.ListField.default_error_messages,
        "required": "Please choose at least one position.",
        "empty": "Please choose at least one position.",
        "not_a_list": "Please choose at least one position.",
    }

    def get_value(self, dictionary):
        if hasattr(dictionary, "getlist"):
            values = dictionary.getlist(self.field_name)
            if len(values) == 1 and isinstance(values[0], str):
                raw = values[0].strip()
                if raw.startswith("["):
                    import json

                    try:
                        parsed = json.loads(raw)
                    except json.JSONDecodeError:
                        parsed = None
                    if isinstance(parsed, list):
                        return parsed
            return values
        return super().get_value(dictionary)


class CareerApplySerializer(serializers.Serializer):
    job_id = serializers.IntegerField()
    name = serializers.CharField(max_length=120)
    phone = serializers.CharField(max_length=20)
    positions = PositionListField(allow_empty=False)
    note = serializers.CharField(max_length=2000, required=False, allow_blank=True, default="")
    cv = serializers.FileField()

    def validate_name(self, value):
        name = (value or "").strip()
        if len(name) < 2:
            raise serializers.ValidationError("Please enter your name.")
        return name

    def validate_phone(self, value):
        return normalize_phone(value)

    def validate_positions(self, value):
        seen = []
        for item in value:
            if item not in seen:
                seen.append(item)
        if not seen:
            raise serializers.ValidationError("Please choose at least one position.")
        return seen

    def validate_note(self, value):
        return (value or "").strip()

    def validate_cv(self, value):
        from .images import validate_cv_file
        from django.core.exceptions import ValidationError as DjangoValidationError

        try:
            validate_cv_file(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0] if exc.messages else "Invalid CV file.") from exc
        return value

    def validate_job_id(self, value):
        job = JobPost.objects.filter(pk=value, is_active=True).first()
        if not job:
            raise serializers.ValidationError("That vacancy is no longer open.")
        return value

    def validate(self, attrs):
        job_id = attrs.get("job_id")
        phone = attrs.get("phone")
        if job_id and phone:
            already = JobApplication.objects.filter(job_id=job_id).filter(
                Q(phone=phone) | Q(phone=f"+88{phone}") | Q(phone=f"88{phone}")
            )
            if already.exists():
                raise serializers.ValidationError(
                    {"phone": "You already applied for this position earlier."}
                )
        return attrs


@extend_schema(tags=["Careers"], summary="Apply for a vacancy")
class CareerApplyView(APIView):
    authentication_classes = []
    permission_classes = [permissions.AllowAny]
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "orders"

    def post(self, request):
        serializer = CareerApplySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        job = JobPost.objects.get(pk=data["job_id"])
        application = JobApplication(
            job=job,
            name=data["name"],
            phone=data["phone"],
            positions=data["positions"],
            note=data.get("note") or "",
        )
        application.cv = data["cv"]
        application.full_clean()
        try:
            application.save()
        except IntegrityError:
            return Response(
                {"phone": ["You already applied for this position earlier."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(
            {"id": application.pk, "message": "Thanks — we received your application."},
            status=status.HTTP_201_CREATED,
        )

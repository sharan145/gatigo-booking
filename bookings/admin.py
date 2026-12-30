from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.utils.html import format_html
from unfold.admin import ModelAdmin

from .models import (
    Booking,
    ContactMessage,
    Destination,
    Payment,
    RazorpayPayment,
    Review,
    SeatLock,
    UserProfile,
)

User = get_user_model()


@admin.action(description="Delete selected records permanently")
def force_delete_selected(modeladmin, request, queryset):
    count, _ = queryset.delete()
    modeladmin.message_user(
        request,
        f"Successfully deleted {count} record(s).",
        level=messages.SUCCESS,
    )


def delete_button_link(obj, label="Delete"):
    route_name = f"admin:{obj._meta.app_label}_{obj._meta.model_name}_delete"
    url = reverse(route_name, args=[obj.pk])
    return format_html(
        '<a href="{}" style="background:#fee2e2;color:#dc2626;padding:4px 10px;'
        'border-radius:6px;font-weight:600;text-decoration:none;">{}</a>',
        url,
        label,
    )


# ---------------------------------------------------------------------------
# Custom User Admin
# ---------------------------------------------------------------------------
try:
    admin.site.unregister(User)
except admin.sites.NotRegistered:
    pass


@admin.register(User)
class CustomUserAdmin(BaseUserAdmin, ModelAdmin):
    list_display = ("username", "email", "is_staff", "is_active", "delete_row")
    actions = [force_delete_selected]

    @admin.display(description="Delete")
    def delete_row(self, obj):
        return delete_button_link(obj)


# ---------------------------------------------------------------------------
# Booking Admin
# ---------------------------------------------------------------------------
@admin.register(Booking)
class BookingAdmin(ModelAdmin):
    list_display = (
        "serial_no",
        "passenger_name",
        "service_type",
        "title",
        "date",
        "price",
        "is_checked_in",
        "delete_row",
    )
    list_filter = ("service_type", "is_checked_in")
    search_fields = ("passenger_name", "title", "user_email", "boarding_pass_ref")
    ordering = ("id",)
    actions = [force_delete_selected]

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        self._row_ids = list(qs.values_list("id", flat=True))
        return qs

    @admin.display(description="ID")
    def serial_no(self, obj):
        try:
            return self._row_ids.index(obj.id) + 1
        except ValueError:
            return obj.id

    @admin.display(description="Delete")
    def delete_row(self, obj):
        return delete_button_link(obj)


# ---------------------------------------------------------------------------
# Destination Admin
# ---------------------------------------------------------------------------
@admin.register(Destination)
class DestinationAdmin(ModelAdmin):
    list_display = (
        "title",
        "service_type",
        "price",
        "source",
        "destination",
        "rating",
        "delete_row",
    )
    search_fields = ("title", "destination", "source")
    list_filter = ("service_type",)
    actions = ["add_all_dashboard_destinations", force_delete_selected]

    @admin.display(description="Delete")
    def delete_row(self, obj):
        return delete_button_link(obj)

    @admin.action(description="Quick Add Authentic Indian Destinations & Services (Inc. Taxis)")
    def add_all_dashboard_destinations(self, request, queryset):
        all_items = [
            # --- Indian Flights ---
            ("Bengaluru to New Delhi Flight", "flights", "₹5,499", "Bengaluru (BLR)", "New Delhi (DEL)"),
            ("Mumbai to Goa Flight", "flights", "₹3,200", "Mumbai (BOM)", "Goa (GOI)"),
            ("Hyderabad to Bengaluru Flight", "flights", "₹3,850", "Hyderabad (HYD)", "Bengaluru (BLR)"),
            ("Delhi to Srinagar Flight", "flights", "₹6,100", "New Delhi (DEL)", "Srinagar (SXR)"),
            ("Chennai to Mumbai Flight", "flights", "₹4,500", "Chennai (MAA)", "Mumbai (BOM)"),

            # --- Top Indian Hotels ---
            ("The Taj Mahal Palace", "hotels", "₹14,500", "Mumbai", "Mumbai"),
            ("ITC Grand Chola", "hotels", "₹11,000", "Chennai", "Chennai"),
            ("The Leela Palace", "hotels", "₹13,500", "Bengaluru", "Bengaluru"),
            ("Trident Hotel", "hotels", "₹9,800", "Jaipur", "Jaipur"),
            ("JW Marriott Resort & Spa", "hotels", "₹12,500", "Goa", "Goa"),

            # --- Indian Railways ---
            ("Vande Bharat Express", "trains", "₹1,850", "New Delhi", "Varanasi"),
            ("Mumbai Rajdhani Express", "trains", "₹2,400", "Mumbai Central", "New Delhi"),
            ("Chennai-Bengaluru Shatabdi", "trains", "₹1,250", "Chennai Central", "Bengaluru"),
            ("Goa Express", "trains", "₹950", "Vasco da Gama", "Kulem"),

            # --- Popular Bus Routes ---
            ("KSRTC Airavat Club Class AC", "buses", "₹1,199", "Bengaluru", "Goa"),
            ("Neeta Travels Volvo Multi-Axle", "buses", "₹850", "Mumbai", "Pune"),
            ("Orange Tours & Travels Sleeper", "buses", "₹1,100", "Hyderabad", "Bengaluru"),
            ("SRS Travels Luxury AC", "buses", "₹950", "Chennai", "Madurai"),

            # --- Indian Taxis & Cabs ---
            ("Kempegowda Int. Airport Drop", "taxis", "₹899", "Bengaluru City", "KIA Airport (BLR)"),
            ("Mumbai to Pune Expressway Cab", "taxis", "₹2,600", "Mumbai", "Pune"),
            ("Coimbatore to Ooty Hill Station Cab", "taxis", "₹2,200", "Coimbatore", "Ooty"),
            ("Delhi to Agra Taj Mahal Cab Tour", "taxis", "₹3,400", "New Delhi", "Agra"),
        ]

        added_count = 0
        for title, stype, price_val, src, dest in all_items:
            _, created = Destination.objects.update_or_create(
                title=title,
                defaults={
                    "service_type": stype,
                    
                    "price": price_val,
                    "source": src,
                    "destination": dest,
                    "description": f"Experience seamless travel with GatiGo {stype} from {src} to {dest}.",
                    "rating": "4.9",
                },
            )
            if created:
                added_count += 1

        self.message_user(
            request,
            f"Successfully refreshed database with {added_count} authentic Indian items!",
            level=messages.SUCCESS,
        )


# ---------------------------------------------------------------------------
# Other Models
# ---------------------------------------------------------------------------
@admin.register(UserProfile)
class UserProfileAdmin(ModelAdmin):
    actions = [force_delete_selected]


@admin.register(RazorpayPayment)
class RazorpayPaymentAdmin(ModelAdmin):
    actions = [force_delete_selected]


@admin.register(Payment)
class PaymentAdmin(ModelAdmin):
    actions = [force_delete_selected]


@admin.register(Review)
class ReviewAdmin(ModelAdmin):
    actions = [force_delete_selected]


@admin.register(ContactMessage)
class ContactMessageAdmin(ModelAdmin):
    list_display = ["message_only"]
    actions = [force_delete_selected]

    @admin.display(description="Contact message")
    def message_only(self, obj):
        from django.utils.html import format_html
        msg = getattr(obj, "message", "") or getattr(obj, "body", "") or getattr(obj, "content", "") or str(obj)
        sender = getattr(obj, "name", "") or getattr(obj, "full_name", "") or getattr(obj, "user", "") or ""
        email = getattr(obj, "email", "") or ""
        phone = getattr(obj, "phone", "") or getattr(obj, "mobile", "") or ""
        subject = getattr(obj, "subject", "") or ""
        booking_ref = getattr(obj, "booking_id", "") or getattr(obj, "booking_code", "") or getattr(obj, "booking", "") or ""
        created = str(getattr(obj, "created_at", "") or getattr(obj, "created", "") or getattr(obj, "timestamp", "") or "")
        return format_html(
            '<button type="button" class="gg-open-msg" '            'data-msg="{}" data-sender="{}" data-email="{}" data-phone="{}" '            'data-subject="{}" data-booking="{}" data-created="{}" '            'style="padding:4px 12px;border-radius:999px;border:none;background:#16a34a;color:#fff;font-weight:600;cursor:pointer;">'
            'Message</button>',
            msg, sender, email, phone, subject, booking_ref, created
        )


@admin.register(SeatLock)
class SeatLockAdmin(ModelAdmin):
    actions = [force_delete_selected]


if Booking in admin.site._registry:
    admin.site.unregister(Booking)
admin.site.register(Booking, BookingAdmin)
from django.urls import reverse
from unfold.decorators import display


def _safe_reverse(view_name, booking_id):
    try:
        return reverse(view_name, args=[booking_id])
    except Exception:
        return ""


@display(
    description="Service",
    ordering="service_type",
    label={
        "flights": "success",
        "trains": "info",
        "buses": "warning",
        "hotels": "primary",
    },
)
def service_badge(obj):
    val = (getattr(obj, "service_type", "") or "").lower()
    return val, val.capitalize() if val else "General"


@display(
    description="Booking Status",
    ordering="status",
    label={
        "confirmed": "success",
        "upcoming": "success",
        "completed": "success",
        "pending": "warning",
        "cancelled": "danger",
        "failed": "danger",
    },
)
def booking_status_badge(obj):
    val = (getattr(obj, "status", "") or "").lower()
    return val, val.capitalize() if val else "Unknown"


@display(
    description="Payment Status",
    ordering="status",
    label={
        "success": "success",
        "paid": "success",
        "captured": "success",
        "pending": "warning",
        "authorized": "warning",
        "failed": "danger",
        "refunded": "danger",
    },
)
def payment_status_badge(obj):
    val = (getattr(obj, "status", "") or "").lower()
    return val, val.capitalize() if val else "Unknown"


@display(description="Ticket Actions", dropdown=True)
def ticket_dropdown(obj):
    items = []
    for title, url_name in [
        ("View E-Ticket", "success_view"),
        ("Download PDF", "download_ticket_view"),
        ("QR Pass", "qr_ticket_view"),
    ]:
        href = _safe_reverse(url_name, obj.pk)
        if href:
            items.append({"title": title, "link": href})
    return {
        "title": "Ticket Links",
        "items": items,
    }

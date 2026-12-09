from django.conf import settings
from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone
from django.utils.crypto import get_random_string
from django.db import models

class SupportMessage(models.Model):
    name = models.CharField(max_length=120)
    email = models.EmailField()
    phone = models.CharField(max_length=20, blank=True, default="")
    subject = models.CharField(max_length=200)
    message = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.name} - {self.subject}"


class Ticket(models.Model):
    pnr = models.CharField(max_length=10, unique=True)
    passenger_name = models.CharField(max_length=100)
    source = models.CharField(max_length=100)
    destination = models.CharField(max_length=100)
    booking_date = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"PNR: {self.pnr} - {self.passenger_name}"


class PromoCode(models.Model):
    code = models.CharField(max_length=50, unique=True)
    discount_amount = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        help_text="Flat discount amount in ₹ (e.g., 100.00)",
    )
    is_active = models.BooleanField(default=True)
    valid_until = models.DateField(null=True, blank=True)

    def __str__(self):
        return f"{self.code} (-₹{self.discount_amount})"


class SeatLock(models.Model):
    STATUS = (("held", "Held"), ("booked", "Booked"))
    title = models.CharField(max_length=255)
    travel_date = models.CharField(max_length=50)
    seat = models.CharField(max_length=20)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    order_id = models.CharField(max_length=100, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="held")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["title", "travel_date", "seat"],
                name="unique_seat_per_trip",
            ),
        ]

    def __str__(self):
        return f"{self.title} - Seat {self.seat} ({self.status})"


class UserProfile(models.Model):
    """Extra info for a user (phone number is used for Twilio SMS)."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile"
    )
    phone = models.CharField(max_length=20, blank=True, default="")

    def __str__(self):
        return f"{self.user.username} ({self.phone or 'no phone'})"


class Booking(models.Model):
    """Single Booking model with web check-in fields."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True
    )
    passenger_name = models.CharField(max_length=150, blank=True, null=True)
    service_type = models.CharField(max_length=50)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True, null=True)
    price = models.CharField(max_length=50)  # e.g., "₹2835.00"
    source = models.CharField(max_length=100, blank=True, null=True)
    destination = models.CharField(max_length=100, blank=True, null=True)
    date = models.CharField(max_length=100, blank=True, null=True)
    seat_number = models.CharField(max_length=255, blank=True, null=True)
    phone_number = models.CharField(max_length=15, blank=True, null=True)
    extra = models.TextField(blank=True, null=True)  # seats / hotel details / payment id
    user_email = models.EmailField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # --- Web check-in ---
    is_checked_in = models.BooleanField(default=False)
    checked_in_at = models.DateTimeField(null=True, blank=True)
    boarding_pass_ref = models.CharField(
        max_length=50, blank=True, null=True, unique=True
    )
    assigned_seat = models.CharField(max_length=10, blank=True, null=True)

    def __str__(self):
        identifier = self.user.username if self.user else self.user_email
        return f"{identifier} - {self.title} ({self.service_type})"

    @staticmethod
    def _new_boarding_pass_ref():
        """e.g. BP-9X87A2 (retries until unused)."""
        while True:
            ref = "BP-" + get_random_string(
                length=6, allowed_chars="ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
            )
            if not Booking.objects.filter(boarding_pass_ref=ref).exists():
                return ref

    def save(self, *args, **kwargs):
        if not self.boarding_pass_ref:
            self.boarding_pass_ref = self._new_boarding_pass_ref()
        super().save(*args, **kwargs)

    def check_in(self, seat=None):
        """Marks the booking as checked in."""
        if self.is_checked_in:
            return False
        self.is_checked_in = True
        self.checked_in_at = timezone.now()
        if seat:
            self.assigned_seat = seat
        self.save(update_fields=["is_checked_in", "checked_in_at", "assigned_seat"])
        return True


class Destination(models.Model):
    SERVICE_CHOICES = [
        ("flights", "Flights"),
        ("hotels", "Hotels"),
        ("trains", "Trains"),
        ("buses", "Buses"),
        ("Cabs", "Cabs"),
    ]

    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    price = models.CharField(max_length=50, default="₹499")
    rating = models.CharField(max_length=10, blank=True, null=True, default="4.8")
    image_url = models.URLField(max_length=500, blank=True, null=True)
    service_type = models.CharField(
        max_length=50, choices=SERVICE_CHOICES, default="hotels"
    )
    source = models.CharField(max_length=100, blank=True, default="")
    destination = models.CharField(max_length=100, blank=True, default="")

    def __str__(self):
        return f"{self.title} ({self.get_service_type_display()})"


class RazorpayPayment(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )
    order_id = models.CharField(max_length=100, unique=True)
    payment_id = models.CharField(max_length=100, blank=True, null=True)
    signature = models.CharField(max_length=255, blank=True, null=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=10, default="INR")
    status = models.CharField(max_length=50, default="Pending")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Order: {self.order_id} - {self.status}"


class Payment(models.Model):
    booking_id = models.CharField(max_length=100)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    razorpay_payment_id = models.CharField(max_length=100, blank=True, null=True)
    status = models.CharField(max_length=20, default="Pending")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Payment {self.booking_id} - {self.status}"


class Review(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    destination_name = models.CharField(max_length=100)
    rating = models.PositiveIntegerField(default=5)
    comment = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user.username} - {self.rating} Stars"


class ContactMessage(models.Model):
    name = models.CharField(max_length=100)
    email = models.EmailField()
    subject = models.CharField(max_length=200, blank=True, default="")
    message = models.TextField()
    submitted_at = models.DateTimeField(auto_now_add=True)
    is_resolved = models.BooleanField(default=False)

    @property
    def created_at(self):
        return self.submitted_at

    def __str__(self):
        return f"Message from {self.name} ({self.email})"
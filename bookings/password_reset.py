import logging
import re
import secrets
import string

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.shortcuts import redirect, render

try:
    from .models import Booking, UserProfile
except ImportError:
    UserProfile = None
    Booking = None

try:
    from twilio.rest import Client as TwilioClient
except ImportError:
    TwilioClient = None

logger = logging.getLogger(__name__)
User = get_user_model()


def generate_new_password(length=10):
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def normalize_phone(phone):
    cleaned = re.sub(r"[\s\-()]", "", str(phone or "").strip())
    if not cleaned:
        return ""
    if cleaned.startswith("+"):
        return cleaned
    if len(cleaned) == 10 and cleaned.isdigit():
        return "+91" + cleaned
    return "+" + cleaned if cleaned.isdigit() else cleaned


def _phone_variants(raw_identifier):
    variants = []
    norm = normalize_phone(raw_identifier)
    if norm:
        variants.append(norm)
    digits = re.sub(r"\D", "", str(raw_identifier or ""))
    if digits:
        variants.append(digits)
        if len(digits) >= 10:
            variants.append(digits[-10:])
    seen = set()
    unique = []
    for v in variants:
        if v and v not in seen:
            seen.add(v)
            unique.append(v)
    return unique


def find_user_by_identifier(identifier):
    cleaned = (identifier or "").strip()
    if not cleaned:
        return None

    user = (
        User.objects.filter(email__iexact=cleaned).first()
        or User.objects.filter(username__iexact=cleaned).first()
    )
    if user:
        return user

    phone_candidates = _phone_variants(cleaned)
    if not phone_candidates:
        return None

    if UserProfile is not None:
        profile_fields = {f.name for f in UserProfile._meta.fields}
        for field_name in ("phone", "phone_number", "mobile", "contact_number"):
            if field_name not in profile_fields:
                continue
            for cand in phone_candidates:
                profile = UserProfile.objects.filter(**{f"{field_name}__iexact": cand}).first()
                if not profile and len(cand) >= 10:
                    profile = UserProfile.objects.filter(**{f"{field_name}__endswith": cand}).first()
                if profile and getattr(profile, "user_id", None):
                    return profile.user

    if Booking is not None:
        booking_fields = {f.name for f in Booking._meta.fields}
        for field_name in ("phone_number", "phone"):
            if field_name not in booking_fields:
                continue
            for cand in phone_candidates:
                booking = (
                    Booking.objects.filter(user__isnull=False, **{f"{field_name}__iexact": cand})
                    .order_by("-id")
                    .first()
                )
                if not booking and len(cand) >= 10:
                    booking = (
                        Booking.objects.filter(user__isnull=False, **{f"{field_name}__endswith": cand})
                        .order_by("-id")
                        .first()
                    )
                if booking and booking.user:
                    return booking.user

    return None


def get_registered_phone(user):
    if UserProfile is not None:
        try:
            profile = UserProfile.objects.filter(user=user).first()
            if profile:
                for field_name in ("phone", "phone_number", "mobile", "contact_number"):
                    val = getattr(profile, field_name, "")
                    norm = normalize_phone(val)
                    if norm:
                        return norm
        except Exception:
            logger.exception("Failed reading UserProfile phone for user %s", user.pk)

    if Booking is not None:
        try:
            booking_fields = {f.name for f in Booking._meta.fields}
            for field_name in ("phone_number", "phone"):
                if field_name in booking_fields:
                    booking = (
                        Booking.objects.filter(user=user)
                        .exclude(**{f"{field_name}__isnull": True})
                        .exclude(**{field_name: ""})
                        .order_by("-id")
                        .first()
                    )
                    if booking:
                        norm = normalize_phone(getattr(booking, field_name, ""))
                        if norm:
                            return norm
        except Exception:
            logger.exception("Failed reading Booking phone for user %s", user.pk)

    return ""


def send_password_message(user, new_password):
    message_body = (
        f"Hi {user.username}, your new GatiGo password is: {new_password} "
        f"(please change it after logging in)."
    )

    phone = get_registered_phone(user)
    sid = getattr(settings, "TWILIO_ACCOUNT_SID", "")
    token = getattr(settings, "TWILIO_AUTH_TOKEN", "")
    from_phone = getattr(settings, "TWILIO_PHONE_NUMBER", "")

    if phone and sid and token and from_phone and TwilioClient is not None:
        try:
            client = TwilioClient(sid, token)
            client.messages.create(body=message_body, from_=from_phone, to=phone)
            return
        except Exception:
            logger.exception("Failed to send password SMS via Twilio to %s", phone)

    if user.email:
        try:
            send_mail(
                subject="Your New GatiGo Password",
                message=message_body,
                from_email=getattr(settings, "DEFAULT_FROM_EMAIL", None),
                recipient_list=[user.email],
                fail_silently=False,
            )
        except Exception:
            logger.exception("Failed to send password email to %s", user.email)


def forgot_password_view(request):
    if request.method == "POST":
        identifier = request.POST.get("identifier", "").strip()
        user = find_user_by_identifier(identifier)

        if user and user.is_active:
            new_password = generate_new_password()
            user.set_password(new_password)
            user.save()
            send_password_message(user, new_password)

        messages.success(
            request,
            "If an account exists with those details, a new password has been sent to your registered contact.",
        )
        return redirect("/login/")

    return render(request, "bookings/forgot_password.html")

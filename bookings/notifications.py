import logging
import os

logger = logging.getLogger(__name__)


def _normalize_phone(phone: str) -> str:
    raw = (phone or "").strip().replace(" ", "").replace("-", "")
    if not raw:
        return ""
    if raw.startswith("+"):
        return raw
    if len(raw) == 10 and raw.isdigit():
        return f"+91{raw}"
    return raw


def send_sms_or_whatsapp(to_phone: str, body: str, channel: str = "sms") -> bool:
    phone = _normalize_phone(to_phone)
    if not phone or not body:
        return False

    account_sid = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
    auth_token = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()

    if channel == "whatsapp":
        from_addr = os.environ.get("TWILIO_WHATSAPP_FROM", "").strip()
        to_addr = phone if phone.startswith("whatsapp:") else f"whatsapp:{phone}"
    else:
        from_addr = os.environ.get("TWILIO_SMS_FROM", "").strip()
        to_addr = phone

    if not account_sid or not auth_token or not from_addr:
        logger.info("[Notification skipped - missing Twilio env] channel=%s to=%s body=%s", channel, to_addr, body)
        return False

    try:
        from twilio.rest import Client
        client = Client(account_sid, auth_token)
        msg = client.messages.create(from_=from_addr, to=to_addr, body=body)
        logger.info("Sent %s notification sid=%s to=%s", channel, msg.sid, to_addr)
        return True
    except Exception as exc:
        logger.exception("Failed to send %s to %s: %s", channel, to_addr, exc)
        return False


def _format_booking_line(booking) -> str:
    seat = getattr(booking, "assigned_seat", "") or getattr(booking, "seat_number", "") or "TBA"
    route = ""
    src_place = getattr(booking, "source", "") or ""
    dst_place = getattr(booking, "destination", "") or ""
    if src_place or dst_place:
        route = f" ({src_place} -> {dst_place})"
    title = getattr(booking, "title", "") or getattr(booking, "service_type", "") or "Booking"
    b_date = getattr(booking, "date", "") or ""
    price = getattr(booking, "price", "") or ""
    ref = getattr(booking, "boarding_pass_ref", "") or f"#{booking.pk}"
    return f"{title}{route} | Ref: {ref} | Date: {b_date} | Seat: {seat} | Fare: {price}".strip()


def send_booking_confirmation(booking, channel: str = "sms") -> bool:
    name = getattr(booking, "passenger_name", "") or "Traveller"
    phone = getattr(booking, "phone_number", "") or ""
    details = _format_booking_line(booking)
    body = f"GatiGo Confirmed: Hi {name}, your booking is confirmed. {details}"
    return send_sms_or_whatsapp(phone, body, channel=channel)


def send_booking_reminder(booking, channel: str = "sms") -> bool:
    name = getattr(booking, "passenger_name", "") or "Traveller"
    phone = getattr(booking, "phone_number", "") or ""
    details = _format_booking_line(booking)
    body = f"GatiGo Reminder: Hi {name}, upcoming trip reminder -> {details}"
    return send_sms_or_whatsapp(phone, body, channel=channel)

def normalize_phone_number(phone: str, default_country_code: str = "+91") -> str:
    raw = "".join(ch for ch in (phone or "").strip() if ch.isdigit() or ch == "+")
    if not raw:
        return ""
    if raw.startswith("+"):
        return raw
    if len(raw) == 10:
        return f"{default_country_code}{raw}"
    return f"+{raw}"


def _extract_seat_count(booking) -> str:
    for attr in ("seats_count", "seat_count", "num_seats", "number_of_seats", "tickets_count", "quantity"):
        val = getattr(booking, attr, None)
        if val not in (None, ""):
            return str(val)
    seat_val = getattr(booking, "seat_number", None) or getattr(booking, "seats", None)
    if seat_val:
        parts = [p.strip() for p in str(seat_val).split(",") if p.strip()]
        return str(len(parts) if parts else 1)
    return "1"


def _extract_passenger_name(booking) -> str:
    for attr in ("passenger_name", "full_name", "name"):
        val = getattr(booking, attr, None)
        if val:
            return str(val).strip()
    user = getattr(booking, "user", None)
    if user:
        full = getattr(user, "get_full_name", lambda: "")()
        return (full or getattr(user, "username", "") or "Traveller").strip()
    return "Traveller"


def build_ticket_booked_sms(booking) -> str:
    name = _extract_passenger_name(booking)
    seats = _extract_seat_count(booking)
    return (
        f"Hi {name}, your ticket is booked! Seats booked: {seats}. "
        f"Enjoy your journey with GatiGo. Visit again!"
    )


def send_ticket_booked_sms(booking) -> bool:
    phone = (
        getattr(booking, "phone_number", None)
        or getattr(booking, "phone", None)
        or getattr(booking, "mobile", None)
        or ""
    )
    normalized = normalize_phone_number(phone)
    if not normalized:
        return False
    message = build_ticket_booked_sms(booking)
    if "send_sms_or_whatsapp" in globals():
        return bool(send_sms_or_whatsapp(normalized, message, channel="sms"))
    if "send_booking_sms" in globals():
        return bool(send_booking_sms(normalized, message))
    return False


def send_registration_sms(phone: str, name: str = "") -> bool:
    normalized = normalize_phone_number(phone)
    if not normalized:
        return False
    greeting = f"Hi {name.strip()}, " if (name or "").strip() else "Hi, "
    message = (
        f"{greeting}welcome to GatiGo! Your phone number is registered with us. "
        f"Enjoy your journey with GatiGo. Visit again!"
    )
    if "send_sms_or_whatsapp" in globals():
        return bool(send_sms_or_whatsapp(normalized, message, channel="sms"))
    if "send_booking_sms" in globals():
        return bool(send_booking_sms(normalized, message))
    return False

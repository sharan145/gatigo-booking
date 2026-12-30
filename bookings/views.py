from bookings.messaging import build_ticket_message, build_whatsapp_ticket_url
import json
import logging
import re
import urllib.parse

from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps

import razorpay
from django.conf import settings
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST
from .models import SupportMessage

@require_POST
def api_contact_view(request):
    try:
        data = json.loads(request.body.decode("utf-8") or "{}") if request.content_type and "application/json" in request.content_type else request.POST

        name = (data.get("name") or "").strip()
        email = (data.get("email") or "").strip()
        phone = (data.get("phone") or "").strip()
        subject = (data.get("subject") or "").strip()
        message = (data.get("message") or "").strip()

        if not all([name, email, subject, message]):
            return JsonResponse({"ok": False, "error": "Please fill in all required fields."}, status=400)

        saved = SupportMessage.objects.create(
            name=name,
            email=email,
            phone=phone,
            subject=subject,
            message=message,
        )
        return JsonResponse({"ok": True, "id": saved.id, "message": "Thanks, your message has been sent."})
    except Exception as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=500)

from .models import (
    Booking,
    ContactMessage,
    Destination,
    RazorpayPayment,
    Review,
    SeatLock,
)
from .utils import send_whatsapp_ticket_media

# Forgot-password flow lives in bookings/password_reset.py
from .password_reset import forgot_password_view  # noqa: F401  (used by urls.py)

# UserProfile is optional: if you don't have this model, phone numbers are kept in the session instead.
try:
    from .models import UserProfile
except ImportError:  # pragma: no cover
    UserProfile = None

# Twilio is optional: the site still runs if the package is not installed.
try:
    from twilio.rest import Client as TwilioClient
except ImportError:  # pragma: no cover
    TwilioClient = None

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Razorpay client (keys come from settings.py)
# ---------------------------------------------------------------------------
client = razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))

SEAT_SERVICES = ('flights', 'trains', 'buses')   # services with numbered seats
HOLD_HOURS = 12                                  # seats stay locked on a 12-hour cycle per travel date
MAX_SEATS = 6                                    # same limit as the booking page
LOGIN = 'login_view'                             # URL name used by login_required


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------
def render_page(request, name, context=None, status=None):
    """
    Renders 'bookings/<name>' if it exists, otherwise '<name>'.
    Works whether your templates live in templates/bookings/ or directly in templates/.
    """
    return render(request, [f'bookings/{name}', name], context or {}, status=status)


def parse_amount(value, default='1000'):
    """Turns '₹2,835.00' / 2835 / '2835' into a Decimal."""
    cleaned = re.sub(r'[^\d.]', '', str(value or ''))
    try:
        return Decimal(cleaned) if cleaned else Decimal(default)
    except InvalidOperation:
        return Decimal(default)


def money(value):
    """Decimal rounded to 2 places."""
 
    return Decimal(value).quantize(Decimal('0.01'))


def read_json(request):
    """Returns (data, None) or (None, error_response)."""
    try:
        data = json.loads(request.body or b'{}')
        if not isinstance(data, dict):
            raise ValueError('JSON body must be an object')
        return data, None
    except ValueError:
        return None, JsonResponse({'status': 'error', 'message': 'Invalid request data.'}, status=400)


def json_login_required(view):
    """Like login_required, but answers API calls with JSON instead of an HTML redirect."""
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse(
                {'status': 'error', 'message': 'Please log in to complete your booking.'},
                status=401,
            )
        return view(request, *args, **kwargs)
    return wrapper


def is_seat_service(service_type):
    """Missing service_type is treated as 'flights' (same default used when saving)."""
    return (service_type or 'flights') in SEAT_SERVICES


def model_has_field(model, name):
    return any(f.name == name for f in model._meta.get_fields())


def create_booking_safe(**kwargs):
    """Booking.objects.create() that silently ignores fields your Booking model doesn't have."""
    valid = {f.name for f in Booking._meta.get_fields()}
    return Booking.objects.create(**{k: v for k, v in kwargs.items() if k in valid})


def get_accessible_booking(request, booking_id):
    """A booking can only be opened by its owner or by staff. Everyone else gets a 404."""
    booking = get_object_or_404(Booking, id=booking_id)
    if booking.user_id != request.user.id and not request.user.is_staff:
        raise Http404
    return booking


def parse_trip_date(value):
    """Reads '2026-10-10', '10 Oct 26', '10 Oct 2026', '10-10-2026' ... Returns a date, or None."""
    text = str(value or '').strip()
    if not text:
        return None
    formats = ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%d %b %y', '%d %b %Y', '%d %B %Y', '%d %B %y')
    for candidate in (text, text[:10]):
        for fmt in formats:
            try:
                return datetime.strptime(candidate, fmt).date()
            except ValueError:
                continue
    return None


def _flatten(data):
    """Pulls values out of nested objects too, e.g. {'booking': {'seats': [...]}}."""
    flat = {}
    for k, v in (data or {}).items():
        if isinstance(v, dict):
            for k2, v2 in _flatten(v).items():
                flat.setdefault(k2, v2)
        flat.setdefault(k, v)
    return flat


def clean_seats(raw):
    """Accepts a list or 'A1, A2' string. Returns a sorted, de-duplicated, upper-case list."""
    if isinstance(raw, str):
        raw = raw.split(',')
    return sorted({str(s).strip().upper() for s in (raw or []) if str(s).strip()})


def normalize_trip_data(data):
    """
    Makes the browser's booking data predictable:
      title        <- title / route / name
      travel_date  <- travel_date / date / departure_date / check_in  (saved as YYYY-MM-DD)
      seats        <- seats / selected_seats / seat                   (clean sorted list)
    Using ONE date format everywhere is what stops two people booking the same seat.
    """
    flat = _flatten(data)

    title = flat.get('title') or flat.get('route') or flat.get('name') or ''
    data['title'] = title.strip() if isinstance(title, str) else ''

    raw_date = (flat.get('travel_date') or flat.get('date') or flat.get('departure_date')
                or flat.get('departure') or flat.get('check_in') or '')
    if not raw_date:
        for k, v in flat.items():
            kl = k.lower()
            if 'date' in kl and 'out' not in kl and 'creat' not in kl and v:
                raw_date = v
                break
    parsed = parse_trip_date(raw_date)
    data['travel_date'] = parsed.isoformat() if parsed else str(raw_date).strip()

    raw_seats = (flat.get('seats') or flat.get('selected_seats') or flat.get('selectedSeats')
                 or flat.get('seat') or '')
    if not raw_seats:
        for k, v in flat.items():
            kl = k.lower()
            if 'seat' in kl and 'count' not in kl and 'price' not in kl and v:
                raw_seats = v
                break
    if isinstance(raw_seats, (list, tuple)):
        raw_seats = [x.get('seat') or x.get('id') or x.get('name') if isinstance(x, dict) else x
                     for x in raw_seats]
    data['seats'] = clean_seats(raw_seats)
    return data


# ---------------------------------------------------------------------------
# Phone / SMS helpers
# ---------------------------------------------------------------------------
def normalize_phone(phone):
    """'9876543210' -> '+919876543210'. Returns '' if empty."""
    phone = re.sub(r'[\s\-()]', '', phone or '')
    if not phone:
        return ''
    if phone.startswith('+'):
        return phone
    if len(phone) == 10:
        return '+91' + phone
    return '+' + phone


def _twilio():
    return TwilioClient(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)


def send_welcome_sms(phone, username=""):
    to_clean = _gatigo_normalize_phone(phone)
    sid, token, sms_from = _gatigo_get_twilio_config()
    if not to_clean or not sms_from or not sid or not token:
        logger.warning("Twilio welcome SMS skipped: missing phone or Twilio credentials/sender.")
        return False
    body = "Welcome to GatiGo! Welcome aboard! Let’s get your first booking started."
    try:
        if TwilioClient is not None:
            client = TwilioClient(sid, token)
        else:
            from twilio.rest import Client as FallbackTwilioClient
            client = FallbackTwilioClient(sid, token)
        client.messages.create(body=body, from_=sms_from, to=to_clean)
        return True
    except Exception:
        logger.exception("Twilio welcome SMS failed")
        return False



def send_booking_sms(to_phone, body):
    to_phone = normalize_phone(to_phone)
    if not to_phone:
        return False
    logger.info("[TEST SMS -> %s] %s", to_phone, body)
    print(f"[TEST SMS -> {to_phone}] {body}")
    return True



def mask_phone(phone):
    s = str(phone or "").strip()
    if len(s) <= 4:
        return "*" * len(s)
    return s[:-4].replace(s[3:-4], "*" * max(0, len(s) - 7)) + s[-4:] if s.startswith("+") and len(s) > 7 else ("*" * (len(s) - 4)) + s[-4:]


def send_booking_whatsapp(to_phone, body):
    from_number = getattr(settings, 'TWILIO_WHATSAPP_NUMBER', '') or getattr(settings, 'TWILIO_PHONE_NUMBER', '')
    if not from_number or TwilioClient is None:
        return
    if not str(from_number).startswith("whatsapp:"):
        from_number = f"whatsapp:{from_number}"

    raw_targets = []
    if isinstance(to_phone, (list, tuple, set)):
        raw_targets.extend(to_phone)
    elif to_phone:
        raw_targets.append(to_phone)

    extra_targets = getattr(settings, 'TWILIO_NOTIFY_NUMBERS', '') or getattr(settings, 'BOOKING_NOTIFY_PHONES', '')
    if isinstance(extra_targets, str):
        raw_targets.extend([x.strip() for x in extra_targets.split(',') if x.strip()])
    elif isinstance(extra_targets, (list, tuple, set)):
        raw_targets.extend(extra_targets)

    targets = []
    for num in raw_targets:
        norm = normalize_phone(num)
        if norm and norm not in targets:
            targets.append(norm)

    if not targets:
        return

    client = _twilio()
    for target in targets:
        try:
            client.messages.create(body=body, from_=from_number, to=f"whatsapp:{target}")
        except Exception:
            logger.exception("Twilio WhatsApp failed for %s", mask_phone(target))


def save_user_phone(request, user, phone):
    """Remembers the phone from signup (UserProfile if available, and the session)."""
    phone = normalize_phone(phone)
    if not phone:
        return
    request.session['phone'] = phone
    if UserProfile is not None:
        try:
            UserProfile.objects.update_or_create(user=user, defaults={'phone': phone})
        except Exception:
            logger.exception("Could not save phone on UserProfile")


def get_user_phone(request, data=None):
    """Finds the customer's phone: booking data > UserProfile > session."""
    if data and data.get('passenger_phone'):
        return data.get('passenger_phone')
    if UserProfile is not None and request.user.is_authenticated:
        try:
            profile = UserProfile.objects.filter(user=request.user).first()
            if profile and getattr(profile, 'phone', ''):
                return profile.phone
        except Exception:
            pass
    return request.session.get('phone', '')


def get_booking_phone(booking):
    user = getattr(booking, 'user', None)
    profile = getattr(user, 'userprofile', None) if user else None
    return (
        getattr(booking, 'phone_number', None)
        or getattr(booking, 'phone', None)
        or getattr(profile, 'phone', None)
        or getattr(profile, 'phone_number', None)
        or ''
    )


def get_passenger_name(data, user):
    return (
        data.get('passenger_name')
        or data.get('full_name')
        or data.get('fullname')
        or data.get('name')
        or user.username
    )


# ---------------------------------------------------------------------------
# SEAT RESERVATION
# ---------------------------------------------------------------------------
class SeatConflict(Exception):
    def __init__(self, seats):
        self.seats = list(seats)
        super().__init__('Seat(s) already booked: %s.' % ', '.join(self.seats))


def extract_seats(extra):
    """Reads 'Seats: 15A, 15B' out of Booking.extra."""
    match = re.search(r'Seats:\s*([^|(]*)', extra or '')
    return match.group(1).strip().strip(',') if match else ''


def seats_in_old_bookings(title, travel_date):
    """Seats from bookings stored as text in Booking.extra (made before SeatLock existed)."""
    taken = set()
    qs = Booking.objects.filter(title=title, date=travel_date).exclude(service_type='hotels')
    if model_has_field(Booking, 'status'):
        qs = qs.exclude(status='cancelled')
    for b in qs:
        taken.update(clean_seats(extract_seats(b.extra)))
    return taken


def release_expired_holds():
    """Un-paid holds older than HOLD_MINUTES are freed."""
    SeatLock.objects.filter(
        status='held',
        created_at__lt=timezone.now() - timedelta(hours=HOLD_HOURS),
    ).delete()


def get_taken_seats(title, travel_date):
    """Everything unavailable on a trip: confirmed + currently held + old text-based bookings."""
    if not title or not travel_date:
        return []
    release_expired_holds()
    taken = set(
        SeatLock.objects.filter(
            title=title,
            travel_date=travel_date,
            status__in=['held', 'confirmed'],
        ).values_list('seat', flat=True)
    )
    taken |= seats_in_old_bookings(title, travel_date)
    return sorted(taken)


def claim_seats(user, title, travel_date, seats, order_id='', status='held'):
    """Atomically reserves exact seats for a trip. Raises SeatConflict if already held/booked."""
    clean = clean_seats(seats)
    if not clean:
        raise ValueError('No valid seats selected.')

    try:
        with transaction.atomic():
            cutoff = timezone.now() - timedelta(hours=HOLD_HOURS)
            SeatLock.objects.filter(
                title=title,
                travel_date=travel_date,
                status='held',
                created_at__lt=cutoff,
            ).delete()

            SeatLock.objects.filter(
                user=user,
                title=title,
                travel_date=travel_date,
                status='held',
            ).delete()

            clash = set(clean) & seats_in_old_bookings(title, travel_date)
            if clash:
                raise SeatConflict(sorted(clash))

            existing_locks = list(
                SeatLock.objects.select_for_update().filter(
                    title=title,
                    travel_date=travel_date,
                    seat__in=clean,
                )
            )
            if existing_locks:
                taken_seats = sorted({lock.seat for lock in existing_locks})
                raise SeatConflict(taken_seats)

            for s in clean:
                SeatLock.objects.create(
                    user=user,
                    title=title,
                    travel_date=travel_date,
                    seat=s,
                    order_id=order_id,
                    status=status,
                )
    except IntegrityError:
        taken = set(
            SeatLock.objects.filter(title=title, travel_date=travel_date, seat__in=clean)
            .values_list('seat', flat=True)
        )
        raise SeatConflict(sorted(set(clean) & taken) or clean)


def confirm_seats(user, data, order_id):
    """
    After a verified payment: turns this order's held seats into confirmed ones.
    If the hold expired meanwhile, tries to claim the seats again (SeatConflict if someone took them).
    """
    with transaction.atomic():
        held = SeatLock.objects.select_for_update().filter(
            user=user, order_id=order_id, status='held'
        )
        seats = sorted(held.values_list('seat', flat=True))
        if seats:
            held.update(status='confirmed', created_at=timezone.now())
            return seats

    seats = clean_seats(data.get('seats') or [])
    if not seats:
        raise ValueError('No seats were reserved for this payment.')
    claim_seats(user, data['title'], data['travel_date'], seats, order_id=order_id, status='confirmed')
    return seats


def release_booking_seats(booking):
    SeatLock.objects.filter(
        title=booking.title,
        travel_date=booking.date,
        seat__in=clean_seats(extract_seats(booking.extra)),
    ).delete()


def refund_payment(payment):
    try:
        client.payment.refund(payment['id'], {'amount': payment['amount']})
    except Exception:
        logger.exception("Razorpay refund failed for %s", payment.get('id'))


# ---------------------------------------------------------------------------
# Booking confirmation helpers (SMS / email / WhatsApp)
# ---------------------------------------------------------------------------
def extract_booking_ref(booking):
    ref = (getattr(booking, "boarding_pass_ref", None) or "").strip()
    if ref:
        return ref
    match = re.search(r'Ref:\s*([A-Za-z0-9]+)', booking.extra or '')
    return match.group(1) if match else f"GG{booking.id}"


def booking_link(request, booking):
    path = reverse('success_view', kwargs={'booking_id': booking.id})
    base = getattr(settings, 'SITE_URL', '').rstrip('/')
    return base + path if base else request.build_absolute_uri(path)


def ticket_pdf_url(booking):
    """Public PDF link. Set TICKET_PDF_BASE_URL in settings.py (e.g. https://yourdomain.com/tickets)."""
    base = getattr(settings, 'TICKET_PDF_BASE_URL', '').rstrip('/')
    return f"{base}/{booking.id}.pdf" if base else ''


def extra_value(extra, label):
    match = re.search(rf'(?:^|\|)\s*{re.escape(label)}:\s*([^|]*)', extra or '')
    return match.group(1).strip() if match else ''


def _pretty_date(value, time_text=''):
    d = parse_trip_date(value)
    if not d:
        return str(value or 'Not Available')
    if time_text:
        return f"{d.strftime('%a')}, {time_text} {d.strftime('%d %b %Y')}"
    return f"{d.strftime('%a')}, {d.strftime('%d %b %Y')}"


def build_booking_sms(request, booking):
    name = _gatigo_passenger_name(booking)
    service = (
        getattr(booking, "title", None)
        or getattr(booking, "service_name", None)
        or getattr(booking, "route", None)
        or "your trip"
    )
    service = str(service).strip() or "your trip"

    extra = getattr(booking, "extra", None)
    if not isinstance(extra, dict):
        extra = {}

    date_str = str(
        getattr(booking, "travel_date", None)
        or getattr(booking, "booking_date", None)
        or getattr(booking, "date", None)
        or extra.get("date")
        or extra.get("travel_date")
        or "your selected date"
    ).strip()

    time_str = str(
        getattr(booking, "travel_time", None)
        or getattr(booking, "time", None)
        or extra.get("time")
        or extra.get("travel_time")
        or "scheduled time"
    ).strip()

    booking_id = (
        getattr(booking, "booking_ref", None)
        or getattr(booking, "reference", None)
        or getattr(booking, "id", None)
        or "N/A"
    )

    user = getattr(booking, "user", None) or (getattr(request, "user", None) if request else None)
    contact = ""
    if user and getattr(user, "is_authenticated", False):
        contact = (getattr(user, "email", "") or "").strip()
    if not contact:
        contact = (
            getattr(booking, "phone_number", None)
            or getattr(booking, "phone", None)
            or extra.get("passenger_phone")
            or ""
        ).strip()
    contact = contact or "your registered contact"

    return (
        f"Your booking has been confirmed! Thanks, {name}. Your spot for {service} is locked in for "
        f"{date_str} at {time_str} (ID: {booking_id}). We’ve sent your receipt to {contact}."
    )



def build_booking_email(request, booking):
    name = booking.passenger_name or request.user.username
    destination = booking.destination or booking.title
    ref = extract_booking_ref(booking)

    lines = [
        f"Hi {name},",
        "",
        f"Your trip to {destination} is booked! Thank you for choosing GatiGo.",
        "",
        "BOOKING DETAILS",
        f"Booking ID : {ref}",
        f"Service    : {(booking.service_type or 'flights').title()}",
        f"Trip       : {booking.title}",
    ]
    if booking.source and booking.source != booking.destination:
        lines.append(f"Route      : {booking.source} -> {booking.destination}")
    if booking.date:
        lines.append(f"Date       : {booking.date}")

    for part in (booking.extra or '').split(' | '):
        part = part.strip()
        if part and not part.startswith(('Payment:', 'Ref:')):
            lines.append(part.replace(':', '  :', 1) if len(part) < 60 else part)

    lines += [
        f"Amount paid: {booking.price}",
        "",
        f"View your full itinerary here: {booking_link(request, booking)}",
        "",
        "Safe travels!",
        "Team GatiGo",
    ]
    return f"Your GatiGo booking is confirmed - {ref}", "\n".join(lines)


def send_booking_email(request, booking):
    if not booking.user_email:
        return
    try:
        subject, body = build_booking_email(request, booking)
        send_mail(subject, body, getattr(settings, 'DEFAULT_FROM_EMAIL', None),
                  [booking.user_email], fail_silently=False)
    except Exception:
        logger.exception("Booking email failed")


def whatsapp_link(message, phone=''):
    digits = re.sub(r'\D', '', normalize_phone(phone))
    base = f"https://wa.me/{digits}" if digits else "https://wa.me/"
    return f"{base}?text={urllib.parse.quote(message)}"


def build_whatsapp_booking_message(request, booking):
    extra = getattr(booking, 'extra', '') or ''
    service = (booking.service_type or 'flights').lower()
    name = (
        getattr(booking, 'passenger_name', '')
        or getattr(booking, 'full_name', '')
        or request.user.username
    )
    ref = extract_booking_ref(booking)
    amount = str(booking.price or '').replace('\u20b9', '').strip() or '0'
    phone = get_booking_phone(booking) or get_user_phone(request) or 'Not Available'
    link = booking_link(request, booking)
    source = getattr(booking, 'source', '') or ''
    destination = getattr(booking, 'destination', '') or ''
    route = f"from {source} to {destination}" if source and destination else f"- {booking.title}"

    if service == 'hotels':
        lines = [
            f"Dear {name},",
            "",
            f"Your hotel booking at {booking.title} is confirmed. "
            f"Your GatiGo booking id is {ref} and amount paid is INR {amount}.",
            "",
            "Booking related Information",
            "",
            f"Hotel Name : {booking.title}",
            f"Booking Reference : {ref}",
            "",
            f"Check-in : {_pretty_date(extra_value(extra, 'Check-in') or booking.date)}",
            f"Check-out : {_pretty_date(extra_value(extra, 'Check-out'))}",
            f"Nights : {extra_value(extra, 'Nights') or 'Not Available'}",
            f"Rooms : {extra_value(extra, 'Rooms') or 'Not Available'}",
            f"Guests : {extra_value(extra, 'Guests') or 'Not Available'}",
            "",
            f"Contact details : {phone}",
            "",
            f"To view or manage your booking online, please visit {link}",
        ]
        return "\n".join(lines)

    word = {'flights': 'flight', 'trains': 'train', 'buses': 'bus', 'taxis': 'cab'}.get(service, service)
    operator_label = {'flights': 'Airline Name', 'trains': 'Train Name', 'taxis': 'Cab Service'}.get(
        service, 'Operator Name')
    seats = extract_seats(extra)
    seat_label = 'Vehicle Type' if service == 'taxis' else 'Seat Number'
    dep_time = extra_value(extra, 'Time')
    arrives = extra_value(extra, 'Arrives')

    lines = [
        f"Dear {name},",
        "",
        f"Your {word} booking {route} is confirmed. "
        f"Your GatiGo booking id is {ref} and amount paid is INR {amount}.",
        "",
        "Booking related Information",
        "",
        f"{operator_label} : {booking.title}",
        f"Operator PNR : {ref}",
        "",
        f"Departure date/Boarding time : {_pretty_date(booking.date, dep_time)}",
        f"{seat_label} : {seats or 'Not Available'}",
        "",
        "Boarding related information",
        "",
        f"Boarding Point : {source or 'Not Available'}",
        f"Boarding time : {dep_time or 'Not Available'}",
        "",
        f"Contact details : {phone}",
        "",
        f"Drop Point : {destination or 'Not Available'}",
    ]
    if arrives:
        lines.append(f"Arrival time : {arrives}")
    lines += ["", f"To view or manage your booking online, please visit {link}"]
    return "\n".join(lines)


def notify_booking(request, booking, data=None):
    """SMS + WhatsApp + email. Never raises: a failed message must not undo a paid booking."""
    try:
        entered_phone = (data or {}).get('passenger_phone', '').strip()
        if entered_phone:
            save_user_phone(request, request.user, entered_phone)
        phone = entered_phone or get_booking_phone(booking) or get_user_phone(request, data)
        if phone:
            send_booking_sms(phone, build_booking_sms(request, booking))
            send_booking_whatsapp(phone, build_whatsapp_booking_message(request, booking))
        send_booking_email(request, booking)

        pdf_url = ticket_pdf_url(booking)
        if pdf_url and phone:
            send_whatsapp_ticket_media(
                phone, booking.passenger_name,
                f"Dear {booking.passenger_name}, your booking {booking.title} is confirmed! "
                f"PNR: {extract_booking_ref(booking)}",
                pdf_url,
            )
    except Exception:
        logger.exception("Booking notification error")


# ---------------------------------------------------------------------------
# Razorpay helpers
# ---------------------------------------------------------------------------
def verify_signature(order_id, payment_id, signature):
    """True only if Razorpay's signature matches order_id|payment_id."""
    if not (order_id and payment_id and signature):
        return False
    try:
        client.utility.verify_payment_signature({
            'razorpay_order_id': order_id,
            'razorpay_payment_id': payment_id,
            'razorpay_signature': signature,
        })
        return True
    except Exception:
        return False


def fetch_verified_payment(payment_id):
    payment = client.payment.fetch(payment_id)
    if payment.get('status') == 'authorized':
        payment = client.payment.capture(
            payment_id, payment['amount'], {'currency': payment.get('currency', 'INR')}
        )
    if payment.get('status') != 'captured':
        raise ValueError('Payment is not completed (status: %s).' % payment.get('status'))
    return payment


def build_extra(data):
    parts = []
    if data.get('service_type') == 'hotels':
        parts += [
            f"Check-in: {data.get('check_in')}",
            f"Check-out: {data.get('check_out')}",
            f"Nights: {data.get('nights')}",
            f"Rooms: {data.get('rooms')}",
            f"Guests: {data.get('guests')}",
        ]
        if data.get('purpose_of_travel'):
            parts.append(f"Purpose: {data.get('purpose_of_travel')}")
        if data.get('special_code'):
            parts.append(f"Code: {data.get('special_code')}")
    else:
        raw_seats = data.get('seats', [])
        seats = ", ".join(raw_seats) if isinstance(raw_seats, list) else str(raw_seats)
        parts.append(f"Seats: {seats}")
    if data.get('departure_time'):
        parts.append(f"Time: {data.get('departure_time')}")
    if data.get('arrival_time'):
        parts.append(f"Arrives: {data.get('arrival_time')}")
    if data.get('reference'):
        parts.append(f"Ref: {data.get('reference')}")
    return " | ".join(parts)


@transaction.atomic
def create_paid_booking(user, data, payment, signature=''):
    payment_id = payment['id']
    order_id = payment.get('order_id') or f"DIRECT_{payment_id}"
    paid_total = money(Decimal(payment['amount']) / Decimal(100))

    is_first_booking = not Booking.objects.filter(user=user).exists()
    trip_date = data.get('travel_date') or data.get('check_in') or ''

    booking = create_booking_safe(
        user=user,
        passenger_name=get_passenger_name(data, user),
        service_type=data.get('service_type') or 'flights',
        title=data.get('title') or 'Paid Reservation',
        description='Razorpay verified reservation (10% online discount included)',
        price=f"₹{paid_total}",
        user_email=data.get('passenger_email') or user.email,
        phone_number=normalize_phone(data.get('passenger_phone') or data.get('phone_number') or ''),
        source=data.get('from_city') or '',
        destination=data.get('to_city') or '',
        date=trip_date,
        extra=(build_extra(data) + f" | Payment: {payment_id}").strip(' |'),
        status='upcoming',
    )

    RazorpayPayment.objects.update_or_create(
        order_id=order_id,
        defaults={
            'user': user,
            'payment_id': payment_id,
            'signature': signature,
            'amount': paid_total,
            'currency': payment.get('currency', 'INR'),
            'status': 'Success',
        },
    )
    return booking, is_first_booking


def booking_success_response(request, booking, is_first_booking):
    """The JSON the booking page expects after a successful save."""
    phone = get_booking_phone(booking) or get_user_phone(request)
    wa_message = build_whatsapp_booking_message(request, booking)
    return JsonResponse({
        'status': 'success',
        'booking_id': booking.id,
        'reference': extract_booking_ref(booking),
        'whatsapp_url': whatsapp_link(wa_message, phone),
        'is_first_booking': is_first_booking,
        'message': '🎉 Congratulations on your first GatiGo booking! Enjoy your trip.' if is_first_booking else '',
     **attach_ticket_messaging(payload, ref, payment_id) })


# ---------------------------------------------------------------------------
# Payment API (called by index.html)
# ---------------------------------------------------------------------------
@require_POST
@json_login_required
def create_order(request):
    """
    Step 1 of paying: creates the Razorpay order and holds the seats.
    `amount` is in PAISE (the page already sends it that way).
    """
    data, error = read_json(request)
    if error:
        return error
    data = normalize_trip_data(data)

    amount = int(parse_amount(data.get('amount'), default='0'))
    if amount < 100:
        return JsonResponse({'status': 'error', 'message': 'Invalid amount.'}, status=400)

    service = data.get('service_type') or 'flights'
    seats = data['seats']
    if is_seat_service(service):
        if not data['title'] or not data['travel_date']:
            return JsonResponse({'status': 'error', 'message': 'Trip details are missing.'}, status=400)
        if not seats:
            return JsonResponse({'status': 'error', 'message': 'Please select at least one seat.'}, status=400)
        if len(seats) > MAX_SEATS:
            return JsonResponse(
                {'status': 'error', 'message': f'You can book up to {MAX_SEATS} seats at a time.'}, status=400)

    try:
        order = client.order.create({'amount': amount, 'currency': 'INR', 'payment_capture': '1'})
    except Exception:
        logger.exception("Razorpay order creation failed")
        return JsonResponse({'status': 'error', 'message': 'Could not create the payment order.'}, status=502)

    if is_seat_service(service):
        try:
            claim_seats(request.user, data['title'], data['travel_date'], seats, order_id=order['id'])
        except SeatConflict as exc:
            return JsonResponse(
                {'status': 'error', 'message': str(exc), 'conflict_seats': exc.seats}, status=409)

    return JsonResponse({
        'status': 'success',
        'order_id': order['id'],
        'amount': order['amount'],
        'currency': order.get('currency', 'INR'),
    })


@require_POST
@json_login_required
def save_booking(request):
    """Step 2: after Razorpay says 'paid'. Verifies everything on the server, then saves the booking."""
    data, error = read_json(request)
    if error:
        return error
    data = normalize_trip_data(data)

    payment_id = data.get('razorpay_payment_id')
    order_id = data.get('razorpay_order_id')
    signature = data.get('razorpay_signature')

    if not verify_signature(order_id, payment_id, signature):
        return JsonResponse({'status': 'error', 'message': 'Payment verification failed.'}, status=400)

    # Same payment sent twice (double click / retry) -> return the booking we already made.
    existing = Booking.objects.filter(user=request.user, extra__contains=f"Payment: {payment_id}").first()
    if existing:
        return booking_success_response(request, existing, False)

    try:
        payment = fetch_verified_payment(payment_id)
    except Exception as exc:
        return JsonResponse({'status': 'error', 'message': str(exc)}, status=400)
    if payment.get('order_id') != order_id:
        return JsonResponse({'status': 'error', 'message': 'Payment does not match this order.'}, status=400)

    try:
        with transaction.atomic():
            if is_seat_service(data.get('service_type')):
                data['seats'] = confirm_seats(request.user, data, order_id)
            booking, is_first = create_paid_booking(request.user, data, payment, signature)
    except SeatConflict as exc:
        refund_payment(payment)
        return JsonResponse({
            'status': 'error',
            'message': 'Seat(s) %s were taken before payment finished. Your money has been refunded.'
                       % ', '.join(exc.seats),
            'conflict_seats': exc.seats,
        }, status=409)
    except Exception as exc:
        logger.exception("save_booking failed after payment %s", payment_id)
        return JsonResponse({'status': 'error', 'message': str(exc)}, status=500)

    notify_booking(request, booking, data)
    return booking_success_response(request, booking, is_first)


@require_GET
def get_booked_seats(request):
    """Seats already taken for a trip + date. The booking page greys these out."""
    title = request.GET.get('title', '').strip()
    parsed = parse_trip_date(request.GET.get('date', ''))
    travel_date = parsed.isoformat() if parsed else ''
    taken = get_taken_seats(title, travel_date)
    return JsonResponse({'booked_seats': taken, 'taken_seats': taken})


@require_POST
@json_login_required
def initiate_razorpay_payment(request):
    """Alias kept so old URLs keep working."""
    return create_order(request)


@require_POST
@json_login_required
def verify_razorpay_payment(request):
    """Checks Razorpay's signature for a payment."""
    data, error = read_json(request)
    if error:
        return error
    ok = verify_signature(
        data.get('razorpay_order_id'), data.get('razorpay_payment_id'), data.get('razorpay_signature'))
    if not ok:
        return JsonResponse({'status': 'error', 'message': 'Invalid payment signature.'}, status=400)
    return JsonResponse({'status': 'success'})


@require_POST
def submit_booking_rating(request):
    try:
        data = json.loads(request.body.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "error": "Invalid JSON"}, status=400)

    destination_name = (data.get("destination_name") or "").strip()
    comment = (data.get("comment") or "").strip()

    try:
        rating = int(data.get("rating", 5))
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "Invalid rating"}, status=400)

    if rating < 1 or rating > 5:
        return JsonResponse({"ok": False, "error": "Rating must be between 1 and 5"}, status=400)

    if not destination_name:
        destination_name = "GatiGo Booking"

    if not request.user.is_authenticated:
        return JsonResponse({"ok": False, "error": "Please log in to submit a rating"}, status=401)

    review = Review.objects.create(
        user=request.user,
        destination_name=destination_name,
        rating=rating,
        comment=comment or "Rated right after booking.",
    )

    return JsonResponse({"ok": True, "review_id": review.id, "rating": review.rating})


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
def signup_view(request):
    if request.method == 'POST':
        form = UserCreationForm(request.POST)
        if form.is_valid():
            user = form.save(commit=False)
            email = request.POST.get('email', '').strip()
            if email:
                user.email = email
            elif '@' in user.username:
                user.email = user.username
            user.save()

            phone = request.POST.get('phone', '')
            send_welcome_sms(phone, user.username)

            login(request, user)
            save_user_phone(request, user, phone)
            return redirect('index_view')
    else:
        form = UserCreationForm()
    return render_page(request, 'signup.html', {'form': form})


def login_view(request):
    if request.method == 'POST':
        form = AuthenticationForm(request, data=request.POST)
        if form.is_valid():
            login(request, form.get_user())
            next_url = request.POST.get('next') or request.GET.get('next')
            if next_url and url_has_allowed_host_and_scheme(
                next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
            ):
                return redirect(next_url)
            return redirect('index_view')
    else:
        form = AuthenticationForm()
    return render_page(request, 'login.html', {'form': form})


def logout_view(request):
    logout(request)
    return redirect('index_view')


# ---------------------------------------------------------------------------
# Public pages
# ---------------------------------------------------------------------------
def index_view(request):
    """Main services and booking page."""
    return render_page(request, 'index.html', {'razorpay_key_id': settings.RAZORPAY_KEY_ID})

@require_POST
def contact(request):
    d = json.loads(request.body)
    if not all(d.get(k, '').strip() for k in ('name', 'email', 'subject', 'message')):
        return JsonResponse({'status': 'error'}, status=400)
    body = f"{d['name']} ({d['email']}, {d.get('phone', '')})\n\n{d['message']}"
    send_mail(d['subject'], body, settings.DEFAULT_FROM_EMAIL, [settings.DEFAULT_FROM_EMAIL])
    return JsonResponse({'status': 'success'})

def offers_view(request):
    """Special offers page."""
    return render_page(request, 'offers.html', {'razorpay_key_id': settings.RAZORPAY_KEY_ID})


def home_view(request):
    return render_page(request, 'home.html', {'razorpay_key_id': settings.RAZORPAY_KEY_ID})


def about_view(request):
    return render_page(request, 'about.html')


def contact_view(request):
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        email = request.POST.get('email', '').strip()
        subject = request.POST.get('subject', '').strip()
        message = request.POST.get('message', '').strip()

        if name and email and message:
            ContactMessage.objects.create(name=name, email=email, subject=subject, message=message)
            return render_page(request, 'contact.html',
                               {'success': 'Your message has been sent successfully!'})
        return render_page(request, 'contact.html', {'error': 'Please fill out all fields.'})
    return render_page(request, 'contact.html')


def search_flights_view(request):
    source_city = request.GET.get('from', '')
    dest_city = request.GET.get('to', '')
    departure_date = request.GET.get('date', '')

    results = Destination.objects.all()
    if source_city:
        results = results.filter(source__icontains=source_city)
    if dest_city:
        results = results.filter(destination__icontains=dest_city)

    return render_page(request, 'search_results.html', {
        'results': results,
        'source': source_city,
        'destination': dest_city,
        'date': departure_date,
    })


def competitive_feature_view(request):
    return render_page(request, 'competitive.html')


def trust_feature_view(request):
    return render_page(request, 'trust.html')


def lightning_feature_view(request):
    return render_page(request, 'lightning.html')


def customer_feature_view(request):
    return render_page(request, 'customer.html')


def sarah_testimonial_view(request):
    return render_page(request, 'sarah_testimonial_feature.html')


def alex_testimonial_view(request):
    return render_page(request, 'alex_testimonial_feature.html')


def priya_testimonial_view(request):
    return render_page(request, 'priya_testimonial_feature.html')


# ---------------------------------------------------------------------------
# Customer booking pages (owner or staff only)
# ---------------------------------------------------------------------------
@login_required(login_url=LOGIN)
def my_bookings_view(request):
    user_bookings = Booking.objects.filter(user=request.user).order_by('-id')
    return render_page(request, 'my_bookings.html', {'bookings': user_bookings})


@login_required(login_url=LOGIN)
def success_view(request, booking_id):
    """E-ticket page."""
    booking = get_accessible_booking(request, booking_id)
    return render_page(request, 'success.html', {'booking': booking})


@login_required(login_url=LOGIN)
def download_ticket_view(request, booking_id):
    """View to download or view a specific ticket (owner or staff only)."""
    booking = get_accessible_booking(request, booking_id)
    ref = extract_booking_ref(booking)
    ticket_url = booking_link(request, booking)
    passenger = (
        getattr(booking, 'passenger_name', '')
        or (booking.user.get_full_name() if booking.user else '')
        or (booking.user.username if booking.user else 'Traveler')
    )

    details = []
    if getattr(booking, 'source', None):
        details.append(('From', booking.source))
    if getattr(booking, 'destination', None):
        details.append(('To', booking.destination))
    if getattr(booking, 'date', None):
        details.append(('Travel Date', booking.date))
    seats = '' if getattr(booking, 'service_type', '') == 'hotels' else extract_seats(getattr(booking, 'extra', ''))
    if seats:
        details.append(('Seats', seats))
    if getattr(booking, 'status', None):
        details.append(('Status', str(booking.status).title()))

    return render_page(request, 'ticket.html', {
        'booking': booking,
        'ref': ref,
        'ticket_url': ticket_url,
        'passenger': passenger,
        'details': details,
        'issued_on': getattr(booking, 'created_at', None),
    })


@login_required(login_url=LOGIN)
def qr_ticket_view(request, booking_id):
    booking = get_accessible_booking(request, booking_id)
    return render_page(request, 'qr_ticket.html', {'booking': booking})


@login_required(login_url=LOGIN)
def booking_confirmation_view(request, booking_id):
    """Confirmation popup page with a 'Send on WhatsApp' link. (Only builds a link; sends nothing.)"""
    booking = get_accessible_booking(request, booking_id)
    contact_phone = get_booking_phone(booking) or get_user_phone(request)

    message_text = (
        f"✈️ *GatiGo E-TICKET & CONFIRMATION*\n"
        f"----------------------------------------\n"
        f"📌 *Booking ID:* `{extract_booking_ref(booking)}`\n"
        f"Status: ✅ *CONFIRMED*\n\n"
        f"👤 *PASSENGER & JOURNEY DETAILS*\n"
        f"• *Name:* {booking.passenger_name}\n"
        f"• *Route:* {booking.source} ➜ {booking.destination}\n"
        f"• *Trip:* {booking.title}\n"
        f"• *Date:* {booking.date}\n"
        f"• *Total Paid:* {booking.price}\n\n"
        f"📲 *View/Download Full Digital Ticket:*\n"
        f"{booking_link(request, booking)}\n\n"
        f"Safe travels! 🌟\n"
        f"*GatiGo Support:* +91 7890890345"
    )

    return render_page(request, 'booking_modal.html', {
        'booking': booking,
        'whatsapp_url': whatsapp_link(message_text, contact_phone),
    })


@login_required(login_url=LOGIN)
@require_POST
def delete_booking(request, pk):
    """Customer deletes their OWN booking and frees its seats (POST only)."""
    booking = get_object_or_404(Booking, pk=pk)
    if booking.user_id != request.user.id and not request.user.is_staff:
        raise Http404
    release_booking_seats(booking)
    booking.delete()
    return redirect('my_bookings_view')


@login_required(login_url=LOGIN)
def submit_review(request):
    if request.method == 'POST':
        comment = request.POST.get('comment', '').strip()
        try:
            rating = min(5, max(1, int(request.POST.get('rating', '5'))))
        except (TypeError, ValueError):
            rating = 5
        if comment:
            Review.objects.create(user=request.user, comment=comment, rating=rating)
    return redirect('home_view')


# ---------------------------------------------------------------------------
# Staff / admin
# ---------------------------------------------------------------------------
@staff_member_required
def export_bookings_excel(request):
    """Exports all bookings to a CSV file that opens in Excel."""
    import csv

    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="gatigo_bookings.csv"'

    writer = csv.writer(response)
    writer.writerow(['ID', 'User', 'Title', 'Date', 'Total Price', 'Status'])
    for booking in Booking.objects.select_related('user').all():
        writer.writerow([
            booking.id,
            booking.user.username if booking.user else 'Guest',
            booking.title,
            booking.date,
            booking.price,
            getattr(booking, 'status', 'Confirmed'),
        ])
    return response


@staff_member_required
def custom_admin_dashboard(request):
    all_bookings = Booking.objects.all().order_by('-id')
    messages_list = ContactMessage.objects.all().order_by('-id')
    return render_page(request, 'custom_dashboard.html',
                       {'bookings': all_bookings, 'messages': messages_list})


@staff_member_required
def add_booking(request):
    if request.method == 'POST':
        title = request.POST.get('title', '').strip()
        passenger_name = request.POST.get('passenger_name', '').strip()
        price = request.POST.get('price', '').strip()
        if title and passenger_name:
            create_booking_safe(title=title, passenger_name=passenger_name, price=price, status='upcoming')
        return redirect('custom_admin_dashboard')
    return render_page(request, 'add_booking.html')


@staff_member_required
def edit_booking(request, pk):
    booking = get_object_or_404(Booking, pk=pk)
    if request.method == 'POST':
        booking.passenger_name = request.POST.get('passenger_name', booking.passenger_name)
        booking.title = request.POST.get('title', booking.title)
        booking.price = request.POST.get('price', booking.price)
        booking.save()
        return redirect('custom_admin_dashboard')
    return render_page(request, 'edit_booking.html', {'booking': booking})


# Wrappers kept so your existing urls.py names keep working
@staff_member_required
def add_booking_view(request):
    return add_booking(request)


@staff_member_required
def edit_booking_view(request, booking_id):
    return edit_booking(request, booking_id)


@staff_member_required
def delete_booking_view(request, booking_id):
    booking = get_object_or_404(Booking, id=booking_id)
    release_booking_seats(booking)
    booking.delete()
    return redirect('custom_admin_dashboard')


@staff_member_required
def delete_contact_message(request, pk):
    msg = get_object_or_404(ContactMessage, pk=pk)
    msg.delete()
    return redirect('custom_admin_dashboard')

def manifest_json(request):
    return JsonResponse(
        {
            "name": "GatiGo",
            "short_name": "GatiGo",
            "start_url": "/",
            "scope": "/",
            "display": "standalone",
            "background_color": "#0f172a",
            "theme_color": "#0f172a",
            "icons": [
                {
                    "src": "/static/images/gatigo-logo.jpg",
                    "sizes": "192x192",
                    "type": "image/jpeg",
                },
                {
                    "src": "/static/images/gatigo-logo.jpg",
                    "sizes": "512x512",
                    "type": "image/jpeg",
                },
            ],
        },
        content_type="application/manifest+json",
    )


def assetlinks_json(request):
    return JsonResponse(
        [
            {
                "relation": ["delegate_permission/common.handle_all_urls"],
                "target": {
                    "namespace": "android_app",
                    "package_name": "YOUR_PACKAGE_ID",
                    "sha256_cert_fingerprints": ["YOUR_SHA256_FINGERPRINT", "YOUR_REAL_PLAY_SIGNING_SHA256"],
                },
            }
        ],
        safe=False,
        content_type="application/json",
    )


def privacy_policy(request):
    html = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>GatiGo Privacy Policy</title></head>
<body>
  <h1>GatiGo Privacy Policy</h1>
  <p>GatiGo (https://gatigo-booking-2.onrender.com) uses booking details, email addresses, and phone numbers provided by users solely to process reservations and send booking confirmations or tickets.</p>
  <p>We do not sell user personal data to third parties. For support or data requests, contact us through the GatiGo website.</p>
</body>
</html>"""
    return HttpResponse(html, content_type="text/html; charset=utf-8")


def _gatigo_get_twilio_config():
    import os
    sid = ""
    sid_names = (
        "TWILIO_ACCOUNT_SID", "TWILIO_SID", "TWILIO_ACCOUNT",
        "TWILIO_ACCOUNT_ID", "TWILIO_LIVE_SID", "TWILIO_TEST_SID",
    )
    for name in sid_names:
        val = str(getattr(settings, name, "") or os.environ.get(name, "") or "").strip()
        if val:
            sid = val
            break
    if not sid:
        for k, v in os.environ.items():
            ku = k.upper()
            if "TWILIO" in ku and ("SID" in ku or "ACCOUNT" in ku) and "TOKEN" not in ku and "AUTH" not in ku:
                val = str(v or "").strip()
                if val:
                    sid = val
                    break
    if not sid:
        for attr in dir(settings):
            au = attr.upper()
            if "TWILIO" in au and ("SID" in au or "ACCOUNT" in au) and "TOKEN" not in au and "AUTH" not in au:
                val = str(getattr(settings, attr, "") or "").strip()
                if val:
                    sid = val
                    break

    token = str(
        getattr(settings, "TWILIO_AUTH_TOKEN", "")
        or getattr(settings, "TWILIO_TOKEN", "")
        or os.environ.get("TWILIO_AUTH_TOKEN", "")
        or os.environ.get("TWILIO_TOKEN", "")
        or ""
    ).strip()

    sms_from = str(
        getattr(settings, "TWILIO_PHONE_NUMBER", "")
        or getattr(settings, "TWILIO_SMS_FROM", "")
        or getattr(settings, "TWILIO_FROM_NUMBER", "")
        or os.environ.get("TWILIO_PHONE_NUMBER", "")
        or os.environ.get("TWILIO_SMS_FROM", "")
        or os.environ.get("TWILIO_FROM_NUMBER", "")
        or ""
    ).strip()
    return sid, token, sms_from



def _gatigo_normalize_phone(phone: str) -> str:
    raw = "".join(ch for ch in (phone or "").strip() if ch.isdigit() or ch == "+")
    if not raw:
        return ""
    if raw.startswith("+"):
        return raw
    if len(raw) == 10:
        return f"+91{raw}"
    return f"+{raw}"


def _gatigo_passenger_name(booking) -> str:
    name = (getattr(booking, "passenger_name", None) or "").strip()
    if name:
        return name
    user = getattr(booking, "user", None)
    if user:
        full = getattr(user, "get_full_name", lambda: "")().strip()
        return full or (getattr(user, "username", "") or "Traveller").strip()
    return "Traveller"


def _gatigo_normalize_phone(raw_phone):
    digits = "".join(ch for ch in str(raw_phone or "") if ch.isdigit())
    if len(digits) == 10:
        return f"+91{digits}"
    if len(digits) > 10 and not str(raw_phone or "").strip().startswith("+"):
        return f"+{digits}"
    return str(raw_phone or "").strip()


def api_send_booking_whatsapp(request):
    import urllib.parse
    from django.conf import settings
    from django.http import JsonResponse

    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "POST required"}, status=405)

    ref = (request.POST.get("ref") or "").strip()
    title = (request.POST.get("title") or "GatiGo Booking").strip()
    date_str = (request.POST.get("date") or "").strip()
    total = (request.POST.get("total") or "").strip()
    passenger = (request.POST.get("passenger") or request.POST.get("name") or "").strip()
    seats = (request.POST.get("seats") or request.POST.get("seat_count") or "").strip()
    payment_type = (request.POST.get("payment_type") or request.POST.get("payment_method") or "").strip()
    raw_phone = (request.POST.get("phone") or "").strip()
    send_sms_too = (request.POST.get("send_sms", "1") or "1").strip().lower() in ("1", "true", "yes")

    if not passenger and getattr(request, "user", None) and request.user.is_authenticated:
        passenger = request.user.get_full_name() or request.user.username

    if not raw_phone and getattr(request, "user", None) and request.user.is_authenticated:
        profile = getattr(request.user, "profile", None)
        raw_phone = str(getattr(profile, "phone", "") or "").strip()

    e164 = _gatigo_normalize_phone(raw_phone)
    digits = "".join(ch for ch in e164 if ch.isdigit())

    msg = _gatigo_build_booking_message(
        ref=ref,
        title=title,
        date_str=date_str,
        passenger=passenger,
        seats=seats,
        payment_type=payment_type,
        total=total,
    )
    wa_url = (
        f"https://wa.me/{digits}?text={urllib.parse.quote(msg)}"
        if digits
        else f"https://wa.me/?text={urllib.parse.quote(msg)}"
    )

    sms_sent = False
    if send_sms_too and e164:
        sms_sent = send_booking_sms(
            e164,
            ref=ref,
            title=title,
            date_str=date_str,
            passenger=passenger,
            seats=seats,
            payment_type=payment_type,
            total=total,
        )

    get_cfg = globals().get("_gatigo_get_twilio_config")
    sid, token, _ = get_cfg() if callable(get_cfg) else ("", "", "")
    wa_from = str(getattr(settings, "TWILIO_WHATSAPP_FROM", "") or "").strip()

    if sid and token and wa_from and e164:
        try:
            from twilio.rest import Client
            Client(sid, token).messages.create(
                from_=wa_from if wa_from.startswith("whatsapp:") else f"whatsapp:{wa_from}",
                to=f"whatsapp:{e164}",
                body=msg,
            )
            return JsonResponse({"ok": True, "mode": "twilio", "sms_sent": sms_sent, "wa_url": wa_url, "message": msg})
        except Exception as exc:
            print("Twilio WhatsApp failed:", exc)
            return JsonResponse({
                "ok": True,
                "mode": "fallback_link",
                "sms_sent": sms_sent,
                "wa_url": wa_url,
                "message": msg,
                "warning": str(exc),
            })

    return JsonResponse({"ok": True, "mode": "fallback_link", "sms_sent": sms_sent, "wa_url": wa_url, "message": msg})


from django.db.models import Q
from django.http import JsonResponse
from django.utils import timezone

def api_search_rides(request):
    from datetime import date, time
    from django.db.models import Q
    from django.http import JsonResponse
    from django.utils import timezone

    source = (request.GET.get("source") or "").strip()
    destination = (request.GET.get("destination") or "").strip()
    travel_date = (request.GET.get("date") or "").strip()
    ac_type = (request.GET.get("ac_type") or "").strip().lower()
    time_slot = (request.GET.get("time_slot") or "").strip().lower()
    max_price = request.GET.get("max_price")
    min_rating = request.GET.get("min_rating")

    today = timezone.localdate()
    if travel_date:
        try:
            if date.fromisoformat(travel_date) < today:
                return JsonResponse({"error": "Past dates are not allowed.", "rides": [], "cities": []}, status=400)
        except ValueError:
            pass

    model = globals().get("Ride") or globals().get("Route") or globals().get("Booking")
    if model is None:
        return JsonResponse({"rides": [], "cities": []})

    try:
        qs = model.objects.all()
        fields = {f.name: f for f in model._meta.fields}
        if "is_active" in fields:
            qs = qs.filter(is_active=True)
        if source and "source" in fields:
            qs = qs.filter(source__icontains=source)
        if destination and "destination" in fields:
            qs = qs.filter(destination__icontains=destination)
        if ac_type in {"ac", "non_ac"} and "ac_type" in fields:
            qs = qs.filter(ac_type__iexact=ac_type)
        if max_price and "price" in fields:
            try:
                qs = qs.filter(price__lte=float(max_price))
            except ValueError:
                pass
        if min_rating and "rating" in fields:
            try:
                qs = qs.filter(rating__gte=float(min_rating))
            except ValueError:
                pass

        slots = {
            "morning": (time(5, 0), time(11, 59)),
            "afternoon": (time(12, 0), time(16, 59)),
            "evening": (time(17, 0), time(20, 59)),
            "night": (time(21, 0), time(4, 59)),
        }
        if time_slot in slots and "departure_time" in fields:
            s, e = slots[time_slot]
            if time_slot == "night":
                qs = qs.filter(Q(departure_time__gte=s) | Q(departure_time__lte=e))
            else:
                qs = qs.filter(departure_time__gte=s, departure_time__lte=e)

        cities = set()
        for col in ("source", "destination"):
            if col in fields:
                cities.update(v for v in model.objects.values_list(col, flat=True) if v)

        rides = []
        for r in qs[:50]:
            src = getattr(r, "source", "") or ""
            dst = getattr(r, "destination", "") or ""
            dep = getattr(r, "departure_time", "") or ""
            rides.append({
                "id": r.id,
                "title": getattr(r, "name", None) or f"{src} -> {dst}".strip(" ->"),
                "source": src,
                "destination": dst,
                "departure_time": str(dep)[:5],
                "ac_type": getattr(r, "ac_type", "ac") or "ac",
                "price": float(getattr(r, "price", 0) or 0),
                "rating": float(getattr(r, "rating", 4.5) or 4.5),
                "seats_available": int(getattr(r, "seats_available", 12) or 12),
                "date": travel_date or str(today),
            })
        return JsonResponse({"rides": rides, "cities": sorted(cities)})
    except Exception as exc:
        return JsonResponse({"error": str(exc), "rides": [], "cities": []}, status=500)


def _save_booking_safely(payload, user):
    import json, logging
    from decimal import Decimal
    from django.http import JsonResponse
    from bookings.models import Booking

    logger = logging.getLogger(__name__)
    try:
        fields = {f.name for f in Booking._meta.fields}
        data = {}

        aliases = {
            "payment_id": ["payment_id", "razorpay_payment_id", "txn_id"],
            "seats": ["seats", "seat_count", "selected_seats"],
            "seat_type": ["seat_type", "seatType", "fare_type"],
            "total_amount": ["total_amount", "total", "amount", "fare"],
            "passenger_name": ["passenger_name", "name", "customer_name"],
            "phone": ["phone", "mobile", "mobile_number"],
            "email": ["email", "customer_email"],
            "route": ["route", "title"],
            "source": ["source", "from_city"],
            "destination": ["destination", "to_city"],
            "travel_date": ["travel_date", "date"],
        }
        for model_col, keys in aliases.items():
            if model_col in fields:
                for k in keys:
                    if k in payload and payload[k] not in (None, ""):
                        data[model_col] = payload[k]
                        break

        if "user" in fields and getattr(user, "is_authenticated", False):
            data["user"] = user
        if "status" in fields and "status" not in data:
            data["status"] = "CONFIRMED"
        if "payment_status" in fields and "payment_status" not in data:
            data["payment_status"] = "PAID"

        booking = Booking.objects.create(**data)
        ref = getattr(booking, "reference", None) or getattr(booking, "booking_ref", None) or f"BP-{booking.id}"
        return JsonResponse({"ok": True, "id": booking.id, "reference": ref | attach_ticket_messaging(payload, ref, payment_id) })
    except Exception as exc:
        logger.exception("save_booking failed for payment_id=%s", payload.get("payment_id") or payload.get("razorpay_payment_id"))
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)


def attach_ticket_messaging(payload, reference, payment_id="", booking=None):
    name = (
        payload.get("passenger_name")
        or payload.get("name")
        or getattr(booking, "passenger_name", "")
        or getattr(booking, "name", "")
        or "Passenger"
    )
    route = (
        payload.get("route")
        or payload.get("title")
        or getattr(booking, "route", "")
        or "GatiGo Trip"
    )
    travel_date = (
        payload.get("travel_date")
        or payload.get("date")
        or str(getattr(booking, "travel_date", "") or "")
    )
    seats = (
        payload.get("seats")
        or payload.get("seat_count")
        or getattr(booking, "seats", "")
        or ""
    )
    total_amount = (
        payload.get("total_amount")
        or payload.get("total")
        or payload.get("amount")
        or getattr(booking, "total_amount", "")
        or ""
    )
    phone = (
        payload.get("phone")
        or payload.get("mobile")
        or getattr(booking, "phone", "")
        or ""
    )
    pay_id = payment_id or payload.get("payment_id") or payload.get("razorpay_payment_id") or ""
    ticket_message = build_ticket_message(name, route, travel_date, seats, total_amount, reference, pay_id)
    whatsapp_url = build_whatsapp_ticket_url(phone, name, route, travel_date, seats, total_amount, reference, pay_id)
    return {
        "ticket_message": ticket_message,
        "whatsapp_url": whatsapp_url,
    }

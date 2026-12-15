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


def send_welcome_sms(to_phone, username):
    """Sends a welcome SMS via Twilio. Never breaks signup if it fails."""
    to_phone = normalize_phone(to_phone)
    if not to_phone or TwilioClient is None:
        return
    try:
        _twilio().messages.create(
            body=f"Hi {username}! 👋 Welcome to GatiGo. Your account has been successfully created. Enjoy booking with us!",
            from_=settings.TWILIO_PHONE_NUMBER,
            to=to_phone,
        )
    except Exception:
        logger.exception("Twilio welcome SMS failed")


def send_booking_sms(to_phone, body):
    to_phone = normalize_phone(to_phone)
    if not to_phone or TwilioClient is None:
        return
    try:
        _twilio().messages.create(body=body, from_=settings.TWILIO_PHONE_NUMBER, to=to_phone)
    except Exception:
        logger.exception("Twilio booking SMS failed")


def send_booking_whatsapp(to_phone, body):
    from_number = getattr(settings, 'TWILIO_WHATSAPP_NUMBER', '') or getattr(settings, 'TWILIO_PHONE_NUMBER', '')
    to_phone = normalize_phone(to_phone)
    if not from_number or not to_phone or TwilioClient is None:
        return
    if not str(from_number).startswith("whatsapp:"):
        from_number = f"whatsapp:{from_number}"
    try:
        _twilio().messages.create(body=body, from_=from_number, to=f"whatsapp:{to_phone}")
    except Exception:
        logger.exception("Twilio WhatsApp failed")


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
    name = booking.passenger_name or request.user.username
    destination = booking.destination or booking.title
    seats = '' if booking.service_type == 'hotels' else extract_seats(booking.extra)
    seats_text = f" Seats: {seats}." if seats else ''
    return (
        f"Hi {name}, your trip to {destination} is booked!{seats_text} "
        f"Booking ID: {extract_booking_ref(booking)}. "
        f"View your full itinerary here: {booking_link(request, booking)}. "
        f"Safe travels!"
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
                f"Dear {booking.passenger_name}, your booking for {booking.title} is confirmed! "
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
    })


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

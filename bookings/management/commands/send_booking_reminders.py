from django.core.management.base import BaseCommand
from django.utils import timezone
from bookings.models import Booking
from bookings.notifications import send_booking_reminder


class Command(BaseCommand):
    help = "Send SMS or WhatsApp reminders for bookings on a target date (default: today)"

    def add_arguments(self, parser):
        parser.add_argument("--date", type=str, default="", help="Match booking date string (e.g. 2026-12-17)")
        parser.add_argument("--channel", type=str, default="sms", choices=["sms", "whatsapp"])

    def handle(self, *args, **options):
        target_date = (options["date"] or str(timezone.localdate())).strip()
        channel = options["channel"]
        qs = Booking.objects.filter(date__icontains=target_date) if target_date else Booking.objects.all()
        sent = 0
        for booking in qs:
            if send_booking_reminder(booking, channel=channel):
                sent += 1
        self.stdout.write(
            self.style.SUCCESS(f"Processed {qs.count()} bookings; sent {sent} {channel} reminders for '{target_date}'.")
        )

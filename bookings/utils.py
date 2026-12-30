from twilio.rest import Client
from django.conf import settings

def send_registration_sms(to_phone, username):
    """Sends registration success SMS."""
    if not to_phone:
        return
    try:
        client = Client(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)
        
        # Ensure proper +91 prefix formatting for India
        formatted_phone = str(to_phone).strip()
        if not formatted_phone.startswith('+'):
            formatted_phone = f"+91{formatted_phone}" if len(formatted_phone) == 10 else f"+{formatted_phone}"

        client.messages.create(
            body=f"Hi {username}! You have been registered successfully to GatiGo. Welcome aboard!",
            from_=settings.TWILIO_PHONE_NUMBER,
            to=formatted_phone
        )
    except Exception as e:
        print(f"Registration SMS Error: {e}")
        
def send_whatsapp_or_sms(to_phone_number, message_body):
    client = Client(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)
    
    # Format phone number for India (+91)
    raw_phone = str(to_phone_number).replace('+', '').replace(' ', '').strip()
    formatted_phone = f"+91{raw_phone}" if len(raw_phone) == 10 else f"+{raw_phone}"

    message = client.messages.create(
        body=message_body,
        from_=f"whatsapp:{settings.TWILIO_PHONE_NUMBER}",
        to=f"whatsapp:{formatted_phone}"
    )
    return message.sid        

def send_booking_sms(to_phone, passenger_name, title, price):
    """Sends booking confirmation SMS."""
    if not to_phone:
        return
    try:
        client = Client(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)
        
        formatted_phone = str(to_phone).strip()
        if not formatted_phone.startswith('+'):
            formatted_phone = f"+91{formatted_phone}" if len(formatted_phone) == 10 else f"+{formatted_phone}"

        client.messages.create(
            body=f"Hi {passenger_name}! ✅ You have successfully booked the ticket for '{title}' ({price}). Have a great trip with GatiGo!",
            from_=settings.TWILIO_PHONE_NUMBER,
            to=formatted_phone
        )
    except Exception as e:
        print(f"Booking SMS Error: {e}")

def send_whatsapp_ticket_media(to_phone, passenger_name, message_body, media_url):
    """Sends WhatsApp confirmation message with a PDF/Image media attachment."""
    if not to_phone:
        return
    try:
        client = Client(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)
        
        raw_phone = str(to_phone).replace('+', '').replace(' ', '').strip()
        formatted_phone = f"+91{raw_phone}" if len(raw_phone) == 10 else f"+{raw_phone}"

        message = client.messages.create(
            from_=f"whatsapp:{settings.TWILIO_PHONE_NUMBER}",
            body=message_body,
            media_url=[media_url],  # Public URL pointing to your ticket document/PDF
            to=f"whatsapp:{formatted_phone}"
        )
        return message.sid
    except Exception as e:
        print(f"WhatsApp Media Error: {e}")
        return None
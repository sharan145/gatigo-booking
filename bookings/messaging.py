from urllib.parse import quote


def build_ticket_message(name, route, travel_date, seats, total_amount, reference, payment_id):
    return (
        f"Hi {name}, your GatiGo ticket is booked!\n"
        f"Route: {route}\n"
        f"Date: {travel_date}\n"
        f"Seats: {seats}\n"
        f"Amount Paid: ₹{total_amount} (Ref: {reference}, Pay ID: {payment_id})\n"
        f"Show this message at boarding. Need help? Reply here."
    )


def build_whatsapp_ticket_url(phone, name, route, travel_date, seats, total_amount, reference, payment_id):
    digits = "".join(ch for ch in str(phone or "") if ch.isdigit())
    if len(digits) == 10:
        digits = "91" + digits
    msg = build_ticket_message(name, route, travel_date, seats, total_amount, reference, payment_id)
    return f"https://wa.me/{digits}?text={quote(msg)}"

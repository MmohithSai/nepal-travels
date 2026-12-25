"""Razorpay. With no keys and DEBUG=1, a fake gateway lets the whole flow run locally."""

import razorpay
from django.conf import settings


def fake():
    return settings.DEBUG and not settings.RAZORPAY_KEY_ID


def _client():
    return razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))


def _paise(amount):
    return int(amount * 100)


def create_order(booking):
    if fake():
        return f"order_FAKE{booking.ref}"
    order = _client().order.create(
        {"amount": _paise(booking.amount), "currency": "INR", "receipt": booking.ref, "notes": {"pnr": booking.ref}}
    )
    return order["id"]


def verify_checkout(order_id, payment_id, signature):
    """True only if Razorpay signed this order+payment pair with our secret."""
    try:
        _client().utility.verify_payment_signature(
            {"razorpay_order_id": order_id, "razorpay_payment_id": payment_id, "razorpay_signature": signature}
        )
        return True
    except razorpay.errors.SignatureVerificationError:
        return False


def verify_webhook(body, signature):
    if not settings.RAZORPAY_WEBHOOK_SECRET or not signature:
        return False
    try:
        _client().utility.verify_webhook_signature(body, signature, settings.RAZORPAY_WEBHOOK_SECRET)
        return True
    except razorpay.errors.SignatureVerificationError:
        return False


def captured_payment(order_id):
    """Payment id if this order has been paid, else None. Captures an authorised payment."""
    if fake():
        return None
    client = _client()
    for p in client.order.payments(order_id).get("items", []):
        if p["status"] == "captured":
            return p["id"]
        if p["status"] == "authorized":
            client.payment.capture(p["id"], p["amount"], {"currency": "INR"})
            return p["id"]
    return None


def refund(payment_id, amount, refund_pk):
    """Start a refund; returns Razorpay's refund id. Looks for one already made for this row
    first, so a crash between the API call and our save cannot refund twice."""
    if fake():
        return f"rfnd_FAKE{refund_pk}"
    client = _client()
    for r in client.payment.fetch_multiple_refund(payment_id).get("items", []):
        if r.get("notes", {}).get("refund_pk") == str(refund_pk):
            return r["id"]
    return client.payment.refund(payment_id, {"amount": _paise(amount), "notes": {"refund_pk": str(refund_pk)}})["id"]

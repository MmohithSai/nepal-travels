"""PDF ticket and the emails that carry it."""

from io import BytesIO

from django.conf import settings
from django.core.mail import EmailMessage
from django.template.loader import render_to_string
from django.utils import translation
from reportlab.graphics import renderPDF
from reportlab.graphics.barcode import qr
from reportlab.graphics.shapes import Drawing
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from .models import Outbox

INK, ACCENT, MUTED = HexColor("#14213d"), HexColor("#e8890c"), HexColor("#6b7280")


def booking_url(booking):
    return f"{settings.SITE_URL}/b/{booking.token}/"


def ticket_pdf(booking):
    # ponytail: built-in PDF fonts are Latin only, so the ticket is in English and passenger
    # names are restricted to English letters on the form. Embed a font if that must change.
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    w, h = A4
    x, y = 18 * mm, h - 22 * mm

    c.setFillColor(INK)
    c.rect(0, h - 34 * mm, w, 34 * mm, stroke=0, fill=1)
    c.setFillColor(HexColor("#ffffff"))
    c.setFont("Helvetica-Bold", 20)
    c.drawString(x, y, settings.SITE_NAME)
    c.setFont("Helvetica", 10)
    c.drawString(x, y - 6 * mm, "Bus e-ticket  ·  India – Nepal")
    c.setFont("Helvetica-Bold", 16)
    c.drawRightString(w - x, y, f"PNR {booking.ref}")
    c.setFont("Helvetica", 10)
    c.drawRightString(w - x, y - 6 * mm, booking.get_status_display().upper())

    def field(label, value, fx, fy, size=12):
        c.setFillColor(MUTED)
        c.setFont("Helvetica", 8)
        c.drawString(fx, fy, label.upper())
        c.setFillColor(INK)
        c.setFont("Helvetica-Bold", size)
        c.drawString(fx, fy - 5.5 * mm, str(value))

    b, d = booking.boarding, booking.dropping
    y = h - 48 * mm
    field("From", b.stop.city, x, y, 16)
    field("To", d.stop.city, x + 70 * mm, y, 16)
    y -= 16 * mm
    field("Boarding point", b.stop.name, x, y)
    field("Dropping point", d.stop.name, x + 70 * mm, y)
    y -= 14 * mm
    field("Boarding time", f"{booking.boards_at:%a %d %b %Y, %H:%M} {b.stop.tz_label}", x, y)
    field("Arrival (approx.)", f"{booking.drops_at:%a %d %b %Y, %H:%M} {d.stop.tz_label}", x + 70 * mm, y)
    y -= 14 * mm
    field("Bus", booking.trip.bus.name, x, y)
    field("Seats", ", ".join(booking.seats), x + 70 * mm, y)

    size = 36 * mm
    widget = qr.QrCodeWidget(booking_url(booking))
    x0, y0, x1, y1 = widget.getBounds()
    drawing = Drawing(size, size, transform=[size / (x1 - x0), 0, 0, size / (y1 - y0), 0, 0])
    drawing.add(widget)
    renderPDF.draw(drawing, c, w - x - size, h - 48 * mm - size + 4 * mm)

    y -= 16 * mm
    c.setStrokeColor(ACCENT)
    c.setDash(3, 3)
    c.line(x, y + 6 * mm, w - x, y + 6 * mm)
    c.setDash()
    c.setFillColor(MUTED)
    c.setFont("Helvetica", 8)
    cols = [x, x + 14 * mm, x + 78 * mm, x + 92 * mm, x + 112 * mm, x + 138 * mm]
    for cx, head in zip(cols, ["SEAT", "PASSENGER", "AGE", "GENDER", "NATIONALITY", "ID"]):
        c.drawString(cx, y, head)
    c.setFillColor(INK)
    c.setFont("Helvetica", 10)
    for p in booking.passengers.all():
        y -= 6.5 * mm
        row = [p.seat, p.name, p.age, p.get_gender_display(), p.get_nationality_display(), p.get_id_type_display()]
        for cx, val in zip(cols, row):
            c.drawString(cx, y, str(val)[:34])

    y -= 12 * mm
    c.setFont("Helvetica-Bold", 12)
    c.drawString(x, y, f"Total paid: INR {booking.amount:,.2f}")
    c.setFont("Helvetica", 8)
    c.setFillColor(MUTED)
    if settings.GST_PERCENT:
        gst = booking.amount * settings.GST_PERCENT / (100 + settings.GST_PERCENT)
        c.drawString(x, y - 5 * mm, f"Includes GST of INR {gst:,.2f} ({settings.GST_PERCENT}%)")

    y -= 16 * mm
    c.setFillColor(INK)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(x, y, "Before you travel")
    c.setFont("Helvetica", 9)
    for line in [
        "Reach the boarding point 60 minutes early. The bus cannot wait at the border.",
        "Carry the ORIGINAL identity document named above for every passenger. Aadhaar alone may be refused.",
        "Indian citizens: passport or voter ID. Nepali citizens: passport or citizenship certificate. Others: passport and visa.",
        "Nepal time (NPT) is 15 minutes ahead of India time (IST). Times above are local to each stop.",
        "Baggage: 2 pieces, 25 kg in total per passenger. No commercial goods.",
        f"Help: {settings.SUPPORT_PHONE}  {settings.SUPPORT_EMAIL}",
        f"Manage or cancel this booking: {booking_url(booking)}",
    ]:
        y -= 5.5 * mm
        c.drawString(x, y, "•  " + line)

    c.showPage()
    c.save()
    return buf.getvalue()


def send(outbox):
    """Send one queued email in the language the customer booked in."""
    b = outbox.booking
    if not b.email:
        return
    with translation.override(b.language):
        ctx = {"b": b, "url": booking_url(b), "site_name": settings.SITE_NAME}
        body = render_to_string(f"email/{outbox.kind}.txt", ctx)
        subject, _sep, body = body.partition("\n")
        msg = EmailMessage(subject.strip(), body.strip(), to=[b.email])
        if outbox.kind == Outbox.TICKET:
            msg.attach(f"ticket-{b.ref}.pdf", ticket_pdf(b), "application/pdf")
        msg.send()

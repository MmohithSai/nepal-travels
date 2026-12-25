import secrets

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

REF_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I


def new_ref():
    return "".join(secrets.choice(REF_ALPHABET) for _i in range(8))


def new_token():
    return secrets.token_urlsafe(18)


class Booking(models.Model):
    PENDING, CONFIRMED, CANCELLED, EXPIRED = "pending", "confirmed", "cancelled", "expired"
    WEB, COUNTER, AGENT = "web", "counter", "agent"

    ref = models.CharField("PNR", max_length=8, unique=True, default=new_ref)
    token = models.CharField(max_length=32, unique=True, default=new_token)  # unguessable, used in links
    trip = models.ForeignKey("trips.Trip", on_delete=models.PROTECT, related_name="bookings")
    boarding = models.ForeignKey("trips.RouteStop", on_delete=models.PROTECT, related_name="+")
    dropping = models.ForeignKey("trips.RouteStop", on_delete=models.PROTECT, related_name="+")
    status = models.CharField(
        max_length=10,
        default=PENDING,
        db_index=True,
        choices=[(PENDING, _("Awaiting payment")), (CONFIRMED, _("Confirmed")), (CANCELLED, _("Cancelled")), (EXPIRED, _("Expired"))],
    )
    channel = models.CharField(max_length=8, default=WEB, choices=[(WEB, "Website"), (COUNTER, "Counter"), (AGENT, "Agent")])
    email = models.EmailField(blank=True, db_index=True)
    phone = models.CharField(max_length=16, blank=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    commission = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    refund_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    hold_expires_at = models.DateTimeField()
    agent = models.ForeignKey("accounts.Agent", null=True, blank=True, on_delete=models.PROTECT)
    sold_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    language = models.CharField(max_length=5, default="en")
    created_ip = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.ref

    @property
    def boards_at(self):
        return self.trip.time_at(self.boarding)

    @property
    def drops_at(self):
        return self.trip.time_at(self.dropping)

    @property
    def seats(self):
        return sorted(c.seat for c in self.claims.all())

    @property
    def hold_live(self):
        return self.status == self.PENDING and self.hold_expires_at > timezone.now()


class SeatClaim(models.Model):
    """The seat ledger. The database allows only one held-or-confirmed claim per trip and seat."""

    HELD, CONFIRMED, RELEASED = "held", "confirmed", "released"

    trip = models.ForeignKey("trips.Trip", on_delete=models.PROTECT, related_name="claims")
    seat = models.CharField(max_length=6)
    booking = models.ForeignKey(Booking, null=True, blank=True, on_delete=models.PROTECT, related_name="claims")
    status = models.CharField(max_length=10, default=HELD, choices=[(HELD, "Held"), (CONFIRMED, "Confirmed"), (RELEASED, "Released")])
    expires_at = models.DateTimeField(null=True, blank=True, help_text="For holds and agent blocks")
    blocked_for = models.ForeignKey(
        "accounts.Agent",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        help_text="Quota: leave booking empty, pick the agent, set status Held and a release time in 'expires at'.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["trip", "seat"], condition=Q(status__in=["held", "confirmed"]), name="one_active_claim_per_seat"
            )
        ]

    def __str__(self):
        return f"{self.trip_id}/{self.seat} {self.status}"


class Passenger(models.Model):
    GENDERS = [("M", _("Male")), ("F", _("Female")), ("O", _("Other"))]
    NATIONALITIES = [("IN", _("Indian")), ("NP", _("Nepali")), ("XX", _("Other"))]
    ID_TYPES = [
        ("passport", _("Passport")),
        ("voter", _("Voter ID card (India)")),
        ("citizenship", _("Citizenship certificate (Nepal)")),
    ]

    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name="passengers")
    seat = models.CharField(max_length=6)
    name = models.CharField(max_length=60)
    age = models.PositiveSmallIntegerField()
    gender = models.CharField(max_length=1, choices=GENDERS)
    nationality = models.CharField(max_length=2, choices=NATIONALITIES)
    id_type = models.CharField(max_length=12, choices=ID_TYPES)
    id_number = models.CharField(max_length=30, blank=True)
    fare = models.DecimalField(max_digits=8, decimal_places=2)

    class Meta:
        ordering = ["seat"]
        constraints = [models.UniqueConstraint(fields=["booking", "seat"], name="one_passenger_per_seat")]


class Payment(models.Model):
    CREATED, PAID = "created", "paid"
    RAZORPAY, CASH, UPI, AGENT_CREDIT = "razorpay", "cash", "upi", "agent"

    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="payments")
    method = models.CharField(
        max_length=10,
        choices=[(RAZORPAY, "Razorpay"), (CASH, _("Cash")), (UPI, _("UPI at counter")), (AGENT_CREDIT, _("Agent account"))],
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=10, default=CREATED, choices=[(CREATED, "Created"), (PAID, "Paid")])
    rzp_order_id = models.CharField(max_length=40, unique=True, null=True, blank=True)
    rzp_payment_id = models.CharField(max_length=40, unique=True, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    paid_at = models.DateTimeField(null=True, blank=True)


class Refund(models.Model):
    PENDING, SENT, DONE, FAILED, MANUAL = "pending", "sent", "done", "failed", "manual"

    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name="refunds")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(
        max_length=10,
        default=PENDING,
        choices=[
            (PENDING, _("Being processed")),
            (SENT, _("Sent to your bank")),
            (DONE, _("Refunded")),
            (FAILED, _("Failed – contact support")),
            (MANUAL, _("Collect from the counter or agent")),
        ],
    )
    reason = models.CharField(max_length=100, blank=True)
    rzp_refund_id = models.CharField(max_length=40, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)


class GatewayEvent(models.Model):
    """Every webhook event is stored once, so a repeat delivery is ignored."""

    event_id = models.CharField(max_length=80, unique=True)
    kind = models.CharField(max_length=40)
    received_at = models.DateTimeField(auto_now_add=True)


class CancellationRule(models.Model):
    hours_before = models.PositiveIntegerField(unique=True, help_text="Cancelled at least this many hours before boarding…")
    refund_percent = models.PositiveSmallIntegerField(help_text="…gets this percentage back")

    class Meta:
        ordering = ["-hours_before"]

    def __str__(self):
        return f"{self.hours_before}h+ → {self.refund_percent}%"


class Outbox(models.Model):
    """Emails to send. Saved in the same transaction as the booking change; sent by the worker."""

    TICKET, CANCELLED = "ticket", "cancelled"

    kind = models.CharField(max_length=10)
    booking = models.ForeignKey(Booking, on_delete=models.CASCADE)
    attempts = models.PositiveSmallIntegerField(default=0)
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

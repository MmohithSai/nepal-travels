"""The only code that changes seats, bookings and money. Website, counter and agents all call these."""

import logging
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.models import Agent, AgentLedger
from trips.models import Trip

from . import gateway
from .models import Booking, CancellationRule, Outbox, Payment, Refund, SeatClaim

log = logging.getLogger(__name__)
CENT = Decimal("0.01")


class BookingError(Exception):
    pass


class SeatUnavailable(BookingError):
    pass


def taken_seats(trip, agent=None):
    """Seats that cannot be chosen right now. An agent's own quota seats are free to that agent."""
    q = SeatClaim.objects.filter(trip=trip).filter(
        Q(status=SeatClaim.CONFIRMED)
        | Q(status=SeatClaim.HELD, expires_at__gt=timezone.now())
        | Q(status=SeatClaim.HELD, expires_at__isnull=True)  # a staff block with no release time
    )
    if agent:
        q = q.exclude(booking__isnull=True, blocked_for=agent)
    return set(q.values_list("seat", flat=True))


def hold_seats(trip, seats, boarding, dropping, *, channel=Booking.WEB, agent=None, user=None, ip=None, language="en", email=""):
    """Hold seats for HOLD_MINUTES. All seats or none. Raises BookingError / SeatUnavailable."""
    now = timezone.now()
    seats = sorted(set(seats))  # same order every time, so two buyers cannot deadlock
    layout = trip.bus.layout.seats()
    if not seats or len(seats) > settings.MAX_SEATS_PER_BOOKING or any(s not in layout for s in seats):
        raise BookingError(_("Please choose between 1 and %(max)s seats.") % {"max": settings.MAX_SEATS_PER_BOOKING})
    if trip.status != Trip.SCHEDULED:
        raise BookingError(_("This trip is not on sale."))
    if (
        boarding.route_id != trip.route_id
        or dropping.route_id != trip.route_id
        or boarding.order >= dropping.order
        or not boarding.can_board
        or not dropping.can_drop
    ):
        raise BookingError(_("Please choose a valid boarding and dropping point."))
    if boarding.stop.country == dropping.stop.country:
        # Treaty rule: no passenger may travel within one country only.
        raise BookingError(_("Tickets are sold only for journeys that cross the border."))
    close = timedelta(minutes=settings.WEB_SALES_CLOSE_MINUTES if channel == Booking.WEB else 0)
    if trip.time_at(boarding) - close <= now:
        raise BookingError(_("Booking for this trip has closed."))
    fares = [trip.fare_for(layout[s]) for s in seats]
    if min(fares) <= 0:
        raise BookingError(_("This trip is not on sale."))  # a fare was left at zero in the back office

    # Unpaid seats one visitor (by address) or one agent may sit on at once, so nobody can
    # empty a bus without paying. Counter staff are trusted and not limited.
    # ponytail: an address can be shared by many phones on one mobile network; if real customers
    # hit this, raise MAX_HELD_SEATS and add a bot check (e.g. Cloudflare Turnstile) on this step.
    unpaid = SeatClaim.objects.filter(status=SeatClaim.HELD, expires_at__gt=now, booking__status=Booking.PENDING)
    mine = unpaid.filter(booking__agent=agent) if agent else unpaid.filter(booking__created_ip=ip) if channel == Booking.WEB and ip else None
    if mine is not None and (
        mine.count() + len(seats) > settings.MAX_HELD_SEATS
        or mine.filter(trip=trip).count() + len(seats) > settings.MAX_SEATS_PER_BOOKING
    ):
        raise BookingError(_("Too many unfinished bookings. Please complete or wait for one to expire."))

    expires = now + timedelta(minutes=settings.HOLD_MINUTES)
    stale = Q(expires_at__lt=now)
    if agent:
        stale |= Q(booking__isnull=True, blocked_for=agent)  # the agent's own quota seats
    try:
        with transaction.atomic():
            SeatClaim.objects.filter(stale, trip=trip, seat__in=seats, status=SeatClaim.HELD).update(status=SeatClaim.RELEASED)
            booking = Booking.objects.create(
                trip=trip,
                boarding=boarding,
                dropping=dropping,
                channel=channel,
                agent=agent,
                sold_by=user,
                created_ip=ip,
                language=language,
                email=email,
                amount=sum(fares),
                hold_expires_at=expires,
            )
            for s in seats:
                # The partial unique index refuses a second active claim on a seat.
                SeatClaim.objects.create(trip=trip, seat=s, booking=booking, expires_at=expires)
    except (IntegrityError, OperationalError):
        raise SeatUnavailable(_("One of those seats was just taken. Please choose again."))
    return booking


def extend_hold(booking):
    """Give a full hold window when payment starts. Returns False if the seats are already lost."""
    with transaction.atomic():
        b = Booking.objects.select_for_update().get(pk=booking.pk)
        if not b.hold_live:
            return False
        b.hold_expires_at = timezone.now() + timedelta(minutes=settings.HOLD_MINUTES)
        b.save(update_fields=["hold_expires_at"])
        b.claims.filter(status=SeatClaim.HELD).update(expires_at=b.hold_expires_at)
    booking.hold_expires_at = b.hold_expires_at
    return True


def confirm_booking(booking_id):
    """Turn holds into sold seats. Safe to call twice. False = the seats are gone (caller refunds)."""
    with transaction.atomic():
        b = Booking.objects.select_for_update().get(pk=booking_id)
        if b.status == Booking.CONFIRMED:
            return True
        if b.status == Booking.CANCELLED:
            return False
        now = timezone.now()

        def give_up():
            b.claims.filter(status=SeatClaim.HELD).update(status=SeatClaim.RELEASED)
            b.status = Booking.EXPIRED
            b.save(update_fields=["status"])
            return False

        if b.trip.status != Trip.SCHEDULED or b.boards_at <= now:
            return give_up()  # trip cancelled or bus gone while the payment was in flight
        try:
            with transaction.atomic():
                for claim in b.claims.order_by("seat"):
                    if claim.status == SeatClaim.RELEASED:
                        # Our hold ran out before the money arrived. Take the seat back if it is still free.
                        SeatClaim.objects.filter(
                            trip=b.trip, seat=claim.seat, status=SeatClaim.HELD, expires_at__lt=now
                        ).update(status=SeatClaim.RELEASED)
                    claim.status, claim.expires_at = SeatClaim.CONFIRMED, None
                    claim.save(update_fields=["status", "expires_at"])
        except IntegrityError:
            return give_up()
        b.status, b.confirmed_at = Booking.CONFIRMED, now
        b.save(update_fields=["status", "confirmed_at"])
        Outbox.objects.create(kind=Outbox.TICKET, booking=b)
        return True


def start_payment(booking):
    """Create (or reuse) the Razorpay order for a booking."""
    if booking.channel != Booking.WEB:
        # Counter and agent sales are paid in person. Letting them pay online too would allow
        # a card refund plus an agent-account credit for the same cancellation.
        raise BookingError(_("This booking cannot be paid online."))
    payment = booking.payments.filter(method=Payment.RAZORPAY, status=Payment.CREATED).first()
    if not payment:
        extend_hold(booking)  # once per booking, so a refresh cannot hold seats for ever
        payment = Payment.objects.create(
            booking=booking, method=Payment.RAZORPAY, amount=booking.amount, rzp_order_id=gateway.create_order(booking)
        )
    return payment


def record_payment(order_id, payment_id):
    """Money has arrived for this order. Confirm the seats, or queue a refund if they are gone.
    Called by the browser return, the webhook and the worker; acts once."""
    with transaction.atomic():
        payment = Payment.objects.select_for_update().filter(rzp_order_id=order_id).first()
        if not payment:
            log.error("Payment for unknown order %s", order_id)
            return None
        if payment.status == Payment.PAID:
            return payment.booking
        payment.status, payment.rzp_payment_id, payment.paid_at = Payment.PAID, payment_id, timezone.now()
        payment.save(update_fields=["status", "rzp_payment_id", "paid_at"])
        if not confirm_booking(payment.booking_id):
            Refund.objects.create(payment=payment, amount=payment.amount, reason="Seats no longer available")
            log.warning("Late payment %s: seats gone, refund queued", payment_id)
        return payment.booking


def confirm_offline(booking, method, user):
    """Counter (cash / UPI) or agent sale: payment is taken in person, so confirm at once."""
    with transaction.atomic():
        if Booking.objects.select_for_update().get(pk=booking.pk).status != Booking.PENDING:
            raise BookingError("This booking was already processed.")
        commission = Decimal("0")
        agent = None
        if booking.agent_id:
            agent = Agent.objects.select_for_update().get(pk=booking.agent_id)
            commission = (booking.amount * agent.commission_percent / 100).quantize(CENT)
            if agent.balance() + booking.amount - commission > agent.credit_limit:
                raise BookingError(_("Credit limit reached. Please settle your account."))
            method = Payment.AGENT_CREDIT
        Payment.objects.create(booking=booking, method=method, amount=booking.amount, status=Payment.PAID, paid_at=timezone.now())
        if not confirm_booking(booking.pk):
            raise SeatUnavailable(_("The hold ran out and the seats were taken. Please start again."))
        if agent:
            Booking.objects.filter(pk=booking.pk).update(commission=commission, sold_by=user)
            AgentLedger.objects.create(agent=agent, amount=booking.amount - commission, booking=booking, note="Sale")


def refund_percent(boards_at, now=None):
    hours = (boards_at - (now or timezone.now())).total_seconds() / 3600
    rule = CancellationRule.objects.filter(hours_before__lte=max(hours, 0)).first()  # ordered largest first
    return rule.refund_percent if rule and hours > 0 else 0


def cancel_booking(booking_id, *, full_refund=False):
    """Cancel a confirmed booking and free its seats. Returns the refund amount."""
    with transaction.atomic():
        b = Booking.objects.select_for_update().get(pk=booking_id)
        if b.status != Booking.CONFIRMED:
            raise BookingError(_("This booking cannot be cancelled."))
        if not full_refund and b.boards_at <= timezone.now():
            raise BookingError(_("The bus has already left."))
        percent = 100 if full_refund else refund_percent(b.boards_at)
        refund = (b.amount * percent / 100).quantize(CENT)
        b.status, b.cancelled_at, b.refund_amount = Booking.CANCELLED, timezone.now(), refund
        b.save(update_fields=["status", "cancelled_at", "refund_amount"])
        b.claims.update(status=SeatClaim.RELEASED)
        payment = b.payments.filter(status=Payment.PAID).first()
        if refund and payment:
            online = payment.method == Payment.RAZORPAY
            Refund.objects.create(
                payment=payment, amount=refund, reason="Cancellation", status=Refund.PENDING if online else Refund.MANUAL
            )
            if b.agent_id and payment.method == Payment.AGENT_CREDIT:  # only reverse what the sale debited
                share = (refund * (b.amount - b.commission) / b.amount).quantize(CENT)
                AgentLedger.objects.create(agent_id=b.agent_id, amount=-share, booking=b, note="Cancellation")
        Outbox.objects.create(kind=Outbox.CANCELLED, booking=b)
        return refund


# ---- Worker jobs -----------------------------------------------------------------


def expire_holds():
    now = timezone.now()
    with transaction.atomic():
        expired = Booking.objects.select_for_update(skip_locked=True).filter(status=Booking.PENDING, hold_expires_at__lt=now)
        ids = list(expired.values_list("pk", flat=True))
        SeatClaim.objects.filter(booking_id__in=ids, status=SeatClaim.HELD).update(status=SeatClaim.RELEASED)
        Booking.objects.filter(pk__in=ids).update(status=Booking.EXPIRED)
    # Agent quota seats past their release time go back on sale.
    SeatClaim.objects.filter(booking__isnull=True, status=SeatClaim.HELD, expires_at__lt=now).update(status=SeatClaim.RELEASED)
    return len(ids)


def reconcile_payments(newer_than, older_than=timedelta(minutes=2)):
    """Ask Razorpay about orders we never heard back on (lost webhook, closed browser)."""
    now = timezone.now()
    n = 0
    for p in Payment.objects.filter(
        method=Payment.RAZORPAY, status=Payment.CREATED, created_at__gt=now - newer_than, created_at__lt=now - older_than
    ):
        try:
            payment_id = gateway.captured_payment(p.rzp_order_id)
        except Exception:
            log.exception("Could not check order %s", p.rzp_order_id)
            continue
        if payment_id:
            record_payment(p.rzp_order_id, payment_id)
            n += 1
    return n


def process_refunds():
    n = 0
    for r in Refund.objects.filter(status=Refund.PENDING, attempts__lt=10).select_related("payment"):
        try:
            r.rzp_refund_id = gateway.refund(r.payment.rzp_payment_id, r.amount, r.pk)
            r.status = Refund.SENT
            n += 1
        except Exception:
            log.exception("Refund %s failed", r.pk)
            r.attempts += 1
            if r.attempts >= 10:
                r.status = Refund.FAILED
        r.save(update_fields=["rzp_refund_id", "status", "attempts"])
    return n

"""Counter staff and agents. Both sell from the same live seat map as the website."""

import csv
from datetime import date, datetime, time, timedelta
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.views import LoginView, redirect_to_login
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from django_otp import user_has_device
from django_otp.forms import OTPAuthenticationForm

from accounts.models import login_locked
from bookings import services
from bookings.models import Booking, Passenger, Payment, Refund, SeatClaim
from bookings.views import get_booking, passenger_forms, save_passengers, seat_decks
from trips.models import TZ, Trip


class OpsLoginForm(OTPAuthenticationForm):
    """Password plus authenticator-app code. Only a development site (DEBUG=1) lets a user
    with no authenticator set up in with the password alone."""

    def clean(self):
        if login_locked(self.cleaned_data.get("username")):
            raise ValidationError("Too many wrong passwords. Try again in 15 minutes.")
        return super().clean()

    def clean_otp(self, user):
        if settings.DEBUG and user and not self.cleaned_data.get("otp_token") and not user_has_device(user):
            return
        super().clean_otp(user)


class OpsLogin(LoginView):
    template_name = "ops/login.html"
    authentication_form = OpsLoginForm


def ops_user(staff_only=False):
    """Agents and staff only. In production, both must have passed the authenticator-app step."""

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            user = request.user
            if not user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            request.agent = getattr(user, "agent", None)
            if not user.is_staff and (staff_only or not request.agent):
                raise PermissionDenied
            if not settings.DEBUG and not user.is_verified():
                raise PermissionDenied("Sign in with an authenticator code.")
            return view(request, *args, **kwargs)

        return wrapped

    return decorator


def _cell(value):
    """Stop spreadsheets treating a CSV cell as a formula."""
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _day(request):
    try:
        return date.fromisoformat(request.GET.get("date", ""))
    except ValueError:
        return timezone.localdate()


@ops_user()
def dashboard(request):
    day = _day(request)
    start = datetime.combine(day, time.min, tzinfo=TZ["IN"])
    trips = (
        Trip.objects.filter(departs_at__gte=start, departs_at__lt=start + timedelta(days=3))
        .select_related("route", "bus__layout")
        .annotate(sold=Count("claims", filter=Q(claims__status=SeatClaim.CONFIRMED)))
        .order_by("departs_at")
    )
    ctx = {"trips": [(t, len(t.bus.layout.seats())) for t in trips], "day": day}
    if request.agent:
        ctx["balance"] = request.agent.balance()
        ctx["sales"] = Booking.objects.filter(agent=request.agent).exclude(status=Booking.EXPIRED).select_related("trip")[:50]
    return render(request, "ops/dashboard.html", ctx)


@ops_user()
def sell(request, pk):
    trip = get_object_or_404(Trip.objects.select_related("bus__layout", "route"), pk=pk)
    stops = list(trip.route.stops.select_related("stop"))
    if request.method == "POST":
        by_pk = {str(s.pk): s for s in stops}
        try:
            booking = services.hold_seats(
                trip,
                request.POST.getlist("seats"),
                by_pk[request.POST.get("boarding")],
                by_pk[request.POST.get("dropping")],
                channel=Booking.AGENT if request.agent else Booking.COUNTER,
                agent=request.agent,
                user=request.user,
                language=request.LANGUAGE_CODE,
            )
            return redirect("ops:passengers", booking.token)
        except KeyError:
            messages.error(request, "Choose a boarding and dropping point.")
        except services.BookingError as e:
            messages.error(request, str(e))
    return render(
        request,
        "ops/sell.html",
        {
            "trip": trip,
            "decks": seat_decks(trip, request.agent),
            "boards": [(s, trip.time_at(s)) for s in stops if s.can_board],
            "drops": [(s, trip.time_at(s)) for s in stops if s.can_drop],
            "max_seats": settings.MAX_SEATS_PER_BOOKING,
        },
    )


@ops_user()
def passengers(request, token):
    booking = get_booking(token)
    if booking.sold_by_id != request.user.id and not request.user.is_staff:
        raise PermissionDenied
    if not booking.hold_live:
        messages.error(request, "The hold on these seats ran out. Please start again.")
        return redirect("ops:sell", booking.trip_id)
    forms, contact, valid = passenger_forms(request, booking, email_required=False)
    if valid:
        save_passengers(booking, forms, contact)
        method = Payment.UPI if request.POST.get("method") == Payment.UPI else Payment.CASH
        try:
            services.confirm_offline(booking, method, request.user)
            return redirect("booking", token)
        except services.BookingError as e:
            messages.error(request, str(e))
    return render(request, "ops/passengers.html", {"b": booking, "forms": forms, "contact": contact})


@ops_user(staff_only=True)
def manifest(request, pk):
    trip = get_object_or_404(Trip.objects.select_related("bus", "route"), pk=pk)
    people = (
        Passenger.objects.filter(booking__trip=trip, booking__status=Booking.CONFIRMED)
        .select_related("booking__boarding__stop", "booking__dropping__stop")
        .order_by("seat")
    )
    if request.GET.get("format") == "csv":
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = f'attachment; filename="manifest-{trip.pk}.csv"'
        w = csv.writer(response)
        w.writerow(["Seat", "Name", "Age", "Gender", "Nationality", "ID type", "ID number", "Boarding", "Dropping", "Phone", "PNR", "Bags"])
        for p in people:
            b = p.booking
            row = [p.seat, p.name, p.age, p.get_gender_display(), p.get_nationality_display(), p.get_id_type_display(),
                   p.id_number, b.boarding.stop, b.dropping.stop, b.phone, b.ref, ""]
            w.writerow([_cell(v) for v in row])
        return response
    by_nat = people.values("nationality").annotate(n=Count("id"))
    return render(request, "ops/manifest.html", {"trip": trip, "people": people, "by_nat": by_nat})


@ops_user(staff_only=True)
def report(request):
    """Daily money check: every payment should match a ticket or a refund."""
    day = _day(request)
    start = datetime.combine(day, time.min, tzinfo=TZ["IN"])
    end = start + timedelta(days=1)
    paid = Payment.objects.filter(status=Payment.PAID, paid_at__gte=start, paid_at__lt=end)
    refunds = Refund.objects.filter(created_at__gte=start, created_at__lt=end)
    # Money taken, but no ticket and no refund on its way: must be empty.
    orphans = (
        Payment.objects.filter(status=Payment.PAID)
        .exclude(booking__status__in=[Booking.CONFIRMED, Booking.CANCELLED])
        .filter(refunds__isnull=True)
        .select_related("booking")
    )
    stuck = Refund.objects.filter(status__in=[Refund.PENDING, Refund.FAILED], created_at__lt=timezone.now() - timedelta(hours=1))
    return render(
        request,
        "ops/report.html",
        {
            "day": day,
            "by_method": paid.values("method").annotate(n=Count("id"), total=Sum("amount")).order_by("method"),
            "paid_total": paid.aggregate(s=Sum("amount"))["s"] or 0,
            "refund_total": refunds.aggregate(s=Sum("amount"))["s"] or 0,
            "refunds": refunds.select_related("payment__booking"),
            "orphans": orphans,
            "cash_refunds": Refund.objects.filter(status=Refund.MANUAL).select_related("payment__booking__agent"),
            "stuck": stuck.select_related("payment__booking"),
        },
    )


@require_POST
@ops_user(staff_only=True)
def refund_paid(request, pk):
    """A clerk has handed the cash back. Marking it stops the same refund being collected twice."""
    refund = get_object_or_404(Refund, pk=pk, status=Refund.MANUAL)
    refund.status = Refund.DONE
    refund.save(update_fields=["status"])
    return redirect("ops:report")

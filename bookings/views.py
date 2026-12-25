import hashlib
import ipaddress
import json
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.db import connection, transaction
from django.http import Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from trips.models import Route, RouteStop, Stop, Trip

from . import gateway, services, tickets
from .forms import ContactForm, PassengerForm
from .models import Booking, CancellationRule, GatewayEvent, Passenger, Payment, Refund


def site(request):
    """Context for every template."""
    return {
        "SITE_NAME": settings.SITE_NAME,
        "SUPPORT_EMAIL": settings.SUPPORT_EMAIL,
        "SUPPORT_PHONE": settings.SUPPORT_PHONE,
        "customer_email": request.session.get("email"),
    }


def client_ip(request):
    for raw in (request.META.get(settings.CLIENT_IP_HEADER, "").split(",")[0], request.META.get("REMOTE_ADDR", "")):
        try:
            return str(ipaddress.ip_address(raw.strip()))
        except ValueError:
            continue
    return None


def cities():
    return list(Stop.objects.filter(routestop__isnull=False).values_list("city", flat=True).distinct().order_by("city"))


def journeys(from_city, to_city, day=None, trip=None, close_minutes=None):
    """Trips that can carry a passenger from one city to the other, across the border."""
    close = timedelta(minutes=settings.WEB_SALES_CLOSE_MINUTES if close_minutes is None else close_minutes)
    now = timezone.now()
    out = []
    routes = Route.objects.prefetch_related("stops__stop")
    for route in routes.filter(pk=trip.route_id) if trip else routes:
        stops = list(route.stops.all())
        boards = [s for s in stops if s.can_board and s.stop.city.lower() == from_city.lower()]
        if not boards:
            continue
        drops = [
            s
            for s in stops
            if s.can_drop
            and s.stop.city.lower() == to_city.lower()
            and s.order > boards[-1].order
            and s.stop.country != boards[0].stop.country
        ]
        if not drops:
            continue
        if trip:
            found = [trip]
        else:
            start = datetime.combine(day, time.min, tzinfo=boards[0].stop.tz) - timedelta(minutes=boards[0].offset_minutes)
            found = Trip.objects.filter(
                route=route, status=Trip.SCHEDULED, departs_at__gte=start, departs_at__lt=start + timedelta(days=1)
            ).select_related("bus__layout")
        for t in found:
            if t.status != Trip.SCHEDULED or t.time_at(boards[-1]) - close <= now:
                continue
            layout = t.bus.layout.seats()
            kinds = set(layout.values())
            out.append(
                {
                    "trip": t,
                    "boards": [(s, t.time_at(s)) for s in boards],
                    "drops": [(s, t.time_at(s)) for s in drops],
                    "departs": t.time_at(boards[0]),
                    "arrives": t.time_at(drops[0]),
                    "minutes": drops[0].offset_minutes - boards[0].offset_minutes,
                    "seats_left": len(layout) - len(services.taken_seats(t)),
                    "fare": min(t.fare_for(k) for k in kinds),
                    "kinds": sorted(kinds),
                }
            )
    return out


def seat_decks(trip, agent=None):
    """The bus layout with each seat's price and whether it is free, ready for the template."""
    taken = services.taken_seats(trip, agent)
    return [
        {
            "name": d["name"],
            "kind": d["kind"],
            "rows": [
                [c and {"label": c, "taken": c in taken, "fare": trip.fare_for(d["kind"])} for c in row] for row in d["rows"]
            ],
        }
        for d in trip.bus.layout.decks()
    ]


def home(request):
    popular = []
    for route in Route.objects.prefetch_related("stops__stop"):
        stops = list(route.stops.all())
        boards = [s for s in stops if s.can_board]
        drops = [s for s in stops if s.can_drop]
        if boards and drops:
            popular.append((boards[0].stop, drops[-1].stop))
    today = timezone.localdate()
    return render(
        request,
        "home.html",
        {
            "cities": cities(),
            "popular": popular,
            "today": today,
            "tomorrow": today + timedelta(days=1),
            "day": today + timedelta(days=1),
            "last_day": today + timedelta(days=settings.SALES_WINDOW_DAYS),
        },
    )


def search(request):
    from_city, to_city = request.GET.get("from", ""), request.GET.get("to", "")
    try:
        day = date.fromisoformat(request.GET.get("date", ""))
    except ValueError:
        day = timezone.localdate() + timedelta(days=1)
    results = journeys(from_city, to_city, day) if from_city and to_city else []
    kind = request.GET.get("type")
    if kind in ("seater", "sleeper"):
        results = [j for j in results if kind in j["kinds"]]
    sort = request.GET.get("sort", "time")
    results.sort(key=lambda j: j["fare"] if sort == "price" else j["departs"])
    today = timezone.localdate()
    last_day = today + timedelta(days=settings.SALES_WINDOW_DAYS)
    # Date strip: a week of days around the chosen one, kept inside the sales window
    strip_start = max(today, min(day - timedelta(days=3), last_day - timedelta(days=6)))
    return render(
        request,
        "search.html",
        {
            "results": results,
            "from_city": from_city,
            "to_city": to_city,
            "day": day,
            "days": [d for d in (strip_start + timedelta(days=i) for i in range(7)) if d <= last_day],
            "cities": cities(),
            "today": today,
            "last_day": last_day,
            "sort": sort,
            "kind": kind,
            "route_qs": urlencode({"from": from_city, "to": to_city}),
            "qs": urlencode({"from": from_city, "to": to_city, "date": day.isoformat()}),
        },
    )


def trip_detail(request, pk):
    trip = get_object_or_404(Trip.objects.select_related("bus__layout", "route"), pk=pk)
    from_city, to_city = request.GET.get("from", ""), request.GET.get("to", "")
    found = journeys(from_city, to_city, trip=trip)
    if not found:
        raise Http404
    journey = found[0]
    if request.method == "POST":
        stops = {s.pk: s for s, _t in journey["boards"] + journey["drops"]}
        try:
            boarding = stops[int(request.POST.get("boarding", 0))]
            dropping = stops[int(request.POST.get("dropping", 0))]
            booking = services.hold_seats(
                trip,
                request.POST.getlist("seats"),
                boarding,
                dropping,
                ip=client_ip(request),
                language=request.LANGUAGE_CODE,
                email=request.session.get("email", ""),
            )
            return redirect("passengers", booking.token)
        except (KeyError, ValueError):
            messages.error(request, _("Please choose a valid boarding and dropping point."))
        except services.BookingError as e:
            messages.error(request, str(e))
    return render(
        request,
        "trip.html",
        {"j": journey, "trip": trip, "decks": seat_decks(trip), "max_seats": settings.MAX_SEATS_PER_BOOKING},
    )


def taken(request, pk):
    """Polled by the seat map every few seconds."""
    agent = getattr(request.user, "agent", None) if request.user.is_authenticated else None
    return JsonResponse({"taken": sorted(services.taken_seats(get_object_or_404(Trip, pk=pk), agent))})


def get_booking(token):
    return get_object_or_404(
        Booking.objects.select_related("trip__bus", "trip__route", "boarding__stop", "dropping__stop"), token=token
    )


def save_passengers(booking, forms, contact):
    layout = booking.trip.bus.layout.seats()
    with transaction.atomic():
        booking.passengers.all().delete()
        for seat, form in forms:
            Passenger.objects.create(booking=booking, seat=seat, fare=booking.trip.fare_for(layout[seat]), **form.cleaned_data)
        booking.email = contact.cleaned_data["email"] or ""
        booking.phone = contact.cleaned_data["phone"]
        booking.save(update_fields=["email", "phone"])


def passenger_forms(request, booking, email_required=True):
    data = request.POST or None
    forms = [(seat, PassengerForm(data, prefix=f"p{i}", label_suffix="")) for i, seat in enumerate(booking.seats)]
    contact = ContactForm(data, email_required=email_required, label_suffix="", initial={"email": booking.email, "phone": booking.phone})
    valid = bool(data) and all([f.is_valid() for _s, f in forms] + [contact.is_valid()])
    return forms, contact, valid


def passengers(request, token):
    booking = get_booking(token)
    if booking.channel != Booking.WEB or not booking.hold_live:
        return redirect("booking", token)
    forms, contact, valid = passenger_forms(request, booking)
    if valid:
        save_passengers(booking, forms, contact)
        return redirect("pay", token)
    return render(request, "passengers.html", {"b": booking, "forms": forms, "contact": contact})


def pay(request, token):
    booking = get_booking(token)
    if booking.channel != Booking.WEB or not booking.hold_live:
        return redirect("booking", token)
    if not booking.passengers.exists():
        return redirect("passengers", token)
    try:
        payment = services.start_payment(booking)
    except Exception:
        messages.error(request, _("We could not reach the payment service. Please try again in a moment."))
        return redirect("passengers", token)
    booking.refresh_from_db()
    checkout = {
        "key": settings.RAZORPAY_KEY_ID,
        "order_id": payment.rzp_order_id,
        "amount": int(booking.amount * 100),
        "currency": "INR",
        "name": settings.SITE_NAME,
        "description": f"PNR {booking.ref}",
        "prefill": {"email": booking.email, "contact": booking.phone},
        "timeout": max(int((booking.hold_expires_at - timezone.now()).total_seconds()), 60),
    }
    return render(request, "pay.html", {"b": booking, "checkout": checkout, "fake": gateway.fake()})


@require_POST
def paid(request, token):
    """The browser comes back here after Razorpay. We never trust it: we check with Razorpay."""
    booking = get_booking(token)
    order_id = request.POST.get("razorpay_order_id", "")
    payment = booking.payments.filter(method=Payment.RAZORPAY, rzp_order_id=order_id).first()
    payment_id = None
    if payment and gateway.fake():
        payment_id = f"pay_FAKE{booking.ref}"
    elif payment and gateway.verify_checkout(
        order_id, request.POST.get("razorpay_payment_id", ""), request.POST.get("razorpay_signature", "")
    ):
        try:
            payment_id = gateway.captured_payment(order_id)
        except Exception:
            payment_id = None  # the worker will ask again
    if payment_id:
        services.record_payment(order_id, payment_id)
    else:
        messages.warning(
            request,
            _("We are still confirming your payment. If money left your account, your ticket or a full refund will follow automatically."),
        )
    return redirect("booking", token)


def booking_detail(request, token):
    booking = get_booking(token)
    refunds = Refund.objects.filter(payment__booking=booking)
    paid_unconfirmed = booking.status != Booking.CONFIRMED and booking.payments.filter(status=Payment.PAID).exists()
    return render(
        request,
        "booking.html",
        {
            "b": booking,
            "refunds": refunds,
            "paid_unconfirmed": paid_unconfirmed,
            "can_cancel": booking.status == Booking.CONFIRMED and booking.boards_at > timezone.now(),
        },
    )


def ticket_pdf(request, token):
    booking = get_booking(token)
    if booking.status != Booking.CONFIRMED:
        raise Http404
    response = HttpResponse(tickets.ticket_pdf(booking), content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="ticket-{booking.ref}.pdf"'
    return response


def may_cancel(request, booking):
    """The link or QR code on a ticket is seen by crew and fellow travellers, so it is not enough to cancel.
    Needs the booking's email (proved by a login code), a staff login, or the agent who sold it."""
    user = request.user
    if user.is_authenticated and (user.is_staff or (booking.agent_id and booking.agent.user_id == user.id)):
        return True
    return bool(booking.email) and request.session.get("email") == booking.email


def cancel(request, token):
    booking = get_booking(token)
    if booking.status != Booking.CONFIRMED:
        return redirect("booking", token)
    if not may_cancel(request, booking):
        if booking.email:
            messages.info(request, _("To cancel, first log in with the email used for this booking."))
            return redirect("login")
        messages.info(request, _("Tickets bought at a counter or from an agent are refunded where you bought them."))
        return redirect("booking", token)
    if request.method == "POST":
        try:
            services.cancel_booking(booking.pk)
            messages.success(request, _("Your booking is cancelled."))
        except services.BookingError as e:
            messages.error(request, str(e))
        return redirect("booking", token)
    percent = services.refund_percent(booking.boards_at)
    return render(request, "cancel.html", {"b": booking, "percent": percent, "refund": booking.amount * percent / 100})


@csrf_exempt
@require_POST
def razorpay_webhook(request):
    body = request.body.decode()
    if not gateway.verify_webhook(body, request.headers.get("X-Razorpay-Signature", "")):
        return HttpResponseForbidden()
    data = json.loads(body)
    event = data.get("event", "")
    event_id = request.headers.get("X-Razorpay-Event-Id") or hashlib.sha256(request.body).hexdigest()
    if GatewayEvent.objects.filter(event_id=event_id).exists():
        return HttpResponse("duplicate")
    with transaction.atomic():  # a failure here rolls back the event row, so Razorpay's retry is processed
        GatewayEvent.objects.create(event_id=event_id, kind=event)
        payload = data.get("payload", {})
        if event in ("payment.captured", "order.paid", "payment.authorized"):
            order_id = payload["payment"]["entity"].get("order_id")
            payment_id = order_id and gateway.captured_payment(order_id)
            if payment_id:
                services.record_payment(order_id, payment_id)
        elif event in ("refund.processed", "refund.failed"):
            status = Refund.DONE if event == "refund.processed" else Refund.FAILED
            Refund.objects.filter(rzp_refund_id=payload["refund"]["entity"]["id"]).update(status=status)
    return HttpResponse("ok")


PAGES = {"terms", "privacy", "refunds", "documents", "contact"}


def page(request, name):
    if name not in PAGES:
        raise Http404
    return render(request, f"pages/{name}.html", {"rules": CancellationRule.objects.all()})


def healthz(request):
    connection.ensure_connection()
    return HttpResponse("ok")

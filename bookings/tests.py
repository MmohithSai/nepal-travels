import hashlib
import hmac
import json
import threading
from unittest import mock
from datetime import datetime, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from accounts.models import Agent
from trips.models import TZ, Bus, Route, RouteStop, SeatLayout, Stop, Trip

from . import services
from .models import Booking, CancellationRule, GatewayEvent, Outbox, Payment, Refund, SeatClaim


def make_trip(hours_ahead=72):
    layout = SeatLayout.objects.create(name="t", plan="1 2 _ 3 4\n5 6 _ 7 8")
    bus = Bus.objects.create(name="Test bus", layout=layout)
    route = Route.objects.create(name="Delhi – Kathmandu")
    rows = [("Delhi", "IN", 0, True, False), ("Lucknow", "IN", 540, True, True), ("Kathmandu", "NP", 1530, False, True)]
    for i, (city, country, minutes, board, drop) in enumerate(rows):
        stop = Stop.objects.create(city=city, name=f"{city} stand", country=country)
        RouteStop.objects.create(route=route, stop=stop, order=i, offset_minutes=minutes, can_board=board, can_drop=drop)
    return Trip.objects.create(route=route, bus=bus, departs_at=timezone.now() + timedelta(hours=hours_ahead), fare_seater=3000)


def stops(trip):
    return list(trip.route.stops.select_related("stop"))


def hold(trip, seats, **kw):
    delhi, _lucknow, ktm = stops(trip)
    return services.hold_seats(trip, seats, delhi, ktm, **kw)


def pay_online(booking, payment_id="pay_1"):
    payment = Payment.objects.create(booking=booking, method=Payment.RAZORPAY, amount=booking.amount, rzp_order_id=f"order_{booking.ref}")
    services.record_payment(payment.rzp_order_id, payment_id)
    booking.refresh_from_db()
    return payment


class ConcurrencyTest(TransactionTestCase):
    def test_fifty_buyers_one_seat_one_winner(self):
        trip = make_trip()
        results = []

        def buy():
            try:
                hold(trip, ["1"])
                results.append("won")
            except services.SeatUnavailable:
                results.append("lost")
            finally:
                connection.close()

        threads = [threading.Thread(target=buy) for _ in range(50)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(results.count("won"), 1)
        self.assertEqual(results.count("lost"), 49)
        self.assertEqual(SeatClaim.objects.filter(trip=trip, seat="1", status=SeatClaim.HELD).count(), 1)


class SeatRulesTest(TestCase):
    def setUp(self):
        self.trip = make_trip()

    def test_all_seats_or_none(self):
        hold(self.trip, ["2"])
        with self.assertRaises(services.SeatUnavailable):
            hold(self.trip, ["1", "2", "3"])
        self.assertEqual(services.taken_seats(self.trip), {"2"})
        self.assertEqual(Booking.objects.count(), 1)

    def test_domestic_segment_refused(self):
        delhi, lucknow, _ktm = stops(self.trip)
        with self.assertRaisesMessage(services.BookingError, "cross the border"):
            services.hold_seats(self.trip, ["1"], delhi, lucknow)

    def test_unknown_seat_and_too_many_refused(self):
        with self.assertRaises(services.BookingError):
            hold(self.trip, ["99"])
        with self.assertRaises(services.BookingError):
            hold(self.trip, ["1", "2", "3", "4", "5", "6", "7"])

    def test_expired_hold_can_be_taken_by_someone_else(self):
        first = hold(self.trip, ["1"])
        SeatClaim.objects.filter(booking=first).update(expires_at=timezone.now() - timedelta(minutes=1))
        second = hold(self.trip, ["1"])
        self.assertEqual(second.seats, ["1"])

    def test_sales_close_before_departure(self):
        trip = make_trip(hours_ahead=0)
        with self.assertRaisesMessage(services.BookingError, "closed"):
            hold(trip, ["1"])

    def test_nepal_arrival_is_shown_in_nepal_time(self):
        # 18:00 IST + 25h30m = 19:30 IST next day = 19:45 NPT
        self.trip.departs_at = datetime(2027, 1, 10, 18, 0, tzinfo=TZ["IN"])
        arrives = self.trip.time_at(stops(self.trip)[2])
        self.assertEqual((arrives.day, arrives.hour, arrives.minute), (11, 19, 45))
        self.assertEqual(arrives.tzinfo.key, "Asia/Kathmandu")


class PaymentTest(TestCase):
    def setUp(self):
        self.trip = make_trip()

    def test_payment_confirms_once_and_queues_one_ticket(self):
        b = hold(self.trip, ["1", "2"])
        payment = pay_online(b)
        services.record_payment(payment.rzp_order_id, "pay_1")  # webhook + browser + worker may all report it
        self.assertEqual(b.status, Booking.CONFIRMED)
        self.assertEqual(Outbox.objects.filter(booking=b, kind=Outbox.TICKET).count(), 1)
        self.assertEqual(SeatClaim.objects.filter(booking=b, status=SeatClaim.CONFIRMED).count(), 2)

    def test_late_payment_with_seat_still_free_is_confirmed(self):
        b = hold(self.trip, ["1"])
        Booking.objects.filter(pk=b.pk).update(hold_expires_at=timezone.now() - timedelta(minutes=1))
        services.expire_holds()
        pay_online(b)
        self.assertEqual(b.status, Booking.CONFIRMED)
        self.assertFalse(Refund.objects.exists())

    def test_late_payment_with_seat_gone_is_refunded(self):
        late = hold(self.trip, ["1"])
        Booking.objects.filter(pk=late.pk).update(hold_expires_at=timezone.now() - timedelta(minutes=1))
        services.expire_holds()
        winner = hold(self.trip, ["1"])
        pay_online(winner, "pay_w")
        payment = pay_online(late, "pay_late")
        self.assertEqual(late.status, Booking.EXPIRED)
        self.assertEqual(Refund.objects.get(payment=payment).amount, late.amount)
        self.assertEqual(winner.status, Booking.CONFIRMED)

    def test_cancellation_refunds_by_rule_and_frees_seat(self):
        CancellationRule.objects.create(hours_before=48, refund_percent=90)
        CancellationRule.objects.create(hours_before=24, refund_percent=75)
        b = hold(self.trip, ["1"])  # trip is 72h ahead
        pay_online(b)
        self.assertEqual(services.cancel_booking(b.pk), Decimal("2700.00"))
        self.assertEqual(services.taken_seats(self.trip), set())
        self.assertEqual(Refund.objects.get().status, Refund.PENDING)
        with self.assertRaises(services.BookingError):
            services.cancel_booking(b.pk)

    def test_no_refund_inside_last_rule(self):
        CancellationRule.objects.create(hours_before=12, refund_percent=50)
        self.assertEqual(services.refund_percent(timezone.now() + timedelta(hours=13)), 50)
        self.assertEqual(services.refund_percent(timezone.now() + timedelta(hours=11)), 0)

    @override_settings(RAZORPAY_KEY_ID="rzp_test_x", RAZORPAY_KEY_SECRET="s", RAZORPAY_WEBHOOK_SECRET="whsec")
    def test_webhook_needs_signature_and_acts_once(self):
        b = hold(self.trip, ["1"])
        Payment.objects.create(booking=b, method=Payment.RAZORPAY, amount=b.amount, rzp_order_id="order_X")
        body = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {"id": "pay_X", "order_id": "order_X"}}}})
        sig = hmac.new(b"whsec", body.encode(), hashlib.sha256).hexdigest()
        post = lambda s: self.client.post(  # noqa: E731
            "/webhooks/razorpay/", body, content_type="application/json", HTTP_X_RAZORPAY_SIGNATURE=s, HTTP_X_RAZORPAY_EVENT_ID="evt_1"
        )
        self.assertEqual(post("bad").status_code, 403)
        with mock.patch("bookings.gateway.captured_payment", return_value=None):
            post(sig)  # signed, but Razorpay says the order is unpaid: nothing is confirmed
        b.refresh_from_db()
        self.assertEqual(b.status, Booking.PENDING)
        GatewayEvent.objects.all().delete()
        with mock.patch("bookings.gateway.captured_payment", return_value="pay_X"):
            self.assertEqual(post(sig).status_code, 200)
            self.assertEqual(post(sig).content, b"duplicate")
        b.refresh_from_db()
        self.assertEqual(b.status, Booking.CONFIRMED)
        self.assertEqual(GatewayEvent.objects.count(), 1)
        self.assertEqual(Outbox.objects.count(), 1)


class OfflineSaleTest(TestCase):
    def setUp(self):
        self.trip = make_trip()
        user = get_user_model().objects.create_user("a1", password="x")
        self.agent = Agent.objects.create(user=user, name="A", commission_percent=5, credit_limit=5000)

    def test_agent_sale_debits_account_and_stops_at_credit_limit(self):
        b = hold(self.trip, ["1"], channel=Booking.AGENT, agent=self.agent)
        services.confirm_offline(b, Payment.CASH, self.agent.user)
        self.assertEqual(self.agent.balance(), Decimal("2850.00"))  # 3000 less 5%
        second = hold(self.trip, ["2"], channel=Booking.AGENT, agent=self.agent)
        with self.assertRaisesMessage(services.BookingError, "Credit limit"):
            services.confirm_offline(second, Payment.CASH, self.agent.user)
        second.refresh_from_db()
        self.assertEqual(second.status, Booking.PENDING)

    def test_quota_seat_is_free_only_to_its_agent(self):
        SeatClaim.objects.create(trip=self.trip, seat="1", blocked_for=self.agent, expires_at=timezone.now() + timedelta(days=1))
        self.assertEqual(services.taken_seats(self.trip), {"1"})
        self.assertEqual(services.taken_seats(self.trip, self.agent), set())
        with self.assertRaises(services.SeatUnavailable):
            hold(self.trip, ["1"])
        self.assertEqual(hold(self.trip, ["1"], channel=Booking.AGENT, agent=self.agent).seats, ["1"])


class SecurityTest(TestCase):
    def setUp(self):
        self.trip = make_trip()

    def test_agent_booking_cannot_be_paid_online_or_double_refunded(self):
        user = get_user_model().objects.create_user("a2", password="x")
        agent = Agent.objects.create(user=user, name="A", commission_percent=5, credit_limit=50000)
        b = hold(self.trip, ["1"], channel=Booking.AGENT, agent=agent)
        with self.assertRaises(services.BookingError):
            services.start_payment(b)
        self.assertRedirects(self.client.get(f"/b/{b.token}/pay/"), f"/b/{b.token}/")
        self.assertRedirects(self.client.get(f"/b/{b.token}/passengers/"), f"/b/{b.token}/")
        # Even if an online payment existed on an agent's booking, cancelling must not credit the agent.
        CancellationRule.objects.create(hours_before=1, refund_percent=100)
        pay_online(b)
        services.cancel_booking(b.pk)
        self.assertEqual(agent.balance(), 0)

    def test_login_code_attempt_limit_and_ascii_only_email(self):
        from unittest import mock

        self.client.post("/login/", {"email": "adm\u0131n@example.com"})  # dotless i
        self.assertEqual(mail.outbox, [])
        with mock.patch("accounts.views.secrets.randbelow", return_value=123456):
            self.client.post("/login/", {"email": "Asha@Example.com"})
        for _ in range(5):
            self.client.post("/login/verify/", {"code": "000000"})
        self.client.post("/login/verify/", {"code": "123456"})  # right code, but the attempts are used up
        self.assertNotIn("email", self.client.session)
        with mock.patch("accounts.views.secrets.randbelow", return_value=123456):
            self.client.post("/login/", {"email": "Asha@Example.com"})
        self.client.post("/login/verify/", {"code": "123456"})
        self.assertEqual(self.client.session["email"], "asha@example.com")

    def test_manifest_cells_cannot_be_formulas(self):
        from bookings.forms import PassengerForm
        from ops.views import _cell

        data = {"name": "Ravi Kumar", "age": 30, "gender": "M", "nationality": "IN", "id_type": "passport", "id_number": "=1+1"}
        self.assertIn("id_number", PassengerForm(data).errors)
        self.assertEqual(_cell("+919800000000"), "'+919800000000")
        self.assertEqual(_cell("Z1234567"), "Z1234567")


class HardeningTest(TestCase):
    """One check for each weakness found in the security review."""

    def setUp(self):
        self.trip = make_trip()

    def test_one_visitor_cannot_hold_a_whole_bus(self):
        hold(self.trip, ["1", "2", "3", "4", "5", "6"], ip="203.0.113.9")
        with self.assertRaisesMessage(services.BookingError, "unfinished"):
            hold(self.trip, ["7"], ip="203.0.113.9")
        self.assertEqual(hold(self.trip, ["7"], ip="203.0.113.10").seats, ["7"])  # someone else still can

    def test_agent_cannot_hold_a_whole_bus(self):
        user = get_user_model().objects.create_user("a3", password="x")
        agent = Agent.objects.create(user=user, name="A", credit_limit=99999)
        hold(self.trip, ["1", "2", "3", "4", "5", "6"], channel=Booking.AGENT, agent=agent)
        with self.assertRaises(services.BookingError):
            hold(self.trip, ["7"], channel=Booking.AGENT, agent=agent)

    def test_payment_for_cancelled_trip_is_refunded_not_ticketed(self):
        b = hold(self.trip, ["1"])
        Trip.objects.filter(pk=self.trip.pk).update(status=Trip.CANCELLED)
        payment = pay_online(b)
        self.assertEqual(b.status, Booking.EXPIRED)
        self.assertEqual(Refund.objects.get(payment=payment).amount, b.amount)

    def test_payment_after_departure_is_refunded_not_ticketed(self):
        b = hold(self.trip, ["1"])
        Trip.objects.filter(pk=self.trip.pk).update(departs_at=timezone.now() - timedelta(hours=1))
        pay_online(b)
        self.assertEqual(b.status, Booking.EXPIRED)
        self.assertEqual(Refund.objects.count(), 1)

    def test_ticket_link_alone_cannot_cancel(self):
        b = hold(self.trip, ["1"], email="owner@example.com")
        pay_online(b)
        self.assertRedirects(self.client.post(f"/b/{b.token}/cancel/"), "/login/")
        b.refresh_from_db()
        self.assertEqual(b.status, Booking.CONFIRMED)
        session = self.client.session
        session["email"] = "owner@example.com"
        session.save()
        self.client.post(f"/b/{b.token}/cancel/")
        b.refresh_from_db()
        self.assertEqual(b.status, Booking.CANCELLED)

    @override_settings(DEBUG=True)
    def test_five_wrong_passwords_lock_the_username(self):
        get_user_model().objects.create_user("clerk2", password="correct-horse-battery", is_staff=True)
        for _ in range(5):
            self.client.post("/ops/login/", {"username": "clerk2", "password": "wrong"})
        r = self.client.post("/ops/login/", {"username": "clerk2", "password": "correct-horse-battery"})
        self.assertContains(r, "Too many wrong passwords")
        self.assertFalse(self.client.login(username="clerk2", password="correct-horse-battery"))  # back office too

    def test_agents_need_the_authenticator_code_in_production(self):
        user = get_user_model().objects.create_user("a4", password="correct-horse-battery")
        Agent.objects.create(user=user, name="A")
        r = self.client.post("/ops/login/", {"username": "a4", "password": "correct-horse-battery"})  # DEBUG is off in tests
        self.assertEqual(r.status_code, 200)  # not logged in: no code given
        self.client.force_login(user)
        self.assertEqual(self.client.get("/ops/").status_code, 403)  # a password-only session is not enough

    def test_weak_passwords_are_refused(self):
        from django.contrib.auth.password_validation import validate_password
        from django.core.exceptions import ValidationError

        for weak in ("1", "password", "12345678"):
            with self.assertRaises(ValidationError):
                validate_password(weak)

    def test_zero_fare_cannot_be_sold_or_saved(self):
        from django.core.exceptions import ValidationError

        Trip.objects.filter(pk=self.trip.pk).update(fare_seater=0)
        self.trip.refresh_from_db()
        with self.assertRaisesMessage(services.BookingError, "not on sale"):
            hold(self.trip, ["1"])
        with self.assertRaises(ValidationError):
            self.trip.full_clean()

    def test_counter_double_click_takes_one_payment(self):
        user = get_user_model().objects.create_user("clerk3", password="x", is_staff=True)
        b = hold(self.trip, ["1"], channel=Booking.COUNTER, user=user)
        services.confirm_offline(b, Payment.CASH, user)
        with self.assertRaises(services.BookingError):
            services.confirm_offline(b, Payment.CASH, user)
        self.assertEqual(b.payments.count(), 1)

    def test_cash_refund_can_be_marked_paid_once(self):
        user = get_user_model().objects.create_user("clerk4", password="x", is_staff=True)
        CancellationRule.objects.create(hours_before=1, refund_percent=100)
        b = hold(self.trip, ["1"], channel=Booking.COUNTER, user=user)
        services.confirm_offline(b, Payment.CASH, user)
        services.cancel_booking(b.pk)
        refund = Refund.objects.get()
        self.assertEqual(refund.status, Refund.MANUAL)
        with override_settings(DEBUG=True):
            self.client.force_login(user)
            self.assertEqual(self.client.post(f"/ops/refund/{refund.pk}/paid/").status_code, 302)
            self.assertEqual(self.client.post(f"/ops/refund/{refund.pk}/paid/").status_code, 404)
        refund.refresh_from_db()
        self.assertEqual(refund.status, Refund.DONE)

    def test_visitor_address_must_be_a_real_address(self):
        from django.test import RequestFactory

        from bookings.views import client_ip

        with override_settings(CLIENT_IP_HEADER="HTTP_X_FORWARDED_FOR"):
            rf = RequestFactory()
            self.assertEqual(client_ip(rf.get("/", HTTP_X_FORWARDED_FOR="198.51.100.7, 10.0.0.1")), "198.51.100.7")
            self.assertEqual(client_ip(rf.get("/", HTTP_X_FORWARDED_FOR="not-an-address")), "127.0.0.1")

    def test_block_without_release_time_shows_as_taken(self):
        SeatClaim.objects.create(trip=self.trip, seat="1")
        self.assertEqual(services.taken_seats(self.trip), {"1"})

    def test_login_code_tries_are_capped_per_day(self):
        from accounts.models import LoginCode

        LoginCode.objects.create(email="busy@example.com", code_hash="x", attempts=15)
        self.assertContains(self.client.post("/login/", {"email": "busy@example.com"}), "Too many tries today")
        self.assertEqual(mail.outbox, [])

    def test_security_header_is_sent_and_pages_have_no_inline_scripts(self):
        r = self.client.get("/")
        self.assertIn("script-src 'self'", r["Content-Security-Policy"])
        self.assertNotRegex(r.content.decode(), r"<script(?![^>]*\bsrc=)(?![^>]*application/json)")


class OpsFlowTest(TestCase):
    @override_settings(DEBUG=True)
    def test_counter_sale_and_manifest(self):
        trip = make_trip()
        delhi, _l, ktm = stops(trip)
        User = get_user_model()
        User.objects.create_user("clerk", password="pw-for-test", is_staff=True)
        User.objects.create_user("nobody", password="pw-for-test")

        self.assertEqual(self.client.get("/ops/").status_code, 302)  # login needed
        self.client.login(username="nobody", password="pw-for-test")
        self.assertEqual(self.client.get("/ops/").status_code, 403)  # neither staff nor agent
        self.client.login(username="clerk", password="pw-for-test")
        self.assertContains(self.client.get(f"/ops/?date={trip.time_at(delhi).date()}"), "Sell")

        self.client.post(f"/ops/trip/{trip.pk}/sell/", {"seats": ["3"], "boarding": delhi.pk, "dropping": ktm.pk})
        b = Booking.objects.get()
        self.assertEqual(b.channel, Booking.COUNTER)
        form = {"p0-name": "Ravi Kumar", "p0-age": 40, "p0-gender": "M", "p0-nationality": "IN", "p0-id_type": "passport",
                "p0-id_number": "Z1234567", "phone": "+919800000000", "method": "upi"}
        self.assertRedirects(self.client.post(f"/ops/b/{b.token}/", form), f"/b/{b.token}/")
        b.refresh_from_db()
        self.assertEqual((b.status, b.payments.get().method), (Booking.CONFIRMED, Payment.UPI))

        self.assertContains(self.client.get(f"/ops/trip/{trip.pk}/manifest/"), "Z1234567")
        csv_text = self.client.get(f"/ops/trip/{trip.pk}/manifest/?format=csv").content.decode()
        self.assertIn("Ravi Kumar,40,Male,Indian,Passport,Z1234567", csv_text)
        self.assertContains(self.client.get("/ops/report/"), "Every payment matches")


class WebFlowTest(TestCase):
    """The whole customer journey through the real pages, with the development fake gateway."""

    @override_settings(DEBUG=True, RAZORPAY_KEY_ID="")
    def test_search_to_ticket_email(self):
        trip = make_trip()
        day = trip.time_at(stops(trip)[0]).date().isoformat()
        self.assertContains(self.client.get(f"/search/?from=Delhi&to=Kathmandu&date={day}"), "Select seats")
        self.assertEqual(self.client.get(f"/trip/{trip.pk}/?from=Delhi&to=Lucknow").status_code, 404)  # domestic

        delhi, _l, ktm = stops(trip)
        r = self.client.post(f"/trip/{trip.pk}/?from=Delhi&to=Kathmandu", {"seats": ["1"], "boarding": delhi.pk, "dropping": ktm.pk})
        b = Booking.objects.get()
        self.assertRedirects(r, f"/b/{b.token}/passengers/")
        self.assertEqual(self.client.get(f"/trip/{trip.pk}/taken/").json(), {"taken": ["1"]})

        form = {"p0-name": "Asha Rai", "p0-age": 30, "p0-gender": "F", "p0-nationality": "NP", "p0-id_type": "voter",
                "p0-id_number": "123", "email": "asha@example.com", "phone": "+977 9841234567"}
        self.assertContains(self.client.post(f"/b/{b.token}/passengers/", form), "not accepted at the border")
        form["p0-id_type"] = "citizenship"
        self.assertRedirects(self.client.post(f"/b/{b.token}/passengers/", form), f"/b/{b.token}/pay/", fetch_redirect_response=False)

        self.assertContains(self.client.get(f"/b/{b.token}/pay/"), "Simulate")
        order = b.payments.get().rzp_order_id
        self.client.post(f"/b/{b.token}/paid/", {"razorpay_order_id": order})
        self.assertContains(self.client.get(f"/b/{b.token}/"), "Booking confirmed")

        pdf = self.client.get(f"/b/{b.token}/ticket.pdf")
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertTrue(pdf.content.startswith(b"%PDF"))

        call_command("run_worker", once=True)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["asha@example.com"])
        self.assertEqual(mail.outbox[0].attachments[0][2], "application/pdf")
        self.assertIn("NPT", mail.outbox[0].body)

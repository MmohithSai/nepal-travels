import os
from datetime import time

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from accounts.models import Agent
from bookings.models import CancellationRule
from trips.models import Bus, Route, RouteStop, Schedule, SeatLayout, Stop, generate_trips

SEATER = "[seater] \n" + "\n".join(f"{r}A {r}B _ {r}C {r}D" for r in range(1, 11))
SLEEPER = (
    "[sleeper] Lower deck\n" + "\n".join(f"L{r}A _ L{r}B L{r}C" for r in range(1, 6))
    + "\n[sleeper] Upper deck\n" + "\n".join(f"U{r}A _ U{r}B U{r}C" for r in range(1, 6))
)

# (city, point, country, minutes from start, board?, drop?)  SAMPLE DATA: replace with your real route.
DELHI_KTM = [
    ("Delhi", "Majnu Ka Tilla", "IN", 0, True, False),
    ("Delhi", "Anand Vihar ISBT", "IN", 45, True, False),
    ("Lucknow", "Alambagh Bus Stand", "IN", 540, True, False),
    ("Gorakhpur", "Railway Station Road", "IN", 840, True, False),
    ("Sunauli", "Border (immigration halt)", "IN", 960, False, False),
    ("Butwal", "Traffic Chowk", "NP", 1065, False, True),
    ("Kathmandu", "Gongabu New Bus Park", "NP", 1545, False, True),
]


class Command(BaseCommand):
    help = "Load sample routes, buses and schedules (and dev logins when DEBUG=1). Safe to re-run."

    def handle(self, **_opts):
        if Route.objects.exists():
            self.stdout.write("Routes already exist; only topping up trips.")
        else:
            seater = SeatLayout.objects.create(name="2+2 seater, 40 seats", plan=SEATER)
            sleeper = SeatLayout.objects.create(name="1+2 sleeper, 30 berths", plan=SLEEPER)
            volvo = Bus.objects.create(name="Volvo AC Seater (2+2)", layout=seater, amenities="AC, Charging point, Water bottle, Reclining seats")
            berth = Bus.objects.create(name="AC Sleeper (1+2)", layout=sleeper, amenities="AC, Blanket, Charging point, Reading light")

            out = Route.objects.create(name="Delhi – Kathmandu")
            back = Route.objects.create(name="Kathmandu – Delhi")
            total = DELHI_KTM[-1][3]
            for i, (city, point, country, minutes, board, drop) in enumerate(DELHI_KTM):
                stop = Stop.objects.create(city=city, name=point, country=country)
                RouteStop.objects.create(route=out, stop=stop, order=i, offset_minutes=minutes, can_board=board, can_drop=drop)
                # The return route is the same road reversed: board in Nepal, drop in India.
                RouteStop.objects.create(
                    route=back, stop=stop, order=len(DELHI_KTM) - i, offset_minutes=total - minutes,
                    can_board=country == "NP", can_drop=country == "IN" and city != "Sunauli",
                )
            Schedule.objects.create(route=out, bus=volvo, departure_time=time(18, 0), fare_seater=3000)
            Schedule.objects.create(route=out, bus=berth, departure_time=time(20, 30), fare_seater=3200, fare_sleeper=3800)
            Schedule.objects.create(route=back, bus=volvo, departure_time=time(10, 0), fare_seater=3000)
            Schedule.objects.create(route=back, bus=berth, departure_time=time(16, 0), fare_seater=3200, fare_sleeper=3800)
            for hours, percent in [(48, 90), (24, 75), (12, 50)]:
                CancellationRule.objects.create(hours_before=hours, refund_percent=percent)

        self.stdout.write(f"{generate_trips()} trips created.")

        if settings.DEBUG:
            User = get_user_model()
            password = os.environ.get("DEV_PASSWORD")
            if password and not User.objects.filter(username="admin").exists():
                User.objects.create_superuser("admin", "admin@example.com", password)
                User.objects.create_user("counter1", password=password, is_staff=True)
                agent = User.objects.create_user("agent1", password=password)
                Agent.objects.create(user=agent, name="Kathmandu Agent (sample)", commission_percent=5, credit_limit=50000)
                self.stdout.write("Dev logins admin / counter1 / agent1 created (password: DEV_PASSWORD in .env).")

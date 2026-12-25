from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

COUNTRIES = [("IN", _("India")), ("NP", _("Nepal"))]
TZ = {"IN": ZoneInfo("Asia/Kolkata"), "NP": ZoneInfo("Asia/Kathmandu")}
TZ_LABEL = {"IN": "IST", "NP": "NPT"}
SEAT_KINDS = ("seater", "sleeper")


class Stop(models.Model):
    city = models.CharField(max_length=60, db_index=True)
    name = models.CharField(max_length=120, help_text="Boarding point, e.g. Majnu Ka Tilla")
    country = models.CharField(max_length=2, choices=COUNTRIES)
    address = models.CharField(max_length=200, blank=True)
    map_url = models.URLField(blank=True)

    class Meta:
        ordering = ["city", "name"]

    def __str__(self):
        return f"{self.city} – {self.name}"

    @property
    def tz(self):
        return TZ[self.country]

    @property
    def tz_label(self):
        return TZ_LABEL[self.country]


class Route(models.Model):
    name = models.CharField(max_length=120, help_text="e.g. Delhi – Kathmandu")

    def __str__(self):
        return self.name


class RouteStop(models.Model):
    route = models.ForeignKey(Route, on_delete=models.CASCADE, related_name="stops")
    stop = models.ForeignKey(Stop, on_delete=models.PROTECT)
    order = models.PositiveSmallIntegerField()
    offset_minutes = models.PositiveIntegerField(default=0, help_text="Minutes after the bus leaves its first stop")
    can_board = models.BooleanField(default=True)
    can_drop = models.BooleanField(default=True)

    class Meta:
        ordering = ["order"]
        constraints = [models.UniqueConstraint(fields=["route", "order"], name="route_stop_order")]

    def __str__(self):
        return f"{self.route}: {self.stop}"


class SeatLayout(models.Model):
    name = models.CharField(max_length=80)
    plan = models.TextField(
        help_text=(
            "One line per row, front of the bus first. Seat numbers separated by spaces; "
            "use _ for the aisle or a gap. Start each deck with a line like "
            "[seater] Lower deck or [sleeper] Upper deck."
        )
    )

    def __str__(self):
        return self.name

    def decks(self):
        """[{'kind': 'seater', 'name': 'Lower deck', 'rows': [['1', '2', None, '3'], ...]}]"""
        decks = []
        for line in self.plan.splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("["):
                kind, _sep, name = line[1:].partition("]")
                decks.append({"kind": kind.strip().lower(), "name": name.strip(), "rows": []})
            else:
                if not decks:
                    decks.append({"kind": "seater", "name": "", "rows": []})
                decks[-1]["rows"].append([None if c == "_" else c for c in line.split()])
        return decks

    def seats(self):
        """{'1': 'seater', 'U1': 'sleeper'}"""
        return {c: d["kind"] for d in self.decks() for row in d["rows"] for c in row if c}

    def clean(self):
        labels = [c for d in self.decks() for row in d["rows"] for c in row if c]
        if not labels:
            raise ValidationError({"plan": "The layout has no seats."})
        if len(labels) != len(set(labels)):
            raise ValidationError({"plan": "A seat number is used twice."})
        if any(d["kind"] not in SEAT_KINDS for d in self.decks()):
            raise ValidationError({"plan": "Deck type must be [seater] or [sleeper]."})


class Bus(models.Model):
    name = models.CharField(max_length=80, help_text="Shown to customers, e.g. Volvo AC Seater (2+2)")
    registration = models.CharField(max_length=20, blank=True)
    layout = models.ForeignKey(SeatLayout, on_delete=models.PROTECT)
    amenities = models.CharField(max_length=200, blank=True, help_text="Comma separated, e.g. AC, Charging point, Blanket")

    class Meta:
        verbose_name_plural = "buses"

    def __str__(self):
        return f"{self.name} {self.registration}".strip()

    def amenity_list(self):
        return [a.strip() for a in self.amenities.split(",") if a.strip()]


def check_fares(obj):
    """A fare left at zero would sell free seats. Each seat type on the bus needs a price."""
    kinds = set(obj.bus.layout.seats().values()) if obj.bus_id else set()
    for kind in sorted(kinds):
        if (getattr(obj, f"fare_{kind}") or 0) <= 0:
            raise ValidationError({f"fare_{kind}": f"This bus has {kind} places. Enter their fare."})


class Schedule(models.Model):
    """A repeating departure. The worker turns schedules into trips for the next 60 days."""

    route = models.ForeignKey(Route, on_delete=models.CASCADE)
    bus = models.ForeignKey(Bus, on_delete=models.PROTECT)
    departure_time = models.TimeField(help_text="Local time at the first stop")
    days = models.CharField(max_length=7, default="0123456", help_text="Days it runs: 0=Monday … 6=Sunday, e.g. 0246")
    fare_seater = models.DecimalField(max_digits=8, decimal_places=2)
    fare_sleeper = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.route} {self.departure_time:%H:%M}"

    def clean(self):
        check_fares(self)


class Trip(models.Model):
    SCHEDULED, CANCELLED = "scheduled", "cancelled"

    schedule = models.ForeignKey(Schedule, null=True, blank=True, on_delete=models.SET_NULL)
    route = models.ForeignKey(Route, on_delete=models.PROTECT)
    bus = models.ForeignKey(Bus, on_delete=models.PROTECT)
    departs_at = models.DateTimeField(db_index=True, help_text="Departure from the first stop")
    # ponytail: one fare per seat type for the whole trip, whatever the boarding point.
    # Add a per-stop-pair fare table if fares differ by boarding city.
    fare_seater = models.DecimalField(max_digits=8, decimal_places=2)
    fare_sleeper = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    status = models.CharField(max_length=10, default=SCHEDULED, choices=[(SCHEDULED, "Scheduled"), (CANCELLED, "Cancelled")])

    class Meta:
        ordering = ["departs_at"]
        constraints = [models.UniqueConstraint(fields=["route", "bus", "departs_at"], name="trip_once")]

    def __str__(self):
        first = self.route.stops.first()
        when = self.time_at(first) if first else self.departs_at
        return f"{self.route} {when:%d %b %Y %H:%M}"

    def clean(self):
        check_fares(self)

    def time_at(self, route_stop):
        """Local time the bus is at this stop (aware, in the stop's own time zone)."""
        return (self.departs_at + timedelta(minutes=route_stop.offset_minutes)).astimezone(route_stop.stop.tz)

    def fare_for(self, kind):
        return self.fare_sleeper if kind == "sleeper" else self.fare_seater


def generate_trips(days=None):
    """Create trips from active schedules. Safe to run repeatedly."""
    days = days or settings.SALES_WINDOW_DAYS
    made = 0
    for s in Schedule.objects.filter(active=True).select_related("route", "bus"):
        first = s.route.stops.select_related("stop").first()
        if not first:
            continue
        tz = first.stop.tz
        today = timezone.now().astimezone(tz).date()
        for n in range(days + 1):
            day = today + timedelta(days=n)
            if str(day.weekday()) not in s.days:
                continue
            _trip, created = Trip.objects.get_or_create(
                route=s.route,
                bus=s.bus,
                departs_at=datetime.combine(day, s.departure_time, tzinfo=tz),
                defaults={"schedule": s, "fare_seater": s.fare_seater, "fare_sleeper": s.fare_sleeper},
            )
            made += created
    return made

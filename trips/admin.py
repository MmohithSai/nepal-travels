from django.contrib import admin, messages

from .models import Bus, Route, RouteStop, Schedule, SeatLayout, Stop, Trip, generate_trips


@admin.register(Stop)
class StopAdmin(admin.ModelAdmin):
    list_display = ["city", "name", "country"]
    list_filter = ["country"]
    search_fields = ["city", "name"]


class RouteStopInline(admin.TabularInline):
    model = RouteStop
    extra = 1


@admin.register(Route)
class RouteAdmin(admin.ModelAdmin):
    inlines = [RouteStopInline]


admin.site.register(SeatLayout)
admin.site.register(Bus)


@admin.register(Schedule)
class ScheduleAdmin(admin.ModelAdmin):
    list_display = ["route", "departure_time", "bus", "days", "fare_seater", "fare_sleeper", "active"]
    actions = ["make_trips"]

    @admin.action(description="Create trips for the next 60 days now", permissions=["change"])
    def make_trips(self, request, queryset):
        messages.success(request, f"{generate_trips()} trips created.")


@admin.register(Trip)
class TripAdmin(admin.ModelAdmin):
    list_display = ["__str__", "bus", "fare_seater", "fare_sleeper", "status"]
    list_filter = ["status", "route"]
    date_hierarchy = "departs_at"
    actions = ["cancel_and_refund"]

    @admin.action(description="Cancel trip and refund every booking in full", permissions=["change"])
    def cancel_and_refund(self, request, queryset):
        from bookings.models import Booking
        from bookings.services import cancel_booking

        if queryset.count() != 1:  # one at a time: a mis-click must not refund a whole week
            messages.error(request, "Select exactly one trip to cancel.")
            return
        n = 0
        for trip in queryset:
            trip.status = Trip.CANCELLED
            trip.save(update_fields=["status"])
            for b in Booking.objects.filter(trip=trip, status=Booking.CONFIRMED):
                cancel_booking(b.pk, full_refund=True)
                n += 1
        messages.success(request, f"Trips cancelled; {n} bookings refunded in full.")

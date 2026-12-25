from django.contrib import admin, messages

from .models import Booking, CancellationRule, GatewayEvent, Outbox, Passenger, Payment, Refund, SeatClaim


class PassengerInline(admin.TabularInline):
    model = Passenger
    extra = 0


class PaymentInline(admin.TabularInline):
    model = Payment
    extra = 0
    can_delete = False
    readonly_fields = ["method", "amount", "status", "rzp_order_id", "rzp_payment_id", "paid_at"]


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    """Bookings are changed by the site, not here. To cancel one, open its page on the website."""

    list_display = ["ref", "trip", "status", "channel", "amount", "email", "phone", "created_at"]
    list_filter = ["status", "channel"]
    search_fields = ["ref", "email", "phone", "passengers__name"]
    date_hierarchy = "created_at"
    inlines = [PassengerInline, PaymentInline]
    readonly_fields = [f.name for f in Booking._meta.fields if f.name not in ("email", "phone")]
    actions = ["cancel_full_refund"]

    @admin.action(description="Cancel with a FULL refund (our fault, or test bookings)", permissions=["change"])
    def cancel_full_refund(self, request, queryset):
        from .services import cancel_booking

        done = 0
        for b in queryset.filter(status=Booking.CONFIRMED):
            cancel_booking(b.pk, full_refund=True)
            done += 1
        messages.success(request, f"{done} bookings cancelled and refunded in full.")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SeatClaim)
class SeatClaimAdmin(admin.ModelAdmin):
    """Add a claim with no booking to block a seat, or to give an agent a quota until a release time."""

    list_display = ["trip", "seat", "status", "booking", "blocked_for", "expires_at"]
    list_filter = ["status", "blocked_for"]
    raw_id_fields = ["trip", "booking"]


@admin.register(Refund)
class RefundAdmin(admin.ModelAdmin):
    list_display = ["created_at", "payment", "amount", "status", "reason", "rzp_refund_id"]
    list_filter = ["status"]


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ["created_at", "booking", "method", "amount", "status", "rzp_payment_id"]
    list_filter = ["method", "status"]
    search_fields = ["rzp_order_id", "rzp_payment_id", "booking__ref"]

    def has_change_permission(self, request, obj=None):
        return False


admin.site.register(CancellationRule)
admin.site.register(GatewayEvent)
admin.site.register(Outbox)

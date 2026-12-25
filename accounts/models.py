from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Sum


class LoginCode(models.Model):
    """One-time code emailed to a customer. Customers have no password and no user row:
    a verified email in the session is the login, and bookings are matched by that email."""

    email = models.EmailField(db_index=True)
    code_hash = models.CharField(max_length=64)
    ip = models.GenericIPAddressField(null=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    used = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)


class Agent(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20, blank=True)
    commission_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    credit_limit = models.DecimalField(max_digits=10, decimal_places=2, default=0, help_text="Most the agent may owe you, in INR")

    def __str__(self):
        return self.name

    def balance(self):
        """INR the agent owes the company."""
        return self.ledger.aggregate(s=Sum("amount"))["s"] or Decimal("0")


class AgentLedger(models.Model):
    """Positive = agent owes more (a sale). Negative = owes less (settlement paid, or a cancellation)."""

    agent = models.ForeignKey(Agent, on_delete=models.PROTECT, related_name="ledger")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    booking = models.ForeignKey("bookings.Booking", null=True, blank=True, on_delete=models.PROTECT)
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

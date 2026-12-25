from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.db import models
from django.db.models import Sum
from django.dispatch import receiver
from django.utils import timezone

LOCK_AFTER, LOCK_MINUTES = 5, 15


class LoginFailure(models.Model):
    """A wrong password for a staff or agent username."""

    username = models.CharField(max_length=150, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)


def login_locked(username):
    since = timezone.now() - timedelta(minutes=LOCK_MINUTES)
    return bool(username) and LoginFailure.objects.filter(username=username, created_at__gt=since).count() >= LOCK_AFTER


@receiver(user_login_failed)
def _note_failure(sender, credentials, **kwargs):
    username = (credentials.get("username") or "")[:150]
    if username and not login_locked(username):  # tries during a lock do not extend it
        LoginFailure.objects.create(username=username)


@receiver(user_logged_in)
def _clear_failures(sender, user, **kwargs):
    LoginFailure.objects.filter(username=user.get_username()).delete()


class ThrottledBackend(ModelBackend):
    """Password login that stops answering for 15 minutes after 5 wrong tries on a username.
    ponytail: per username, so someone can lock a known username out on purpose. If that
    happens, add per-address counting or a login CAPTCHA."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        if login_locked(username):
            return None
        return super().authenticate(request, username=username, password=password, **kwargs)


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

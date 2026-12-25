import secrets
from datetime import timedelta

from django import forms
from django.contrib import messages
from django.core.mail import send_mail
from django.conf import settings
from django.shortcuts import redirect, render
from django.utils import timezone
from django.db.models import F, Sum
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from bookings.forms import canonical_email
from bookings.models import Booking
from bookings.views import client_ip

from .models import LoginCode

CODE_MINUTES, MAX_ATTEMPTS, CODES_PER_EMAIL_HOUR, CODES_PER_IP_HOUR, TRIES_PER_EMAIL_DAY = 10, 5, 5, 20, 15


def _tries_today(email):
    day = LoginCode.objects.filter(email=email, created_at__gt=timezone.now() - timedelta(days=1))
    return day.aggregate(n=Sum("attempts"))["n"] or 0


def _hash(email, code):
    return salted_hmac("login-code", f"{email}:{code}").hexdigest()


class EmailForm(forms.Form):
    email = forms.EmailField()

    def clean_email(self):
        return canonical_email(self.cleaned_data["email"])


def login(request):
    """Step 1: ask for an email and send a 6-digit code."""
    form = EmailForm(request.POST or None)
    if form.is_valid():
        email, ip = form.cleaned_data["email"], client_ip(request)
        recent = LoginCode.objects.filter(created_at__gt=timezone.now() - timedelta(hours=1))
        if _tries_today(email) >= TRIES_PER_EMAIL_DAY:
            messages.error(request, _("Too many tries today. Please try again tomorrow."))
        elif recent.filter(email=email).count() >= CODES_PER_EMAIL_HOUR or recent.filter(ip=ip).count() >= CODES_PER_IP_HOUR:
            messages.error(request, _("Too many codes requested. Please try again in an hour."))
        else:
            code = f"{secrets.randbelow(10**6):06d}"
            LoginCode.objects.create(email=email, code_hash=_hash(email, code), ip=ip)
            send_mail(
                _("%(code)s is your %(site)s login code") % {"code": code, "site": settings.SITE_NAME},
                _("Your login code is %(code)s. It works for %(min)s minutes. If you did not ask for it, ignore this email.")
                % {"code": code, "min": CODE_MINUTES},
                None,
                [email],
            )
            request.session["login_email"] = email
            return redirect("verify")
    return render(request, "login.html", {"form": form})


def verify(request):
    """Step 2: check the code."""
    email = request.session.get("login_email")
    if not email:
        return redirect("login")
    if request.method == "POST":
        row = LoginCode.objects.filter(
            email=email, used=False, created_at__gt=timezone.now() - timedelta(minutes=CODE_MINUTES)
        ).order_by("-created_at").first()
        spent = row and _tries_today(email) < TRIES_PER_EMAIL_DAY and LoginCode.objects.filter(pk=row.pk, used=False, attempts__lt=MAX_ATTEMPTS).update(
            attempts=F("attempts") + 1
        )
        if not spent:
            messages.error(request, _("That code has expired. Please request a new one."))
            return redirect("login")
        right = constant_time_compare(row.code_hash, _hash(email, request.POST.get("code", "").strip()))
        if right and LoginCode.objects.filter(pk=row.pk, used=False).update(used=True):
            request.session.cycle_key()
            request.session["email"] = email
            del request.session["login_email"]
            return redirect("my_bookings")
        messages.error(request, _("That code is not right. Please check and try again."))
    return render(request, "verify.html", {"email": email})


def my_bookings(request):
    email = request.session.get("email")
    if not email:
        return redirect("login")
    bookings = (
        Booking.objects.filter(email=email)  # exact: both sides are stored in canonical form
        .exclude(status=Booking.EXPIRED)
        .select_related("trip", "boarding__stop", "dropping__stop")
        .prefetch_related("claims")
    )
    return render(request, "my_bookings.html", {"bookings": bookings})


@require_POST
def logout(request):
    request.session.flush()
    return redirect("home")

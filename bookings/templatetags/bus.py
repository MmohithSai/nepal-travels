from django import template
from django.conf import settings
from django.utils import dateformat

register = template.Library()
TZ_LABELS = {"Asia/Kolkata": "IST", "Asia/Kathmandu": "NPT"}


@register.filter
def stoptime(dt, fmt="D j M, H:i"):
    """Format a time in the stop's own zone, with IST or NPT. (Django's |date would convert to one zone.)"""
    label = TZ_LABELS.get(getattr(dt.tzinfo, "key", ""), "")
    return f"{dateformat.format(dt, fmt)} {label}".strip()


@register.filter
def stopfmt(dt, fmt="D j M"):
    """Same, without the zone label."""
    return dateformat.format(dt, fmt)


@register.filter
def duration(minutes):
    return f"{minutes // 60}h {minutes % 60:02d}m"


@register.filter
def inr(amount):
    return f"₹{amount:,.0f}"


@register.filter
def npr(amount):
    return f"NPR {amount * settings.NPR_PER_INR:,.0f}"

from django.conf import settings
from django.contrib import admin
from django.urls import include, path

if not settings.DEBUG:
    # Admin logins need an authenticator-app code in production.
    from django_otp.admin import OTPAdminSite

    admin.site.__class__ = OTPAdminSite

admin.site.site_header = f"{settings.SITE_NAME} back office"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("i18n/", include("django.conf.urls.i18n")),
    path("ops/", include("ops.urls")),
    path("", include("accounts.urls")),
    path("", include("bookings.urls")),
]

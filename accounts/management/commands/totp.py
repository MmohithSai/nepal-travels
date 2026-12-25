from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django_otp.plugins.otp_totp.models import TOTPDevice


class Command(BaseCommand):
    help = "Set up authenticator-app login for a staff user. Prints the key to add to the app."

    def add_arguments(self, parser):
        parser.add_argument("username")

    def handle(self, username, **_opts):
        user = get_user_model().objects.filter(username=username).first()
        if not user:
            raise CommandError(f"No user called {username}")
        TOTPDevice.objects.filter(user=user).delete()
        device = TOTPDevice.objects.create(user=user, name="authenticator")
        self.stdout.write("Add this to Google Authenticator / Authy (keep it secret):\n" + device.config_url)

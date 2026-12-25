import logging
import time
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import close_old_connections, transaction
from django.utils import timezone

from bookings import services, tickets
from bookings.models import Outbox
from trips.models import generate_trips

log = logging.getLogger("worker")


def send_outbox():
    with transaction.atomic():
        for o in Outbox.objects.select_for_update(skip_locked=True).filter(sent_at__isnull=True, attempts__lt=5)[:20]:
            try:
                tickets.send(o)
                o.sent_at = timezone.now()
            except Exception:
                log.exception("Email %s failed", o.pk)
                o.attempts += 1
            o.save(update_fields=["sent_at", "attempts"])


class Command(BaseCommand):
    help = "Background jobs: emails, hold expiry, payment checks, refunds, trip generation."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Run every job once and exit")

    def handle(self, once=False, **_opts):
        # (job, seconds between runs)
        jobs = [
            (send_outbox, 5),
            (services.expire_holds, 30),
            (lambda: services.reconcile_payments(newer_than=timedelta(minutes=30)), 60),
            (services.process_refunds, 60),
            (lambda: services.reconcile_payments(newer_than=timedelta(days=3), older_than=timedelta(minutes=30)), 3600),
            (generate_trips, 3600),
        ]
        due = [0.0] * len(jobs)
        log.info("Worker started")
        while True:
            if not once:
                close_old_connections()  # survive a database restart
            for i, (job, every) in enumerate(jobs):
                if once or time.monotonic() >= due[i]:
                    try:
                        job()
                    except Exception:
                        log.exception("Job failed")
                    due[i] = time.monotonic() + every
            if once:
                return
            time.sleep(2)

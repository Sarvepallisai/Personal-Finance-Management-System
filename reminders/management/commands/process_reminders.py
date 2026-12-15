import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from reminders import services


class Command(BaseCommand):
    help = "Create due reminders for all users. Use --loop SECONDS to keep running as a simple local scheduler."

    def add_arguments(self, parser):
        parser.add_argument("--loop", type=int, default=0, help="Repeat every N seconds (minimum 30). 0 = run once.")

    def handle(self, *args, **options):
        interval = options["loop"]
        while True:
            total = services.process_all(source="COMMAND")
            stamp = timezone.localtime().strftime("%Y-%m-%d %H:%M:%S")
            self.stdout.write(f"{stamp}  new reminders: {total}")
            if interval <= 0:
                break
            try:
                time.sleep(max(interval, 30))
            except KeyboardInterrupt:
                self.stdout.write("Stopped.")
                break

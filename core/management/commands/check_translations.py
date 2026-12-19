from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.i18n_tools import problems


class Command(BaseCommand):
    help = "List strings missing from the Telugu and Hindi catalogs (no gettext tools needed)."

    def handle(self, *args, **options):
        found = problems(settings.BASE_DIR)
        for line in found:
            self.stderr.write(line)
        if found:
            raise CommandError(f"{len(found)} translation problem(s).")
        self.stdout.write(self.style.SUCCESS("Telugu and Hindi catalogs are complete."))

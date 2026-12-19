from django.conf import settings
from django.core.management.base import BaseCommand

from core.i18n_tools import compile_po


class Command(BaseCommand):
    help = "Build django.mo files from django.po (no gettext tools needed)."

    def handle(self, *args, **options):
        for lang in ("te", "hi"):
            folder = settings.BASE_DIR / "locale" / lang / "LC_MESSAGES"
            count = compile_po(folder / "django.po", folder / "django.mo")
            self.stdout.write(f"{lang}: {count} messages compiled")

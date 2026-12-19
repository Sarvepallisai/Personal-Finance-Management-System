from django.core.management.base import BaseCommand, CommandError

from payments.integrity import find_problems


class Command(BaseCommand):
    help = "Report inconsistencies in payments, confirmations and notifications (read-only)."

    def handle(self, *args, **options):
        problems = find_problems()
        if not problems:
            self.stdout.write(self.style.SUCCESS("No problems found."))
            return
        for line in problems:
            self.stderr.write(line)
        raise CommandError(f"{len(problems)} problem(s) found.")

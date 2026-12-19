import secrets

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from accounts.data import purge_payment_data
from accounts.identifiers import parse_identifier
from accounts.models import Profile
from payments.demo import load_sample_data

DEMO_EMAIL = "demo@pfms.local"


class Command(BaseCommand):
    help = "Add (or remove) sample payments for one account. Local demonstration only."

    def add_arguments(self, parser):
        parser.add_argument("--user", help="Email or mobile number of an existing account")
        parser.add_argument("--create-demo-user", action="store_true", help=f"Create {DEMO_EMAIL} with a random password")
        parser.add_argument("--remove", action="store_true", help="Remove the sample data instead")

    def handle(self, *args, **options):
        User = get_user_model()
        if options["create_demo_user"]:
            profile = Profile.objects.filter(email_normalized=DEMO_EMAIL).select_related("user").first()
            if profile:
                user = profile.user
            else:
                password = secrets.token_urlsafe(12)
                user = User.objects.create_user(username=secrets.token_hex(16), password=password,
                                                first_name="Demo", email=DEMO_EMAIL)
                Profile.objects.create(user=user, email_normalized=DEMO_EMAIL)
                self.stdout.write(f"Created {DEMO_EMAIL}  password: {password}  (shown once)")
        elif options["user"]:
            try:
                kind, value = parse_identifier(options["user"])
            except ValidationError:
                raise CommandError("Enter a valid email or mobile number.")
            lookup = {"email_normalized": value} if kind == "email" else {"mobile": value}
            profile = Profile.objects.filter(**lookup).select_related("user").first()
            if not profile:
                raise CommandError("No account matches that email or mobile number.")
            user = profile.user
        else:
            raise CommandError("Use --user or --create-demo-user.")
        if options["remove"]:
            self.stdout.write(f"Removed {purge_payment_data(user, only_sample=True)} sample payment(s).")
            return
        added = load_sample_data(user)
        self.stdout.write(f"Added {added} sample payment(s)." if added else "Sample data is already present.")

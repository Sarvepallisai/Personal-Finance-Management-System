from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.core.exceptions import ValidationError

from .identifiers import parse_identifier
from .models import Profile


class IdentifierBackend(ModelBackend):
    # Sign in with a normalized email or mobile number.
    def authenticate(self, request, username=None, password=None, **kwargs):
        if username is None or password is None:
            return None
        try:
            kind, value = parse_identifier(username)
        except ValidationError:
            get_user_model()().set_password(password)  # keep timing similar
            return None
        lookup = {"email_normalized": value} if kind == "email" else {"mobile": value}
        profile = Profile.objects.select_related("user").filter(**lookup).first()
        if profile is None:
            get_user_model()().set_password(password)
            return None
        user = profile.user
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None

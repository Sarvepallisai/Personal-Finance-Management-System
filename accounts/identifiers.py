import re

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils.translation import gettext_lazy as _

_MOBILE_RE = re.compile(r"^[6-9][0-9]{9}$")


def normalize_email(value):
    value = (value or "").strip().lower()
    if not value:
        return None
    validate_email(value)
    return value


def normalize_mobile(value):
    raw = (value or "").strip()
    if not raw:
        return None
    cleaned = re.sub(r"[\s\-().]", "", raw)
    if cleaned.startswith("+"):
        if not cleaned.startswith("+91"):
            raise ValidationError(_("Only Indian mobile numbers (+91) are supported."), code="invalid_mobile")
        digits = cleaned[3:]
    else:
        digits = cleaned
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        elif len(digits) == 11 and digits.startswith("0"):
            digits = digits[1:]
    if not _MOBILE_RE.match(digits):
        raise ValidationError(_("Enter a valid 10-digit Indian mobile number."), code="invalid_mobile")
    return "+91" + digits


def parse_identifier(value):
    # Returns ("email", value) or ("mobile", value). Raises ValidationError.
    value = (value or "").strip()
    if not value:
        raise ValidationError(_("This field is required."), code="required")
    if "@" in value:
        return "email", normalize_email(value)
    return "mobile", normalize_mobile(value)

from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from accounts.models import Profile
from payments.forms import PFFormMixin

from .models import ReminderSetting


def initial_from(setting):
    if setting is None:
        return {"days_before": "7, 3, 1", "remind_on_due_day": True, "overdue_first_day": 1,
                "overdue_repeat_days": 3, "in_app": True, "email": False, "sms": False}
    return {
        "days_before": ", ".join(str(d) for d in setting.days_before),
        "remind_on_due_day": setting.remind_on_due_day, "overdue_first_day": setting.overdue_first_day,
        "overdue_repeat_days": setting.overdue_repeat_days, "in_app": setting.in_app,
        "email": setting.email, "sms": setting.sms,
    }


class RulesForm(PFFormMixin, forms.Form):
    days_before = forms.CharField(
        label=_("Days before payment"), required=False,
        help_text=_("Example: 7, 3, 1 sends reminders seven, three and one day before payment. Leave blank for none."),
    )
    remind_on_due_day = forms.BooleanField(label=_("Remind me on the due date"), required=False)
    overdue_first_day = forms.IntegerField(label=_("First reminder after the due date (days)"), min_value=1, max_value=30)
    overdue_repeat_days = forms.IntegerField(label=_("Then repeat every (days)"), min_value=1, max_value=30)
    in_app = forms.BooleanField(label=_("In the app"), required=False)
    email = forms.BooleanField(label=_("Email (saved as a file in demo mode)"), required=False)
    sms = forms.BooleanField(label=_("SMS (simulated in demo mode)"), required=False)

    def __init__(self, *args, email_ok=True, mobile_ok=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.email_ok, self.mobile_ok = email_ok, mobile_ok
        for name in ("remind_on_due_day", "in_app", "email", "sms"):
            self.fields[name].widget.attrs["class"] = "form-check-input"

    def clean_days_before(self):
        raw = (self.cleaned_data.get("days_before") or "").replace("،", ",")
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        try:
            numbers = [int(p) for p in parts]
        except ValueError:
            raise ValidationError(_("Enter whole numbers separated by commas."))
        if any(n < 1 or n > 30 for n in numbers):
            raise ValidationError(_("Each number must be between 1 and 30."))
        unique = sorted(set(numbers), reverse=True)
        if len(unique) > 6:
            raise ValidationError(_("Use at most 6 reminder days."))
        return unique

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("email") and not self.email_ok:
            self.add_error("email", _("Add an email address to your account first."))
        if cleaned.get("sms") and not self.mobile_ok:
            self.add_error("sms", _("Add a mobile number to your account first."))
        return cleaned


@transaction.atomic
def save_rules(user, commitment, data):
    setting, _created = ReminderSetting.objects.update_or_create(
        user=user, commitment=commitment,
        defaults={
            "days_before": data["days_before"], "remind_on_due_day": data["remind_on_due_day"],
            "overdue_first_day": data["overdue_first_day"], "overdue_repeat_days": data["overdue_repeat_days"],
            "in_app": data["in_app"], "email": data["email"], "sms": data["sms"],
        },
    )
    return setting


class ProfileForm(PFFormMixin, forms.Form):
    full_name = forms.CharField(label=_("Full name"), max_length=100)
    language = forms.ChoiceField(label=_("Language"), choices=Profile.LANGUAGE_CHOICES)

    def clean_full_name(self):
        name = " ".join(self.cleaned_data["full_name"].split())
        if len(name) < 2:
            raise ValidationError(_("Please enter your full name."))
        return name

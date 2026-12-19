import re
from decimal import Decimal

from django import forms
from django.utils.translation import gettext_lazy as _

from .models import Commitment


class PFFormMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, forms.HiddenInput):
                continue
            base = "form-select pf-input" if isinstance(widget, forms.Select) else "form-control pf-input"
            widget.attrs["class"] = (widget.attrs.get("class", "") + " " + base).strip()

    def full_clean(self):
        super().full_clean()
        for name in self.errors:
            if name in self.fields:
                widget = self.fields[name].widget
                widget.attrs["class"] = (widget.attrs.get("class", "") + " is-invalid").strip()


DATE_WIDGET = forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})


class CommitmentForm(PFFormMixin, forms.ModelForm):
    class Meta:
        model = Commitment
        fields = [
            "title", "category", "frequency", "amount_type", "amount", "start_date", "due_day",
            "installment_count", "end_date", "payment_method_nickname", "debit_time", "notes",
        ]
        labels = {
            "title": _("Payment name"),
            "category": _("Type"),
            "frequency": _("How often"),
            "amount_type": _("Amount type"),
            "amount": _("Amount (₹)"),
            "start_date": _("First payment date"),
            "due_day": _("Due day of the month"),
            "installment_count": _("Number of payments"),
            "end_date": _("Last payment date"),
            "payment_method_nickname": _("Payment method nickname"),
            "debit_time": _("Debit time"),
            "notes": _("Notes"),
        }
        help_texts = {
            "title": _("For example: Home loan EMI, HDFC card bill, House rent."),
            "amount": _("Enter 0 only if nothing is due."),
            "due_day": _("Leave blank to use the day of the first payment date."),
            "installment_count": _("Required for loans. For other payments, leave blank if it continues."),
            "amount_type": _("Choose “Amount not known yet” for bills like credit cards. PFMS will never guess it."),
            "payment_method_nickname": _("A nickname only, like “Salary account”. Never type card numbers, PINs or OTPs."),
            "debit_time": _("Optional. The time you expect the money to leave."),
        }
        widgets = {
            "title": forms.TextInput(attrs={"autocomplete": "off"}),
            "start_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "end_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "debit_time": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
            "amount": forms.NumberInput(attrs={"step": "0.01", "min": "0", "inputmode": "decimal"}),
            "due_day": forms.NumberInput(attrs={"min": "1", "max": "31"}),
            "installment_count": forms.NumberInput(attrs={"min": "1", "max": "600"}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def clean_notes(self):
        value = (self.cleaned_data.get("notes") or "").strip()
        if len(value) > 500:
            raise forms.ValidationError(_("Notes can be at most 500 characters."))
        return value

    def clean_payment_method_nickname(self):
        value = " ".join((self.cleaned_data.get("payment_method_nickname") or "").split())
        if re.search(r"\d{9,}", re.sub(r"[\s\-]", "", value)):
            raise forms.ValidationError(
                _("Please do not enter card, account or phone numbers. A nickname like “HDFC card” is enough.")
            )
        return value


class ConfirmPaymentForm(PFFormMixin, forms.Form):
    amount = forms.DecimalField(
        label=_("Amount you paid (₹)"), max_digits=12, decimal_places=2, min_value=Decimal("0.01"),
        widget=forms.NumberInput(attrs={"step": "0.01", "inputmode": "decimal"}),
    )
    paid_on = forms.DateField(label=_("Date paid"), widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    bill_amount = forms.DecimalField(
        label=_("Actual bill amount (₹)"), required=False, max_digits=12, decimal_places=2,
        min_value=Decimal("0.00"), help_text=_("Enter the real amount on your bill."),
        widget=forms.NumberInput(attrs={"step": "0.01", "inputmode": "decimal"}),
    )
    note = forms.CharField(label=_("Note"), required=False, max_length=200)
    submission_token = forms.UUIDField(widget=forms.HiddenInput)

    def __init__(self, occurrence, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.occurrence = occurrence
        if occurrence.amount_type == "FIXED":
            del self.fields["bill_amount"]
        else:
            self.fields["bill_amount"].required = occurrence.expected_amount is None

    def clean(self):
        cleaned = super().clean()
        if self.errors.get("submission_token"):
            self.add_error(None, _("Please reload the page and try again."))
        return cleaned


class BillAmountForm(PFFormMixin, forms.Form):
    amount = forms.DecimalField(
        label=_("Bill amount (₹)"), max_digits=12, decimal_places=2, min_value=Decimal("0.00"),
        widget=forms.NumberInput(attrs={"step": "0.01", "inputmode": "decimal"}),
    )


class SnoozeForm(PFFormMixin, forms.Form):
    when = forms.ChoiceField(
        label=_("Remind me again"),
        choices=[("1h", _("In 1 hour")), ("3h", _("In 3 hours")), ("tomorrow", _("Tomorrow morning")), ("3d", _("In 3 days"))],
    )

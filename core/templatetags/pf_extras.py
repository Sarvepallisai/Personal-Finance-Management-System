from django import template

from core.formatting import format_inr

register = template.Library()

CATEGORY_ICONS = {
    "LOAN_EMI": "bank",
    "CREDIT_CARD": "credit-card-2-front",
    "RENT": "house-door",
    "UTILITY": "lightning-charge",
    "OTHER": "wallet2",
}


@register.filter
def inr(value):
    return format_inr(value)


@register.filter
def category_icon(code):
    return CATEGORY_ICONS.get(code, "wallet2")

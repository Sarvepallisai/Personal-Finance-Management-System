from django.contrib import admin

from .models import Commitment, PaymentConfirmation, PaymentOccurrence


@admin.register(Commitment)
class CommitmentAdmin(admin.ModelAdmin):
    list_display = ("title", "user", "category", "frequency", "amount_type", "amount", "is_active")
    list_filter = ("category", "frequency", "is_active")
    search_fields = ("title",)


class ReadOnlyHistoryAdmin(admin.ModelAdmin):
    def has_delete_permission(self, request, obj=None):
        return False  # financial history is never deleted


@admin.register(PaymentOccurrence)
class PaymentOccurrenceAdmin(ReadOnlyHistoryAdmin):
    list_display = ("title_snapshot", "user", "due_date", "expected_amount", "amount_type", "is_cancelled")
    list_filter = ("is_cancelled", "amount_type")


@admin.register(PaymentConfirmation)
class PaymentConfirmationAdmin(ReadOnlyHistoryAdmin):
    list_display = ("occurrence", "user", "amount", "paid_on", "is_reversed")
    list_filter = ("is_reversed",)

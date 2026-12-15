from django.contrib import admin

from .models import Profile


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "email_normalized", "mobile", "language", "created_at")
    search_fields = ("email_normalized", "mobile", "user__first_name")
    list_filter = ("language",)

from django.contrib import admin

from .models import Notification, ReminderRun, ReminderSetting

admin.site.register(ReminderSetting)
admin.site.register(ReminderRun)


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ("title", "user", "channel", "offset_days", "delivery_status", "created_at")
    list_filter = ("channel", "delivery_status")

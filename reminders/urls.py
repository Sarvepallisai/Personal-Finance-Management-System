from django.urls import path

from . import views

app_name = "reminders"

urlpatterns = [
    path("notifications/", views.notification_list, name="notifications"),
    path("notifications/read-all/", views.notifications_read_all, name="notifications_read_all"),
    path("notifications/<int:pk>/open/", views.notification_open, name="notification_open"),
    path("snooze/<int:pk>/", views.snooze, name="snooze"),
    path("settings/", views.settings_page, name="settings"),
    path("settings/profile/", views.settings_profile, name="settings_profile"),
    path("settings/reminders/", views.settings_reminders, name="settings_reminders"),
    path("settings/reminders/process/", views.process_now, name="process_now"),
    path("settings/reminders/<int:pk>/", views.commitment_reminders, name="commitment_reminders"),
    path("settings/reminders/<int:pk>/reset/", views.commitment_reminders_reset, name="commitment_reminders_reset"),
]

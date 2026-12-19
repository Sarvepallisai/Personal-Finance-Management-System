from django.urls import path

from . import views

app_name = "payments"

urlpatterns = [
    path("", views.commitment_list, name="commitment_list"),
    path("new/", views.commitment_new, name="commitment_new"),
    path("schedule/", views.schedule, name="schedule"),
    path("calendar/", views.calendar_view, name="calendar"),
    path("<int:pk>/", views.commitment_detail, name="commitment_detail"),
    path("<int:pk>/edit/", views.commitment_edit, name="commitment_edit"),
    path("<int:pk>/deactivate/", views.commitment_deactivate, name="commitment_deactivate"),
    path("<int:pk>/reactivate/", views.commitment_reactivate, name="commitment_reactivate"),
    path("occurrence/<int:pk>/", views.occurrence_detail, name="occurrence_detail"),
    path("occurrence/<int:pk>/confirm/", views.occurrence_confirm, name="occurrence_confirm"),
    path("occurrence/<int:pk>/bill/", views.occurrence_bill, name="occurrence_bill"),
    path("occurrence/<int:pk>/snooze/", views.occurrence_snooze, name="occurrence_snooze"),
    path("confirmation/<int:pk>/undo/", views.confirmation_undo, name="confirmation_undo"),
]

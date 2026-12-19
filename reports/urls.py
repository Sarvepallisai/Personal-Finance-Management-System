from django.urls import path

from . import views

app_name = "reports"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("reports/", views.reports, name="reports"),
    path("reports/print/", views.print_plan, name="print_plan"),
    path("reports/export/<slug:kind>.csv", views.export_csv, name="export_csv"),
]

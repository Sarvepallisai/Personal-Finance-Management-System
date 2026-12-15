from django.urls import path

from . import views

app_name = "loans"

urlpatterns = [
    path("", views.loan_list, name="loan_list"),
    path("<int:pk>/", views.loan_detail, name="loan_detail"),
    path("<int:pk>/confirm-earlier/", views.loan_confirm_earlier, name="loan_confirm_earlier"),
]

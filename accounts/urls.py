from django.urls import path

from . import account_views, views

app_name = "accounts"

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("register/", views.register_view, name="register"),
    path("logout/", views.logout_view, name="logout"),
    path("manage/", account_views.manage, name="manage"),
    path("manage/export.json", account_views.export_json, name="export_json"),
    path("manage/contact/", account_views.contact, name="contact"),
    path("manage/password/", account_views.password, name="password"),
    path("manage/sample/add/", account_views.sample_add, name="sample_add"),
    path("manage/sample/remove/", account_views.sample_remove, name="sample_remove"),
    path("manage/clear/", account_views.clear_data, name="clear_data"),
    path("manage/delete/", account_views.delete_account, name="delete_account"),
    path("forgot-password/", views.forgot_password, name="forgot_password"),
    path("forgot-password/sent/", views.forgot_password_sent, name="forgot_password_sent"),
    path("reset/done/", views.password_reset_complete, name="password_reset_complete"),
    path("reset/<uidb64>/<token>/", views.password_reset_confirm, name="password_reset_confirm"),
]

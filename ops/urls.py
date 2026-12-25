from django.contrib.auth.views import LogoutView
from django.urls import path

from . import views

app_name = "ops"
urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("login/", views.OpsLogin.as_view(), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("trip/<int:pk>/sell/", views.sell, name="sell"),
    path("trip/<int:pk>/manifest/", views.manifest, name="manifest"),
    path("b/<str:token>/", views.passengers, name="passengers"),
    path("report/", views.report, name="report"),
    path("refund/<int:pk>/paid/", views.refund_paid, name="refund_paid"),
]

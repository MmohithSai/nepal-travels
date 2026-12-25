from django.urls import path

from . import views

urlpatterns = [
    path("login/", views.login, name="login"),
    path("login/verify/", views.verify, name="verify"),
    path("my/", views.my_bookings, name="my_bookings"),
    path("logout/", views.logout, name="logout"),
]

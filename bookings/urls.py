from django.urls import path

from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("search/", views.search, name="search"),
    path("trip/<int:pk>/", views.trip_detail, name="trip"),
    path("trip/<int:pk>/taken/", views.taken, name="taken"),
    path("b/<str:token>/", views.booking_detail, name="booking"),
    path("b/<str:token>/passengers/", views.passengers, name="passengers"),
    path("b/<str:token>/pay/", views.pay, name="pay"),
    path("b/<str:token>/paid/", views.paid, name="paid"),
    path("b/<str:token>/ticket.pdf", views.ticket_pdf, name="ticket_pdf"),
    path("b/<str:token>/cancel/", views.cancel, name="cancel"),
    path("webhooks/razorpay/", views.razorpay_webhook, name="razorpay_webhook"),
    path("healthz", views.healthz, name="healthz"),
    path("<slug:name>/", views.page, name="page"),
]

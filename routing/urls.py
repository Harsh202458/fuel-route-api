from django.urls import path

from routing import views

urlpatterns = [
    path("api/route/", views.TripView.as_view(), name="trip-api"),
    path("map/", views.map_view, name="trip-map"),
    path("", views.map_view, name="home"),
]

from django.urls import path

from . import views

urlpatterns = [
    path("points/", views.search_points, name="search_pickup_points"),
]

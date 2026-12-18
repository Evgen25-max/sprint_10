from django.urls import path

from movies.api.v1 import views
from movies.api.v1.internal import FilmIdsView

urlpatterns = [
    path('movies/<uuid:pk>/', views.MoviesDetailApi.as_view()),
    path('movies/', views.MoviesListApi.as_view()),
    path('internal/films/ids', FilmIdsView.as_view()),
]
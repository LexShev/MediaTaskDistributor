from django.urls import path

from . import views

urlpatterns = [
    path('', views.schedule_perspective, name='schedule_perspective'),
    path('window/', views.api_window, name='schedule_perspective_window'),
    path('day/main/', views.api_day_main, name='schedule_perspective_day_main'),
    path('day/diff/', views.api_day_diff, name='schedule_perspective_day_diff'),
    path('export/', views.schedule_perspective_export, name='schedule_perspective_export'),
    path('search/', views.api_search, name='schedule_perspective_search'),
    path('series/<int:kinopoisk_id>/structure/',
         views.api_series_structure, name='schedule_perspective_series_structure'),
    path('film-info/', views.api_film_info, name='schedule_perspective_film_info'),
    path('slot/add/', views.api_slot_add, name='schedule_perspective_slot_add'),
    path('slot/move/', views.api_slot_move, name='schedule_perspective_slot_move'),
    path('slot/delete/', views.api_slot_delete, name='schedule_perspective_slot_delete'),
    path('day/<str:action>/', views.api_day_status, name='schedule_perspective_day_status'),
    path('downloads/generate/', views.api_generate_downloads,
         name='schedule_perspective_generate_downloads'),
]

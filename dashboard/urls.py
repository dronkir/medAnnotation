from django.urls import path

from .views import stage_dashboard
from .views_reports import consistency_report, stage2_report

urlpatterns = [
    path("stages/", stage_dashboard, name="stage_dashboard"),
    path("reports/stage2/", stage2_report, name="stage2_report"),
    path("reports/consistency/", consistency_report, name="consistency_report"),
]

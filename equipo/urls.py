from django.urls import path
from rest_framework.routers import DefaultRouter

from .api import VIEWSETS, ActividadView, ManualView

router = DefaultRouter(trailing_slash=True)
router.include_root_view = False
for prefijo, vs in VIEWSETS.items():
    router.register(prefijo, vs, basename=f"equipo-{prefijo}")

urlpatterns = router.urls + [
    path("actividad/", ActividadView.as_view(), name="equipo-actividad"),
    path("manual/", ManualView.as_view(), name="equipo-manual"),
]

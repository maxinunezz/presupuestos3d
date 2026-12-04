from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class EquipoConfig(AppConfig):
    """Kanban de producción (una tarjeta por pedido), tablero «Taller y varios», Manual de Roque y la pantalla propia
    de presupuestos3d. Reemplaza al tablero de tareas de Notion (03/12/2026)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "equipo"
    verbose_name = _("Equipo")

    def ready(self):
        from . import signals  # noqa: F401

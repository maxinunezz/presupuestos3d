from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class EquipoConfig(AppConfig):
    """Lo que antes vivía en Notion (3DARG · HQ): tareas, ideas, proyectos, leads, marcas, proveedores,
    revisión semanal, bitácora, calendario de contenido, backlog, catálogo vidriera y el Manual de Roque."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "equipo"
    verbose_name = _("Equipo")

    def ready(self):
        from . import signals  # noqa: F401  registro de cambios (Actividad)

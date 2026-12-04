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

        _plata_solo_ver()


# Plata que quien trabaja «con aprobación de Lucas» (Dana, 04/12/2026) VE pero no cambia en el admin: los pagos,
# cobros, caja y gastos se los pide a Roque y los aprueba Lucas. (Los permisos del admin de Dana se dejan como están.)
PLATA_SOLO_VER = {"budgets.pagopresupuesto", "budgets.panelventas", "caja.cuentacaja", "caja.movimientocaja",
                  "gastos.gasto", "gastos.gastorecurrente", "gastos.topegasto", "gastos.categoriagasto",
                  "gastos.arearesponsable", "gastos.mediopagogasto"}


def _plata_solo_ver():
    from django.contrib.admin.options import InlineModelAdmin, ModelAdmin

    def envolver(clase, nombre):
        original = getattr(clase, nombre)
        if getattr(original, "_p3d_plata", False):
            return

        def nuevo(self, request, *a, **kw):
            if self.model._meta.label_lower in PLATA_SOLO_VER and request is not None:
                from .aprobaciones import con_aprobacion
                if con_aprobacion(request.user):
                    return False
            return original(self, request, *a, **kw)

        nuevo._p3d_plata = True
        setattr(clase, nombre, nuevo)

    for clase in (ModelAdmin, InlineModelAdmin):
        for nombre in ("has_add_permission", "has_change_permission", "has_delete_permission"):
            envolver(clase, nombre)

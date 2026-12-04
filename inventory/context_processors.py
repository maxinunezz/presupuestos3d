"""
Context processor para la campanita de alertas de bajo stock del admin.

Expone, en todas las páginas del admin, la lista de filamentos y agregados
que están por debajo de su stock mínimo, para mostrar el aviso (la campanita)
en la barra superior.
"""

from django.db.models import F
from django.urls import reverse
from django.utils.translation import gettext

from moneda.unidades import cantidad_insumo, gramos


def _insumo(q, a):
    """Cantidad de un agregado: gramos/metros/mililitros se convierten según el idioma; el resto, con su unidad."""
    if a.unit in ("GRAM", "METER", "ML"):
        return cantidad_insumo(q, a.unit)
    return f"{q:.0f} {a.get_unit_display()}"


def low_stock_alerts(request):
    # Solo para usuarios del staff en páginas completas: el admin y las pantallas nuevas (kanban, taller,
    # Roque IA, inicio) muestran la misma campanita desde el 04/12/2026. Ni la API ni los pedacitos de htmx.
    if request.path.startswith(("/api/", "/static/", "/archivo/", "/media/")) or request.headers.get("HX-Request"):
        return {}
    user = getattr(request, "user", None)
    if user is None or not user.is_active or not user.is_staff:
        return {}

    # Import diferido para no romper si el módulo se importa antes de las apps.
    from .models import Aggregate, Filament

    items = []

    low_filaments = Filament.objects.filter(
        min_stock__gt=0, stock_grams__lt=F("min_stock")
    )
    for f in low_filaments:
        items.append(
            {
                "label": str(f),
                "current": gramos(f.stock_grams),
                "minimum": gramos(f.min_stock),
                "url": reverse("admin:inventory_filament_change", args=[f.pk]),
                "kind": gettext("Filamento"),
            }
        )

    low_aggregates = Aggregate.objects.filter(
        min_stock__gt=0, stock_quantity__lt=F("min_stock")
    )
    for a in low_aggregates:
        items.append(
            {
                "label": a.name,
                "current": _insumo(a.stock_quantity, a),
                "minimum": _insumo(a.min_stock, a),
                "url": reverse("admin:inventory_aggregate_change", args=[a.pk]),
                "kind": gettext("Agregado"),
            }
        )

    return {
        "low_stock_items": items,
        "low_stock_count": len(items),
    }

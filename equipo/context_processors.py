"""Campanita de pedidos (08/12/2026): las alertas de pedidos van en la campana y el stock bajo en el rollo de al lado.

Hasta hoy la campana mostraba solo el stock bajo (37 avisos) y las trabas de los pedidos se veían solo en el inicio.
Ahora la campana tiene lo mismo que el cuadro «Alertas» del inicio: pedidos trabados (sin contar los que esperan al
cliente) y diseños listos sin presupuesto. El stock bajo sigue en `inventory.context_processors.low_stock_alerts`.

09/12/2026: también las compras de la tienda online (avisos `PedidoOnline` pendientes): antes solo quedaban en la
lista «Pedidos online» del admin y nadie se enteraba. Las ve quien puede ver esos avisos.

Se calcula una vez cada 30 s para todos (va en cada página); los diseños sin presupuesto solo los ve quien puede
confirmar pedidos o cargar diseños, igual que en el inicio.
"""
from datetime import timedelta

from django.core.cache import cache
from django.utils import timezone

CACHE_SEG = 30
CLAVE = "campana_pedidos"


def _calcular():
    from budgets.models import Producto

    from . import etapas
    from .models import Tarjeta

    hace = timezone.now() - timedelta(days=etapas.DIAS_ENTREGADO)
    trabados = []
    qs = (Tarjeta.objects.filter(tipo=Tarjeta.Tipo.PEDIDO, archivada_en__isnull=True)
          .select_related("presupuesto")
          .prefetch_related("presupuesto__items__producto", "presupuesto__jobs", "presupuesto__pagos")
          .order_by("numero"))
    for t in qs:
        p = t.presupuesto
        est = etapas.calcular(p)
        if est.etapa in ("cancelado", "fuera", "entregado") or not est.traba or est.traba.es_espera:
            continue
        trabados.append({"codigo": t.codigo, "pedido": p.pk,
                         "cliente": "Para stock" if p.para_stock else p.client_name, "texto": est.traba.texto})
    sin_presupuesto = [{"pk": pr.pk, "nombre": pr.name} for pr in Producto.objects.filter(
        estado_diseno=Producto.EstadoDiseno.LISTO, is_active=True, presupuesto_items__isnull=True,
        created_at__gte=timezone.now() - timedelta(days=14)).order_by("-updated_at")[:8]]
    return {"trabados": trabados, "sin_presupuesto": sin_presupuesto, "tienda": compras_tienda()}


def compras_tienda():
    """Compras de la tienda online que todavía nadie revisó (sin montos: la campana la ve todo el taller)."""
    from budgets.models import PedidoOnline

    out = []
    for c in PedidoOnline.objects.filter(estado=PedidoOnline.Estado.PENDIENTE).order_by("-received_at")[:8]:
        items = " + ".join(f"{i.get('quantity')} {i.get('product_name')}" for i in (c.items or []) if isinstance(i, dict))
        out.append({"pk": c.pk, "marca": c.brand_name or c.brand_slug, "items": items or "—",
                    "url": f"/admin/budgets/pedidoonline/{c.pk}/change/"})
    return out


def ve_tienda(user):
    return user.has_perm("budgets.view_pedidoonline")


def alertas_pedidos(request):
    if request.path.startswith(("/api/", "/static/", "/archivo/", "/media/", "/oficina/")) or request.headers.get("HX-Request"):
        return {}
    user = getattr(request, "user", None)
    if user is None or not user.is_active or not user.is_staff:
        return {}
    d = cache.get(CLAVE)
    if d is None:
        d = _calcular()
        cache.set(CLAVE, d, CACHE_SEG)
    from . import servicios

    sin = d["sin_presupuesto"] if (servicios.puede(user, "equipo.confirmar_pedido")
                                   or servicios.puede(user, "equipo.disenio_cliente")) else []
    tienda = d["tienda"] if ve_tienda(user) else []
    return {"pedidos_alertas": d["trabados"], "pedidos_sin_presupuesto": sin, "compras_tienda": tienda,
            "pedidos_alertas_count": len(d["trabados"]) + len(sin) + len(tienda)}

"""La etapa de una tarjeta de pedido se CALCULA del pedido real. Nadie la escribe a mano.

    A confirmar → Diseño → Para imprimir → Imprimiendo → Post-impresión → Listo para entregar → Entregado

Fuente de verdad: el estado del presupuesto, la etapa de diseño de sus productos y su cola de impresión (los
trabajos de producción). Un pedido con varios productos va en la etapa de su producto más atrasado.
"""
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

ETAPAS = [
    ("confirmar", "A confirmar"),
    ("diseno", "Confirmado"),  # 05/12/2026: confirmado por Lucas pero falta diseño listo o costeo
    ("imprimir", "Para imprimir"),
    ("imprimiendo", "Imprimiendo"),
    ("post", "Post-impresión"),
    ("listo", "Listo para entregar"),
    ("entregado", "Entregado"),
]
NOMBRE = dict(ETAPAS)
ORDEN = {clave: i for i, (clave, _) in enumerate(ETAPAS)}
DIAS_ENTREGADO = 14       # Entregado muestra solo lo de los últimos días
DIAS_BORRADOR = 45        # cotizaciones viejas sin respuesta no ensucian «A confirmar»


@dataclass
class Traba:
    texto: str
    es_espera: bool = False   # amarilla («esperando…») en vez de roja


@dataclass
class Estado:
    etapa: str                                   # clave de ETAPAS, o "cancelado" / "fuera"
    traba: Traba | None = None
    subestados: list = field(default_factory=list)   # [(nombre, listo: bool, espera: bool, texto)]

    @property
    def nombre(self):
        return NOMBRE.get(self.etapa, self.etapa)


def resumen_items(p):
    items = [i for i in p.items.all() if i.quantity > 0]
    if not items:
        return "Pedido sin productos"
    return " + ".join(f"{i.quantity} {i.producto.name}" for i in items)


def _espera_diseno(p, item):
    return not item.produccion_generada and p._item_espera_diseno(item)


def _espera_costeo(p, item):
    return not item.produccion_generada and p._item_espera_costeo(item)


def calcular(p) -> Estado:
    """Etapa, traba y estado por producto de un presupuesto.

    04/12/2026: la seña ya no frena la confirmación (solo el OK de Lucas). Mientras falte, la tarjeta lo dice en rojo
    en cualquier etapa hasta la entrega (salvo que ya tenga otra traba roja, que se resuelve primero)."""
    est = _calcular(p)
    if est.etapa in ("diseno", "imprimir", "imprimiendo", "post", "listo") and (
            est.traba is None or est.traba.es_espera) and p.sena_faltante() > 0:
        est.traba = Traba("Falta cobrar la seña")
    return est


def _calcular(p) -> Estado:
    from budgets.models import Presupuesto, Producto
    from production.models import ProductionJob

    S = Presupuesto.Status
    E = Producto.EstadoDiseno
    items = [i for i in p.items.select_related("producto").all() if i.quantity > 0]

    if p.status == S.CANCELLED:
        return Estado("cancelado")
    if p.status in (S.DRAFT, S.SENT):
        if p.created_at and p.created_at < timezone.now() - timedelta(days=DIAS_BORRADOR):
            return Estado("fuera")
        falta = p.sena_faltante()
        traba = Traba("Falta cobrar la seña") if falta > 0 else None
        sin_diseno = [i for i in items if not i.producto.diseno_listo]
        if not traba and sin_diseno:
            traba = Traba("Hay productos sin diseño listo: se diseñan al confirmar", es_espera=True)
        return Estado("confirmar", traba)
    if p.status == S.COMPLETED:
        return Estado("entregado", Traba("Cobrar saldo") if p.saldo > 0 and not p.para_stock else None)
    if p.status == S.READY:
        return Estado("listo")
    if p.status == S.POST_PRINT:
        return Estado("post")

    # Aprobado / En producción
    subestados, espera_diseno, espera_costeo = [], [], []
    for i in items:
        prod = i.producto
        if _espera_diseno(p, i):
            espera_diseno.append(i)
            cliente = prod.estado_diseno == E.ESPERANDO_CLIENTE
            subestados.append((prod.name, False, cliente, "esperando al cliente" if cliente else "en diseño"))
        elif _espera_costeo(p, i):
            espera_costeo.append(i)
            subestados.append((prod.name, False, False, "falta ficha de costeo"))
        else:
            subestados.append((prod.name, True, False, ""))
    if len(subestados) < 2:
        subestados = []

    # 05/12/2026: pasa a «Para imprimir» recién con presupuesto + OK de Lucas + diseño listo + costeo. Si falta el
    # diseño o el costeo de algún producto, queda en «Confirmado» diciendo qué falta.
    if espera_diseno or espera_costeo:
        traba = None
        if espera_diseno:
            cliente = [i for i in espera_diseno if i.producto.estado_diseno == E.ESPERANDO_CLIENTE]
            if cliente and len(cliente) == len(espera_diseno):
                traba = Traba("Esperando que el cliente apruebe el diseño", es_espera=True)
            elif all(i.producto.estado_diseno != E.EN_DISENO for i in espera_diseno):
                traba = Traba("Esperando que Lucas marque «Diseño listo»", es_espera=True)
            else:
                traba = Traba("Falta el diseño listo", es_espera=True)
        if espera_costeo:
            costeo = "Falta el costeo (ficha del producto): " + ", ".join(sorted({i.producto.name for i in espera_costeo}))
            traba = Traba(f"{traba.texto} · {costeo}" if traba else costeo)
        return Estado("diseno", traba, subestados)

    jobs = [j for j in p.jobs.all() if j.status != ProductionJob.Status.CANCELLED]
    if p.is_ready_to_deliver:
        return Estado("listo", None, subestados)
    traba = None
    if any(j.status in (ProductionJob.Status.PRINTING, ProductionJob.Status.DONE) for j in jobs):
        return Estado("imprimiendo", traba, subestados)
    return Estado("imprimir", traba, subestados)


def dueno_de(etapa, p):
    """Nombre de la persona dueña de la tarjeta en esa etapa (reglas de reparto del 27/11/2026)."""
    if etapa == "confirmar":
        return (p.vendedor or "").strip() or settings.EQUIPO_DUENOS.get("listo")
    if etapa == "entregado":
        return settings.EQUIPO_DUENOS.get("entregado") if (p.saldo > 0 and not p.para_stock) else None
    return settings.EQUIPO_DUENOS.get(etapa)


def siguiente(etapa):
    i = ORDEN.get(etapa)
    if i is None or i + 1 >= len(ETAPAS):
        return None
    return ETAPAS[i + 1]

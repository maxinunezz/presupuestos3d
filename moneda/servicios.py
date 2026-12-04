"""Cotización del dólar MEP y cómo se muestran los montos.

- `traer_cotizacion()`: la consulta a la fuente pública (dolarapi.com, dólar «bolsa» = MEP) y la guarda para el día de
  mercado. La corre la tarea programada `actualizar_cotizacion` de lunes a viernes al abrir el mercado.
- `mostrar(valor)`: un monto en pesos listo para la pantalla. En español «$ 1.500,00»; en inglés «US$ 1.07» con la
  cotización vigente (la última guardada). Si en inglés todavía no hay ninguna cotización, se ve en pesos con «ARS».
  Los presupuestos en PDF para clientes, la caja y lo que se carga siguen siempre en pesos.
"""
import logging
import time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import requests
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.translation import get_language

from .models import Cotizacion

log = logging.getLogger(__name__)

FUENTE = "https://dolarapi.com/v1/dolares/bolsa"
_CACHE = {"cuando": 0.0, "cot": None}
_CACHE_SEG = 300


def traer_cotizacion():
    """Consulta la fuente y guarda la cotización del día de mercado que informa. Devuelve (cotizacion, nueva)."""
    r = requests.get(FUENTE, timeout=20, headers={"User-Agent": "presupuestos3d"})
    r.raise_for_status()
    datos = r.json()
    venta = Decimal(str(datos["venta"]))
    if venta <= 0:
        raise ValueError("La fuente devolvió una cotización inválida")
    cuando = parse_datetime(datos.get("fechaActualizacion") or "") or timezone.now()
    fecha = timezone.localtime(cuando).date() if timezone.is_aware(cuando) else cuando.date()
    compra = datos.get("compra")
    cot, nueva = Cotizacion.objects.update_or_create(
        fecha=fecha, defaults={"venta": venta, "compra": Decimal(str(compra)) if compra else None, "tipo": "MEP",
                               "fuente": FUENTE, "actualizada_fuente": cuando})
    _CACHE["cuando"] = 0.0
    return cot, nueva


def vigente():
    """La última cotización guardada (se recuerda unos minutos para no consultar la base en cada monto)."""
    if time.monotonic() - _CACHE["cuando"] > _CACHE_SEG:
        _CACHE["cot"] = Cotizacion.objects.order_by("-fecha").first()
        _CACHE["cuando"] = time.monotonic()
    return _CACHE["cot"]


def en_dolares():
    return (get_language() or "").startswith("en")


def _miles(entero, sep):
    partes = []
    while len(entero) > 3:
        partes.insert(0, entero[-3:])
        entero = entero[:-3]
    partes.insert(0, entero)
    return sep.join(partes)


def _numero(n, decimales, miles, coma):
    q = Decimal(1).scaleb(-decimales) if decimales else Decimal(1)
    n = n.quantize(q, rounding=ROUND_HALF_UP)
    entero, _, dec = f"{abs(n):.{decimales}f}".partition(".")
    return ("-" if n < 0 else "") + _miles(entero, miles) + (coma + dec if decimales else "")


def mostrar(valor, decimales=2):
    """Monto en pesos → texto para la pantalla, en la moneda del idioma elegido."""
    if valor is None or valor == "":
        return "—"
    try:
        n = Decimal(str(valor))
    except (InvalidOperation, TypeError, ValueError):
        return str(valor)
    if en_dolares():
        cot = vigente()
        if cot:
            usd = n / cot.venta
            txt = _numero(usd, max(decimales, 2), ",", ".")
            return txt.replace("-", "-US$ ", 1) if txt.startswith("-") else "US$ " + txt
        return "ARS " + _numero(n, decimales, ",", ".")
    txt = _numero(n, decimales, ".", ",")
    return txt.replace("-", "$ -", 1) if txt.startswith("-") else "$ " + txt


def para_grafico(valor):
    """Número para un gráfico: en inglés, en dólares (2 decimales); si no, en pesos."""
    n = Decimal(str(valor or 0))
    cot = vigente() if en_dolares() else None
    return float((n / cot.venta).quantize(Decimal("0.01"))) if cot else float(n)

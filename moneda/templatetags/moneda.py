from django import template

from moneda.servicios import mostrar

register = template.Library()


@register.filter
def dinero(valor, decimales=2):
    """{{ monto|dinero }} → «$ 1.500,00» en español, «US$ 1.07» en inglés (cotización MEP del día)."""
    return mostrar(valor, int(decimales))

from decimal import Decimal, InvalidOperation

from django import template

register = template.Library()


@register.filter
def pesos(valor):
    """18500.5 → «$ 18.501» (pesos sin centavos); en inglés, en dólares MEP (moneda.servicios.mostrar)."""
    from moneda.servicios import mostrar
    try:
        Decimal(str(valor))
    except (InvalidOperation, TypeError, ValueError):
        return valor
    return mostrar(valor, 0)


# ---------------------------------------------------------------- marco común (pantallas nuevas y admin)

def _menu_de(context):
    """El menú de la persona logueada, calculado una sola vez por página (lo usan el lateral y el pie del celular)."""
    request = context.get("request")
    if request is None or not request.user.is_authenticated:
        return {}
    if not hasattr(request, "_p3d_menu"):
        from equipo.views import _menu
        request._p3d_menu = _menu(request, None)
    return request._p3d_menu


@register.inclusion_tag("equipo/parciales/_menu_lateral.html", takes_context=True)
def menu_lateral(context):
    return {**_menu_de(context), "csrf_token": context.get("csrf_token"), "request": context.get("request")}


@register.inclusion_tag("equipo/parciales/_marco_pie.html", takes_context=True)
def marco_pie(context):
    return {**_menu_de(context), "csrf_token": context.get("csrf_token"), "request": context.get("request")}

from decimal import Decimal, InvalidOperation

from django import template

register = template.Library()


@register.filter
def pesos(valor):
    """18500.5 → «$ 18.501» (pesos sin centavos, punto de miles)."""
    try:
        n = Decimal(str(valor))
    except (InvalidOperation, TypeError, ValueError):
        return valor
    signo = "-" if n < 0 else ""
    return f"{signo}$ {abs(n):,.0f}".replace(",", ".")

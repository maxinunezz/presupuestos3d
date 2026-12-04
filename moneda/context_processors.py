from .servicios import en_dolares, vigente


def cotizacion(request):
    """En inglés, las pantallas muestran con qué cotización se convirtió («1 US$ = $ 1.430 · MEP 04/12»)."""
    if not en_dolares() or request.path.startswith(("/api/", "/static/")):
        return {}
    cot = vigente()
    if not cot:
        return {}
    pesos = f"{cot.venta:,.2f}"
    return {"cotizacion_vigente": cot, "cotizacion_texto": f"1 US$ = ARS {pesos} · MEP {cot.fecha:%m/%d}"}

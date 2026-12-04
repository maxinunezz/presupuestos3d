"""Unidades de medida según el idioma (etapa 2, 04/12/2026): en español, sistema métrico; en inglés, imperial.

Se guarda SIEMPRE en métrico (gramos, kilos, centímetros). Estas funciones solo arman el texto para la pantalla, y
`CampoConvertido` hace que un formulario muestre y reciba el número en la unidad que se ve y lo guarde en métrico.
La API de Roque y los PDF para clientes siguen en métrico.

    g  → oz (y lb desde 16 oz)      kg → lb      cm → in      m → ft      ml → fl oz      °C → °F
"""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django import forms
from django.utils.translation import get_language

G_POR_OZ = Decimal("28.349523125")
KG_POR_LB = Decimal("0.45359237")
CM_POR_IN = Decimal("2.54")
M_POR_FT = Decimal("0.3048")
ML_POR_FLOZ = Decimal("29.5735295625")


def imperial():
    return (get_language() or "").startswith("en")


def _dec(v):
    if v is None or v == "":
        return None
    try:
        return Decimal(str(v))
    except (InvalidOperation, TypeError, ValueError):
        return None


def numero(n, decimales=0):
    """Número con separadores del idioma: «1.250,5» en español, «1,250.5» en inglés (sin ceros de más)."""
    n = Decimal(n).quantize(Decimal(1).scaleb(-decimales) if decimales else Decimal(1), rounding=ROUND_HALF_UP)
    entero, _, dec = f"{abs(n):.{decimales}f}".partition(".")
    dec = dec.rstrip("0")
    miles, coma = (",", ".") if imperial() else (".", ",")
    partes = []
    while len(entero) > 3:
        partes.insert(0, entero[-3:])
        entero = entero[:-3]
    partes.insert(0, entero)
    return ("-" if n < 0 else "") + miles.join(partes) + (coma + dec if dec else "")


def gramos(v, decimales=0):
    """Gramos → «1.250 g»; en inglés «1.2 oz» o «2.76 lb» (desde 16 oz)."""
    g = _dec(v)
    if g is None:
        return "—"
    if not imperial():
        return f"{numero(g, decimales)} g"
    oz = g / G_POR_OZ
    if abs(oz) >= 16:
        return f"{numero(oz / 16, 2)} lb"
    return f"{numero(oz, 1)} oz"


def kilos(v, decimales=3):
    kg = _dec(v)
    if kg is None:
        return "—"
    return f"{numero(kg / KG_POR_LB, 2)} lb" if imperial() else f"{numero(kg, decimales)} kg"


def centimetros(v, decimales=1):
    cm = _dec(v)
    if cm is None:
        return "—"
    return f"{numero(cm / CM_POR_IN, 2)} in" if imperial() else f"{numero(cm, decimales)} cm"


def celsius(v):
    c = _dec(v)
    if c is None:
        return "—"
    return f"{numero(c * 9 / 5 + 32, 0)} °F" if imperial() else f"{numero(c, 0)} °C"


def cantidad_insumo(v, unidad):
    """Cantidad de un insumo según su unidad (Aggregate.Unit): GRAM, METER y ML se convierten; el resto no."""
    q = _dec(v)
    if q is None:
        return "—"
    if unidad == "GRAM":
        return gramos(q)
    if imperial() and unidad == "METER":
        return f"{numero(q / M_POR_FT, 2)} ft"
    if imperial() and unidad == "ML":
        return f"{numero(q / ML_POR_FLOZ, 2)} fl oz"
    sufijo = {"METER": "m", "ML": "ml"}.get(unidad, "")
    return numero(q, 2) + (f" {sufijo}" if sufijo else "")


def por_kg(pesos_por_kg):
    """Precio por kilo → «$ 24.000,00/kg»; en inglés «US$ 6.58/lb» (moneda y unidad del idioma)."""
    from .servicios import mostrar
    p = _dec(pesos_por_kg)
    if p is None:
        return "—"
    return f"{mostrar(p * KG_POR_LB)}/lb" if imperial() else f"{mostrar(p)}/kg"


def por_g(pesos_por_g):
    from .servicios import mostrar
    p = _dec(pesos_por_g)
    if p is None:
        return "—"
    return f"{mostrar(p * G_POR_OZ, 4)}/oz" if imperial() else f"{mostrar(p, 4)}/g"


def sufijo(unidad):
    """La unidad que se ve en un encabezado: «g» / «oz», «kg» / «lb», «cm» / «in»."""
    if not imperial():
        return unidad
    return {"g": "oz", "kg": "lb", "cm": "in", "m": "ft", "ml": "fl oz", "°C": "°F"}.get(unidad, unidad)


# ---------------------------------------------------------------- formularios

# Cuántas unidades métricas tiene 1 unidad imperial, y cuál se muestra.
_FACTOR = {"g": (G_POR_OZ, "oz"), "kg": (KG_POR_LB, "lb"), "cm": (CM_POR_IN, "in")}
# Precios por unidad (pesos por kg / por g) → dólares por lb / por oz, con la cotización MEP vigente.
_PRECIO = {"$/kg": (KG_POR_LB, "lb", "Cost per lb (US$)"), "$/g": (G_POR_OZ, "oz", "Cost per oz (US$)")}


def _venta():
    from .servicios import vigente
    cot = vigente()
    return cot.venta if cot else None


class CampoConvertido(forms.DecimalField):
    """Campo de formulario que, en inglés, muestra y recibe el valor en la unidad imperial y lo devuelve en métrico.

    4 decimales en la unidad imperial alcanzan para que, si no se toca, vuelva exactamente al mismo valor métrico
    (el modelo guarda 2 decimales)."""

    def __init__(self, *args, unidad="g", decimales_modelo=2, **kwargs):
        self.unidad, self.decimales_modelo = unidad, decimales_modelo
        kwargs.pop("max_digits", None)
        kwargs.pop("decimal_places", None)
        super().__init__(*args, **kwargs)
        self.widget.attrs.setdefault("step", "any")

    def _activo(self):
        if not imperial():
            return False
        return self.unidad in _FACTOR or (self.unidad in _PRECIO and _venta() is not None)

    def _a_metrico(self):
        """Cuánto vale 1 unidad de lo que se ve, en lo que se guarda."""
        if self.unidad in _FACTOR:
            return _FACTOR[self.unidad][0]
        # US$ por lb → pesos por kg: × cotización ÷ kg por lb
        return _venta() / _PRECIO[self.unidad][0]

    def prepare_value(self, value):
        v = _dec(value)
        if v is None or not self._activo():
            return value
        # precios: 6 decimales para que, si no se toca, vuelva al mismo valor en pesos
        q = Decimal("0.000001") if self.unidad in _PRECIO else Decimal("0.0001")
        return f"{(v / self._a_metrico()).quantize(q, rounding=ROUND_HALF_UP).normalize():f}"

    def to_python(self, value):
        v = super().to_python(value)
        if v is None or not self._activo():
            return v
        return (v * self._a_metrico()).quantize(Decimal(1).scaleb(-self.decimales_modelo), rounding=ROUND_HALF_UP)

    def validate(self, value):
        super().validate(value)

    def has_changed(self, initial, data):
        try:
            return self.to_python(data) != (_dec(initial) if initial not in (None, "") else None)
        except forms.ValidationError:
            return True


# (app, modelo, campo) → unidad métrica guardada
CAMPOS = {
    ("inventory", "filament", "stock_grams"): "g",
    ("inventory", "filament", "min_stock"): "g",
    ("budgets", "piezafilamentline", "grams_used"): "g",
    ("production", "prototipo", "gramos"): "g",
    ("budgets", "producto", "weight_kg"): "kg",
    ("budgets", "producto", "length_cm"): "cm",
    ("budgets", "producto", "width_cm"): "cm",
    ("budgets", "producto", "height_cm"): "cm",
    ("inventory", "filament", "cost_per_kg"): "$/kg",
    ("budgets", "piezafilamentline", "unit_cost"): "$/g",
}


def campo_formulario(db_field, formfield):
    """Si el campo guarda una unidad métrica, lo cambia por uno que convierte en inglés (y le corrige la etiqueta)."""
    meta = db_field.model._meta
    unidad = CAMPOS.get((meta.app_label, meta.model_name, db_field.name))
    if not unidad or formfield is None or not imperial():
        return formfield
    if unidad in _PRECIO and _venta() is None:
        return formfield  # sin cotización no se puede pasar a dólares: queda en pesos
    nuevo = CampoConvertido(unidad=unidad, decimales_modelo=db_field.decimal_places, required=formfield.required,
                            label=formfield.label, help_text=formfield.help_text, widget=formfield.widget,
                            initial=formfield.initial, disabled=formfield.disabled,
                            localize=getattr(formfield, "localize", False))
    if unidad in _PRECIO:
        nuevo.label = _PRECIO[unidad][2]
        nuevo.help_text = "Entered in US dollars at the day's MEP rate; it's stored in Argentine pesos."
        return nuevo
    _, imp = _FACTOR[unidad]
    etiqueta = str(formfield.label or "")
    if f"({imp})" in etiqueta:  # la traducción al inglés ya dice la unidad imperial
        nuevo.label = etiqueta
        return nuevo
    for m in (f"({unidad})", f" {unidad}"):
        if m in etiqueta:
            etiqueta = etiqueta.replace(m, m.replace(unidad, imp))
            break
    else:
        etiqueta = f"{etiqueta} ({imp})"
    nuevo.label = etiqueta
    return nuevo

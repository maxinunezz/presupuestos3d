from decimal import Decimal

from django import forms
from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.core.exceptions import ValidationError
from django.db.models import DecimalField, F, Q
from django.template.response import TemplateResponse
from django.utils import timezone
from django.utils.safestring import mark_safe
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from .models import (
    Aggregate,
    AggregateCategory,
    AjusteStock,
    Compra,
    CompraLine,
    CompraNotConfirmableError,
    Filament,
    StockMovement,
    StockTotals,
)
from moneda.servicios import mostrar
from moneda.unidades import cantidad_insumo, gramos, kilos, por_kg

# Los campos de cantidad/precio (DecimalField) aceptan tanto coma como punto
# para los decimales (ej: 8500,50 u 8500.50), en línea con el resto del admin
# que ya muestra los números al estilo argentino (coma decimal).
DECIMAL_LOCALIZE = {DecimalField: {"localize": True}}


def _money(value) -> str:
    """Formatea un monto al estilo argentino: 8.000,00"""
    value = Decimal(value or 0).quantize(Decimal("0.01"))
    entero, _, dec = f"{value:.2f}".partition(".")
    negativo = entero.startswith("-")
    entero = entero.lstrip("-")
    partes = []
    while len(entero) > 3:
        partes.insert(0, entero[-3:])
        entero = entero[:-3]
    partes.insert(0, entero)
    signo = "-" if negativo else ""
    return f"{signo}{'.'.join(partes)},{dec}"


def _num(value, decimals=2) -> str:
    """Formatea un número (kg, cantidades) al estilo argentino."""
    value = Decimal(value or 0).quantize(Decimal("1." + "0" * decimals))
    entero, _, dec = f"{value:.{decimals}f}".partition(".")
    partes = []
    while len(entero) > 3:
        partes.insert(0, entero[-3:])
        entero = entero[:-3]
    partes.insert(0, entero)
    return f"{'.'.join(partes)},{dec}"


class LowStockFilter(admin.SimpleListFilter):
    """Filtra los artículos cuyo stock está por debajo de su mínimo (>0)."""

    title = _("Bajo stock")
    parameter_name = "low_stock"

    # Nombre del campo de stock según el modelo (se setea en subclases).
    stock_field = None

    def lookups(self, request, model_admin):
        return (
            ("yes", _("Sí (por debajo del mínimo)")),
            ("no", _("No (stock OK)")),
        )

    def queryset(self, request, queryset):
        low = Q(min_stock__gt=0) & Q(**{f"{self.stock_field}__lt": F("min_stock")})
        if self.value() == "yes":
            return queryset.filter(low)
        if self.value() == "no":
            return queryset.exclude(low)
        return queryset


class FilamentLowStockFilter(LowStockFilter):
    stock_field = "stock_grams"


class AggregateLowStockFilter(LowStockFilter):
    stock_field = "stock_quantity"


def _stock_badge(is_low):
    """Devuelve un badge HTML rojo/verde según el estado de stock."""
    if is_low:
        return mark_safe(
            '<span style="color:#fff;background:#dc3545;border-radius:3px;'
            'padding:2px 7px;font-weight:bold;">&#9888; ' + gettext("Bajo") + "</span>"
        )
    return mark_safe(
        '<span style="color:#fff;background:#28a745;border-radius:3px;'
        'padding:2px 7px;">' + gettext("OK") + "</span>"
    )


@admin.register(Filament)
class FilamentAdmin(admin.ModelAdmin):
    # Ancho común de los campos numéricos angostos del listado (Costo por kg,
    # Stock disponible, Stock mínimo), para que queden todos parejos.
    NARROW_WIDTH = "90px"

    list_display = (
        "brand",
        "material_type",
        "color",
        "notes_display",
        "cost_per_kg",
        "stock_grams_display",
        "min_stock",
        "stock_status",
        "is_active",
    )
    list_filter = (FilamentLowStockFilter, "material_type", "brand", "is_active")
    search_fields = ("brand", "color", "notes")
    list_editable = ("cost_per_kg", "min_stock", "is_active")
    formfield_overrides = DECIMAL_LOCALIZE
    # El stock NO se edita a mano: solo cambia al confirmar una Compra. Así un
    # filamento creado desde el botón "+" de una compra arranca en 0 y recién
    # suma cuando la compra pasa a "Confirmada".
    readonly_fields = ("stock_actual",)
    exclude = ("stock_grams",)

    @admin.display(description=_("Stock disponible"))
    def stock_actual(self, obj):
        return gramos(obj.stock_grams, 2) if obj and obj.pk else "—"

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        formfield = super().formfield_for_dbfield(db_field, request, **kwargs)
        # Los inputs de "Costo por kg" y "Stock mínimo" en el listado
        # (list_editable) salen muy anchos por defecto; los angostamos.
        if db_field.name in ("cost_per_kg", "min_stock") and formfield is not None:
            # en inglés el costo va en US$/lb con 6 decimales (ver moneda/unidades.py): un poco más ancho
            ancho = "110px" if db_field.name == "cost_per_kg" else self.NARROW_WIDTH
            formfield.widget.attrs["style"] = f"width: {ancho};"
        return formfield

    @admin.display(description=_("Descripción"))
    def notes_display(self, obj):
        if not obj.notes:
            return "—"
        text = obj.notes.strip().splitlines()[0]
        return text if len(text) <= 40 else text[:37] + "…"

    @admin.display(description=_("Stock disponible"), ordering="stock_grams")
    def stock_grams_display(self, obj):
        # "Stock disponible" es de solo lectura (no list_editable), pero lo
        # angostamos igual que los inputs de al lado para que la fila no
        # quede tan ancha.
        return mark_safe(
            f'<span style="display:inline-block;width:{self.NARROW_WIDTH};">'
            f"{gramos(obj.stock_grams, 2)}</span>"
        )

    @admin.display(description=_("Estado stock"))
    def stock_status(self, obj):
        return _stock_badge(obj.is_low_stock)


@admin.register(AggregateCategory)
class AggregateCategoryAdmin(admin.ModelAdmin):
    """
    Categorías de agregado (Herraje, Packaging, Decoración, etc.). Antes eran
    opciones fijas en el código; ahora se agregan/editan acá mismo, sin tocar
    nada de programación. Borrar una categoría que ya tenga Agregados
    cargados está bloqueado para no perder esa clasificación: hay que
    reasignarlos primero a otra categoría.
    """

    list_display = ("nombre",)
    search_fields = ("nombre",)


@admin.register(Aggregate)
class AggregateAdmin(admin.ModelAdmin):
    # Mismo ancho angosto que usa FilamentAdmin para sus campos numéricos,
    # para que ambos listados queden con el mismo criterio visual.
    NARROW_WIDTH = FilamentAdmin.NARROW_WIDTH

    list_display = (
        "name",
        "category",
        "unit",
        "notes_display",
        "cost_per_unit",
        "stock_quantity_display",
        "min_stock",
        "stock_status",
        "is_active",
    )
    list_filter = (AggregateLowStockFilter, "category", "is_active")
    search_fields = ("name", "notes")
    list_editable = ("cost_per_unit", "min_stock", "is_active")
    formfield_overrides = DECIMAL_LOCALIZE
    autocomplete_fields = ("category",)
    # El stock NO se edita a mano: solo cambia al confirmar una Compra.
    readonly_fields = ("stock_quantity",)

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        formfield = super().formfield_for_dbfield(db_field, request, **kwargs)
        # Los inputs de "Costo por unidad" y "Stock mínimo" en el listado
        # (list_editable) salen muy anchos por defecto; los angostamos.
        if db_field.name in ("cost_per_unit", "min_stock") and formfield is not None:
            formfield.widget.attrs["style"] = f"width: {self.NARROW_WIDTH};"
        return formfield

    @admin.display(description=_("Descripción"))
    def notes_display(self, obj):
        if not obj.notes:
            return "—"
        text = obj.notes.strip().splitlines()[0]
        return text if len(text) <= 40 else text[:37] + "…"

    @admin.display(description=_("Stock disponible"), ordering="stock_quantity")
    def stock_quantity_display(self, obj):
        # "Stock disponible" es de solo lectura (no list_editable), pero lo
        # angostamos igual que los inputs de al lado para que la fila no
        # quede tan ancha.
        return mark_safe(
            f'<span style="display:inline-block;width:{self.NARROW_WIDTH};">'
            f"{obj.stock_quantity}</span>"
        )

    @admin.display(description=_("Estado stock"))
    def stock_status(self, obj):
        return _stock_badge(obj.is_low_stock)


@admin.register(StockTotals)
class StockTotalsAdmin(admin.ModelAdmin):
    """
    Página de solo lectura con totales de inventario. Buscador único que
    filtra filamentos y agregados a la vez, mostrando detalle y totales
    de peso/cantidad y dinero.
    """

    change_list_template = "admin/inventory/stock_totals.html"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        q = request.GET.get("q", "").strip()
        only = request.GET.get("only", "").strip()  # "", "filament" o "aggregate"

        filaments = Filament.objects.all()
        aggregates = Aggregate.objects.all()

        if q:
            filaments = filaments.filter(
                Q(brand__icontains=q)
                | Q(color__icontains=q)
                | Q(material_type__icontains=q)
            )
            aggregates = aggregates.filter(
                Q(name__icontains=q) | Q(category__nombre__icontains=q)
            )

        show_fil = only in ("", "filament")
        show_agg = only in ("", "aggregate")

        fil_rows = []
        fil_total_grams = Decimal("0")
        fil_total_money = Decimal("0")
        if show_fil:
            for f in filaments:
                value = (f.stock_grams * f.cost_per_gram).quantize(Decimal("0.01"))
                fil_total_grams += f.stock_grams
                fil_total_money += value
                fil_rows.append(
                    {
                        "name": f"{f.brand} {f.color}",
                        "brand": f.brand,
                        "material_type": f.get_material_type_display(),
                        "stock_kg": kilos(f.stock_grams / Decimal("1000")),
                        "cost_per_kg": por_kg(f.cost_per_kg),
                        "value": mostrar(value),
                    }
                )

        agg_rows = []
        agg_total_qty = Decimal("0")
        agg_total_money = Decimal("0")
        if show_agg:
            for a in aggregates:
                value = (a.stock_quantity * a.cost_per_unit).quantize(Decimal("0.01"))
                agg_total_qty += a.stock_quantity
                agg_total_money += value
                agg_rows.append(
                    {
                        "name": a.name,
                        "category": str(a.category),
                        "unit": a.get_unit_display(),
                        "stock_quantity": _num(a.stock_quantity),
                        "cost_per_unit": mostrar(a.cost_per_unit),
                        "value": mostrar(value),
                    }
                )

        context = {
            **self.admin_site.each_context(request),
            "title": gettext("Totales de inventario"),
            "query": q,
            "only": only,
            "fil_rows": fil_rows,
            "agg_rows": agg_rows,
            "fil_total_grams": _num(fil_total_grams),
            "fil_total_kg": kilos(fil_total_grams / Decimal("1000")),
            "fil_total_money": mostrar(fil_total_money),
            "agg_total_qty": _num(agg_total_qty),
            "agg_total_money": mostrar(agg_total_money),
            "grand_total_money": mostrar(fil_total_money + agg_total_money),
            "show_fil": show_fil,
            "show_agg": show_agg,
            **(extra_context or {}),
        }
        return TemplateResponse(request, self.change_list_template, context)


class CompraLineInline(admin.TabularInline):
    model = CompraLine
    extra = 1
    autocomplete_fields = ("filament", "aggregate")
    readonly_fields = ("unit_cost_display",)
    fields = ("filament", "aggregate", "quantity", "unit_price", "unit_cost_display")
    formfield_overrides = DECIMAL_LOCALIZE

    @admin.display(description=_("Costo unitario"))
    def unit_cost_display(self, obj):
        if not obj.pk:
            return "-"
        suffix = "/kg" if obj.filament_id else "/u"
        if obj.filament_id:
            return por_kg(obj.effective_unit_price)
        return f"{mostrar(obj.effective_unit_price)}{suffix}"

    def get_readonly_fields(self, request, obj=None):
        # Una compra confirmada no se puede editar (ya impactó el inventario).
        if obj and obj.status == Compra.Status.CONFIRMED:
            return ("filament", "aggregate", "quantity", "unit_price", "unit_cost_display")
        return self.readonly_fields


@admin.register(Compra)
class CompraAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "supplier",
        "status",
        "total_display",
        "created_at",
        "confirmed_at",
    )
    list_filter = ("status",)
    search_fields = ("supplier", "invoice_number", "notes")
    inlines = (CompraLineInline,)
    readonly_fields = ("totals_summary",)
    actions = ("confirm_compras",)

    fieldsets = (
        (None, {"fields": ("supplier", "invoice_number", "notes", "status")}),
        (_("Resumen"), {"fields": ("totals_summary", "confirmed_at")}),
    )

    def save_model(self, request, obj, form, change):
        # El impacto al inventario NUNCA ocurre mientras la compra está en
        # Borrador. Si el usuario eligió "Confirmada" en el desplegable de
        # estado, detectamos la transición acá pero NO marcamos la compra como
        # confirmada todavía: la dejamos en Borrador y disparamos confirm() en
        # save_related(), cuando las líneas ya están guardadas. Así el stock se
        # suma una sola vez y solo al confirmar.
        obj._confirm_on_save = False
        previous_status = (
            Compra.objects.filter(pk=obj.pk).values_list("status", flat=True).first()
            if obj.pk
            else None
        )
        if (
            obj.status == Compra.Status.CONFIRMED
            and previous_status != Compra.Status.CONFIRMED
        ):
            obj._confirm_on_save = True
            obj.status = Compra.Status.DRAFT
        super().save_model(request, obj, form, change)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        obj = form.instance
        if getattr(obj, "_confirm_on_save", False):
            try:
                obj.confirm()
            except CompraNotConfirmableError as exc:
                self.message_user(request, str(exc), level=messages.ERROR)
            else:
                self.message_user(
                    request,
                    gettext("Compra #%(pk)s confirmada: stock y precios actualizados.")
                    % {"pk": obj.pk},
                )

    @admin.display(description=_("Total"))
    def total_display(self, obj):
        return mostrar(obj.total)

    @admin.display(description=_("Resumen de la compra"))
    def totals_summary(self, obj):
        from django.utils.safestring import mark_safe

        if not obj.pk:
            return gettext("Guardá la compra y agregá líneas para ver el total.")
        rows = "".join(
            f"&nbsp;&nbsp;{line.item} × "
            f"{gramos(line.quantity, 2) if line.filament_id else line.quantity} "
            f"({por_kg(line.effective_unit_price) if line.filament_id else mostrar(line.effective_unit_price) + '/u'}): "
            f"{mostrar(line.line_cost)}<br>"
            for line in obj.lines.all()
        )
        estado = ""
        if obj.status == Compra.Status.DRAFT:
            estado = gettext(
                "<br><i>Borrador: todavía no impactó el inventario. Usá la acción "
                "“Confirmar compra” en la lista para sumar el stock.</i>"
            )
        no_lines = gettext("(sin líneas todavía)")
        total_label = gettext("TOTAL")
        return mark_safe(
            f"{rows or '&nbsp;&nbsp;' + no_lines + '<br>'}"
            f"&nbsp;&nbsp;<b>{total_label}: {mostrar(obj.total)}</b>{estado}"
        )

    @admin.action(description=_("Confirmar compra(s) seleccionadas (suma stock)"))
    def confirm_compras(self, request, queryset):
        for compra in queryset:
            try:
                compra.confirm()
            except CompraNotConfirmableError as exc:
                self.message_user(request, str(exc), level=messages.ERROR)
                continue
            self.message_user(
                request,
                gettext("Compra #%(pk)s confirmada: stock y precios actualizados.")
                % {"pk": compra.pk},
            )


@admin.register(StockMovement)
class StockMovementAdmin(admin.ModelAdmin):
    """
    Historial de auditoría de stock: se completa SOLO desde otros flujos
    (compras, producción, ajustes manuales, reversas de cancelación). Por eso
    es de solo lectura acá: si se pudiera cargar un movimiento a mano desde
    esta pantalla, quedaría en la lista pero NO cambiaría el stock real del
    filamento/agregado (nada acá toca `stock_grams`/`stock_quantity`), y el
    historial quedaría desincronizado sin que se note. Para corregir stock a
    mano hay que usar "Ajustes manuales de stock", que sí aplica el cambio.
    """

    list_display = (
        "created_at",
        "item",
        "cantidad",
        "reason",
        "origen",
        "note",
    )
    list_filter = ("reason",)
    formfield_overrides = DECIMAL_LOCALIZE

    @admin.display(description=_("Cantidad"), ordering="quantity")
    def cantidad(self, obj):
        # filamento en gramos (onzas en inglés); agregados según su unidad
        if obj.filament_id:
            return gramos(obj.quantity, 2)
        if obj.aggregate_id:
            return cantidad_insumo(obj.quantity, obj.aggregate.unit)
        return obj.quantity

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        # Solo se puede corregir la FECHA (no toca el stock real); el resto
        # del movimiento queda de solo lectura.
        return True

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in self.model._meta.fields if f.name != "created_at"]

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        messages.info(
            request,
            gettext(
                'Esto es solo un historial: se completa solo (compras, '
                'producción, ajustes, cancelaciones). No se puede cargar ni '
                'editar nada acá porque no cambiaría el stock real. Para '
                'corregir el stock a mano, usá "Ajustes manuales de stock".'
            ),
        )
        return super().changelist_view(request, extra_context)

    @admin.display(description=_("Ítem"))
    def item(self, obj):
        return obj.filament or obj.aggregate

    @admin.display(description=_("Origen"))
    def origen(self, obj):
        return obj.related_presupuesto or "—"


class AjusteStockForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "created_at" in self.fields:
            # Opcional: vacío = ahora. Sirve para cargar un ajuste con fecha pasada.
            self.fields["created_at"].required = False
            self.fields["created_at"].help_text = _(
                "Fecha del ajuste. Si la dejás vacía se usa el momento actual."
            )

    class Meta:
        model = AjusteStock
        fields = ("filament", "aggregate", "quantity", "note", "created_at")
        help_texts = {
            "filament": _("Elegí el filamento a ajustar (o un agregado, no ambos)."),
            "aggregate": _("Elegí el agregado a ajustar (o un filamento, no ambos)."),
            "quantity": _(
                "Cantidad a ajustar. POSITIVO suma al stock, NEGATIVO resta. "
                "Filamento: SIEMPRE en GRAMOS (no en kg; ej: 500 = medio kilo). "
                "Agregado: en la unidad que tenga cargada (ver su campo Unidad: "
                "Unidad, Par, Metro o Gramo). "
                "Los decimales pueden ir con coma o con punto (12,5 o 12.5). "
                "Ej: 500 agrega 500 g; -200 quita 200 g. "
                "Si querés dejar el stock en un valor exacto, fijate cuánto hay "
                "hoy y poné la diferencia."
            ),
            "note": _(
                "Motivo del ajuste (ej: conteo físico, rotura, sobrante de "
                "impresión, carga inicial de stock)."
            ),
        }

    def clean(self):
        cleaned = super().clean()
        filament = cleaned.get("filament")
        aggregate = cleaned.get("aggregate")
        if bool(filament) == bool(aggregate):
            raise ValidationError(
                gettext(
                    "Elegí exactamente un artículo: un Filamento o un Agregado "
                    "(no ambos, no ninguno)."
                )
            )
        if not cleaned.get("quantity"):
            raise ValidationError(gettext("Ingresá una cantidad distinta de cero."))
        if "created_at" in self.fields and not cleaned.get("created_at"):
            cleaned["created_at"] = timezone.now()
        return cleaned


@admin.register(AjusteStock)
class AjusteStockAdmin(admin.ModelAdmin):
    """
    Ajuste manual de stock. Cada alta aplica la diferencia al stock del
    artículo y queda registrada como un movimiento (motivo Ajuste manual).
    Es solo de alta: los ajustes no se editan ni se borran, para no
    descuadrar el stock contra el historial.
    """

    form = AjusteStockForm
    autocomplete_fields = ("filament", "aggregate")
    list_display = ("created_at", "item", "quantity", "stock_resultante", "note")
    readonly_fields = ("created_at",)
    formfield_overrides = DECIMAL_LOCALIZE

    @admin.display(description=_("Ítem"))
    def item(self, obj):
        return obj.filament or obj.aggregate

    @admin.display(description=_("Stock luego del ajuste"))
    def stock_resultante(self, obj):
        if obj.filament_id:
            return gramos(obj.filament.stock_grams, 2)
        if obj.aggregate_id:
            return _num(obj.aggregate.stock_quantity)
        return "—"

    def get_queryset(self, request):
        # Esta sección lista solo los ajustes manuales, no los demás movimientos.
        return super().get_queryset(request).filter(
            reason=StockMovement.Reason.MANUAL_ADJUSTMENT
        )

    def has_change_permission(self, request, obj=None):
        # Un ajuste ya hecho solo permite corregir su FECHA: cantidad y
        # artículo quedan de solo lectura (re-aplicar la diferencia
        # descuadraría el stock). Ver get_readonly_fields / save_model.
        return True

    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            return ()
        return [f.name for f in self.model._meta.fields if f.name != "created_at"]

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        # Motivo fijo y aplicación de la diferencia al stock del artículo,
        # cappeada en 0 (el stock nunca queda negativo).
        if change:
            # Edición de un ajuste existente: solo cambia la fecha.
            super().save_model(request, obj, form, change)
            return
        obj.reason = StockMovement.Reason.MANUAL_ADJUSTMENT
        delta = obj.quantity
        if obj.filament_id:
            fil = obj.filament
            fil.stock_grams = max(Decimal("0"), fil.stock_grams + delta)
            fil.save(update_fields=["stock_grams", "updated_at"])
            resultante = fil.stock_grams
            unidad = "g"
        else:
            agg = obj.aggregate
            agg.stock_quantity = max(Decimal("0"), agg.stock_quantity + delta)
            agg.save(update_fields=["stock_quantity", "updated_at"])
            resultante = agg.stock_quantity
            unidad = "u"
        super().save_model(request, obj, form, change)
        self.message_user(
            request,
            gettext("Stock ajustado en %(delta)s%(unidad)s. Nuevo stock: %(resultante)s %(unidad)s.")
            % {"delta": delta, "unidad": unidad, "resultante": _num(resultante)},
        )


# ---------------------------------------------------------------------------
# Usuarios del admin (Django auth). No es un modelo de este dominio, pero acá
# no hay una app dedicada a "cuentas" y esto tiene que vivir en algún admin.py.
# ---------------------------------------------------------------------------

User = get_user_model()
admin.site.unregister(User)


@admin.register(User)
class UsuarioAdmin(DjangoUserAdmin):
    """
    El admin de usuarios de Django, con un ajuste para que dar de alta a
    alguien (ej. un socio o empleado) no falle en silencio: el formulario
    rápido de alta solo pide usuario y contraseña, y por default el usuario
    queda SIN "Es staff" (sin poder entrar al admin). El error que se ve en
    ese caso es idéntico al de una contraseña mal escrita ("usuario o
    contraseña incorrectos"), así que es casi imposible de diagnosticar para
    alguien no técnico. Acá lo resolvemos de dos formas:
    1. Al crear un usuario nuevo, "Es staff" queda tildado automáticamente.
    2. El formulario de alta explica en texto plano qué falta hacer si además
       necesita los mismos permisos que un superusuario.
    """

    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("username", "password1", "password2"),
                "description": _(
                    "Al guardar, este usuario ya va a poder entrar al admin "
                    '(queda con "Es staff" tildado automáticamente). Si además '
                    "necesitás que vea y pueda editar todo igual que vos, "
                    "abrilo de nuevo después de crearlo y tildá también "
                    '"Es superusuario" (en la sección "Permisos").'
                ),
            },
        ),
    )

    def save_model(self, request, obj, form, change):
        creating = not change
        if creating and not obj.is_staff:
            obj.is_staff = True
        super().save_model(request, obj, form, change)
        if creating:
            self.message_user(
                request,
                gettext(
                    "Usuario '%(user)s' creado con acceso al admin (\"Es "
                    "staff\" tildado automáticamente). Si necesita los mismos "
                    "permisos que vos, abrilo de nuevo y tildá también \"Es "
                    "superusuario\"."
                )
                % {"user": obj.get_username()},
            )

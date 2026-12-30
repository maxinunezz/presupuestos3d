from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.db.models import DecimalField
from django.forms.models import BaseInlineFormSet
from django.http import HttpResponse
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe
from django.utils.translation import gettext, gettext_lazy as _

from config.formatting import format_hours
from production.models import HistorialImpresion, ProductionJob

from .ecommerce_metrics import available_brands, build_ecommerce_metrics
from .ecommerce_metrics import template_context as ecommerce_template_context
from .metrics import PERIODS, build_metrics, export_xlsx, template_context
from .models import (
    GANANCIA_OBJETIVO_DIRECTA,
    CanalCargoFijoTramo,
    CanalVenta,
    Cliente,
    DisenoNoListoError,
    HistorialPedidoProducido,
    Metricas,
    MetricasVentas,
    PagoPresupuesto,
    PanelCostos,
    PanelVentas,
    PedidoOnline,
    Pieza,
    PiezaFilamentLine,
    Presupuesto,
    PresupuestoItem,
    PresupuestoNotApprovableError,
    RegistroAgente,
    Producto,
    ProductoAggregateLine,
    ProductoCanalPrecio,
    ProductoPieza,
    Socio,
    StockPiezas,
    StockProductos,
    VentasEcommerce,
)
from .pdf import (
    format_money,
    metrics_pdf_filename,
    presupuesto_pdf_filename,
    render_metrics_pdf,
    render_presupuesto_pdf,
)
from moneda.servicios import mostrar
from moneda.unidades import gramos, por_g

# Los campos de cantidad/precio (DecimalField) aceptan tanto coma como punto
# para los decimales (ej: 8500,50 u 8500.50).
DECIMAL_LOCALIZE = {DecimalField: {"localize": True}}


class HorasMinutosWidget(forms.MultiWidget):
    """Dos casilleros numéricos (horas / minutos) en vez de un campo de texto
    libre, para cargar el tiempo de impresión tal cual lo separa el
    laminador. Ver TiempoImpresionField."""

    template_name = "budgets/widgets/horas_minutos.html"

    class Media:
        css = {"all": ("budgets/horas_minutos_widget.css",)}

    def __init__(self, attrs=None):
        widgets = (
            forms.NumberInput(attrs={"min": 0, "class": "hm-input", "placeholder": "0"}),
            forms.NumberInput(attrs={"min": 0, "max": 59, "class": "hm-input", "placeholder": "0"}),
        )
        super().__init__(widgets, attrs)

    def decompress(self, value):
        # `value` llega como el Decimal crudo del modelo (minutos totales).
        if value in (None, ""):
            return [None, None]
        minutos_totales = Decimal(value)
        horas, minutos = divmod(minutos_totales, Decimal("60"))
        return [int(horas), int(minutos)]


class TiempoImpresionField(forms.MultiValueField):
    """Carga el tiempo de impresión en dos casilleros, horas y minutos (tal
    cual lo separa el laminador), y lo guarda en el modelo como minutos
    totales (Decimal), igual que siempre — este campo solo convierte en los
    dos sentidos al mostrar y al guardar."""

    widget = HorasMinutosWidget

    def __init__(self, **kwargs):
        fields = (
            forms.IntegerField(
                required=False,
                min_value=0,
                error_messages={"invalid": _("Las horas tienen que ser un número entero.")},
            ),
            forms.IntegerField(
                required=False,
                min_value=0,
                max_value=59,
                error_messages={
                    "invalid": _("Los minutos tienen que ser un número entero."),
                    "max_value": _("Los minutos van de 0 a 59 (la hora de más va en el casillero de horas)."),
                },
            ),
        )
        super().__init__(fields=fields, require_all_fields=False, **kwargs)

    def compress(self, data_list):
        if not data_list:
            return None
        horas, minutos = data_list
        return (Decimal(horas or 0) * Decimal("60") + Decimal(minutos or 0)).quantize(Decimal("0.01"))


class TiempoImpresionAdminMixin:
    """Hace que el campo `print_time_minutes` de Pieza se cargue con dos
    casilleros (horas / minutos) en vez de minutos sueltos (ver
    TiempoImpresionField). Lo comparten PiezaAdmin y StockPiezasAdmin porque
    ambos exponen ese campo en su form."""

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        if db_field.name == "print_time_minutes":
            return TiempoImpresionField(
                label=db_field.verbose_name,
                help_text=_(
                    "Cargá el tiempo que tira el laminador separado en horas "
                    "y minutos — se convierte solo a minutos."
                ),
                required=not db_field.blank,
            )
        return super().formfield_for_dbfield(db_field, request, **kwargs)


# ===========================================================================
#  COSTEO DE PRODUCTOS
# ===========================================================================


class PiezaFilamentLineFormSet(BaseInlineFormSet):
    """Valida la relación entre 'Necesita AMS (multicolor)' y la cantidad de
    líneas de filamento cargadas: con AMS hacen falta 2 o más (varios
    colores); sin AMS no puede haber más de una."""

    def clean(self):
        super().clean()
        lineas_cargadas = 0
        for form in self.forms:
            if not hasattr(form, "cleaned_data"):
                continue
            if form.cleaned_data.get("DELETE"):
                continue
            if form.cleaned_data.get("filament"):
                lineas_cargadas += 1

        requires_ams = getattr(self.instance, "requires_ams", False)
        if requires_ams and lineas_cargadas < 2:
            raise ValidationError(
                gettext(
                    "Esta pieza tiene marcado 'Necesita AMS (multicolor)': "
                    "cargá al menos 2 líneas de filamento (una por color)."
                )
            )
        if not requires_ams and lineas_cargadas > 1:
            raise ValidationError(
                gettext(
                    "Para cargar más de una línea de filamento primero tenés "
                    "que marcar 'Necesita AMS (multicolor)'."
                )
            )


class PiezaFilamentLineInline(admin.TabularInline):
    """El costo por gramo casi nunca hay que tocarlo a mano: si se deja
    vacío, se congela solo con el precio actual del filamento (ver
    Filament.cost_per_gram) al guardar. Solo completarlo a mano para forzar
    un precio distinto del que figura en Inventario (ej: un lote comprado
    más caro). La columna "Precio actual del filamento" es de referencia
    (no se guarda), para no confundirse con el campo editable de al lado."""

    model = PiezaFilamentLine
    formset = PiezaFilamentLineFormSet
    extra = 1
    autocomplete_fields = ("filament",)
    readonly_fields = ("precio_actual_display", "line_cost_display")
    formfield_overrides = DECIMAL_LOCALIZE
    fields = (
        "filament",
        "grams_used",
        "precio_actual_display",
        "unit_cost",
        "line_cost_display",
    )

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        if db_field.name == "unit_cost" and field is not None:
            field.widget.attrs["placeholder"] = gettext(
                "Vacío = precio actual del filamento"
            )
        return field

    @admin.display(description=_("Precio actual del filamento (referencia)"))
    def precio_actual_display(self, obj):
        if not obj or not obj.filament_id:
            return "-"
        return por_g(obj.filament.cost_per_gram)

    @admin.display(description=_("Costo de línea (por corrida)"))
    def line_cost_display(self, obj):
        return mostrar(obj.line_cost) if obj and obj.pk else "-"


class ProductoPiezaInline(admin.TabularInline):
    """Piezas que componen el producto. El campo 'Pieza' es un buscador de
    TODO el catálogo de piezas ya cargadas (autocomplete): podés elegir una
    que ya exista en otro producto (se comparte el mismo stock y la misma
    línea de filamento — un cambio ahí impacta en TODOS los productos que la
    usan) o tocar el ícono "+" para crear una pieza nueva sin salir de esta
    pantalla. El filamento de una pieza se carga entrando a ella (ícono de
    lápiz, una vez guardada)."""

    model = ProductoPieza
    extra = 0
    autocomplete_fields = ("pieza",)
    formfield_overrides = DECIMAL_LOCALIZE
    fields = ("pieza", "units_needed", "order", "resumen")
    readonly_fields = ("resumen",)

    @admin.display(description=_("Por este producto (corridas · gramos · horas)"))
    def resumen(self, obj):
        if not obj.pk:
            return gettext(
                "Guardá el producto para ver el cálculo de esta pieza."
            )
        return gettext("%(runs)s corrida/s · %(grams)s · %(hours)s") % {
            "runs": obj.gcode_runs,
            "grams": gramos(obj.filament_grams, 2),
            "hours": format_hours(obj.machine_hours),
        }


class ProductoPiezaUsoInline(admin.TabularInline):
    """Solo lectura: en qué productos se usa esta pieza y cuántas unidades
    lleva cada uno. Para agregar o quitar un producto que usa esta pieza se
    trabaja desde el inline 'Piezas' de ESE producto (ProductoPiezaInline),
    no desde acá."""

    model = ProductoPieza
    fk_name = "pieza"
    extra = 0
    can_delete = False
    fields = ("producto", "units_needed")
    readonly_fields = ("producto", "units_needed")
    verbose_name = _("Producto que usa esta pieza")
    verbose_name_plural = _("Productos que usan esta pieza")

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Pieza)
class PiezaAdmin(TiempoImpresionAdminMixin, admin.ModelAdmin):
    """Catálogo de piezas físicas reutilizables entre productos: se carga una
    pieza UNA sola vez (nombre, filamento, tiempo de impresión) y después se
    la puede elegir, buscándola por nombre, desde el inline 'Piezas' de
    cualquier Producto en vez de crearla de nuevo. El stock y las líneas de
    filamento son compartidos: cambiarlos acá impacta en TODOS los productos
    que usan esta pieza (ver columna 'Usada en')."""

    list_display = (
        "name",
        "productos_display",
        "pieces_per_gcode",
        "requires_ams",
        "stock_quantity",
    )
    list_filter = ("requires_ams",)
    search_fields = ("name",)
    inlines = (ProductoPiezaUsoInline, PiezaFilamentLineInline)
    formfield_overrides = DECIMAL_LOCALIZE
    fields = (
        "name",
        "pieces_per_gcode",
        "print_time_minutes",
        "requires_ams",
        "stock_quantity",
        "resumen",
    )
    readonly_fields = ("resumen",)

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("producto_piezas__producto")

    @admin.display(description=_("Usada en"))
    def productos_display(self, obj):
        nombres = [pp.producto.name for pp in obj.producto_piezas.all()]
        return ", ".join(nombres) if nombres else gettext("(sin usar todavía)")

    @admin.display(description=_("Cálculo de la pieza"))
    def resumen(self, obj):
        if not obj.pk:
            return gettext("Guardá la pieza y agregá su filamento para ver el cálculo.")
        ams = gettext("Sí") if obj.requires_ams else gettext("No")
        return mark_safe(
            "<b>" + gettext("Por UNA corrida de gcode:") + "</b><br>"
            "&nbsp;&nbsp;" + gettext("Piezas por corrida:") + f" {obj.pieces_per_gcode}<br>"
            "&nbsp;&nbsp;" + gettext("Filamento:") + f" {obj.filament_grams_per_run} g<br>"
            "&nbsp;&nbsp;" + gettext("Horas de máquina:") + f" {format_hours(obj.machine_hours_per_run)}<br>"
            "&nbsp;&nbsp;" + gettext("Costo de filamento:") + f" ${obj.material_cost_per_run}<br>"
            "&nbsp;&nbsp;" + gettext("Necesita AMS:") + f" {ams}"
        )


@admin.register(StockPiezas)
class StockPiezasAdmin(TiempoImpresionAdminMixin, admin.ModelAdmin):
    """Stock de piezas ya impresas: pool COMPARTIDO entre todos los productos
    que usan cada pieza. Sube solo cuando un trabajo se imprime con sobrante
    de gcode y baja al aprobar pedidos que las usan. Podés ajustar el stock a
    mano acá si hace falta.

    También sirve como pantalla principal para terminar de cargar una pieza
    después de costear un producto: entrando a una fila (no desde el listado
    editable) se ve el form completo, con el inline de filamento incluido
    (igual que 'Piezas')."""

    list_display = ("name", "productos_display", "requires_ams", "stock_quantity", "created_at")
    list_filter = ("requires_ams",)
    search_fields = ("name",)
    list_editable = ("stock_quantity",)
    # Por defecto alfabético por nombre; hacé clic en "Agregada el" para
    # ordenar por fecha en que se agregó la pieza.
    ordering = ("name",)
    inlines = (PiezaFilamentLineInline,)
    formfield_overrides = DECIMAL_LOCALIZE
    fields = (
        "name",
        "pieces_per_gcode",
        "print_time_minutes",
        "requires_ams",
        "stock_quantity",
        "resumen",
    )
    readonly_fields = ("resumen",)

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("producto_piezas__producto")

    @admin.display(description=_("Usada en"))
    def productos_display(self, obj):
        nombres = [pp.producto.name for pp in obj.producto_piezas.all()]
        return ", ".join(nombres) if nombres else gettext("(sin usar todavía)")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description=_("Cálculo de la pieza"))
    def resumen(self, obj):
        if not obj.pk:
            return gettext("Guardá la pieza y agregá su filamento para ver el cálculo.")
        ams = gettext("Sí") if obj.requires_ams else gettext("No")
        return mark_safe(
            "<b>" + gettext("Por UNA corrida de gcode:") + "</b><br>"
            "&nbsp;&nbsp;" + gettext("Piezas por corrida:") + f" {obj.pieces_per_gcode}<br>"
            "&nbsp;&nbsp;" + gettext("Filamento:") + f" {obj.filament_grams_per_run} g<br>"
            "&nbsp;&nbsp;" + gettext("Horas de máquina:") + f" {format_hours(obj.machine_hours_per_run)}<br>"
            "&nbsp;&nbsp;" + gettext("Costo de filamento:") + f" ${obj.material_cost_per_run}<br>"
            "&nbsp;&nbsp;" + gettext("Necesita AMS:") + f" {ams}"
        )


@admin.register(StockProductos)
class StockProductosAdmin(admin.ModelAdmin):
    """Stock de productos terminados (armados y listos para entregar sin
    imprimir). Sube al completar un pedido marcado 'para reponer stock' y se
    controla contra el stock mínimo. Podés ajustar el stock a mano acá."""

    list_display = (
        "name",
        "stock_quantity",
        "min_stock",
        "estado_stock",
        "a_reponer",
    )
    list_filter = ("is_active",)
    search_fields = ("name",)
    list_editable = ("stock_quantity", "min_stock")
    ordering = ("name",)

    def get_queryset(self, request):
        return super().get_queryset(request).filter(is_active=True)

    @admin.display(description=_("Estado"))
    def estado_stock(self, obj):
        if obj.min_stock <= 0:
            return gettext("Sin mínimo")
        if obj.is_low_stock:
            return mark_safe(
                '<b style="color:#b3261e">⚠ ' + gettext("Bajo mínimo") + "</b>"
            )
        return "OK"

    @admin.display(description=_("Faltan para el mínimo"))
    def a_reponer(self, obj):
        return obj.stock_to_make or "—"

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PanelVentas)
class PanelVentasAdmin(admin.ModelAdmin):
    """
    Panel de ventas: todos los presupuestos ya aprobados (no cancelados ni
    pedidos para reponer stock interno), con su estado de cobro y método de
    pago, más el detalle de producto/costos/beneficio de cada pedido (pensado
    para reemplazar la planilla de ventas en Excel). Es de solo consulta salvo
    estado de cobro y método de pago, que se pueden editar acá mismo desde el
    listado. El resto del pedido (ítems, producción, etc.) se sigue editando
    desde Presupuestos.

    Cuando el pedido tiene un solo producto (el caso más común), "Producto",
    "Cant." y "$ / U" muestran ese ítem puntual, igual que una fila de la
    planilla vieja. Con varios productos en el mismo pedido se resumen (ver
    `producto_display`) y el resto de las columnas de costo/beneficio suman
    todos los ítems del pedido.
    """

    list_display = (
        "id",
        "client_name",
        "producto_display",
        "cantidad_display",
        "precio_unitario_display",
        "total_display",
        "approved_at_display",
        "status",
        "estado_venta",
        "medio_pago",
        "fecha_cobro",
        "beneficio_display",
        "material_display",
        "labor_display",
        "machine_display",
        "extras_display",
    )
    list_filter = ("estado_venta", "medio_pago", "status")
    search_fields = ("client_name", "description", "items__producto__name")
    # Autoguardado del listado (04/12/2026): estos cambios piden confirmación antes de guardarse.
    autoguardado_confirmar = {"estado_venta": {
        "PAGADO": _("Cambia el estado de cobro de la venta: puede mover la caja y las métricas."),
    }}
    list_editable = ("estado_venta", "medio_pago", "fecha_cobro")
    ordering = ("-approved_at",)
    change_list_template = "admin/budgets/panel_ventas_change_list.html"

    class Media:
        # Son muchas columnas (producto, costos, beneficio...) y el changelist
        # nativo las renderiza anchas por default; este CSS las achica para
        # que entren sin scroll horizontal (ver budgets/panel_ventas.css).
        # El mismo archivo trae los estilos del resumen de Cobros de abajo.
        css = {"all": ("budgets/panel_ventas.css",)}

    def changelist_view(self, request, extra_context=None):
        # Resumen de Cobros (cobrado/pendiente, por estado de cobro y por
        # método de pago) sobre el mismo listado que se ve en pantalla: vive
        # acá (y no en el Panel de ventas de Métricas) porque el estado de
        # cobro/método de pago se cargan y editan en este mismo listado, y
        # porque el enfoque de Métricas es puramente comercial (sin cobros).
        # Respeta los filtros/búsqueda aplicados: si el dueño filtra por
        # "Pendiente de pago", el resumen también queda acotado a eso.
        response = super().changelist_view(request, extra_context=extra_context)
        cl = getattr(response, "context_data", {}).get("cl") if hasattr(response, "context_data") else None
        if cl is not None:
            response.context_data["cobros"] = self._cobros_summary(cl.queryset)
        return response

    def _cobros_summary(self, queryset):
        presupuestos = list(queryset)
        facturacion = sum((p.total for p in presupuestos), Decimal("0"))
        cobrado = sum(
            (p.total for p in presupuestos if p.estado_venta == Presupuesto.EstadoVenta.PAGADO),
            Decimal("0"),
        )
        por_estado = []
        for value, label in Presupuesto.EstadoVenta.choices:
            ps = [p for p in presupuestos if p.estado_venta == value]
            if not ps:
                continue
            por_estado.append(
                {
                    "label": label,
                    "count": len(ps),
                    "total": mostrar(sum((p.total for p in ps), Decimal('0'))),
                }
            )
        por_medio = []
        medio_choices = list(Presupuesto.MedioPago.choices) + [("", gettext("Sin especificar"))]
        for value, label in medio_choices:
            ps = [p for p in presupuestos if p.medio_pago == value]
            if not ps:
                continue
            por_medio.append(
                {
                    "label": label,
                    "count": len(ps),
                    "total": mostrar(sum((p.total for p in ps), Decimal('0'))),
                }
            )
        return {
            "total_cobrado": mostrar(cobrado),
            "total_pendiente": mostrar(facturacion - cobrado),
            "por_estado": por_estado,
            "por_medio": por_medio,
        }

    fields = (
        "client_name",
        "para_stock",
        "status",
        "approved_at_display",
        "producto_display",
        "cantidad_display",
        "precio_unitario_display",
        "total_display",
        "beneficio_display",
        "material_display",
        "labor_display",
        "machine_display",
        "extras_display",
        "estado_venta",
        "medio_pago",
        "observaciones_display",
    )
    readonly_fields = (
        "client_name",
        "para_stock",
        "status",
        "approved_at_display",
        "producto_display",
        "cantidad_display",
        "precio_unitario_display",
        "total_display",
        "beneficio_display",
        "material_display",
        "labor_display",
        "machine_display",
        "extras_display",
        "observaciones_display",
    )

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .filter(approved_at__isnull=False)
            .exclude(status=Presupuesto.Status.CANCELLED)
            .exclude(para_stock=True)
            .prefetch_related(
                "items__producto__producto_piezas__pieza__filament_lines__filament",
                "items__producto__aggregate_lines__aggregate",
            )
        )

    @admin.display(description=_("Total pedido"))
    def total_display(self, obj):
        return mostrar(obj.total)

    @admin.display(description=_("Producto"))
    def producto_display(self, obj):
        items = list(obj.items.all())
        if not items:
            return "—"
        if len(items) == 1:
            return str(items[0].producto)
        return gettext("%(n)d productos") % {"n": len(items)}

    @admin.display(description=_("Cant."))
    def cantidad_display(self, obj):
        items = list(obj.items.all())
        return sum(item.quantity for item in items) if items else "—"

    @admin.display(description=_("$ / U"))
    def precio_unitario_display(self, obj):
        items = list(obj.items.all())
        if len(items) == 1:
            return mostrar(items[0].effective_unit_price)
        return "—"

    @admin.display(description=_("Aprobado el"), ordering="approved_at")
    def approved_at_display(self, obj):
        # Formato corto dd/mm/aaaa a las HH:MM en vez del formato largo default
        # del admin (ej. "30 de septiembre de 2026 a las 12:18"): con la fecha
        # completa a la vista, la columna "Mes" (aparte) quedaba redundante y
        # se sacó del listado.
        if not obj.approved_at:
            return "—"
        dt = timezone.localtime(obj.approved_at)
        return gettext("%(date)s a las %(time)s") % {
            "date": dt.strftime("%d/%m/%Y"),
            "time": dt.strftime("%H:%M"),
        }

    @admin.display(description=_("Beneficio"))
    def beneficio_display(self, obj):
        return mostrar(obj.profit_total)

    def _costo_componente(self, obj, campo):
        """Suma, sobre todos los ítems del pedido, un componente del costo
        promedio de producción (mismo costo que usa `line_profit`)."""
        total = Decimal("0")
        for item in obj.items.all():
            p = item.producto
            if campo == "material":
                unit = p.material_cost_avg + p.material_waste_cost_avg
            elif campo == "labor":
                unit = p.labor_cost
            elif campo == "machine":
                unit = p.machine_cost_avg
            else:  # extras (agregados)
                unit = p.aggregate_cost
            total += unit * item.quantity
        return total

    @admin.display(description=_("Material"))
    def material_display(self, obj):
        return mostrar(self._costo_componente(obj, 'material'))

    @admin.display(description=_("Mano de obra"))
    def labor_display(self, obj):
        return mostrar(self._costo_componente(obj, 'labor'))

    @admin.display(description=_("Máquina"))
    def machine_display(self, obj):
        return mostrar(self._costo_componente(obj, 'machine'))

    @admin.display(description=_("Extras (agregados)"))
    def extras_display(self, obj):
        return mostrar(self._costo_componente(obj, 'extras'))

    @admin.display(description=_("Observaciones"))
    def observaciones_display(self, obj):
        return obj.description or "—"

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ProductoAggregateLineInline(admin.TabularInline):
    model = ProductoAggregateLine
    extra = 0
    autocomplete_fields = ("aggregate",)
    readonly_fields = ("line_cost_display",)
    formfield_overrides = DECIMAL_LOCALIZE
    fields = ("aggregate", "quantity", "unit_cost", "line_cost_display")

    @admin.display(description=_("Costo de línea"))
    def line_cost_display(self, obj):
        return mostrar(obj.line_cost) if obj.pk else "-"


# Semáforo del precio recomendado (30/12/2026): verde llega a la ganancia objetivo, amarillo está a
# menos de 15 puntos, rojo más lejos o vendiendo a pérdida (ver `models.estado_ganancia`).
_COLORES_GANANCIA = {  # (texto, fondo): fondos llenos para que se lean igual en modo claro y oscuro
    "ok": ("#ffffff", "#1e7e34"),
    "cerca": ("#1a1a1a", "#f2b400"),
    "bajo": ("#ffffff", "#c62828"),
}


def _chip_ganancia(texto, estado):
    color, fondo = _COLORES_GANANCIA.get(estado, ("inherit", "transparent"))
    return format_html(
        '<span style="color:{};background:{};padding:1px 7px;border-radius:4px;font-weight:600">{}</span>',
        color, fondo, texto,
    )


def _pct(valor):
    """65.00 → '65', 35.50 → '35,5' (para mostrar porcentajes sin ceros de más)."""
    txt = f"{Decimal(valor).normalize():f}"
    return txt.replace(".", ",")


class ProductoCanalPrecioInline(admin.TabularInline):
    """Gastos de venta y precio por canal (Mercado Libre, página web, etc.)
    de un producto. Las filas se crean solas -una por canal activo- al
    guardar el producto o al dar de alta un canal nuevo (ver
    `Producto.save()` / `CanalVenta.save()`); acá se pueden pisar, por
    producto, el precio de venta, el costo de envío, la comisión, el cargo
    fijo y/u otros costos variables de ESTE producto en ese canal. Todos
    vacíos por default = se usa el valor general del canal."""

    model = ProductoCanalPrecio
    verbose_name = _("canal de venta")
    verbose_name_plural = _("Gastos de venta y precio por canal")
    extra = 0
    formfield_overrides = DECIMAL_LOCALIZE
    fields = (
        "canal",
        "sale_price",
        "recomendado_display",
        "costo_envio_override",
        "comision_override",
        "costo_fijo_override",
        "otros_costos_override",
        "gastos_de_venta_display",
        "ganancia_neta_display",
        "margen_neto_display",
        "notas",
    )
    readonly_fields = (
        "recomendado_display",
        "gastos_de_venta_display",
        "ganancia_neta_display",
        "margen_neto_display",
    )

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("canal").prefetch_related("canal__tramos_cargo_fijo")

    @admin.display(description=_("Precio recomendado"))
    def recomendado_display(self, obj):
        if not obj.pk:
            return "-"
        objetivo = _pct(obj.ganancia_objetivo)
        if obj.objetivo_imposible:
            return gettext("Este canal se lleva demasiado: ningún precio deja %(n)s %%") % {"n": objetivo}
        precio = obj.precio_recomendado
        if precio is None:
            return "-"
        return format_html("<b>{}</b> <span class=\"help\">({} %)</span>", mostrar(precio, 0), objetivo)

    @admin.display(description=_("Gastos de venta"))
    def gastos_de_venta_display(self, obj):
        return mostrar(obj.gastos_de_venta) if obj.pk else "-"

    @admin.display(description=_("Ganancia neta"))
    def ganancia_neta_display(self, obj):
        return mostrar(obj.ganancia_neta) if obj.pk else "-"

    @admin.display(description=_("Margen neto"))
    def margen_neto_display(self, obj):
        if not obj.pk:
            return "-"
        return _chip_ganancia(f"{obj.margen_neto_percent}%", obj.estado_ganancia)


class CanalCargoFijoTramoInline(admin.TabularInline):
    """Tramos de cargo fijo por precio para este canal (ej: Mercado Libre
    cobra un cargo fijo distinto según el precio de venta). Si se cargan
    tramos acá, `ProductoCanalPrecio.costo_fijo_efectivo` usa el tramo que
    matchea el precio de cada producto en vez del 'Cargo fijo por venta
    (default)' de más arriba — ver `CanalVenta.cargo_fijo_para_precio()`."""

    model = CanalCargoFijoTramo
    extra = 0
    formfield_overrides = DECIMAL_LOCALIZE
    fields = ("precio_desde", "precio_hasta", "cargo_fijo")
    ordering = ("precio_desde",)


@admin.register(CanalVenta)
class CanalVentaAdmin(admin.ModelAdmin):
    list_display = (
        "nombre",
        "comision_percent",
        "costo_fijo",
        "costo_envio",
        "otros_costos_percent",
        "ganancia_objetivo_percent",
        "is_active",
        "order",
    )
    list_editable = (
        "comision_percent",
        "costo_fijo",
        "costo_envio",
        "otros_costos_percent",
        "ganancia_objetivo_percent",
        "is_active",
        "order",
    )
    ordering = ("order", "nombre")
    formfield_overrides = DECIMAL_LOCALIZE
    inlines = (CanalCargoFijoTramoInline,)


@admin.register(Socio)
class SocioAdmin(admin.ModelAdmin):
    list_display = ("name", "percentage", "is_active", "order")
    list_editable = ("percentage", "is_active", "order")
    ordering = ("order", "name")


class EstadoPedidoOnlineFilter(admin.SimpleListFilter):
    """
    Filtro de `estado` con un default real: sin tocar nada en la URL, el
    listado muestra solo los Pendientes (lo que hay que revisar hoy) — no
    "Todos" como haría el filtro estándar de Django. Para ver Confirmados,
    Rechazados o el total hay que elegirlo a propósito en el filtro de la
    derecha.
    """

    title = _("Estado")
    parameter_name = "estado"
    _TODOS = "todos"

    def lookups(self, request, model_admin):
        return (*PedidoOnline.Estado.choices, (self._TODOS, _("Todos")))

    def queryset(self, request, queryset):
        value = self.value()
        if value is None:
            return queryset.filter(estado=PedidoOnline.Estado.PENDIENTE)
        if value == self._TODOS:
            return queryset
        return queryset.filter(estado=value)

    def choices(self, changelist):
        # Reimplementa `SimpleListFilter.choices()` pero marcando "Pendiente"
        # como seleccionado cuando no hay filtro explícito en la URL (nuestro
        # default real, ver `queryset()`), en vez del "Todos" que Django
        # resalta por defecto cuando `self.value()` es `None`.
        value = self.value()
        for lookup, title in self.lookup_choices:
            selected = (value == str(lookup)) or (
                value is None and lookup == PedidoOnline.Estado.PENDIENTE
            )
            yield {
                "selected": selected,
                "query_string": changelist.get_query_string({self.parameter_name: lookup}),
                "display": title,
            }


@admin.register(PedidoOnline)
class PedidoOnlineAdmin(admin.ModelAdmin):
    """
    Panel para revisar las ventas confirmadas en la tienda online (cualquier
    sub-marca) y decidir si se cargan a producción: Confirmar (vas a cargarlo
    como `Presupuesto`) o Rechazar (no se va a producir). Ninguna de las dos
    acciones genera nada automático (ni Presupuesto, ni costeo, ni cola de
    impresión) — es una marca de estado nomás, ver docstring de `PedidoOnline`
    en models.py. El historial de lo efectivamente producido vive aparte, en
    "Historial ventas eCommerce" (`HistorialPedidoProducido` más abajo).
    """

    list_display = (
        "brand_name_display",
        "reference_code_display",
        "customer_email",
        "items_thumbnail",
        "items_summary",
        "total_display",
        "order_created_at",
        "received_at",
        "estado",
        "presupuesto",
    )
    list_filter = (EstadoPedidoOnlineFilter, "brand_slug")
    # Autoguardado del listado (04/12/2026): estos cambios piden confirmación antes de guardarse.
    autoguardado_confirmar = {"estado": {
        "CONFIRMADO": _("Cambia el estado del pedido online: puede mover stock y ventas."),
        "RECHAZADO": _("Cambia el estado del pedido online: puede mover stock y ventas."),
    }}
    list_editable = ("estado",)
    actions = ("confirmar_pedidos", "rechazar_pedidos")
    search_fields = ("external_reference", "customer_email", "brand_name", "brand_slug")
    autocomplete_fields = ("presupuesto",)
    readonly_fields = (
        "external_reference",
        "reference_code_display",
        "brand_slug",
        "brand_name",
        "customer_email",
        "cliente_historial_display",
        "items_display",
        "total_amount",
        "currency",
        "payment_method_display",
        "shipping_info_display",
        "order_created_at",
        "received_at",
        "order_admin_link",
        "estado_badge_display",
        "cargar_como_presupuesto_display",
        "raw_payload",
    )
    ordering = ("-received_at",)

    fieldsets = (
        (
            _("Venta"),
            {
                "fields": (
                    "brand_name",
                    "brand_slug",
                    "reference_code_display",
                    "external_reference",
                    "order_admin_link",
                    "customer_email",
                    "cliente_historial_display",
                    "items_display",
                    "total_amount",
                    "currency",
                    "payment_method_display",
                    "shipping_info_display",
                    "order_created_at",
                    "received_at",
                )
            },
        ),
        (
            _("Seguimiento"),
            {
                "fields": (
                    "estado_badge_display",
                    "estado",
                    "presupuesto",
                    "cargar_como_presupuesto_display",
                )
            },
        ),
        (_("Debug"), {"fields": ("raw_payload",), "classes": ("collapse",)}),
    )

    @admin.display(description=_("Marca"))
    def brand_name_display(self, obj):
        return obj.brand_name or obj.brand_slug

    @admin.display(description=_("Código de referencia"))
    def reference_code_display(self, obj):
        # Mismo código corto (primeros 8 caracteres de external_reference,
        # en mayúsculas) que el cliente ya ve del lado de 3darg-backend —
        # ver Pedido Online.reference_code en models.py.
        return obj.reference_code or "—"

    @admin.display(description="")
    def items_thumbnail(self, obj):
        """
        Miniatura del primer producto del pedido, para escanear de un
        vistazo qué se vendió sin entrar al detalle de cada fila. Reutiliza
        el mismo `image_url` retrocompatible que `items_display` — pedidos
        avisados antes del 2026-10-26 no lo tienen, y acá se muestra "—"
        sin romper nada. No hace ninguna query extra: `image_url` ya viaja
        en el JSON de `items`, a diferencia de `items_display` (detalle),
        que sí consulta `Producto` para cruzar costo/margen.
        """
        if not obj.items:
            return "—"
        image_url = obj.items[0].get("image_url", "")
        if not image_url:
            return "—"
        extra = len(obj.items) - 1
        badge = (
            format_html(
                '<span style="position:absolute; bottom:-4px; right:-4px; '
                "background:#444; color:#fff; border-radius:8px; "
                'font-size:0.65em; padding:1px 4px; line-height:1">+{}</span>',
                extra,
            )
            if extra > 0
            else ""
        )
        return format_html(
            '<span style="position:relative; display:inline-block">'
            '<img src="{}" style="max-width:32px; max-height:32px; '
            'object-fit:contain; border-radius:4px" loading="lazy">{}</span>',
            image_url,
            badge,
        )

    @admin.display(description=_("Productos"))
    def items_summary(self, obj):
        if not obj.items:
            return "—"
        return ", ".join(
            f"{item.get('product_name', '?')} x{item.get('quantity', '?')}"
            for item in obj.items
        )

    @admin.display(description=_("Productos"))
    def items_display(self, obj):
        # El campo `items` es un JSONField; mostrado tal cual en el form de
        # solo lectura sale como JSON crudo, poco legible para el dueño. Acá
        # se renderiza como una tabla (Imagen / Producto / SKU / Cant. /
        # Precio unit. / Costo unit. / Margen / Subtotal) con una fila final
        # que compara la suma de subtotales contra `total_amount` — una
        # discrepancia ahí (ej. envío incluido en el total, o un item con
        # precio mal mandado) queda visible sin tener que sacar la cuenta a
        # mano.
        #
        # `sku`/`product_slug`/`variant_label`/`image_url` son nuevos
        # (2026-10-26, ver `PedidoOnline.items` en models.py) — pedidos
        # avisados antes de ese cambio no los tienen en su `items` crudo, por
        # eso siempre se leen con `.get(..., "")` y se ocultan en blanco en
        # vez de romper o mostrar "?".
        #
        # Costo/margen (Nivel 3, 2026-10-26): cruza el `sku` de cada item
        # contra `Producto.sku` DE ESTE MISMO SISTEMA — no hace falta pasar
        # por el endpoint HTTP `/api/productos/costo/` (ese es para que
        # 3darg-backend, un proceso aparte, consulte el costo; estando ya
        # del lado de presupuestos3d alcanza con el ORM directo, misma
        # fuente de verdad: `Producto.unit_cost_avg`). El margen se calcula
        # contra el `unit_price` REAL de la venta (no contra
        # `Producto.unit_price`, que es el precio de referencia cargado en
        # el presupuesto y puede no coincidir con lo que efectivamente se
        # cobró con descuentos/promos). Sin match de SKU (falta `sku` en el
        # item, o ningún `Producto` lo tiene cargado todavía) se muestra
        # "—" — no es un error, simplemente no hay costo cargado para cruzar.
        if not obj.items:
            return "—"

        skus = {item.get("sku") for item in obj.items if item.get("sku")}
        productos_por_sku = (
            {p.sku: p for p in Producto.objects.filter(sku__in=skus)} if skus else {}
        )

        filas = []
        suma_items = Decimal("0")
        margen_total = Decimal("0")
        items_con_costo = 0
        for item in obj.items:
            cantidad = item.get("quantity", "?")
            nombre = item.get("product_name", "?")
            variant_label = item.get("variant_label", "")
            if variant_label:
                nombre = f"{nombre} — {variant_label}"
            sku = item.get("sku", "") or ""
            precio_unit = item.get("unit_price", "?")
            image_url = item.get("image_url", "")
            if image_url:
                thumb = format_html(
                    '<img src="{}" style="max-width:40px; max-height:40px; '
                    'object-fit:contain; border-radius:4px" loading="lazy">',
                    image_url,
                )
            else:
                thumb = "—"
            try:
                subtotal = Decimal(str(cantidad)) * Decimal(str(precio_unit))
                suma_items += subtotal
                subtotal_display = mostrar(subtotal)
            except (InvalidOperation, TypeError):
                subtotal_display = "—"

            producto = productos_por_sku.get(sku) if sku else None
            costo_display = "—"
            margen_display = "—"
            if producto is not None:
                try:
                    costo_unit = producto.unit_cost_avg
                    precio_unit_dec = Decimal(str(precio_unit))
                    margen_unit = precio_unit_dec - costo_unit
                    margen_linea = margen_unit * Decimal(str(cantidad))
                    margen_total += margen_linea
                    items_con_costo += 1
                    costo_display = mostrar(costo_unit)
                    if precio_unit_dec > 0:
                        margen_pct = (margen_unit / precio_unit_dec * Decimal("100")).quantize(
                            Decimal("0.1")
                        )
                        margen_display = f"{mostrar(margen_linea)} ({margen_pct}%)"
                    else:
                        margen_display = mostrar(margen_linea)
                except (InvalidOperation, TypeError):
                    pass

            filas.append(
                (thumb, nombre, sku or "—", cantidad, mostrar(precio_unit),
                 costo_display, margen_display, subtotal_display)
            )

        filas_html = format_html_join(
            "",
            "<tr><td style='padding:2px 10px 2px 0'>{}</td>"
            "<td style='padding:2px 10px 2px 0'>{}</td>"
            "<td style='padding:2px 10px; color:#666; font-size:0.9em'>{}</td>"
            "<td style='padding:2px 10px; text-align:center'>{}</td>"
            "<td style='padding:2px 10px; text-align:right'>{}</td>"
            "<td style='padding:2px 10px; text-align:right; color:#666'>{}</td>"
            "<td style='padding:2px 10px; text-align:right'>{}</td>"
            "<td style='padding:2px 0; text-align:right'>{}</td></tr>",
            filas,
        )

        try:
            desajuste = suma_items != Decimal(str(obj.total_amount))
        except InvalidOperation:
            desajuste = False
        notas = ""
        if desajuste:
            notas += format_html(
                '<tr><td colspan="8" style="padding-top:6px; color:#b3261e">'
                "⚠ {}</td></tr>",
                gettext(
                    "La suma de los items ($ %(suma)s) no coincide con el Total "
                    "($ %(total)s %(moneda)s) — puede incluir envío u otro ajuste."
                )
                % {"suma": suma_items, "total": obj.total_amount, "moneda": obj.currency},
            )
        if items_con_costo > 0:
            notas += format_html(
                '<tr><td colspan="8" style="padding-top:6px; color:#15803d">'
                "{}</td></tr>",
                gettext(
                    "Margen bruto estimado: $ %(margen)s (sobre %(n)d/%(total)d "
                    "item/s con costo cargado en presupuestos3d)."
                )
                % {"margen": margen_total, "n": items_con_costo, "total": len(obj.items)},
            )

        return format_html(
            '<table style="border-collapse:collapse">'
            "<thead><tr style='text-align:left'>"
            "<th style='padding:2px 10px 4px 0'></th>"
            "<th style='padding:2px 10px 4px 0'>{}</th>"
            "<th style='padding:2px 10px 4px'>{}</th>"
            "<th style='padding:2px 10px 4px'>{}</th>"
            "<th style='padding:2px 10px 4px'>{}</th>"
            "<th style='padding:2px 10px 4px'>{}</th>"
            "<th style='padding:2px 10px 4px'>{}</th>"
            "<th style='padding:2px 0 4px'>{}</th></tr></thead>"
            "<tbody>{}{}</tbody></table>",
            gettext("Producto"), gettext("SKU"), gettext("Cant."),
            gettext("Precio unit."), gettext("Costo unit."), gettext("Margen"),
            gettext("Subtotal"),
            filas_html, notas,
        )

    @admin.display(description=_("Medio de pago"))
    def payment_method_display(self, obj):
        return obj.payment_method or "—"

    @admin.display(description=_("Envío"))
    def shipping_info_display(self, obj):
        # `shipping_info` es nuevo (2026-10-26) — pedidos avisados antes de
        # ese cambio lo tienen vacío (`default=dict`), se muestra "—".
        info = obj.shipping_info or {}
        method = info.get("method")
        modality = info.get("modality")
        city = info.get("city")
        province = info.get("province")
        if not any([method, modality, city, province]):
            return "—"
        partes = [p for p in (method, modality) if p]
        destino = ", ".join(p for p in (city, province) if p)
        linea = " — ".join(partes) if partes else ""
        if destino:
            linea = f"{linea} ({destino})" if linea else destino
        return linea or "—"

    @admin.display(description=_("Total"))
    def total_display(self, obj):
        return f"{obj.currency} {obj.total_amount}"

    @admin.display(description=_("Orden en 3darg-backend"))
    def order_admin_link(self, obj):
        # `raw_payload.order_id` ya viaja hoy desde 3darg-backend (ver
        # `orders/signals.py::_notify_presupuestos3d`) pero no se usaba para
        # nada en esta vista. `API_3DARG_URL` ya existe como setting (lo usa
        # `config/api_3darg.py` para la sync de costeo) y apunta al dominio
        # base de 3darg-backend, así que se puede reconstruir el link al
        # admin de la Order sin pedir ningún dato nuevo.
        order_id = (obj.raw_payload or {}).get("order_id")
        api_url = getattr(settings, "API_3DARG_URL", "").rstrip("/")
        if not order_id or not api_url:
            return "—"
        url = f"{api_url}/admin/orders/order/{order_id}/change/"
        return format_html(
            '<a href="{}" target="_blank" rel="noopener">{} ↗</a>',
            url, gettext("Ver orden en el admin de 3darg-backend"),
        )

    @admin.display(description=_("Cliente"))
    def cliente_historial_display(self, obj):
        # Cuenta cuántos OTROS PedidoOnline hay con el mismo email, para que
        # el dueño vea de un vistazo si es la primera compra de este
        # cliente o uno recurrente, sin tener que buscarlo a mano.
        if not obj.customer_email:
            return "—"
        previos = (
            PedidoOnline.objects.filter(customer_email=obj.customer_email)
            .exclude(pk=obj.pk)
            .count()
        )
        if previos == 0:
            return gettext("Primera compra de este cliente")
        return gettext("Cliente recurrente — %(n)d compra/s previa/s") % {"n": previos}

    @admin.display(description=_("Estado"))
    def estado_badge_display(self, obj):
        colores = {
            PedidoOnline.Estado.PENDIENTE: "#b58105",
            PedidoOnline.Estado.CONFIRMADO: "#15803d",
            PedidoOnline.Estado.RECHAZADO: "#b3261e",
        }
        color = colores.get(obj.estado, "#666")
        return format_html(
            '<b style="color:{}">● {}</b>', color, obj.get_estado_display(),
        )

    @admin.display(description=_("Cargar a producción"))
    def cargar_como_presupuesto_display(self, obj):
        """
        Atajo para no tener que volver a tipear nada de lo que ya mandó
        3darg-backend: abre el alta de `Presupuesto` con `client_name`/
        `description` prellenados por querystring (Django ya lo soporta
        solo, ver `ModelAdmin.get_changeform_initial_data()` — no hace falta
        tocar `PresupuestoAdmin` para esa parte) y manda además
        `pedido_online_id`, que usan `PresupuestoItemInline.get_formset()`
        (prellenar las líneas por SKU) y `PresupuestoAdmin.response_add()`
        (vincular este `PedidoOnline` al presupuesto recién creado) más
        abajo en este archivo.

        Una vez que ya quedó vinculado a un Presupuesto, no tiene sentido
        ofrecer el botón de nuevo — se muestra el número en su lugar (el
        campo `presupuesto` de arriba ya permite entrar a esa ficha).
        """
        if obj.presupuesto_id:
            return gettext("Ya cargado como presupuesto #%(pk)s.") % {
                "pk": obj.presupuesto_id
            }
        if not obj.pk:
            return "-"

        descripcion_lineas = [
            gettext("Venta online %(marca)s — pedido %(ref)s.")
            % {"marca": obj.brand_name or obj.brand_slug, "ref": obj.reference_code},
        ]
        if obj.customer_email:
            descripcion_lineas.append(
                gettext("Cliente: %(email)s") % {"email": obj.customer_email}
            )
        for item in obj.items:
            descripcion_lineas.append(
                f"{item.get('quantity', '?')}× {item.get('product_name', '?')}"
            )
        descripcion = "\n".join(descripcion_lineas)

        client_name = obj.customer_email or (
            gettext("Cliente venta online %(ref)s") % {"ref": obj.reference_code}
        )

        query = urlencode(
            {
                "client_name": client_name,
                "description": descripcion,
                "pedido_online_id": obj.pk,
            }
        )
        url = f"{reverse('admin:budgets_presupuesto_add')}?{query}"
        return format_html(
            '<a class="button" href="{}">{}</a>'
            '<p class="help" style="margin-top:6px">{}</p>',
            url,
            gettext("Cargar como Presupuesto"),
            gettext(
                "Prellena cliente, descripción y los items con su SKU/cantidad. "
                "Ojo: el precio de cada línea que vas a ver ahí es el precio de "
                "COSTEO ACTUAL del producto, no necesariamente el que pagó el "
                "cliente en la compra online — revisalo antes de aprobar."
            ),
        )

    def has_add_permission(self, request):
        # Lo crea únicamente la API (vía token de integración desde
        # 3darg-backend) — no tiene sentido darlo de alta a mano desde el admin.
        return False

    @admin.action(description=_("Confirmar pedido/s seleccionado/s"))
    def confirmar_pedidos(self, request, queryset):
        # `.update()` en vez de iterar + `.save()`: más rápido para
        # selecciones grandes, y acá podemos setear `revisado` a mano
        # (normalmente lo deriva `PedidoOnline.save()`) porque ya sabemos
        # que `estado=CONFIRMADO` siempre implica `revisado=True`.
        count = queryset.update(estado=PedidoOnline.Estado.CONFIRMADO, revisado=True)
        self.message_user(
            request,
            gettext("%(count)d pedido/s confirmado/s.") % {"count": count},
            messages.SUCCESS,
        )

    @admin.action(description=_("Rechazar pedido/s seleccionado/s"))
    def rechazar_pedidos(self, request, queryset):
        count = queryset.update(estado=PedidoOnline.Estado.RECHAZADO, revisado=True)
        self.message_user(
            request,
            gettext("%(count)d pedido/s rechazado/s.") % {"count": count},
            messages.SUCCESS,
        )


@admin.register(HistorialPedidoProducido)
class HistorialPedidoProducidoAdmin(admin.ModelAdmin):
    """
    Panel de solo lectura: pedidos online cuyo `Presupuesto` vinculado ya
    llegó a `Presupuesto.Status.COMPLETED` (se fabricó y se entregó). No
    tiene altas/bajas/ediciones ni acciones — es un registro informativo
    nomás, ver docstring de `HistorialPedidoProducido` en models.py.
    """

    list_display = (
        "brand_name_display",
        "reference_code_display",
        "items_summary",
        "total_display",
        "presupuesto",
        "presupuesto_completado_el",
        "received_at",
    )
    list_filter = ("brand_slug",)
    search_fields = ("external_reference", "customer_email", "brand_name", "brand_slug")
    ordering = ("-presupuesto__completed_at",)
    readonly_fields = (
        "external_reference",
        "reference_code_display",
        "brand_slug",
        "brand_name",
        "customer_email",
        "items_display",
        "total_amount",
        "currency",
        "order_created_at",
        "received_at",
        "estado",
        "presupuesto",
        "presupuesto_completado_el",
        "raw_payload",
    )
    fieldsets = (
        (
            _("Venta"),
            {
                "fields": (
                    "brand_name",
                    "brand_slug",
                    "reference_code_display",
                    "external_reference",
                    "customer_email",
                    "items_display",
                    "total_amount",
                    "currency",
                    "order_created_at",
                    "received_at",
                )
            },
        ),
        (
            _("Producción"),
            {"fields": ("estado", "presupuesto", "presupuesto_completado_el")},
        ),
        (_("Debug"), {"fields": ("raw_payload",), "classes": ("collapse",)}),
    )

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .filter(presupuesto__status=Presupuesto.Status.COMPLETED)
            .select_related("presupuesto")
        )

    @admin.display(description=_("Marca"))
    def brand_name_display(self, obj):
        return obj.brand_name or obj.brand_slug

    @admin.display(description=_("Código de referencia"))
    def reference_code_display(self, obj):
        return obj.reference_code or "—"

    @admin.display(description=_("Productos"))
    def items_summary(self, obj):
        if not obj.items:
            return "—"
        return ", ".join(
            f"{item.get('product_name', '?')} x{item.get('quantity', '?')}"
            for item in obj.items
        )

    @admin.display(description=_("Productos"))
    def items_display(self, obj):
        if not obj.items:
            return "—"
        filas = format_html_join(
            "",
            "<li>{} × {} — {} c/u</li>",
            (
                (
                    item.get("quantity", "?"),
                    item.get("product_name", "?"),
                    mostrar(item.get('unit_price')),
                )
                for item in obj.items
            ),
        )
        return mark_safe(f'<ul style="margin:0; padding-left:1.2em;">{filas}</ul>')

    @admin.display(description=_("Total"))
    def total_display(self, obj):
        return f"{obj.currency} {obj.total_amount}"

    @admin.display(description=_("Producido/entregado el"))
    def presupuesto_completado_el(self, obj):
        return obj.presupuesto.completed_at if obj.presupuesto_id else "—"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(VentasEcommerce)
class VentasEcommerceAdmin(admin.ModelAdmin):
    """
    Panel de solo lectura con los KPIs del canal ecommerce (facturación,
    pedidos, ticket promedio, venta diaria promedio, ranking de productos y
    clientes, desglose por marca) por período — mismo esquema de navegación
    que el Panel de ventas (`MetricasVentasAdmin`: pestañas semana/mes/año +
    selector de mes), pero calculado sobre `PedidoOnline` CONFIRMADOS, no
    sobre `Presupuesto` aprobados. Suma un filtro por marca (`?brand=slug`),
    que el Panel de ventas no necesita porque `Presupuesto` no es multi-marca.

    Sin margen/costo/beneficio ni "conversión" ni export a Excel/PDF en esta
    v1 — ver limitaciones documentadas en `budgets/ecommerce_metrics.py`.
    """

    change_list_template = "admin/budgets/ventas_ecommerce.html"
    dashboard_title = _("Panel ventas eCommerce")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        period = request.GET.get("period", "month")
        if period not in PERIODS:
            period = "month"

        # En la pestaña "Mes" se puede elegir un mes/año puntual con
        # ?date=YYYY-MM, igual que en el Panel de ventas.
        selected_month = None
        if period == "month":
            date_param = request.GET.get("date", "")
            try:
                anio_str, mes_str = date_param.split("-")
                anio, mes = int(anio_str), int(mes_str)
                if 1 <= mes <= 12 and 2000 <= anio <= 2100:
                    selected_month = timezone.make_aware(
                        datetime(anio, mes, 1), timezone.get_current_timezone()
                    )
            except (ValueError, AttributeError):
                selected_month = None

        brand_slug = request.GET.get("brand") or None
        metrics = build_ecommerce_metrics(period, now=selected_month, brand_slug=brand_slug)

        # Opciones del dropdown de mes: últimos 24 meses (más reciente
        # primero), contados desde el mes actual real (no desde el elegido).
        month_options = []
        real_now = timezone.localtime(timezone.now()).replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )
        cursor = real_now
        for _ in range(24):
            month_options.append({"value": cursor.strftime("%Y-%m"), "date": cursor})
            cursor = (
                cursor.replace(year=cursor.year - 1, month=12)
                if cursor.month == 1
                else cursor.replace(month=cursor.month - 1)
            )
        selected_date_value = (
            timezone.localtime(selected_month).strftime("%Y-%m")
            if selected_month
            else real_now.strftime("%Y-%m")
        )

        context = {
            **self.admin_site.each_context(request),
            "title": self.dashboard_title,
            "periods": [
                {"key": k, "label": v["label"], "active": k == period}
                for k, v in PERIODS.items()
            ],
            "month_options": month_options,
            "selected_date_value": selected_date_value,
            "selected_date": selected_month or real_now,
            "brands": available_brands(),
            "selected_brand": brand_slug or "",
            # Sin export a Excel/PDF en esta v1 (changelist_view no sabe
            # generarlos) — oculta los botones que `_metrics_base.html`
            # muestra por default para Métricas/Panel de ventas/Panel de costos.
            "hide_export": True,
            **ecommerce_template_context(metrics),
            **(extra_context or {}),
        }
        return TemplateResponse(request, self.change_list_template, context)


@admin.register(Cliente)
class ClienteAdmin(admin.ModelAdmin):
    """Prioridad por cliente (27/11/2026): define el orden en la cola de todo lo que se imprime para él."""

    list_display = ("nombre", "prioridad", "pedidos_abiertos")
    list_editable = ("prioridad",)
    list_filter = ("prioridad",)
    search_fields = ("nombre",)

    @admin.display(description=_("Pedidos abiertos"))
    def pedidos_abiertos(self, obj):
        return Presupuesto.objects.filter(client_name__iexact=obj.nombre).exclude(
            status__in=[Presupuesto.Status.COMPLETED, Presupuesto.Status.CANCELLED, Presupuesto.Status.DRAFT]
        ).count()


class GananciaObjetivoFilter(admin.SimpleListFilter):
    """Productos cuyo precio actual no llega a la ganancia objetivo, en venta directa o en un canal (30/12/2026)."""

    title = _("ganancia objetivo")
    parameter_name = "ganancia"

    def lookups(self, request, model_admin):
        opciones = [("directa", gettext("Debajo del %(n)s %% en venta directa") % {"n": _pct(GANANCIA_OBJETIVO_DIRECTA)})]
        for canal in CanalVenta.objects.filter(is_active=True):
            opciones.append((
                f"canal_{canal.pk}",
                gettext("Debajo del %(n)s %% en %(canal)s") % {"n": _pct(canal.ganancia_objetivo_percent), "canal": canal.nombre},
            ))
        return opciones

    def queryset(self, request, queryset):
        valor = self.value()
        if not valor:
            return queryset
        productos = queryset.prefetch_related(
            "producto_piezas__pieza__filament_lines__filament",
            "aggregate_lines__aggregate",
            "canal_precios__canal__tramos_cargo_fijo",
        )
        if valor == "directa":
            ids = [p.pk for p in productos if p.estado_ganancia in ("cerca", "bajo")]
        elif valor.startswith("canal_"):
            canal_id = int(valor.removeprefix("canal_"))
            ids = [
                p.pk for p in productos for pc in p.canal_precios.all()
                if pc.canal_id == canal_id and pc.estado_ganancia in ("cerca", "bajo")
            ]
        else:
            return queryset
        return queryset.filter(pk__in=ids)


@admin.register(Producto)
class ProductoAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "sku",
        "estado_diseno",
        "unit_cost_display",
        "unit_price_display",
        "precio_recomendado_display",
        "margin_on_price_display",
        "stock_quantity",
        "min_stock",
        "is_multicolor",
        "is_active",
        "updated_at",
    )
    list_filter = ("is_active", GananciaObjetivoFilter, "estado_diseno", "is_multicolor", "es_producto_ecommerce")
    list_editable = ("estado_diseno",)
    search_fields = ("name", "description", "sku")
    inlines = (ProductoPiezaInline, ProductoAggregateLineInline, ProductoCanalPrecioInline)
    readonly_fields = ("producto_id_display", "costs_summary", "price_info", "diseno_listo_at", "aviso_rediseno")
    formfield_overrides = DECIMAL_LOCALIZE

    def get_queryset(self, request):
        # unit_cost/unit_price (y el resumen de costos) recorren piezas,
        # líneas de filamento y líneas de agregado por producto. Sin
        # prefetch, cada fila del changelist dispara varias queries extra
        # (N+1) y con catálogos grandes la página se vuelve inutilizable.
        return (
            super()
            .get_queryset(request)
            .prefetch_related(
                "producto_piezas__pieza__filament_lines__filament",
                "aggregate_lines__aggregate",
            )
        )

    fieldsets = (
        (
            None,
            {
                "fields": (
                    "producto_id_display",
                    "name",
                    "sku",
                    "description",
                    "is_multicolor",
                    "is_active",
                )
            },
        ),
        (
            _("Stock de productos terminados"),
            {"fields": ("stock_quantity", "min_stock")},
        ),
        (
            _("Impresión y máquina"),
            {"fields": ("machine_cost_per_hour", "waste_percent")},
        ),
        (
            _("Mano de obra / post-proceso"),
            {"fields": ("post_processing_minutes", "labor_cost_per_hour")},
        ),
        (_("1. Costeo"), {"fields": ("costs_summary",)}),
        (_("2. Precio"), {"fields": ("price_info", "sale_price")}),
        (
            _("Archivo del modelo"),
            {
                "classes": ("collapse",),
                "fields": ("gcode", "model_file"),
            },
        ),
        (
            _("Diseño (handoff a producción)"),
            {"fields": ("estado_diseno", "rondas_cliente", "aviso_rediseno", "diseno_listo_at")},
        ),
    )

    def get_fieldsets(self, request, obj=None):
        # La mayoría de los productos son a pedido (no de ecommerce), así que
        # esta sección arranca colapsada y solo pide lo mínimo para activar
        # la sincronización (tilde + tamaño). Las medidas (peso/largo/ancho/
        # alto) recién aparecen DESPUÉS de guardar con el tilde activo: si las
        # mostráramos antes, `ecommerce_cutter_size` (que es obligatorio en el
        # mismo guardado que activa el tilde, ver `Producto.clean()`) quedaría
        # oculto y el guardado rebotaría sin poder corregirse desde acá.
        es_ecommerce = bool(obj and obj.es_producto_ecommerce)

        ecommerce_fields = ["es_producto_ecommerce", "ecommerce_template_name"]
        description = _(
            "Este Producto representa un presupuesto de costeo compartido "
            "por muchos diseños del catálogo (ej: \"Cortante 4cm\", "
            "\"Shaker grande\"), no un producto puntual. Si lo marcás como "
            "producto de ecommerce, al guardar se crea o actualiza del lado "
            "de 3darg-backend el template de costo con este nombre, y se "
            "republican en Mercado Libre los productos ya vinculados a ese "
            "template (si corresponde). Qué diseños/variantes quedan "
            "vinculados a cada template se elige a mano desde el admin de "
            "3darg-backend — categoría, subcategoría y SKU NO se tocan "
            "desde acá."
        )
        if es_ecommerce:
            ecommerce_fields += ["weight_kg", "length_cm", "width_cm", "height_cm"]
            ecommerce_classes = ()
        else:
            description += " " + _(
                "Tildá la opción, poné un nombre y guardá: recién ahí "
                "aparecen acá las medidas (peso y dimensiones) para completar."
            )
            ecommerce_classes = ("collapse",)

        ecommerce_fieldset = (
            _("Sincronización con 3darg-backend (ecommerce)"),
            {
                "description": description,
                "fields": tuple(ecommerce_fields),
                "classes": ecommerce_classes,
            },
        )

        fieldsets = list(self.fieldsets)
        # Insertarlo en el mismo lugar que antes: justo después de "2. Precio".
        insert_at = next(
            i for i, (_title, opts) in enumerate(fieldsets)
            if opts["fields"] == ("price_info", "sale_price")
        ) + 1
        fieldsets.insert(insert_at, ecommerce_fieldset)
        return fieldsets

    @admin.display(description=_("ID interno"))
    def producto_id_display(self, obj):
        return obj.pk if obj.pk else gettext("(se asigna al guardar)")

    @admin.display(description=_("Costo/pieza"))
    def unit_cost_display(self, obj):
        return mostrar(obj.unit_cost)

    @admin.display(description=_("Precio/pieza"))
    def unit_price_display(self, obj):
        return mostrar(obj.unit_price)

    @admin.display(description=_("Recomendado"))
    def precio_recomendado_display(self, obj):
        return mostrar(obj.precio_recomendado, 0)

    @admin.display(description=_("Margen s/ precio"))
    def margin_on_price_display(self, obj):
        return _chip_ganancia(f"{obj.margin_on_price_percent}%", obj.estado_ganancia)

    @admin.display(description=_("Resumen de costos"))
    def costs_summary(self, obj):
        if not obj.pk:
            return gettext("Guardá el producto para ver el resumen de costos.")
        # Sin `.select_related("pieza")` a propósito: el queryset de
        # ProductoAdmin ya viene con `prefetch_related("producto_piezas__pieza__...")`
        # (ver get_queryset); encadenar select_related acá clonaba el
        # queryset y disparaba una consulta nueva, ignorando ese prefetch.
        producto_piezas = obj.producto_piezas.all()
        corridas = gettext("corrida/s")
        piezas_rows = "".join(
            f"&nbsp;&nbsp;&nbsp;&nbsp;{pp.pieza.name}: {pp.gcode_runs} {corridas} · "
            f"{gramos(pp.filament_grams, 2)} · {format_hours(pp.machine_hours)}"
            f"{' · AMS' if pp.pieza.requires_ams else ''}<br>"
            for pp in producto_piezas
        )
        sin_piezas = (
            "&nbsp;&nbsp;&nbsp;&nbsp;" + gettext("(sin piezas todavía)") + "<br>"
        )
        ams = gettext("Sí") if obj.needs_ams else gettext("No")
        return mark_safe(
            "<b>" + gettext("Piezas del producto:") + "</b><br>"
            f"{piezas_rows or sin_piezas}"
            "&nbsp;&nbsp;<b>" + gettext("Total filamento:") + f" {obj.total_filament_grams} g</b><br>"
            "&nbsp;&nbsp;<b>" + gettext("Total horas de máquina:") + f" {format_hours(obj.total_machine_hours)}</b><br>"
            "&nbsp;&nbsp;" + gettext("Necesita AMS (multicolor):") + f" {ams}<br>"
            "<br><b>" + gettext("Costo promedio por producto:") + "</b> "
            "<span style=\"font-weight:normal\">("
            + gettext("si se aprovechan las piezas sobrantes de cada corrida en otros pedidos")
            + ")</span><br>"
            "&nbsp;&nbsp;" + gettext("Material:") + f" ${obj.material_cost_avg} "
            "(+ " + gettext("merma") + f" ${obj.material_waste_cost_avg})<br>"
            "&nbsp;&nbsp;" + gettext("Agregados:") + f" ${obj.aggregate_cost}<br>"
            "&nbsp;&nbsp;" + gettext("Máquina:") + f" ${obj.machine_cost_avg}<br>"
            "&nbsp;&nbsp;" + gettext("Mano de obra:") + f" ${obj.labor_cost}<br>"
            "&nbsp;&nbsp;<b>" + gettext("Costo promedio por producto:") + f" ${obj.unit_cost_avg}</b>"
        )

    def _cartel_recomendado(self, obj):
        """Cartel con el precio recomendado de venta directa y el semáforo del precio actual (30/12/2026)."""
        objetivo = _pct(GANANCIA_OBJETIVO_DIRECTA)
        precio = obj.precio_recomendado
        if precio is None:
            return format_html(
                '<div style="margin:0 0 12px">{}</div>',
                gettext("Cargá las piezas o los agregados del producto para ver el precio recomendado."),
            )
        if obj.unit_price > 0:
            actual = format_html(
                "{} {}",
                gettext("Tu precio actual deja"),
                _chip_ganancia(gettext("%(n)s %% de ganancia") % {"n": str(obj.margin_on_price_percent).replace(".", ",")},
                               obj.estado_ganancia),
            )
        else:
            actual = gettext("Todavía no cargaste un precio.")
        return format_html(
            '<div style="border:1px solid var(--hairline-color,#ccc);border-radius:6px;padding:10px 12px;margin:0 0 12px">'
            '<div style="font-size:1.1em">{} <b>{}</b> '
            '<button type="button" class="button" style="margin-left:8px" '
            "onclick=\"var c=document.getElementById('id_sale_price');if(c){{c.value='{}';c.dispatchEvent(new Event('change'));c.focus();}}\">{}</button></div>"
            '<div style="margin-top:6px">{}</div>'
            '<div class="help" style="margin-top:4px">{}</div></div>',
            gettext("Precio recomendado (%(n)s %% de ganancia):") % {"n": objetivo},
            mostrar(precio, 0),
            f"{precio:.0f}",
            gettext("Usar este precio"),
            actual,
            gettext("Es una referencia: el precio no cambia hasta que lo cargues y toques «Guardar». "
                    "El de cada canal está en «Gastos de venta y precio por canal»."),
        )

    @admin.display(description=_("Costo y margen"))
    def price_info(self, obj):
        if not obj.pk:
            return gettext("Guardá el producto para ver el costo y el margen.")
        return mark_safe(self._cartel_recomendado(obj) + "&nbsp;&nbsp;"
            + gettext("Tu costo promedio por producto:")
            + f" <b>${obj.unit_cost_avg}</b>"
            "<br>&nbsp;&nbsp;"
            + gettext("Margen con el precio actual (sobre el costo promedio):")
            + f" <b>{obj.margin_percent}%</b>"
            "<br>&nbsp;&nbsp;"
            + gettext("Margen sobre el precio de venta:")
            + f" <b>{obj.margin_on_price_percent}%</b>"
            "<br><br>"
            + gettext(
                "Este precio es el de lista. Para ver cuánto queda de "
                "ganancia neta vendiendo en Mercado Libre, la página web u "
                "otro canal (descontando su comisión, envío, etc.), mirá "
                "'Gastos de venta y precio por canal' más abajo."
            )
        )

    @admin.display(description=_("Rediseño"))
    def aviso_rediseno(self, obj):
        if obj and obj.cobra_rediseno:
            return gettext("Ya van %(n)s idas y vueltas: corresponde cobrar el rediseño.") % {"n": obj.rondas_cliente}
        return "—"

    def save_model(self, request, obj, form, change):
        # Diseño listo lo marca (o lo desmarca) solo quien tiene el permiso: Lucas (27/11/2026).
        E = Producto.EstadoDiseno
        antes = (Producto.objects.filter(pk=obj.pk).values_list("estado_diseno", flat=True).first()
                 if obj.pk else E.EN_DISENO)
        toca_listo = (antes == E.LISTO) != (obj.estado_diseno == E.LISTO)
        from equipo import aprobaciones
        pedir_etapa = None
        if toca_listo and aprobaciones.con_aprobacion(request.user):
            # Dana (04/12/2026): puede marcarlo, pero con aprobación de Lucas. Se guarda lo demás y la etapa espera.
            pedir_etapa = obj.estado_diseno
            obj.estado_diseno = antes or E.EN_DISENO
            obj.diseno_listo = obj.estado_diseno == E.LISTO
            self.message_user(
                request,
                gettext("«%(p)s»: le pediste a Lucas que lo apruebe. La etapa cambia cuando él lo confirme.")
                % {"p": obj.name},
                level=messages.WARNING,
            )
        elif toca_listo and not request.user.has_perm("budgets.marcar_diseno_listo"):
            obj.estado_diseno = antes or E.EN_DISENO
            obj.diseno_listo = obj.estado_diseno == E.LISTO
            self.message_user(
                request,
                gettext("«%(p)s»: Diseño listo lo marca solo Lucas (cierra diseño y cotización). No se cambió la etapa.")
                % {"p": obj.name},
                level=messages.ERROR,
            )
        super().save_model(request, obj, form, change)
        if pedir_etapa:
            aprobaciones.pedir(request.user, "producto_etapa", producto=obj, etapa=pedir_etapa,
                               etapa_nombre=str(E(pedir_etapa).label), producto_nombre=obj.name)
        # Feedback del sync con 3darg-backend (ver Producto.save() /
        # config/api_3darg.py::sync_costeo_ecommerce). sync_result queda en
        # None si el producto no es de ecommerce o si la integración está
        # apagada (sin API_3DARG_URL/TOKEN) — en esos casos no mostramos nada.
        result = getattr(obj, "sync_result", None)
        if result is None:
            return
        if "error" in result:
            self.message_user(
                request,
                gettext(
                    "No se pudo sincronizar con 3darg-backend: %(error)s"
                )
                % {"error": result["error"]},
                level=messages.ERROR,
            )
            return

        actualizados = result.get("actualizados", 0)
        ml_republicados = result.get("ml_republicados", 0)
        ml_errores = result.get("ml_errores") or []
        if not actualizados:
            self.message_user(
                request,
                gettext(
                    "Sincronizado con 3darg-backend, pero todavía no hay "
                    "ninguna variante de catálogo vinculada al template "
                    "'%(nombre)s' (se vincula a mano desde el admin de "
                    "3darg-backend)."
                )
                % {"nombre": obj.ecommerce_template_name},
                level=messages.WARNING,
            )
            return

        mensaje = gettext(
            "3darg-backend: se actualizaron %(actualizados)s producto(s) de "
            "catálogo vinculados al template '%(nombre)s'."
        ) % {"actualizados": actualizados, "nombre": obj.ecommerce_template_name}
        if ml_republicados:
            mensaje += " " + gettext(
                "%(cantidad)s se volvieron a publicar en Mercado Libre."
            ) % {"cantidad": ml_republicados}
        self.message_user(request, mensaje, level=messages.SUCCESS)

        if ml_errores:
            detalle = ", ".join(
                f"{e.get('sku', '?')}: {e.get('error', '')}" for e in ml_errores
            )
            self.message_user(
                request,
                gettext(
                    "Ojo: %(cantidad)s producto(s) no se pudieron volver a "
                    "publicar en Mercado Libre: %(detalle)s"
                )
                % {"cantidad": len(ml_errores), "detalle": detalle},
                level=messages.WARNING,
            )


# ===========================================================================
#  PRESUPUESTOS
# ===========================================================================


class PagoPresupuestoInline(admin.TabularInline):
    """Pagos del pedido uno por uno (27/11/2026): seña, saldo o devolución. El estado de cobro sale de acá."""

    model = PagoPresupuesto
    extra = 0
    fields = ("tipo", "monto", "fecha", "medio_pago", "notas", "cargado_por")
    readonly_fields = ("cargado_por",)
    formfield_overrides = DECIMAL_LOCALIZE
    verbose_name_plural = _("Pagos (seña mínima 50 % para confirmar)")


class PresupuestoItemInline(admin.TabularInline):
    """El precio unitario NO se carga a mano: se toma siempre del costeo del
    producto (Producto.sale_price) y queda congelado en PresupuestoItem al
    guardar (ver PresupuestoItem.save()). Por eso acá solo se muestran
    columnas de solo lectura; para cambiar el precio de una línea hay que
    ajustar el costeo del producto (o, si cambió después de creado el
    presupuesto, el precio de esta línea queda igual, "congelado")."""

    model = PresupuestoItem
    extra = 1
    autocomplete_fields = ("producto",)
    readonly_fields = (
        "precio_costeo_display",
        "precio_unitario_display",
        "line_total_display",
        "etapa_linea_display",
    )
    fields = (
        "producto",
        "quantity",
        "precio_costeo_display",
        "precio_unitario_display",
        "line_total_display",
        "etapa_linea_display",
    )

    @admin.display(description=_("Producción"))
    def etapa_linea_display(self, obj):
        if not obj or not obj.pk:
            return "-"
        if obj.produccion_generada:
            return gettext("Generada")
        if obj.presupuesto.stock_provisioned:
            texto = gettext("Esperando Diseño listo")
            return texto + (gettext(" · precio provisorio") if obj.precio_provisorio else "")
        return gettext("Precio provisorio") if obj.precio_provisorio else "-"

    @admin.display(description=_("Precio de costeo (actual)"))
    def precio_costeo_display(self, obj):
        if not obj or not obj.producto_id:
            return "-"
        return mostrar(obj.producto.unit_price)

    @admin.display(description=_("Precio unitario (congelado)"))
    def precio_unitario_display(self, obj):
        if not obj or not obj.pk:
            return gettext("Guardá para congelar el precio.")
        return mostrar(obj.effective_unit_price)

    @admin.display(description=_("Importe"))
    def line_total_display(self, obj):
        return mostrar(obj.line_total) if obj and obj.pk else "-"

    def _pedido_online_origen(self, request, obj):
        """
        Si estamos en el alta de un Presupuesto nuevo (`obj is None`)
        abierta desde el botón "Cargar como Presupuesto" de `PedidoOnline`
        (ver `PedidoOnlineAdmin.cargar_como_presupuesto_display` más arriba
        en este archivo), devuelve ese `PedidoOnline` — se usa para
        prellenar estas líneas por SKU. En cualquier otro caso (edición de
        un presupuesto ya existente, alta manual sin ese querystring)
        devuelve `None` y el inline se comporta como siempre.
        """
        if obj is not None:
            return None
        pedido_online_id = request.GET.get("pedido_online_id")
        if not pedido_online_id:
            return None
        return PedidoOnline.objects.filter(pk=pedido_online_id).first()

    def get_extra(self, request, obj=None, **kwargs):
        pedido_online = self._pedido_online_origen(request, obj)
        if pedido_online is not None and pedido_online.items:
            return len(pedido_online.items)
        return super().get_extra(request, obj, **kwargs)

    def get_formset(self, request, obj=None, **kwargs):
        FormSet = super().get_formset(request, obj, **kwargs)
        pedido_online = self._pedido_online_origen(request, obj)
        if pedido_online is None or not pedido_online.items:
            return FormSet

        # Ojo: el prellenado SOLO debe aplicarse en el GET (render inicial).
        # Si se inyecta `initial` también en el POST, Django compara cada
        # fila "extra" contra ese `initial` vía `form.has_changed()` para
        # decidir si la guarda — y como el dueño puede guardar los valores
        # sugeridos tal cual (sin tocar nada), `has_changed()` da `False` y
        # `BaseModelFormSet.save_new_objects()` descarta la fila en
        # silencio (confirmado con un test HTTP real: el Presupuesto se
        # crea pero sin ningún PresupuestoItem). En el POST, Django ya tiene
        # los datos reales en `request.POST`; no hace falta ni conviene
        # pasarle `initial`.
        if request.method == "POST":
            return FormSet

        # Match por SKU contra Producto — igual criterio que
        # `PedidoOnlineAdmin.items_display` (cruza por `sku`, respeta
        # `is_active=True` porque es lo que exige `PresupuestoItem.producto`
        # vía `limit_choices_to`, ver models.py). Sin match (falta `sku` en
        # el item, o ningún Producto activo lo tiene cargado todavía) la fila
        # queda con `producto` en blanco y solo `quantity` prellenada — nunca
        # se omite la fila ni se rompe el prellenado del resto.
        skus = {item.get("sku") for item in pedido_online.items if item.get("sku")}
        producto_pk_por_sku = (
            {p.sku: p.pk for p in Producto.objects.filter(sku__in=skus, is_active=True)}
            if skus
            else {}
        )
        initial = []
        for item in pedido_online.items:
            fila = {"quantity": item.get("quantity") or 1}
            sku = item.get("sku")
            if sku and sku in producto_pk_por_sku:
                fila["producto"] = producto_pk_por_sku[sku]
            initial.append(fila)

        class FormSetPrellenadoDesdePedidoOnline(FormSet):
            def __init__(self, *args, **fs_kwargs):
                fs_kwargs.setdefault("initial", initial)
                super().__init__(*args, **fs_kwargs)

        return FormSetPrellenadoDesdePedidoOnline


class ProductionJobInline(admin.TabularInline):
    model = ProductionJob
    extra = 0
    autocomplete_fields = ("producto", "machine")
    fields = (
        "producto",
        "pieza",
        "quantity",
        "machine",
        "order",
        "status",
        "print_hours_display",
        "estimated_start",
        "estimated_print_end",
    )
    readonly_fields = (
        "pieza",
        "print_hours_display",
        "estimated_start",
        "estimated_print_end",
    )

    @admin.display(description=_("Horas impr."))
    def print_hours_display(self, obj):
        return format_hours(obj.print_hours) if obj.pk else "-"


@admin.register(Presupuesto)
class PresupuestoAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "client_name",
        "para_stock",
        "status",
        "listo_display",
        "total_pieces",
        "total_display",
        "due_date_display",
        "pdf_button",
        "created_at",
    )
    list_filter = ("status", "para_stock", "vendedor")
    search_fields = ("client_name", "description", "vendedor")
    # Autoguardado del listado (04/12/2026): estos cambios piden confirmación antes de guardarse.
    autoguardado_confirmar = {"status": {
        "APPROVED": _("Cambia el estado del pedido: puede mover stock, plata y avisar al equipo."),
        "COMPLETED": _("Cambia el estado del pedido: puede mover stock, plata y avisar al equipo."),
        "CANCELLED": _("Cambia el estado del pedido: puede mover stock, plata y avisar al equipo."),
    }}
    list_editable = ("status",)
    inlines = (PresupuestoItemInline, PagoPresupuestoInline, ProductionJobInline)
    formfield_overrides = DECIMAL_LOCALIZE
    readonly_fields = (
        "totals_summary",
        "production_summary",
        "pdf_link",
        "prioridad_display",
    )

    @admin.display(description=_("Prioridad en la cola"))
    def prioridad_display(self, obj):
        if not obj or not obj.pk:
            return gettext("Sale del cliente (menú Clientes).")
        return obj.get_prioridad_display()
    actions = ("approve_presupuestos", "terminar_post_impresion", "marcar_entregado", "cancelar_presupuestos")

    def get_actions(self, request):
        acciones = super().get_actions(request)
        from equipo import aprobaciones
        if aprobaciones.con_aprobacion(request.user):  # cambia estados con aprobación de Lucas (desde el estado)
            for a in ("approve_presupuestos", "terminar_post_impresion", "marcar_entregado", "cancelar_presupuestos"):
                acciones.pop(a, None)
        elif not aprobaciones.puede_aprobar(request.user):  # confirmar (pasar a producción) es solo de Lucas
            acciones.pop("approve_presupuestos", None)
        return acciones

    # ---- Borrar: solo lo que no dejó huella (ver Presupuesto.motivo_no_borrar). Una venta aprobada se CANCELA.
    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.motivo_no_borrar():
            return False   # sin botón «Eliminar» en el detalle
        return super().has_delete_permission(request, obj)

    def _borrar_borradores_de_caja(self, presupuestos):
        from caja.models import MovimientoCaja

        MovimientoCaja.objects.filter(presupuesto__in=presupuestos, estado=MovimientoCaja.Estado.BORRADOR).delete()

    def delete_model(self, request, obj):
        motivo = obj.motivo_no_borrar()
        if motivo:
            self.message_user(request, gettext("No se borró el presupuesto #%(pk)s: %(motivo)s.") % {"pk": obj.pk, "motivo": motivo},
                              level=messages.ERROR)
            return
        self._borrar_borradores_de_caja([obj])
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        protegidos = [p for p in queryset if p.motivo_no_borrar()]
        for p in protegidos:
            self.message_user(request, gettext("No se borró el presupuesto #%(pk)s (%(cliente)s): %(motivo)s.")
                              % {"pk": p.pk, "cliente": p.client_name, "motivo": p.motivo_no_borrar()}, level=messages.ERROR)
        borrables = queryset.exclude(pk__in=[p.pk for p in protegidos])
        self._borrar_borradores_de_caja(list(borrables))
        super().delete_queryset(request, borrables)

    fieldsets = (
        (None, {"fields": ("client_name", "prioridad_display", "vendedor", "para_stock", "description", "status")}),
        (_("Precio del pedido"), {"fields": ("fixed_cost", "totals_summary")}),
        (
            _("Producción y entrega"),
            {
                "fields": (
                    "production_summary",
                    "due_date",
                    "due_date_is_manual",
                )
            },
        ),
        (
            _("Envío"),
            {
                "fields": (
                    "forma_entrega",
                    ("costo_envio", "envio_cobrado_al_cliente"),
                    "direccion_envio",
                    "seguimiento_envio",
                )
            },
        ),
        (
            _("Fechas"),
            {
                "classes": ("collapse",),
                "fields": (
                    "created_at",
                    "sent_at",
                    "approved_at",
                    "production_started_at",
                    "production_finished_at",
                    "ready_at",
                    "completed_at",
                    "delivered_by",
                ),
            },
        ),
        (_("Documento"), {"fields": ("pdf_link",)}),
    )

    # --- PDF ---
    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                "<int:pk>/pdf/",
                self.admin_site.admin_view(self.presupuesto_pdf_view),
                name="budgets_presupuesto_pdf",
            ),
        ]
        return custom + urls

    def presupuesto_pdf_view(self, request, pk):
        presupuesto = self.get_object(request, pk)
        if presupuesto is None:
            return HttpResponse(gettext("Presupuesto no encontrado."), status=404)
        pdf_bytes = render_presupuesto_pdf(presupuesto)
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = (
            f'inline; filename="{presupuesto_pdf_filename(presupuesto)}"'
        )
        return response

    def response_add(self, request, obj, post_url_continue=None):
        """
        Si este alta vino del botón "Cargar como Presupuesto" de
        `PedidoOnlineAdmin` (ver `cargar_como_presupuesto_display` más
        arriba en este archivo), vincula automáticamente ese `PedidoOnline`
        al `Presupuesto` recién creado — mismo efecto que confirmarlo a mano
        desde su propio admin (`estado=CONFIRMADO`, `revisado=True`), para
        no obligar a repetir ese paso.

        `pedido_online_id` viaja en el querystring con el que se abrió este
        form de alta. El template de admin (`change_form.html`) no declara
        un `action` propio en el `<form>` — así que el navegador reenvía el
        POST a la URL actual, que sigue incluyendo el querystring original;
        por eso `request.GET` (no el body) tiene el dato acá, aunque este
        método corre dentro de un request POST.

        `presupuesto__isnull=True` en el filtro es la guarda contra reusar
        el mismo link dos veces (ej. doble click, o volver atrás con el
        botón del navegador y volver a enviar el form): la segunda vez ya
        no encuentra un `PedidoOnline` sin vincular con ese id y no hace
        nada, en vez de pisar un vínculo ya hecho a otro Presupuesto.
        """
        pedido_online_id = request.GET.get("pedido_online_id")
        if pedido_online_id:
            actualizados = PedidoOnline.objects.filter(
                pk=pedido_online_id, presupuesto__isnull=True
            ).update(
                presupuesto=obj,
                estado=PedidoOnline.Estado.CONFIRMADO,
                revisado=True,
            )
            if actualizados:
                self.message_user(
                    request,
                    gettext(
                        "Presupuesto #%(pk)s vinculado automáticamente al "
                        "pedido online que lo originó (se marcó como "
                        "Confirmado). Ojo: el precio de las líneas es el de "
                        "costeo actual, no necesariamente el que pagó el "
                        "cliente online — revisalo antes de aprobar."
                    )
                    % {"pk": obj.pk},
                    level=messages.SUCCESS,
                )
        return super().response_add(request, obj, post_url_continue)

    @admin.display(description=_("PDF"))
    def pdf_button(self, obj):
        url = reverse("admin:budgets_presupuesto_pdf", args=[obj.pk])
        return mark_safe(
            f'<a class="button" href="{url}" target="_blank">'
            + gettext("PDF cliente")
            + "</a>"
        )

    @admin.display(description=_("PDF para el cliente"))
    def pdf_link(self, obj):
        if not obj.pk:
            return gettext("Guardá el presupuesto para poder generar el PDF.")
        url = reverse("admin:budgets_presupuesto_pdf", args=[obj.pk])
        return mark_safe(
            f'<a class="button" href="{url}" target="_blank">'
            + gettext("Descargar PDF para el cliente")
            + "</a>"
        )

    @admin.display(description=_("Sin producción"))
    def listo_display(self, obj):
        # Pedido aprobado que se sirvió 100% del stock: no generó trabajos, así
        # que está listo para entregar y marcar como Completado.
        if obj.is_ready_to_deliver:
            return mark_safe(
                '<b style="color:#15803d;">✓ '
                + gettext("Listo para entregar")
                + "</b>"
            )
        return "—"

    @admin.display(description=_("Total pedido"))
    def total_display(self, obj):
        return mostrar(obj.total)

    @admin.display(description=_("Entrega"))
    def due_date_display(self, obj):
        if not obj.due_date:
            return "—"
        fecha = timezone.localtime(obj.due_date).strftime("%d/%m %H:%M")
        return f"{fecha}{' ✋' if obj.due_date_is_manual else ''}"

    @admin.display(description=_("Producción y entrega"))
    def production_summary(self, obj):
        if not obj.pk:
            return gettext("Guardá el presupuesto y aprobalo para generar la cola.")
        jobs = obj.jobs.select_related("producto", "machine").all()
        if not jobs:
            return mark_safe(
                gettext(
                    "Todavía no hay trabajos de producción. Se generan al "
                    "<b>aprobar</b> el presupuesto."
                )
            )
        rows = ""
        for job in jobs:
            maquina = job.machine.name if job.machine else gettext("(sin máquina)")
            fin = (
                timezone.localtime(job.estimated_print_end).strftime("%d/%m %H:%M")
                if job.estimated_print_end
                else "—"
            )
            rows += gettext(
                "&nbsp;&nbsp;%(producto)s ×%(qty)s → <b>%(maquina)s</b> "
                "(%(hours)s, fin impr. %(fin)s, %(done)s/%(total)s corridas de gcode)<br>"
            ) % {
                "producto": job.producto,
                "qty": job.quantity,
                "maquina": maquina,
                "hours": format_hours(job.print_hours),
                "fin": fin,
                "done": job.completed_runs,
                "total": job.gcode_runs,
            }
        entrega = (
            timezone.localtime(obj.estimated_delivery).strftime("%d/%m/%Y %H:%M")
            if obj.estimated_delivery
            else "—"
        )
        return mark_safe(
            f"{rows}"
            "&nbsp;&nbsp;" + gettext("Impresión total:") + f" <b>{format_hours(obj.total_print_hours)}</b><br>"
            "&nbsp;&nbsp;" + gettext("Post-proceso total:") + f" <b>{obj.total_post_processing_minutes} min</b><br>"
            "&nbsp;&nbsp;<b>" + gettext("ENTREGA ESTIMADA:") + f" {entrega}</b>"
        )

    def save_model(self, request, obj, form, change):
        # Pedido para stock sin cliente: completamos el nombre solo, así el campo
        # (obligatorio) no molesta y queda claro en los listados.
        if obj.para_stock and not obj.client_name.strip():
            obj.client_name = gettext("Reposición de stock")
        # Si el usuario tocó la fecha de entrega a mano, la marcamos como manual
        # para que el recalculo de la cola no la pise.
        if change and "due_date" in form.changed_data:
            obj.due_date_is_manual = bool(obj.due_date)
        # Guardamos el estado anterior para detectar el cambio de estado y
        # disparar sus efectos (fechas + cola) en save_related, cuando ya
        # están guardados los ítems. En un alta, el estado previo es Borrador.
        if change:
            request._old_presupuesto_status = (
                type(obj).objects.filter(pk=obj.pk)
                .values_list("status", flat=True)
                .first()
            )
        else:
            request._old_presupuesto_status = Presupuesto.Status.DRAFT
        # Editar un pedido confirmado (27/11/2026): foto de las líneas ANTES de guardar la edición, para devolver lo
        # correcto y recalcular en save_related.
        request._items_antes = None
        if change:
            previo = type(obj).objects.filter(pk=obj.pk).first()
            if previo and previo.status in Presupuesto.ESTADOS_EDITABLES and previo.stock_provisioned:
                request._items_antes = previo.foto_items()
        super().save_model(request, obj, form, change)

    def save_formset(self, request, form, formset, change):
        # Trabajos de producción editados desde este inline: el formset los
        # guarda directo (sin pasar por ProductionJobAdmin.save_model), así
        # que si alguno pasó a "Imprimiendo" acá mismo le marcamos el inicio
        # real. Si no, `compute_schedule` no tiene de dónde tomar el inicio y
        # lo recalcula desde "ahora" cada vez que se entra a la cola (las
        # fechas "flotan" en vez de quedar fijas). El resto de los efectos
        # (impreso/cancelado) ya se manejan después en save_related.
        if formset.model is ProductionJob:
            instances = formset.save(commit=False)
            for deleted in formset.deleted_objects:
                deleted.delete()
            for job in instances:
                if job.status == ProductionJob.Status.PRINTING and not job.started_at:
                    job.started_at = timezone.now()
                job.save()
            formset.save_m2m()
        elif formset.model is PagoPresupuesto:
            quien = request.user.get_full_name() or request.user.get_username()
            instances = formset.save(commit=False)
            for deleted in formset.deleted_objects:
                deleted.delete()
            for pago in instances:
                if not pago.pk:
                    pago.cargado_por = quien[:60]
                pago.save()
        else:
            super().save_formset(request, form, formset, change)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        obj = form.instance

        items_antes = getattr(request, "_items_antes", None)
        if items_antes is not None and obj.status == getattr(request, "_old_presupuesto_status", None):
            firma = lambda items: sorted((i.pk, i.producto_id, i.quantity) for i in items)  # noqa: E731
            if firma(items_antes) != firma(obj.items.all()):
                r = obj.recalcular_pedido(items_antes) or {}
                cancelados = (r.get("devuelto") or {}).get("jobs_cancelled", 0)
                nuevos = obj.jobs.exclude(status=ProductionJob.Status.CANCELLED).filter(
                    status=ProductionJob.Status.PENDING).count()
                self.message_user(
                    request,
                    gettext(
                        "Pedido #%(pk)s editado y recalculado: se devolvió lo que no se había impreso "
                        "(%(cancelados)s trabajo/s), se rearmó la cola (%(nuevos)s trabajo/s en cola) y se "
                        "actualizaron stock, entrega y saldo. Lo ya impreso se conservó."
                    )
                    % {"pk": obj.pk, "cancelados": cancelados, "nuevos": nuevos},
                )
                if r.get("shortages"):
                    self._message_approval(request, obj, {"shortages": r["shortages"]})

        # Con OK de Lucas (04/12/2026): Dana pide cualquier cambio de estado; el resto (menos Lucas) pide el pase a
        # producción. El pedido queda como estaba y se le pide a Lucas (equipo.aprobaciones). Lo demás se guarda.
        from equipo import aprobaciones
        old_status = getattr(request, "_old_presupuesto_status", None)
        if old_status is not None and old_status != obj.status and aprobaciones.necesita_ok_de_lucas(
                request.user, old_status, obj.status):
            nuevo = obj.status
            obj.status = old_status
            obj.save(update_fields=["status", "updated_at"])
            aprobaciones.pedir(request.user, "estado", presupuesto=obj, estado=nuevo,
                               estado_nombre=str(Presupuesto.Status(nuevo).label))
            self.message_user(
                request,
                gettext("Pedido #%(pk)s: le pediste a Lucas que lo pase a «%(estado)s». Queda como estaba hasta que "
                        "él lo apruebe.") % {"pk": obj.pk, "estado": Presupuesto.Status(nuevo).label},
                level=messages.WARNING,
            )

        # Si el estado cambió desde el dropdown, seteamos las fechas y
        # disparamos los efectos (al aprobar: genera la cola de producción).
        old_status = getattr(request, "_old_presupuesto_status", None)
        if old_status is not None and old_status != obj.status:
            # Si el estado salta directo a Aprobado/En producción/Completado
            # sin pasar antes por Aprobado (p. ej. desde el dropdown del
            # listado), igual se va a generar la cola/descontar stock acá
            # abajo (ver Presupuesto.apply_status_change): el chequeo de
            # "diseño listo" tiene que valer también en ese salto, si no se
            # termina produciendo algo sin diseño confirmado.
            dispara_produccion = (
                obj.status
                in (
                    Presupuesto.Status.APPROVED,
                    Presupuesto.Status.IN_PRODUCTION,
                    Presupuesto.Status.POST_PRINT,
                    Presupuesto.Status.READY,
                    Presupuesto.Status.COMPLETED,
                )
                and not obj.stock_provisioned
            )
            falta_sena = obj.sena_faltante() if dispara_produccion else 0
            result = obj.apply_status_change(old_status)
            if obj.status == Presupuesto.Status.APPROVED:
                self._message_approval(request, obj, result)
            elif dispara_produccion and result is not None:
                # Saltó directo a En producción/Completado: mismo aviso que
                # al aprobar (piezas servidas de stock, faltantes, etc.).
                self._message_approval(request, obj, result)
            elif obj.status == Presupuesto.Status.CANCELLED:
                self._message_cancellation(request, obj, result)
            if falta_sena > 0:  # 04/12/2026: no frena, pero se avisa (y la tarjeta lo marca en rojo)
                self.message_user(
                    request,
                    gettext("Pedido #%(pk)s confirmado sin la seña completa: faltan $%(falta)s.")
                    % {"pk": obj.pk, "falta": f"{falta_sena:,.2f}"},
                    level=messages.WARNING,
                )

        # Si algún trabajo quedó marcado como "Impreso" desde el inline:
        # el material ya se descontó al aprobar; acá sumamos la sobrante del
        # gcode al stock de la pieza y marcamos el fin real. (Los trabajos del
        # modo anterior sin pieza recién acá descuentan su material.)
        for job in obj.jobs.filter(status=ProductionJob.Status.DONE):
            if not job.finished_at:
                job.finished_at = timezone.now()
                job.save(update_fields=["finished_at"])
            job.consume_stock()  # no-op si ya se descontó al aprobar
            surplus = job.register_surplus()
            if surplus:
                self.message_user(
                    request,
                    gettext(
                        "Trabajo '%(job)s' impreso: %(surplus)s unidad(es) "
                        "sobrante(s) se sumaron al stock de la pieza."
                    )
                    % {"job": job, "surplus": surplus},
                )
            # Recalcula las horas impresas de la máquina y guarda el trabajo en
            # su historial (igual que al marcarlo Impreso desde la cola).
            if job.machine_id:
                job.machine.recalc_printed_hours()
            job.register_history()

        # Si algún trabajo quedó cancelado desde el inline, también lo dejamos
        # registrado en el historial de su máquina (estado Cancelado).
        for job in obj.jobs.filter(status=ProductionJob.Status.CANCELLED):
            job.register_history(estado=HistorialImpresion.Estado.CANCELADO)

        # El estado del presupuesto sigue a la cola de producción: si los
        # trabajos avanzaron (imprimiendo / impresos), el pedido avanza de etapa.
        if obj.sync_status_from_jobs():
            self.message_user(
                request,
                gettext(
                    "El pedido pasó a '%(status)s' según el estado de sus "
                    "trabajos de producción."
                )
                % {"status": obj.get_status_display()},
            )

        # Pedido para stock recién completado: avisamos qué se sumó al stock de
        # productos terminados (el alta ya la hizo el modelo, de forma idempotente).
        if (
            obj.para_stock
            and obj.status == Presupuesto.Status.COMPLETED
            and old_status != Presupuesto.Status.COMPLETED
            and obj.finished_stock_added
        ):
            detalle = ", ".join(
                f"{item.quantity}× {item.producto}"
                for item in obj.items.select_related("producto").all()
                if item.quantity > 0
            )
            if detalle:
                self.message_user(
                    request,
                    gettext(
                        "Pedido de stock #%(pk)s completado: se sumó al stock de "
                        "productos terminados — %(detalle)s."
                    )
                    % {"pk": obj.pk, "detalle": detalle},
                )

        # Tras guardar trabajos/ítems, recalcula cola y entrega estimada.
        if obj.jobs.exists():
            obj.refresh_delivery()

    @admin.display(description=_("Resumen del presupuesto"))
    def totals_summary(self, obj):
        if not obj.pk:
            return gettext("Guardá el presupuesto y agregá productos para ver el total.")
        c_u = gettext("c/u")
        rows = "".join(
            f"&nbsp;&nbsp;{item.producto.name} × {item.quantity} "
            f"(${item.effective_unit_price} {c_u}): ${item.line_total}<br>"
            for item in obj.items.select_related("producto").all()
        )
        sin_productos = "&nbsp;&nbsp;" + gettext("(sin productos todavía)") + "<br>"
        piezas = gettext("%(n)s pieza/s") % {"n": obj.total_pieces}
        return mark_safe(
            f"{rows or sin_productos}"
            "&nbsp;&nbsp;" + gettext("Productos:") + f" ${obj.items_total}<br>"
            "&nbsp;&nbsp;" + gettext("Costo fijo:") + f" ${obj.fixed_cost}<br>"
            "&nbsp;&nbsp;" + gettext("Subtotal:") + f" ${obj.subtotal}<br>"
            "&nbsp;&nbsp;<b>" + gettext("TOTAL:") + f" ${obj.total}</b> "
            f"({piezas})<br>"
            "&nbsp;&nbsp;<b>" + gettext("Beneficio total del pedido:") + f" ${obj.profit_total}</b><br>"
            + self._cobro_resumen(obj)
        )

    def _cobro_resumen(self, obj):
        if not obj.pagos.exists():
            falta = obj.sena_faltante()
            if obj.para_stock or not falta:
                return ""
            return "&nbsp;&nbsp;" + gettext("Seña pendiente (50%):") + " " + mostrar(falta)
        envio = (
            "&nbsp;&nbsp;" + gettext("Envío a cargo del cliente:") + f" ${obj.costo_envio}<br>"
            if obj.envio_cobrado_al_cliente and obj.costo_envio else ""
        )
        return (
            envio
            + "&nbsp;&nbsp;" + gettext("Cobrado:") + f" ${obj.total_cobrado}<br>"
            + "&nbsp;&nbsp;<b>" + gettext("Saldo:") + f" ${obj.saldo}</b>"
        )

    def _message_approval(self, request, obj, result):
        """Avisos al aprobar: piezas que salieron de stock + faltantes de material."""
        result = result or {}
        from_stock = result.get("from_stock") or []
        from_finished = result.get("from_finished") or []
        shortages = result.get("shortages") or []
        esperando = result.get("esperando_diseno") or []

        if esperando:
            self.message_user(
                request,
                gettext(
                    "Presupuesto #%(pk)s confirmado. Estos productos esperan Diseño listo y no se imprimen "
                    "hasta que Lucas lo marque (ahí entran solos a la cola, con el precio final): %(productos)s."
                )
                % {"pk": obj.pk, "productos": ", ".join(sorted(set(esperando)))},
                level=messages.WARNING,
            )

        esperando_costeo = result.get("esperando_costeo") or []
        if esperando_costeo:
            self.message_user(
                request,
                gettext(
                    "Presupuesto #%(pk)s: estos productos no tienen ficha de costeo (piezas, gramos, minutos) y no "
                    "entran a la cola ni descuentan material hasta que se cargue: %(productos)s."
                )
                % {"pk": obj.pk, "productos": ", ".join(sorted(set(esperando_costeo)))},
                level=messages.WARNING,
            )

        if from_finished:
            detalle = ", ".join(
                f'{r["units"]}× {r["producto"]}' for r in from_finished
            )
            self.message_user(
                request,
                gettext(
                    "Presupuesto #%(pk)s: se sirvieron del stock de productos "
                    "terminados (no se vuelven a producir): %(detalle)s."
                )
                % {"pk": obj.pk, "detalle": detalle},
            )

        if from_stock:
            detalle = ", ".join(f'{r["units"]}× {r["pieza"]}' for r in from_stock)
            self.message_user(
                request,
                gettext(
                    "Presupuesto #%(pk)s: se tomaron piezas del stock (no se "
                    "vuelven a imprimir): %(detalle)s."
                )
                % {"pk": obj.pk, "detalle": detalle},
            )

        if shortages:
            items = ", ".join(
                gettext("%(item)s (faltaron %(missing)s)")
                % {"item": s["item"], "missing": s["missing"]}
                for s in shortages
            )
            self.message_user(
                request,
                gettext(
                    "Presupuesto #%(pk)s aprobado y en cola. Ojo: el stock no "
                    "alcanzó al descontar: %(items)s. Quedó en negativo: hay que "
                    "comprar. La fecha de entrega estimada NO cuenta la espera de "
                    "esa compra."
                )
                % {"pk": obj.pk, "items": items},
                level=messages.WARNING,
            )
        elif obj.is_ready_to_deliver:
            # Se sirvió entero del stock: no hay nada que imprimir.
            self.message_user(
                request,
                gettext(
                    "Presupuesto #%(pk)s aprobado y servido 100%% del stock: NO "
                    "genera producción. Está LISTO PARA ENTREGAR — usá la acción "
                    "«Marcar como entregado» para completarlo."
                )
                % {"pk": obj.pk},
                level=messages.SUCCESS,
            )
        else:
            self.message_user(
                request,
                gettext(
                    "Presupuesto #%(pk)s aprobado: se descontó el inventario y se "
                    "generó la cola de producción."
                )
                % {"pk": obj.pk},
            )

    @admin.action(description=_("Aprobar presupuesto(s) y generar cola de producción"))
    def approve_presupuestos(self, request, queryset):
        for presupuesto in queryset:
            try:
                result = presupuesto.approve()
            except (PresupuestoNotApprovableError, DisenoNoListoError) as exc:
                self.message_user(request, str(exc), level=messages.ERROR)
                continue
            self._message_approval(request, presupuesto, result)

    @admin.action(description=_("Terminar post-impresión (pasa a Listo para entregar)"))
    def terminar_post_impresion(self, request, queryset):
        for presupuesto in queryset:
            if presupuesto.terminar_post_impresion():
                self.message_user(
                    request,
                    gettext("Presupuesto #%(pk)s: %(estado)s.")
                    % {"pk": presupuesto.pk, "estado": presupuesto.get_status_display().lower()},
                )
            else:
                self.message_user(
                    request,
                    gettext("Presupuesto #%(pk)s: no está en post-impresión (está %(estado)s).")
                    % {"pk": presupuesto.pk, "estado": presupuesto.get_status_display().lower()},
                    level=messages.WARNING,
                )

    @admin.action(description=_("Marcar como entregado"))
    def marcar_entregado(self, request, queryset):
        quien = request.user.get_full_name() or request.user.get_username()
        for presupuesto in queryset:
            if not presupuesto.marcar_entregado(quien):
                self.message_user(
                    request,
                    gettext(
                        "Presupuesto #%(pk)s: no está listo para entregar "
                        "(está %(estado)s). No se marcó entregado."
                    )
                    % {"pk": presupuesto.pk, "estado": presupuesto.get_status_display().lower()},
                    level=messages.WARNING,
                )
                continue
            self.message_user(
                request,
                gettext("Presupuesto #%(pk)s marcado como entregado.")
                % {"pk": presupuesto.pk},
            )

    def _message_cancellation(self, request, obj, result):
        """Avisos al cancelar: qué se devolvió al stock y qué trabajos se cancelaron."""
        result = result or {}
        filaments = result.get("filaments") or []
        aggregates = result.get("aggregates") or []
        piezas = result.get("piezas") or []
        finished = result.get("finished") or []
        jobs_cancelled = result.get("jobs_cancelled") or 0

        if not (filaments or aggregates or piezas or finished or jobs_cancelled):
            self.message_user(
                request,
                gettext(
                    "Presupuesto #%(pk)s cancelado. No había inventario que devolver."
                )
                % {"pk": obj.pk},
            )
            return

        partes = []
        if jobs_cancelled:
            partes.append(
                gettext("%(n)s trabajo(s) cancelado(s)") % {"n": jobs_cancelled}
            )
        if filaments:
            det = ", ".join(f'{f["grams"]} g de {f["item"]}' for f in filaments)
            partes.append(gettext("filamento devuelto: %(det)s") % {"det": det})
        if aggregates:
            det = ", ".join(f'{a["units"]}× {a["item"]}' for a in aggregates)
            partes.append(gettext("agregados devueltos: %(det)s") % {"det": det})
        if finished:
            det = ", ".join(f'{f["units"]}× {f["producto"]}' for f in finished)
            partes.append(
                gettext("productos terminados devueltos: %(det)s") % {"det": det}
            )
        if piezas:
            det = ", ".join(
                f'{p["units"]}× {p["pieza"]} ({p["motivo"]})' for p in piezas
            )
            partes.append(gettext("piezas al stock: %(det)s") % {"det": det})
        self.message_user(
            request,
            gettext("Presupuesto #%(pk)s cancelado. Se revirtió el inventario — ")
            % {"pk": obj.pk}
            + "; ".join(partes)
            + ".",
        )

    @admin.action(description=_("Cancelar presupuesto(s) y devolver el inventario"))
    def cancelar_presupuestos(self, request, queryset):
        for presupuesto in queryset:
            if presupuesto.status == Presupuesto.Status.CANCELLED:
                self.message_user(
                    request,
                    gettext("Presupuesto #%(pk)s ya estaba cancelado.")
                    % {"pk": presupuesto.pk},
                    level=messages.WARNING,
                )
                continue
            result = presupuesto.cancel()
            self._message_cancellation(request, presupuesto, result)


# ===========================================================================
#  MÉTRICAS (panel de KPIs)
# ===========================================================================


class _MetricsDashboardAdmin(admin.ModelAdmin):
    """
    Base común de los paneles de solo lectura de KPIs (Métricas y Panel de
    ventas): ambos comparten el motor de cálculo (`budgets.metrics`), la
    navegación por período (semana/mes/año + dropdown de mes) y el export a
    Excel; solo cambian el template (qué secciones muestran) y el título.

    Las subclases definen `change_list_template` y `dashboard_title`. El
    export a PDF (además del de Excel) también es compartido: cada subclase
    define `pdf_template` (el template imprimible propio, sin el chrome del
    admin ni Chart.js — xhtml2pdf no soporta JS) y `pdf_slug` (para el nombre
    del archivo descargado).
    """

    dashboard_title = ""
    pdf_template = ""
    pdf_slug = "panel"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        period = request.GET.get("period", "month")
        if period not in PERIODS:
            period = "month"

        # En la pestaña "Mes" se puede elegir un mes/año puntual con
        # ?date=YYYY-MM. Si falta o es inválido, siempre cae en el mes actual
        # (comportamiento default de build_metrics con now=None).
        selected_month = None
        if period == "month":
            date_param = request.GET.get("date", "")
            try:
                anio_str, mes_str = date_param.split("-")
                anio, mes = int(anio_str), int(mes_str)
                if 1 <= mes <= 12 and 2000 <= anio <= 2100:
                    selected_month = timezone.make_aware(
                        datetime(anio, mes, 1), timezone.get_current_timezone()
                    )
            except (ValueError, AttributeError):
                selected_month = None

        metrics = build_metrics(period, now=selected_month)

        # Descarga de la planilla de Excel.
        if request.GET.get("export") == "xlsx":
            fname, content = export_xlsx(metrics)
            response = HttpResponse(
                content,
                content_type=(
                    "application/vnd.openxmlformats-officedocument."
                    "spreadsheetml.sheet"
                ),
            )
            response["Content-Disposition"] = f'attachment; filename="{fname}"'
            return response

        # Descarga del PDF imprimible (mismos datos que la página, sin el
        # chrome del admin ni los gráficos de Chart.js).
        if request.GET.get("export") == "pdf":
            ctx = {
                "dashboard_title": self.dashboard_title,
                "generated_at": timezone.localtime(timezone.now()).strftime(
                    "%d/%m/%Y %H:%M"
                ),
                **template_context(metrics),
            }
            pdf_bytes = render_metrics_pdf(self.pdf_template, ctx)
            response = HttpResponse(pdf_bytes, content_type="application/pdf")
            fname = metrics_pdf_filename(self.pdf_slug, metrics["period"])
            response["Content-Disposition"] = f'attachment; filename="{fname}"'
            return response

        # Opciones del dropdown de mes: últimos 24 meses (más reciente primero),
        # contados desde el mes actual real (no desde el mes elegido).
        month_options = []
        real_now = timezone.localtime(timezone.now()).replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )
        cursor = real_now
        for _ in range(24):
            month_options.append(
                {
                    "value": cursor.strftime("%Y-%m"),
                    "date": cursor,
                }
            )
            cursor = (
                cursor.replace(year=cursor.year - 1, month=12)
                if cursor.month == 1
                else cursor.replace(month=cursor.month - 1)
            )
        selected_date_value = (
            timezone.localtime(selected_month).strftime("%Y-%m")
            if selected_month
            else real_now.strftime("%Y-%m")
        )

        context = {
            **self.admin_site.each_context(request),
            "title": self.dashboard_title,
            "periods": [
                {"key": k, "label": v["label"], "active": k == period}
                for k, v in PERIODS.items()
            ],
            "month_options": month_options,
            "selected_date_value": selected_date_value,
            "selected_date": selected_month or real_now,
            **template_context(metrics),
            **(extra_context or {}),
        }
        return TemplateResponse(request, self.change_list_template, context)


@admin.register(Metricas)
class MetricasAdmin(_MetricsDashboardAdmin):
    """
    Panel de solo lectura con KPIs de producción, inventario, costos y
    resultado por período (semana / mes / año), gráficos (Chart.js) y export
    a Excel. Las ventas y el estado de cobro viven aparte, en Panel de ventas
    (`MetricasVentasAdmin` abajo).
    """

    change_list_template = "admin/budgets/metricas.html"
    dashboard_title = _("Panel de métricas")
    pdf_template = "budgets/metricas_pdf.html"
    pdf_slug = "panel_de_metricas"


@admin.register(MetricasVentas)
class MetricasVentasAdmin(_MetricsDashboardAdmin):
    """
    Panel de solo lectura con los KPIs de ventas (facturación, conversión,
    margen, ranking de productos/clientes) y el estado de cobro por período.
    Antes eran las secciones "Ventas" y "Panel de ventas (cobros)" del Panel
    de métricas; se separaron a su propia página para no mezclar todo en un
    solo dashboard larguísimo.
    """

    change_list_template = "admin/budgets/metricas_ventas.html"
    dashboard_title = _("Panel de ventas")
    pdf_template = "budgets/metricas_ventas_pdf.html"
    pdf_slug = "panel_de_ventas"


@admin.register(PanelCostos)
class PanelCostosAdmin(_MetricsDashboardAdmin):
    """
    Panel de solo lectura con la composición del costo de producción
    (material, mano de obra, máquina, agregados) por período. Antes era la
    sección "Costos de producción" del Panel de métricas; se separó a su
    propia página para no mezclar todo en un solo dashboard larguísimo.
    """

    change_list_template = "admin/budgets/panel_costos.html"
    dashboard_title = _("Panel de costos")
    pdf_template = "budgets/panel_costos_pdf.html"
    pdf_slug = "panel_de_costos"




@admin.register(RegistroAgente)
class RegistroAgenteAdmin(admin.ModelAdmin):
    """Solo lectura: lo que escribió Roque, quién lo aprobó y qué pasó."""

    list_display = ("creado", "operacion", "presupuesto", "aprobo")
    list_filter = ("operacion",)
    search_fields = ("aprobo", "clave")
    readonly_fields = ("creado", "operacion", "clave", "presupuesto", "aprobo", "pedido", "resultado")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

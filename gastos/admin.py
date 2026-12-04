from django.contrib import admin
from django.db.models import DecimalField
from django.http import HttpResponse
from django.template.response import TemplateResponse
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy as _

from .metrics import (
    _meses,
    available_years,
    build_gastos_metrics,
    export_xlsx,
    template_context,
)
from .models import (
    AreaResponsable,
    CategoriaGasto,
    Gasto,
    GastoRecurrente,
    MedioPagoGasto,
    PanelGastos,
    TopeGasto,
)
from moneda.servicios import mostrar

# Los campos de cantidad/precio (DecimalField) aceptan tanto coma como punto
# para los decimales (ej: 8500,50 u 8500.50).
DECIMAL_LOCALIZE = {DecimalField: {"localize": True}}


@admin.register(CategoriaGasto)
class CategoriaGastoAdmin(admin.ModelAdmin):
    """
    Categorías de gasto (Administración, Suscripciones, Herramientas, etc.).
    Antes eran opciones fijas en el código; ahora se agregan/editan acá mismo,
    sin tocar nada de programación. Borrar una categoría que ya tenga Gastos o
    Topes cargados está bloqueado para no perder ese historial: hay que
    reasignarlos primero a otra categoría.
    """

    list_display = ("nombre",)
    search_fields = ("nombre",)


@admin.register(AreaResponsable)
class AreaResponsableAdmin(admin.ModelAdmin):
    """
    Áreas responsables (Producción, Ventas, Dirección, etc.). Se agregan/editan
    acá mismo, sin tocar nada de programación. Borrar un área que ya tenga
    Gastos cargados está bloqueado para no perder ese historial: hay que
    reasignarlos primero a otra área.
    """

    list_display = ("nombre",)
    search_fields = ("nombre",)


@admin.register(MedioPagoGasto)
class MedioPagoGastoAdmin(admin.ModelAdmin):
    """
    Medios de pago (Efectivo, Transferencia, Tarjeta, etc.). Se agregan/editan
    acá mismo, sin tocar nada de programación. Borrar un medio que ya tenga
    Gastos cargados está bloqueado para no perder ese historial: hay que
    reasignarlos primero a otro medio.
    """

    list_display = ("nombre",)
    search_fields = ("nombre",)


@admin.register(Gasto)
class GastoAdmin(admin.ModelAdmin):
    list_display = (
        "fecha",
        "categoria",
        "area",
        "tipo",
        "concepto",
        "monto_display",
        "es_recurrente",
        "periodicidad",
        "cuotas_display",
        "proveedor",
        "medio_pago",
    )
    list_filter = ("tipo", "categoria", "area", "es_recurrente", "periodicidad", "medio_pago", "recurrente")
    search_fields = ("concepto", "proveedor", "notas")
    autocomplete_fields = ("categoria", "area", "medio_pago", "recurrente")
    date_hierarchy = "fecha"
    formfield_overrides = DECIMAL_LOCALIZE
    fieldsets = (
        (None, {"fields": ("categoria", "area", "tipo", "concepto", "monto", "fecha")}),
        (_("Pago"), {"fields": ("proveedor", "medio_pago")}),
        (
            _("Recurrencia"),
            {
                "fields": ("recurrente", "es_recurrente", "periodicidad", "cuota_actual", "cuotas_totales"),
                "description": _(
                    "Marcá los gastos fijos (suscripciones, abonos) para que entren "
                    "en el compromiso mensual del panel. Si es un plan de pagos en "
                    "cuotas (ej: una impresora en 12 cuotas), completá \"Cuota "
                    "actual\" y \"Cuotas totales\" para que la proyección anual no "
                    "lo siga contando después de terminar de pagarse."
                ),
            },
        ),
        (_("Notas"), {"fields": ("notas",)}),
    )

    @admin.display(description=_("Monto"), ordering="monto")
    def monto_display(self, obj):
        from budgets.pdf import format_money

        return mostrar(obj.monto)

    @admin.display(description=_("Cuotas"))
    def cuotas_display(self, obj):
        if obj.cuotas_totales and obj.cuota_actual:
            return f"{obj.cuota_actual}/{obj.cuotas_totales}"
        return "-"


class EstadoRecurrenteFilter(admin.SimpleListFilter):
    title = _("este mes")
    parameter_name = "estado"

    def lookups(self, request, model_admin):
        return GastoRecurrente.Estado.choices

    def queryset(self, request, queryset):
        if not self.value():
            return queryset
        hoy = timezone.localdate()
        ids = [r.pk for r in queryset if r.estado(hoy) == self.value()]
        return queryset.filter(pk__in=ids)


@admin.register(GastoRecurrente)
class GastoRecurrenteAdmin(admin.ModelAdmin):
    """
    Gastos que se repiten (suscripciones, abonos, planes en cuotas). Se cargan
    una sola vez; cada mes se tildan los que ya se pagaron y se elige la acción
    «Ya lo pagué»: crea el gasto del mes completo y su egreso de caja.
    El monto se puede corregir directo en la lista (si cambió por el dólar)
    con «Guardar» antes de usar la acción.
    """

    list_display = (
        "concepto",
        "monto",
        "periodicidad",
        "duracion_display",
        "estado_display",
        "ultimo_pago",
        "medio_pago",
        "activo",
    )
    list_editable = ("monto",)
    list_filter = (EstadoRecurrenteFilter, "activo", "duracion", "periodicidad", "categoria")
    search_fields = ("concepto", "proveedor", "notas")
    autocomplete_fields = ("categoria", "area", "medio_pago")
    formfield_overrides = DECIMAL_LOCALIZE
    actions = ("ya_lo_pague",)
    fieldsets = (
        (None, {"fields": ("concepto", "monto", "categoria", "area")}),
        (_("Pago"), {"fields": ("medio_pago", "proveedor", "periodicidad", "dia_de_pago")}),
        (
            _("Duración"),
            {
                "fields": ("duracion", "cuotas_totales", "activo"),
                "description": _(
                    "Sin fin: una suscripción o abono, se pide hasta que lo des de "
                    "baja (desmarcá «Activo»). Con fin: un plan en cuotas (ej: una "
                    "impresora en 12 cuotas), deja de pedirse al pagar la última."
                ),
            },
        ),
        (_("Notas"), {"fields": ("notas",)}),
    )

    @admin.display(description=_("Duración"))
    def duracion_display(self, obj):
        if not obj.tiene_fin:
            return gettext("Sin fin")
        return gettext("Cuota %(n)s de %(t)s") % {
            "n": obj.ultima_cuota, "t": obj.cuotas_totales,
        }

    @admin.display(description=_("Este mes"))
    def estado_display(self, obj):
        from django.utils.html import format_html

        estado = obj.estado()
        color = {
            GastoRecurrente.Estado.PENDIENTE: "#b45309",
            GastoRecurrente.Estado.CARGADO: "#15803d",
        }.get(estado, "#6b7280")
        return format_html(
            '<b style="color:{}">{}</b>', color, GastoRecurrente.Estado(estado).label
        )

    @admin.display(description=_("Último pago"))
    def ultimo_pago(self, obj):
        g = obj.gastos.order_by("-fecha").first()
        if not g:
            return "-"
        from budgets.pdf import format_money

        return f"{g.fecha:%d/%m/%Y} · {mostrar(g.monto)}"

    @admin.action(description=_("Ya lo pagué: cargar el gasto de este mes"))
    def ya_lo_pague(self, request, queryset):
        from django.contrib import messages
        from django.core.exceptions import ValidationError

        hoy = timezone.localdate()
        cargados, salteados = [], []
        quien = request.user.get_full_name() or request.user.get_username()
        for r in queryset:
            try:
                g = r.cargar_pago(hoy=hoy, quien=quien)
            except ValidationError as e:
                salteados.append(" ".join(e.messages))
                continue
            extra = f" (cuota {g.cuota_actual}/{g.cuotas_totales})" if g.cuota_actual else ""
            cargados.append(f"{g.concepto}{extra}")
        if cargados:
            self.message_user(
                request,
                gettext("Cargados: %(l)s.") % {"l": ", ".join(cargados)},
                messages.SUCCESS,
            )
        for s in salteados:
            self.message_user(request, s, messages.WARNING)


@admin.register(TopeGasto)
class TopeGastoAdmin(admin.ModelAdmin):
    list_display = ("categoria", "monto_mensual")
    list_editable = ("monto_mensual",)
    autocomplete_fields = ("categoria",)
    formfield_overrides = DECIMAL_LOCALIZE


@admin.register(PanelGastos)
class PanelGastosAdmin(admin.ModelAdmin):
    """
    Página de solo lectura con el resumen de gastos por mes/año: total, desglose
    por categoría, evolución, comparativo con el período anterior, compromiso
    mensual recurrente, resultado operativo vs ventas y control de topes.
    """

    change_list_template = "admin/gastos/panel.html"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        today = timezone.localdate()
        years = available_years()

        try:
            year = int(request.GET.get("year", today.year))
        except (TypeError, ValueError):
            year = today.year
        if year not in years:
            year = today.year

        raw_month = request.GET.get("month")
        if raw_month in (None, "", "0"):
            month = today.month if raw_month is None else 0
        else:
            try:
                month = int(raw_month)
            except (TypeError, ValueError):
                month = today.month
            if month not in range(1, 13):
                month = 0

        metrics = build_gastos_metrics(year, month or None)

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

        meses = _meses()
        meses_opts = [{"value": 0, "label": gettext("Todo el año"), "active": month == 0}]
        meses_opts += [
            {"value": i, "label": meses[i], "active": month == i}
            for i in range(1, 13)
        ]
        years_opts = [{"value": y, "active": y == year} for y in years]

        context = {
            **self.admin_site.each_context(request),
            "title": gettext("Panel de gastos"),
            "years_opts": years_opts,
            "meses_opts": meses_opts,
            "sel_year": year,
            "sel_month": month,
            **template_context(metrics),
            **(extra_context or {}),
        }
        return TemplateResponse(request, self.change_list_template, context)

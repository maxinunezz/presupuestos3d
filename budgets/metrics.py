"""
Motor de métricas del negocio.

Calcula KPIs de ventas, producción e inventario para un período (semana, mes o
año) y arma las series para los gráficos. Todo el dinero se suma en Python
porque `Presupuesto.total`, `PresupuestoItem.line_total` y `Producto.unit_cost`
son @property (no columnas), así que no se pueden agregar con el ORM. A la
escala del negocio esto es exacto y rápido; si algún día el histórico crece
mucho, conviene precalcular snapshots mensuales.

La fecha que define "cuándo pasó algo":
  - Ventas: approved_at (cuándo se cerró el negocio).
  - Producción: finished_at (cuándo se terminó de imprimir).
  - Compras: confirmed_at.   - Consumo: StockMovement.created_at.
"""

from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy as _

from .models import Pieza, Presupuesto, Producto, Socio
from .pdf import format_money
from moneda.servicios import mostrar, para_grafico
from moneda.unidades import gramos

# Cuántos períodos hacia atrás se grafican en la serie de facturación.
PERIODS = {
    "week": {"label": _("Semana"), "buckets": 8},
    "month": {"label": _("Mes"), "buckets": 12},
    "year": {"label": _("Año"), "buckets": 5},
}

ZERO = Decimal("0")


# ---------------------------------------------------------------------------
#  Períodos (buckets) en hora local
# ---------------------------------------------------------------------------
def _aware(naive: datetime) -> datetime:
    return timezone.make_aware(naive, timezone.get_current_timezone())


def period_bounds(period: str, anchor: datetime):
    """Devuelve (inicio, fin) del bucket que contiene `anchor`, en hora local."""
    local = timezone.localtime(anchor)
    d = local.date()
    if period == "week":
        monday = d - timedelta(days=local.weekday())
        start = datetime.combine(monday, time.min)
        end = start + timedelta(days=7)
    elif period == "year":
        start = datetime.combine(d.replace(month=1, day=1), time.min)
        end = datetime.combine(d.replace(year=d.year + 1, month=1, day=1), time.min)
    else:  # month
        first = d.replace(day=1)
        start = datetime.combine(first, time.min)
        nxt = (
            first.replace(year=first.year + 1, month=1)
            if first.month == 12
            else first.replace(month=first.month + 1)
        )
        end = datetime.combine(nxt, time.min)
    return _aware(start), _aware(end)


def _bucket_label(period: str, start: datetime) -> str:
    local = timezone.localtime(start)
    if period == "week":
        return gettext("Sem ") + local.strftime("%d/%m")
    if period == "year":
        return local.strftime("%Y")
    return local.strftime("%m/%Y")


def make_buckets(period: str, now: datetime):
    """Lista de buckets [más viejo ... actual] para la serie del período."""
    n = PERIODS[period]["buckets"]
    start, end = period_bounds(period, now)
    out = []
    for _ in range(n):
        out.append({"start": start, "end": end, "label": _bucket_label(period, start)})
        end = start
        start = period_bounds(period, start - timedelta(seconds=1))[0]
    out.reverse()
    return out


# ---------------------------------------------------------------------------
#  Cálculo de métricas
# ---------------------------------------------------------------------------
def _approved_in_range(start, end):
    """Presupuestos aprobados en [start, end) con todo prefetch para no hacer N+1.

    Excluye cancelados (ya no son una venta real, aunque quede `approved_at`
    seteado) y pedidos para stock interno (reposición, no facturación a un
    cliente) — así "Facturación"/"Ingresos" coincide con la definición de
    venta real que ya usa el panel de Gastos (`gastos.metrics._ventas_total`).
    """
    return list(
        Presupuesto.objects.filter(approved_at__gte=start, approved_at__lt=end)
        .exclude(status=Presupuesto.Status.CANCELLED)
        .exclude(para_stock=True)
        .prefetch_related(
            "items__producto__producto_piezas__pieza__filament_lines__filament",
            "items__producto__aggregate_lines__aggregate",
        )
    )


def build_metrics(period: str, now: datetime = None) -> dict:
    """
    Devuelve un dict con todas las métricas crudas (Decimals/listas) del período
    actual + la serie de facturación. La vista lo formatea para el template y el
    Excel.
    """
    if period not in PERIODS:
        period = "month"
    now = now or timezone.now()

    buckets = make_buckets(period, now)
    cur = buckets[-1]
    range_start = buckets[0]["start"]
    range_end = buckets[-1]["end"]

    approved_all = _approved_in_range(range_start, range_end)
    cur_approved = [p for p in approved_all if cur["start"] <= p.approved_at < cur["end"]]

    # --- Serie de facturación por bucket (para el gráfico) ---
    serie = []
    for b in buckets:
        total = sum(
            (p.total for p in approved_all if b["start"] <= p.approved_at < b["end"]),
            ZERO,
        )
        serie.append({"label": b["label"], "total": total})

    # =====================  A) VENTAS  =====================
    facturacion = sum((p.total for p in cur_approved), ZERO)
    n_aprobados = len(cur_approved)
    ticket = (facturacion / n_aprobados) if n_aprobados else ZERO
    # Venta diaria promedio: facturación del período actual sobre la cantidad
    # de días que tiene ese período (con period="month" son los días del mes).
    dias_periodo = max((cur["end"] - cur["start"]).days, 1)
    venta_diaria_promedio = facturacion / dias_periodo

    # Conversión por cohorte: de los enviados en el período, cuántos se aprobaron.
    sent_qs = Presupuesto.objects.filter(
        sent_at__gte=cur["start"], sent_at__lt=cur["end"]
    )
    n_enviados = sent_qs.count()
    n_conv = sent_qs.filter(approved_at__isnull=False).count()
    conversion = (n_conv / n_enviados * 100) if n_enviados else None

    # Ranking de productos (período actual): por cantidad y por $.
    # Ranking de clientes: por $ facturado y por cantidad de unidades compradas.
    by_qty = Counter()
    by_money = defaultdict(lambda: ZERO)
    cli_money = defaultdict(lambda: ZERO)
    cli_qty = defaultdict(lambda: ZERO)
    revenue = ZERO
    cost = ZERO
    # Desglose del costo de producción (todos con el costo PROMEDIO, el mismo
    # que ya usa `margen_pct`: prorratea material/máquina asumiendo que las
    # sobrantes de cada corrida se terminan usando/vendiendo).
    cost_material = ZERO
    cost_labor = ZERO
    cost_machine = ZERO
    cost_machine_hours = ZERO
    cost_aggregates = ZERO
    # Desglose de material/agregados por ítem específico (para el detalle del
    # gráfico de "Composición del costo de producción"): mismo criterio $ que
    # cost_material/cost_aggregates (material con el costo PROMEDIO prorrateado
    # por corrida, agregados al costo completo), pero por filamento/agregado.
    fil_money = defaultdict(lambda: ZERO)
    agg_money = defaultdict(lambda: ZERO)
    # Mismo desglose pero en cantidad física (no $), para el detalle
    # desplegable de "Costo de producción": gramos por filamento y cantidad
    # por agregado (con su unidad de medida).
    fil_grams_map = defaultdict(lambda: ZERO)
    agg_qty_map = defaultdict(lambda: ZERO)
    agg_unit_map = {}
    for p in cur_approved:
        cli_money[p.client_name] += p.total
        for it in p.items.all():
            producto = it.producto
            name = producto.name
            qty = Decimal(it.quantity)
            by_qty[name] += it.quantity
            cli_qty[p.client_name] += qty
            line = it.line_total
            by_money[name] += line
            revenue += line
            cost += qty * producto.unit_cost_avg
            cost_material += qty * (
                producto.material_cost_avg + producto.material_waste_cost_avg
            )
            cost_labor += qty * producto.labor_cost
            cost_machine += qty * producto.machine_cost_avg
            cost_machine_hours += qty * producto.total_machine_hours_avg
            cost_aggregates += qty * producto.aggregate_cost
            # Sin `.select_related("pieza")`: este producto ya viene de un
            # queryset con prefetch_related profundo (ver _approved_in_range),
            # encadenar select_related acá clonaba el queryset y disparaba una
            # consulta nueva por producto en vez de usar el prefetch (N+1).
            for pp in producto.producto_piezas.all():
                pieza = pp.pieza
                ppg = pieza.pieces_per_gcode or 1
                units = pp.units_needed or 0
                for fline in pieza.filament_lines.all():
                    avg_cost_one = fline.line_cost / ppg * units
                    fil_money[str(fline.filament)] += qty * avg_cost_one
                    avg_grams_one = fline.grams_used / ppg * units
                    fil_grams_map[str(fline.filament)] += qty * avg_grams_one
            for aline in producto.aggregate_lines.all():
                agg_money[aline.aggregate.name] += qty * aline.line_cost
                agg_qty_map[aline.aggregate.name] += qty * aline.quantity
                agg_unit_map[aline.aggregate.name] = aline.aggregate.get_unit_display()

    top_productos_qty = by_qty.most_common(10)
    top3_material = sorted(fil_money.items(), key=lambda kv: kv[1], reverse=True)[:3]
    top3_aggregates = sorted(agg_money.items(), key=lambda kv: kv[1], reverse=True)[:3]
    # Desglose COMPLETO (no top-3) para el detalle desplegable de "Costo de
    # producción": todos los filamentos con sus gramos, todos los agregados
    # con su cantidad y unidad.
    material_breakdown = [
        {"label": label, "money": money, "grams": fil_grams_map[label]}
        for label, money in sorted(fil_money.items(), key=lambda kv: kv[1], reverse=True)
    ]
    aggregate_breakdown = [
        {
            "label": label,
            "money": money,
            "qty": agg_qty_map[label],
            "unit": agg_unit_map.get(label, ""),
        }
        for label, money in sorted(agg_money.items(), key=lambda kv: kv[1], reverse=True)
    ]
    top_productos_money = sorted(by_money.items(), key=lambda kv: kv[1], reverse=True)[:10]
    top_clientes = sorted(cli_money.items(), key=lambda kv: kv[1], reverse=True)[:10]
    top_clientes_qty = sorted(cli_qty.items(), key=lambda kv: kv[1], reverse=True)[:10]

    # margen_pct no se muestra en el Panel de ventas (enfoque comercial: sin
    # rentabilidad, que depende de costos de producción); se sigue calculando
    # porque alimenta el costeo del Resumen de Excel y es el mismo criterio
    # que usa "Costos de producción" en el Panel de métricas.
    margen_pct = ((revenue - cost) / revenue * 100) if revenue else None

    # Tiempo de ciclo: días approved_at -> completed_at (completados en el período).
    completed = Presupuesto.objects.filter(
        completed_at__gte=cur["start"],
        completed_at__lt=cur["end"],
        approved_at__isnull=False,
    )
    ciclo_days = [
        (p.completed_at - p.approved_at).total_seconds() / 86400 for p in completed
    ]
    tiempo_ciclo = (sum(ciclo_days) / len(ciclo_days)) if ciclo_days else None

    # =====================  B) PRODUCCIÓN  =====================
    from production.models import ProductionJob

    done = list(
        ProductionJob.objects.filter(
            status=ProductionJob.Status.DONE,
            finished_at__gte=cur["start"],
            finished_at__lt=cur["end"],
        ).select_related("producto", "machine")
    )
    piezas_impresas = sum(j.quantity for j in done)
    horas_impresas = sum((j.print_hours for j in done), ZERO)

    maq = defaultdict(lambda: {"jobs": 0, "horas": ZERO, "piezas": 0})
    for j in done:
        key = j.machine.name if j.machine else gettext("Sin máquina")
        maq[key]["jobs"] += 1
        maq[key]["horas"] += j.print_hours
        maq[key]["piezas"] += j.quantity
    uso_maquinas = sorted(
        ({"name": k, **v} for k, v in maq.items()),
        key=lambda r: r["horas"],
        reverse=True,
    )

    from inventory.models import StockMovement

    reprints = StockMovement.objects.filter(
        reason=StockMovement.Reason.REPRINT_FAILURE,
        created_at__gte=cur["start"],
        created_at__lt=cur["end"],
    ).count()
    n_done = len(done)
    reprint_rate = (reprints / n_done * 100) if n_done else None

    # Cumplimiento de entrega: completados en el período con due_date.
    ent = Presupuesto.objects.filter(
        completed_at__gte=cur["start"],
        completed_at__lt=cur["end"],
        due_date__isnull=False,
    )
    total_ent = ent.count()
    on_time = sum(1 for p in ent if p.completed_at <= p.due_date)
    cumplimiento = (on_time / total_ent * 100) if total_ent else None

    # =====================  C) INVENTARIO / COSTOS  =====================
    from inventory.models import Aggregate, Compra, Filament

    compras = (
        Compra.objects.filter(
            status=Compra.Status.CONFIRMED,
            confirmed_at__gte=cur["start"],
            confirmed_at__lt=cur["end"],
        ).prefetch_related("lines__filament", "lines__aggregate")
    )
    gasto_compras = sum((c.total for c in compras), ZERO)
    n_compras = compras.count()

    prod_mov = StockMovement.objects.filter(
        reason=StockMovement.Reason.PRODUCTION,
        created_at__gte=cur["start"],
        created_at__lt=cur["end"],
    ).select_related("filament", "aggregate")
    fil_grams = ZERO
    consumo_valor = ZERO
    for m in prod_mov:
        q = abs(m.quantity)
        if m.filament_id:
            fil_grams += q
            consumo_valor += q * m.filament.cost_per_gram
        elif m.aggregate_id:
            consumo_valor += q * m.aggregate.cost_per_unit

    low_stock = sum(1 for f in Filament.objects.filter(is_active=True) if f.is_low_stock)
    low_stock += sum(1 for a in Aggregate.objects.filter(is_active=True) if a.is_low_stock)

    # --- Valor del inventario (foto actual, no depende del período) ---
    # Materia prima: filamentos + agregados en stock, a su costo actual.
    valor_inv_materia_prima = sum(
        (f.stock_grams * f.cost_per_gram for f in Filament.objects.filter(is_active=True)),
        ZERO,
    )
    valor_inv_materia_prima += sum(
        (a.stock_quantity * a.cost_per_unit for a in Aggregate.objects.filter(is_active=True)),
        ZERO,
    )
    # Terminados: productos armados (stock_quantity a unit_cost_avg) + piezas
    # sueltas ya impresas (stock_quantity a su costo de material+máquina por
    # unidad, prorrateado sobre la corrida; sin mano de obra/agregados, que
    # son a nivel producto y todavía no se aplicaron a una pieza suelta).
    valor_inv_terminados = sum(
        (
            p.stock_quantity * p.unit_cost_avg
            for p in Producto.objects.filter(
                is_active=True, stock_quantity__gt=0
            ).prefetch_related(
                "producto_piezas__pieza__filament_lines__filament",
                "aggregate_lines__aggregate",
            )
        ),
        ZERO,
    )
    for pieza in Pieza.objects.filter(stock_quantity__gt=0).prefetch_related(
        "producto_piezas__producto"
    ):
        ppg = pieza.pieces_per_gcode or 1
        material_unit = pieza.material_cost_per_run / ppg
        hours_unit = (Decimal(pieza.print_time_minutes or 0) / Decimal("60")) / ppg
        # Una pieza de catálogo puede usarse en 0, 1 o varios productos, cada
        # uno con su propio costo de máquina ($/h). Para esta foto de
        # inventario (no hay un producto "dueño" único) se promedia el
        # machine_cost_per_hour de todos los productos que la usan; si todavía
        # no la usa ningún producto, el componente de máquina queda en 0 (la
        # pieza sigue valuándose por su material).
        productos = [pp.producto for pp in pieza.producto_piezas.all()]
        if productos:
            machine_cost_per_hour = sum(
                (p.machine_cost_per_hour for p in productos), ZERO
            ) / len(productos)
        else:
            machine_cost_per_hour = ZERO
        machine_unit = hours_unit * machine_cost_per_hour
        valor_inv_terminados += pieza.stock_quantity * (material_unit + machine_unit)
    valor_inv_total = valor_inv_materia_prima + valor_inv_terminados

    # =====================  D) RESULTADO (Ingresos/Costos/Gastos/Beneficio)  =====================
    # Ingresos: la misma facturación de A) Ventas (ya excluye cancelados y
    # pedidos para stock). Costos de producción: el desglose de arriba
    # (material+merma, mano de obra, máquina, agregados = mismo total que
    # `cost`, el que ya alimenta `margen_pct`). Gastos operativos: se traen
    # del panel de Gastos para no duplicar esa lógica.
    from gastos.metrics import gastos_extraordinarios_total, gastos_operativos_total

    costo_produccion = cost
    gastos_operativos = gastos_operativos_total(cur["start"].date(), cur["end"].date())
    gastos_extraordinarios = gastos_extraordinarios_total(cur["start"].date(), cur["end"].date())
    beneficio_bruto = facturacion - costo_produccion
    beneficio_neto = beneficio_bruto - gastos_operativos
    beneficio_neto_final = beneficio_neto - gastos_extraordinarios
    margen_bruto_pct = (beneficio_bruto / facturacion * 100) if facturacion else None
    margen_neto_pct = (beneficio_neto / facturacion * 100) if facturacion else None

    # --- Distribución de ingresos entre socios ---
    # Reparto simple del Beneficio neto del período según el % de cada socio
    # activo (sin arrastre entre períodos: no es una cuenta corriente).
    distribucion_ingresos = [
        {"name": s.name, "percentage": s.percentage, "monto": beneficio_neto * s.percentage / 100}
        for s in Socio.objects.filter(is_active=True)
    ]
    socios_pct_total = sum((s["percentage"] for s in distribucion_ingresos), ZERO)

    # =====================  E) PANEL DE VENTAS (cobros)  =====================
    # Mismo universo que A) Ventas (cur_approved: ventas reales del período, ya
    # sin cancelados ni pedidos para stock) desglosado por estado de cobro y
    # por método de pago. "Cobrado" es la porción de la Facturación (misma cifra
    # que alimenta el Resultado) que ya entró en caja; el resto es lo pendiente
    # de cobro, aunque ya se haya facturado/producido.
    por_estado_venta = []
    for value, label in Presupuesto.EstadoVenta.choices:
        ps = [p for p in cur_approved if p.estado_venta == value]
        por_estado_venta.append(
            {"value": value, "label": label, "count": len(ps), "total": sum((p.total for p in ps), ZERO)}
        )

    por_medio_pago = []
    for value, label in list(Presupuesto.MedioPago.choices) + [("", _("Sin especificar"))]:
        ps = [p for p in cur_approved if p.medio_pago == value]
        if not ps:
            continue
        por_medio_pago.append(
            {"value": value, "label": label, "count": len(ps), "total": sum((p.total for p in ps), ZERO)}
        )

    total_cobrado = sum(
        (p.total for p in cur_approved if p.estado_venta == Presupuesto.EstadoVenta.PAGADO),
        ZERO,
    )
    total_pendiente_cobro = facturacion - total_cobrado

    return {
        "period": period,
        "period_label": PERIODS[period]["label"],
        "cur_start": cur["start"],
        "cur_end": cur["end"],
        "now": now,
        "serie": serie,
        # Ventas
        "facturacion": facturacion,
        "n_aprobados": n_aprobados,
        "ticket": ticket,
        "venta_diaria_promedio": venta_diaria_promedio,
        "n_enviados": n_enviados,
        "n_conv": n_conv,
        "conversion": conversion,
        "top_productos_qty": top_productos_qty,
        "top_productos_money": top_productos_money,
        "top_clientes": top_clientes,
        "top_clientes_qty": top_clientes_qty,
        "tiempo_ciclo": tiempo_ciclo,
        # Producción
        "piezas_impresas": piezas_impresas,
        "horas_impresas": horas_impresas,
        "uso_maquinas": uso_maquinas,
        "reprints": reprints,
        "reprint_rate": reprint_rate,
        "cumplimiento": cumplimiento,
        "total_ent": total_ent,
        # Inventario / costos
        "gasto_compras": gasto_compras,
        "n_compras": n_compras,
        "fil_grams": fil_grams,
        "consumo_valor": consumo_valor,
        "margen_pct": margen_pct,
        "low_stock": low_stock,
        "valor_inv_materia_prima": valor_inv_materia_prima,
        "valor_inv_terminados": valor_inv_terminados,
        "valor_inv_total": valor_inv_total,
        # Resultado (Ingresos/Costos/Gastos/Beneficio)
        "cost_material": cost_material,
        "cost_labor": cost_labor,
        "cost_machine": cost_machine,
        "cost_machine_hours": cost_machine_hours,
        "cost_aggregates": cost_aggregates,
        "top3_material": top3_material,
        "top3_aggregates": top3_aggregates,
        "material_breakdown": material_breakdown,
        "aggregate_breakdown": aggregate_breakdown,
        "costo_produccion": costo_produccion,
        "gastos_operativos": gastos_operativos,
        "gastos_extraordinarios": gastos_extraordinarios,
        "beneficio_bruto": beneficio_bruto,
        "beneficio_neto": beneficio_neto,
        "beneficio_neto_final": beneficio_neto_final,
        "margen_bruto_pct": margen_bruto_pct,
        "margen_neto_pct": margen_neto_pct,
        "distribucion_ingresos": distribucion_ingresos,
        "socios_pct_total": socios_pct_total,
        # Panel de ventas (cobros)
        "por_estado_venta": por_estado_venta,
        "por_medio_pago": por_medio_pago,
        "total_cobrado": total_cobrado,
        "total_pendiente_cobro": total_pendiente_cobro,
    }


# ---------------------------------------------------------------------------
#  Helpers de formato
# ---------------------------------------------------------------------------
def _money(value) -> str:
    return mostrar(value or 0)


def _pct(value) -> str:
    return "—" if value is None else f"{value:.1f}%"


def _hours(value) -> str:
    return f"{Decimal(value or 0):.1f} h"


def _days(value) -> str:
    return "—" if value is None else gettext("%(n).1f días") % {"n": value}


def _qty(value) -> str:
    """Cantidad sin decimales de sobra (12 en vez de 12.00, 1.5 si hace falta)."""
    value = Decimal(value or 0).quantize(Decimal("0.01"))
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return text or "0"


def _period_range_str(m) -> str:
    a = timezone.localtime(m["cur_start"]).strftime("%d/%m/%Y")
    b = timezone.localtime(m["cur_end"] - timedelta(seconds=1)).strftime("%d/%m/%Y")
    return f"{a} – {b}"


# ---------------------------------------------------------------------------
#  Export a Excel (openpyxl)
# ---------------------------------------------------------------------------
def export_xlsx(m: dict):
    """Arma el .xlsx del período y devuelve (filename, bytes)."""
    from io import BytesIO

    from openpyxl import Workbook
    from openpyxl.chart import BarChart, Reference
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    head_fill = PatternFill("solid", fgColor="111111")
    head_font = Font(color="FFFFFF", bold=True)
    title_font = Font(bold=True, size=14)

    def style_header(ws, row, ncols):
        for c in range(1, ncols + 1):
            cell = ws.cell(row=row, column=c)
            cell.fill = head_fill
            cell.font = head_font

    def autosize(ws):
        for col in ws.columns:
            width = max((len(str(c.value)) for c in col if c.value is not None), default=10)
            ws.column_dimensions[get_column_letter(col[0].column)].width = min(width + 3, 50)

    period_label = str(m["period_label"])

    # --- Hoja 1: Resumen ---
    ws = wb.active
    ws.title = gettext("Resumen")
    ws["A1"] = gettext("Métricas 3darg — %(period)s (%(range)s)") % {
        "period": period_label,
        "range": _period_range_str(m),
    }
    ws["A1"].font = title_font
    rows = [
        (gettext("VENTAS"), ""),
        (gettext("Facturación aprobada"), _money(m["facturacion"])),
        (gettext("Presupuestos aprobados"), m["n_aprobados"]),
        (gettext("Ticket promedio"), _money(m["ticket"])),
        (gettext("Venta diaria promedio"), _money(m["venta_diaria_promedio"])),
        (gettext("Enviados / Aprobados"), f'{m["n_enviados"]} / {m["n_conv"]}'),
        (gettext("Tasa de conversión"), _pct(m["conversion"])),
        (gettext("Margen bruto"), _pct(m["margen_pct"])),
        (gettext("Tiempo de ciclo (aprob.→entrega)"), _days(m["tiempo_ciclo"])),
        ("", ""),
        (gettext("PRODUCCIÓN"), ""),
        (gettext("Piezas impresas"), m["piezas_impresas"]),
        (gettext("Horas impresas"), _hours(m["horas_impresas"])),
        (gettext("Reimpresiones por falla"), m["reprints"]),
        (gettext("Tasa de reimpresión"), _pct(m["reprint_rate"])),
        (gettext("Cumplimiento de entrega"), _pct(m["cumplimiento"])),
        ("", ""),
        (gettext("INVENTARIO / COSTOS"), ""),
        (gettext("Gasto en compras"), _money(m["gasto_compras"])),
        (gettext("N° de compras"), m["n_compras"]),
        (gettext("Consumo de material ($)"), _money(m["consumo_valor"])),
        (gettext("Filamento consumido (g)"), f'{m["fil_grams"]:.0f}'),
        (gettext("Insumos bajo stock mínimo"), m["low_stock"]),
        ("", ""),
        (gettext("COSTOS DE PRODUCCIÓN (período actual)"), ""),
        (gettext("Material (con merma)"), _money(m["cost_material"])),
        (gettext("Mano de obra"), _money(m["cost_labor"])),
        (gettext("Horas de máquina"), _hours(m["cost_machine_hours"])),
        (gettext("Costo de máquina"), _money(m["cost_machine"])),
        (gettext("Agregados"), _money(m["cost_aggregates"])),
        (gettext("Total costo de producción"), _money(m["costo_produccion"])),
        ("", ""),
        (gettext("RESULTADO (período actual)"), ""),
        (gettext("Ingresos (facturación real)"), _money(m["facturacion"])),
        (gettext("Costos de producción"), _money(m["costo_produccion"])),
        (gettext("Gastos operativos"), _money(m["gastos_operativos"])),
        (gettext("Gastos extraordinarios (informativo)"), _money(m["gastos_extraordinarios"])),
        (gettext("Beneficio bruto (ingresos − producción)"), _money(m["beneficio_bruto"])),
        (gettext("Margen bruto (%)"), _pct(m["margen_bruto_pct"])),
        (gettext("Beneficio neto (− gastos operativos)"), _money(m["beneficio_neto"])),
        (gettext("Margen neto (%)"), _pct(m["margen_neto_pct"])),
        (
            gettext("Beneficio neto final (− gastos operativos y extraordinarios)"),
            _money(m["beneficio_neto_final"]),
        ),
        ("", ""),
        (gettext("VALOR DEL INVENTARIO (foto actual)"), ""),
        (gettext("Materia prima (filamentos y agregados)"), _money(m["valor_inv_materia_prima"])),
        (gettext("Productos y piezas terminados"), _money(m["valor_inv_terminados"])),
        (gettext("Total"), _money(m["valor_inv_total"])),
        ("", ""),
        (gettext("DISTRIBUCIÓN DE INGRESOS (reparto del beneficio neto del período)"), ""),
    ]
    for row in m["distribucion_ingresos"]:
        rows.append((f'  {row["name"]} ({row["percentage"]}%)', _money(row["monto"])))
    rows += [
        ("", ""),
        (gettext("PANEL DE VENTAS (cobros)"), ""),
        (gettext("Cobrado"), _money(m["total_cobrado"])),
        (gettext("Pendiente de cobro"), _money(m["total_pendiente_cobro"])),
    ]
    for row in m["por_estado_venta"]:
        rows.append((f'  {row["label"]} ({row["count"]})', _money(row["total"])))
    rows.append(("", ""))
    rows.append((gettext("Por método de pago"), ""))
    for row in m["por_medio_pago"]:
        rows.append((f'  {row["label"]} ({row["count"]})', _money(row["total"])))
    r = 3
    for label, value in rows:
        ws.cell(row=r, column=1, value=label)
        ws.cell(row=r, column=2, value=value)
        if value == "" and label:
            ws.cell(row=r, column=1).font = Font(bold=True)
        r += 1
    autosize(ws)

    # --- Hoja 2: Facturación por período (con gráfico nativo) ---
    ws2 = wb.create_sheet(gettext("Facturación"))
    ws2.append([period_label, gettext("Facturación")])
    style_header(ws2, 1, 2)
    for s in m["serie"]:
        ws2.append([s["label"], float(s["total"])])
    if len(m["serie"]) > 1:
        chart = BarChart()
        chart.title = gettext("Facturación por %(period)s") % {
            "period": period_label.lower()
        }
        chart.y_axis.title = "$"
        data = Reference(ws2, min_col=2, min_row=1, max_row=1 + len(m["serie"]))
        cats = Reference(ws2, min_col=1, min_row=2, max_row=1 + len(m["serie"]))
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(cats)
        chart.legend = None
        ws2.add_chart(chart, "D2")
    autosize(ws2)

    # --- Hoja 3: Ranking de productos ---
    ws3 = wb.create_sheet(gettext("Productos"))
    ws3.append([gettext("Producto"), gettext("Cantidad vendida")])
    style_header(ws3, 1, 2)
    for name, qty in m["top_productos_qty"]:
        ws3.append([name, qty])
    ws3.append([])
    base = ws3.max_row + 1
    ws3.append([gettext("Producto"), gettext("Facturación")])
    style_header(ws3, base, 2)
    for name, money in m["top_productos_money"]:
        ws3.append([name, float(money)])
    autosize(ws3)

    # --- Hoja 4: Top clientes ---
    ws4 = wb.create_sheet(gettext("Clientes"))
    ws4.append([gettext("Cliente"), gettext("Facturación")])
    style_header(ws4, 1, 2)
    for name, money in m["top_clientes"]:
        ws4.append([name, float(money)])
    autosize(ws4)

    # --- Hoja 5: Producción por máquina ---
    ws5 = wb.create_sheet(gettext("Producción"))
    ws5.append(
        [gettext("Máquina"), gettext("Trabajos"), gettext("Piezas"), gettext("Horas impresas")]
    )
    style_header(ws5, 1, 4)
    for row in m["uso_maquinas"]:
        ws5.append([row["name"], row["jobs"], row["piezas"], float(row["horas"])])
    autosize(ws5)

    buffer = BytesIO()
    wb.save(buffer)
    fname = f'metricas_3darg_{m["period"]}_{timezone.localdate().isoformat()}.xlsx'
    return fname, buffer.getvalue()


# ---------------------------------------------------------------------------
#  Contexto para el template (incluye datos de los gráficos en JSON)
# ---------------------------------------------------------------------------
def template_context(m: dict) -> dict:
    import json

    fact_chart = {
        "labels": [s["label"] for s in m["serie"]],
        "data": [para_grafico(s["total"]) for s in m["serie"]],
    }
    maq_chart = {
        "labels": [r["name"] for r in m["uso_maquinas"]],
        "data": [float(r["horas"]) for r in m["uso_maquinas"]],
    }
    costos_chart = {
        "labels": [
            str(gettext("Material")),
            str(gettext("Mano de obra")),
            str(gettext("Máquina")),
            str(gettext("Agregados")),
        ],
        "data": [
            para_grafico(m["cost_material"]),
            para_grafico(m["cost_labor"]),
            para_grafico(m["cost_machine"]),
            para_grafico(m["cost_aggregates"]),
        ],
    }
    # Detalle al pasar el mouse por cada porción: top 3 filamentos/agregados
    # (mismo $ que arma cost_material/cost_aggregates) y top 3 impresoras más
    # usadas en el período (horas reales impresas — dato de producción, no de
    # ventas, ya que un producto no tiene una máquina fija asignada).
    top3_material_lines = [
        gettext("Top filamentos:"),
        *[f"{label}: {_money(monto)}" for label, monto in m["top3_material"]],
    ] if m["top3_material"] else []
    top3_aggregates_lines = [
        gettext("Top agregados:"),
        *[f"{label}: {_money(monto)}" for label, monto in m["top3_aggregates"]],
    ] if m["top3_aggregates"] else []
    top3_maquinas = m["uso_maquinas"][:3]
    top3_maquinas_lines = [
        gettext("Impresoras más usadas (horas reales):"),
        *[f"{r['name']}: {_hours(r['horas'])}" for r in top3_maquinas],
    ] if top3_maquinas else []
    costos_extra = [
        top3_material_lines,
        [],
        top3_maquinas_lines,
        top3_aggregates_lines,
    ]
    return {
        "period": m["period"],
        "period_label": m["period_label"],
        "range_str": _period_range_str(m),
        # KPIs ventas
        "facturacion": _money(m["facturacion"]),
        "n_aprobados": m["n_aprobados"],
        "ticket": _money(m["ticket"]),
        "venta_diaria_promedio": _money(m["venta_diaria_promedio"]),
        "conversion": _pct(m["conversion"]),
        "conversion_detail": gettext("%(conv)s/%(sent)s enviados")
        % {"conv": m["n_conv"], "sent": m["n_enviados"]},
        # KPIs producción
        "piezas_impresas": m["piezas_impresas"],
        "horas_impresas": _hours(m["horas_impresas"]),
        "reprint_rate": _pct(m["reprint_rate"]),
        "reprints": m["reprints"],
        "cumplimiento": _pct(m["cumplimiento"]),
        "total_ent": m["total_ent"],
        # KPIs inventario / costos
        "gasto_compras": _money(m["gasto_compras"]),
        "n_compras": m["n_compras"],
        "consumo_valor": _money(m["consumo_valor"]),
        "fil_grams": gramos(m["fil_grams"]),
        "low_stock": m["low_stock"],
        # KPIs costos de producción / resultado
        "cost_material": _money(m["cost_material"]),
        "cost_labor": _money(m["cost_labor"]),
        "cost_machine_hours": _hours(m["cost_machine_hours"]),
        "cost_machine": _money(m["cost_machine"]),
        "cost_aggregates": _money(m["cost_aggregates"]),
        "costo_produccion": _money(m["costo_produccion"]),
        "gastos_operativos": _money(m["gastos_operativos"]),
        "gastos_extraordinarios": _money(m["gastos_extraordinarios"]),
        "hay_extraordinarios": m["gastos_extraordinarios"] > 0,
        "beneficio_bruto": _money(m["beneficio_bruto"]),
        "beneficio_bruto_positivo": m["beneficio_bruto"] >= 0,
        "beneficio_neto": _money(m["beneficio_neto"]),
        "beneficio_neto_positivo": m["beneficio_neto"] >= 0,
        "beneficio_neto_final": _money(m["beneficio_neto_final"]),
        "beneficio_neto_final_positivo": m["beneficio_neto_final"] >= 0,
        "margen_bruto_pct": _pct(m["margen_bruto_pct"]),
        "margen_neto_pct": _pct(m["margen_neto_pct"]),
        # Valor del inventario (foto actual)
        "valor_inv_materia_prima": _money(m["valor_inv_materia_prima"]),
        "valor_inv_terminados": _money(m["valor_inv_terminados"]),
        "valor_inv_total": _money(m["valor_inv_total"]),
        # Distribución de ingresos entre socios (reparto del beneficio neto)
        "distribucion_ingresos": [
            {
                "name": row["name"],
                "percentage": f'{row["percentage"]:.2f}'.rstrip("0").rstrip("."),
                "monto": _money(row["monto"]),
            }
            for row in m["distribucion_ingresos"]
        ],
        "socios_pct_total": f'{m["socios_pct_total"]:.2f}'.rstrip("0").rstrip("."),
        "socios_pct_incompleto": m["socios_pct_total"] != 100 and bool(m["distribucion_ingresos"]),
        # Tablas
        "top_productos_qty": [{"name": n, "qty": q} for n, q in m["top_productos_qty"]],
        "top_productos_money": [
            {"name": n, "money": _money(v)} for n, v in m["top_productos_money"]
        ],
        "top_clientes": [{"name": n, "money": _money(v)} for n, v in m["top_clientes"]],
        "top_clientes_qty": [{"name": n, "qty": _qty(q)} for n, q in m["top_clientes_qty"]],
        "uso_maquinas": [
            {
                "name": r["name"],
                "jobs": r["jobs"],
                "piezas": r["piezas"],
                "horas": _hours(r["horas"]),
            }
            for r in m["uso_maquinas"]
        ],
        # Detalle desplegable del costo de producción: todo el material,
        # agregados y máquinas usados en el período (no solo el top 3).
        "material_breakdown": [
            {
                "label": row["label"],
                "money": _money(row["money"]),
                "grams": gramos(row["grams"]),
            }
            for row in m["material_breakdown"]
        ],
        "aggregate_breakdown": [
            {
                "label": row["label"],
                "money": _money(row["money"]),
                "qty": _qty(row["qty"]),
                "unit": row["unit"],
            }
            for row in m["aggregate_breakdown"]
        ],
        # Gráficos (JSON)
        "fact_chart_json": json.dumps(fact_chart),
        "maq_chart_json": json.dumps(maq_chart),
        "costos_chart_json": json.dumps(costos_chart),
        "costos_extra_json": json.dumps(costos_extra),
    }

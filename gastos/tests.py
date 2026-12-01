from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from budgets.models import Presupuesto, PresupuestoItem, Producto

from .metrics import build_gastos_metrics
from .models import CategoriaGasto, Gasto, TopeGasto


def categoria(nombre):
    return CategoriaGasto.objects.get_or_create(nombre=nombre)[0]


def gasto(
    cat, monto, dia, mes=6, anio=2026, recurrente=False, periodicidad=None, tipo=None,
    cuota_actual=None, cuotas_totales=None,
):
    return Gasto.objects.create(
        categoria=cat,
        tipo=tipo or Gasto.Tipo.OPERATIVO,
        concepto=f"{cat}-{monto}",
        monto=Decimal(str(monto)),
        fecha=date(anio, mes, dia),
        es_recurrente=recurrente,
        periodicidad=periodicidad or Gasto.Periodicidad.UNICA,
        cuota_actual=cuota_actual,
        cuotas_totales=cuotas_totales,
    )


class GastoModelTests(TestCase):
    def test_monthly_equivalent_mensual(self):
        g = gasto(
            categoria("Suscripciones"), 1000, 5,
            recurrente=True, periodicidad=Gasto.Periodicidad.MENSUAL,
        )
        self.assertEqual(g.monthly_equivalent, Decimal("1000.00"))

    def test_monthly_equivalent_anual_se_divide(self):
        g = gasto(
            categoria("IT"), 1200, 5,
            recurrente=True, periodicidad=Gasto.Periodicidad.ANUAL,
        )
        self.assertEqual(g.monthly_equivalent, Decimal("100.00"))

    def test_monthly_equivalent_no_recurrente_es_cero(self):
        g = gasto(categoria("Administración"), 500, 5)
        self.assertEqual(g.monthly_equivalent, Decimal("0"))

    def test_meses_restantes_con_cuotas(self):
        g = gasto(
            categoria("IT"), 1000, 5,
            recurrente=True, periodicidad=Gasto.Periodicidad.MENSUAL,
            cuota_actual=4, cuotas_totales=12,
        )
        self.assertEqual(g.meses_restantes, 8)

    def test_meses_restantes_sin_cuotas_es_none(self):
        g = gasto(
            categoria("IT"), 1000, 5,
            recurrente=True, periodicidad=Gasto.Periodicidad.MENSUAL,
        )
        self.assertIsNone(g.meses_restantes)

    def test_cuota_actual_y_totales_deben_ir_juntas(self):
        g = Gasto(
            categoria=categoria("IT"),
            concepto="Impresora",
            monto=Decimal("1000"),
            fecha=date(2026, 6, 5),
            cuota_actual=4,
        )
        with self.assertRaises(Exception):
            g.full_clean()

    def test_cuota_actual_no_puede_superar_el_total(self):
        g = Gasto(
            categoria=categoria("IT"),
            concepto="Impresora",
            monto=Decimal("1000"),
            fecha=date(2026, 6, 5),
            cuota_actual=13,
            cuotas_totales=12,
        )
        with self.assertRaises(Exception):
            g.full_clean()


class GastosMetricsTests(TestCase):
    def setUp(self):
        gasto(categoria("Administración"), 1000, 3)
        gasto(categoria("Comercialización"), 500, 10)
        gasto(
            categoria("Suscripciones"), 300, 15,
            recurrente=True, periodicidad=Gasto.Periodicidad.MENSUAL,
        )
        # Mes anterior (mayo).
        gasto(categoria("Administración"), 800, 5, mes=5)

    def test_total_y_n_gastos_del_mes(self):
        m = build_gastos_metrics(2026, 6)
        self.assertEqual(m["total_gastos"], Decimal("1800"))
        self.assertEqual(m["n_gastos"], 3)

    def test_desglose_por_categoria(self):
        m = build_gastos_metrics(2026, 6)
        admin = next(c for c in m["categorias"] if c["label"] == "Administración")
        self.assertEqual(admin["total"], Decimal("1000"))

    def test_run_rate_mensual_de_recurrentes(self):
        m = build_gastos_metrics(2026, 6)
        self.assertEqual(m["run_rate_mensual"], Decimal("300.00"))
        self.assertEqual(m["run_rate_anual"], Decimal("3600.00"))

    def test_run_rate_anual_capado_por_cuotas_restantes(self):
        # Cuota 4 de 12 de una impresora: la proyección anual no debe contar
        # más de las 8 cuotas que faltan (no 12 meses completos).
        Gasto.objects.all().delete()
        gasto(
            categoria("IT"), 1000, 5,
            recurrente=True, periodicidad=Gasto.Periodicidad.MENSUAL,
            cuota_actual=4, cuotas_totales=12,
        )
        m = build_gastos_metrics(2026, 6)
        self.assertEqual(m["run_rate_mensual"], Decimal("1000.00"))
        self.assertEqual(m["run_rate_anual"], Decimal("8000.00"))  # 8 cuotas restantes

    def test_run_rate_anual_sin_cuotas_sigue_proyectando_12_meses(self):
        Gasto.objects.all().delete()
        gasto(
            categoria("Suscripciones"), 300, 15,
            recurrente=True, periodicidad=Gasto.Periodicidad.MENSUAL,
        )
        m = build_gastos_metrics(2026, 6)
        self.assertEqual(m["run_rate_anual"], Decimal("3600.00"))

    def test_comparativo_mes_anterior(self):
        m = build_gastos_metrics(2026, 6)
        self.assertEqual(m["prev_total"], Decimal("800"))
        # (1800 - 800) / 800 * 100 = 125%
        self.assertEqual(round(m["variacion_pct"], 1), Decimal("125.0"))

    def test_vista_anual_suma_todos_los_meses(self):
        m = build_gastos_metrics(2026, None)
        # 1800 (junio) + 800 (mayo) = 2600
        self.assertEqual(m["total_gastos"], Decimal("2600"))
        self.assertEqual(m["acumulado_anual"], Decimal("2600"))

    def test_run_rate_anual_usa_meses_transcurridos(self):
        # Año en curso (2026): una suscripción mensual cargada como un gasto por
        # mes (ene–jun). En vista anual el compromiso mensual debe dar ~el monto,
        # no monto×meses/12 (que subestimaría). "meses_transcurridos" se calcula
        # a partir de la fecha real de hoy, así que hay que fijarla (con mock)
        # para que el test no dependa de en qué mes se corra.
        Gasto.objects.all().delete()
        for mes in range(1, 7):  # ene..jun
            gasto(
                categoria("Suscripciones"), 1000, 5, mes=mes,
                recurrente=True, periodicidad=Gasto.Periodicidad.MENSUAL,
            )
        with patch("gastos.metrics.timezone.localdate", return_value=date(2026, 6, 30)):
            m = build_gastos_metrics(2026, None)
        self.assertEqual(m["run_rate_mensual"], Decimal("1000.00"))

    def test_ventas_excluye_para_stock_y_cancelados(self):
        prod = Producto.objects.create(name="P")
        # Pedido de cliente válido.
        ok = Presupuesto.objects.create(client_name="Cliente")
        PresupuestoItem.objects.create(
            presupuesto=ok, producto=prod, quantity=1, unit_price=Decimal("5000")
        )
        ok.status = Presupuesto.Status.APPROVED
        ok.approved_at = timezone.make_aware(timezone.datetime(2026, 6, 12, 10, 0))
        ok.save()
        # Pedido para_stock (no es venta real) y uno cancelado: no deben sumar.
        for para_stock, status in ((True, Presupuesto.Status.APPROVED), (False, Presupuesto.Status.CANCELLED)):
            p = Presupuesto.objects.create(client_name="X", para_stock=para_stock)
            PresupuestoItem.objects.create(
                presupuesto=p, producto=prod, quantity=1, unit_price=Decimal("9999")
            )
            p.status = status
            p.approved_at = timezone.make_aware(timezone.datetime(2026, 6, 13, 10, 0))
            p.save()
        m = build_gastos_metrics(2026, 6)
        self.assertEqual(m["ventas"], Decimal("5000"))

    def test_resultado_operativo_vs_ventas(self):
        prod = Producto.objects.create(name="P")
        pres = Presupuesto.objects.create(client_name="Cliente")
        PresupuestoItem.objects.create(
            presupuesto=pres, producto=prod, quantity=1, unit_price=Decimal("5000")
        )
        pres.status = Presupuesto.Status.APPROVED
        pres.approved_at = timezone.make_aware(
            timezone.datetime(2026, 6, 12, 10, 0)
        )
        pres.save()
        m = build_gastos_metrics(2026, 6)
        self.assertEqual(m["ventas"], Decimal("5000"))
        self.assertEqual(m["resultado"], Decimal("3200"))  # 5000 - 1800

    def test_extraordinario_no_distorsiona_resultado_operativo(self):
        # Gasto puntual grande (ej: viaje) marcado como EXTRAORDINARIO: no debe
        # entrar en el resultado operativo vs ventas, solo en el total general.
        gasto(
            categoria("Otro"), 10000, 20, tipo=Gasto.Tipo.EXTRAORDINARIO,
        )
        prod = Producto.objects.create(name="P")
        pres = Presupuesto.objects.create(client_name="Cliente")
        PresupuestoItem.objects.create(
            presupuesto=pres, producto=prod, quantity=1, unit_price=Decimal("5000")
        )
        pres.status = Presupuesto.Status.APPROVED
        pres.approved_at = timezone.make_aware(
            timezone.datetime(2026, 6, 12, 10, 0)
        )
        pres.save()

        m = build_gastos_metrics(2026, 6)
        # total_gastos: sigue siendo la salida de caja real (todo tipo).
        self.assertEqual(m["total_gastos"], Decimal("11800"))  # 1800 + 10000
        # gastos_operativos excluye el extraordinario.
        self.assertEqual(m["gastos_operativos"], Decimal("1800"))
        self.assertEqual(m["gastos_extraordinarios"], Decimal("10000"))
        # El resultado operativo usa solo gastos operativos.
        self.assertEqual(m["resultado"], Decimal("3200"))  # 5000 - 1800
        # El resultado final incluye todo.
        self.assertEqual(m["resultado_final"], Decimal("-6800"))  # 5000 - 11800
        self.assertEqual(len(m["extraordinarios_detalle"]), 1)
        self.assertEqual(m["extraordinarios_detalle"][0]["monto"], Decimal("10000"))

    def test_topes_detecta_exceso(self):
        TopeGasto.objects.create(
            categoria=categoria("Administración"), monto_mensual=Decimal("700")
        )
        m = build_gastos_metrics(2026, 6)
        admin_tope = next(t for t in m["topes_rows"] if t["label"] == "Administración")
        self.assertTrue(admin_tope["excedido"])  # gasto 1000 > tope 700


class PanelGastosViewTests(TestCase):
    def setUp(self):
        User = get_user_model()
        User.objects.create_superuser("admin", password="x")
        self.client.login(username="admin", password="x")
        gasto(categoria("Administración"), 1000, 3)

    def test_panel_carga(self):
        url = reverse("admin:gastos_panelgastos_changelist")
        resp = self.client.get(url, {"year": 2026, "month": 6})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Panel de gastos")

    def test_export_xlsx(self):
        url = reverse("admin:gastos_panelgastos_changelist")
        resp = self.client.get(url, {"year": 2026, "month": 6, "export": "xlsx"})
        self.assertEqual(resp.status_code, 200)
        self.assertIn("spreadsheetml", resp["Content-Type"])


# ---------------------------------------------------------------- gastos recurrentes (01/12/2026)

from io import StringIO

from django.core.exceptions import ValidationError
from django.core.management import call_command

from caja.models import CuentaCaja, MovimientoCaja

from .models import GastoRecurrente, MedioPagoGasto


class GastoRecurrenteTests(TestCase):
    def setUp(self):
        self.cat = categoria("Suscripciones")
        self.mp = MedioPagoGasto.objects.create(nombre="Mercado Pago")
        # Tres cuentas con medio Mercado Pago, como en producción.
        self.cuenta_mp = CuentaCaja.objects.create(nombre="Mercado Pago", medio_pago_default="MERCADOPAGO",
                                                   saldo_inicial=Decimal("0"), fecha_saldo_inicial=date(2026, 1, 1))
        for n in ("Horas maquinas", "Mano de obra"):
            CuentaCaja.objects.create(nombre=n, medio_pago_default="MERCADOPAGO", saldo_inicial=Decimal("0"),
                                      fecha_saldo_inicial=date(2026, 1, 1))

    def plantilla(self, **kw):
        datos = dict(concepto="Suscripción Claude", categoria=self.cat, medio_pago=self.mp,
                     monto=Decimal("42517.37"), dia_de_pago=11)
        datos.update(kw)
        r = GastoRecurrente(**datos)
        r.full_clean()
        r.save()
        return r

    def test_sin_fin_se_pide_todos_los_meses(self):
        r = self.plantilla()
        self.assertEqual(r.estado(date(2026, 12, 15)), GastoRecurrente.Estado.PENDIENTE)
        g = r.cargar_pago(hoy=date(2026, 12, 15))
        self.assertEqual((g.fecha, g.es_recurrente, g.periodicidad, g.cuota_actual, g.recurrente),
                         (date(2026, 12, 11), True, "MENSUAL", None, r))
        self.assertEqual(r.estado(date(2026, 12, 20)), GastoRecurrente.Estado.CARGADO)
        self.assertEqual(r.estado(date(2027, 1, 2)), GastoRecurrente.Estado.PENDIENTE)
        self.assertFalse(r.terminado)

    def test_no_carga_dos_veces_el_mismo_mes(self):
        r = self.plantilla()
        r.cargar_pago(hoy=date(2026, 12, 15))
        with self.assertRaises(ValidationError):
            r.cargar_pago(hoy=date(2026, 12, 28))
        self.assertEqual(Gasto.objects.count(), 1)

    def test_con_fin_numera_cuotas_y_termina(self):
        r = self.plantilla(concepto="Cuota impresora", duracion=GastoRecurrente.Duracion.EN_CUOTAS,
                           cuotas_totales=2)
        g1 = r.cargar_pago(hoy=date(2026, 11, 20))
        g2 = r.cargar_pago(hoy=date(2026, 12, 20))
        self.assertEqual([(g1.cuota_actual, g1.cuotas_totales), (g2.cuota_actual, g2.cuotas_totales)],
                         [(1, 2), (2, 2)])
        self.assertTrue(r.terminado)
        self.assertEqual(r.estado(date(2027, 1, 20)), GastoRecurrente.Estado.TERMINADO)
        with self.assertRaises(ValidationError):
            r.cargar_pago(hoy=date(2027, 1, 20))

    def test_con_fin_exige_cantidad_de_cuotas(self):
        with self.assertRaises(ValidationError):
            self.plantilla(duracion=GastoRecurrente.Duracion.EN_CUOTAS)

    def test_sin_fin_ignora_cuotas(self):
        r = self.plantilla(cuotas_totales=5)
        self.assertIsNone(r.cuotas_totales)

    def test_dado_de_baja_no_se_pide(self):
        r = self.plantilla(activo=False)
        self.assertEqual(r.estado(date(2026, 12, 15)), GastoRecurrente.Estado.PAUSADO)
        with self.assertRaises(ValidationError):
            r.cargar_pago(hoy=date(2026, 12, 15))

    def test_anual_se_pide_a_los_doce_meses(self):
        r = self.plantilla(concepto="Dominio", periodicidad=GastoRecurrente.Periodicidad.ANUAL, dia_de_pago=8)
        r.cargar_pago(hoy=date(2026, 10, 8))
        self.assertEqual(r.estado(date(2027, 3, 1)), GastoRecurrente.Estado.CARGADO)
        self.assertEqual(r.estado(date(2027, 10, 8)), GastoRecurrente.Estado.PENDIENTE)

    def test_ya_lo_pague_deja_el_egreso_confirmado_en_la_cuenta_mercado_pago(self):
        r = self.plantilla()
        g = r.cargar_pago(hoy=date(2026, 12, 15))
        mov = MovimientoCaja.objects.get(gasto=g)
        self.assertEqual((mov.cuenta, mov.estado, mov.monto), (self.cuenta_mp, "CONFIRMADO", g.monto))

    def test_gasto_del_admin_con_mp_y_varias_cuentas_deja_borrador(self):
        g = Gasto.objects.create(categoria=self.cat, concepto="Hosting", monto=Decimal("100"),
                                 fecha=date(2026, 12, 1), medio_pago=self.mp)
        mov = MovimientoCaja.objects.get(gasto=g)
        self.assertEqual((mov.cuenta, mov.estado), (self.cuenta_mp, "BORRADOR"))

    def test_no_agrega_borrador_si_ya_tiene_egreso_a_mano(self):
        g = Gasto.objects.create(categoria=self.cat, concepto="Hosting", monto=Decimal("100"),
                                 fecha=date(2026, 12, 1))
        MovimientoCaja.objects.create(cuenta=self.cuenta_mp, tipo="EGRESO", monto=Decimal("100"),
                                      fecha=date(2026, 12, 1), concepto="Hosting", estado="CONFIRMADO", gasto=g)
        g.medio_pago = self.mp
        g.save()
        self.assertEqual(MovimientoCaja.objects.filter(gasto=g).count(), 1)

    def test_gasto_nuevo_con_el_mismo_nombre_queda_vinculado(self):
        r = self.plantilla(concepto="Cuota impresora", duracion=GastoRecurrente.Duracion.EN_CUOTAS,
                           cuotas_totales=12)
        g = Gasto.objects.create(categoria=self.cat, concepto="cuota IMPRESORA", monto=Decimal("1"),
                                 fecha=date(2026, 12, 3))
        self.assertEqual((g.recurrente, g.es_recurrente, g.cuota_actual, g.cuotas_totales), (r, True, 1, 12))
        self.assertEqual(r.estado(date(2026, 12, 20)), GastoRecurrente.Estado.CARGADO)


class PrepararGastosRecurrentesTests(TestCase):
    """El comando arma las plantillas desde lo cargado sin crear ni borrar gastos."""

    def setUp(self):
        self.maq = categoria("Maquinaria")
        self.sus = categoria("Suscripciones")
        self.mp = MedioPagoGasto.objects.create(nombre="Mercado Pago")
        self.cuenta = CuentaCaja.objects.create(nombre="Mercado Pago", medio_pago_default="MERCADOPAGO",
                                                saldo_inicial=Decimal("0"), fecha_saldo_inicial=date(2026, 1, 1))

        def g(cat, concepto, monto, fecha, **kw):
            return Gasto.objects.create(categoria=cat, concepto=concepto, monto=Decimal(monto), fecha=fecha, **kw)

        self.b4 = g(self.maq, "Cuota impresora Bambu A1", "113665", date(2026, 9, 11), es_recurrente=True,
                    periodicidad="MENSUAL", cuota_actual=4, cuotas_totales=12)
        self.b5 = g(self.maq, "Cuota impresora Bambu A1", "115593.76", date(2026, 10, 11), es_recurrente=True,
                    periodicidad="MENSUAL", cuota_actual=5, cuotas_totales=12)
        self.b6 = g(self.maq, "Cuota impresora Bambu A1", "115593.76", date(2026, 11, 2), medio_pago=self.mp)
        self.c_oct = g(self.sus, "Suscripción Claude", "42517.37", date(2026, 10, 11), es_recurrente=True,
                       periodicidad="MENSUAL")
        self.c_nov = g(self.sus, "Claude", "42517.37", date(2026, 11, 2), es_recurrente=True, periodicidad="MENSUAL")
        self.uber = g(self.sus, "Uber", "15000", date(2026, 11, 26))
        # Egresos cargados a mano en caja, atados al gasto equivocado (como en producción).
        MovimientoCaja.objects.filter(gasto=self.b6).delete()
        self.m_bambu = MovimientoCaja.objects.create(cuenta=self.cuenta, tipo="EGRESO", monto=Decimal("115593.76"),
                                                     fecha=date(2026, 11, 21), concepto="Bambu A1 Combo",
                                                     estado="CONFIRMADO", gasto=self.b5)
        self.m_claude = MovimientoCaja.objects.create(cuenta=self.cuenta, tipo="EGRESO", monto=Decimal("42517.38"),
                                                      fecha=date(2026, 11, 21), concepto="Suscripción Claude",
                                                      estado="CONFIRMADO", gasto=self.c_oct)

    def correr(self, *args):
        out = StringIO()
        call_command("preparar_gastos_recurrentes", *args, stdout=out)
        return out.getvalue()

    def test_sin_aplicar_no_guarda_nada(self):
        self.correr()
        self.assertFalse(GastoRecurrente.objects.exists())
        self.b6.refresh_from_db()
        self.assertIsNone(self.b6.cuota_actual)

    def test_aplicar_arma_plantillas_y_ordena_lo_cargado(self):
        antes = set(Gasto.objects.values_list("pk", "monto", "fecha", "concepto"))
        caja_antes = MovimientoCaja.objects.count()
        self.correr("--aplicar")
        self.assertEqual(set(Gasto.objects.values_list("pk", "monto", "fecha", "concepto")), antes)
        self.assertEqual(MovimientoCaja.objects.count(), caja_antes)

        bambu = GastoRecurrente.objects.get(concepto="Cuota impresora Bambu A1")
        self.assertEqual((bambu.duracion, bambu.cuotas_totales, bambu.monto), ("EN_CUOTAS", 12, Decimal("115593.76")))
        self.b6.refresh_from_db()
        self.assertEqual((self.b6.recurrente, self.b6.es_recurrente, self.b6.cuota_actual, self.b6.cuotas_totales),
                         (bambu, True, 6, 12))
        claude = GastoRecurrente.objects.get(concepto="Suscripción Claude")
        self.assertEqual((claude.duracion, claude.cuotas_totales), ("INDEFINIDA", None))
        self.assertEqual(set(claude.gastos.all()), {self.c_oct, self.c_nov})
        self.uber.refresh_from_db()
        self.assertIsNone(self.uber.recurrente)

        self.m_bambu.refresh_from_db()
        self.m_claude.refresh_from_db()
        self.assertEqual((self.m_bambu.gasto, self.m_claude.gasto), (self.b6, self.c_nov))
        # Sin gastos cargados → no se crea la plantilla.
        self.assertFalse(GastoRecurrente.objects.filter(concepto="Suscripción Meli+").exists())

    def test_correrlo_dos_veces_no_cambia_nada(self):
        self.correr("--aplicar")
        salida = self.correr("--aplicar")
        self.assertIn("Listo: 0 cambios", salida)
        self.assertEqual(GastoRecurrente.objects.count(), 2)

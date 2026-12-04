from datetime import date, datetime
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone, translation

from . import servicios
from .models import Cotizacion


class _Resp:
    def __init__(self, datos):
        self.datos = datos

    def raise_for_status(self):
        pass

    def json(self):
        return self.datos


def _hora(y, m, d, h=11, mi=15):
    return timezone.make_aware(datetime(y, m, d, h, mi))


class MostrarTests(TestCase):
    def setUp(self):
        servicios._CACHE["cuando"] = 0.0

    def test_en_espanol_siempre_pesos(self):
        Cotizacion.objects.create(fecha=date(2026, 12, 4), venta=Decimal("1400"))
        with translation.override("es"):
            self.assertEqual(servicios.mostrar(Decimal("1500")), "$ 1.500,00")
            self.assertEqual(servicios.mostrar(Decimal("-690")), "$ -690,00")
            self.assertEqual(servicios.mostrar(18500.5, 0), "$ 18.501")
            self.assertEqual(servicios.para_grafico(Decimal("2800")), 2800.0)

    def test_en_ingles_dolares_con_la_ultima_cotizacion(self):
        Cotizacion.objects.create(fecha=date(2026, 12, 3), venta=Decimal("1000"))
        Cotizacion.objects.create(fecha=date(2026, 12, 4), venta=Decimal("1400"))
        with translation.override("en"):
            self.assertEqual(servicios.mostrar(Decimal("2100000")), "US$ 1,500.00")
            self.assertEqual(servicios.mostrar(Decimal("-700")), "-US$ 0.50")
            self.assertEqual(servicios.para_grafico(Decimal("2800")), 2.0)

    def test_en_ingles_sin_cotizacion_se_ve_en_pesos_con_ars(self):
        with translation.override("en"):
            self.assertEqual(servicios.mostrar(Decimal("1500")), "ARS 1,500.00")


class ActualizarCotizacionTests(TestCase):
    def _correr(self, ahora, datos=None, **kw):
        servicios._CACHE["cuando"] = 0.0
        fuente = mock.patch("moneda.servicios.requests.get", return_value=_Resp(datos or {}))
        with mock.patch("django.utils.timezone.now", return_value=ahora), fuente as get:
            out = StringIO()
            call_command("actualizar_cotizacion", stdout=out, **kw)
        return get, out.getvalue()

    def test_guarda_la_del_dia_una_sola_vez(self):
        datos = {"compra": 1390, "venta": 1415.5, "fechaActualizacion": "2026-12-04T11:12:00-03:00"}
        get, _ = self._correr(_hora(2026, 12, 4), datos)
        self.assertEqual(get.call_count, 1)
        cot = Cotizacion.objects.get()
        self.assertEqual((cot.fecha, cot.venta, cot.tipo), (date(2026, 12, 4), Decimal("1415.50"), "MEP"))
        get, out = self._correr(_hora(2026, 12, 4, 11, 45), datos)
        self.assertEqual(get.call_count, 0)
        self.assertIn("Ya está", out)

    def test_fin_de_semana_no_consulta(self):
        get, out = self._correr(_hora(2026, 12, 5))  # sábado
        self.assertEqual(get.call_count, 0)
        self.assertFalse(Cotizacion.objects.exists())

    def test_feriado_guarda_la_que_informa_la_fuente(self):
        datos = {"venta": 1400, "fechaActualizacion": "2026-12-07T17:00:00-03:00"}
        _, out = self._correr(_hora(2026, 12, 8), datos)  # 08/12 feriado: la fuente sigue con la del 07
        self.assertEqual(Cotizacion.objects.get().fecha, date(2026, 12, 7))
        self.assertIn("feriado", out)

    def test_si_falla_avisa_con_error(self):
        with mock.patch("moneda.servicios.requests.get", side_effect=OSError("sin red")), \
                mock.patch("django.utils.timezone.now", return_value=_hora(2026, 12, 4)):
            with self.assertRaises(CommandError):
                call_command("actualizar_cotizacion", stdout=StringIO())


class UnidadesTests(TestCase):
    def test_textos_en_metrico_e_imperial(self):
        from . import unidades as u
        with translation.override("es"):
            self.assertEqual(u.gramos(Decimal("1250")), "1.250 g")
            self.assertEqual(u.kilos(Decimal("1.5")), "1,5 kg")
            self.assertEqual(u.centimetros(Decimal("10")), "10 cm")
            self.assertEqual(u.celsius(210), "210 °C")
        with translation.override("en"):
            self.assertEqual(u.gramos(Decimal("100")), "3.5 oz")
            self.assertEqual(u.gramos(Decimal("1000")), "2.2 lb")
            self.assertEqual(u.kilos(Decimal("1")), "2.2 lb")
            self.assertEqual(u.centimetros(Decimal("10")), "3.94 in")
            self.assertEqual(u.celsius(210), "410 °F")
            self.assertEqual(u.cantidad_insumo(Decimal("3"), "UNIT"), "3")
            self.assertEqual(u.cantidad_insumo(Decimal("1"), "METER"), "3.28 ft")

    def test_precio_por_kilo_pasa_a_libra_y_dolar(self):
        from . import unidades as u
        Cotizacion.objects.create(fecha=date(2026, 12, 4), venta=Decimal("1000"))
        servicios._CACHE["cuando"] = 0.0
        with translation.override("es"):
            self.assertEqual(u.por_kg(Decimal("20000")), "$ 20.000,00/kg")
        with translation.override("en"):
            self.assertEqual(u.por_kg(Decimal("20000")), "US$ 9.07/lb")

    def test_formulario_en_ingles_muestra_onzas_y_guarda_gramos_sin_correrse(self):
        from django.contrib.auth.models import User

        from inventory.models import Filament
        fil = Filament.objects.create(brand="G", material_type="PLA", color="Rojo", cost_per_kg=Decimal("20000"),
                                      stock_grams=Decimal("500"), min_stock=Decimal("1000"))
        admin = User.objects.create_superuser("jefe", password="x")
        self.client.force_login(admin)
        self.client.cookies["django_language"] = "en"
        self.addCleanup(translation.activate, "es-ar")  # el pedido en inglés deja el idioma activo en el hilo
        r = self.client.get(f"/admin/inventory/filament/{fil.pk}/change/")
        self.assertContains(r, "Minimum stock (oz)")
        self.assertContains(r, 'value="35.274"')   # 1000 g
        self.assertContains(r, "1.1 lb")      # stock disponible, solo lectura: 500 g
        datos = {"brand": "G", "material_type": "PLA", "color": "Rojo", "cost_per_kg": "20000", "min_stock": "35.274",
                 "is_active": "on", "_save": "1"}
        form = r.context["adminform"].form
        for nombre, campo in form.fields.items():
            if nombre not in datos and campo.initial is not None and not isinstance(campo.initial, bool):
                datos[nombre] = campo.prepare_value(form.initial.get(nombre, campo.initial)) or ""
        r = self.client.post(f"/admin/inventory/filament/{fil.pk}/change/", datos)
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["adminform"].form.errors)
        fil.refresh_from_db()
        self.assertEqual((fil.min_stock, fil.stock_grams), (Decimal("1000.00"), Decimal("500.00")))
        datos["min_stock"] = "16"  # 1 lb
        self.client.post(f"/admin/inventory/filament/{fil.pk}/change/", datos)
        fil.refresh_from_db()
        self.assertEqual(fil.min_stock, Decimal("453.59"))


class PreciosPorUnidadTests(TestCase):
    def test_ida_y_vuelta_exacta_en_dolares(self):
        import random

        from .unidades import CampoConvertido
        Cotizacion.objects.create(fecha=date(2026, 12, 4), venta=Decimal("1652.70"))
        servicios._CACHE["cuando"] = 0.0
        rnd = random.Random(7)
        with translation.override("en"):
            kg = CampoConvertido(unidad="$/kg", decimales_modelo=2)
            g = CampoConvertido(unidad="$/g", decimales_modelo=4)
            self.assertEqual(kg.prepare_value(Decimal("20000")), "5.489107")   # US$ por libra
            self.assertEqual(kg.to_python("5.489107"), Decimal("20000.00"))
            for _ in range(500):
                p = Decimal(rnd.randint(1, 9_999_999)) / 100
                self.assertEqual(kg.to_python(kg.prepare_value(p)), p)
                pg = Decimal(rnd.randint(1, 9_999_999)) / 10000
                self.assertEqual(g.to_python(g.prepare_value(pg)), pg)

    def test_sin_cotizacion_queda_en_pesos(self):
        from .unidades import CampoConvertido
        servicios._CACHE["cuando"] = 0.0
        with translation.override("en"):
            kg = CampoConvertido(unidad="$/kg", decimales_modelo=2)
            self.assertEqual(kg.prepare_value(Decimal("20000")), Decimal("20000"))

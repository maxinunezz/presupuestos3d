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

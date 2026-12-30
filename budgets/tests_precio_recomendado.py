"""Precio recomendado (30/12/2026): 65 % de ganancia sobre el precio en venta directa y la ganancia
objetivo de cada canal contada después de comisión, otros costos, cargo fijo y envío."""
from decimal import Decimal as D

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from inventory.models import Filament

from .models import CanalCargoFijoTramo, CanalVenta, ProductoCanalPrecio, estado_ganancia, redondear_precio
from .tests import add_pieza, make_producto

TOKEN = "token-de-prueba"


class _Base(TestCase):
    def setUp(self):
        # Las migraciones ya crean los canales: se les fijan los valores de hoy para que las cuentas sean exactas.
        self.ml, _ = CanalVenta.objects.update_or_create(nombre="Mercado Libre", defaults=dict(
            comision_percent=D("14.65"), otros_costos_percent=D("8.90"), costo_fijo=D("1390"), costo_envio=D("0"),
            ganancia_objetivo_percent=D("35")))
        self.web, _ = CanalVenta.objects.update_or_create(nombre="Página Web", defaults=dict(
            comision_percent=D("4.30"), otros_costos_percent=D("0"), costo_fijo=D("0"), costo_envio=D("0"),
            ganancia_objetivo_percent=D("60")))
        CanalVenta.objects.exclude(pk__in=[self.ml.pk, self.web.pk]).update(is_active=False)
        self.fil = Filament.objects.create(brand="Grilon", material_type="PLA", color="Rojo",
                                           cost_per_kg=D("10000"), stock_grams=D("5000"))
        # 1 kg a $10.000, sin máquina ni mano de obra ni merma: costo exacto $10.000.
        self.p = make_producto(name="Copa", machine_cost_per_hour=D("0"), sale_price=D("28600"))
        add_pieza(self.p, self.fil, D("1000"))

    def _pc(self, canal):
        return ProductoCanalPrecio.objects.get(producto=self.p, canal=canal)


class PrecioRecomendadoTests(_Base):
    def _pc(self, canal):
        return ProductoCanalPrecio.objects.get(producto=self.p, canal=canal)

    def test_redondeo_hacia_arriba(self):
        self.assertEqual(redondear_precio(D("28571.43")), D("28600.00"))
        self.assertEqual(redondear_precio(D("28500")), D("28500.00"))

    def test_venta_directa(self):
        self.assertEqual(self.p.unit_cost_avg, D("10000.00"))
        self.assertEqual(self.p.precio_recomendado, D("28600.00"))  # 10.000 ÷ 0,35 = 28.571
        self.assertEqual(self.p.estado_ganancia, "ok")

    def test_sin_costo_no_recomienda(self):
        vacio = make_producto(name="Sin piezas")
        self.assertIsNone(vacio.precio_recomendado)

    def test_semaforo(self):
        self.assertEqual(estado_ganancia(D("65"), D("65")), "ok")
        self.assertEqual(estado_ganancia(D("50"), D("65")), "cerca")
        self.assertEqual(estado_ganancia(D("49.99"), D("65")), "bajo")
        self.assertEqual(estado_ganancia(D("-5"), D("10")), "bajo")
        self.p.sale_price = D("0")
        self.assertEqual(self.p.estado_ganancia, "sin_precio")

    def test_canales_despues_de_comisiones(self):
        ml, web = self._pc(self.ml), self._pc(self.web)
        self.assertEqual(ml.precio_recomendado, D("27500.00"))   # (10.000 + 1.390) ÷ (1 − 0,35 − 0,2355)
        self.assertEqual(web.precio_recomendado, D("28100.00"))  # 10.000 ÷ (1 − 0,60 − 0,043)
        self.assertGreaterEqual(ml.margen_neto_para(ml.precio_recomendado), D("35"))
        self.assertGreaterEqual(web.margen_neto_para(web.precio_recomendado), D("60"))

    def test_tramos_de_cargo_fijo(self):
        for desde, hasta, fijo in ((0, 15000, 1330), (15000, 24000, 2740), (24000, 33000, 3320), (33000, None, 0)):
            CanalCargoFijoTramo.objects.create(canal=self.ml, precio_desde=D(desde),
                                               precio_hasta=D(hasta) if hasta else None, cargo_fijo=D(fijo))
        ml = self._pc(self.ml)
        self.assertEqual(ml.precio_recomendado, D("32200.00"))  # cae en el tramo de $3.320
        self.assertGreaterEqual(ml.margen_neto_para(D("32200")), D("35"))

    def test_siempre_llega_al_objetivo(self):
        for desde, hasta, fijo in ((0, 15000, 1330), (15000, 24000, 2740), (24000, 33000, 3320)):
            CanalCargoFijoTramo.objects.create(canal=self.ml, precio_desde=D(desde), precio_hasta=D(hasta), cargo_fijo=D(fijo))
        for gramos in range(10, 4000, 137):
            self.p.producto_piezas.all().delete()
            add_pieza(self.p, self.fil, D(gramos))
            ml = self._pc(self.ml)
            precio = ml.precio_recomendado
            self.assertGreaterEqual(ml.margen_neto_para(precio), D("35"), gramos)
            self.assertLess(ml.margen_neto_para(precio - 100, exacto=True), D("35"), gramos)  # y es el más bajo que llega

    def test_canal_imposible(self):
        caro = CanalVenta.objects.create(nombre="Caro", comision_percent=D("40"), ganancia_objetivo_percent=D("65"))
        pc = self._pc(caro)
        self.assertTrue(pc.objetivo_imposible)
        self.assertIsNone(pc.precio_recomendado)

    def test_ficha_lista_y_filtro(self):
        admin = User.objects.create_superuser("maxi", "m@x.com", "x")
        self.client.force_login(admin)
        html = self.client.get(f"/admin/budgets/producto/{self.p.pk}/change/").content.decode()
        self.assertIn("Usar este precio", html)
        self.assertIn("c.value='28600'", html)
        self.assertIn("Precio recomendado", html)
        barato = make_producto(name="Llavero barato", machine_cost_per_hour=D("0"), sale_price=D("12000"))
        add_pieza(barato, self.fil, D("1000"), name="Otra")
        lista = self.client.get("/admin/budgets/producto/", {"ganancia": "directa"}).content.decode()
        self.assertIn("Llavero barato", lista)
        self.assertNotIn(">Copa<", lista)
        lista = self.client.get("/admin/budgets/producto/", {"ganancia": f"canal_{self.ml.pk}"}).content.decode()
        self.assertIn("Llavero barato", lista)
        self.assertNotIn(">Copa<", lista)  # $28.600 en ML deja 36,6 %: llega al 35 %


@override_settings(AGENTES_API_TOKEN=TOKEN)
class PrecioRecomendadoRoqueTests(_Base):
    def setUp(self):
        super().setUp()
        self.api = APIClient()
        self.api.credentials(HTTP_X_AGENTES_TOKEN=TOKEN)

    def test_roque_ve_lo_mismo_que_la_ficha(self):
        r = self.api.get(f"/api/agentes/productos/{self.p.id}/").json()
        self.assertEqual(r["precio_recomendado"], "28600.00")
        self.assertEqual(r["ganancia_sobre_precio_pct"], str(self.p.margin_on_price_percent))
        self.assertEqual(r["estado_ganancia"], "ok")
        canales = {c["canal"]: c for c in r["canales"]}
        self.assertEqual(canales["Mercado Libre"]["precio_recomendado"], "27500.00")
        self.assertEqual(canales["Mercado Libre"]["ganancia_objetivo_pct"], "35.00")
        self.assertEqual(canales["Página Web"]["precio_recomendado"], "28100.00")

    def test_simular_avisa_precio_bajo(self):
        r = self.api.get("/api/agentes/simular-pedido/", {"items": f"{self.p.id}:2:15000"}).json()
        item = r["items"][0]
        self.assertEqual(item["precio_recomendado"], "28600.00")
        self.assertEqual(item["estado_ganancia"], "bajo")  # 33 % de ganancia
        self.assertEqual(r["totales"]["ganancia_sobre_precio_pct"], "33.33")

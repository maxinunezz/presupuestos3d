"""Pedido con un producto sin ficha de costeo (01/12/2026, caso real #185 Maycol IG).

Antes: al aprobar, la línea se daba por producida con 0 trabajos → el pedido quedaba «listo para entregar», sin
descontar filamento y con el costo mal. Ahora espera la ficha (como espera el Diseño listo) y entra sola a la cola
cuando se carga, sea por Roque (escritura/productos/<id>/ficha/) o a mano en el admin.
"""
from decimal import Decimal

from django.test import override_settings
from rest_framework.test import APIClient

from inventory.models import Aggregate, Filament

from .models import Pieza, PiezaFilamentLine, Presupuesto, PresupuestoItem, ProductoPieza, RegistroAgente
from .tests import make_producto
from .tests_circuito import _Base

ESCRITURA = "token-escritura"


@override_settings(AGENTES_API_TOKEN="token-lectura", AGENTES_ESCRITURA_TOKEN=ESCRITURA, SENA_MINIMA_PCT=0)
class FichaCosteoTests(_Base):
    def setUp(self):
        super().setUp()
        self.c = APIClient()
        self.c.credentials(HTTP_X_AGENTES_ESCRITURA_TOKEN=ESCRITURA)
        self.negro = Filament.objects.create(brand="Hellbot", material_type="PLA", color="Negro",
                                             cost_per_kg=Decimal("17000"), stock_grams=Decimal("5000"))
        self.plata = Filament.objects.create(brand="Hellbot", material_type="PLA Silk", color="Plateado",
                                             cost_per_kg=Decimal("25000"), stock_grams=Decimal("1000"))
        self.argolla = Aggregate.objects.create(name="Argolla llavero", cost_per_unit=Decimal("50"),
                                                stock_quantity=Decimal("100"))
        # como lo deja Roque al vender un «producto nuevo»: sin piezas; acá con el diseño ya listo
        self.llavero = make_producto(name="Llavero lavadero 25-8", sale_price=Decimal("1000"))

    def post(self, ruta, **d):
        return self.c.post(f"/api/agentes/escritura/{ruta}", {"aprobo": "Lucas", **d}, format="json")

    def _aprobado(self, cantidad=20, producto=None):
        p = self._pedido(cantidad=cantidad, producto=producto or self.llavero, cliente="Maycol IG")
        self._sena(p)
        p.refresh_from_db()
        r = p.approve()
        p.refresh_from_db()
        return p, r

    def _ficha(self, clave="f1", **extra):
        return self.post(f"productos/{self.llavero.pk}/ficha/", clave=clave, piezas=[{
            "nombre": "Llavero", "piezas_por_impresion": 10, "minutos": 190, "filamentos": [
                {"filamento_id": self.negro.pk, "gramos": 49}, {"filamento_id": self.plata.pk, "gramos": 8}]}],
            agregados=[{"insumo_id": self.argolla.pk, "cantidad": 1}], **extra)

    def test_sin_ficha_no_queda_listo_para_entregar(self):
        p, r = self._aprobado()
        self.assertEqual(p.status, Presupuesto.Status.APPROVED)
        self.assertEqual(r["esperando_costeo"], ["Llavero lavadero 25-8"])
        self.assertFalse(p.jobs.exists())
        self.assertFalse(p.items.get().produccion_generada)
        self.assertFalse(p.is_ready_to_deliver)
        self.assertEqual(p.productos_sin_costeo(), ["Llavero lavadero 25-8"])
        self.assertEqual(Filament.objects.get(pk=self.negro.pk).stock_grams, Decimal("5000"))

    def test_cargar_ficha_por_roque_manda_el_pedido_a_la_cola(self):
        p, _ = self._aprobado()
        r = self._ficha(verificado_por="Lucas")
        self.assertEqual(r.status_code, 201, r.content)
        d = r.json()
        self.assertEqual(d["piezas"], 1)
        self.assertEqual(d["agregados"], 1)
        self.assertTrue(d["verificado"])
        self.assertEqual(d["pedidos_en_cola"][0]["presupuesto_id"], p.pk)
        self.assertGreater(d["pedidos_en_cola"][0]["trabajos"], 0)
        self.assertEqual(d["pedidos_en_cola"][0]["sigue_esperando"], [])
        p.refresh_from_db()
        self.assertTrue(p.items.get().produccion_generada)
        self.assertTrue(p.jobs.exists())
        self.assertFalse(p.is_ready_to_deliver)
        # 20 llaveros, 10 por impresión → 2 impresiones × 49 g de negro (sin merma en make_producto)
        self.assertEqual(Filament.objects.get(pk=self.negro.pk).stock_grams, Decimal("4902"))
        self.assertEqual(Filament.objects.get(pk=self.plata.pk).stock_grams, Decimal("984"))
        self.assertEqual(Aggregate.objects.get(pk=self.argolla.pk).stock_quantity, Decimal("80"))
        self.assertTrue(RegistroAgente.objects.filter(clave="f1", operacion="ficha").exists())

    def test_ficha_es_idempotente_y_no_pisa_una_ficha_existente(self):
        self._aprobado()
        self.assertEqual(self._ficha().status_code, 201)
        self.assertTrue(self._ficha().json().get("repetido"))     # misma clave: no repite
        r = self._ficha(clave="f2")                                # clave nueva sobre ficha cargada: no
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["motivo"], "ya_tiene_ficha")
        self.assertEqual(self.llavero.producto_piezas.count(), 1)

    def test_ficha_invalida(self):
        r = self.post(f"productos/{self.llavero.pk}/ficha/", clave="x", piezas=[{"minutos": 0, "filamentos": []}])
        self.assertEqual(r.status_code, 400)
        r = self.post(f"productos/{self.llavero.pk}/ficha/", clave="y", piezas=[
            {"minutos": 10, "filamentos": [{"filamento_id": 99999, "gramos": 3}]}])
        self.assertEqual(r.status_code, 400)
        self.assertFalse(self.llavero.producto_piezas.exists())

    def test_ficha_cargada_a_mano_en_el_admin_tambien_libera(self):
        p, _ = self._aprobado(cantidad=3)
        with self.captureOnCommitCallbacks(execute=True):
            pieza = Pieza.objects.create(name="Llavero", pieces_per_gcode=1, print_time_minutes=Decimal("30"))
            PiezaFilamentLine.objects.create(pieza=pieza, filament=self.negro, grams_used=Decimal("10"))
            ProductoPieza.objects.create(producto=self.llavero, pieza=pieza, units_needed=1)
        p.refresh_from_db()
        self.assertTrue(p.items.get().produccion_generada)
        self.assertEqual(p.jobs.count(), 1)

    def test_sin_ficha_y_sin_diseno_espera_las_dos_cosas(self):
        self.llavero.diseno_listo = False
        self.llavero.save()
        p, r = self._aprobado()
        self.assertEqual(r["esperando_diseno"], [])   # sin piezas, «esperando diseño» no lo detecta solo
        self.assertEqual(r["esperando_costeo"], ["Llavero lavadero 25-8"])
        self.assertEqual(self._ficha().status_code, 201)
        p.refresh_from_db()
        self.assertFalse(p.items.get().produccion_generada)   # ahora espera el diseño
        self.assertEqual(p.productos_sin_diseno_listo(), ["Llavero lavadero 25-8"])
        self.llavero.refresh_from_db()
        self.llavero.diseno_listo = True
        self.llavero.save()
        p.refresh_from_db()
        self.assertTrue(p.items.get().produccion_generada)
        self.assertTrue(p.jobs.exists())

    def test_stock_de_terminados_no_necesita_ficha(self):
        self.llavero.stock_quantity = 20
        self.llavero.save()
        p, r = self._aprobado()
        self.assertEqual(r["esperando_costeo"], [])
        self.assertTrue(p.is_ready_to_deliver)

    def test_detalle_marca_la_espera_de_costeo(self):
        p, _ = self._aprobado()
        c = APIClient()
        c.credentials(HTTP_X_AGENTES_TOKEN="token-lectura")
        r = c.get(f"/api/agentes/presupuestos/{p.pk}/")
        self.assertEqual(r.status_code, 200, r.content)
        item = r.json()["items"][0]
        self.assertTrue(item["esperando_costeo"])
        self.assertTrue(item["sin_ficha"])
        self.assertFalse(item["esperando_diseno"])
        self.assertFalse(r.json()["listo_para_entregar"])

    def test_aprobar_por_roque_avisa_la_espera(self):
        p = self._pedido(cantidad=20, producto=self.llavero, cliente="Maycol IG")
        self._sena(p)
        r = self.post(f"presupuestos/{p.pk}/aprobar/", clave="ap")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["esperando_costeo"], ["Llavero lavadero 25-8"])
        self.assertEqual(r.json()["trabajos"], 0)

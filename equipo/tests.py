"""Kanban de producción: la tarjeta refleja el pedido real, las acciones respetan los controles y los roles."""
from datetime import timedelta
from decimal import Decimal
from io import BytesIO

from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from budgets.models import PagoPresupuesto, Presupuesto, PresupuestoItem, Producto
from budgets.tests import add_pieza, make_producto
from inventory.models import Filament
from production.models import Maquina, ProductionJob

from . import etapas, servicios
from .models import Adjunto, Comentario, Evento, Pagina, Persona, Tarjeta, VersionPagina


class _Base(TestCase):
    def setUp(self):
        Maquina.objects.create(name="Bambu", is_active=True, supports_multicolor=True)
        self.fil = Filament.objects.create(brand="G", material_type="PLA", color="Rojo", cost_per_kg=Decimal("10000"),
                                           stock_grams=Decimal("10000"))
        self.prod = make_producto(name="Cortante", sale_price=Decimal("1000"))
        add_pieza(self.prod, self.fil, Decimal("100"))
        self.lucas = self._usuario("admin2", "Dirección", superuser=True)
        self.maxi = self._usuario("admin", "Producción", superuser=True)
        self.dana = self._usuario("admin3", "Diseño")
        self.otro = User.objects.create_user("miguel", password="x")

    def _usuario(self, username, grupo, superuser=False):
        u = User.objects.create_user(username, password="x", is_staff=True, is_superuser=superuser)
        u.groups.add(Group.objects.get(name=grupo))
        nombre = {"admin2": "Lucas", "admin": "Maxi", "admin3": "Dana"}[username]
        Persona.objects.filter(nombre=nombre).update(usuario=u)
        return u

    def _pedido(self, cantidad=2, producto=None, vendedor="Lucas", sena=True):
        p = Presupuesto.objects.create(client_name="Panadería Sol", vendedor=vendedor)
        PresupuestoItem.objects.create(presupuesto=p, producto=producto or self.prod, quantity=cantidad)
        if sena:
            PagoPresupuesto.objects.create(presupuesto=p, tipo="SENA", monto=p.total / 2, medio_pago="TRANSFERENCIA")
        servicios.sincronizar(p)
        return p

    def _tarjeta(self, p):
        return Tarjeta.objects.get(presupuesto=p)

    def _etapa(self, p):
        p.refresh_from_db()
        return etapas.calcular(p).etapa


class PersonasYGruposTests(_Base):
    def test_grupos_creados(self):
        self.assertEqual(set(Group.objects.values_list("name", flat=True)) >= {"Dirección", "Producción", "Diseño", "Ventas"}, True)

    def test_superusuario_sin_grupo_no_aprueba(self):
        u = User.objects.create_superuser("root", password="x")
        p = self._pedido()
        self.assertEqual(servicios.acciones(self._tarjeta(p), u), [])


class EtapasTests(_Base):
    def test_recorrido_completo_refleja_el_pedido(self):
        p = self._pedido()
        t = self._tarjeta(p)
        self.assertEqual(t.etapa_vista, "confirmar")
        self.assertEqual(t.dueno.nombre, "Lucas")
        self.assertGreaterEqual(t.numero, 236)

        servicios.ejecutar(t, "confirmar", self.lucas)
        self.assertEqual(self._etapa(p), "imprimir")
        t.refresh_from_db()
        self.assertEqual((t.etapa_vista, t.dueno.nombre), ("imprimir", "Maxi"))

        j = p.jobs.first()
        j.status = ProductionJob.Status.PRINTING
        j.save()
        servicios.sincronizar(p)
        self.assertEqual(self._etapa(p), "imprimiendo")

        for j in p.jobs.all():
            j.status = ProductionJob.Status.DONE
            j.save()
        p.sync_status_from_jobs()
        servicios.sincronizar(p)
        self.assertEqual(self._etapa(p), "post")

        servicios.ejecutar(self._tarjeta(p), "terminar_post", self.maxi)
        self.assertEqual(self._etapa(p), "listo")
        self.assertEqual(self._tarjeta(p).dueno.nombre, "Lucas")

        servicios.ejecutar(self._tarjeta(p), "entregar", self.lucas)
        self.assertEqual(self._etapa(p), "entregado")
        textos = list(Evento.objects.filter(tarjeta__presupuesto=p, tipo="etapa").values_list("texto", flat=True))
        self.assertIn("Pasó a Post-impresión", textos)

    def test_sin_sena_se_confirma_y_queda_en_rojo(self):
        """04/12/2026: la seña no frena; la tarjeta queda con «Falta cobrar la seña» en rojo hasta que se cobre."""
        p = self._pedido(sena=False)
        t = self._tarjeta(p)
        self.assertEqual(etapas.calcular(p).traba.texto, "Falta cobrar la seña")
        servicios.ejecutar(t, "confirmar", self.lucas)
        self.assertEqual(self._etapa(p), "imprimir")
        est = etapas.calcular(p)
        self.assertEqual((est.traba.texto, est.traba.es_espera), ("Falta cobrar la seña", False))
        PagoPresupuesto.objects.create(presupuesto=p, tipo="SENA", monto=p.total / 2, medio_pago="TRANSFERENCIA")
        p.refresh_from_db()
        self.assertIsNone(etapas.calcular(p).traba)

    def test_diseno_cliente_y_listo(self):
        nuevo = make_producto(name="Topper", sale_price=Decimal("1000"), diseno_listo=False)
        add_pieza(nuevo, self.fil, Decimal("50"))
        p = self._pedido(producto=nuevo)
        servicios.ejecutar(self._tarjeta(p), "confirmar", self.lucas)
        self.assertEqual(self._etapa(p), "diseno")
        t = self._tarjeta(p)
        self.assertEqual(t.dueno.nombre, "Dana")
        claves = [a.clave for a in servicios.acciones(t, self.dana)]
        self.assertEqual(claves, ["diseno_listo", "al_cliente"])  # Dana pide diseño listo (con aprobación de Lucas)
        self.assertTrue(next(a for a in servicios.acciones(self._tarjeta(p), self.dana) if a.clave == "diseno_listo").aprobacion)
        servicios.ejecutar(t, "al_cliente", self.dana)
        self.assertTrue(etapas.calcular(p).traba.es_espera)
        with self.settings(ROQUE_CHAT_URL=""):
            servicios.ejecutar(t, "diseno_listo", self.dana)  # queda pedido a Lucas: no avanza
        self.assertEqual(self._etapa(p), "diseno")
        servicios.ejecutar(t, "diseno_listo", self.lucas)
        self.assertEqual(self._etapa(p), "imprimir")
        self.assertTrue(p.jobs.exists())

    def test_maxi_no_confirma_ni_entrega(self):
        p = self._pedido()
        self.assertEqual(servicios.acciones(self._tarjeta(p), self.maxi), [])
        with self.assertRaises(servicios.NoSePuede):
            servicios.ejecutar(self._tarjeta(p), "confirmar", self.maxi)

    def test_cancelado_sale_del_tablero(self):
        p = self._pedido()
        p.status = Presupuesto.Status.CANCELLED
        p.save()
        servicios.sincronizar(p)
        self.assertIsNotNone(self._tarjeta(p).archivada_en)

    def test_numero_no_se_cambia_ni_se_borra(self):
        t = self._tarjeta(self._pedido())
        t.numero = 1
        with self.assertRaises(ValueError):
            t.save()
        with self.assertRaises(ValueError):
            Tarjeta.objects.get(pk=t.pk).delete()

    def test_control_corrige_lo_cambiado_por_fuera(self):
        p = self._pedido()
        Tarjeta.objects.filter(presupuesto=p).update(etapa_vista="listo")
        corregidas = servicios.sincronizar_todo()
        self.assertIn((self._tarjeta(p).codigo, "listo", "confirmar"), corregidas)
        self.assertTrue(Evento.objects.filter(tipo="correccion").exists())

    def test_reasignar_solo_lucas_y_vale_hasta_cambiar_de_etapa(self):
        p = self._pedido()
        t = self._tarjeta(p)
        with self.assertRaises(servicios.NoSePuede):
            servicios.reasignar(t, Persona.objects.get(nombre="Dana"), self.maxi)
        servicios.reasignar(t, Persona.objects.get(nombre="Maxi"), self.lucas)
        servicios.sincronizar(p)
        self.assertEqual(self._tarjeta(p).dueno.nombre, "Maxi")
        servicios.ejecutar(self._tarjeta(p), "confirmar", self.lucas)
        self.assertEqual(self._tarjeta(p).dueno.nombre, "Maxi")  # imprimir → Maxi por regla


class ComentariosAdjuntosTests(_Base):
    def test_comentario_y_adjuntos(self):
        t = self._tarjeta(self._pedido())
        servicios.comentar(t, "El cliente mandó la foto", self.dana)
        img = SimpleUploadedFile("remera.HEIC", b"x" * 10)
        a = servicios.adjuntar(t, img, self.dana)
        self.assertEqual((a.clase, a.formato, a.almacen, a.subido_por), ("imagen", "heic", "local", "Dana"))
        stl = servicios.adjuntar(t, SimpleUploadedFile("oso.stl", b"solid x"), self.lucas)
        self.assertEqual(stl.clase, "modelo")
        with self.assertRaises(servicios.NoSePuede):
            servicios.adjuntar(t, SimpleUploadedFile("virus.exe", b"x"), self.lucas)
        servicios.adjunto_a_papelera(a, self.lucas)
        self.assertEqual(Adjunto.objects.filter(borrado_en__isnull=True).count(), 1)

    @override_settings(EQUIPO_ADJUNTO_MAX_MB=0)
    def test_limite_de_tamano(self):
        t = self._tarjeta(self._pedido())
        with self.assertRaises(servicios.NoSePuede):
            servicios.adjuntar(t, SimpleUploadedFile("a.stl", b"x" * 10), self.lucas)


class PantallaTests(_Base):
    def test_hay_que_entrar(self):
        self.assertEqual(self.client.get("/kanban/").status_code, 302)

    def test_kanban_lo_ven_todos_y_sin_plata(self):
        self._pedido()
        self.client.force_login(self.otro)
        r = self.client.get("/kanban/")
        self.assertContains(r, "Panadería Sol")
        self.assertNotContains(r, "$")
        self.assertNotContains(r, "Confirmar pedido")

    def test_lucas_ve_el_boton_y_confirma_por_htmx(self):
        p = self._pedido()
        t = self._tarjeta(p)
        self.client.force_login(self.lucas)
        self.assertContains(self.client.get("/kanban/"), "Confirmar pedido")
        r = self.client.post(f"/kanban/{t.codigo}/accion/confirmar/", HTTP_HX_REQUEST="true")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._etapa(p), "imprimir")

    def test_rechazo_vuelve_con_motivo(self):
        t = self._tarjeta(self._pedido(sena=False))
        self.client.force_login(self.maxi)  # confirmar no le corresponde: vuelve con el motivo
        r = self.client.post(f"/kanban/{t.codigo}/accion/confirmar/", HTTP_HX_REQUEST="true")
        self.assertContains(r, "tarjeta--rebote")
        self.assertContains(r, "No se pudo")

    def test_ficha_comentar_y_adjuntar(self):
        t = self._tarjeta(self._pedido())
        self.client.force_login(self.dana)
        self.assertContains(self.client.get(f"/kanban/{t.codigo}/"), t.codigo)
        self.assertContains(self.client.post(f"/kanban/{t.codigo}/comentar/", {"texto": "Hola"}), "Hola")
        r = self.client.post(f"/kanban/{t.codigo}/adjuntar/", {"archivos": [SimpleUploadedFile("a.png", b"png")]})
        self.assertContains(r, "a.png")
        a = Adjunto.objects.get()
        self.assertEqual(self.client.get(f"/archivo/{a.pk}/").status_code, 200)

    def test_taller(self):
        self.client.force_login(self.maxi)
        r = self.client.post("/taller/nueva/", {"titulo": "Reparar Ender 3v3", "dueno": Persona.objects.get(nombre="Maxi").pk})
        self.assertContains(r, "Reparar Ender 3v3")
        t = Tarjeta.objects.get(tipo="taller")
        self.client.post(f"/taller/{t.codigo}/mover/en_curso/")
        t.refresh_from_db()
        self.assertEqual(t.estado_taller, "en_curso")
        self.assertContains(self.client.get("/taller/"), "Reparar Ender 3v3")

    def test_taller_ideas(self):
        self.client.force_login(self.maxi)
        r = self.client.post("/taller/nueva/", {"titulo": "Llaveros de animales", "estado": "idea", "area": "diseno"})
        self.assertEqual(r["HX-Retarget"], "#lista-diseno")
        t = Tarjeta.objects.get(tipo="taller")
        self.assertEqual((t.estado_taller, t.area), ("idea", "diseno"))
        r = self.client.get("/taller/?estado=idea")
        self.assertContains(r, 'id="lista-diseno"')
        self.assertContains(r, "Llaveros de animales")
        self.assertNotContains(self.client.get("/taller/?estado=por_hacer"), "Llaveros de animales")

    def test_taller_formulario_apunta_a_algo_que_existe(self):
        # 28/12/2026: el formulario apuntaba a #lista-por_hacer, que no existe desde que las columnas son por área;
        # htmx no manda nada si no encuentra el destino, así que «Crear tarea» no hacía nada.
        import re
        self.client.force_login(self.maxi)
        html = self.client.get("/taller/").content.decode()
        form = re.search(r'<form hx-post="/taller/nueva/"[^>]*>', html).group(0)
        destino = re.search(r'hx-target="#([^"]+)"', form).group(1)
        self.assertIn(f'id="{destino}"', html)

    def test_taller_historial(self):
        from datetime import datetime, time
        self.client.force_login(self.maxi)
        self.assertContains(self.client.get("/taller/"), 'href="/taller/historial/"')

        def hecha(titulo, hace=None, area="mantenimiento", cuando=None):
            t = servicios.crear_taller(titulo, self.maxi)
            t.area = area; t.save()
            servicios.mover_taller(t, "hecha", self.maxi)
            if hace is not None or cuando is not None:
                Tarjeta.objects.filter(pk=t.pk).update(actualizada=cuando or timezone.now() - timedelta(days=hace))
            return t
        inicio_mes = timezone.make_aware(datetime.combine(timezone.localdate().replace(day=1), time.min))
        hecha("Cambiar boquilla Bambu")                        # recién hecha: en Tareas y en el Historial
        hecha("Limpiar cama", hace=4)                          # más de 3 días: solo en el Historial
        hecha("Ordenar filamentos", cuando=inicio_mes - timedelta(hours=1))  # del mes pasado: ya no se ve
        servicios.crear_taller("Subir fotos nuevas", self.maxi)  # pendiente: no va al historial
        borrada = hecha("Tarea archivada")
        Tarjeta.objects.filter(pk=borrada.pk).update(archivada_en=timezone.now())

        tareas = self.client.get("/taller/")
        self.assertContains(tareas, "Cambiar boquilla Bambu")
        self.assertNotContains(tareas, "Limpiar cama")
        r = self.client.get("/taller/historial/")
        self.assertContains(r, 'id="lista-mantenimiento"')
        self.assertContains(r, "Cambiar boquilla Bambu")
        if timezone.now() - timedelta(days=4) >= inicio_mes:
            self.assertContains(r, "Limpiar cama")
        self.assertNotContains(r, "Ordenar filamentos")
        self.assertNotContains(r, "Subir fotos nuevas")
        self.assertNotContains(r, "Tarea archivada")
        self.assertNotContains(r, "data-taller")  # solo para mirar: no se arrastra
        self.client.force_login(self.dana)
        self.assertNotContains(self.client.get("/taller/historial/?mias=1"), "Cambiar boquilla Bambu")

    def test_unir_tarea_de_taller_a_su_pedido(self):
        p = self._pedido()
        t = servicios.crear_taller("Llaveros Aoniken", self.maxi)
        Comentario.objects.create(tarjeta=t, autor="Notion", texto="colores: verde", origen="notion")
        self.client.force_login(self.dana)
        self.assertContains(self.client.post(f"/kanban/{t.codigo}/unir/", {"pedido": p.pk}), "Solo Lucas")
        self.client.force_login(self.lucas)
        self.assertContains(self.client.post(f"/kanban/{t.codigo}/unir/", {"pedido": 99999}), "No existe ese pedido")
        r = self.client.post(f"/kanban/{t.codigo}/unir/", {"pedido": f"#{p.pk}"})
        destino = self._tarjeta(p)
        self.assertEqual(r["HX-Redirect"], f"/kanban/{destino.codigo}/")
        t.refresh_from_db()
        self.assertIsNotNone(t.archivada_en)
        self.assertEqual(list(destino.comentarios.values_list("texto", flat=True)), ["colores: verde"])
        self.assertTrue(destino.eventos.filter(texto__contains=t.codigo).exists())
        self.assertNotContains(self.client.get("/taller/"), "Llaveros Aoniken")

    def test_roque_ia_abre_sin_esperar_a_roque(self):
        from unittest import mock

        import requests
        Persona.objects.filter(nombre="Maxi").update(telegram_id=123)
        self.client.force_login(self.maxi)
        with self.settings(ROQUE_CHAT_URL="http://roque.test/chat", ROQUE_CHAT_TOKEN="x"), \
                mock.patch("equipo.roque_chat.requests.request", side_effect=requests.ConnectionError) as llamada:
            r = self.client.get("/roque/")
            self.assertContains(r, "Trayendo la conversación")
            self.assertFalse(llamada.called)
            self.assertContains(self.client.get("/roque/mensajes/?primera=1"), "No me pude conectar con Roque")
            self.assertEqual(self.client.get("/roque/mensajes/").status_code, 204)

    def test_registro_de_roque_todo_solo_para_el_ceo(self):
        from unittest import mock
        Persona.objects.filter(nombre="Lucas").update(telegram_id=1)
        Persona.objects.filter(nombre="Dana").update(telegram_id=3)
        filas = [{"cuando": "2026-12-04T10:00:00-03:00", "quien": "Dana", "uid": 3, "tipo": "Venta",
                  "texto": "50 Llavero · Aonikenk", "estado": "Registrada", "estado_clave": "registrada", "presupuesto": 188}]
        with self.settings(ROQUE_CHAT_URL="http://roque.test/chat", ROQUE_CHAT_TOKEN="x"), \
                mock.patch("equipo.roque_chat._llamar", side_effect=lambda *a, **k: {"registro": [dict(f) for f in filas]}) as llamada:
            self.client.force_login(self.dana)
            self.assertContains(self.client.get("/roque/registro/"), "Lo que le pediste a Roque")
            r = self.client.get("/roque/registro/datos/")
            self.assertContains(r, "50 Llavero · Aonikenk")
            self.assertNotIn("todos", llamada.call_args.kwargs["params"])
            self.client.force_login(self.lucas)
            r = self.client.get("/roque/registro/datos/?quien=Dana")
            self.assertEqual(llamada.call_args.kwargs["params"]["todos"], "1")
            self.assertContains(r, "Todas las personas")
            self.assertContains(r, 'class="registro__quien">Dana')

    def test_manual_solo_con_permiso_y_con_versiones(self):
        self.client.force_login(self.dana)
        self.assertEqual(self.client.get("/manual/").status_code, 404)
        self.client.force_login(self.maxi)
        self.client.post("/manual/", {"contenido": "## Equipo\n- Lucas decide"})
        self.assertEqual(Pagina.objects.get(slug="manual-roque").contenido, "## Equipo\n- Lucas decide")
        self.assertEqual(VersionPagina.objects.count(), 1)

    def test_inicio_y_busqueda(self):
        p = self._pedido()
        self.client.force_login(self.lucas)
        self.assertContains(self.client.get("/"), "Esperan tu aprobación")
        self.assertContains(self.client.get("/buscar/", {"q": f"#{p.pk}"}), "Panadería Sol")

    def test_menu_respeta_permisos(self):
        self.client.force_login(self.otro)
        r = self.client.get("/")
        self.assertNotContains(r, 'href="/manual/"')
        self.assertNotContains(r, "Métricas")
        self.client.force_login(self.lucas)
        r = self.client.get("/")
        self.assertContains(r, '<a href="/manual/">Manual</a>')  # dentro de Roque AI (05/12/2026)
        self.assertContains(r, "Métricas")

    def test_roque_ia_sin_configurar(self):
        self.client.force_login(self.lucas)
        self.assertContains(self.client.get("/roque/"), "todavía no está conectado")


@override_settings(EQUIPO_API_TOKEN="tok")
class ApiRoqueTests(_Base):
    def setUp(self):
        super().setUp()
        from rest_framework.test import APIClient
        self.api = APIClient()
        self.api.credentials(HTTP_X_EQUIPO_TOKEN="tok", HTTP_X_EQUIPO_AUTOR="Dana")

    def test_sin_clave_403(self):
        from rest_framework.test import APIClient
        self.assertEqual(APIClient().get("/api/equipo/tablero/").status_code, 403)

    @override_settings(EQUIPO_API_TOKEN="")
    def test_sin_variable_falla_cerrado(self):
        self.assertEqual(self.api.get("/api/equipo/tablero/").status_code, 403)

    def test_tablero_detalle_comentar_adjuntar(self):
        p = self._pedido()
        t = self._tarjeta(p)
        datos = self.api.get("/api/equipo/tablero/").json()["tarjetas"]
        self.assertEqual([(d["codigo"], d["etapa"], d["pedido"]) for d in datos], [(t.codigo, "confirmar", p.pk)])
        self.assertNotIn("total", str(datos))
        r = self.api.post(f"/api/equipo/tarjetas/{t.codigo}/comentar/", {"texto": "Foto por Telegram"}, format="json")
        self.assertEqual(r.status_code, 201)
        r = self.api.post(f"/api/equipo/tarjetas/{t.codigo}/adjuntar/",
                          {"archivos": [SimpleUploadedFile("foto.jpg", b"jpg")]}, format="multipart")
        self.assertEqual(r.json()["subidos"], ["foto.jpg"])
        det = self.api.get(f"/api/equipo/tarjetas/{t.codigo}/").json()
        self.assertEqual((det["comentarios"], det["adjuntos"]), (1, 1))
        self.assertEqual(det["ultimos_comentarios"][0]["autor"], "Dana")

    def test_taller_y_novedades(self):
        r = self.api.post("/api/equipo/taller/", {"titulo": "Cambiar boquilla", "dueno": "Maxi"}, format="json")
        self.assertEqual(r.status_code, 201)
        codigo = r.json()["codigo"]
        self.assertEqual(self.api.post(f"/api/equipo/taller/{codigo}/estado/", {"estado": "hecha"}, format="json")
                         .json()["estado"], "hecha")
        nov = self.api.get("/api/equipo/novedades/", {"excluir_autor": "Sistema"}).json()["novedades"]
        self.assertEqual([n["texto"] for n in nov], ["Tarea creada", "Por hacer → Hecha"])
        self.assertTrue(self.api.post(f"/api/equipo/taller/{codigo}/archivar/", {"archivar": True}, format="json")
                        .json()["archivada"])
        self.assertEqual(self.api.get("/api/equipo/tablero/", {"tipo": "taller", "con_hechas": "1"}).json()["tarjetas"], [])
        self.assertEqual(self.api.get("/api/equipo/novedades/", {"excluir_autor": "Dana"}).json()["novedades"], [])

    def test_manual(self):
        self.assertEqual(self.api.post("/api/equipo/manual/", {"lineas": ["Dana no ve plata"], "firma": "Maxi"},
                                       format="json").status_code, 200)
        self.assertIn("- Dana no ve plata (Maxi)", self.api.get("/api/equipo/manual/").json()["contenido"])


class ImportarDeNotionTests(TestCase):
    def test_manual_marcas_y_tareas_sueltas(self):
        import json
        import os
        import tempfile
        from io import StringIO

        from django.core.management import call_command

        def sel(v, t="select"):
            return {"type": t, t: {"name": v} if v else None}

        def tit(v):
            return {"type": "title", "title": [{"plain_text": v}]}

        tareas = [{"id": "a", "properties": {"Tarea": tit("Reparar Ender"), "ID": {"type": "unique_id", "unique_id": {"number": 7}},
                                              "Estado": sel("Por hacer", "status"), "Responsable": sel("Maxi"),
                                              "Pedido": {"type": "relation", "relation": []}}},
                  {"id": "b", "properties": {"Tarea": tit("Hecha vieja"), "Estado": sel("Hecha", "status"),
                                              "Pedido": {"type": "relation", "relation": []}}},
                  {"id": "c", "properties": {"Tarea": tit("Imprimir pedido"), "Estado": sel("Por hacer", "status"),
                                              "Pedido": {"type": "relation", "relation": [{"id": "x"}]}}}]
        marcas = [{"id": "m", "properties": {"Marca": tit("lumy"), "Tono de voz": {"type": "rich_text", "rich_text": [{"plain_text": "cálido"}]}}}]
        manual = {"id": "man", "_contenido": [{"type": "heading_2", "heading_2": {"rich_text": [{"plain_text": "Equipo"}]}},
                                              {"type": "bulleted_list_item", "bulleted_list_item": {"rich_text": [{"plain_text": "Lucas decide"}]}}]}
        with tempfile.TemporaryDirectory() as d:
            json.dump({"estructura": {"id": "42299aa4-dd39-817f-b2c6-000b59ccd3af"}, "paginas": tareas}, open(os.path.join(d, "t.json"), "w"))
            json.dump({"estructura": {"id": "52a7a185-0266-4ed8-9d53-8930f78a144b"}, "paginas": marcas}, open(os.path.join(d, "m.json"), "w"))
            json.dump({"pagina": manual}, open(os.path.join(d, "man.json"), "w"))
            call_command("importar_de_notion", d, stdout=StringIO())
            self.assertFalse(Tarjeta.objects.exists())
            call_command("importar_de_notion", d, "--guardar", stdout=StringIO())
            call_command("importar_de_notion", d, "--guardar", stdout=StringIO())
        t = Tarjeta.objects.get()
        self.assertEqual((t.titulo, t.dueno.nombre, t.estado_taller), ("Reparar Ender", "Maxi", "por_hacer"))
        texto = Pagina.objects.get(slug="manual-roque").contenido
        self.assertIn("## Equipo\n- Lucas decide", texto)
        self.assertIn("- lumy: tono de voz: cálido", texto)
        self.assertEqual(VersionPagina.objects.count(), 1)

    def test_ideas_van_a_la_columna_ideas(self):
        import json
        import os
        import tempfile
        from io import StringIO

        from django.core.management import call_command

        def sel(v, t="select"):
            return {"type": t, t: {"name": v} if v else None}

        def tit(v):
            return {"type": "title", "title": [{"plain_text": v}]}

        sin_pedido = {"type": "relation", "relation": []}
        tareas = [{"id": "i", "properties": {"Tarea": tit("Ideas Mascotas"), "ID": {"type": "unique_id", "unique_id": {"number": 9}},
                                              "Estado": sel("Por hacer", "status"), "Categoría": sel("Ideas"), "Pedido": sin_pedido}}]
        ideas = [{"id": "n1", "properties": {"Idea": tit("Catálogo de diciembre"), "Estado": sel("Nueva", "status"),
                                             "Propuesta por": sel("Dana")}},
                 {"id": "n2", "properties": {"Idea": tit("Descartada"), "Estado": sel("Descartada", "status")}}]
        with tempfile.TemporaryDirectory() as d:
            json.dump({"estructura": {"id": "42299aa4-dd39-817f-b2c6-000b59ccd3af"}, "paginas": tareas}, open(os.path.join(d, "t.json"), "w"))
            json.dump({"estructura": {"id": "97aaa94b-c91f-4979-8e90-fcdd34f10fb7"}, "paginas": ideas}, open(os.path.join(d, "i.json"), "w"))
            call_command("importar_de_notion", d, "--guardar", stdout=StringIO())
            # una tarea ya copiada como «Por hacer» antes del 04/12 se pasa a Ideas al volver a correr
            Tarjeta.objects.filter(titulo="Ideas Mascotas").update(estado_taller="por_hacer")
            call_command("importar_de_notion", d, "--guardar", stdout=StringIO())
        self.assertEqual(sorted(Tarjeta.objects.values_list("titulo", "estado_taller")),
                         [("Catálogo de diciembre", "idea"), ("Ideas Mascotas", "idea")])


@override_settings(ROQUE_CHAT_URL="http://roque.test/chat", ROQUE_CHAT_TOKEN="x")
class OlvideContrasenaTests(TestCase):
    """«Olvidé mi contraseña»: Roque manda un código por Telegram; vence, sirve una vez, tiene tope de intentos."""

    def setUp(self):
        from unittest import mock
        self.u = User.objects.create_user("admin3", password="vieja-clave-123")
        Persona.objects.filter(nombre="Dana").update(usuario=self.u, telegram_id=333)
        self.enviados = []
        p = mock.patch("equipo.contrasena.requests.post",
                       side_effect=lambda url, data, **k: self.enviados.append((url, dict(data))) or mock.Mock(ok=True))
        p.start()
        self.addCleanup(p.stop)

    def _codigo(self):
        import re
        return re.search(r"\b(\d{6})\b", self.enviados[-1][1]["texto"]).group(1)

    def _cambiar(self, codigo, clave="Nueva-Clave-2026", repetida=None):
        r = self.client.post("/entrar/nueva/", {"codigo": codigo})
        if r.status_code != 302:
            return r
        return self.client.post("/entrar/nueva/", {"new_password1": clave, "new_password2": repetida or clave})

    def test_primero_el_codigo_y_despues_la_contrasena(self):
        self.client.post("/entrar/olvide/", {"username": "admin3"})
        r = self.client.get("/entrar/nueva/")
        self.assertContains(r, 'name="codigo"')
        self.assertNotContains(r, 'name="new_password1"')
        # sin código correcto no se puede mandar la contraseña
        self.client.post("/entrar/nueva/", {"new_password1": "Nueva-Clave-2026", "new_password2": "Nueva-Clave-2026"})
        self.u.refresh_from_db()
        self.assertTrue(self.u.check_password("vieja-clave-123"))
        r = self.client.post("/entrar/nueva/", {"codigo": "999999" if self._codigo() != "999999" else "888888"})
        self.assertContains(r, "no es correcto")
        self.assertNotContains(r, 'name="new_password1"')
        r = self.client.post("/entrar/nueva/", {"codigo": self._codigo()}, follow=True)
        self.assertContains(r, 'name="new_password1"')
        self.assertNotContains(r, 'name="codigo"')

    def test_el_login_tiene_el_enlace(self):
        self.assertContains(self.client.get("/entrar/"), "/entrar/olvide/")

    def test_flujo_completo(self):
        r = self.client.post("/entrar/olvide/", {"username": "ADMIN3"})
        self.assertRedirects(r, "/entrar/nueva/")
        url, datos = self.enviados[0]
        self.assertEqual((url, datos["telegram_id"]), ("http://roque.test/chat/avisar/", 333))
        from .models import CodigoContrasena
        self.assertNotIn(self._codigo(), CodigoContrasena.objects.get().codigo)  # se guarda cifrado
        r = self._cambiar(self._codigo(), "Nueva-Clave-2026", "Nueva-Clave-2026")
        self.assertRedirects(r, "/entrar/?cambiada=1", fetch_redirect_response=False)
        self.u.refresh_from_db()
        self.assertTrue(self.u.check_password("Nueva-Clave-2026"))
        self.assertIn("Cambiaste tu contraseña", self.enviados[-1][1]["texto"])
        # el código sirve una sola vez
        self.assertEqual(self.client.get("/entrar/nueva/").status_code, 302)

    def test_codigo_mal_cinco_veces_lo_bloquea_y_vencido_no_sirve(self):
        from django.utils import timezone

        from .models import CodigoContrasena
        self.client.post("/entrar/olvide/", {"username": "admin3"})
        bueno = self._codigo()
        malo = "000000" if bueno != "000000" else "111111"
        for _ in range(5):
            r = self._cambiar(malo, "Nueva-Clave-2026", "Nueva-Clave-2026")
        r = self._cambiar(bueno, "Nueva-Clave-2026", "Nueva-Clave-2026")
        self.assertContains(r, "venció")
        self.client.post("/entrar/olvide/", {"username": "admin3"})
        CodigoContrasena.objects.filter(usado=False).update(creado=timezone.now() - timezone.timedelta(minutes=11))
        r = self._cambiar(self._codigo(), "Nueva-Clave-2026", "Nueva-Clave-2026")
        self.assertContains(r, "venció")
        self.u.refresh_from_db()
        self.assertTrue(self.u.check_password("vieja-clave-123"))

    def test_mismas_reglas_de_contrasena(self):
        self.client.post("/entrar/olvide/", {"username": "admin3"})
        r = self._cambiar(self._codigo(), "123", "123")
        self.assertEqual(r.status_code, 200)
        self.u.refresh_from_db()
        self.assertTrue(self.u.check_password("vieja-clave-123"))

    def test_tope_por_hora_y_no_delata_usuarios(self):
        for _ in range(5):
            self.client.post("/entrar/olvide/", {"username": "admin3"})
        self.assertEqual(len(self.enviados), 3)
        r = self.client.post("/entrar/olvide/", {"username": "no-existe"})
        self.assertRedirects(r, "/entrar/nueva/")  # misma respuesta exista o no
        sin_telegram = User.objects.create_user("miguel", password="x")
        self.assertIsNotNone(sin_telegram)
        self.client.post("/entrar/olvide/", {"username": "miguel"})
        self.assertEqual(len(self.enviados), 3)


    def test_por_mail_y_nombre_y_llega_a_los_dos_lados(self):
        from django.core import mail
        self.u.email = "dana@ejemplo.com"
        self.u.save()
        for escrito in ("Dana", "DANA@ejemplo.com"):
            self.client.post("/entrar/olvide/", {"username": escrito})
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(len(self.enviados), 2)
        codigo = self._codigo()
        self.assertIn(codigo, mail.outbox[-1].body)
        self.assertEqual(mail.outbox[-1].to, ["dana@ejemplo.com"])
        r = self._cambiar(codigo, "Nueva-Clave-2026", "Nueva-Clave-2026")
        self.assertRedirects(r, "/entrar/?cambiada=1", fetch_redirect_response=False)
        self.assertIn("Cambiaste tu contraseña", mail.outbox[-1].subject)

    def test_solo_mail_sin_telegram_y_en_ingles(self):
        from django.core import mail
        from django.utils import translation
        self.addCleanup(translation.activate, "es-ar")
        u = User.objects.create_user("lucas", email="lucas@ejemplo.com", password="x")
        self.client.cookies["django_language"] = "en"
        self.client.post("/entrar/olvide/", {"username": "lucas@ejemplo.com"})
        self.assertEqual(len(self.enviados), 0)
        self.assertEqual(mail.outbox[0].to, [u.email])
        self.assertIn("Your code", mail.outbox[0].body)

    def test_mail_repetido_no_adivina(self):
        from django.core import mail
        User.objects.create_user("a1", email="igual@ejemplo.com")
        User.objects.create_user("a2", email="igual@ejemplo.com")
        r = self.client.post("/entrar/olvide/", {"username": "igual@ejemplo.com"})
        self.assertRedirects(r, "/entrar/nueva/")
        self.assertEqual(len(mail.outbox), 0)


class ConfiguracionYBarraTests(_Base):
    def test_configuracion_por_engranaje_y_no_en_el_menu(self):
        self.client.force_login(self.maxi)
        html = self.client.get("/").content.decode()
        self.assertIn('class="menu-lateral__config" href="/configuracion/"', html)
        self.assertNotIn("<span>Configuración</span><i data-lucide=\"chevron-right\"", html)
        r = self.client.get("/configuracion/")
        self.assertContains(r, "/admin/auth/user/")
        self.assertContains(r, "/admin/auth/group/")
        # la campanita va al lado del buscador y el claro/oscuro arriba a la derecha
        barra = html[html.index('class="barra"'):html.index("<main>")]
        self.assertLess(barra.index('class="buscador"'), barra.index('id="stock-bell"'))
        self.assertLess(barra.index('id="stock-bell"'), barra.index('class="barra__acciones"'))
        self.assertIn('class="boton-tema"', barra[barra.index('class="barra__acciones"'):])

    def test_campana_de_pedidos_y_rollo_de_insumos_separados(self):
        """08/12/2026: la campana muestra los pedidos trabados; el rollo de al lado, el stock bajo de insumos."""
        from django.core.cache import cache

        cache.clear()
        p = self._pedido(sena=False)  # queda con «Falta cobrar la seña»
        bajo = Filament.objects.create(brand="X", material_type="PETG", color="Negro", cost_per_kg=Decimal("1"),
                                       stock_grams=Decimal("0"), min_stock=Decimal("1000"))
        self.client.force_login(self.maxi)
        html = self.client.get("/").content.decode()
        barra = html[html.index('class="barra"'):html.index("<main>")]
        campana = barra[barra.index('id="pedidos-bell"'):barra.index('id="stock-bell"')]
        rollo = barra[barra.index('id="stock-bell"'):]
        self.assertIn(f"#{p.pk} · Panadería Sol", campana)
        self.assertIn("Falta cobrar la seña", campana)
        self.assertNotIn(str(bajo), campana)
        self.assertIn(str(bajo), rollo)
        self.assertIn('class="ico-rollo"', rollo)
        self.assertNotIn("Panadería Sol", rollo)
        # en el inicio, también separados
        main = html[html.index("<main>"):]
        alertas = main[main.index("Alertas de pedidos"):main.index("Stock bajo de insumos")]
        self.assertIn("Panadería Sol", alertas)
        self.assertNotIn(str(bajo), alertas)

    def test_configuracion_solo_staff(self):
        self.client.force_login(self.otro)
        self.assertEqual(self.client.get("/configuracion/").status_code, 404)


class AutoguardadoListadosTests(_Base):
    """Listados con campos editables: el JS guarda cada cambio solo; el servidor le dice qué cambios confirmar."""

    def test_presupuestos_trae_las_confirmaciones_y_el_js(self):
        import json
        self._pedido()
        self.client.force_login(self.maxi)
        html = self.client.get("/admin/budgets/presupuesto/").content.decode()
        self.assertIn("equipo/p3d", html)
        datos = json.loads(html.split('id="autoguardado-confirmar" type="application/json">')[1].split("</script>")[0])
        self.assertEqual(set(datos["status"]), {"APPROVED", "COMPLETED", "CANCELLED"})
        self.assertIn('name="_save"', html)  # el botón sigue en la página (sin JS); el JS lo esconde

    def test_listado_sin_confirmaciones_no_trae_el_bloque(self):
        self.client.force_login(self.maxi)
        html = self.client.get("/admin/inventory/filament/").content.decode()
        self.assertNotIn("autoguardado-confirmar", html)

    def test_guardar_una_fila_como_lo_manda_el_js(self):
        """El JS manda el formulario entero con _save: Django guarda solo la fila que cambió."""
        self.client.force_login(self.maxi)
        otro = Filament.objects.create(brand="H", material_type="PLA", color="Azul", cost_per_kg=Decimal("9000"),
                                       stock_grams=Decimal("500"), min_stock=Decimal("100"))
        r = self.client.get("/admin/inventory/filament/")
        form = r.context["cl"].formset
        datos = {"_save": "Guardar"}
        for k, v in form.management_form.initial.items():
            datos[f"form-{k}"] = v
        for i, f in enumerate(form.forms):
            datos[f"form-{i}-id"] = f.instance.pk
            for nombre in form.forms[0].fields:
                if nombre == "id":
                    continue
                v = f.initial.get(nombre, getattr(f.instance, nombre))
                if isinstance(v, bool):
                    if v:
                        datos[f"form-{i}-{nombre}"] = "on"
                else:
                    datos[f"form-{i}-{nombre}"] = v
            if f.instance.pk == otro.pk:
                datos[f"form-{i}-min_stock"] = "250"
        r = self.client.post("/admin/inventory/filament/", datos, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(r.status_code, 302)
        otro.refresh_from_db()
        self.fil.refresh_from_db()
        self.assertEqual(otro.min_stock, Decimal("250"))
        self.assertEqual(self.fil.cost_per_kg, Decimal("10000"))


class KanbanAjustesTests(_Base):
    """04/12: Kanban desplegable (Tareas / Varios), tableros que se actualizan solos, Producción entrega, limpieza."""

    def test_menu_kanban_con_tareas_y_varios(self):
        self.client.force_login(self.maxi)
        html = self.client.get("/taller/").content.decode()
        self.assertIn('menu-grupo--propio" open', html)  # el desplegable abierto porque estás en Varios
        self.assertIn('href="/kanban/"', html)
        self.assertIn('<a href="/kanban/">Producción', html)  # 05/12/2026: Producción, Tareas e Instrucciones
        self.assertIn('<a href="/taller/" aria-current="page">Tareas', html)
        self.assertNotIn(">Taller y varios<", html)
        self.assertIn("Roque AI", html)
        self.assertNotIn("Roque IA", html)

    def test_varios_se_actualiza_solo(self):
        self.client.force_login(self.maxi)
        t = servicios.crear_taller("Reparar Ender", self.maxi)
        r = self.client.post(f"/taller/{t.codigo}/mover/hecha/", HTTP_HX_REQUEST="true")
        self.assertEqual(r["HX-Trigger"], "tablero-cambio")
        self.assertIn('hx-trigger="tablero-cambio from:body', self.client.get("/taller/").content.decode())
        parcial = self.client.get("/taller/", HTTP_HX_REQUEST="true", HTTP_HX_TARGET="tablero").content.decode()
        self.assertNotIn("<html", parcial)
        self.assertIn('id="lista-sin"', parcial)  # sin área: aparece la columna «Sin área»
        self.assertIn(t.codigo, parcial.split('id="lista-sin"')[1])

    def test_filtro_todos(self):
        self.client.force_login(self.maxi)
        self.assertContains(self.client.get("/kanban/"), '<option value="">Todos</option>')

    def test_produccion_puede_entregar(self):
        self.assertTrue(servicios.puede(self.maxi, "equipo.entregar_pedido"))
        self.assertTrue(servicios.puede(self.dana, "equipo.entregar_pedido"))
        self.assertTrue(servicios.puede(self.dana, "equipo.terminar_post"))
        self.assertTrue(servicios.puede(self.dana, "equipo.ver_plata"))  # desde el 04/12 Dana ve plata

    def test_archivar_pedidos_no_toca_el_pedido_ni_el_stock(self):
        from io import StringIO

        from django.core.management import call_command
        p = self._pedido()
        t = self._tarjeta(p)
        estado, stock = p.status, Filament.objects.get(pk=self.fil.pk).stock_grams
        call_command("archivar_pedidos", "--todos", stdout=StringIO())  # ensayo
        t.refresh_from_db()
        self.assertIsNone(t.archivada_en)
        call_command("archivar_pedidos", "--pedidos", str(p.pk), "--guardar", stdout=StringIO())
        t.refresh_from_db()
        p.refresh_from_db()
        self.assertIsNotNone(t.archivada_en)
        self.assertEqual((p.status, Filament.objects.get(pk=self.fil.pk).stock_grams), (estado, stock))
        self.client.force_login(self.maxi)
        cols = self.client.get("/kanban/").context["columnas"]
        self.assertNotIn(t.codigo, [v.codigo for c in cols for v in c["tarjetas"]])
        servicios.sincronizar_todo()  # el control periódico no la vuelve a mostrar si el pedido no cambió
        t.refresh_from_db()
        self.assertIsNotNone(t.archivada_en)


@override_settings(ROQUE_CHAT_URL="http://roque.test/chat", ROQUE_CHAT_TOKEN="x", EQUIPO_API_TOKEN="tok")
class AprobacionesTests(_Base):
    """Dana (04/12/2026): ve plata; confirma, marca diseño listo y cambia estados, pero con aprobación de Lucas."""

    def setUp(self):
        super().setUp()
        from unittest import mock
        self.a_roque = []
        p = mock.patch("equipo.aprobaciones.requests.post",
                       side_effect=lambda url, **k: self.a_roque.append((url, dict(k.get("data") or {})))
                       or mock.Mock(ok=True, json=lambda: {"operacion_id": 55}))
        p.start()
        self.addCleanup(p.stop)

    def _permisos_admin(self, u, *codenames):
        from django.contrib.auth.models import Permission
        u.user_permissions.add(*Permission.objects.filter(codename__in=codenames))

    def test_dana_ve_plata_y_pide_confirmar(self):
        from .models import Solicitud
        p = self._pedido()
        t = self._tarjeta(p)
        self.assertTrue(servicios.ve_plata(self.dana))
        [a] = servicios.acciones(t, self.dana)
        self.assertTrue(a.aprobacion)
        self.client.force_login(self.dana)
        r = self.client.post(f"/kanban/{t.codigo}/accion/confirmar/", HTTP_HX_REQUEST="true")
        self.assertContains(r, "Esperando aprobación de Lucas")
        p.refresh_from_db()
        self.assertEqual(p.status, "DRAFT")  # no se hizo
        s = Solicitud.objects.get()
        self.assertEqual((s.accion, s.estado, s.pidio_nombre, s.roque_operacion), ("confirmar", "pendiente", "Dana", 55))
        self.assertEqual(self.a_roque[0][0], "http://roque.test/chat/aprobacion/")
        self.assertEqual(servicios.acciones(t, self.dana), [])  # no se pide dos veces

    def test_lucas_aprueba_desde_inicio_y_se_hace(self):
        from .models import Solicitud
        p = self._pedido()
        t = self._tarjeta(p)
        servicios.ejecutar(t, "confirmar", self.dana)
        s = Solicitud.objects.get()
        self.client.force_login(self.lucas)
        self.assertContains(self.client.get("/"), "Para aprobar")
        self.client.force_login(self.dana)
        self.assertEqual(self.client.post(f"/solicitudes/{s.pk}/resolver/", {"aprobar": "1"}).status_code, 403)
        self.client.force_login(self.lucas)
        self.client.post(f"/solicitudes/{s.pk}/resolver/", {"aprobar": "1"}, HTTP_HX_REQUEST="true")
        s.refresh_from_db()
        p.refresh_from_db()
        self.assertEqual(s.estado, "aprobada")
        self.assertEqual(p.status, "APPROVED")
        self.assertEqual(self.a_roque[-1][0], "http://roque.test/chat/aprobacion/cerrar/")  # saca los botones en Telegram

    def test_roque_resuelve_por_api(self):
        from .models import Solicitud
        p = self._pedido()
        t = self._tarjeta(p)
        servicios.ejecutar(t, "confirmar", self.dana)
        s = Solicitud.objects.get()
        url = f"/api/equipo/solicitudes/{s.pk}/resolver/"
        self.assertEqual(self.client.post(url, {"resultado": "rechazada"}).status_code, 403)
        r = self.client.post(url, {"resultado": "rechazada"}, HTTP_X_EQUIPO_TOKEN="tok", HTTP_X_EQUIPO_AUTOR="Lucas")
        self.assertEqual(r.status_code, 200)
        s.refresh_from_db()
        p.refresh_from_db()
        self.assertEqual((s.estado, p.status), ("rechazada", "DRAFT"))

    def test_aprobado_sin_sena_se_hace_y_queda_en_rojo(self):
        from .models import Solicitud
        p = self._pedido(sena=False)
        t = self._tarjeta(p)
        servicios.ejecutar(t, "confirmar", self.dana)
        s = Solicitud.objects.get()
        r = self.client.post(f"/api/equipo/solicitudes/{s.pk}/resolver/", {"resultado": "aprobada"},
                             HTTP_X_EQUIPO_TOKEN="tok", HTTP_X_EQUIPO_AUTOR="Lucas")
        self.assertEqual(r.status_code, 200)
        s.refresh_from_db()
        p.refresh_from_db()
        self.assertEqual((s.estado, p.status), ("aprobada", "APPROVED"))
        self.assertEqual(etapas.calcular(p).traba.texto, "Falta cobrar la seña")

    def test_maxi_en_el_admin_pide_el_ok_de_lucas_para_producir(self):
        from .models import Solicitud
        p = self._pedido()
        self.client.force_login(self.maxi)  # superusuario, pero confirmar es de Lucas
        datos = {"_save": "Guardar", "form-TOTAL_FORMS": "1", "form-INITIAL_FORMS": "1", "form-MIN_NUM_FORMS": "0",
                 "form-MAX_NUM_FORMS": "1000", "form-0-id": str(p.pk), "form-0-status": "APPROVED"}
        self.client.post("/admin/budgets/presupuesto/", datos)
        p.refresh_from_db()
        self.assertEqual(p.status, "DRAFT")
        self.assertEqual(Solicitud.objects.get().parametros["estado"], "APPROVED")
        datos["form-0-status"] = "SENT"  # lo que no es pasar a producción, Maxi lo hace directo
        self.client.post("/admin/budgets/presupuesto/", datos)
        p.refresh_from_db()
        self.assertEqual(p.status, "SENT")

    def test_admin_estado_con_aprobacion(self):
        from budgets.models import Presupuesto

        from .models import Solicitud
        p = self._pedido(sena=False)
        self._permisos_admin(self.dana, "view_presupuesto", "change_presupuesto")
        self.client.force_login(self.dana)
        acciones = self.client.get("/admin/budgets/presupuesto/").context["cl"].model_admin.get_actions(
            self.client.get("/admin/budgets/presupuesto/").wsgi_request)
        self.assertNotIn("approve_presupuestos", acciones)
        cl = self.client.get("/admin/budgets/presupuesto/").context["cl"]
        datos = {"_save": "Guardar", "form-TOTAL_FORMS": "1", "form-INITIAL_FORMS": "1", "form-MIN_NUM_FORMS": "0",
                 "form-MAX_NUM_FORMS": "1000", "form-0-id": str(p.pk), "form-0-status": "SENT"}
        self.assertEqual(len(cl.formset.forms), 1)
        self.client.post("/admin/budgets/presupuesto/", datos)
        p.refresh_from_db()
        self.assertEqual(p.status, "DRAFT")
        s = Solicitud.objects.get()
        self.assertEqual((s.accion, s.parametros["estado"]), ("estado", "SENT"))
        from . import aprobaciones
        aprobaciones.resolver(s, True, "Lucas")
        p.refresh_from_db()
        self.assertEqual(p.status, Presupuesto.Status.SENT)

    def test_plata_solo_ver_para_dana(self):
        self._permisos_admin(self.dana, "view_movimientocaja", "add_movimientocaja", "change_movimientocaja")
        self.client.force_login(self.dana)
        self.assertEqual(self.client.get("/admin/caja/movimientocaja/").status_code, 200)
        self.assertEqual(self.client.get("/admin/caja/movimientocaja/add/").status_code, 403)
        self.client.force_login(self.maxi)
        self.assertEqual(self.client.get("/admin/caja/movimientocaja/add/").status_code, 200)

    def test_instrucciones(self):
        self.client.force_login(self.dana)
        r = self.client.get("/kanban/instrucciones/")
        self.assertContains(r, "Para avanzar:")
        self.assertContains(r, 'href="/kanban/instrucciones/"')


class VariosPorAreaTests(_Base):
    """04/12/2026: Varios tiene una columna por área; el estado es etiqueta y filtro."""

    def test_columnas_por_area_y_sin_area_solo_si_hace_falta(self):
        self.client.force_login(self.maxi)
        servicios.crear_taller("Catálogo", self.maxi, area="marketing")
        cols = [c["clave"] for c in self.client.get("/taller/").context["columnas"]]
        self.assertEqual(cols, ["diseno", "marketing", "administracion", "it", "mantenimiento"])
        servicios.crear_taller("Suelta", self.maxi)
        cols = [c["clave"] for c in self.client.get("/taller/").context["columnas"]]
        self.assertEqual(cols[0], "")

    def test_arrastrar_cambia_el_area_y_queda_en_el_historial(self):
        self.client.force_login(self.dana)
        t = servicios.crear_taller("Reparar Ender", self.maxi, area="diseno")
        r = self.client.post(f"/taller/{t.codigo}/area/mantenimiento/", HTTP_HX_REQUEST="true")
        self.assertEqual(r["HX-Trigger"], "tablero-cambio")
        t.refresh_from_db()
        self.assertEqual(t.area, "mantenimiento")
        self.assertTrue(t.eventos.filter(texto__contains="Diseño → Mantenimiento").exists())
        self.assertEqual(self.client.post(f"/taller/{t.codigo}/area/cualquiera/").status_code, 400)

    def test_filtros_estado_y_mias(self):
        self.client.force_login(self.maxi)
        servicios.crear_taller("De Maxi", self.maxi, area="it", dueno=Persona.objects.get(nombre="Maxi"))
        servicios.crear_taller("De nadie", self.maxi, area="it", estado="idea")
        titulos = lambda q: [v.titulo for c in self.client.get("/taller/" + q).context["columnas"] for v in c["tarjetas"]]  # noqa: E731
        self.assertEqual(sorted(titulos("")), ["De Maxi", "De nadie"])
        self.assertEqual(titulos("?mias=1"), ["De Maxi"])
        self.assertEqual(titulos("?estado=idea"), ["De nadie"])

    @override_settings(EQUIPO_API_TOKEN="tok")
    def test_api_area(self):
        r = self.client.post("/api/equipo/taller/", {"titulo": "Mantenimiento Bambu", "area": "mantenimiento"},
                             HTTP_X_EQUIPO_TOKEN="tok")
        self.assertEqual((r.status_code, r.json()["area"], r.json()["area_nombre"]), (201, "mantenimiento", "Mantenimiento"))
        r = self.client.post(f"/api/equipo/taller/{r.json()['codigo']}/area/", {"area": "it"}, HTTP_X_EQUIPO_TOKEN="tok")
        self.assertEqual(r.json()["area"], "it")


class MenuNuevoTests(_Base):
    def test_orden_de_secciones_y_roque_ai(self):
        self.client.force_login(self.maxi)
        ctx = self.client.get("/").context
        self.assertEqual([s["nombre"] for s in ctx["menu_secciones"]],
                         ["Métricas", "Caja", "Ventas y Presupuestos", "eCommerce", "Gastos", "Producción",
                          "Inventario y Compras", "Otros"])
        self.assertEqual([h["nombre"] for h in ctx["menu"][2]["hijos"]], ["Chat", "Calendario", "Registros", "Presupuestos", "Manual"])
        metricas = [m["nombre"] for m in ctx["menu_secciones"][0]["items"]]
        self.assertEqual(metricas, ["General", "Ventas", "eCommerce", "Costos", "Gastos", "Caja", "Socios"])


class ConfirmadoTests(_Base):
    """05/12/2026: a «Para imprimir» recién con presupuesto + OK de Lucas + diseño listo + costeo; si falta algo,
    «Confirmado» (ex Diseño) dice qué falta. Dirección nunca queda «con aprobación»."""

    def test_sin_costeo_queda_en_confirmado(self):
        sin_ficha = make_producto(name="Biblioteca", sale_price=Decimal("1000"))  # sin piezas: sin costeo
        p = self._pedido(producto=sin_ficha)
        servicios.ejecutar(self._tarjeta(p), "confirmar", self.lucas)
        p.refresh_from_db()
        est = etapas.calcular(p)
        self.assertEqual((est.etapa, est.nombre), ("diseno", "Confirmado"))
        self.assertIn("Falta el costeo", est.traba.texto)
        claves = [a.clave for a in servicios.acciones(self._tarjeta(p), self.lucas)]
        self.assertEqual(claves, ["costeo"])  # no ofrece «diseño listo» si el diseño ya está

    def test_con_todo_pasa_a_imprimir(self):
        p = self._pedido()
        servicios.ejecutar(self._tarjeta(p), "confirmar", self.lucas)
        self.assertEqual(self._etapa(p), "imprimir")

    def test_direccion_nunca_con_aprobacion(self):
        from django.contrib.auth.models import Permission

        from . import aprobaciones
        self.lucas.user_permissions.add(Permission.objects.get(codename="pedir_aprobacion"))
        lucas = User.objects.get(pk=self.lucas.pk)
        self.assertFalse(aprobaciones.con_aprobacion(lucas))
        self.assertTrue(aprobaciones.puede_aprobar(lucas))

    def test_aviso_diseno_listo_sin_presupuesto(self):
        make_producto(name="Biblioteca nueva", sale_price=Decimal("1000"))
        self.client.force_login(self.lucas)
        self.assertContains(self.client.get("/"), "Diseño listo sin presupuesto")


@override_settings(ROQUE_CHAT_URL="http://roque.test/chat", ROQUE_CHAT_TOKEN="x")
class CalendarioTests(_Base):
    """05/12/2026: Roque AI → Calendario. La agenda la trae Roque (Google); se suman las tarjetas propias con fecha."""

    def setUp(self):
        super().setUp()
        Persona.objects.filter(nombre="Maxi").update(telegram_id=222)
        self.client.force_login(self.maxi)

    def test_pagina_y_menu(self):
        r = self.client.get("/roque/calendario/")
        self.assertContains(r, 'hx-get="/roque/calendario/datos/"')
        self.assertContains(r, '<a href="/roque/calendario/" aria-current="page">Calendario</a>')

    def test_agenda_de_google_y_tarjetas_propias(self):
        from datetime import timedelta
        from unittest import mock

        from django.utils import timezone
        hoy = timezone.localdate()
        servicios.crear_taller("Reparar Ender", self.maxi, dueno=Persona.objects.get(nombre="Maxi"),
                               fecha=hoy + timedelta(days=1))
        servicios.crear_taller("De otro", self.maxi, dueno=Persona.objects.get(nombre="Dana"), fecha=hoy)
        eventos = {"conectado": True, "eventos": [
            {"id": "e1", "titulo": "Dentista", "inicio": f"{hoy.isoformat()}T10:30:00-03:00", "recordatorio": False},
            {"id": "e2", "titulo": "Pagar monotributo", "inicio": hoy.isoformat(), "recordatorio": True}]}
        with mock.patch("equipo.roque_chat._llamar", return_value=eventos) as llamar:
            r = self.client.get("/roque/calendario/datos/")
        self.assertEqual(llamar.call_args.kwargs["params"]["telegram_id"], 222)
        html = r.content.decode()
        self.assertIn("Dentista", html)
        self.assertIn("10:30", html)
        self.assertIn('data-tipo="recordatorio"', html)
        self.assertIn("Reparar Ender", html)   # su tarjeta con fecha
        self.assertNotIn("De otro", html)      # la de otra persona no

    def test_acordame_y_sin_google(self):
        from unittest import mock
        with mock.patch("equipo.roque_chat._llamar", return_value={"ok": True, "conectado": True}) as llamar:
            r = self.client.post("/roque/calendario/nuevo/", {"titulo": "Pagar", "fecha": "2026-12-07", "hora": "09:00",
                                                              "aviso_min": "10"})
        self.assertEqual(r["HX-Trigger"], "calendario-cambio")
        self.assertEqual(llamar.call_args.kwargs["data"]["aviso_min"], "10")
        with mock.patch("equipo.roque_chat._llamar", return_value={"conectado": False, "eventos": []}):
            self.assertContains(self.client.get("/roque/calendario/datos/"), "/google")


@override_settings(ROQUE_CHAT_URL="http://roque.test/chat", ROQUE_CHAT_TOKEN="x")
class RecordatoriosTarjetaTests(_Base):
    """08/12/2026: recordatorio desde la ficha de una tarjeta → Google Calendar de quien lo crea (vía Roque)."""

    def setUp(self):
        super().setUp()
        Persona.objects.filter(nombre="Maxi").update(telegram_id=222)
        self.client.force_login(self.maxi)
        self.t = servicios.crear_taller("Reparar Ender", self.maxi, dueno=Persona.objects.get(nombre="Maxi"))

    def test_la_ficha_tiene_la_seccion(self):
        self.assertContains(self.client.get(f"/kanban/{self.t.codigo}/"), f'hx-get="/kanban/{self.t.codigo}/recordatorios/"')

    def test_lista_solo_los_mios_de_esta_tarjeta(self):
        from unittest import mock
        datos = {"conectado": True, "recordatorios": [
            {"evento_id": "e1", "titulo": "x", "cuando": "2026-12-09T13:00:00+00:00", "todo_el_dia": False,
             "aviso_min": 0, "observacion": "Llamar por la seña", "avisado": False, "hecho": False}]}
        with mock.patch("equipo.roque_chat._llamar", return_value=datos) as llamar:
            r = self.client.get(f"/kanban/{self.t.codigo}/recordatorios/")
        self.assertEqual(llamar.call_args.kwargs["params"], {"telegram_id": 222, "tarjeta": self.t.codigo})
        self.assertContains(r, "Llamar por la seña")
        self.assertContains(r, "10:00")   # 13 UTC = 10 en Buenos Aires
        self.assertContains(r, 'name="evento_id" value="e1"')

    def test_anotar_manda_titulo_observacion_y_link(self):
        from unittest import mock
        with mock.patch("equipo.roque_chat._llamar", return_value={"ok": True, "conectado": True}) as llamar:
            r = self.client.post(f"/kanban/{self.t.codigo}/recordatorios/nuevo/",
                                 {"fecha": "2026-12-09", "hora": "10:00", "aviso_min": "15", "observacion": "Ver repuesto"})
        self.assertEqual(r["HX-Trigger"], "recordatorios-cambio")
        d = llamar.call_args.kwargs["data"]
        self.assertEqual((d["telegram_id"], d["tarjeta"], d["observacion"], d["aviso_min"]),
                         (222, self.t.codigo, "Ver repuesto", "15"))
        self.assertTrue(d["titulo"].startswith(f"{self.t.codigo} · Reparar Ender"))
        self.assertTrue(d["link"].endswith(f"/kanban/{self.t.codigo}/"))

    def test_sin_google_o_sin_telegram(self):
        from unittest import mock
        with mock.patch("equipo.roque_chat._llamar", return_value={"conectado": False}):
            self.assertContains(self.client.get(f"/kanban/{self.t.codigo}/recordatorios/"), "/google")
        Persona.objects.filter(nombre="Maxi").update(telegram_id=None)
        with mock.patch("equipo.roque_chat._llamar") as llamar:
            self.assertContains(self.client.get(f"/kanban/{self.t.codigo}/recordatorios/"), "Telegram")
            self.client.post(f"/kanban/{self.t.codigo}/recordatorios/nuevo/", {"fecha": "2026-12-09"})
        llamar.assert_not_called()
class ImpresorasYOficinaTests(_Base):
    """07/12/2026: «Arrancó»/«Terminó» desde Impresoras y la oficina para la tele."""

    def _confirmado(self):
        p = self._pedido()
        p.approve()
        servicios.sincronizar(p)
        return p

    def test_arranco_pasa_el_pedido_a_imprimiendo(self):
        p = self._confirmado()
        self.assertEqual(self._etapa(p), "imprimir")
        job = p.jobs.get()
        self.client.force_login(self.maxi)
        r = self.client.post(f"/impresoras/{job.pk}/arranco/")
        self.assertEqual(r.status_code, 302)
        job.refresh_from_db()
        self.assertEqual(job.status, ProductionJob.Status.PRINTING)
        self.assertIsNotNone(job.started_at)
        self.assertEqual(self._etapa(p), "imprimiendo")
        self.client.post(f"/impresoras/{job.pk}/termino/")
        job.refresh_from_db()
        self.assertEqual(job.status, ProductionJob.Status.DONE)
        self.assertEqual(self._etapa(p), "post")

    def test_sin_permiso_no_arranca(self):
        job = self._confirmado().jobs.get()
        self.client.force_login(self.otro)
        self.assertEqual(self.client.post(f"/impresoras/{job.pk}/arranco/").status_code, 404)
        job.refresh_from_db()
        self.assertEqual(job.status, ProductionJob.Status.PENDING)

    def test_pantalla_impresoras(self):
        self._confirmado()
        self.client.force_login(self.maxi)
        r = self.client.get("/impresoras/")
        self.assertContains(r, "Arrancó")
        self.assertContains(r, "Bambu")

    def test_oficina_pide_sesion_o_token(self):
        self.assertEqual(self.client.get("/oficina/datos.json").status_code, 403)
        self.assertEqual(self.client.get("/oficina/").status_code, 302)
        with override_settings(OFICINA_TOKEN="tele"):
            self.assertEqual(self.client.get("/oficina/datos.json?k=otra").status_code, 403)
            self.assertEqual(self.client.get("/oficina/datos.json?k=tele").status_code, 200)
            self.assertEqual(self.client.get("/oficina/?k=tele").status_code, 200)

    def test_oficina_datos_sin_montos(self):
        from django.core.cache import cache
        cache.delete("oficina_p3d")
        p = self._confirmado()
        self.client.force_login(self.otro)
        d = self.client.get("/oficina/datos.json").json()
        pedido = next(x for x in d["pedidos"] if x["codigo"] == self._tarjeta(p).codigo)
        self.assertEqual(pedido["etapa"], "imprimir")
        self.assertEqual(set(pedido), {"codigo", "etapa", "titulo", "cliente", "traba", "espera", "vencido", "fecha",
                                       "dueno", "productos"})
        self.assertEqual(d["maquinas"][0]["cola"], 1)
        self.assertEqual(len(d["maquinas"][0]["lista"]), 1)
        self.assertEqual([f["nombre"] for f in d["filamentos"]], ["PLA Rojo"])
        self.assertNotIn(str(int(p.total)), str(d))

    def test_cola_y_tablero_sin_botones_de_imprimir(self):
        """08/12/2026: los trabajos se marcan solo en Impresoras; Cola y Tablero quedan para mirar y planificar."""
        self._confirmado()
        jefe = User.objects.create_superuser("jefe-cola", "j@x.com", "x")
        self.client.force_login(jefe)
        for url in ("/admin/production/colaproduccion/", "/admin/production/tablero/"):
            html = self.client.get(url).content.decode()
            self.assertIn('href="/impresoras/"', html, url)
            self.assertNotIn("/empezar/", html, url)
            self.assertNotIn("/marcar-impreso/", html, url)

    def test_oficina_personajes_y_tareas(self):
        """08/12/2026: cada persona va al puesto donde tiene más tarjetas; las tareas de Taller se listan por área."""
        from django.core.cache import cache
        cache.delete("oficina_p3d")
        maxi = Persona.objects.get(nombre="Maxi")
        servicios.crear_taller("Cambiar boquilla", self.otro, dueno=maxi)
        self.client.force_login(self.otro)
        d = self.client.get("/oficina/datos.json").json()
        personas = {x["nombre"]: x for x in d["personas"]}
        self.assertEqual((personas["Maxi"]["puesto"], personas["Maxi"]["tareas"]), ("taller", 1))
        self.assertTrue(all(x["puesto"] == "mate" for n, x in personas.items() if n != "Maxi" and not x["pedidos"]))
        tareas = [t for a in d["taller"] for t in a["tareas"]]
        self.assertIn(("Cambiar boquilla", "Maxi"), [(t["titulo"], t["dueno"]) for t in tareas])


class PedidoHechoTests(_Base):
    """09/12/2026: «Hecho» en Impresoras para cualquier pedido, esté o no en la cola."""

    def _fil(self):
        self.fil.refresh_from_db()
        return self.fil.stock_grams

    def test_con_cola_queda_impreso_y_listo(self):
        p = self._pedido()
        p.approve()
        antes = self._fil()
        self.client.force_login(self.maxi)
        r = self.client.post(f"/impresoras/pedido/{p.pk}/hecho/")
        self.assertEqual(r.status_code, 302)
        p.refresh_from_db()
        self.assertEqual(p.status, Presupuesto.Status.READY)
        self.assertTrue(all(j.status == ProductionJob.Status.DONE for j in p.jobs.all()))
        self.assertEqual(self._etapa(p), "listo")
        self.assertEqual(self._fil(), antes)  # el filamento ya se descontó al aprobar, no dos veces

    def test_aprobado_sin_cola_descuenta_filamento(self):
        p = self._pedido()
        Presupuesto.objects.filter(pk=p.pk).update(status=Presupuesto.Status.APPROVED)  # caso #146 / #178
        antes = self._fil()
        self.client.force_login(self.maxi)
        self.assertContains(self.client.get("/impresoras/"), f"/impresoras/pedido/{p.pk}/hecho/")
        self.client.post(f"/impresoras/pedido/{p.pk}/hecho/")
        p.refresh_from_db()
        self.assertEqual(p.status, Presupuesto.Status.READY)
        self.assertTrue(p.jobs.exists())  # la cola no se usa oficialmente: se arma y queda impresa al toque
        self.assertTrue(all(j.status == ProductionJob.Status.DONE for j in p.jobs.all()))
        self.assertLess(self._fil(), antes)
        self.assertEqual(self._etapa(p), "listo")
        self.assertTrue(Evento.objects.filter(tarjeta__presupuesto=p, autor="Maxi").exists())

    def test_borrador_solo_lo_marca_quien_confirma(self):
        p = self._pedido()
        self.client.force_login(self.maxi)
        self.assertNotContains(self.client.get("/impresoras/"), f"/impresoras/pedido/{p.pk}/hecho/")
        self.assertEqual(self.client.post(f"/impresoras/pedido/{p.pk}/hecho/").status_code, 404)
        antes = self._fil()
        self.client.force_login(self.lucas)
        self.assertContains(self.client.get("/impresoras/"), f"/impresoras/pedido/{p.pk}/hecho/")
        self.client.post(f"/impresoras/pedido/{p.pk}/hecho/")
        p.refresh_from_db()
        self.assertEqual(p.status, Presupuesto.Status.READY)
        self.assertIsNotNone(p.approved_at)
        self.assertTrue(all(j.status == ProductionJob.Status.DONE for j in p.jobs.all()))
        self.assertLess(self._fil(), antes)

    def test_sin_ficha_de_costeo_se_da_por_hecho_igual(self):
        sin_ficha = make_producto(name="Llavero sin ficha", sale_price=Decimal("500"))
        p = self._pedido(producto=sin_ficha)
        Presupuesto.objects.filter(pk=p.pk).update(status=Presupuesto.Status.APPROVED)
        antes = self._fil()
        self.client.force_login(self.maxi)
        r = self.client.post(f"/impresoras/pedido/{p.pk}/hecho/", follow=True)
        self.assertContains(r, "Llavero sin ficha")
        p.refresh_from_db()
        self.assertEqual(p.status, Presupuesto.Status.READY)
        self.assertFalse(p.jobs.exists())
        self.assertEqual(self._fil(), antes)

    def test_sin_permiso_no_marca(self):
        p = self._pedido()
        p.approve()
        self.client.force_login(self.otro)
        self.assertEqual(self.client.post(f"/impresoras/pedido/{p.pk}/hecho/").status_code, 404)
        p.refresh_from_db()
        self.assertEqual(p.status, Presupuesto.Status.APPROVED)


class ComprasTiendaEnCampanaTests(_Base):
    """09/12/2026: las compras de la tienda online sin revisar aparecen en la campana y en el inicio."""

    def test_compra_pendiente_en_campana_e_inicio(self):
        from django.core.cache import cache

        from budgets.models import PedidoOnline
        cache.delete("campana_pedidos")
        c = PedidoOnline.objects.create(external_reference="abc123", brand_slug="lumy", brand_name="Lumy",
                                        items=[{"product_name": "Cebra", "quantity": 2, "unit_price": 2000}],
                                        total_amount=Decimal("4000"))
        self.client.force_login(self.maxi)
        html = self.client.get("/").content.decode()
        self.assertIn(f"/admin/budgets/pedidoonline/{c.pk}/change/", html)
        self.assertIn("2 Cebra", html)
        self.assertNotIn("4000", html)  # sin montos
        PedidoOnline.objects.filter(pk=c.pk).update(estado=PedidoOnline.Estado.CONFIRMADO)
        cache.delete("campana_pedidos")
        self.assertNotIn(f"/admin/budgets/pedidoonline/{c.pk}/change/", self.client.get("/").content.decode())

    def test_sin_permiso_no_ve_compras(self):
        from django.core.cache import cache

        from budgets.models import PedidoOnline
        cache.delete("campana_pedidos")
        c = PedidoOnline.objects.create(external_reference="x9", brand_slug="lumy", items=[], total_amount=Decimal("1"))
        self.client.force_login(self.dana)
        self.assertNotIn(f"/pedidoonline/{c.pk}/", self.client.get("/").content.decode())


class MiPerfilTests(_Base):
    """08/12/2026: tocar tu nombre abre «Mi perfil» (antes te deslogueaba); Salir queda como ícono aparte."""

    def test_el_nombre_lleva_al_perfil_y_no_desloguea(self):
        self.client.force_login(self.dana)
        html = self.client.get("/").content.decode()
        pie = html[html.index('class="menu-lateral__yo"'):]
        self.assertIn('href="/perfil/"', pie[:pie.index("</a>")])
        self.assertIn('class="menu-lateral__salir"', pie)
        r = self.client.get("/perfil/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'value="admin3"')

    def test_cambia_sus_datos(self):
        self.client.force_login(self.dana)
        r = self.client.post("/perfil/", {"que": "datos", "username": "dana", "first_name": "Dana",
                                          "last_name": "P", "email": "dana@ejemplo.com"})
        self.assertRedirects(r, "/perfil/?ok=datos", fetch_redirect_response=False)
        self.dana.refresh_from_db()
        self.assertEqual((self.dana.username, self.dana.email), ("dana", "dana@ejemplo.com"))

    def test_no_repite_mail_ni_usuario(self):
        self.maxi.email = "maxi@ejemplo.com"
        self.maxi.save()
        self.client.force_login(self.dana)
        r = self.client.post("/perfil/", {"que": "datos", "username": "admin", "email": "MAXI@ejemplo.com"})
        self.assertEqual(r.status_code, 200)
        self.dana.refresh_from_db()
        self.assertEqual(self.dana.username, "admin3")
        self.assertContains(r, "otra persona del equipo")

    def test_cambia_la_contrasena_y_sigue_logueado(self):
        self.client.force_login(self.dana)
        mal = self.client.post("/perfil/", {"que": "contrasena", "old_password": "nada",
                                            "new_password1": "Filamento-2026", "new_password2": "Filamento-2026"})
        self.assertEqual(mal.status_code, 200)
        r = self.client.post("/perfil/", {"que": "contrasena", "old_password": "x",
                                          "new_password1": "Filamento-2026", "new_password2": "Filamento-2026"})
        self.assertRedirects(r, "/perfil/?ok=contrasena", fetch_redirect_response=False)
        self.dana.refresh_from_db()
        self.assertTrue(self.dana.check_password("Filamento-2026"))
        self.assertEqual(self.client.get("/perfil/").status_code, 200)  # no lo sacó

    def test_sin_sesion_va_a_entrar(self):
        r = self.client.get("/perfil/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/entrar/", r["Location"])


class EntrarDesdeCelularTests(TestCase):
    """16/12/2026: el celular pone la primera letra del usuario en mayúscula; igual tiene que entrar."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        get_user_model().objects.create_user("maxi", password="clave-de-prueba-123")

    def test_usuario_con_mayuscula_y_espacio_entra(self):
        r = self.client.post("/entrar/", {"username": " Maxi ", "password": "clave-de-prueba-123"})
        self.assertEqual(r.status_code, 302)

    def test_contrasena_mal_sigue_sin_entrar(self):
        r = self.client.post("/entrar/", {"username": "Maxi", "password": "otra"})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_el_campo_no_pone_mayusculas(self):
        self.assertContains(self.client.get("/entrar/"), 'autocapitalize="none"')

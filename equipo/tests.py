import json
import os
import tempfile
from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from .management.commands.importar_notion import a_markdown
from .models import Actividad, Idea, Marca, Pagina, Persona, Tarea, VersionPagina

TOKEN = "token-de-prueba"


@override_settings(EQUIPO_API_TOKEN=TOKEN)
class ApiEquipoTests(TestCase):
    def setUp(self):
        self.c = APIClient()
        self.c.credentials(HTTP_X_EQUIPO_TOKEN=TOKEN, HTTP_X_EQUIPO_AUTOR="Roque")

    def test_sin_token_o_token_malo_es_403(self):
        self.assertEqual(APIClient().get("/api/equipo/tareas/").status_code, 403)
        c = APIClient()
        c.credentials(HTTP_X_EQUIPO_TOKEN="otro")
        self.assertEqual(c.get("/api/equipo/tareas/").status_code, 403)

    @override_settings(EQUIPO_API_TOKEN="")
    def test_sin_token_configurado_falla_cerrado(self):
        self.assertEqual(self.c.get("/api/equipo/tareas/").status_code, 403)

    def test_crear_tarea_numera_y_registra_quien(self):
        Tarea.objects.create(titulo="vieja", numero=235)
        r = self.c.post("/api/equipo/tareas/", {"titulo": "Imprimir llaveros", "responsable": "Maxi",
                                                "categoria": "Producción", "prioridad": "Alta"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["numero"], 236)
        self.assertEqual(r.json()["responsable"], "Maxi")
        t = Tarea.objects.get(numero=236)
        self.assertEqual(t.creado_por, "Roque")
        self.assertTrue(Actividad.objects.filter(modelo="Tarea", objeto_id=t.pk, accion="alta", autor="Roque").exists())

    def test_opcion_invalida_se_rechaza(self):
        r = self.c.post("/api/equipo/tareas/", {"titulo": "x", "estado": "Bloqueada"}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_cambio_queda_en_actividad_con_antes_y_despues(self):
        t = Tarea.objects.create(titulo="Entregar", responsable=Persona.objects.get(nombre="Lucas"))
        self.c.credentials(HTTP_X_EQUIPO_TOKEN=TOKEN, HTTP_X_EQUIPO_AUTOR="Dana")
        r = self.c.patch(f"/api/equipo/tareas/{t.pk}/", {"estado": "Hecha"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        a = Actividad.objects.filter(objeto_id=t.pk, accion="cambio").get()
        self.assertEqual(a.autor, "Dana")
        self.assertEqual(a.cambios["estado"], ["Por hacer", "Hecha"])
        t.refresh_from_db()
        self.assertIsNotNone(t.terminada_en)

    def test_borrar_va_a_la_papelera_y_se_restaura(self):
        t = Tarea.objects.create(titulo="x")
        self.assertEqual(self.c.delete(f"/api/equipo/tareas/{t.pk}/").status_code, 204)
        self.assertTrue(Tarea.todos.filter(pk=t.pk).exists())
        self.assertEqual(self.c.get("/api/equipo/tareas/").json()["count"], 0)
        self.assertEqual(self.c.get("/api/equipo/tareas/?papelera=1").json()["count"], 1)
        self.assertEqual(self.c.post(f"/api/equipo/tareas/{t.pk}/restaurar/").status_code, 200)
        self.assertEqual(self.c.get("/api/equipo/tareas/").json()["count"], 1)
        acciones = list(Actividad.objects.filter(objeto_id=t.pk).values_list("accion", flat=True))
        self.assertIn("papelera", acciones)
        self.assertIn("restaurado", acciones)

    def test_filtros_abiertas_y_responsable(self):
        maxi = Persona.objects.get(nombre="Maxi")
        Tarea.objects.create(titulo="a", responsable=maxi)
        Tarea.objects.create(titulo="b", responsable=maxi, estado="Hecha")
        Tarea.objects.create(titulo="c", estado="Cancelada")
        Tarea.objects.create(titulo="d")
        self.assertEqual(self.c.get("/api/equipo/tareas/?abiertas=1").json()["count"], 2)
        self.assertEqual(self.c.get("/api/equipo/tareas/?responsable=maxi").json()["count"], 2)
        self.assertEqual(self.c.get("/api/equipo/tareas/?responsable=maxi&abiertas=1").json()["count"], 1)

    def test_marca_por_codigo(self):
        r = self.c.post("/api/equipo/ideas/", {"titulo": "Aro con luz", "marca": "minislam", "impacto": 4,
                                               "esfuerzo": 2}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["puntaje"], 2.0)
        self.assertEqual(Idea.objects.get().marca.slug, "minislam")
        self.assertEqual(self.c.get("/api/equipo/ideas/?marca=lumy").json()["count"], 0)

    def test_hecha_con_horas(self):
        t = Tarea.objects.create(titulo="x")
        r = self.c.post(f"/api/equipo/tareas/{t.pk}/hecha/", {"horas_reales": "1.5"}, format="json")
        self.assertEqual(r.json()["estado"], "Hecha")
        self.assertEqual(r.json()["horas_reales"], "1.50")

    def test_actividad_desde(self):
        t = Tarea.objects.create(titulo="x")
        corte = Actividad.objects.latest("cuando").cuando.isoformat()
        t._autor = "Lucas"
        t.titulo = "y"
        t.save()
        r = self.c.get("/api/equipo/actividad/", {"desde": corte})
        filas = r.json()["actividad"]
        self.assertEqual([f["accion"] for f in filas], ["cambio"])
        self.assertEqual(self.c.get("/api/equipo/actividad/", {"desde": corte, "excluir_autor": "Lucas"})
                         .json()["actividad"], [])

    def test_manual_leer_y_anotar(self):
        self.assertEqual(self.c.get("/api/equipo/manual/").status_code, 404)
        Pagina.objects.create(slug="manual-roque", titulo="Manual", contenido="## Equipo\n- Lucas decide")
        self.assertIn("Lucas decide", self.c.get("/api/equipo/manual/").json()["contenido"])
        r = self.c.post("/api/equipo/manual/", {"lineas": ["Dana no ve plata"], "firma": "Maxi"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(Pagina.objects.get().contenido.endswith("- Dana no ve plata (Maxi)"))
        self.assertEqual(VersionPagina.objects.count(), 1)


class MarkdownTests(TestCase):
    def test_bloques_a_markdown(self):
        def b(tipo, t, **extra):
            return {"id": t, "type": tipo, tipo: {"rich_text": [{"plain_text": t, "annotations": {}}], **extra}}
        md = a_markdown([b("heading_2", "Plan"), b("to_do", "Paso 1", checked=True), b("to_do", "Paso 2"),
                         {**b("bulleted_list_item", "Uno"), "_hijos": [b("bulleted_list_item", "Uno.a")]},
                         {"id": "img1", "type": "image", "image": {"type": "file"}}],
                        imagenes={"img1": "foto.png"})
        self.assertEqual(md, "## Plan\n- [x] Paso 1\n- [ ] Paso 2\n- Uno\n  - Uno.a\n![imagen](archivo:foto.png)")


class ImportarNotionTests(TestCase):
    def _export(self, carpeta):
        def prop_t(t):
            return {"type": "title", "title": [{"plain_text": t}]}

        def sel(v, tipo="select"):
            return {"type": tipo, tipo: {"name": v} if v else None}

        tarea = {"id": "t1", "created_time": "2026-11-20T12:00:00.000Z", "last_edited_time": "2026-11-21T12:00:00.000Z",
                 "properties": {"Tarea": prop_t("Diseñar logo"), "ID": {"type": "unique_id", "unique_id": {"number": 40}},
                                "Estado": sel("Hecha", "status"), "Responsable": sel("Dana"),
                                "Categoría": sel("Diseño"), "Fecha": {"type": "date", "date": {"start": "2026-11-30"}},
                                "Pedido": {"type": "relation", "relation": [{"id": "p1"}]},
                                "Responsable (1)": sel("Lucas")},
                 "_contenido": []}
        pedido = {"id": "p1", "properties": {"Pedido": prop_t("20 llaveros · Ana"), "N°": {"type": "unique_id", "unique_id": {"number": 7}},
                                             "Estado": sel("Recibido", "status"), "Marca": sel("Dana"),
                                             "Terminación": {"type": "multi_select", "multi_select": [{"name": "Pintado"}]}},
                  "_contenido": [{"id": "x", "type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "Hola", "annotations": {}}]}}]}
        for ds, nombre, paginas in (("42299aa4-dd39-817f-b2c6-000b59ccd3af", "Tareas", [tarea]),
                                    ("42299aa4-dd39-8158-9b23-000bcbd58cb2", "Pedidos", [pedido])):
            json.dump({"estructura": {"id": ds}, "paginas": paginas}, open(os.path.join(carpeta, f"{nombre}.json"), "w"))
        json.dump({"pagina": {"id": "m1", "properties": {"title": {"title": [{"plain_text": "Manual de Roque"}]}},
                              "_contenido": [{"id": "y", "type": "bulleted_list_item",
                                              "bulleted_list_item": {"rich_text": [{"plain_text": "Regla", "annotations": {}}]}}]}},
                  open(os.path.join(carpeta, "Manual.json"), "w"))

    def test_ensayo_no_guarda_y_guardar_es_repetible(self):
        with tempfile.TemporaryDirectory() as d:
            self._export(d)
            out = StringIO()
            call_command("importar_notion", d, stdout=out)
            self.assertIn("ENSAYO", out.getvalue())
            self.assertEqual(Tarea.objects.count(), 0)
            call_command("importar_notion", d, "--guardar", stdout=StringIO())
            call_command("importar_notion", d, "--guardar", stdout=StringIO())
        t = Tarea.objects.get()
        self.assertEqual((t.numero, t.estado, t.responsable.nombre, str(t.fecha)), (40, "Hecha", "Dana", "2026-11-30"))
        self.assertEqual(t.brief.titulo, "20 llaveros · Ana")
        self.assertEqual(t.brief.terminacion, ["Pintado"])
        self.assertEqual(t.brief.marca.slug, "dana")
        self.assertIsNotNone(t.terminada_en)
        self.assertEqual(Pagina.objects.get(slug="manual-roque").contenido, "- Regla")
        self.assertEqual(VersionPagina.objects.count(), 1)
        self.assertEqual(Actividad.objects.count(), 0)  # la copia no llena el registro de cambios
        self.assertEqual(Tarea.objects.create(titulo="nueva").numero, 41)
        self.assertTrue(Marca.objects.filter(slug="dana").exists())


@override_settings(EQUIPO_API_TOKEN=TOKEN)
class AjustesParaRoqueTests(TestCase):
    def setUp(self):
        self.c = APIClient()
        self.c.credentials(HTTP_X_EQUIPO_TOKEN=TOKEN, HTTP_X_EQUIPO_AUTOR="Roque")

    def test_pedido_se_numera_solo(self):
        r1 = self.c.post("/api/equipo/pedidos/", {"titulo": "a"}, format="json").json()
        r2 = self.c.post("/api/equipo/pedidos/", {"titulo": "b"}, format="json").json()
        self.assertEqual((r1["numero"], r2["numero"]), (1, 2))

    def test_material_con_proveedor_por_nombre(self):
        r = self.c.post("/api/equipo/proveedores-materiales/", {"proveedor_nombre": "Grilon3", "material": "PLA negro",
                                                                 "precio_unitario": "18000"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["proveedor_nombre"], "Grilon3")
        r = self.c.post("/api/equipo/proveedores-materiales/", {"proveedor_nombre": "grilon3", "material": "PETG"},
                        format="json")
        self.assertEqual(r.status_code, 201, r.content)
        from .models import Proveedor
        self.assertEqual(Proveedor.objects.count(), 1)
        self.assertEqual(self.c.post("/api/equipo/proveedores-materiales/", {"material": "x"}, format="json").status_code, 400)

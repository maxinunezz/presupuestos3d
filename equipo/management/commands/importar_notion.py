"""Copia de una sola vez de Notion (3DARG · HQ) a «Equipo».

Lee una exportación de Notion en el formato de `3darg-backups/notion_export.py` (una carpeta o un .tar.gz con
un JSON por base: {"estructura": ..., "paginas": [... con "_contenido"]}). NO se conecta a Notion: así se puede
ensayar con la copia semanal de Drive y repetir las veces que haga falta.

    python manage.py importar_notion "<carpeta o .tar.gz>"            # ensayo: muestra qué haría, no guarda
    python manage.py importar_notion "<carpeta o .tar.gz>" --guardar  # guarda

Es repetible: cada fila se identifica por su `notion_id`, así que correrlo dos veces actualiza en vez de duplicar.
Lo que no se importa: el campo «Responsable (1)» de Tareas (duplicado sin uso) y las fórmulas (Saldo, Puntaje,
Margen, % CEO, Rol de tiempo), que acá se calculan.
"""

import json
import os
import re
import tarfile
import tempfile
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from budgets.models import Presupuesto
from equipo.models import (
    Archivo, Bitacora, BriefPedido, FichaMarca, FichaVidriera, Idea, ItemBacklog, Lead, Marca, Pagina, Persona,
    Proveedor, ProveedorMaterial, Proyecto, Publicacion, RevisionSemanal, Tarea, VersionPagina,
)

# id (data source) de cada base en Notion → clave interna. Son los de NOTION_DS en Roque (config/settings.py).
BASES = {
    "42299aa4-dd39-817f-b2c6-000b59ccd3af": "tareas",
    "42299aa4-dd39-8158-9b23-000bcbd58cb2": "pedidos",
    "97aaa94b-c91f-4979-8e90-fcdd34f10fb7": "ideas",
    "42299aa4-dd39-81e2-8a7d-000b32b08cbe": "proyectos",
    "3c441492-c36e-4665-b4c7-c0bb7cdc0bdd": "leads",
    "42299aa4-dd39-81f3-a17e-000b55630daf": "bitacora",
    "42299aa4-dd39-81e9-8f28-000b28018366": "revision",
    "0dc2d2be-c9b7-41cc-9548-c382ca23b244": "proveedores",
    "52a7a185-0266-4ed8-9d53-8930f78a144b": "marcas",
    "6f733c76-4142-419b-afd1-b86114bcf4d7": "calendario",
    "287332b1-ea7e-4cb8-ae14-a4d2179abb09": "backlog",
    "77a5d3f2-1540-41fb-b978-72598995a6d7": "catalogo",
}
ORDEN = ["marcas", "leads", "ideas", "proyectos", "pedidos", "tareas", "proveedores", "catalogo", "calendario",
         "backlog", "revision", "bitacora"]


class _Ensayo(Exception):
    pass


# ---------------------------------------------------------------- lectura de propiedades

def val(p, nombre):
    """Valor simple de una propiedad (igual que `notion.valor` de Roque)."""
    prop = (p.get("properties") or {}).get(nombre)
    if not prop:
        return None
    t = prop["type"]
    v = prop.get(t)
    if t in ("title", "rich_text"):
        return "".join(x.get("plain_text", "") for x in v or []).strip()
    if t in ("select", "status"):
        return v["name"] if v else None
    if t == "multi_select":
        return [x["name"] for x in v or []]
    if t == "date":
        return v if v else None  # {"start", "end"}
    if t == "relation":
        return [x["id"] for x in v or []]
    if t == "unique_id":
        return v.get("number") if v else None
    if t == "checkbox":
        return bool(v)
    return v


def texto(p, nombre):
    return val(p, nombre) or ""


def numero(p, nombre):
    v = val(p, nombre)
    if v is None or v == "":
        return None
    try:
        return Decimal(str(v))
    except InvalidOperation:
        return None


def entero(p, nombre):
    n = numero(p, nombre)
    return int(n) if n is not None else None


def fecha(p, nombre, campo="start"):
    """(date, time|None) de una propiedad fecha. Las fechas con hora se pasan a hora de Buenos Aires."""
    d = val(p, nombre)
    s = (d or {}).get(campo)
    if not s:
        return None, None
    if "T" not in s:
        return datetime.fromisoformat(s).date(), None
    dt = timezone.localtime(parse_datetime(s))
    return dt.date(), dt.time().replace(second=0, microsecond=0)


def solo_fecha(p, nombre, campo="start"):
    return fecha(p, nombre, campo)[0]


def url(p, nombre):
    return (val(p, nombre) or "")[:500]


def opcion(valor, choices):
    """El valor si es una opción válida del modelo; si no, ''."""
    return valor if valor in {c for c, _ in choices} else ""


# ---------------------------------------------------------------- contenido de la página → Markdown

def _rico(rt):
    out = []
    for x in rt or []:
        t = x.get("plain_text", "")
        a = x.get("annotations") or {}
        if not t.strip():
            out.append(t)
            continue
        if a.get("code"):
            t = f"`{t}`"
        if a.get("bold"):
            t = f"**{t}**"
        if a.get("italic"):
            t = f"*{t}*"
        if a.get("strikethrough"):
            t = f"~~{t}~~"
        href = x.get("href") or ((x.get("text") or {}).get("link") or {}).get("url")
        if href:
            t = f"[{t}]({href})"
        out.append(t)
    return "".join(out)


def a_markdown(bloques, nivel=0, imagenes=None):
    """Bloques de Notion → Markdown. Las imágenes subidas a Notion quedan como ![imagen](archivo:NOMBRE), con el
    nombre del archivo bajado en la exportación (carpeta `archivos/`)."""
    lineas, sangria, n = [], "  " * nivel, 0
    for b in bloques or []:
        t = b.get("type")
        d = b.get(t) or {}
        txt = _rico(d.get("rich_text"))
        if t == "heading_1":
            lineas.append(f"\n# {txt}")
        elif t == "heading_2":
            lineas.append(f"\n## {txt}")
        elif t == "heading_3":
            lineas.append(f"\n### {txt}")
        elif t == "bulleted_list_item":
            lineas.append(f"{sangria}- {txt}")
        elif t == "numbered_list_item":
            n += 1
            lineas.append(f"{sangria}{n}. {txt}")
        elif t == "to_do":
            lineas.append(f"{sangria}- [{'x' if d.get('checked') else ' '}] {txt}")
        elif t in ("quote", "callout"):
            lineas.append(f"> {txt}")
        elif t == "code":
            lineas.append(f"```\n{txt}\n```")
        elif t == "divider":
            lineas.append("---")
        elif t == "image":
            ref = (imagenes or {}).get(b["id"])
            if ref:
                lineas.append(f"![imagen](archivo:{ref})")
            else:
                ext = (d.get("external") or {}).get("url")
                lineas.append(f"![imagen]({ext})" if ext else "*(imagen que no se pudo copiar)*")
        elif t == "paragraph":
            lineas.append(f"\n{txt}" if txt else "")
        elif txt:
            lineas.append(txt)
        if t != "numbered_list_item":
            n = 0
        if b.get("_hijos"):
            lineas.append(a_markdown(b["_hijos"], nivel + 1, imagenes))
    texto_md = "\n".join(lineas)
    return re.sub(r"\n{3,}", "\n\n", texto_md).strip() if nivel == 0 else texto_md


# ---------------------------------------------------------------- comando

class Command(BaseCommand):
    help = "Copia una exportación de Notion (3DARG · HQ) a «Equipo». Por defecto es un ensayo (no guarda)."

    def add_arguments(self, parser):
        parser.add_argument("origen", help="Carpeta o .tar.gz de la exportación de Notion")
        parser.add_argument("--guardar", action="store_true", help="Guardar de verdad (sin esto, es un ensayo)")

    def handle(self, origen, guardar=False, **kw):
        with tempfile.TemporaryDirectory() as tmp:
            carpeta = self._abrir(origen, tmp)
            self.avisos, self.cuenta = [], {}
            self.imagenes = self._leer_imagenes(carpeta)
            datos = self._leer(carpeta)
            try:
                with transaction.atomic():
                    self._importar(datos)
                    if not guardar:
                        raise _Ensayo()
            except _Ensayo:
                pass
        for clave in ORDEN + ["proveedores (fichas)", "manual"]:
            if clave in self.cuenta:
                creadas, actualizadas = self.cuenta[clave]
                self.stdout.write(f"  {clave}: {creadas} nuevas, {actualizadas} actualizadas")
        for a in self.avisos:
            self.stdout.write(self.style.WARNING(f"  ⚠ {a}"))
        if guardar:
            self.stdout.write(self.style.SUCCESS("Guardado."))
        else:
            self.stdout.write(self.style.NOTICE("ENSAYO: no se guardó nada. Para guardar, agregá --guardar."))

    # ---- lectura

    def _abrir(self, origen, tmp):
        if os.path.isdir(origen):
            return origen
        if tarfile.is_tarfile(origen):
            with tarfile.open(origen) as t:
                t.extractall(tmp, filter="data")
            for raiz, _, archivos in os.walk(tmp):
                if any(a.endswith(".json") for a in archivos):
                    return raiz
        raise CommandError(f"No encuentro una exportación de Notion en {origen}")

    def _leer_imagenes(self, carpeta):
        ruta = os.path.join(carpeta, "archivos", "_imagenes.json")
        out = {}
        if os.path.exists(ruta):
            for refs in json.load(open(ruta)).values():
                for r in refs:
                    if r.get("archivo"):
                        out[r["bloque"]] = r["archivo"]
        return out

    def _leer(self, carpeta):
        datos = {"manual": None}
        for nombre in sorted(os.listdir(carpeta)):
            if not nombre.endswith(".json"):
                continue
            d = json.load(open(os.path.join(carpeta, nombre)))
            if "pagina" in d:
                datos["manual"] = d["pagina"]
                continue
            clave = BASES.get(d.get("estructura", {}).get("id"))
            if clave:
                datos[clave] = [p for p in d.get("paginas", []) if not p.get("in_trash") and not p.get("archived")]
        faltan = [c for c in ORDEN if c not in datos]
        if faltan:
            self.avisos.append(f"La exportación no tiene: {', '.join(faltan)}")
        return datos

    # ---- helpers de guardado

    def _guardar(self, clave, modelo, p, campos):
        obj = modelo.todos.filter(notion_id=p["id"]).first()
        nuevo = obj is None
        obj = obj or modelo(notion_id=p["id"])
        for k, v in campos.items():
            setattr(obj, k, v)
        if nuevo and p.get("created_time"):
            obj.creado = parse_datetime(p["created_time"])
        obj._autor, obj._sin_actividad = "Notion", True
        obj.save()
        c = self.cuenta.setdefault(clave, [0, 0])
        c[0 if nuevo else 1] += 1
        return obj

    def _marca(self, nombre):
        if not nombre:
            return None
        slug = re.sub(r"[^a-z0-9]+", "", nombre.lower()) or None
        m, creada = Marca.objects.get_or_create(slug=slug, defaults={"nombre": nombre, "orden": 50})
        if creada:
            self.avisos.append(f"Marca nueva creada desde Notion: «{nombre}»")
        return m

    def _persona(self, nombre):
        if not nombre:
            return None
        return Persona.objects.get_or_create(nombre=nombre)[0]

    def _cuerpo(self, p):
        return a_markdown(p.get("_contenido"), imagenes=self.imagenes)

    def _imagenes_de(self, obj, p):
        """Una fila de Archivo por cada imagen del cuerpo (el archivo está en la exportación, carpeta archivos/)."""
        ct = ContentType.objects.get_for_model(obj)
        for nombre in re.findall(r"\(archivo:([^)]+)\)", getattr(obj, "cuerpo", "") or ""):
            Archivo.objects.get_or_create(contenido_tipo=ct, objeto_id=obj.pk, nombre=nombre,
                                          defaults={"campo": "imagen_cuerpo"})

    def _uno(self, ids, mapa, base):
        ids = ids or []
        if len(ids) > 1:
            self.avisos.append(f"Relación con {len(ids)} filas de {base}: se tomó la primera")
        return mapa.get(ids[0]) if ids else None

    # ---- importación

    def _importar(self, d):
        fichas = {}
        for p in d.get("marcas", []):
            nombre = texto(p, "Marca")
            o = self._guardar("marcas", FichaMarca, p, {
                "nombre": nombre, "marca": self._marca(nombre),
                "tipo_negocio": opcion(val(p, "Tipo de negocio"), FichaMarca.TipoNegocio.choices),
                "cliente_ideal": texto(p, "Cliente ideal"), "propuesta_valor": texto(p, "Propuesta de valor"),
                "tono_voz": texto(p, "Tono de voz"), "estetica": texto(p, "Estética / Paleta"),
                "redes": url(p, "Redes"), "cuerpo": self._cuerpo(p)})
            fichas[p["id"]] = o
            self._imagenes_de(o, p)

        leads = {}
        for p in d.get("leads", []):
            leads[p["id"]] = self._guardar("leads", Lead, p, {
                "nombre": texto(p, "Cliente") or "Sin nombre", "contacto": texto(p, "Contacto")[:300],
                "estado": opcion(val(p, "Estado"), Lead.Estado.choices) or Lead.Estado.NUEVO,
                "marca": self._marca(val(p, "Marca")), "tipo": opcion(val(p, "Tipo"), Lead.Tipo.choices),
                "rubro": opcion(val(p, "Rubro / Sector"), Lead.Rubro.choices),
                "categoria_producto": val(p, "Categoría de Producto") or "",
                "origen": opcion(val(p, "Origen del Lead"), Lead.Origen.choices),
                "temperatura": opcion(val(p, "Temperatura"), Lead.Temperatura.choices),
                "monto_aproximado": numero(p, "Monto Aproximado"), "fecha": solo_fecha(p, "Fecha"),
                "fecha_seguimiento": solo_fecha(p, "Fecha de Seguimiento"),
                "proxima_accion": texto(p, "Próxima Acción")[:300],
                "motivo_perdida": opcion(val(p, "Motivo de Pérdida"), Lead.MotivoPerdida.choices),
                "notas": texto(p, "Notas")})

        ideas = {}
        for p in d.get("ideas", []):
            o = self._guardar("ideas", Idea, p, {
                "titulo": texto(p, "Idea") or "Sin título",
                "estado": opcion(val(p, "Estado"), Idea.Estado.choices) or Idea.Estado.NUEVA,
                "tipo": opcion(val(p, "Tipo"), Idea.Tipo.choices), "marca": self._marca(val(p, "Marca")),
                "prioridad": opcion(val(p, "Prioridad"), Idea.prioridad.field.choices),
                "impacto": entero(p, "Impacto"), "esfuerzo": entero(p, "Esfuerzo"),
                "propuesta_por": self._persona(val(p, "Propuesta por")),
                "origen": opcion(val(p, "Origen"), Idea.Origen.choices), "notas": texto(p, "Notas"),
                "cuerpo": self._cuerpo(p)})
            ideas[p["id"]] = o
            self._imagenes_de(o, p)

        proyectos = {}
        for p in d.get("proyectos", []):
            o = self._guardar("proyectos", Proyecto, p, {
                "numero": val(p, "ID"), "titulo": texto(p, "Proyecto") or "Sin título",
                "etapa": opcion(val(p, "Etapa"), Proyecto.Etapa.choices) or Proyecto.Etapa.MERCADO,
                "marca": self._marca(val(p, "Marca")), "responsable": self._persona(val(p, "Responsable")),
                "prioridad": opcion(val(p, "Prioridad"), Proyecto.prioridad.field.choices),
                "objetivo": texto(p, "Objetivo"), "fecha_objetivo": solo_fecha(p, "Fecha objetivo"),
                "costo_unitario": numero(p, "Costo unitario"), "precio_venta": numero(p, "Precio de venta"),
                "idea_origen": self._uno(val(p, "Idea origen"), ideas, "ideas"), "cuerpo": self._cuerpo(p)})
            proyectos[p["id"]] = o
            self._imagenes_de(o, p)

        briefs = {}
        for p in d.get("pedidos", []):
            n_presu = entero(p, "Presupuesto N°")
            presu = Presupuesto.objects.filter(pk=n_presu).first() if n_presu else None
            if n_presu and not presu:
                self.avisos.append(f"Pedido «{texto(p, 'Pedido')}»: el presupuesto #{n_presu} no existe en esta base")
            if presu and BriefPedido.todos.filter(presupuesto=presu).exclude(notion_id=p["id"]).exists():
                self.avisos.append(f"Pedido «{texto(p, 'Pedido')}»: el presupuesto #{n_presu} ya tiene otro brief")
                presu = None
            o = self._guardar("pedidos", BriefPedido, p, {
                "numero": val(p, "N°"), "titulo": (texto(p, "Pedido") or "Pedido")[:300], "presupuesto": presu,
                "lead": self._uno(val(p, "Cliente / Lead"), leads, "leads"),
                "estado_notion": val(p, "Estado") or "", "etapa_venta_notion": val(p, "Etapa venta") or "",
                "contacto": texto(p, "Contacto")[:300], "marca": self._marca(val(p, "Marca")),
                "categoria": opcion(val(p, "Categoría"), BriefPedido.Categoria.choices),
                "que_quiere": texto(p, "Qué quiere"), "cantidad": numero(p, "Cantidad"),
                "medidas": texto(p, "Medidas")[:300],
                "material": opcion(val(p, "Material"), BriefPedido.Material.choices),
                "colores": texto(p, "Colores")[:300], "terminacion": val(p, "Terminación") or [],
                "packaging": opcion(val(p, "Packaging"), BriefPedido.Packaging.choices),
                "link_diseno": url(p, "Link diseño (Canva/Figma)"), "falta_definir": texto(p, "Falta definir"),
                "fecha_entrega": solo_fecha(p, "Fecha de entrega"),
                "fecha_comprometida": solo_fecha(p, "Fecha comprometida"),
                "fecha_probable": solo_fecha(p, "Fecha probable"),
                "precio": numero(p, "Precio"), "precio_general": numero(p, "Precio general"),
                "sena": numero(p, "Seña"), "origen": val(p, "Origen") or "",
                "vendedor": self._persona(val(p, "Vendedor")), "disena": self._persona(val(p, "Diseña")),
                "imprime": self._persona(val(p, "Imprime")), "cuerpo": self._cuerpo(p)})
            briefs[p["id"]] = o
            self._imagenes_de(o, p)
            for campo in ("Fotos de referencia", "Archivos de diseño"):
                if val(p, campo):
                    self.avisos.append(f"Pedido «{o.titulo}» tiene {campo}: copiarlos a mano (no hay dónde guardarlos todavía)")

        for p in d.get("tareas", []):
            f, h = fecha(p, "Fecha")
            brief = self._uno(val(p, "Pedido"), briefs, "pedidos")
            self._guardar("tareas", Tarea, p, {
                "numero": val(p, "ID"), "titulo": (texto(p, "Tarea") or "Sin título")[:500],
                "estado": opcion(val(p, "Estado"), Tarea.Estado.choices) or Tarea.Estado.POR_HACER,
                "categoria": opcion(val(p, "Categoría"), Tarea.Categoria.choices),
                "responsable": self._persona(val(p, "Responsable")),
                "tipo": opcion(val(p, "Tipo"), Tarea.Tipo.choices),
                "prioridad": opcion(val(p, "Prioridad"), Tarea.prioridad.field.choices),
                "fecha": f, "hora": h, "horas_estimadas": numero(p, "Horas estimadas"),
                "horas_reales": numero(p, "Horas reales"), "notas": texto(p, "Notas"),
                "origen": opcion(val(p, "Origen"), Tarea.Origen.choices), "brief": brief,
                "presupuesto": brief.presupuesto if brief else None,
                "proyecto": self._uno(val(p, "Proyecto"), proyectos, "proyectos")})
            if val(p, "Estado") in Tarea.CERRADAS and p.get("last_edited_time"):
                Tarea.todos.filter(notion_id=p["id"]).update(terminada_en=parse_datetime(p["last_edited_time"]))

        for p in d.get("proveedores", []):
            nombre = (texto(p, "Proveedor") or "Sin nombre")[:150]
            prov = Proveedor.todos.filter(nombre__iexact=nombre).first()
            if prov is None:
                prov = Proveedor(nombre=nombre, notion_id=p["id"])
                if p.get("created_time"):
                    prov.creado = parse_datetime(p["created_time"])
                c = self.cuenta.setdefault("proveedores (fichas)", [0, 0])
                c[0] += 1
            for k, v in {"categoria": opcion(val(p, "Categoría"), Proveedor.Categoria.choices),
                         "contacto": texto(p, "Contacto")[:300], "link": url(p, "Link"),
                         "marca": self._marca(val(p, "Marca relacionada"))}.items():
                if v and not getattr(prov, k):
                    setattr(prov, k, v)
            prov._autor, prov._sin_actividad = "Notion", True
            prov.save()
            material = (texto(p, "Producto / Material") or "(sin material)")[:200]
            self._guardar("proveedores", ProveedorMaterial, p, {
                "proveedor": prov, "material": material,
                "categoria": opcion(val(p, "Categoría"), Proveedor.Categoria.choices),
                "precio_unitario": numero(p, "Precio unitario"), "notas": texto(p, "Notas")})

        vidriera = {}
        for p in d.get("catalogo", []):
            o = self._guardar("catalogo", FichaVidriera, p, {
                "nombre": (texto(p, "Producto") or "Sin nombre")[:200], "marca": self._marca(val(p, "Marca")),
                "categoria": val(p, "Categoría") or "",
                "estado": opcion(val(p, "Estado"), FichaVidriera.Estado.choices) or FichaVidriera.Estado.IDEA,
                "precio": numero(p, "Precio"), "costo": numero(p, "Costo"), "stock": numero(p, "Stock"),
                "link_web": url(p, "Link web"), "members_only": bool(val(p, "Members only")),
                "notas": texto(p, "Notas")})
            vidriera[p["id"]] = o
            if val(p, "Fotos"):
                self.avisos.append(f"Vidriera «{o.nombre}» tiene fotos: copiarlas a mano")

        for p in d.get("calendario", []):
            self._guardar("calendario", Publicacion, p, {
                "titulo": (texto(p, "Post") or "Sin título")[:300], "fecha": solo_fecha(p, "Fecha"),
                "canal": opcion(val(p, "Canal"), Publicacion.Canal.choices),
                "estado": opcion(val(p, "Estado"), Publicacion.Estado.choices) or Publicacion.Estado.IDEA,
                "marca": self._marca(val(p, "Marca")), "link": url(p, "Link"), "notas": texto(p, "Notas"),
                "producto": self._uno(val(p, "Producto relacionado"), vidriera, "catálogo"),
                "cuerpo": self._cuerpo(p)})

        for p in d.get("backlog", []):
            self._guardar("backlog", ItemBacklog, p, {
                "titulo": (texto(p, "Tarea") or "Sin título")[:300],
                "estado": opcion(val(p, "Estado"), ItemBacklog.Estado.choices) or ItemBacklog.Estado.PENDIENTE,
                "tipo": opcion(val(p, "Tipo"), ItemBacklog.Tipo.choices), "marca": self._marca(val(p, "Marca")),
                "prioridad": opcion(val(p, "Prioridad"), ItemBacklog.prioridad.field.choices),
                "notas": texto(p, "Notas"), "cuerpo": self._cuerpo(p)})

        for p in d.get("revision", []):
            desde, hasta = solo_fecha(p, "Fecha"), solo_fecha(p, "Fecha", "end")
            if not desde:
                self.avisos.append(f"Revisión «{texto(p, 'Semana')}» sin fecha: no se importó")
                continue
            cuerpo = self._cuerpo(p)
            self._guardar("revision", RevisionSemanal, p, {
                "titulo": texto(p, "Semana")[:100], "desde": desde, "hasta": hasta or desde,
                "ventas": numero(p, "Ventas de la semana"), "pedidos_entregados": entero(p, "Pedidos entregados"),
                "horas_produccion": numero(p, "Horas Producción"), "horas_ceo": numero(p, "Horas CEO/Ventas"),
                "bloqueos": texto(p, "Bloqueos"), "foco": texto(p, "Foco próxima semana"),
                "decisiones": texto(p, "Decisiones"), "informe": cuerpo})

        for p in d.get("bitacora", []):
            f = solo_fecha(p, "Fecha")
            if not f:
                self.avisos.append(f"Bitácora «{texto(p, 'Día')}» sin fecha: no se importó")
                continue
            self._guardar("bitacora", Bitacora, p, {
                "fecha": f, "titulo": texto(p, "Día")[:100], "resumen": texto(p, "Resumen"),
                "decisiones": texto(p, "Decisiones"), "pendientes": texto(p, "Pendientes"),
                "alertas": texto(p, "Alertas"), "mensajes": entero(p, "Mensajes"), "cuerpo": self._cuerpo(p)})

        if d.get("manual"):
            p = d["manual"]
            titulo = "".join(x.get("plain_text", "") for x in
                             ((p.get("properties") or {}).get("title") or {}).get("title", [])) or "Manual de Roque"
            pag = Pagina.todos.filter(slug="manual-roque").first() or Pagina(slug="manual-roque")
            nuevo = pag.pk is None
            contenido = self._cuerpo(p)
            cambio = contenido != pag.contenido
            pag.notion_id, pag.titulo, pag.contenido = p["id"], titulo, contenido
            pag._autor, pag._sin_actividad = "Notion", True
            pag.save()
            if cambio:
                VersionPagina.objects.create(pagina=pag, contenido=pag.contenido, autor="Notion (copia)")
            self.cuenta["manual"] = [1, 0] if nuevo else [0, 1]
        else:
            self.avisos.append("La exportación no trae el Manual de Roque")

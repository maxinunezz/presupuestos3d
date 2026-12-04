"""Copia de una sola vez lo que se conserva de Notion (decisión del dueño, 03/12/2026):

- el Manual de Roque (texto) → página «manual-roque», con una sección «Marcas» armada con las fichas de marca
  (Roque las usaba para escribir con el tono de cada marca);
- las tareas ABIERTAS que no son de un pedido → tablero «Taller y varios» (las de pedido las reemplaza el kanban);
  las de categoría «Ideas», y las ideas de la base Ideas que no se descartaron, van a la columna «Ideas» (04/12).
  Si una tarea ya estaba copiada pero era una idea, se pasa a «Ideas».

Lee la exportación de Notion de `3darg-backups/notion_export.py` (carpeta o .tar.gz) más el JSON del Manual; no se
conecta a Notion. Por defecto es un ensayo; con --guardar guarda. Se puede repetir: no duplica (marca cada tarea con
«[Notion #N]» en el historial).

    python manage.py importar_de_notion "<carpeta>" [--guardar]
"""
import json
import os
import tarfile
import tempfile

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from equipo.models import Evento, Pagina, Persona, Tarjeta, VersionPagina

DS_TAREAS = "42299aa4-dd39-817f-b2c6-000b59ccd3af"
DS_MARCAS = "52a7a185-0266-4ed8-9d53-8930f78a144b"
DS_IDEAS = "97aaa94b-c91f-4979-8e90-fcdd34f10fb7"
IDEAS_CERRADAS = ("Descartada", "Hecha", "Implementada")
CERRADAS = ("Hecha", "Cancelada")
ESTADO = {"Por hacer": "por_hacer", "En curso": "en_curso"}


class _Ensayo(Exception):
    pass


def _val(p, nombre):
    prop = (p.get("properties") or {}).get(nombre)
    if not prop:
        return None
    t, v = prop["type"], prop.get(prop["type"])
    if t in ("title", "rich_text"):
        return "".join(x.get("plain_text", "") for x in v or []).strip()
    if t in ("select", "status"):
        return v["name"] if v else None
    if t == "date":
        return (v or {}).get("start")
    if t == "relation":
        return [x["id"] for x in v or []]
    if t == "unique_id":
        return (v or {}).get("number")
    if t == "url":
        return v
    return v


def _md(bloques, nivel=0):
    pref = {"heading_1": "# ", "heading_2": "## ", "heading_3": "### ", "bulleted_list_item": "- ",
            "numbered_list_item": "1. ", "quote": "> ", "callout": "> "}
    out = []
    for b in bloques or []:
        t = b.get("type")
        d = b.get(t) or {}
        txt = "".join(x.get("plain_text", "") for x in d.get("rich_text") or [])
        if t == "to_do":
            out.append("  " * nivel + f"- [{'x' if d.get('checked') else ' '}] {txt}")
        elif t and t.startswith("heading"):
            out.append("\n" + pref[t] + txt)
        elif t in pref:
            out.append("  " * nivel + pref[t] + txt)
        elif txt:
            out.append(txt)
        if b.get("_hijos"):
            out.append(_md(b["_hijos"], nivel + 1))
    return "\n".join(out).strip()


class Command(BaseCommand):
    help = "Trae de la exportación de Notion el Manual de Roque, las fichas de marca y las tareas sueltas abiertas."

    def add_arguments(self, parser):
        parser.add_argument("origen")
        parser.add_argument("--guardar", action="store_true")

    def handle(self, origen, guardar=False, **kw):
        with tempfile.TemporaryDirectory() as tmp:
            carpeta = origen
            if not os.path.isdir(origen):
                if not tarfile.is_tarfile(origen):
                    raise CommandError(f"No encuentro la exportación en {origen}")
                with tarfile.open(origen) as t:
                    t.extractall(tmp, filter="data")
                carpeta = next(r for r, _, fs in os.walk(tmp) if any(f.endswith(".json") for f in fs))
            datos, manual = {}, None
            for nombre in os.listdir(carpeta):
                if not nombre.endswith(".json"):
                    continue
                d = json.load(open(os.path.join(carpeta, nombre)))
                if "pagina" in d:
                    manual = d["pagina"]
                else:
                    datos[d.get("estructura", {}).get("id")] = d.get("paginas", [])
            self.lineas = []
            try:
                with transaction.atomic():
                    self._manual(manual, datos.get(DS_MARCAS, []))
                    self._taller(datos.get(DS_TAREAS, []))
                    self._ideas(datos.get(DS_IDEAS, []))
                    if not guardar:
                        raise _Ensayo()
            except _Ensayo:
                pass
        for x in self.lineas:
            self.stdout.write(x)
        self.stdout.write(self.style.SUCCESS("Guardado.") if guardar else
                          self.style.NOTICE("ENSAYO: no se guardó nada. Para guardar, agregá --guardar."))

    def _manual(self, manual, marcas):
        if not manual:
            self.lineas.append("⚠ La exportación no trae el Manual de Roque (no se toca el actual).")
            return
        texto = _md(manual.get("_contenido"))
        fichas = []
        for p in sorted(marcas, key=lambda p: _val(p, "Marca") or ""):
            partes = [f"{campo.lower()}: {_val(p, campo)}" for campo in
                      ("Tipo de negocio", "Cliente ideal", "Propuesta de valor", "Tono de voz", "Estética / Paleta",
                       "Redes") if _val(p, campo)]
            if _val(p, "Marca"):
                fichas.append(f"- {_val(p, 'Marca')}: " + " · ".join(partes))
        if fichas:
            texto += "\n\n## Marcas (usalas para el tono y el enfoque cuando algo es de una marca)\n" + "\n".join(fichas)
        pag, _ = Pagina.objects.get_or_create(slug="manual-roque", defaults={"titulo": "Manual de Roque"})
        if pag.contenido.strip() == texto.strip():
            self.lineas.append("Manual: ya estaba igual.")
            return
        pag.contenido, pag.editada_por = texto, "Notion (copia)"
        pag.save()
        VersionPagina.objects.create(pagina=pag, contenido=texto, autor="Notion (copia)")
        self.lineas.append(f"Manual: {len(texto)} caracteres, {len(fichas)} fichas de marca.")

    def _taller(self, tareas):
        ya = set(Evento.objects.filter(tarjeta__tipo="taller", texto__startswith="[Notion #")
                 .values_list("texto", flat=True))
        nuevas = 0
        for p in tareas:
            if p.get("in_trash") or _val(p, "Estado") in CERRADAS or _val(p, "Pedido"):
                continue
            marca = f"[Notion #{_val(p, 'ID')}] copiada de Notion"
            es_idea = _val(p, "Categoría") == "Ideas"
            if marca in ya:
                t = Tarjeta.objects.filter(eventos__texto=marca, tipo="taller").first()
                if es_idea and t and t.estado_taller != "idea":
                    t.estado_taller = "idea"
                    t.save(update_fields=["estado_taller", "actualizada"])
                    Evento.objects.create(tarjeta=t, autor="Notion", tipo=Evento.Tipo.TALLER,
                                          texto="Pasó a Ideas (en Notion era una idea)")
                    self.lineas.append(f"  {t.codigo}  → Ideas: {t.titulo[:60]}")
                continue
            fecha = (_val(p, "Fecha") or "")[:10] or None
            dueno = Persona.por_nombre(_val(p, "Responsable"))
            titulo = _val(p, "Tarea") or "Sin título"
            t = Tarjeta(tipo=Tarjeta.Tipo.TALLER, titulo=titulo[:300], fecha=fecha, dueno=dueno,
                        estado_taller="idea" if es_idea else ESTADO.get(_val(p, "Estado"), "por_hacer"),
                        creada_por="Notion")
            t.save()
            Evento.objects.create(tarjeta=t, autor="Notion", tipo=Evento.Tipo.ALTA, texto=marca,
                                  datos={"categoria": _val(p, "Categoría"), "notion_id": p["id"]})
            if _val(p, "Notas"):
                from equipo.models import Comentario
                Comentario.objects.create(tarjeta=t, autor="Notion", texto=_val(p, "Notas"), origen="notion")
            nuevas += 1
            self.lineas.append(f"  {t.codigo}  {titulo[:70]}  ({_val(p, 'Responsable') or 'sin dueño'})")
        self.lineas.insert(0, f"Taller y varios: {nuevas} tareas abiertas sin pedido.")

    def _ideas(self, ideas):
        ya = set(Evento.objects.filter(tarjeta__tipo="taller", texto__startswith="[Notion idea ")
                 .values_list("texto", flat=True))
        nuevas = 0
        for p in ideas:
            if p.get("in_trash") or _val(p, "Estado") in IDEAS_CERRADAS:
                continue
            marca = f"[Notion idea {p['id']}] copiada de Notion"
            if marca in ya:
                continue
            titulo = _val(p, "Idea") or "Sin título"
            t = Tarjeta(tipo=Tarjeta.Tipo.TALLER, titulo=titulo[:300], estado_taller="idea",
                        dueno=Persona.por_nombre(_val(p, "Propuesta por")), creada_por="Notion")
            t.save()
            Evento.objects.create(tarjeta=t, autor="Notion", tipo=Evento.Tipo.ALTA, texto=marca,
                                  datos={"notion_id": p["id"], "estado_notion": _val(p, "Estado")})
            if _val(p, "Notas"):
                from equipo.models import Comentario
                Comentario.objects.create(tarjeta=t, autor="Notion", texto=_val(p, "Notas"), origen="notion")
            nuevas += 1
            self.lineas.append(f"  {t.codigo}  idea: {titulo[:70]}")
        self.lineas.append(f"Ideas (base Ideas de Notion): {nuevas} nuevas.")

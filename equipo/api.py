"""API del kanban para Roque, bajo /api/equipo/. Reemplaza a Notion (03/12/2026).

- Clave propia: header `X-Equipo-Token` contra EQUIPO_API_TOKEN (sin la variable, todo responde 403).
- Quién hace algo: header `X-Equipo-Autor` con el nombre de la Persona (Lucas, Maxi…). Roque lo manda según quién le
  habló; si no viene, figura «Roque».
- Roque NO mueve tarjetas de pedido: la etapa sale del pedido (para eso están las operaciones de siempre de
  /api/agentes/escritura/). Acá solo lee el tablero, crea y mueve tareas de «Taller y varios», comenta, adjunta y usa
  el Manual.
"""
import hmac

from django.conf import settings
from django.utils.dateparse import parse_datetime
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from . import etapas, servicios
from .models import Evento, Pagina, Persona, Tarjeta, VersionPagina


class TokenEquipo(BasePermission):
    message = "Token de equipo inválido o ausente."

    def has_permission(self, request, view):
        esperado = getattr(settings, "EQUIPO_API_TOKEN", "") or ""
        return bool(esperado) and hmac.compare_digest(request.headers.get("X-Equipo-Token", ""), esperado)


class _Vista(APIView):
    authentication_classes = []
    permission_classes = [TokenEquipo]
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    def autor(self, request):
        return (request.headers.get("X-Equipo-Autor") or "Roque").strip()[:60]


def _tarjeta(codigo):
    try:
        return Tarjeta.objects.select_related("presupuesto", "dueno").get(
            numero=int(str(codigo).upper().replace("T-", "")))
    except (Tarjeta.DoesNotExist, ValueError):
        return None


def _datos(t):
    base = {"codigo": t.codigo, "numero": t.numero, "tipo": t.tipo, "dueno": t.dueno.nombre if t.dueno else None,
            "url": f"/kanban/{t.codigo}/", "comentarios": t.comentarios.count(),
            "adjuntos": t.adjuntos.filter(borrado_en__isnull=True).count(),
            "creada": t.creada, "actualizada": t.actualizada}
    if t.tipo == Tarjeta.Tipo.TALLER:
        return {**base, "titulo": t.titulo, "estado": t.estado_taller, "estado_nombre": t.get_estado_taller_display(),
                "area": t.area, "area_nombre": t.get_area_display() or "Sin área",
                "fecha": t.fecha.isoformat() if t.fecha else None, "archivada": bool(t.archivada_en)}
    p = t.presupuesto
    est = etapas.calcular(p)
    return {**base, "pedido": p.pk, "cliente": "Para stock" if p.para_stock else p.client_name,
            "titulo": etapas.resumen_items(p), "etapa": est.etapa, "etapa_nombre": est.nombre,
            "traba": est.traba.texto if est.traba else None,
            "fecha": p.due_date.date().isoformat() if p.due_date else None,
            "productos": [{"nombre": n, "listo": listo, "estado": txt} for n, listo, _, txt in est.subestados]}


class Tablero(_Vista):
    """GET: todas las tarjetas activas (pedido y taller). ?dueno=Maxi · ?tipo=pedido|taller · ?etapa=post"""

    def get(self, request):
        q = request.query_params
        qs = Tarjeta.objects.filter(archivada_en__isnull=True).select_related("presupuesto", "dueno")
        if q.get("tipo"):
            qs = qs.filter(tipo=q["tipo"])
        if q.get("dueno"):
            qs = qs.filter(dueno__nombre__iexact=q["dueno"])
        out = []
        for t in qs:
            d = _datos(t)
            if d.get("etapa") in ("cancelado", "fuera") or (t.tipo == "taller" and d["estado"] == "hecha"
                                                            and q.get("con_hechas") != "1"):
                continue
            if q.get("etapa") and d.get("etapa") != q["etapa"]:
                continue
            out.append(d)
        return Response({"tarjetas": out})


class Detalle(_Vista):
    def get(self, request, codigo):
        t = _tarjeta(codigo)
        if not t:
            return Response({"error": "Esa tarjeta no existe."}, status=404)
        return Response({**_datos(t),
                         "ultimos_comentarios": [{"autor": c.autor, "texto": c.texto, "cuando": c.creado}
                                                 for c in t.comentarios.order_by("-creado")[:5]],
                         "historial": [{"autor": e.autor, "texto": e.texto, "cuando": e.cuando}
                                       for e in t.eventos.all()[:10]]})


class Taller(_Vista):
    """POST {titulo, dueno?, fecha?, estado?, area?}: crea una tarea de Varios (área: diseno|marketing|administracion|
    it|mantenimiento; estado «idea» = es una idea)."""

    def post(self, request):
        try:
            t = servicios.crear_taller(request.data.get("titulo"), self.autor(request),
                                       dueno=Persona.por_nombre(request.data.get("dueno")),
                                       fecha=request.data.get("fecha") or None,
                                       estado=request.data.get("estado") or None,
                                       area=request.data.get("area") or "")
        except servicios.NoSePuede as exc:
            return Response({"error": str(exc)}, status=400)
        return Response(_datos(t), status=201)


class TallerEstado(_Vista):
    """POST {estado: idea|por_hacer|en_curso|hecha}"""

    def post(self, request, codigo):
        t = _tarjeta(codigo)
        if not t or t.tipo != Tarjeta.Tipo.TALLER:
            return Response({"error": "Esa tarea de taller no existe."}, status=404)
        try:
            servicios.mover_taller(t, request.data.get("estado"), self.autor(request))
        except servicios.NoSePuede as exc:
            return Response({"error": str(exc)}, status=400)
        return Response(_datos(t))


class TallerArea(_Vista):
    """POST {area: diseno|marketing|administracion|it|mantenimiento|""}: cambia la columna de una tarea de Varios."""

    def post(self, request, codigo):
        t = _tarjeta(codigo)
        if not t or t.tipo != Tarjeta.Tipo.TALLER:
            return Response({"error": "Esa tarea de taller no existe."}, status=404)
        try:
            servicios.area_taller(t, request.data.get("area") or "", self.autor(request))
        except servicios.NoSePuede as exc:
            return Response({"error": str(exc)}, status=400)
        return Response(_datos(t))


class TallerArchivar(_Vista):
    """POST {archivar: true|false}: saca (o devuelve) una tarea de taller del tablero. Lo usa el «Deshacer» de Roque."""

    def post(self, request, codigo):
        from django.utils import timezone
        t = _tarjeta(codigo)
        if not t or t.tipo != Tarjeta.Tipo.TALLER:
            return Response({"error": "Esa tarea de taller no existe."}, status=404)
        archivar = str(request.data.get("archivar", "true")).lower() not in ("false", "0", "no")
        t.archivada_en = timezone.now() if archivar else None
        t.save(update_fields=["archivada_en", "actualizada"])
        Evento.objects.create(tarjeta=t, autor=self.autor(request), tipo=Evento.Tipo.TALLER,
                              texto="Archivada (Deshacer)" if archivar else "Restaurada")
        return Response(_datos(t))


class Comentar(_Vista):
    def post(self, request, codigo):
        t = _tarjeta(codigo)
        if not t:
            return Response({"error": "Esa tarjeta no existe."}, status=404)
        try:
            c = servicios.comentar(t, request.data.get("texto"), self.autor(request), origen="telegram")
        except servicios.NoSePuede as exc:
            return Response({"error": str(exc)}, status=400)
        return Response({"ok": True, "comentario": c.pk}, status=201)


class Adjuntar(_Vista):
    """POST multipart con uno o más `archivos` (fotos de Telegram, STL, 3MF)."""

    def post(self, request, codigo):
        t = _tarjeta(codigo)
        if not t:
            return Response({"error": "Esa tarjeta no existe."}, status=404)
        hechos, errores = [], []
        for f in request.FILES.getlist("archivos"):
            try:
                hechos.append(servicios.adjuntar(t, f, self.autor(request), origen="telegram").nombre)
            except (servicios.NoSePuede, RuntimeError) as exc:
                errores.append(f"{f.name}: {exc}")
        return Response({"subidos": hechos, "errores": errores}, status=201 if hechos else 400)


class Novedades(_Vista):
    """GET ?desde=ISO[&excluir_autor=Roque]: lo que pasó en el tablero, del más viejo al más nuevo (máx. 300).
    Roque lo usa para avisar en el grupo lo que se hizo desde la pantalla."""

    def get(self, request):
        q = request.query_params
        qs = Evento.objects.select_related("tarjeta", "tarjeta__presupuesto")
        if q.get("desde"):
            desde = parse_datetime(q["desde"])
            if desde is None:
                return Response({"error": "desde inválido (ISO 8601)"}, status=400)
            qs = qs.filter(cuando__gt=desde)
        if q.get("excluir_autor"):
            qs = qs.exclude(autor__in=q["excluir_autor"].split(","))
        filas = list(qs.order_by("-cuando", "-id")[:300])[::-1]
        return Response({"novedades": [{"cuando": e.cuando, "autor": e.autor, "tipo": e.tipo, "texto": e.texto,
                                        "tarjeta": e.tarjeta.codigo, "pedido": e.tarjeta.presupuesto_id,
                                        "titulo": e.tarjeta.titulo_corto, "etapa": e.tarjeta.etapa_vista,
                                        "dueno": e.tarjeta.dueno.nombre if e.tarjeta.dueno else None}
                                       for e in filas]})


class Manual(_Vista):
    """GET: el Manual de Roque. POST {lineas: [...], firma}: agrega viñetas al final (queda versión)."""

    def get(self, request):
        pag = Pagina.objects.filter(slug="manual-roque").first()
        return Response({"contenido": pag.contenido if pag else "", "editada": pag.editada if pag else None})

    def post(self, request):
        pag, _ = Pagina.objects.get_or_create(slug="manual-roque", defaults={"titulo": "Manual de Roque"})
        lineas = request.data.get("lineas") or []
        if isinstance(lineas, str):
            lineas = [lineas]
        lineas = [str(x).strip()[:1800] for x in lineas if str(x).strip()]
        if not lineas:
            return Response({"error": "No hay nada para anotar."}, status=400)
        firma = str(request.data.get("firma") or "").strip()[:40]
        pag.contenido = (pag.contenido.rstrip() + "\n" + "\n".join(
            f"- {t}" + (f" ({firma})" if firma else "") for t in lineas)).strip()
        pag.editada_por = self.autor(request)
        pag.save()
        VersionPagina.objects.create(pagina=pag, contenido=pag.contenido, autor=pag.editada_por)
        return Response({"ok": True})


class SolicitudResolver(_Vista):
    """Roque avisa lo que decidió Lucas (o IT suplente) sobre un pedido de aprobación (04/12/2026).
    POST resultado=aprobada|rechazada · X-Equipo-Autor: quién decidió."""

    def post(self, request, pk):
        from . import aprobaciones
        from .models import Solicitud

        s = Solicitud.objects.filter(pk=pk).first()
        if not s:
            return Response({"error": "No existe esa solicitud."}, status=404)
        resultado = (request.data.get("resultado") or "").strip()
        if resultado not in ("aprobada", "rechazada"):
            return Response({"error": "resultado: aprobada o rechazada."}, status=400)
        texto = aprobaciones.resolver(s, resultado == "aprobada", self.autor(request), avisar_roque=False)
        s.refresh_from_db()
        if s.estado == "fallo":
            return Response({"error": texto, "resultado": s.estado, "titulo": s.titulo}, status=409)
        return Response({"estado": texto, "resultado": s.estado, "titulo": s.titulo})

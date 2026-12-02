"""
API de «Equipo» para Roque, bajo /api/equipo/ (reemplaza a la API de Notion).

- Autenticación propia: header `X-Equipo-Token` contra la env var `EQUIPO_API_TOKEN` (comparación en tiempo
  constante). Sin la env var, todo responde 403 (falla cerrado). Es un token distinto de los de agentes y Zapier.
- Quién hace el cambio: header `X-Equipo-Autor` (ej. «Lucas», o «Roque»). Queda en `Actividad`.
- DELETE no borra: manda a la papelera. `POST …/{id}/restaurar/` la saca.
- Listados: paginados de a 100 (`?page_size=` hasta 1000). Filtros comunes: `estado`, `estado__not` (varios
  separados por coma), `responsable` (nombre), `categoria`, `marca` (código), `tipo`, `numero`, `notion_id`,
  `fecha`, `fecha_desde`, `fecha_hasta`, `editado_desde` (ISO), `papelera=1` (solo la papelera), `q` (texto).
  En tareas, `abiertas=1` = ni Hecha ni Cancelada.
"""

import hmac
from datetime import datetime, time

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import (
    Actividad, Bitacora, BriefPedido, FichaMarca, FichaVidriera, Idea, ItemBacklog, Lead, Marca, Pagina, Persona,
    Proveedor, ProveedorMaterial, Proyecto, Publicacion, RevisionSemanal, Tarea, VersionPagina,
)


class TokenEquipo(BasePermission):
    message = "Token de equipo inválido o ausente."

    def has_permission(self, request, view):
        esperado = getattr(settings, "EQUIPO_API_TOKEN", "") or ""
        recibido = request.headers.get("X-Equipo-Token", "")
        return bool(esperado) and hmac.compare_digest(recibido, esperado)


def autor(request):
    return (request.headers.get("X-Equipo-Autor") or "API").strip()[:60]


class Paginado(PageNumberPagination):
    page_size = 100
    page_size_query_param = "page_size"
    max_page_size = 1000


class _Base:
    authentication_classes = []  # no usa usuarios de Django: solo el token de equipo
    permission_classes = [TokenEquipo]


# ---------------------------------------------------------------- serializers

class _EquipoSerializer(serializers.ModelSerializer):
    marca = serializers.SlugRelatedField(slug_field="slug", queryset=Marca.objects.all(), required=False,
                                         allow_null=True)
    en_papelera = serializers.SerializerMethodField()
    url_admin = serializers.SerializerMethodField()

    def get_en_papelera(self, obj):
        return obj.borrado_en is not None

    def get_url_admin(self, obj):
        m = obj._meta
        return f"/admin/{m.app_label}/{m.model_name}/{obj.pk}/change/"

    def get_fields(self):
        campos = super().get_fields()
        if "marca" not in {f.name for f in self.Meta.model._meta.get_fields()}:
            campos.pop("marca", None)
        return campos


def _persona_field(**kw):
    return serializers.SlugRelatedField(slug_field="nombre", queryset=Persona.objects.all(), required=False,
                                        allow_null=True, **kw)


def serializer_para(modelo, extra=None, solo_lectura=()):
    personas = {f.name: _persona_field() for f in modelo._meta.get_fields()
                if getattr(f, "related_model", None) is Persona and f.many_to_one}
    meta = type("Meta", (), {"model": modelo, "fields": "__all__",
                             "read_only_fields": ("notion_id", "creado", "editado", "creado_por", "editado_por",
                                                  "borrado_en") + tuple(solo_lectura)})
    return type(f"{modelo.__name__}Serializer", (_EquipoSerializer,), {**personas, **(extra or {}), "Meta": meta})


class _Calculado(serializers.ReadOnlyField):
    pass


TareaSerializer = serializer_para(Tarea, {"abierta": _Calculado()}, ("terminada_en",))
ProyectoSerializer = serializer_para(Proyecto, {"margen_pct": _Calculado()})
IdeaSerializer = serializer_para(Idea, {"puntaje": _Calculado()})
RevisionSerializer = serializer_para(RevisionSemanal, {"pct_ceo": _Calculado()})


# ---------------------------------------------------------------- vistas

class EquipoViewSet(_Base, viewsets.ModelViewSet):
    pagination_class = Paginado
    filtros_directos = ("estado", "categoria", "tipo", "numero", "notion_id", "canal", "etapa", "temperatura",
                        "clave_auto", "presupuesto", "proyecto", "brief", "lead", "slug")
    busqueda = ("titulo",)

    def get_queryset(self):
        qs = self.serializer_class.Meta.model.todos.all()
        p = self.request.query_params
        if self.action == "list":
            qs = qs.filter(borrado_en__isnull=p.get("papelera") != "1")
        campos = {f.name for f in qs.model._meta.get_fields()}
        for k in self.filtros_directos:
            if k in campos and p.get(k) not in (None, ""):
                qs = qs.filter(**{k: p[k]})
        if p.get("estado__not") and "estado" in campos:
            qs = qs.exclude(estado__in=p["estado__not"].split(","))
        if p.get("responsable") and "responsable" in campos:
            qs = qs.filter(responsable__nombre__iexact=p["responsable"]) if p["responsable"] != "-" else \
                qs.filter(responsable__isnull=True)
        if p.get("marca") and "marca" in campos:
            qs = qs.filter(marca__slug=p["marca"])
        if "fecha" in campos:
            for clave, lookup in (("fecha", "fecha"), ("fecha_desde", "fecha__gte"), ("fecha_hasta", "fecha__lte")):
                if p.get(clave):
                    qs = qs.filter(**{lookup: parse_date(p[clave])})
        if p.get("editado_desde"):
            desde = parse_datetime(p["editado_desde"])
            if desde is None and parse_date(p["editado_desde"]):
                desde = timezone.make_aware(datetime.combine(parse_date(p["editado_desde"]), time.min))
            if desde is not None:
                qs = qs.filter(editado__gte=desde)
        if p.get("q"):
            cond = Q()
            for c in self.busqueda:
                if c in campos:
                    cond |= Q(**{f"{c}__icontains": p["q"]})
            qs = qs.filter(cond)
        return qs

    def _proveedor_por_nombre(self, datos):
        """proveedores-materiales acepta «proveedor_nombre»: si el proveedor no existe, se crea."""
        nombre = (datos.pop("proveedor", None) or {}) if isinstance(datos.get("proveedor"), dict) else None
        if nombre and nombre.get("nombre"):
            prov = Proveedor.todos.filter(nombre__iexact=nombre["nombre"]).first()
            if prov is None:
                prov = Proveedor(nombre=nombre["nombre"])
                prov._autor = autor(self.request)
                prov.save()
            datos["proveedor"] = prov
        return datos

    def perform_create(self, serializer):
        datos = self._proveedor_por_nombre(dict(serializer.validated_data))
        if serializer.Meta.model is ProveedorMaterial and "proveedor" not in datos:
            raise serializers.ValidationError({"proveedor": "Falta el proveedor (id o proveedor_nombre)."})
        obj = serializer.Meta.model(**datos)
        obj._autor = autor(self.request)
        self._guardar(obj)
        serializer.instance = obj

    @staticmethod
    def _guardar(obj):
        try:
            with transaction.atomic():
                obj.save()
        except IntegrityError as e:  # un choque de datos es un 400 claro, nunca un 500
            raise serializers.ValidationError({"error": f"No se pudo guardar: {e}"}) from e

    def perform_update(self, serializer):
        obj = serializer.instance
        for k, v in self._proveedor_por_nombre(dict(serializer.validated_data)).items():
            setattr(obj, k, v)
        obj._autor = autor(self.request)
        self._guardar(obj)

    def destroy(self, request, *args, **kwargs):
        obj = self.get_object()
        if obj.borrado_en is None:
            obj.a_papelera(autor(request))
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"])
    def restaurar(self, request, pk=None):
        obj = self.get_object()
        if obj.borrado_en is not None:
            obj.restaurar(autor(request))
        return Response(self.get_serializer(obj).data)


def _viewset(serializer, busqueda=("titulo",), **extra):
    return type(f"{serializer.Meta.model.__name__}ViewSet", (EquipoViewSet,),
                {"serializer_class": serializer, "busqueda": busqueda, **extra})


class TareaViewSet(EquipoViewSet):
    serializer_class = TareaSerializer
    busqueda = ("titulo", "notas")

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("abiertas") == "1":
            qs = qs.exclude(estado__in=Tarea.CERRADAS)
        return qs.select_related("responsable", "proyecto")

    @action(detail=True, methods=["post"])
    def hecha(self, request, pk=None):
        t = self.get_object()
        t.estado, t._autor = Tarea.Estado.HECHA, autor(request)
        if request.data.get("horas_reales") not in (None, ""):
            t.horas_reales = request.data["horas_reales"]
        t.save()
        return Response(self.get_serializer(t).data)


VIEWSETS = {
    "tareas": TareaViewSet,
    "proyectos": _viewset(ProyectoSerializer, ("titulo", "objetivo", "cuerpo")),
    "ideas": _viewset(IdeaSerializer, ("titulo", "notas", "cuerpo")),
    "leads": _viewset(serializer_para(Lead), ("nombre", "contacto", "notas")),
    "pedidos": _viewset(serializer_para(BriefPedido), ("titulo", "que_quiere", "contacto")),
    "proveedores": _viewset(serializer_para(Proveedor), ("nombre", "contacto")),
    "proveedores-materiales": _viewset(serializer_para(ProveedorMaterial, {
        "proveedor": serializers.PrimaryKeyRelatedField(queryset=Proveedor.objects.all(), required=False),
        "proveedor_nombre": serializers.CharField(source="proveedor.nombre", required=False, max_length=150),
    }), ("material",)),
    "marcas": _viewset(serializer_para(FichaMarca), ("nombre",)),
    "vidriera": _viewset(serializer_para(FichaVidriera), ("nombre", "notas")),
    "contenido": _viewset(serializer_para(Publicacion), ("titulo", "notas")),
    "backlog": _viewset(serializer_para(ItemBacklog), ("titulo", "notas")),
    "revisiones": _viewset(RevisionSerializer, ("titulo",)),
    "bitacora": _viewset(serializer_para(Bitacora), ("titulo", "resumen")),
}


class ActividadSerializer(serializers.ModelSerializer):
    class Meta:
        model = Actividad
        fields = "__all__"


class ActividadView(_Base, APIView):
    """GET /api/equipo/actividad/?desde=ISO[&modelo=Tarea][&excluir_autor=Roque] — lo que cambió, del más viejo
    al más nuevo (máximo 500). Reemplaza al vigía de Notion."""

    def get(self, request):
        p = request.query_params
        qs = Actividad.objects.all()
        if p.get("desde"):
            desde = parse_datetime(p["desde"])
            if desde is None:
                return Response({"error": "desde inválido (ISO 8601)"}, status=400)
            qs = qs.filter(cuando__gt=desde)
        if p.get("modelo"):
            qs = qs.filter(modelo__in=p["modelo"].split(","))
        if p.get("excluir_autor"):
            qs = qs.exclude(autor__in=p["excluir_autor"].split(","))
        filas = list(qs.order_by("-cuando", "-id")[:500])[::-1]
        return Response({"actividad": ActividadSerializer(filas, many=True).data})


class ManualView(_Base, APIView):
    """GET: el Manual de Roque como texto. POST {"lineas": [...], "firma": "Lucas"}: agrega viñetas al final."""

    def _pagina(self):
        return Pagina.objects.filter(slug="manual-roque").first()

    def get(self, request):
        pag = self._pagina()
        if not pag:
            return Response({"error": "No hay Manual cargado."}, status=404)
        return Response({"titulo": pag.titulo, "contenido": pag.contenido, "editado": pag.editado})

    def post(self, request):
        pag = self._pagina()
        lineas = [str(x).strip()[:1800] for x in request.data.get("lineas") or [] if str(x).strip()]
        if not pag or not lineas:
            return Response({"error": "Falta el Manual o las líneas."}, status=400)
        firma = str(request.data.get("firma") or "").strip()[:40]
        extra = "\n".join(f"- {t}" + (f" ({firma})" if firma else "") for t in lineas)
        pag.contenido = (pag.contenido.rstrip() + "\n" + extra).strip()
        pag._autor = autor(request)
        pag.save()
        VersionPagina.objects.create(pagina=pag, contenido=pag.contenido, autor=pag._autor)
        return Response({"ok": True, "contenido": pag.contenido})

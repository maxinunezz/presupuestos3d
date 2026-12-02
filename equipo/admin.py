"""Pantalla provisoria de «Equipo» dentro del admin, hasta que esté la pantalla propia (kanban, calendario).
Lo que se «borra» acá va a la papelera (se puede restaurar); el borrado definitivo solo lo puede hacer un
superusuario desde la acción «Borrar definitivamente»."""

from django.contrib import admin, messages
from django.contrib.contenttypes.admin import GenericTabularInline
from django.utils.translation import gettext_lazy as _

from .models import (
    Actividad, Archivo, Bitacora, BriefPedido, FichaMarca, FichaVidriera, Idea, ItemBacklog, Lead, Marca, Pagina,
    Persona, Proveedor, ProveedorMaterial, Proyecto, Publicacion, RevisionSemanal, Tarea, VersionPagina,
)


def _autor(request):
    persona = getattr(request.user, "persona_equipo", None)
    return persona.nombre if persona else (request.user.get_short_name() or request.user.get_username())


class EnPapelera(admin.SimpleListFilter):
    title = _("papelera")
    parameter_name = "papelera"

    def lookups(self, request, model_admin):
        return [("no", _("Sin la papelera")), ("si", _("Solo la papelera"))]

    def queryset(self, request, qs):
        if self.value() == "si":
            return qs.filter(borrado_en__isnull=False)
        if self.value() in (None, "no"):
            return qs.filter(borrado_en__isnull=True)
        return qs

    def choices(self, changelist):  # «Sin la papelera» queda elegido por defecto
        for valor, texto in self.lookup_choices:
            yield {"selected": (self.value() or "no") == valor, "display": texto,
                   "query_string": changelist.get_query_string({self.parameter_name: valor})}


class ArchivoInline(GenericTabularInline):
    model = Archivo
    ct_field, ct_fk_field = "contenido_tipo", "objeto_id"
    fields = ("campo", "nombre", "url")
    extra = 0


class EquipoAdmin(admin.ModelAdmin):
    readonly_fields = ("creado", "creado_por", "editado", "editado_por", "borrado_en", "notion_id")
    actions = ["mandar_a_papelera", "restaurar", "borrar_definitivamente"]
    list_per_page = 100

    def get_list_filter(self, request):
        return (EnPapelera,) + tuple(super().get_list_filter(request))

    def save_model(self, request, obj, form, change):
        obj._autor = _autor(request)
        super().save_model(request, obj, form, change)

    def has_delete_permission(self, request, obj=None):
        return False  # se usa la papelera

    def get_actions(self, request):
        acciones = super().get_actions(request)
        if not request.user.is_superuser:
            acciones.pop("borrar_definitivamente", None)
        return acciones

    @admin.action(description=_("Mandar a la papelera"))
    def mandar_a_papelera(self, request, qs):
        for o in qs.filter(borrado_en__isnull=True):
            o.a_papelera(_autor(request))
        self.message_user(request, _("Listo: quedó en la papelera (se puede restaurar)."))

    @admin.action(description=_("Sacar de la papelera"))
    def restaurar(self, request, qs):
        for o in qs.filter(borrado_en__isnull=False):
            o.restaurar(_autor(request))
        self.message_user(request, _("Listo: restaurado."))

    @admin.action(description=_("Borrar definitivamente (no se puede deshacer)"))
    def borrar_definitivamente(self, request, qs):
        qs = qs.filter(borrado_en__isnull=False)
        n = qs.count()
        for o in qs:
            o._autor = _autor(request)
            o.delete()
        self.message_user(request, _("Borrados definitivamente: %d (solo los que estaban en la papelera).") % n,
                          messages.WARNING)


@admin.register(Marca)
class MarcaAdmin(admin.ModelAdmin):
    list_display = ("nombre", "slug", "activa", "orden")
    list_editable = ("activa", "orden")


@admin.register(Persona)
class PersonaAdmin(admin.ModelAdmin):
    list_display = ("nombre", "usuario", "activa")
    list_editable = ("activa",)


@admin.register(Tarea)
class TareaAdmin(EquipoAdmin):
    list_display = ("numero", "titulo", "estado", "responsable", "categoria", "prioridad", "fecha", "presupuesto",
                    "proyecto")
    list_display_links = ("numero", "titulo")
    list_editable = ("estado", "responsable", "fecha")
    list_filter = ("estado", "responsable", "categoria", "prioridad", "tipo", "origen")
    search_fields = ("titulo", "notas", "numero")
    date_hierarchy = "fecha"
    autocomplete_fields = ("proyecto", "brief")
    raw_id_fields = ("presupuesto",)


@admin.register(Proyecto)
class ProyectoAdmin(EquipoAdmin):
    list_display = ("numero", "titulo", "etapa", "marca", "responsable", "prioridad", "fecha_objetivo")
    list_display_links = ("numero", "titulo")
    list_editable = ("etapa",)
    list_filter = ("etapa", "marca", "responsable", "prioridad")
    search_fields = ("titulo", "objetivo", "cuerpo")
    autocomplete_fields = ("idea_origen",)


@admin.register(Idea)
class IdeaAdmin(EquipoAdmin):
    list_display = ("titulo", "estado", "tipo", "marca", "prioridad", "impacto", "esfuerzo", "propuesta_por",
                    "creado")
    list_editable = ("estado",)
    list_filter = ("estado", "tipo", "marca", "prioridad", "propuesta_por")
    search_fields = ("titulo", "notas", "cuerpo")


@admin.register(Lead)
class LeadAdmin(EquipoAdmin):
    list_display = ("nombre", "estado", "marca", "temperatura", "origen", "fecha_seguimiento", "proxima_accion")
    list_editable = ("estado", "temperatura")
    list_filter = ("estado", "marca", "temperatura", "origen", "rubro", "tipo")
    search_fields = ("nombre", "contacto", "notas", "proxima_accion")
    raw_id_fields = ("cliente",)


@admin.register(BriefPedido)
class BriefPedidoAdmin(EquipoAdmin):
    list_display = ("titulo", "presupuesto", "estado_notion", "marca", "fecha_entrega", "vendedor")
    list_filter = ("marca", "estado_notion", "material", "vendedor")
    search_fields = ("titulo", "que_quiere", "contacto", "presupuesto__id")
    raw_id_fields = ("presupuesto",)
    autocomplete_fields = ("lead",)
    inlines = [ArchivoInline]


class MaterialInline(admin.TabularInline):
    model = ProveedorMaterial
    fields = ("material", "categoria", "precio_unitario", "notas")
    extra = 0


@admin.register(Proveedor)
class ProveedorAdmin(EquipoAdmin):
    list_display = ("nombre", "categoria", "contacto", "marca")
    list_filter = ("categoria", "marca")
    search_fields = ("nombre", "contacto", "materiales__material")
    inlines = [MaterialInline]


@admin.register(FichaMarca)
class FichaMarcaAdmin(EquipoAdmin):
    list_display = ("nombre", "tipo_negocio", "marca")


@admin.register(FichaVidriera)
class FichaVidrieraAdmin(EquipoAdmin):
    list_display = ("nombre", "marca", "estado", "precio", "link_web")
    list_filter = ("estado", "marca")
    search_fields = ("nombre", "notas")
    raw_id_fields = ("producto",)
    inlines = [ArchivoInline]


@admin.register(Publicacion)
class PublicacionAdmin(EquipoAdmin):
    list_display = ("titulo", "fecha", "canal", "estado", "marca")
    list_editable = ("estado", "fecha")
    list_filter = ("estado", "canal", "marca")
    date_hierarchy = "fecha"
    search_fields = ("titulo", "notas")


@admin.register(ItemBacklog)
class ItemBacklogAdmin(EquipoAdmin):
    list_display = ("titulo", "estado", "tipo", "marca", "prioridad")
    list_editable = ("estado",)
    list_filter = ("estado", "tipo", "marca", "prioridad")
    search_fields = ("titulo", "notas")


@admin.register(RevisionSemanal)
class RevisionSemanalAdmin(EquipoAdmin):
    list_display = ("titulo", "ventas", "pedidos_entregados", "horas_produccion", "horas_ceo")


@admin.register(Bitacora)
class BitacoraAdmin(EquipoAdmin):
    list_display = ("titulo", "fecha", "mensajes")
    date_hierarchy = "fecha"
    search_fields = ("resumen", "decisiones", "pendientes", "alertas")


class VersionInline(admin.TabularInline):
    model = VersionPagina
    fields = ("creada", "autor")
    readonly_fields = fields
    extra = 0
    can_delete = False
    show_change_link = False


@admin.register(Pagina)
class PaginaAdmin(EquipoAdmin):
    list_display = ("titulo", "slug", "editado", "editado_por")
    inlines = [VersionInline]

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if "contenido" in form.changed_data or not change:
            VersionPagina.objects.create(pagina=obj, contenido=obj.contenido, autor=obj._autor)


@admin.register(Actividad)
class ActividadAdmin(admin.ModelAdmin):
    list_display = ("cuando", "autor", "accion", "modelo", "titulo")
    list_filter = ("accion", "modelo", "autor")
    search_fields = ("titulo",)
    date_hierarchy = "cuando"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

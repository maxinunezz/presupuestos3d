"""Admin de respaldo del kanban (la pantalla de todos los días es /kanban/). Acá nada se edita a mano salvo las
Personas (unir usuario y Telegram) y el Manual: las tarjetas, comentarios, adjuntos e historial son de solo lectura."""
from django.contrib import admin

from .models import Adjunto, Comentario, Evento, Pagina, Persona, Tarjeta, VersionPagina


class SoloLectura(admin.ModelAdmin):
    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Persona)
class PersonaAdmin(admin.ModelAdmin):
    list_display = ("nombre", "usuario", "telegram_id", "activa")
    list_editable = ("activa",)


class EventoInline(admin.TabularInline):
    model = Evento
    fields = ("cuando", "autor", "tipo", "texto")
    readonly_fields = fields
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Tarjeta)
class TarjetaAdmin(SoloLectura):
    list_display = ("codigo", "tipo", "presupuesto", "titulo", "etapa_vista", "estado_taller", "dueno", "archivada_en")
    list_filter = ("tipo", "etapa_vista", "estado_taller", "dueno")
    search_fields = ("numero", "titulo", "presupuesto__client_name", "presupuesto__id")
    inlines = [EventoInline]


@admin.register(Comentario)
class ComentarioAdmin(SoloLectura):
    list_display = ("tarjeta", "autor", "creado", "texto")
    search_fields = ("texto", "autor")


@admin.register(Adjunto)
class AdjuntoAdmin(SoloLectura):
    list_display = ("tarjeta", "nombre", "clase", "formato", "subido_por", "subido", "borrado_en")
    list_filter = ("clase", "formato")


@admin.register(Evento)
class EventoAdmin(SoloLectura):
    list_display = ("cuando", "tarjeta", "autor", "tipo", "texto")
    list_filter = ("tipo", "autor")
    date_hierarchy = "cuando"


class VersionInline(admin.TabularInline):
    model = VersionPagina
    fields = ("creada", "autor")
    readonly_fields = fields
    extra = 0
    can_delete = False


@admin.register(Pagina)
class PaginaAdmin(admin.ModelAdmin):
    list_display = ("titulo", "slug", "editada", "editada_por")
    readonly_fields = ("editada", "editada_por")
    inlines = [VersionInline]

    def save_model(self, request, obj, form, change):
        obj.editada_por = request.user.get_username()
        super().save_model(request, obj, form, change)
        if "contenido" in form.changed_data or not change:
            VersionPagina.objects.create(pagina=obj, contenido=obj.contenido, autor=obj.editada_por)

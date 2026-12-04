from django.contrib import admin

from .models import Cotizacion


@admin.register(Cotizacion)
class CotizacionAdmin(admin.ModelAdmin):
    list_display = ("fecha", "venta", "compra", "tipo", "actualizada_fuente")
    date_hierarchy = "fecha"

    def has_add_permission(self, request):
        return False  # la carga la tarea programada, no se escribe a mano

    def has_change_permission(self, request, obj=None):
        return False

from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class MonedaConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "moneda"
    verbose_name = _("Cotización del dólar")

    def ready(self):
        # Unidades (04/12/2026): en inglés, los campos que guardan gramos, kilos o centímetros se muestran y se cargan
        # en onzas, libras o pulgadas en TODO el admin (formularios, inlines y listados editables).
        from django.contrib.admin.options import BaseModelAdmin

        from .unidades import campo_formulario

        original = BaseModelAdmin.formfield_for_dbfield
        if getattr(original, "_p3d_unidades", False):
            return

        def formfield_for_dbfield(self, db_field, request, **kwargs):
            return campo_formulario(db_field, original(self, db_field, request, **kwargs))

        formfield_for_dbfield._p3d_unidades = True
        BaseModelAdmin.formfield_for_dbfield = formfield_for_dbfield

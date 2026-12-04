from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class MonedaConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "moneda"
    verbose_name = _("Cotización del dólar")

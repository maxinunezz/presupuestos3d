"""Cotización del dólar MEP: una por día hábil, tomada al abrir el mercado argentino (decisión del dueño, 04/12/2026).

Todo se guarda en pesos. La cotización solo sirve para MOSTRAR los montos en dólares cuando alguien usa el sistema
en inglés (ver moneda/servicios.py::mostrar).
"""
from django.db import models
from django.utils.translation import gettext_lazy as _


class Cotizacion(models.Model):
    fecha = models.DateField(_("Fecha"), unique=True, help_text=_("Día de mercado al que corresponde"))
    venta = models.DecimalField(_("Venta (pesos por dólar)"), max_digits=12, decimal_places=2)
    compra = models.DecimalField(_("Compra (pesos por dólar)"), max_digits=12, decimal_places=2, null=True, blank=True)
    tipo = models.CharField(_("Tipo"), max_length=20, default="MEP")
    fuente = models.CharField(_("Fuente"), max_length=120, blank=True)
    actualizada_fuente = models.DateTimeField(_("Hora de la fuente"), null=True, blank=True)
    creada = models.DateTimeField(_("Guardada"), auto_now_add=True)

    class Meta:
        verbose_name = _("Cotización del dólar")
        verbose_name_plural = _("Cotizaciones del dólar")
        ordering = ["-fecha"]

    def __str__(self):
        return f"{self.fecha:%d/%m/%Y} · 1 US$ = $ {self.venta} ({self.tipo})"

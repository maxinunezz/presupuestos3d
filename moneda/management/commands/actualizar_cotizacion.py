"""Trae la cotización del dólar MEP del día. Corre de lunes a viernes al abrir el mercado argentino (11:15 y, por si
falla, 11:45, 12:15 y 12:45). Si ya está la de hoy, no consulta de nuevo. Fines de semana no hace nada.

    python manage.py actualizar_cotizacion [--forzar]
"""
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from moneda.models import Cotizacion
from moneda.servicios import traer_cotizacion


class Command(BaseCommand):
    help = "Guarda la cotización del dólar MEP del día (una vez por día hábil)."

    def add_arguments(self, parser):
        parser.add_argument("--forzar", action="store_true", help="Consultar aunque sea fin de semana o ya esté la de hoy.")

    def handle(self, forzar=False, **kw):
        hoy = timezone.localdate()
        if not forzar and hoy.weekday() >= 5:
            self.stdout.write("Fin de semana: no hay mercado, se sigue usando la última cotización.")
            return
        if not forzar and Cotizacion.objects.filter(fecha=hoy).exists():
            self.stdout.write(f"Ya está la cotización de hoy ({hoy:%d/%m}).")
            return
        try:
            cot, _ = traer_cotizacion()
        except Exception as exc:  # noqa: BLE001 — la tarea tiene que avisar el error y salir con código distinto de 0
            raise CommandError(f"No pude traer la cotización: {exc}") from exc
        if cot.fecha != hoy:
            self.stdout.write(f"La fuente todavía informa la del {cot.fecha:%d/%m} (feriado o mercado sin abrir): "
                              f"1 US$ = $ {cot.venta}.")
        else:
            self.stdout.write(self.style.SUCCESS(f"Cotización MEP {cot.fecha:%d/%m}: 1 US$ = $ {cot.venta}."))

"""Limpieza del tablero (pedido del dueño, 04/12/2026): saca del kanban tarjetas de pedidos viejos SIN tocar el pedido.

No cambia el estado del pedido, ni el stock de filamentos o productos, ni pagos: solo archiva la tarjeta (deja de verse
en «Tareas» y en Inicio) y anota en su historial por qué. Si más adelante alguien mueve ese pedido (cambia de etapa),
la tarjeta vuelve sola al tablero (servicios.sincronizar).

    python manage.py archivar_pedidos --todos            # ensayo: lista lo que hay hoy en el tablero
    python manage.py archivar_pedidos --pedidos 46,47    # ensayo con pedidos puntuales (número de pedido)
    ... --guardar                                        # recién ahí archiva
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from equipo.models import Evento, Tarjeta

MOTIVO = "Se sacó del tablero: pedido viejo (limpieza del tablero). El pedido no se tocó; vuelve si cambia de etapa."


class Command(BaseCommand):
    help = "Archiva tarjetas de pedidos viejos del kanban sin tocar los pedidos ni el stock."

    def add_arguments(self, parser):
        parser.add_argument("--todos", action="store_true", help="Todas las tarjetas de pedido que hoy están en el tablero")
        parser.add_argument("--pedidos", default="", help="Números de pedido separados por coma")
        parser.add_argument("--guardar", action="store_true")

    def handle(self, todos, pedidos, guardar, **kw):
        qs = Tarjeta.objects.filter(tipo="pedido", archivada_en__isnull=True).select_related("presupuesto")
        if pedidos:
            try:
                nums = [int(x) for x in pedidos.replace(" ", "").split(",") if x]
            except ValueError:
                raise CommandError("--pedidos: números separados por coma, por ejemplo 46,47")
            qs = qs.filter(presupuesto_id__in=nums)
        elif not todos:
            raise CommandError("Decí cuáles: --todos o --pedidos 46,47")
        tarjetas = list(qs.order_by("presupuesto_id"))
        for t in tarjetas:
            p = t.presupuesto
            self.stdout.write(f"  {t.codigo}  pedido #{p.pk}  {p.client_name or 'Para stock'}  ({t.etapa_vista})")
        if not guardar:
            self.stdout.write(f"ENSAYO: {len(tarjetas)} tarjeta(s). No se guardó nada; agregá --guardar.")
            return
        ahora = timezone.now()
        with transaction.atomic():
            for t in tarjetas:
                t.archivada_en = ahora
                t.save(update_fields=["archivada_en", "actualizada"])
                Evento.objects.create(tarjeta=t, autor="Sistema", tipo=Evento.Tipo.CORRECCION, texto=MOTIVO)
        self.stdout.write(self.style.SUCCESS(f"Listo: {len(tarjetas)} tarjeta(s) archivadas. Pedidos y stock sin tocar."))

"""Renumera una sola vez la cola de cada máquina por antigüedad (08/12/2026).

Hasta hoy el número de orden de un trabajo nuevo era la cantidad de trabajos abiertos de su máquina; al terminarse
trabajos ese número se repetía o quedaba por debajo de trabajos más viejos, y un pedido nuevo se colaba delante de uno
aprobado antes. Desde el arreglo cada trabajo nuevo va al final; este comando ordena lo que ya estaba en cola: lo que
está Imprimiendo primero y después del más viejo al más nuevo (el planificador sigue poniendo antes la prioridad del
cliente). Cambia solo el número de orden, nunca la máquina ni el estado.

Sin --aplicar solo muestra cómo quedaría.
"""
from django.core.management.base import BaseCommand
from django.db import transaction

from production.models import Maquina, ProductionJob
from production.scheduler import persist_schedule


class Command(BaseCommand):
    help = "Renumera la cola de cada máquina por antigüedad (lo que imprime primero)."

    def add_arguments(self, parser):
        parser.add_argument("--aplicar", action="store_true", help="Guardar los cambios (sin esto, solo muestra).")

    def handle(self, *args, aplicar=False, **opts):
        cambios = 0
        with transaction.atomic():
            for m in Maquina.objects.order_by("name"):
                jobs = sorted(
                    ProductionJob.objects.filter(machine=m, status__in=[ProductionJob.Status.PENDING,
                                                                        ProductionJob.Status.PRINTING])
                    .select_related("presupuesto"),
                    key=lambda j: (j.status != ProductionJob.Status.PRINTING, j.id))
                if not jobs:
                    continue
                self.stdout.write(f"\n{m.name}")
                for nuevo, j in enumerate(jobs):
                    marca = "" if j.order == nuevo else f"   (antes {j.order})"
                    self.stdout.write(f"  {nuevo:>2}. trabajo {j.id} · pedido #{j.presupuesto_id} · "
                                      f"{j.get_status_display()}{marca}")
                    if j.order != nuevo:
                        cambios += 1
                        if aplicar:
                            ProductionJob.objects.filter(pk=j.pk).update(order=nuevo)
            if aplicar and cambios:
                persist_schedule()
        accion = "Guardados" if aplicar else "Se cambiarían"
        self.stdout.write(f"\n{accion}: {cambios} número(s) de orden.")

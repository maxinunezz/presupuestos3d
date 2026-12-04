"""El tablero se pone al día solo cuando cambia algo del pedido (estado, productos, diseño o cola de impresión).
Nunca rompe a quien guarda: si algo falla, se registra y lo corrige el control periódico (sincronizar_kanban)."""
import logging

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

log = logging.getLogger(__name__)
_pendientes = set()


def _programar(presupuesto_id):
    if not presupuesto_id or presupuesto_id in _pendientes:
        return
    _pendientes.add(presupuesto_id)

    def _correr():
        _pendientes.discard(presupuesto_id)
        from budgets.models import Presupuesto

        from .servicios import sincronizar
        try:
            p = Presupuesto.objects.filter(pk=presupuesto_id).first()
            if p:
                sincronizar(p)
        except Exception:
            log.exception("Kanban: no pude sincronizar el pedido #%s (lo corrige el control periódico)", presupuesto_id)

    transaction.on_commit(_correr)


@receiver(post_save, sender="budgets.Presupuesto")
def _presupuesto(sender, instance, **kw):
    _programar(instance.pk)


@receiver(post_save, sender="budgets.PresupuestoItem")
def _item(sender, instance, **kw):
    _programar(instance.presupuesto_id)


@receiver(post_save, sender="production.ProductionJob")
def _trabajo(sender, instance, **kw):
    _programar(instance.presupuesto_id)


@receiver(post_save, sender="budgets.Producto")
def _producto(sender, instance, **kw):
    from budgets.models import Presupuesto
    for pid in Presupuesto.objects.filter(items__producto=instance, status__in=["APPROVED", "IN_PRODUCTION"]
                                          ).values_list("pk", flat=True).distinct():
        _programar(pid)

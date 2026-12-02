"""Registro de cambios (Actividad) para todos los modelos de Equipo.

Quien hace el cambio se pasa con `obj._autor = "Lucas"` antes de `save()` (lo hacen el admin, la API y la copia
de datos). La copia de datos desde Notion pone `obj._sin_actividad = True` para no llenar el registro."""

from datetime import date, datetime
from decimal import Decimal

from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from .models import Actividad, EquipoBase

IGNORAR = {"editado", "editado_por", "creado", "creado_por"}


def _valor(v):
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return str(v)
    return v


def _foto(obj):
    out = {}
    for f in obj._meta.concrete_fields:
        if f.name in IGNORAR or f.name == "id":
            continue
        out[f.name] = _valor(getattr(obj, f.attname))
    return out


@receiver(pre_save)
def _antes(sender, instance, **kwargs):
    if not isinstance(instance, EquipoBase):
        return
    if instance.pk:
        previo = type(instance).todos.filter(pk=instance.pk).first()
        instance._foto_previa = _foto(previo) if previo else None
    else:
        instance._foto_previa = None
    autor = getattr(instance, "_autor", "") or ""
    if autor:
        instance.editado_por = autor[:60]
        if not instance.pk and not instance.creado_por:
            instance.creado_por = autor[:60]


@receiver(post_save)
def _despues(sender, instance, created, **kwargs):
    if not isinstance(instance, EquipoBase) or getattr(instance, "_sin_actividad", False):
        return
    previa, ahora = getattr(instance, "_foto_previa", None), _foto(instance)
    if created or previa is None:
        accion, cambios = Actividad.Accion.ALTA, {}
    else:
        cambios = {k: [previa.get(k), v] for k, v in ahora.items() if previa.get(k) != v}
        if not cambios:
            return
        if "borrado_en" in cambios:
            accion = Actividad.Accion.RESTAURADO if ahora["borrado_en"] is None else Actividad.Accion.PAPELERA
        else:
            accion = Actividad.Accion.CAMBIO
    Actividad.objects.create(modelo=sender.__name__, objeto_id=instance.pk, titulo=str(instance)[:300],
                             accion=accion, autor=(getattr(instance, "_autor", "") or "")[:60], cambios=cambios)


@receiver(post_delete)
def _borrado(sender, instance, **kwargs):
    if not isinstance(instance, EquipoBase):
        return
    Actividad.objects.create(modelo=sender.__name__, objeto_id=instance.pk, titulo=str(instance)[:300],
                             accion=Actividad.Accion.BORRADO, autor=(getattr(instance, "_autor", "") or "")[:60])

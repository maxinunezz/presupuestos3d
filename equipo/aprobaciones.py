"""Pedidos con aprobación de Lucas (04/12/2026).

Quien tiene «equipo.pedir_aprobacion» (Dana) puede confirmar pedidos, marcar diseño listo y cambiar el estado de un
pedido o la etapa de diseño de un producto, pero nada de eso se hace al toque: queda una Solicitud «esperando a
Lucas». Lucas la aprueba o rechaza:
- por Telegram: presupuestos3d se la pasa a Roque (POST {ROQUE_CHAT_URL}/aprobacion/) y Roque usa su circuito de
  aprobaciones de siempre (Lucas en dos pasos; IT como suplente a las 12 h). Al decidir, Roque llama a
  /api/equipo/solicitudes/<id>/resolver/;
- o desde Inicio en presupuestos3d (bloque «Para aprobar»). Ahí se le avisa a Roque para que saque los botones.
Al aprobarse se hace con los controles de siempre (seña, diseño, stock): si un control no deja, queda «fallo» con el
motivo y se avisa.
"""
import logging

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import servicios
from .models import Evento, Persona, Solicitud

log = logging.getLogger(__name__)


def con_aprobacion(user):
    """Lo que esta persona confirma/cambia necesita la aprobación de Lucas (aunque tenga permisos en el admin).
    Quien es de Dirección (Lucas) nunca queda «con aprobación», aunque le den ese permiso por error (05/12/2026: un
    grupo compartido con todos los permisos dejó a Lucas pidiéndose aprobación a sí mismo)."""
    if not servicios.puede(user, "equipo.pedir_aprobacion"):
        return False
    return not user.groups.filter(name="Dirección").exists()


def necesita_ok_de_lucas(user, anterior, nuevo):
    """Un cambio de estado de un pedido que tiene que aprobar Lucas (04/12/2026): todo lo de Dana, y de cualquier otro
    (menos Lucas) el pase de Borrador/Enviado a producción. El único filtro para producir es el OK de Lucas."""
    from budgets.models import Presupuesto
    S = Presupuesto.Status
    if con_aprobacion(user):
        return True
    a_produccion = anterior in (S.DRAFT, S.SENT) and nuevo in (S.APPROVED, S.IN_PRODUCTION, S.POST_PRINT, S.READY,
                                                                  S.COMPLETED)
    return a_produccion and not puede_aprobar(user)


def puede_aprobar(user):
    return servicios.puede(user, "equipo.confirmar_pedido") and not con_aprobacion(user)


def pendiente(tarjeta=None, presupuesto=None, producto=None, accion=None):
    qs = Solicitud.objects.filter(estado=Solicitud.Estado.PENDIENTE)
    if tarjeta is not None:
        qs = qs.filter(tarjeta=tarjeta)
    if presupuesto is not None:
        qs = qs.filter(presupuesto=presupuesto)
    if producto is not None:
        qs = qs.filter(producto=producto)
    if accion:
        qs = qs.filter(accion=accion)
    return qs.first()


def _efecto(s):
    if s.accion == Solicitud.Accion.CONFIRMAR:
        return ("Se confirma el pedido: descuenta material, arma la cola de impresión y fija la entrega (aunque falte la "
                "seña: en ese caso la tarjeta queda marcada en rojo).")
    if s.accion == Solicitud.Accion.DISENO_LISTO:
        return "Cierra el diseño y el precio de los productos que esperan; las piezas entran a la cola de impresión."
    if s.accion == Solicitud.Accion.PRODUCTO_ETAPA:
        return "Cambia la etapa de diseño del producto (si pasa a «Diseño listo», sus pedidos pueden entrar a la cola)."
    return "Cambia el estado del pedido con los mismos controles que el admin (seña, stock y cola)."


def pedir(user, accion, tarjeta=None, presupuesto=None, producto=None, **parametros):
    """Crea la solicitud (o devuelve la que ya estaba esperando) y se la manda a Lucas por Roque."""
    previa = pendiente(tarjeta=tarjeta, presupuesto=presupuesto if tarjeta is None else None,
                       producto=producto, accion=accion)
    if previa:
        return previa, False
    quien = servicios.nombre_de(user)
    s = Solicitud.objects.create(accion=accion, tarjeta=tarjeta, presupuesto=presupuesto or getattr(tarjeta, "presupuesto", None),
                                 producto=producto, parametros=parametros, pidio=user, pidio_nombre=quien)
    if s.tarjeta_id:
        Evento.objects.create(tarjeta=s.tarjeta, autor=quien, tipo=Evento.Tipo.ACCION,
                              texto=f"Pidió aprobación a Lucas: {s.titulo}")
    _a_roque(s)
    return s, True


def _a_roque(s):
    if not (settings.ROQUE_CHAT_URL and settings.ROQUE_CHAT_TOKEN):
        return
    yo = Persona.objects.filter(usuario=s.pidio).first() if s.pidio_id else None
    datos = {"solicitud_id": s.pk, "nombre": (yo.nombre if yo else s.pidio_nombre),
             "telegram_id": (yo.telegram_id if yo and yo.telegram_id else ""), "presupuesto_id": s.presupuesto_id or "",
             "titulo": s.titulo, "efecto": _efecto(s)}
    try:
        r = requests.post(f"{settings.ROQUE_CHAT_URL}/aprobacion/", data=datos, timeout=30,
                          headers={"X-Roque-Chat-Token": settings.ROQUE_CHAT_TOKEN})
        if r.ok:
            s.roque_operacion = (r.json() or {}).get("operacion_id")
            s.save(update_fields=["roque_operacion"])
    except (requests.RequestException, ValueError):
        log.exception("Aprobaciones: no pude pasarle la solicitud %s a Roque (Lucas la ve igual en Inicio)", s.pk)


def _cerrar_en_roque(s):
    if not (s.roque_operacion and settings.ROQUE_CHAT_URL and settings.ROQUE_CHAT_TOKEN):
        return
    try:
        requests.post(f"{settings.ROQUE_CHAT_URL}/aprobacion/cerrar/", timeout=20,
                      data={"operacion_id": s.roque_operacion, "estado": s.estado, "quien": s.resuelta_por,
                            "resultado": s.resultado[:300]},
                      headers={"X-Roque-Chat-Token": settings.ROQUE_CHAT_TOKEN})
    except requests.RequestException:
        log.exception("Aprobaciones: no pude avisarle a Roque que se resolvió la solicitud %s", s.pk)


def cambiar_estado(p, nuevo, quien):
    """Cambiar el estado de un pedido como lo hace el admin (seña, fechas, cola y stock), fuera del admin."""
    from budgets.models import Presupuesto

    S = Presupuesto.Status
    anterior = p.status
    if nuevo == anterior:
        return f"El pedido ya estaba «{p.get_status_display()}»."
    if nuevo not in S.values:
        raise servicios.NoSePuede("Estado desconocido.")
    with transaction.atomic():
        p.status = nuevo
        p.save()
        p.apply_status_change(anterior)
    p.refresh_from_db()
    servicios.sincronizar(p, autor=quien)
    return f"El pedido #{p.pk} pasó a «{p.get_status_display()}»."


def _hacer(s, quien):
    if s.accion in (Solicitud.Accion.CONFIRMAR, Solicitud.Accion.DISENO_LISTO):
        if not s.tarjeta_id:
            raise servicios.NoSePuede("La solicitud no tiene tarjeta.")
        return servicios.hacer(s.tarjeta, s.accion, quien)
    if s.accion == Solicitud.Accion.ESTADO:
        return cambiar_estado(s.presupuesto, s.parametros["estado"], quien)
    if s.accion == Solicitud.Accion.PRODUCTO_ETAPA:
        pr = s.producto
        pr.estado_diseno = s.parametros["etapa"]
        pr.save()  # las tarjetas de sus pedidos se ponen al día solas (equipo.signals)
        extra = ""
        if pr.estado_diseno == "LISTO" and not pr.presupuesto_items.exists():
            extra = " No tiene presupuesto: cargalo para que aparezca en Producción."
        return f"«{pr.name}» pasó a «{pr.get_estado_diseno_display()}».{extra}"
    raise servicios.NoSePuede("Acción desconocida.")


def resolver(s, aprobar, quien, avisar_roque=True):
    """Lucas (o IT suplente) decidió. Devuelve el texto de lo que pasó."""
    with transaction.atomic():
        s = Solicitud.objects.select_for_update().get(pk=s.pk)
        if s.estado != Solicitud.Estado.PENDIENTE:
            return f"Ya estaba resuelta: {s.get_estado_display().lower()}."
        s.resuelta_en, s.resuelta_por = timezone.now(), quien[:60]
        if not aprobar:
            s.estado, s.resultado = Solicitud.Estado.RECHAZADA, f"{quien} no lo aprobó."
        else:
            try:
                hecho = _hacer(s, f"{quien} (pedido de {s.pidio_nombre})")
                s.estado, s.resultado = Solicitud.Estado.APROBADA, hecho
            except servicios.NoSePuede as exc:
                s.estado, s.resultado = Solicitud.Estado.FALLO, f"Se aprobó, pero no se pudo: {exc}"
        s.save()
    if s.tarjeta_id:
        Evento.objects.create(tarjeta=s.tarjeta, autor=quien, tipo=Evento.Tipo.ACCION,
                              texto=f"{s.get_estado_display()}: {s.titulo}. {s.resultado}"[:500])
    if avisar_roque:
        _cerrar_en_roque(s)
    return s.resultado

"""Roque IA: el chat privado de cada persona con Roque, el mismo que tiene por Telegram.

presupuestos3d no habla con la IA: le pasa a Roque (ROQUE_CHAT_URL, clave ROQUE_CHAT_TOKEN) quién escribe — el
Telegram de la Persona unida al usuario logueado — y Roque responde como si el mensaje viniera de Telegram, con los
mismos permisos, aprobaciones y Deshacer. Roque guarda la conversación; acá solo se muestra.

El navegador nunca ve la clave de Roque: todo pasa por estas vistas (que exigen estar logueado).
"""
import logging

import requests
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_POST

from .models import Persona

log = logging.getLogger(__name__)


def _yo(request):
    p = Persona.de_usuario(request.user)
    return p if p and p.telegram_id else None


def _configurado():
    return bool(settings.ROQUE_CHAT_URL and settings.ROQUE_CHAT_TOKEN)


def _llamar(metodo, ruta, **kw):
    r = requests.request(metodo, f"{settings.ROQUE_CHAT_URL}/{ruta}", timeout=90,
                         headers={"X-Roque-Chat-Token": settings.ROQUE_CHAT_TOKEN}, **kw)
    r.raise_for_status()
    return r.json()


def _mensajes(persona, desde=None):
    datos = _llamar("GET", "mensajes/", params={"telegram_id": persona.telegram_id, **({"desde": desde} if desde else {})})
    out = []
    for m in datos.get("mensajes", []):
        m["cuando"] = parse_datetime(m.get("cuando") or "")
        out.append(m)
    return out


def contexto(request):
    yo = _yo(request)
    if not _configurado():
        return {"chat_estado": "sin_config", "mensajes": []}
    if not yo:
        return {"chat_estado": "sin_telegram", "mensajes": []}
    # La conversación no se pide acá: Roque puede tardar (si estaba dormido, varios segundos) y la página tiene que
    # abrir al toque. La trae el navegador apenas carga (/roque/mensajes/?primera=1).
    return {"chat_estado": "ok"}


def _parcial(request, mensajes, error=""):
    return render(request, "equipo/parciales/_mensajes.html", {"mensajes": mensajes, "error": error})


@login_required
def mensajes(request):
    yo = _yo(request)
    if not (_configurado() and yo):
        return HttpResponse(status=204)
    try:
        return _parcial(request, _mensajes(yo, request.GET.get("desde")))
    except (requests.RequestException, ValueError):
        if request.GET.get("primera"):  # en la primera carga se avisa; en las siguientes se deja lo que ya se ve
            log.exception("Roque IA: no pude leer la conversación")
            return _parcial(request, [], error="No me pude conectar con Roque. Probá en un rato.")
        return HttpResponse(status=204)


@login_required
@require_POST
def enviar(request):
    yo = _yo(request)
    texto = (request.POST.get("texto") or "").strip()
    archivo = request.FILES.get("archivo")
    if not (_configurado() and yo) or not (texto or archivo):
        return HttpResponse(status=204)
    try:
        files = {"archivo": (archivo.name, archivo.read(), archivo.content_type)} if archivo else None
        datos = _llamar("POST", "enviar/", data={"telegram_id": yo.telegram_id, "texto": texto,
                                                 "audio": request.POST.get("audio", "")}, files=files)
        return _parcial(request, [{**m, "cuando": parse_datetime(m.get("cuando") or "")}
                                  for m in datos.get("mensajes", [])])
    except (requests.RequestException, ValueError):
        log.exception("Roque IA: no pude mandar el mensaje")
        return _parcial(request, [], error="No le llegó a Roque. Probá de nuevo.")


@login_required
@require_POST
def boton(request):
    yo = _yo(request)
    if not (_configurado() and yo):
        return HttpResponse(status=204)
    try:
        datos = _llamar("POST", "boton/", data={"telegram_id": yo.telegram_id, "data": request.POST.get("data", ""),
                                                "mensaje": request.POST.get("mensaje", "")})
        return _parcial(request, [{**m, "cuando": parse_datetime(m.get("cuando") or "")}
                                  for m in datos.get("mensajes", [])])
    except (requests.RequestException, ValueError):
        return _parcial(request, [], error="No le llegó a Roque. Probá de nuevo.")


# ---------------------------------------------------------------- Registro (04/12/2026)

def es_ceo(user):
    """El registro completo (lo de todos) es solo para el CEO: grupo Dirección. El resto ve lo suyo."""
    return bool(user and user.is_authenticated and user.groups.filter(name="Dirección").exists())


def contexto_registro(request):
    yo = _yo(request)
    if not _configurado():
        return {"chat_estado": "sin_config"}
    if not yo and not es_ceo(request.user):
        return {"chat_estado": "sin_telegram"}
    return {"chat_estado": "ok", "ve_todo": es_ceo(request.user)}


@login_required
def registro_datos(request):
    yo, todos = _yo(request), es_ceo(request.user)
    if not _configurado() or not (yo or todos):
        return HttpResponse(status=204)
    try:
        datos = _llamar("GET", "registro/", params={"telegram_id": yo.telegram_id if yo else 0,
                                                    **({"todos": "1"} if todos else {})})
    except (requests.RequestException, ValueError):
        log.exception("Roque IA: no pude leer el registro")
        return render(request, "equipo/parciales/_registro.html", {"error": "No me pude conectar con Roque. Probá en un rato."})
    filas = datos.get("registro", [])
    for f in filas:
        f["cuando"] = parse_datetime(f.get("cuando") or "")
    quien, tipo = request.GET.get("quien", ""), request.GET.get("tipo", "")
    personas = sorted({f["quien"] for f in filas})
    tipos = sorted({f["tipo"] for f in filas})
    if quien:
        filas = [f for f in filas if f["quien"] == quien]
    if tipo:
        filas = [f for f in filas if f["tipo"] == tipo]
    return render(request, "equipo/parciales/_registro.html", {
        "filas": filas, "personas": personas, "tipos": tipos, "quien": quien, "tipo": tipo, "ve_todo": todos})


# ---------------------------------------------------------------- Calendario (05/12/2026)
# La agenda de Google de cada uno (la guarda y la lee Roque, presupuestos3d no guarda nada de Google) más las tarjetas
# del kanban a su nombre con fecha (solo se muestran acá, no se escriben en Google). Privado: cada uno ve lo suyo.

def contexto_calendario(request):
    yo = _yo(request)
    if not _configurado():
        return {"chat_estado": "sin_config"}
    if not yo:
        return {"chat_estado": "sin_telegram"}
    return {"chat_estado": "ok"}


def _rango(request):
    from datetime import date, timedelta

    from django.utils import timezone

    hoy = timezone.localdate()
    vista = "mes" if request.GET.get("vista") == "mes" else "semana"
    try:
        base = date.fromisoformat(request.GET.get("desde") or "")
    except ValueError:
        base = hoy
    if vista == "semana":
        return vista, base, base, base + timedelta(days=6), hoy
    primero = base.replace(day=1)
    inicio = primero - timedelta(days=primero.weekday())           # desde el lunes de la primera semana
    siguiente = (primero + timedelta(days=32)).replace(day=1)
    fin = siguiente - timedelta(days=1)
    fin = fin + timedelta(days=6 - fin.weekday())                  # hasta el domingo de la última semana
    return vista, primero, inicio, fin, hoy


def _tarjetas_con_fecha(request, inicio, fin):
    """Las tarjetas del kanban a nombre de quien mira, con fecha en el rango (entregas de pedidos y tareas)."""
    from django.utils import timezone

    from . import etapas
    from .models import Tarjeta

    yo = Persona.de_usuario(request.user)
    if not yo:
        return []
    out = []
    for t in (Tarjeta.objects.filter(dueno=yo, archivada_en__isnull=True).select_related("presupuesto")):
        if t.tipo == Tarjeta.Tipo.PEDIDO:
            p = t.presupuesto
            if not p or not p.due_date or t.etapa_vista in ("entregado", "cancelado"):
                continue
            dia, titulo = timezone.localtime(p.due_date).date(), f"Entrega #{p.pk} · {p.client_name}"
            color = t.etapa_vista or "confirmar"
        else:
            if not t.fecha or t.estado_taller == "hecha":
                continue
            dia, titulo, color = t.fecha, t.titulo, "diseno"
        if inicio <= dia <= fin:
            out.append({"dia": dia, "hora": "", "titulo": titulo, "tipo": "kanban", "codigo": t.codigo, "color": color,
                        "nombre_etapa": etapas.NOMBRE.get(t.etapa_vista, "") if t.tipo == "pedido" else ""})
    return out


@login_required
def calendario_datos(request):
    from datetime import timedelta

    from django.utils.dateparse import parse_date

    yo = _yo(request)
    vista, base, inicio, fin, hoy = _rango(request)
    items, conectado, error = [], True, ""
    if _configurado() and yo:
        try:
            datos = _llamar("GET", "calendario/", params={"telegram_id": yo.telegram_id, "desde": inicio.isoformat(),
                                                          "hasta": (fin + timedelta(days=1)).isoformat()})
            conectado = datos.get("conectado", False)
            for ev in datos.get("eventos", []):
                ini = ev.get("inicio") or ""
                cuando = parse_datetime(ini) if "T" in ini else None
                dia = timezone_local(cuando).date() if cuando else parse_date(ini[:10])
                if not dia:
                    continue
                items.append({"dia": dia, "hora": timezone_local(cuando).strftime("%H:%M") if cuando else "",
                              "titulo": ev.get("titulo", ""), "tipo": "recordatorio" if ev.get("recordatorio") else "google",
                              "evento_id": ev.get("id", ""), "link": ev.get("link", ""), "lugar": ev.get("lugar", "")})
        except (requests.RequestException, ValueError):
            log.exception("Roque AI: no pude leer el calendario")
            error = "No me pude conectar con Roque para traer tu agenda. Probá en un rato."
    items += _tarjetas_con_fecha(request, inicio, fin)
    dias = []
    d = inicio
    while d <= fin:
        del_dia = sorted((i for i in items if i["dia"] == d), key=lambda i: (i["hora"] == "", i["hora"]))
        dias.append({"fecha": d, "items": del_dia, "es_hoy": d == hoy, "otro_mes": vista == "mes" and d.month != base.month})
        d += timedelta(days=1)
    paso = timedelta(days=7) if vista == "semana" else None
    if vista == "semana":
        anterior, siguiente = base - paso, base + paso
    else:
        anterior = (base - timedelta(days=1)).replace(day=1)
        siguiente = (base + timedelta(days=32)).replace(day=1)
    return render(request, "equipo/parciales/_calendario.html", {
        "vista": vista, "dias": dias, "base": base, "anterior": anterior, "siguiente": siguiente, "hoy": hoy,
        "conectado": conectado, "error": error, "semanas": [dias[i:i + 7] for i in range(0, len(dias), 7)]})


def timezone_local(dt):
    from django.utils import timezone

    return timezone.localtime(dt) if dt and timezone.is_aware(dt) else dt


@login_required
@require_POST
def calendario_nuevo(request):
    from .views import _aviso

    yo = _yo(request)
    if not (_configurado() and yo):
        return HttpResponse(_aviso("Tu usuario no está unido a Telegram: pedíselo a IT.", error=True))
    datos = {"telegram_id": yo.telegram_id, "titulo": (request.POST.get("titulo") or "").strip()[:300],
             "fecha": request.POST.get("fecha") or "", "hora": request.POST.get("hora") or "",
             "aviso_min": request.POST.get("aviso_min") or "0"}
    if not datos["titulo"] or not datos["fecha"]:
        return HttpResponse(_aviso("Poné qué y para cuándo.", error=True))
    try:
        r = _llamar("POST", "calendario/", data=datos)
    except (requests.RequestException, ValueError):
        log.exception("Roque AI: no pude crear el recordatorio")
        return HttpResponse(_aviso("No le llegó a Roque. Probá de nuevo.", error=True))
    if not r.get("conectado", True) or not r.get("ok"):
        return HttpResponse(_aviso(r.get("error") or "Conectá tu Google: escribile /google a Roque.", error=True))
    resp = HttpResponse(_aviso("Anotado en tu Google Calendar. Roque te avisa por Telegram a la hora."))
    resp["HX-Trigger"] = "calendario-cambio"
    return resp


@login_required
@require_POST
def calendario_borrar(request):
    from .views import _aviso

    yo = _yo(request)
    if not (_configurado() and yo):
        return HttpResponse(status=204)
    try:
        r = _llamar("POST", "calendario/borrar/", data={"telegram_id": yo.telegram_id,
                                                        "evento_id": request.POST.get("evento_id", "")})
    except (requests.RequestException, ValueError):
        return HttpResponse(_aviso("No se pudo borrar. Probá de nuevo.", error=True))
    resp = HttpResponse(_aviso("Recordatorio borrado." if r.get("ok") else (r.get("error") or "No se pudo borrar."),
                               error=not r.get("ok")))
    resp["HX-Trigger"] = "calendario-cambio, recordatorios-cambio"  # sirve igual desde el calendario y desde la ficha
    return resp


# ---------------------------------------------------------------- Recordatorios de una tarjeta (08/12/2026)
# Desde la ficha del kanban/taller: «acordame de esta tarjeta» el día y la hora que elijas, con una observación. Se anota
# SOLO en el Google Calendar de quien lo crea (lo guarda Roque, como el resto del calendario) y Roque le avisa por
# Telegram con el link a la tarjeta. Cada uno ve en la ficha solo los suyos: nada de la agenda personal es visible
# para los demás (regla del 02/12: el calendario de cada socio no sale de su calendario).

def _parcial_recordatorios(request, codigo, **ctx):
    return render(request, "equipo/parciales/_recordatorios.html", {"codigo": codigo, **ctx})


@login_required
def recordatorios_tarjeta(request, codigo):
    from .views import _tarjeta_por_codigo

    t = _tarjeta_por_codigo(codigo)
    yo = _yo(request)
    if not _configurado():
        return _parcial_recordatorios(request, t.codigo, estado="sin_config")
    if not yo:
        return _parcial_recordatorios(request, t.codigo, estado="sin_telegram")
    try:
        datos = _llamar("GET", "calendario/", params={"telegram_id": yo.telegram_id, "tarjeta": t.codigo})
    except (requests.RequestException, ValueError):
        log.exception("Roque AI: no pude leer los recordatorios de %s", t.codigo)
        return _parcial_recordatorios(request, t.codigo, estado="error")
    if not datos.get("conectado", False):
        return _parcial_recordatorios(request, t.codigo, estado="sin_google")
    lista = []
    for x in datos.get("recordatorios", []):
        cuando = timezone_local(parse_datetime(x.get("cuando") or ""))
        if cuando:
            lista.append({**x, "cuando": cuando})
    return _parcial_recordatorios(request, t.codigo, estado="ok", recordatorios=lista)


@login_required
@require_POST
def recordatorio_nuevo(request, codigo):
    from .views import Vista, _aviso, _tarjeta_por_codigo

    t = _tarjeta_por_codigo(codigo)
    yo = _yo(request)
    if not (_configurado() and yo):
        return HttpResponse(_aviso("Tu usuario no está unido a Telegram: pedíselo a IT.", error=True))
    fecha = request.POST.get("fecha") or ""
    if not fecha:
        return HttpResponse(_aviso("Elegí el día del recordatorio.", error=True))
    v = Vista(t, request.user)
    titulo = f"{t.codigo} · {v.titulo}" + (f" — {v.cliente}" if v.cliente else "")
    datos = {"telegram_id": yo.telegram_id, "titulo": titulo[:300], "fecha": fecha,
             "hora": request.POST.get("hora") or "", "aviso_min": request.POST.get("aviso_min") or "0",
             "observacion": (request.POST.get("observacion") or "").strip()[:1000],
             "tarjeta": t.codigo, "link": request.build_absolute_uri(f"/kanban/{t.codigo}/")}
    try:
        r = _llamar("POST", "calendario/", data=datos)
    except (requests.RequestException, ValueError):
        log.exception("Roque AI: no pude crear el recordatorio de %s", t.codigo)
        return HttpResponse(_aviso("No le llegó a Roque. Probá de nuevo.", error=True))
    if not r.get("conectado", True) or not r.get("ok"):
        return HttpResponse(_aviso(r.get("error") or "Conectá tu Google: escribile /google a Roque.", error=True))
    resp = HttpResponse(_aviso("Anotado en tu Google Calendar. Roque te avisa por Telegram."))
    resp["HX-Trigger"] = "recordatorios-cambio"
    return resp

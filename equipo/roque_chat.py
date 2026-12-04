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

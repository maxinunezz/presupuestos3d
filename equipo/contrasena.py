"""«Olvidé mi contraseña» (12/2026): Roque le manda por Telegram un código de 6 números a la persona.

1. /entrar/olvide/  → ponés tu usuario. Si está unido a un Telegram (Persona.telegram_id), Roque te manda el código.
   La pantalla responde siempre lo mismo, exista o no el usuario, para que nadie pueda adivinar usuarios.
2. /entrar/nueva/   → ponés el código y la contraseña nueva dos veces (mismas reglas de contraseña de siempre).
   El código vence a los 10 minutos, sirve una vez y se bloquea a los 5 intentos; como mucho 3 códigos por hora.
3. Roque avisa por Telegram que la contraseña cambió. Sin Telegram unido: la cambia IT a mano, como antes.
"""
import logging
import secrets

import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.hashers import check_password, make_password
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _

from .models import CodigoContrasena, Persona

log = logging.getLogger(__name__)
SESION = "p3d_olvide_usuario"


def _avisar(telegram_id, texto):
    """Mensaje privado de Roque que no queda en la conversación de Roque IA (POST /chat/avisar/)."""
    if not (settings.ROQUE_CHAT_URL and settings.ROQUE_CHAT_TOKEN):
        return False
    try:
        r = requests.post(f"{settings.ROQUE_CHAT_URL}/avisar/", data={"telegram_id": telegram_id, "texto": texto},
                          headers={"X-Roque-Chat-Token": settings.ROQUE_CHAT_TOKEN}, timeout=30)
        return r.ok
    except requests.RequestException:
        log.exception("Olvidé mi contraseña: no pude hablar con Roque")
        return False


def _telegram(user):
    p = Persona.objects.filter(usuario=user, activa=True).exclude(telegram_id=None).first()
    return p.telegram_id if p else None


def olvide(request):
    if request.method == "POST":
        nombre = (request.POST.get("username") or "").strip()[:150]
        request.session[SESION] = nombre
        user = get_user_model().objects.filter(username__iexact=nombre, is_active=True).first() if nombre else None
        tid = _telegram(user) if user else None
        hace_una_hora = timezone.now() - timezone.timedelta(hours=1)
        if tid and user.codigos_contrasena.filter(creado__gte=hace_una_hora).count() < CodigoContrasena.MAX_POR_HORA:
            codigo = f"{secrets.randbelow(10**6):06d}"
            user.codigos_contrasena.filter(usado=False).update(usado=True)  # vale solo el último
            CodigoContrasena.objects.create(usuario=user, codigo=make_password(codigo))
            _avisar(tid, f"🔑 Tu código para cambiar la contraseña de presupuestos3d es {codigo}\n"
                         f"Vence en {CodigoContrasena.VENCE_MINUTOS} minutos. Si no lo pediste vos, ignoralo y avisale a IT.")
        return redirect("contrasena_nueva")
    return render(request, "equipo/olvide.html")


def nueva(request):
    nombre = request.session.get(SESION)
    if not nombre:
        return redirect("contrasena_olvide")
    user = get_user_model().objects.filter(username__iexact=nombre, is_active=True).first()
    error, form = "", None
    if request.method == "POST":
        cod = user.codigos_contrasena.filter(usado=False).first() if user else None
        escrito = (request.POST.get("codigo") or "").strip().replace(" ", "")
        if not cod or not cod.vigente:
            error = _("El código venció o ya no sirve. Pedí uno nuevo.")
        elif not check_password(escrito, cod.codigo):
            cod.intentos += 1
            cod.save(update_fields=["intentos"])
            error = (_("El código no es correcto.") if cod.intentos < CodigoContrasena.MAX_INTENTOS
                     else _("Demasiados intentos. Pedí un código nuevo."))
        else:
            form = SetPasswordForm(user, request.POST)
            if form.is_valid():
                form.save()
                cod.usado = True
                cod.save(update_fields=["usado"])
                del request.session[SESION]
                tid = _telegram(user)
                if tid:
                    _avisar(tid, "✅ Cambiaste tu contraseña de presupuestos3d. Si no fuiste vos, avisale a IT ya mismo.")
                return redirect("/entrar/?cambiada=1")
    return render(request, "equipo/contrasena_nueva.html", {"error": error, "form": form, "usuario": nombre})

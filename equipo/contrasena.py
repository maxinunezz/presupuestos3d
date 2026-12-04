"""«Olvidé mi contraseña» (12/2026): Roque le manda por Telegram un código de 6 números a la persona.

1. /entrar/olvide/  → ponés tu usuario, tu mail o tu nombre del equipo («Maxi»). El código va a tu mail (Resend, el
   mismo de la tienda) y, si tenés Telegram unido, también por Roque. La pantalla responde siempre lo mismo, exista o
   no el usuario, para que nadie pueda adivinar usuarios ni mails.
2. /entrar/nueva/   → primero el código; recién si está bien, la contraseña nueva dos veces (mismas reglas de siempre).
   El código vence a los 10 minutos, sirve una vez y se bloquea a los 5 intentos; como mucho 3 códigos por hora.
3. Se avisa por mail y por Telegram que la contraseña cambió. Sin mail ni Telegram: la cambia IT a mano, como antes.
"""
import logging
import secrets

import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.hashers import check_password, make_password
from django.core.mail import send_mail
from django.db.models import Q
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _

from .models import CodigoContrasena, Persona

log = logging.getLogger(__name__)
SESION = "p3d_olvide_usuario"
VERIFICADO = "p3d_olvide_verificado"  # el código ya se validó: falta la contraseña nueva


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


def _buscar(texto):
    """Usuario activo por usuario, mail o nombre del equipo (Persona). Si el mail se repite, no adivina: nadie."""
    if not texto:
        return None
    activos = get_user_model().objects.filter(is_active=True)
    candidatos = list(activos.filter(Q(username__iexact=texto) | Q(email__iexact=texto) |
                                     Q(persona__nombre__iexact=texto)).distinct()[:2])
    return candidatos[0] if len(candidatos) == 1 else None


def _mail(user, asunto, texto):
    if not user.email:
        return False
    try:
        return bool(send_mail(asunto, texto, None, [user.email]))
    except Exception:  # noqa: BLE001 — un mail que falla no puede romper la pantalla; queda en el log
        log.exception("Olvidé mi contraseña: no pude mandar el mail")
        return False


def _avisar_todo(user, asunto, texto):
    enviado = _mail(user, asunto, texto)
    tid = _telegram(user)
    if tid:
        enviado = _avisar(tid, texto) or enviado
    return enviado


def olvide(request):
    if request.method == "POST":
        escrito = (request.POST.get("username") or "").strip()[:150]
        user = _buscar(escrito)
        request.session[SESION] = user.pk if user else None
        request.session.pop(VERIFICADO, None)
        hace_una_hora = timezone.now() - timezone.timedelta(hours=1)
        if (user and (user.email or _telegram(user))
                and user.codigos_contrasena.filter(creado__gte=hace_una_hora).count() < CodigoContrasena.MAX_POR_HORA):
            codigo = f"{secrets.randbelow(10**6):06d}"
            user.codigos_contrasena.filter(usado=False).update(usado=True)  # vale solo el último
            CodigoContrasena.objects.create(usuario=user, codigo=make_password(codigo))
            _avisar_todo(user, _("Tu código para cambiar la contraseña de presupuestos3d"),
                         _("🔑 Tu código para cambiar la contraseña de presupuestos3d es %(codigo)s\n"
                           "Vence en %(minutos)s minutos. Si no lo pediste vos, ignoralo y avisale a IT.")
                         % {"codigo": codigo, "minutos": CodigoContrasena.VENCE_MINUTOS})
        return redirect("contrasena_nueva")
    return render(request, "equipo/olvide.html")


def nueva(request):
    """Dos pasos: primero el código; recién cuando está bien se pide la contraseña nueva."""
    if SESION not in request.session:
        return redirect("contrasena_olvide")
    pk = request.session.get(SESION)
    user = get_user_model().objects.filter(pk=pk, is_active=True).first() if pk else None
    verificado = request.session.get(VERIFICADO)
    cod = None
    if user and verificado:
        cod = user.codigos_contrasena.filter(pk=verificado.get("codigo"), usado=False).first()
        vence = timezone.datetime.fromisoformat(verificado["cuando"]) + timezone.timedelta(
            minutes=CodigoContrasena.VENCE_MINUTOS)
        if not cod or timezone.now() > vence:
            request.session.pop(VERIFICADO, None)
            return render(request, "equipo/contrasena_nueva.html",
                          {"paso": "codigo", "error": _("Pasó demasiado tiempo. Pedí un código nuevo.")})

    if cod:  # paso 2: contraseña nueva
        form = SetPasswordForm(user, request.POST if request.method == "POST" else None)
        if request.method == "POST" and form.is_valid():
            form.save()
            cod.usado = True
            cod.save(update_fields=["usado"])
            request.session.pop(SESION, None)
            request.session.pop(VERIFICADO, None)
            _avisar_todo(user, _("Cambiaste tu contraseña de presupuestos3d"),
                         _("✅ Cambiaste tu contraseña de presupuestos3d. Si no fuiste vos, avisale a IT ya mismo."))
            return redirect("/entrar/?cambiada=1")
        return render(request, "equipo/contrasena_nueva.html", {"paso": "contrasena", "form": form})

    error = ""  # paso 1: el código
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
            request.session[VERIFICADO] = {"codigo": cod.pk, "cuando": timezone.now().isoformat()}
            return redirect("contrasena_nueva")
    return render(request, "equipo/contrasena_nueva.html", {"paso": "codigo", "error": error})

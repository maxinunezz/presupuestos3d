"""Mi perfil (08/12/2026): tocando tu nombre abajo a la izquierda editás tu usuario, nombre, mail y contraseña.

Antes el nombre era el botón de Salir y te deslogueaba. Ahora Salir es el ícono de al lado.
- Datos: usuario (único), nombre, apellido y mail (único entre los usuarios activos, porque «Olvidé mi contraseña»
  busca por mail y si se repite no adivina).
- Contraseña: pide la actual y la nueva dos veces (las reglas de siempre). No te desloguea y se avisa por mail y por
  Telegram que cambió, igual que en «Olvidé mi contraseña».
"""
from django import forms
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from . import contrasena
from .views import _ctx


class DatosForm(forms.ModelForm):
    class Meta:
        model = get_user_model()
        fields = ["username", "first_name", "last_name", "email"]
        labels = {"username": gettext_lazy("Usuario"), "first_name": gettext_lazy("Nombre"),
                  "last_name": gettext_lazy("Apellido"), "email": gettext_lazy("Mail")}

    def clean_email(self):
        mail = (self.cleaned_data.get("email") or "").strip()
        if mail and get_user_model().objects.filter(email__iexact=mail, is_active=True).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(_("Ese mail ya lo usa otra persona del equipo."))
        return mail


@login_required
def perfil(request):
    user = request.user
    datos = DatosForm(instance=user)
    clave = PasswordChangeForm(user)
    hecho = request.GET.get("ok", "")
    if request.method == "POST":
        if request.POST.get("que") == "contrasena":
            clave = PasswordChangeForm(user, request.POST)
            if clave.is_valid():
                clave.save()
                update_session_auth_hash(request, clave.user)  # sigue logueado
                contrasena._avisar_todo(
                    clave.user, _("Tu contraseña de presupuestos3d cambió"),
                    _("Tu contraseña de presupuestos3d se cambió desde «Mi perfil». Si no fuiste vos, avisale a IT ya."))
                return redirect("/perfil/?ok=contrasena")
        else:
            datos = DatosForm(request.POST, instance=user)
            if datos.is_valid():
                datos.save()
                return redirect("/perfil/?ok=datos")
    return render(request, "equipo/perfil.html", _ctx(request, "perfil", datos=datos, clave=clave, hecho=hecho))

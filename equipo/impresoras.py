"""Impresoras (07/12/2026): qué imprime cada máquina y botones grandes «Arrancó» / «Terminó».

El admin ya tenía «▶ Empezar» en la cola, pero quedaba escondido y nadie lo tocaba: los trabajos quedaban «En cola»
aunque la máquina estuviera imprimiendo, y el kanban y la oficina no se enteraban. Esta pantalla pone lo mismo a un
toque. No hay lógica nueva: cada botón cambia el estado del trabajo y lo guarda con `ProductionJobAdmin.save_model`,
igual que los botones de la cola del admin (inicio real, descuento/sobrante, historial, aviso a Slack, recalcular la
cola y poner al día la tarjeta del kanban).
"""
from django.contrib import admin, messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_POST

from production.models import Maquina, ProductionJob

ABIERTOS = (ProductionJob.Status.PENDING, ProductionJob.Status.PRINTING)


def puede_ver(user):
    return user.is_authenticated and user.is_staff and user.has_perm("production.view_productionjob")


def puede_operar(user):
    return user.is_authenticated and user.is_staff and user.has_perm("production.change_productionjob")


def _trabajo(job):
    total = job.gcode_runs
    return {"job": job, "titulo": job.history_title(), "pedido": job.presupuesto_id,
            "cliente": ("Para stock" if job.presupuesto and job.presupuesto.para_stock
                        else (job.presupuesto.client_name if job.presupuesto else "")),
            "corridas": total, "hechas": min(job.completed_runs, total), "horas": job.print_hours,
            "imprimiendo": job.status == ProductionJob.Status.PRINTING}


def maquinas():
    """Cada máquina (activas primero) con su trabajo en curso y lo que sigue en la cola."""
    jobs = (ProductionJob.objects.filter(status__in=ABIERTOS, machine__isnull=False)
            .select_related("presupuesto", "producto", "pieza", "machine")
            .order_by("presupuesto__prioridad", "order", "id"))  # mismo orden que el planificador (prioridad del cliente)
    por_maquina = {}
    for j in jobs:
        por_maquina.setdefault(j.machine_id, []).append(j)
    out = []
    for m in Maquina.objects.order_by("-is_active", "name"):
        cola = por_maquina.get(m.id, [])
        en_curso = [_trabajo(j) for j in cola if j.status == ProductionJob.Status.PRINTING]
        espera = [_trabajo(j) for j in cola if j.status == ProductionJob.Status.PENDING]
        out.append({"m": m, "en_curso": en_curso, "espera": espera,
                    "horas_cola": sum((t["horas"] for t in [*en_curso, *espera]), 0)})
    return out


@login_required
def impresoras(request):
    from .views import _ctx

    if not puede_ver(request.user):
        raise Http404
    sin_maquina = (ProductionJob.objects.filter(status__in=ABIERTOS, machine__isnull=True)
                   .select_related("presupuesto", "pieza", "producto"))
    return render(request, "equipo/impresoras.html",
                  _ctx(request, "impresoras", maquinas=maquinas(), puede=puede_operar(request.user),
                       sin_maquina=[_trabajo(j) for j in sin_maquina]))


@login_required
@require_POST
def impresoras_accion(request, job_id, clave):
    """clave: arranco (En cola → Imprimiendo), corrida (una corrida de gcode terminada), termino (todo impreso)."""
    if not puede_operar(request.user):
        raise Http404
    job_admin = admin.site._registry[ProductionJob]
    with transaction.atomic():
        # of=("self",): Postgres no deja bloquear las tablas unidas que pueden venir vacías (presupuesto, pieza…).
        # SQLite ignora el bloqueo, por eso las pruebas locales no lo veían (error 500 en la prueba, 07/12/2026).
        job = get_object_or_404(ProductionJob.objects.select_for_update(of=("self",))
                                .select_related("presupuesto", "producto", "pieza", "machine"), pk=job_id)
        nombre = job.history_title()
        if job.status not in ABIERTOS:
            messages.warning(request, f"«{nombre}» ya estaba impreso o cancelado.")
        elif clave == "arranco":
            if job.status != ProductionJob.Status.PENDING:
                messages.warning(request, f"«{nombre}» ya estaba imprimiéndose.")
            else:
                job.status = ProductionJob.Status.PRINTING
                job_admin.save_model(request, job, None, True)
                messages.success(request, f"Arrancó «{nombre}» en {job.machine}.")
        elif clave == "corrida":
            total = job.gcode_runs
            hechas = job.advance_run()
            job.status = ProductionJob.Status.DONE if hechas >= total else ProductionJob.Status.PRINTING
            job_admin.save_model(request, job, None, True)
            messages.success(request, f"«{nombre}»: corrida {hechas} de {total}"
                                      + (" (la última, quedó impreso)." if hechas >= total else "."))
        elif clave == "termino":
            job.status = ProductionJob.Status.DONE
            job_admin.save_model(request, job, None, True)
            messages.success(request, f"«{nombre}» quedó impreso.")
        else:
            raise Http404
    return HttpResponseRedirect("/impresoras/")

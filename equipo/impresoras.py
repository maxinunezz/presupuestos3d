"""Impresoras (07/12/2026): qué imprime cada máquina y botones grandes «Arrancó» / «Terminó».

El admin ya tenía «▶ Empezar» en la cola, pero quedaba escondido y nadie lo tocaba: los trabajos quedaban «En cola»
aunque la máquina estuviera imprimiendo, y el kanban y la oficina no se enteraban. Esta pantalla pone lo mismo a un
toque. No hay lógica nueva: cada botón cambia el estado del trabajo y lo guarda con `ProductionJobAdmin.save_model`,
igual que los botones de la cola del admin (inicio real, descuento/sobrante, historial, aviso a Slack, recalcular la
cola y poner al día la tarjeta del kanban).

09/12/2026: «Hecho» para cualquier pedido abierto (esté o no en la cola): lo pasa a «Listo para entregar». Lo que
nunca entró a la cola se provisiona igual que al aprobar (descuenta filamento, piezas y agregados según la ficha de
costeo: la cola todavía no se usa de forma oficial) y todos sus trabajos quedan impresos, igual que con «Terminó».
Lo que no tiene ficha de costeo (o diseño listo) no tiene de dónde descontar: se da por hecho igual y se avisa. Los
borradores solo los ve y los marca quien confirma pedidos, porque marcarlo hecho también lo aprueba.
"""
from datetime import timedelta

from django.contrib import admin, messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from budgets.models import Presupuesto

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


PEDIDO_EN_CURSO = (Presupuesto.Status.APPROVED, Presupuesto.Status.IN_PRODUCTION, Presupuesto.Status.POST_PRINT)
PEDIDO_BORRADOR = (Presupuesto.Status.DRAFT, Presupuesto.Status.SENT)


def _puede_aprobar(user):
    from . import servicios

    return servicios.puede(user, "equipo.confirmar_pedido")


def pedidos_abiertos(user):
    """Pedidos que se pueden marcar «Hecho»: los confirmados que todavía no están listos y, para quien confirma
    pedidos, los borradores recientes."""
    from . import etapas

    filtro = Presupuesto.objects.filter(status__in=PEDIDO_EN_CURSO)
    if _puede_aprobar(user):
        hace = timezone.now() - timedelta(days=etapas.DIAS_BORRADOR)
        filtro = filtro | Presupuesto.objects.filter(status__in=PEDIDO_BORRADOR, created_at__gte=hace)
    out = []
    for p in filtro.prefetch_related("items__producto", "jobs", "pagos").order_by("pk"):
        est = etapas.calcular(p)
        if est.etapa in ("fuera", "cancelado"):
            continue
        out.append({"p": p, "titulo": etapas.resumen_items(p),
                    "cliente": "Para stock" if p.para_stock else p.client_name,
                    "etapa": est.nombre, "clave": est.etapa,
                    "borrador": p.status in PEDIDO_BORRADOR})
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
                       sin_maquina=[_trabajo(j) for j in sin_maquina],
                       pedidos=pedidos_abiertos(request.user) if puede_operar(request.user) else []))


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


@login_required
@require_POST
def pedido_hecho(request, pk):
    """«Hecho»: el pedido ya está fabricado → Listo para entregar (o Entregado al stock si es para stock)."""
    from . import servicios

    if not puede_operar(request.user):
        raise Http404
    S = Presupuesto.Status
    job_admin = admin.site._registry[ProductionJob]
    with transaction.atomic():
        p = get_object_or_404(Presupuesto.objects.select_for_update(of=("self",)), pk=pk)
        if p.status in PEDIDO_BORRADOR and not _puede_aprobar(request.user):
            raise Http404
        if p.status not in (*PEDIDO_EN_CURSO, *PEDIDO_BORRADOR):
            messages.warning(request, f"El pedido #{p.pk} ya estaba listo, entregado o cancelado.")
            return HttpResponseRedirect("/impresoras/")
        # 1) lo que nunca entró a la cola se provisiona como al aprobar: arma sus trabajos y descuenta el material
        if not p.approved_at:
            p.approved_at = timezone.now()
            p.save(update_fields=["approved_at", "updated_at"])
        p._provision_production(solo_pendientes=p.stock_provisioned)
        # 2) todo lo abierto en la cola (lo de antes y lo recién armado) queda impreso, igual que «Terminó»
        jobs = (ProductionJob.objects.select_for_update(of=("self",)).filter(presupuesto=p, status__in=ABIERTOS)
                .select_related("presupuesto", "producto", "pieza", "machine"))
        impresos = 0
        for job in jobs:
            job.status = ProductionJob.Status.DONE
            job_admin.save_model(request, job, None, True)
            impresos += 1
        p.refresh_from_db()
        # 3) sin ficha de costeo (o sin diseño listo) no hay de dónde descontar: se da por hecho igual
        sin_ficha = list(p.items.filter(produccion_generada=False, quantity__gt=0).select_related("producto"))
        p.items.filter(pk__in=[i.pk for i in sin_ficha]).update(produccion_generada=True)
        viejo = p.status
        if viejo != S.READY:
            p.stock_provisioned = True  # ya se provisionó arriba: el cambio de estado no vuelve a armar la cola
            p.status = S.COMPLETED if p.para_stock else S.READY
            p.apply_status_change(viejo)
            p.save(update_fields=["status", "stock_provisioned", "approved_at", "updated_at"])
        servicios.sincronizar(p, autor=servicios.nombre_de(request.user))
    destino = "Entregado (sumado al stock)" if p.para_stock else "Listo para entregar"
    detalle = []
    if impresos:
        detalle.append(f"{impresos} trabajo(s) quedaron impresos y su material descontado")
    if sin_ficha:
        detalle.append("sin ficha de costeo o diseño listo, no se descontó material de: "
                       + ", ".join(sorted({i.producto.name for i in sin_ficha})))
    messages.success(request, f"Pedido #{p.pk} · {p.client_name}: pasó a {destino}."
                     + (" " + "; ".join(detalle) + "." if detalle else ""))
    return HttpResponseRedirect("/impresoras/")

from urllib.parse import quote as urlquote

from django.contrib import admin, messages
from django.db.models import DecimalField
from django.http import HttpResponseNotAllowed, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.safestring import mark_safe
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from config.formatting import format_hours

from .models import (
    HerramientaCategoria,
    Herramienta,
    HistorialImpresion,
    MantenimientoHerramienta,
    Maquina,
    ProductionJob,
    Prototipo,
    PrototipoFilamento,
    Tablero,
)
from .scheduler import compute_schedule, material_forecast, persist_schedule
from moneda.servicios import mostrar

# Los campos de cantidad/precio (DecimalField) aceptan tanto coma como punto
# para los decimales (ej: 8500,50 u 8500.50).
DECIMAL_LOCALIZE = {DecimalField: {"localize": True}}


def _fmt_dt(dt):
    if not dt:
        return "—"
    return timezone.localtime(dt).strftime("%d/%m %H:%M")


def _marcar_impreso_view(model_admin, request, job_id, redirect_url_name):
    """Marca un trabajo como Impreso directo desde un tablero (cola o tablero
    general), reusando save_model de ProductionJobAdmin para disparar todos
    los efectos (descuento/sobrante, historial, aviso a Slack, recalcular
    cola, etc.). Compartido entre ColaProduccionAdmin y TableroAdmin."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    job = get_object_or_404(
        ProductionJob.objects.select_related("presupuesto", "producto", "pieza", "machine"),
        pk=job_id,
    )
    if job.status not in (ProductionJob.Status.PENDING, ProductionJob.Status.PRINTING):
        model_admin.message_user(
            request,
            gettext("Ese trabajo ya estaba Impreso o Cancelado."),
            level=messages.WARNING,
        )
    else:
        job.status = ProductionJob.Status.DONE
        job_admin = admin.site._registry[ProductionJob]
        job_admin.save_model(request, job, None, True)
        model_admin.message_user(
            request,
            gettext("Trabajo '%(job)s' marcado como Impreso.") % {"job": job},
        )
    return redirect(reverse(redirect_url_name))


def _empezar_view(model_admin, request, job_id, redirect_url_name):
    """Arranca manualmente un trabajo En cola (botón "▶ Empezar" de la cola/
    tablero), pasándolo a Imprimiendo sin registrar todavía ninguna corrida.
    Reusa save_model de ProductionJobAdmin, que ahí mismo setea started_at.
    Compartido entre ColaProduccionAdmin y TableroAdmin."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    job = get_object_or_404(
        ProductionJob.objects.select_related("presupuesto", "producto", "pieza", "machine"),
        pk=job_id,
    )
    if job.status != ProductionJob.Status.PENDING:
        model_admin.message_user(
            request,
            gettext("Ese trabajo ya no está En cola."),
            level=messages.WARNING,
        )
    else:
        job.status = ProductionJob.Status.PRINTING
        job_admin = admin.site._registry[ProductionJob]
        job_admin.save_model(request, job, None, True)
        model_admin.message_user(
            request,
            gettext("Trabajo '%(job)s' arrancado (Imprimiendo).") % {"job": job},
        )
    return redirect(reverse(redirect_url_name))


def _marcar_corrida_view(model_admin, request, job_id, redirect_url_name):
    """Registra una corrida de gcode terminada (botón "Corrida terminada" de
    la cola/tablero). Si el trabajo todavía estaba En cola, la primera corrida
    ya lo pone en Imprimiendo; si era la última corrida necesaria, el trabajo
    pasa a Impreso. En ambos casos reusa save_model de ProductionJobAdmin para
    disparar los mismos efectos que cambiar el estado a mano (descuento/
    sobrante, historial, Slack, recalcular cola, etc.). Compartido entre
    ColaProduccionAdmin y TableroAdmin, igual que _marcar_impreso_view."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    job = get_object_or_404(
        ProductionJob.objects.select_related("presupuesto", "producto", "pieza", "machine"),
        pk=job_id,
    )
    if job.status not in (ProductionJob.Status.PENDING, ProductionJob.Status.PRINTING):
        model_admin.message_user(
            request,
            gettext("Ese trabajo ya estaba Impreso o Cancelado."),
            level=messages.WARNING,
        )
        return redirect(reverse(redirect_url_name))

    total = job.gcode_runs
    if total <= 0:
        model_admin.message_user(
            request,
            gettext("Este trabajo no tiene corridas de gcode para contar."),
            level=messages.WARNING,
        )
        return redirect(reverse(redirect_url_name))

    completed = job.advance_run()
    job_admin = admin.site._registry[ProductionJob]
    if completed >= total:
        job.status = ProductionJob.Status.DONE
        job_admin.save_model(request, job, None, True)
        model_admin.message_user(
            request,
            gettext(
                "Trabajo '%(job)s': corrida %(n)s/%(t)s (la última) — quedó Impreso."
            )
            % {"job": job, "n": completed, "t": total},
        )
    else:
        if job.status == ProductionJob.Status.PENDING:
            job.status = ProductionJob.Status.PRINTING
        job_admin.save_model(request, job, None, True)
        model_admin.message_user(
            request,
            gettext("Trabajo '%(job)s': corrida %(n)s/%(t)s terminada.")
            % {"job": job, "n": completed, "t": total},
        )
    return redirect(reverse(redirect_url_name))


class HistorialImpresionInline(admin.TabularInline):
    """Historial de impresiones de la máquina (solo lectura)."""

    model = HistorialImpresion
    verbose_name = _("Impresión del historial")
    verbose_name_plural = _("Historial de impresiones")
    extra = 0
    can_delete = False
    fields = ("finalizado_el", "titulo", "cantidad", "horas_impresion", "estado")
    readonly_fields = ("finalizado_el", "titulo", "cantidad", "horas_impresion", "estado")
    ordering = ("-finalizado_el",)

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(Maquina)
class MaquinaAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "is_active",
        "supports_multicolor",
        "jobs_en_cola",
        "cost_per_hour",
        "total_hours_printed",
        "depreciacion_display",
        "notes",
    )
    list_editable = ("is_active", "supports_multicolor", "cost_per_hour")
    search_fields = ("name",)
    inlines = [HistorialImpresionInline]
    formfield_overrides = DECIMAL_LOCALIZE
    readonly_fields = ("total_hours_printed", "depreciacion_display", "created_at")
    fields = (
        "name",
        "is_active",
        "supports_multicolor",
        "cost_per_hour",
        "total_hours_printed",
        "depreciacion_display",
        "notes",
        "created_at",
    )

    @admin.display(description=_("Trabajos en cola"))
    def jobs_en_cola(self, obj):
        return obj.jobs.filter(
            status__in=[ProductionJob.Status.PENDING, ProductionJob.Status.PRINTING]
        ).count()

    @admin.display(description=_("Depreciación acumulada"))
    def depreciacion_display(self, obj):
        return mostrar(obj.accumulated_depreciation)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        # Si la máquina queda inactiva, sus trabajos abiertos no se reprograman ni
        # se muestran en su cola: los liberamos (sin máquina) para que se vean en
        # "sin asignar" y se puedan reasignar a otra impresora.
        if not obj.is_active:
            open_jobs = obj.jobs.filter(
                status__in=[
                    ProductionJob.Status.PENDING,
                    ProductionJob.Status.PRINTING,
                ]
            )
            count = open_jobs.count()
            if count:
                open_jobs.update(machine=None)
                self.message_user(
                    request,
                    gettext(
                        "'%(name)s' quedó inactiva: %(count)s trabajo(s) en cola se "
                        "liberaron para pasarlos a otra impresora."
                    )
                    % {"name": obj.name, "count": count},
                    level=messages.WARNING,
                )
        elif "supports_multicolor" in form.changed_data and not obj.supports_multicolor:
            # La máquina dejó de imprimir multicolor: los trabajos multicolor que
            # tenía en cola ya no los soporta. Los liberamos (sin máquina) para que
            # caigan en "sin asignar" y se reasignen a una máquina con AMS.
            from django.db.models import Q

            multicolor_jobs = obj.jobs.filter(
                Q(pieza__requires_ams=True) | Q(producto__is_multicolor=True),
                status__in=[
                    ProductionJob.Status.PENDING,
                    ProductionJob.Status.PRINTING,
                ],
            )
            count = multicolor_jobs.count()
            if count:
                multicolor_jobs.update(machine=None)
                self.message_user(
                    request,
                    gettext(
                        "'%(name)s' dejó de imprimir multicolor: %(count)s trabajo(s) "
                        "multicolor en cola se liberaron para pasarlos a una "
                        "impresora con AMS."
                    )
                    % {"name": obj.name, "count": count},
                    level=messages.WARNING,
                )
        # Los trabajos liberados (y cualquier otro sin máquina) se reparten solos (08/12/2026).
        from .scheduler import assign_unassigned

        assigned = assign_unassigned()
        for job in assigned:
            self.message_user(
                request,
                gettext("Trabajo '%(job)s' pasó a '%(maquina)s', al final de su cola.")
                % {"job": job, "maquina": job.machine},
            )
        quedan = ProductionJob.objects.filter(
            machine__isnull=True,
            status__in=[ProductionJob.Status.PENDING, ProductionJob.Status.PRINTING],
        ).count()
        if quedan:
            self.message_user(
                request,
                gettext(
                    "%(count)s trabajo(s) siguen sin máquina (ninguna activa sirve, o estaban "
                    "Imprimiendo): asignalos a mano en la cola."
                )
                % {"count": quedan},
                level=messages.WARNING,
            )
        # Diferimos el recálculo: en una edición masiva desde el listado save_model
        # corre por cada fila, así que solo marcamos y persistimos una vez por request.
        request._needs_reschedule = True

    def _persist_if_needed(self, request):
        if getattr(request, "_needs_reschedule", False):
            from .scheduler import persist_schedule

            persist_schedule()
            request._needs_reschedule = False

    def changelist_view(self, request, extra_context=None):
        # Edición masiva (list_editable): super() guarda todas las filas (cada una
        # marca el flag en save_model); persistimos una sola vez al final.
        response = super().changelist_view(request, extra_context)
        self._persist_if_needed(request)
        return response

    def response_add(self, request, obj, post_url_continue=None):
        self._persist_if_needed(request)
        return super().response_add(request, obj, post_url_continue)

    def response_change(self, request, obj):
        self._persist_if_needed(request)
        return super().response_change(request, obj)


@admin.register(ProductionJob)
class ProductionJobAdmin(admin.ModelAdmin):
    list_display = (
        "creado_display",
        "producto",
        "pieza",
        "diseno_listo_display",
        "quantity",
        "status",
        "machine",
        "presupuesto",
        "order",
        "print_hours_display",
        "estimated_start_display",
        "estimated_print_end_display",
        "finished_at_display",
    )
    # Por defecto se ordenan por fecha de ingreso a la cola (más viejo primero,
    # como una cola real): el trabajo se crea al aprobar su presupuesto, así
    # que esta fecha es cuándo entró a producción. Antes no había `ordering`
    # explícito y el admin caía en el orden del modelo (por máquina), por eso
    # la lista se veía "desordenada" sin relación con cuándo entró cada pedido.
    ordering = ("created_at",)
    # Autoguardado del listado (04/12/2026): estos cambios piden confirmación antes de guardarse.
    autoguardado_confirmar = {"status": {
        "DONE": _("Cambia el estado del trabajo: puede descontar filamento y avanzar el pedido."),
        "CANCELLED": _("Cambia el estado del trabajo: puede descontar filamento y avanzar el pedido."),
    }}
    list_editable = ("machine", "order", "status")
    list_filter = ("machine", "status", "producto__diseno_listo")
    search_fields = ("producto__name", "pieza__name", "presupuesto__client_name")
    autocomplete_fields = ("presupuesto", "producto", "pieza", "machine")
    readonly_fields = (
        "estimated_start",
        "estimated_print_end",
        "created_at",
    )
    actions = ("marcar_obsoleta", "marcar_imprimiendo", "marcar_impreso")

    class Media:
        # Aviso extra (confirm() de JS) antes de guardar un cambio de máquina
        # en un trabajo que ya está Imprimiendo, para que no sea un cambio
        # "silencioso" (el servidor de todas formas lo permite: esta ficha es
        # la vía sancionada para reasignar, a diferencia del listado).
        js = ("production/js/confirm_machine_change.js",)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        field = super().formfield_for_foreignkey(db_field, request, **kwargs)
        if db_field.name == "machine" and field is not None:
            # El JS del aviso extra (confirm_machine_change.js) no puede usar
            # {% translate %} (es un archivo estático) ni depender del catálogo
            # JS de Django (este proyecto traduce por dominio "django", no
            # "djangojs"): el mensaje ya traducido se manda acá, al idioma
            # activo de este request, como atributo del <select>.
            field.widget.attrs["data-confirm-msg"] = gettext(
                "Este trabajo está Imprimiendo. ¿Confirmás cambiarlo de "
                "máquina? Las corridas que ya se hicieron van a quedar "
                "a nombre de la máquina anterior."
            )
        return field

    @admin.display(description=_("Ingresó"), ordering="created_at")
    def creado_display(self, obj):
        return _fmt_dt(obj.created_at)

    @admin.display(description=_("Diseño"), boolean=True)
    def diseno_listo_display(self, obj):
        return bool(obj.producto_id and obj.producto.diseno_listo)

    def _bulk_set_status(self, request, queryset, new_status, desde):
        """Cambia de estado en lote, reusando el mismo camino que guardar una
        fila a mano (save_model) para que se disparen todos los efectos
        (descuento de material, sobrante, historial, recalcular cola, etc.)."""
        elegibles = list(
            queryset.filter(status__in=desde).select_related(
                "presupuesto", "producto", "pieza", "machine"
            )
        )
        descartados = queryset.exclude(status__in=desde).count()
        if descartados:
            self.message_user(
                request,
                gettext(
                    "%(count)s trabajo(s) se ignoraron (ya estaban Impresos o "
                    "Cancelados)."
                )
                % {"count": descartados},
                level=messages.WARNING,
            )
        for job in elegibles:
            job.status = new_status
            self.save_model(request, job, None, True)
        if elegibles:
            self.message_user(
                request,
                gettext("%(count)s trabajo(s) actualizados.") % {"count": len(elegibles)},
            )

    @admin.action(description=_("▶ Marcar como Imprimiendo"))
    def marcar_imprimiendo(self, request, queryset):
        self._bulk_set_status(
            request, queryset, ProductionJob.Status.PRINTING, desde=[ProductionJob.Status.PENDING]
        )

    @admin.action(description=_("✅ Marcar como Impreso"))
    def marcar_impreso(self, request, queryset):
        self._bulk_set_status(
            request,
            queryset,
            ProductionJob.Status.DONE,
            desde=[ProductionJob.Status.PENDING, ProductionJob.Status.PRINTING],
        )

    @admin.action(description=_("Marcar impresión obsoleta (reimprimir)"))
    def marcar_obsoleta(self, request, queryset):
        """
        Marca las impresiones seleccionadas como obsoletas (salieron mal) y las
        manda a reimprimir. Muestra un paso intermedio para cargar a mano los
        gramos de filamento que se perdieron en cada impresión fallida.
        """
        from decimal import Decimal, InvalidOperation

        elegibles = [
            job
            for job in queryset.select_related("pieza", "producto", "presupuesto")
            if job.pieza_id
            and job.status in (ProductionJob.Status.PENDING, ProductionJob.Status.PRINTING)
            and job.stock_consumed
        ]
        descartados = [j for j in queryset if j not in elegibles]
        if descartados:
            self.message_user(
                request,
                gettext(
                    "%(count)s trabajo(s) no se pueden marcar obsoletos "
                    "(deben ser por pieza, En cola/Imprimiendo y con material "
                    "descontado). Se ignoraron."
                )
                % {"count": len(descartados)},
                level=messages.WARNING,
            )
        if not elegibles:
            return None

        # Paso 2: el usuario confirmó y cargó los gramos perdidos.
        if request.POST.get("apply_obsoleta"):
            for job in elegibles:
                raw = request.POST.get(f"scrap_{job.pk}", "0") or "0"
                try:
                    scrap = Decimal(raw.replace(",", "."))
                except (InvalidOperation, AttributeError):
                    scrap = Decimal("0")
                summary = job.mark_obsolete(scrap)
                devuelto = ", ".join(
                    gettext("%(grams)s g de %(item)s")
                    % {"grams": r["grams"], "item": r["item"]}
                    for r in summary["returned"]
                )
                self.message_user(
                    request,
                    gettext(
                        "Impresión '%(job)s' marcada obsoleta y devuelta a la cola: "
                        "se perdieron %(scrap)s g; volvieron al stock "
                        "%(devuelto)s. Se reimprime y vuelve a descontar el "
                        "material al terminar."
                    )
                    % {
                        "job": job,
                        "scrap": summary["scrap"],
                        "devuelto": devuelto or gettext("0 g"),
                    },
                )
            # Recalcula la cola (los trabajos volvieron a PENDING).
            from .scheduler import persist_schedule

            persist_schedule()
            return None

        # Paso 1: mostramos el formulario con el total de filamento por trabajo.
        filas = []
        for job in elegibles:
            total_g = sum((g for _, _, g in job.job_filament_grams()), Decimal("0"))
            filas.append({"job": job, "total_g": total_g})
        context = {
            **self.admin_site.each_context(request),
            "title": _("Marcar impresiones obsoletas"),
            "filas": filas,
            "action_name": "marcar_obsoleta",
            "selected": [j.pk for j in elegibles],
        }
        return TemplateResponse(
            request, "admin/production/marcar_obsoleta.html", context
        )

    @admin.display(description=_("Horas impr."))
    def print_hours_display(self, obj):
        return format_hours(obj.print_hours)

    @admin.display(description=_("Inicio est."))
    def estimated_start_display(self, obj):
        return _fmt_dt(obj.estimated_start)

    @admin.display(description=_("Fin impr. est."))
    def estimated_print_end_display(self, obj):
        return _fmt_dt(obj.estimated_print_end)

    @admin.display(description=_("Fin impr. real"), ordering="finished_at")
    def finished_at_display(self, obj):
        # Fecha real en que se marcó el trabajo como Impreso (`finished_at`),
        # a diferencia de "Fin impr. est." que es solo la proyección del
        # scheduler. Vacío mientras el trabajo no esté Impreso.
        return _fmt_dt(obj.finished_at)

    def save_model(self, request, obj, form, change):
        previous_status = None
        previous_machine_id = None
        if obj.pk:
            previous = (
                ProductionJob.objects.filter(pk=obj.pk)
                .values_list("status", "machine_id")
                .first()
            )
            if previous:
                previous_status, previous_machine_id = previous
        just_marked_done = (
            obj.status == ProductionJob.Status.DONE
            and previous_status != ProductionJob.Status.DONE
        )
        just_marked_printing = (
            obj.status == ProductionJob.Status.PRINTING
            and previous_status != ProductionJob.Status.PRINTING
        )
        # Edición rápida desde el listado (list_editable: máquina/orden/
        # estado): tanto el guardado de una fila del listado como el
        # guardado de la ficha completa del trabajo pasan por acá (Django no
        # usa save_formset para list_editable). Se distinguen mirando los
        # campos del form: el de edición rápida sólo trae machine/order/status
        # (más el id oculto), la ficha completa trae todos los campos del modelo.
        is_bulk_quick_edit = form is not None and set(form.fields.keys()) <= {
            "machine",
            "order",
            "status",
            "id",
        }
        # Si un trabajo está Imprimiendo, bloqueamos el cambio de máquina "sin
        # más" desde la edición rápida del listado: un cambio así de un solo
        # click, sin darse cuenta, es lo que mezclaba corridas de dos máquinas
        # distintas bajo la máquina final. Para reasignar un trabajo que está
        # imprimiendo hay que abrirlo (o usar el botón "Cambiar de máquina" de
        # la cola/tablero) y guardarlo desde su propia pantalla, donde el
        # cambio queda repartido en tramos.
        blocked_machine_change = (
            is_bulk_quick_edit
            and previous_status == ProductionJob.Status.PRINTING
            and previous_machine_id is not None
            and previous_machine_id != obj.machine_id
        )
        if blocked_machine_change:
            obj.machine_id = previous_machine_id

        # Cambio de máquina de un trabajo que ya estaba Imprimiendo: esta es
        # la vía "sancionada" (el botón "Cambiar de máquina" de la cola/
        # tablero trae acá, y la edición rápida del listado ya bloqueó el
        # cambio de un solo click, arriba). El tramo viejo se cierra solo la
        # próxima vez que se registre una corrida o el trabajo termine (ver
        # `ProductionJob._current_tramo`).
        machine_changed_while_printing = (
            not blocked_machine_change
            and previous_status == ProductionJob.Status.PRINTING
            and previous_machine_id != obj.machine_id
        )

        # Cambio de máquina a mano sin tocar el orden: va al final de la cola de
        # la nueva máquina, no con el número que traía de la otra (08/12/2026).
        if (
            obj.machine_id
            and previous_machine_id != obj.machine_id
            and not (form is not None and "order" in form.changed_data)
        ):
            from .scheduler import next_order

            obj.order = next_order(obj.machine)

        # Marca inicio real al empezar a imprimir.
        if obj.status == ProductionJob.Status.PRINTING and not obj.started_at:
            obj.started_at = timezone.now()
        # Marca fin real al imprimirse (lo usa el panel de métricas de producción).
        if obj.status == ProductionJob.Status.DONE and not obj.finished_at:
            obj.finished_at = timezone.now()
        super().save_model(request, obj, form, change)

        if blocked_machine_change:
            self.message_user(
                request,
                gettext(
                    "Trabajo '%(obj)s' no se le cambió la máquina desde acá "
                    "porque está Imprimiendo: abrí el trabajo (o usá "
                    "\"Cambiar de máquina\" desde la cola/tablero) para "
                    "reasignarlo sin perder de dónde salió cada corrida."
                )
                % {"obj": obj},
                level=messages.WARNING,
            )

        if machine_changed_while_printing and obj.machine_id:
            self.message_user(
                request,
                gettext(
                    "Trabajo '%(obj)s' pasado de máquina mientras imprimía: "
                    "las corridas que ya se hicieron quedan a nombre de la "
                    "máquina anterior; de acá en más cuentan para "
                    "'%(maquina)s'."
                )
                % {"obj": obj, "maquina": obj.machine},
            )

        # Al marcar 'Impreso': el material ya se descontó al aprobar; acá la
        # sobrante del último gcode se suma al stock de la pieza. (Para trabajos
        # del modo anterior sin pieza, recién acá se descuenta el material.)
        if obj.status == ProductionJob.Status.DONE:
            obj.consume_stock()  # no-op si ya se descontó al aprobar
            # Cierra el tramo abierto (acreditándole las corridas que
            # faltaran contabilizar), antes de repartir horas e historial
            # entre las máquinas que hayan participado de este trabajo.
            obj.finalize_tramos()
            surplus = obj.register_surplus()
            if surplus:
                self.message_user(
                    request,
                    gettext(
                        "Trabajo '%(obj)s' impreso: %(surplus)s unidad(es) sobrante(s) "
                        "se sumaron al stock de la pieza."
                    )
                    % {"obj": obj, "surplus": surplus},
                )
            # Recalcula las horas impresas (y con ellas la depreciación) de la
            # máquina que ejecutó el trabajo.
            if obj.machine_id:
                obj.machine.recalc_printed_hours()
            # Guarda el trabajo impreso en el historial de su máquina.
            obj.register_history()

            # Avisa a Slack (canal "produccion-3darg") la primera vez que este
            # trabajo pasa a Impreso.
            if just_marked_done:
                from config.slack import notificar

                pieza_nombre = obj.pieza.name if obj.pieza_id else str(obj.producto)
                notificar(
                    "trabajo_impreso",
                    gettext(
                        ":package: *%(pieza)s* (x%(cantidad)s) del pedido "
                        "#%(pedido)s — %(cliente)s se terminó de imprimir."
                    )
                    % {
                        "pieza": pieza_nombre,
                        "cantidad": obj.quantity,
                        "pedido": obj.presupuesto_id,
                        "cliente": obj.presupuesto.client_name,
                    },
                )

        # Al cancelar un trabajo también queda registrado en el historial de su
        # máquina (con estado Cancelado).
        if obj.status == ProductionJob.Status.CANCELLED:
            obj.register_history(estado=HistorialImpresion.Estado.CANCELADO)

        # El estado del presupuesto sigue a la cola: si sus trabajos avanzaron,
        # el pedido avanza de etapa (En producción / Completado) automáticamente.
        if obj.presupuesto.sync_status_from_jobs():
            self.message_user(
                request,
                gettext(
                    "El presupuesto #%(id)s pasó a "
                    "'%(status)s' según su cola de "
                    "producción."
                )
                % {
                    "id": obj.presupuesto_id,
                    "status": obj.presupuesto.get_status_display(),
                },
            )

        # Cualquier cambio manual (máquina, orden, estado) recalcula la cola.
        schedule = persist_schedule()

        # Avisa a Slack (canal "produccion-3darg") la primera vez que este
        # trabajo pasa a Imprimiendo, con la máquina y el fin estimado ya
        # recalculados por el scheduler.
        if just_marked_printing and obj.machine_id:
            from config.slack import notificar

            pieza_nombre = obj.pieza.name if obj.pieza_id else str(obj.producto)
            fin_estimado = schedule.get(obj.pk, {}).get("print_end") or obj.estimated_print_end
            notificar(
                "trabajo_imprimiendo",
                gettext(
                    ":arrow_forward: *%(pieza)s* (x%(cantidad)s) del pedido "
                    "#%(pedido)s — %(cliente)s se puso a imprimir en "
                    "*%(maquina)s*. Fin estimado: %(fin)s."
                )
                % {
                    "pieza": pieza_nombre,
                    "cantidad": obj.quantity,
                    "pedido": obj.presupuesto_id,
                    "cliente": obj.presupuesto.client_name,
                    "maquina": obj.machine.name,
                    "fin": _fmt_dt(fin_estimado),
                },
            )

        # Si este cambio dejó alguna máquina sin trabajos mientras otra tiene
        # cola de sobra, le pasa un trabajo para que no quede parada.
        from .scheduler import rebalance_idle_machines

        moved = rebalance_idle_machines()
        if moved:
            persist_schedule()
            for moved_job in moved:
                self.message_user(
                    request,
                    gettext(
                        "Trabajo '%(job)s' se pasó a la máquina "
                        "'%(maquina)s' (estaba sin máquina, o la otra quedó parada)."
                    )
                    % {"job": moved_job, "maquina": moved_job.machine},
                )

    def response_change(self, request, obj):
        # El botón "Cambiar de máquina" de la Cola/Tablero trae acá con un
        # "?next=" a esa misma pantalla: al guardar, en vez de mandar a la
        # ficha del trabajo o al listado de "Trabajos de producción", volvemos
        # adonde estaba el usuario. Así el aviso de `save_model` (cambio de
        # máquina bloqueado, o corridas que quedan a nombre de la máquina
        # anterior) se ve en el lugar donde lo esperaba, en vez de perderse en
        # una pantalla que después no mira.
        next_url = request.GET.get("next") or request.POST.get("next")
        if next_url and url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            if not any(
                k in request.POST for k in ("_continue", "_addanother", "_saveasnew")
            ):
                return HttpResponseRedirect(next_url)
        return super().response_change(request, obj)


class ColaProduccion(ProductionJob):
    """Proxy para tener en el admin una página 'Cola de producción' (tablero)."""

    class Meta:
        proxy = True
        verbose_name = _("Cola de producción")
        verbose_name_plural = _("Cola de producción")


@admin.register(ColaProduccion)
class ColaProduccionAdmin(admin.ModelAdmin):
    """
    Tablero de solo lectura: muestra la cola de cada máquina con los tiempos
    estimados y, abajo, la cola total ordenada por inicio.
    """

    change_list_template = "admin/production/cola.html"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_urls(self):
        urls = [
            path(
                "marcar-impreso/<int:job_id>/",
                self.admin_site.admin_view(self.marcar_impreso_view),
                name="production_colaproduccion_marcar_impreso",
            ),
            path(
                "marcar-corrida/<int:job_id>/",
                self.admin_site.admin_view(self.marcar_corrida_view),
                name="production_colaproduccion_marcar_corrida",
            ),
            path(
                "empezar/<int:job_id>/",
                self.admin_site.admin_view(self.empezar_view),
                name="production_colaproduccion_empezar",
            ),
        ]
        return urls + super().get_urls()

    def marcar_impreso_view(self, request, job_id):
        return _marcar_impreso_view(
            self, request, job_id, "admin:production_colaproduccion_changelist"
        )

    def marcar_corrida_view(self, request, job_id):
        return _marcar_corrida_view(
            self, request, job_id, "admin:production_colaproduccion_changelist"
        )

    def empezar_view(self, request, job_id):
        return _empezar_view(
            self, request, job_id, "admin:production_colaproduccion_changelist"
        )

    def changelist_view(self, request, extra_context=None):
        from .scheduler import rebalance_idle_machines

        if rebalance_idle_machines():
            persist_schedule()

        now = timezone.now()
        schedule = compute_schedule(now)

        jobs = (
            ProductionJob.objects.filter(
                status__in=[
                    ProductionJob.Status.PENDING,
                    ProductionJob.Status.PRINTING,
                ]
            )
            .select_related("producto", "pieza", "presupuesto", "machine")
            .order_by("machine", "presupuesto__prioridad", "order", "id")
        )

        def row(job):
            data = schedule.get(job.id, {})
            print_end_raw = data.get("print_end")
            # "Atrasado": sigue como Imprimiendo pero su fin estimado ya pasó,
            # así que probablemente ya terminó en la realidad y falta marcarlo
            # como Impreso (el estado nunca cambia solo con el paso del tiempo).
            overdue = (
                job.status == ProductionJob.Status.PRINTING
                and print_end_raw is not None
                and print_end_raw < now
            )
            return {
                "producto": str(job.producto),
                "pieza": job.pieza.name if job.pieza_id else None,
                "priority": job.presupuesto.get_prioridad_display(),
                "priority_high": job.presupuesto.prioridad <= 2,
                "quantity": job.quantity,
                "cliente": job.presupuesto.client_name,
                "presupuesto_id": job.presupuesto_id,
                "status": job.get_status_display(),
                "print_hours": format_hours(job.print_hours),
                "start": _fmt_dt(data.get("start")),
                "print_end": _fmt_dt(print_end_raw),
                "start_raw": data.get("start"),
                "overdue": overdue,
                "printing": job.status == ProductionJob.Status.PRINTING,
                "pending": job.status == ProductionJob.Status.PENDING,
                "mark_done_url": reverse(
                    "admin:production_colaproduccion_marcar_impreso", args=[job.id]
                ),
                "gcode_runs": job.gcode_runs,
                "completed_runs": job.completed_runs,
                "run_url": reverse(
                    "admin:production_colaproduccion_marcar_corrida", args=[job.id]
                ),
                "empezar_url": reverse(
                    "admin:production_colaproduccion_empezar", args=[job.id]
                ),
                "change_machine_url": (
                    reverse("admin:production_productionjob_change", args=[job.id])
                    + "?next="
                    + urlquote(
                        reverse("admin:production_colaproduccion_changelist")
                    )
                ),
            }

        # Colas por máquina (solo activas).
        active_ids = set(
            Maquina.objects.filter(is_active=True).values_list("id", flat=True)
        )
        machines = []
        for machine in Maquina.objects.filter(is_active=True):
            mjobs = [row(j) for j in jobs if j.machine_id == machine.id]
            free = None
            ends = [
                schedule[j.id]["print_end"]
                for j in jobs
                if j.machine_id == machine.id and j.id in schedule
            ]
            if ends:
                free = _fmt_dt(max(ends))
            recent = list(
                HistorialImpresion.objects.filter(
                    maquina=machine, estado=HistorialImpresion.Estado.IMPRESO
                ).order_by("-finalizado_el")[:5]
            )
            machines.append(
                {
                    "name": machine.name,
                    "jobs": mjobs,
                    "free_at": free or gettext("Libre ahora"),
                    "count": len(mjobs),
                    "recent": [
                        {
                            "titulo": h.titulo,
                            "cantidad": h.cantidad,
                            "horas": h.horas_impresion,
                            "finalizado_el": _fmt_dt(h.finalizado_el),
                        }
                        for h in recent
                    ],
                }
            )

        # Trabajos sin máquina (sin asignar o en máquina inactiva).
        unassigned = [row(j) for j in jobs if j.machine_id not in active_ids]

        # Cola total: todos los trabajos ordenados por inicio estimado.
        total = sorted(
            (row(j) for j in jobs),
            key=lambda r: (r["start_raw"] is None, r["start_raw"] or now),
        )
        overdue_count = sum(1 for r in total if r["overdue"])

        context = {
            **self.admin_site.each_context(request),
            "title": _("Cola de producción"),
            "machines": machines,
            "unassigned": unassigned,
            "total": total,
            "overdue_count": overdue_count,
            "window": "07:00 a 23:00",
            **(extra_context or {}),
        }
        return TemplateResponse(request, self.change_list_template, context)


@admin.register(Tablero)
class TableroAdmin(admin.ModelAdmin):
    """
    Tablero general de producción (solo lectura): KPIs de producción del mes
    (piezas/horas impresas, uso por máquina), qué se está imprimiendo y cuándo
    termina, próximas entregas, y qué materia prima hay que comprar según la
    cola.
    """

    change_list_template = "admin/production/tablero.html"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_urls(self):
        urls = [
            path(
                "marcar-impreso/<int:job_id>/",
                self.admin_site.admin_view(self.marcar_impreso_view),
                name="production_tablero_marcar_impreso",
            ),
            path(
                "marcar-corrida/<int:job_id>/",
                self.admin_site.admin_view(self.marcar_corrida_view),
                name="production_tablero_marcar_corrida",
            ),
            path(
                "empezar/<int:job_id>/",
                self.admin_site.admin_view(self.empezar_view),
                name="production_tablero_empezar",
            ),
        ]
        return urls + super().get_urls()

    def marcar_impreso_view(self, request, job_id):
        return _marcar_impreso_view(
            self, request, job_id, "admin:production_tablero_changelist"
        )

    def marcar_corrida_view(self, request, job_id):
        return _marcar_corrida_view(
            self, request, job_id, "admin:production_tablero_changelist"
        )

    def empezar_view(self, request, job_id):
        return _empezar_view(
            self, request, job_id, "admin:production_tablero_changelist"
        )

    def changelist_view(self, request, extra_context=None):
        from budgets.metrics import build_metrics, template_context
        from budgets.models import Presupuesto

        from .scheduler import rebalance_idle_machines

        if rebalance_idle_machines():
            persist_schedule()

        # KPIs de producción del mes actual (piezas/horas impresas, tasa de
        # reimpresión, cumplimiento de entrega, uso por máquina): antes una
        # sección del Panel de métricas, movida acá porque este es el tablero
        # operativo del día a día de producción. Mismo motor que los paneles
        # de KPIs (budgets.metrics), siempre mes actual (sin navegación de
        # período: acá lo que importa es "cómo venimos este mes").
        prod_metrics = template_context(build_metrics("month"))

        now = timezone.now()
        schedule = compute_schedule(now)

        open_jobs = list(
            ProductionJob.objects.filter(
                status__in=[
                    ProductionJob.Status.PENDING,
                    ProductionJob.Status.PRINTING,
                ]
            )
            .select_related("producto", "pieza", "presupuesto", "machine")
            .order_by("machine", "presupuesto__prioridad", "order", "id")
        )

        # Separamos los trabajos por estado para que el tablero no llame "en cola"
        # a algo que ya se está imprimiendo (eso confundía: la máquina mostraba
        # "imprimiendo" pero el KPI lo contaba como en cola).
        printing_count = sum(
            1 for j in open_jobs if j.status == ProductionJob.Status.PRINTING
        )
        pending_count = sum(
            1 for j in open_jobs if j.status == ProductionJob.Status.PENDING
        )

        # --- Trabajos sin máquina asignada (incluye los de máquinas inactivas) ---
        active_ids = set(
            Maquina.objects.filter(is_active=True).values_list("id", flat=True)
        )
        unassigned_jobs = [j for j in open_jobs if j.machine_id not in active_ids]
        unassigned = [
            {
                "producto": str(j.producto),
                "quantity": j.quantity,
                "cliente": j.presupuesto.client_name,
                "presupuesto_id": j.presupuesto_id,
                "print_hours": format_hours(j.print_hours),
            }
            for j in unassigned_jobs
        ]

        # --- Qué está/entra en cada máquina (el primero de cada cola) ---
        machines = []
        total_pending_hours_raw = sum(float(j.print_hours) for j in unassigned_jobs)
        for machine in Maquina.objects.filter(is_active=True):
            mjobs = [j for j in open_jobs if j.machine_id == machine.id]
            total_pending_hours_raw += sum(float(j.print_hours) for j in mjobs)
            current = mjobs[0] if mjobs else None
            cur = None
            if current:
                data = schedule.get(current.id, {})
                printing = current.status == ProductionJob.Status.PRINTING
                print_end_raw = data.get("print_end")
                # Mismo criterio que la Cola de producción: "atrasado" es
                # Imprimiendo con fin estimado ya pasado (probablemente ya
                # terminó y falta marcarlo como Impreso).
                overdue = (
                    printing
                    and print_end_raw is not None
                    and print_end_raw < now
                )
                cur = {
                    "producto": str(current.producto),
                    "pieza": current.pieza.name if current.pieza_id else None,
                    "quantity": current.quantity,
                    "cliente": current.presupuesto.client_name,
                    "presupuesto_id": current.presupuesto_id,
                    "printing": printing,
                    "overdue": overdue,
                    "print_end": _fmt_dt(print_end_raw),
                    "mark_done_url": (
                        reverse(
                            "admin:production_tablero_marcar_impreso",
                            args=[current.id],
                        )
                        if printing
                        else None
                    ),
                    "gcode_runs": current.gcode_runs,
                    "completed_runs": current.completed_runs,
                    "run_url": reverse(
                        "admin:production_tablero_marcar_corrida", args=[current.id]
                    ),
                    "empezar_url": reverse(
                        "admin:production_tablero_empezar", args=[current.id]
                    ),
                    "change_machine_url": (
                        reverse(
                            "admin:production_productionjob_change", args=[current.id]
                        )
                        + "?next="
                        + urlquote(reverse("admin:production_tablero_changelist"))
                    ),
                }
            machines.append(
                {
                    "name": machine.name,
                    "current": cur,
                    "queue_count": len(mjobs),
                }
            )

        # --- Máquinas inactivas (ej: rotas / en mantenimiento) ---
        # Las mostramos aparte con su nota, que es donde se anota qué está roto.
        inactive_machines = [
            {"name": m.name, "notes": m.notes}
            for m in Maquina.objects.filter(is_active=False)
        ]

        # Pedidos efectivamente en producción (al menos un trabajo imprimiéndose).
        # Es el estado real del presupuesto, no depende de que tenga fecha de entrega.
        in_production_count = Presupuesto.objects.filter(
            status=Presupuesto.Status.IN_PRODUCTION
        ).count()

        # --- Próximas entregas ---
        proximas = []
        presupuestos = (
            Presupuesto.objects.filter(
                status__in=[
                    Presupuesto.Status.APPROVED,
                    Presupuesto.Status.IN_PRODUCTION,
                    Presupuesto.Status.POST_PRINT,
                    Presupuesto.Status.READY,
                ],
                due_date__isnull=False,
            )
            .order_by("due_date")
        )
        for p in presupuestos:
            proximas.append(
                {
                    "id": p.pk,
                    "cliente": p.client_name,
                    "status": p.get_status_display(),
                    "due_date": _fmt_dt(p.due_date),
                    "manual": p.due_date_is_manual,
                }
            )

        # --- Compra de materia prima ---
        forecast = material_forecast(now)

        def fc_rows(rows, unidad=None):
            from moneda.unidades import gramos

            # filamento: gramos (onzas/libras en inglés); agregados: tal cual, con su unidad
            fmt = (lambda v: gramos(v)) if unidad == "g" else (lambda v: f"{v:.0f}")
            out = []
            for r in rows:
                out.append(
                    {
                        "item": r["item"],
                        "stock": fmt(r["stock"]),
                        "needed": fmt(r["needed"]),
                        "shortfall": fmt(r["shortfall"]),
                        "unit": r.get("unit", unidad or "g"),
                        "runs_out_at": _fmt_dt(r["runs_out_at"]),
                    }
                )
            return out

        context = {
            **self.admin_site.each_context(request),
            "title": _("Tablero de producción"),
            "machines": machines,
            "inactive_machines": inactive_machines,
            "unassigned": unassigned,
            "proximas": proximas,
            "buy_filaments": fc_rows(forecast["filaments"], "g"),
            "buy_aggregates": fc_rows(forecast["aggregates"]),
            # El indicador principal muestra minutos (más legible para valores
            # chicos, que en horas quedaban como "0m" sin más contexto) con el
            # equivalente en horas como subtítulo.
            "total_pending_minutes": round(total_pending_hours_raw * 60),
            "total_pending_hours_equiv": f"{total_pending_hours_raw:.1f} h",
            "printing_count": printing_count,
            "pending_count": pending_count,
            "in_production_count": in_production_count,
            "window": "07:00 a 23:00",
            "piezas_impresas": prod_metrics["piezas_impresas"],
            "horas_impresas": prod_metrics["horas_impresas"],
            "reprint_rate": prod_metrics["reprint_rate"],
            "reprints": prod_metrics["reprints"],
            "cumplimiento": prod_metrics["cumplimiento"],
            "total_ent": prod_metrics["total_ent"],
            "uso_maquinas": prod_metrics["uso_maquinas"],
            "maq_chart_json": prod_metrics["maq_chart_json"],
            **(extra_context or {}),
        }
        return TemplateResponse(request, self.change_list_template, context)


@admin.register(HerramientaCategoria)
class HerramientaCategoriaAdmin(admin.ModelAdmin):
    """
    Categorías de herramienta/bien de uso (Maquinaria, Herramienta manual,
    Mobiliario, etc.). Se agregan/editan acá mismo, sin tocar nada de
    programación. Borrar una categoría que ya tenga Herramientas cargadas
    está bloqueado para no perder esa clasificación: hay que reasignarlas
    primero a otra categoría.
    """

    list_display = ("nombre",)
    search_fields = ("nombre",)


class MantenimientoHerramientaInline(admin.TabularInline):
    """Historial de mantenimientos/reparaciones de la herramienta."""

    model = MantenimientoHerramienta
    extra = 0
    fields = ("fecha", "descripcion", "costo", "proveedor")
    formfield_overrides = DECIMAL_LOCALIZE


@admin.register(Herramienta)
class HerramientaAdmin(admin.ModelAdmin):
    """
    Bienes de uso / herramientas del taller que no son impresoras (ver
    Máquinas). Página propia "Herramientas", aislada de Métricas/Panel de
    costos por ahora: la depreciación que se muestra acá es solo
    informativa, no entra en ningún cálculo de costos de producción.
    """

    list_display = (
        "nombre",
        "categoria",
        "estado",
        "fecha_compra",
        "costo_adquisicion",
        "se_deprecia",
        "depreciacion_acumulada_display",
        "valor_contable_neto_display",
    )
    list_filter = ("categoria", "estado", "se_deprecia")
    search_fields = ("nombre", "numero_serie", "proveedor")
    inlines = [MantenimientoHerramientaInline]
    formfield_overrides = DECIMAL_LOCALIZE
    readonly_fields = (
        "depreciacion_mensual_display",
        "depreciacion_acumulada_display",
        "valor_contable_neto_display",
        "created_at",
        "updated_at",
    )
    fieldsets = (
        (
            _("Identificación"),
            {"fields": ("nombre", "categoria", "numero_serie", "ubicacion")},
        ),
        (
            _("Adquisición"),
            {
                "fields": (
                    "fecha_compra",
                    "proveedor",
                    "costo_adquisicion",
                    "comprobante",
                    "medio_pago",
                    "cuota_actual",
                    "cuotas_totales",
                )
            },
        ),
        (
            _("Depreciación (opcional)"),
            {
                "fields": (
                    "se_deprecia",
                    "vida_util_meses",
                    "valor_residual",
                    "depreciacion_mensual_display",
                    "depreciacion_acumulada_display",
                    "valor_contable_neto_display",
                ),
                "description": _(
                    "Activá \"Se deprecia\" solo si este bien tiene valor de "
                    "reventa y tiene sentido depreciarlo (ej: una "
                    "termoformadora). Para herramientas sin valor de reventa "
                    "(ej: un sacabocados), dejalo apagado."
                ),
            },
        ),
        (
            _("Baja / venta"),
            {"fields": ("estado", "fecha_baja", "motivo_baja", "precio_venta")},
        ),
        (_("Notas"), {"fields": ("notas", "created_at", "updated_at")}),
    )

    @admin.display(description=_("Depreciación mensual"))
    def depreciacion_mensual_display(self, obj):
        return mostrar(obj.depreciacion_mensual)

    @admin.display(description=_("Depreciación acumulada"))
    def depreciacion_acumulada_display(self, obj):
        return mostrar(obj.depreciacion_acumulada)

    @admin.display(description=_("Valor contable neto"))
    def valor_contable_neto_display(self, obj):
        return mostrar(obj.valor_contable_neto)


class PrototipoFilamentoInline(admin.TabularInline):
    model = PrototipoFilamento
    extra = 1
    fields = ("filament", "gramos")
    autocomplete_fields = ("filament",)


@admin.register(Prototipo)
class PrototipoAdmin(admin.ModelAdmin):
    """Prototipos y pruebas de impresión (27/11/2026): el filamento cargado se descuenta del stock al guardar."""

    list_display = ("descripcion", "fecha", "producto", "presupuesto", "maquina", "gramos_display", "hecho_por")
    list_filter = ("fecha", "maquina")
    search_fields = ("descripcion", "producto__name", "notas")
    autocomplete_fields = ("producto", "presupuesto")
    inlines = (PrototipoFilamentoInline,)
    fields = ("descripcion", "producto", "presupuesto", "maquina", "fecha", "hecho_por", "notas")

    @admin.display(description=_("Filamento (g)"))
    def gramos_display(self, obj):
        return obj.gramos_total

    def save_model(self, request, obj, form, change):
        if not obj.hecho_por:
            obj.hecho_por = (request.user.get_full_name() or request.user.get_username())[:60]
        super().save_model(request, obj, form, change)

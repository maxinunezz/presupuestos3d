import unicodedata
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy as _

# Autogeneración de MovimientoCaja (app `caja`) al guardar un Gasto pagado
# con un medio de "caja inmediata". `Gasto.medio_pago` es un FK a
# `MedioPagoGasto` (nombre libre, lo da de alta el usuario), no el mismo
# TextChoices fijo que usa `Presupuesto.MedioPago` — así que mapeamos por
# nombre normalizado (sin acentos, minúsculas) al código de
# `Presupuesto.MedioPago` que usa `CuentaCaja.medio_pago_default`. Nombres
# que no figuren acá (Tarjeta, cuotas, Otro...) nunca autogeneran nada.
_NOMBRE_A_CODIGO_MEDIO_PAGO = {
    "efectivo": "EFECTIVO",
    "transferencia": "TRANSFERENCIA",
    "mercado pago": "MERCADOPAGO",
    "mercadopago": "MERCADOPAGO",
    "uala": "UALA",
}


def _normalizar(texto: str) -> str:
    texto = unicodedata.normalize("NFKD", texto or "")
    texto = texto.encode("ascii", "ignore").decode("ascii")
    return texto.strip().lower()


class CategoriaGasto(models.Model):
    """
    Categoría de gasto (Administración, Comercialización, Suscripciones, IT,
    Herramientas, etc.). Antes era un choice fijo en el código (`Gasto.Categoria`);
    ahora es un modelo editable desde el admin para poder sumar categorías
    nuevas sin programar ni migrar nada — el dueño del negocio las da de alta
    él mismo en "Categorías de gasto". Borrar una categoría en uso está
    bloqueado (`on_delete=PROTECT` en `Gasto`/`TopeGasto`) para no perder el
    historial de gastos ya cargados con ella.
    """

    nombre = models.CharField(_("Nombre"), max_length=50, unique=True)

    class Meta:
        verbose_name = _("Categoría de gasto")
        verbose_name_plural = _("Categorías de gasto")
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class AreaResponsable(models.Model):
    """
    Área del negocio responsable del gasto (ej: Producción, Ventas, Dirección).
    Es una clasificación aparte e independiente de `categoria`: la categoría
    dice "qué tipo de gasto es" (Administración, IT, etc.) y el área dice
    "quién lo generó / a quién se le imputa". Editable desde el admin para
    poder sumar áreas nuevas sin programar ni migrar nada. Es opcional: no
    todos los gastos necesitan tener un área asignada. Borrar un área en uso
    está bloqueado (`on_delete=PROTECT` en `Gasto`) para no perder el
    historial de gastos ya cargados con ella.
    """

    nombre = models.CharField(_("Nombre"), max_length=50, unique=True)

    class Meta:
        verbose_name = _("Área responsable")
        verbose_name_plural = _("Áreas responsables")
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class MedioPagoGasto(models.Model):
    """
    Medio de pago de un gasto (Efectivo, Transferencia, Tarjeta, etc.). Antes
    era un choice fijo en el código (`Gasto.MedioPago`); ahora es un modelo
    editable desde el admin para poder sumar medios nuevos (ej: "Ualá") sin
    programar ni migrar nada. Es opcional: no todos los gastos necesitan
    tener uno cargado. Borrar un medio en uso está bloqueado
    (`on_delete=PROTECT` en `Gasto`) para no perder el historial de gastos ya
    cargados con él.
    """

    nombre = models.CharField(_("Nombre"), max_length=50, unique=True)

    class Meta:
        verbose_name = _("Medio de pago")
        verbose_name_plural = _("Medios de pago")
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


def _default_categoria_gasto():
    """
    Categoría que se preselecciona al cargar un Gasto nuevo: "Administración"
    si existe (la que era default antes de este modelo), si no la primera que
    haya. Devuelve None si todavía no hay ninguna categoría cargada.
    """
    return (
        CategoriaGasto.objects.filter(nombre="Administración")
        .values_list("id", flat=True)
        .first()
        or CategoriaGasto.objects.order_by("id").values_list("id", flat=True).first()
    )


class Gasto(models.Model):
    """
    Un gasto operativo / de estructura del negocio: NO es un costo directo de
    producción (filamento, máquina, mano de obra) sino plata que sale por la
    operación general (administración, comercialización, suscripciones, IT).

    Se carga un Gasto por cada erogación real, con su fecha. Esa fecha define en
    qué mes/año cae en el panel. Los gastos recurrentes (suscripciones, IT) se
    marcan con `es_recurrente` + `periodicidad` para calcular el compromiso
    mensual (run-rate).

    `tipo` distingue OPERATIVO (estructura del negocio, entra en el resultado
    operativo vs ventas) de EXTRAORDINARIO (puntual y no representativo: viajes,
    imprevistos; se muestra aparte, informativo, para no distorsionar el
    resultado). Es independiente de `es_recurrente`: un gasto operativo puede
    ser único (ej: honorarios de un trámite) y no por eso es extraordinario.
    """

    class Tipo(models.TextChoices):
        OPERATIVO = "OPERATIVO", _("Operativo (estructura del negocio)")
        EXTRAORDINARIO = "EXTRAORDINARIO", _("Extraordinario (puntual, no representativo)")

    class Periodicidad(models.TextChoices):
        UNICA = "UNICA", _("Único (no se repite)")
        MENSUAL = "MENSUAL", _("Mensual")
        ANUAL = "ANUAL", _("Anual")

    categoria = models.ForeignKey(
        CategoriaGasto,
        verbose_name=_("Categoría"),
        on_delete=models.PROTECT,
        related_name="gastos",
        default=_default_categoria_gasto,
    )
    area = models.ForeignKey(
        AreaResponsable,
        verbose_name=_("Área responsable"),
        on_delete=models.PROTECT,
        related_name="gastos",
        null=True,
        blank=True,
        help_text=_("Área del negocio responsable del gasto (opcional)."),
    )
    tipo = models.CharField(
        _("Tipo"),
        max_length=20,
        choices=Tipo.choices,
        default=Tipo.OPERATIVO,
        help_text=_(
            "Operativo: gasto de estructura del negocio (entra en el resultado "
            "operativo vs ventas). Extraordinario: gasto puntual y no "
            "representativo (viajes, imprevistos) que se muestra aparte para no "
            "distorsionar el resultado."
        ),
    )
    concepto = models.CharField(
        _("Concepto"),
        max_length=150,
        help_text=_("Qué gasto es (ej: Contador, Google Workspace, Publicidad Instagram)."),
    )
    monto = models.DecimalField(_("Monto ($)"), max_digits=12, decimal_places=2)
    fecha = models.DateField(
        _("Fecha"),
        default=timezone.localdate,
        help_text=_("Fecha del gasto. Define en qué mes/año cae en el panel."),
    )
    proveedor = models.CharField(_("Proveedor"), max_length=150, blank=True)
    medio_pago = models.ForeignKey(
        MedioPagoGasto,
        verbose_name=_("Medio de pago"),
        on_delete=models.PROTECT,
        related_name="gastos",
        null=True,
        blank=True,
    )
    es_recurrente = models.BooleanField(
        _("Es recurrente"),
        default=False,
        help_text=_(
            "Marcalo si es un gasto fijo que se repite (suscripción, abono). "
            "Se usa para calcular el compromiso mensual (run-rate)."
        ),
    )
    periodicidad = models.CharField(
        _("Periodicidad"),
        max_length=10,
        choices=Periodicidad.choices,
        default=Periodicidad.UNICA,
        help_text=_("Si es recurrente, cada cuánto se paga (para el compromiso mensual)."),
    )
    cuota_actual = models.PositiveSmallIntegerField(
        _("Cuota actual"),
        null=True,
        blank=True,
        help_text=_(
            "Si este gasto es una cuota de un plan de pagos (ej: una impresora "
            "en 12 cuotas), qué número de cuota es este pago puntual (ej: 4 si "
            "es la cuota 4 de 12). Se usa junto con \"Cuotas totales\"."
        ),
    )
    cuotas_totales = models.PositiveSmallIntegerField(
        _("Cuotas totales"),
        null=True,
        blank=True,
        help_text=_(
            "Cuántas cuotas tiene el plan de pagos en total. Completalo junto "
            "con \"Cuota actual\" para que la proyección anual del compromiso "
            "mensual no siga contando este gasto después de terminar de "
            "pagarse. Dejalo vacío si no aplica (gasto recurrente indefinido)."
        ),
    )
    recurrente = models.ForeignKey(
        "GastoRecurrente",
        verbose_name=_("Gasto recurrente"),
        on_delete=models.SET_NULL,
        related_name="gastos",
        null=True,
        blank=True,
        help_text=_(
            "De qué gasto recurrente (suscripción, plan en cuotas) es el pago de "
            "este mes. Se completa solo al cargarlo desde «Gastos recurrentes»."
        ),
    )
    notas = models.TextField(_("Notas"), blank=True)
    created_at = models.DateTimeField(_("Creado"), auto_now_add=True)
    updated_at = models.DateTimeField(_("Actualizado"), auto_now=True)

    class Meta:
        verbose_name = _("Gasto")
        verbose_name_plural = _("Gastos")
        ordering = ["-fecha", "-id"]

    def __str__(self):
        return f"{self.categoria} · {self.concepto} (${self.monto})"

    def save(self, *args, **kwargs):
        old_fecha = (
            Gasto.objects.filter(pk=self.pk).values_list("fecha", flat=True).first()
            if self.pk
            else None
        )
        if not self.pk and not self.recurrente_id:
            # Gasto nuevo cargado a mano o por Roque con el mismo nombre que un
            # gasto recurrente activo → queda vinculado a esa plantilla (así el
            # mes figura como cargado y no se carga dos veces).
            GastoRecurrente.vincular_si_corresponde(self)
        super().save(*args, **kwargs)
        self._autogenerar_movimiento_caja()
        if old_fecha and old_fecha != self.fecha:
            # Fecha editada → el borrador automático de caja la acompaña.
            from caja.models import MovimientoCaja

            MovimientoCaja.sincronizar_fecha_borradores(self.fecha, gasto=self)

    def _autogenerar_movimiento_caja(self):
        """
        Si el medio de pago de este gasto es de "caja inmediata" (Efectivo,
        Transferencia, Mercado Pago o Ualá — tarjeta y cuotas SIEMPRE se
        cargan a mano) y hay una única `CuentaCaja` configurada para ese
        medio, crea un borrador de `MovimientoCaja` (EGRESO) para que el
        dueño lo revise y confirme desde el Panel de caja. Import diferido
        para evitar un ciclo (`caja` depende de `gastos`, no al revés).
        Idempotente: no duplica el borrador automático de un mismo gasto.
        """
        if not self.medio_pago_id:
            return
        codigo = _NOMBRE_A_CODIGO_MEDIO_PAGO.get(_normalizar(self.medio_pago.nombre))
        if not codigo:
            return

        from caja.models import CuentaCaja, MovimientoCaja

        # Si el gasto ya tiene CUALQUIER movimiento de caja (automático o
        # cargado a mano en el Panel de caja), no se agrega otro: sería un
        # egreso duplicado.
        if MovimientoCaja.objects.filter(gasto=self).exists():
            return

        # Misma regla que usa Roque (01/12/2026): con una sola cuenta para el
        # medio, esa; con varias (ej. «Mercado Pago», «Horas maquinas» y
        # «Mano de obra» con medio Mercado Pago), la que se llama como el
        # medio. Antes, con varias cuentas no se generaba nada.
        cuenta = CuentaCaja.para_medio(codigo, self.medio_pago.nombre)
        if not cuenta:
            return

        MovimientoCaja.crear_borrador_automatico(
            cuenta=cuenta,
            tipo=MovimientoCaja.Tipo.EGRESO,
            monto=self.monto,
            fecha=self.fecha,
            concepto=gettext("Gasto #%(pk)s — %(concepto)s")
            % {"pk": self.pk, "concepto": self.concepto},
            gasto=self,
        )

    def clean(self):
        super().clean()
        if bool(self.cuotas_totales) != bool(self.cuota_actual):
            raise ValidationError(
                _(
                    "Completá tanto \"Cuota actual\" como \"Cuotas totales\", o "
                    "dejá los dos vacíos."
                )
            )
        if (
            self.cuotas_totales
            and self.cuota_actual
            and self.cuota_actual > self.cuotas_totales
        ):
            raise ValidationError(
                _("La \"Cuota actual\" no puede ser mayor que las \"Cuotas totales\".")
            )

    @property
    def meses_restantes(self) -> int | None:
        """
        Cuotas que faltan pagar DESPUÉS de esta (para no proyectar el
        compromiso mensual más allá de cuando termina el plan de pagos).
        None = indefinido / no aplica (no es un gasto en cuotas).
        """
        if not (self.cuotas_totales and self.cuota_actual):
            return None
        return max(self.cuotas_totales - self.cuota_actual, 0)

    @property
    def monthly_equivalent(self) -> Decimal:
        """Equivalente mensual del gasto recurrente (para el run-rate)."""
        if not self.es_recurrente:
            return Decimal("0")
        monto = Decimal(self.monto or 0)
        if self.periodicidad == self.Periodicidad.ANUAL:
            return (monto / Decimal("12")).quantize(Decimal("0.01"))
        # Mensual (o recurrente sin periodicidad clara): cuenta el monto completo.
        return monto.quantize(Decimal("0.01"))


class GastoRecurrente(models.Model):
    """
    Plantilla de un gasto que se repite (01/12/2026): una suscripción (Claude,
    Tripo, Meli+), un abono anual (dominio) o un plan en cuotas (impresora en
    12 cuotas). Se carga UNA vez con sus datos de siempre; después, cada mes,
    desde la lista de «Gastos recurrentes» se marca «Ya lo pagué» y se crea el
    Gasto del mes con todo completo (categoría, área, medio, número de cuota)
    y su egreso de caja.

    `duracion` distingue lo que tiene fin (plan en cuotas: deja de pedirse al
    pagar la última) de lo que no (suscripción: se pide todos los meses hasta
    que se desmarca «Activo»).
    """

    class Periodicidad(models.TextChoices):
        MENSUAL = "MENSUAL", _("Mensual")
        ANUAL = "ANUAL", _("Anual")

    class Duracion(models.TextChoices):
        INDEFINIDA = "INDEFINIDA", _("Sin fin (suscripción, abono)")
        EN_CUOTAS = "EN_CUOTAS", _("Con fin (plan en cuotas)")

    class Estado(models.TextChoices):
        PENDIENTE = "PENDIENTE", _("Falta cargar")
        CARGADO = "CARGADO", _("Cargado")
        TERMINADO = "TERMINADO", _("Terminado (se pagó la última cuota)")
        PAUSADO = "PAUSADO", _("Dado de baja")

    concepto = models.CharField(
        _("Concepto"),
        max_length=150,
        help_text=_(
            "Nombre del gasto, igual que lo cargás siempre (ej: Suscripción "
            "Claude). Un gasto nuevo con este mismo nombre queda vinculado solo."
        ),
    )
    categoria = models.ForeignKey(
        CategoriaGasto,
        verbose_name=_("Categoría"),
        on_delete=models.PROTECT,
        related_name="recurrentes",
    )
    area = models.ForeignKey(
        AreaResponsable,
        verbose_name=_("Área responsable"),
        on_delete=models.PROTECT,
        related_name="recurrentes",
        null=True,
        blank=True,
    )
    medio_pago = models.ForeignKey(
        MedioPagoGasto,
        verbose_name=_("Medio de pago"),
        on_delete=models.PROTECT,
        related_name="recurrentes",
        null=True,
        blank=True,
    )
    proveedor = models.CharField(_("Proveedor"), max_length=150, blank=True)
    monto = models.DecimalField(
        _("Monto habitual ($)"),
        max_digits=12,
        decimal_places=2,
        help_text=_(
            "Lo que se paga normalmente. Si un mes cambia (ej: por el dólar), "
            "corregilo acá antes de marcar «Ya lo pagué»."
        ),
    )
    periodicidad = models.CharField(
        _("Cada cuánto se paga"),
        max_length=10,
        choices=Periodicidad.choices,
        default=Periodicidad.MENSUAL,
    )
    dia_de_pago = models.PositiveSmallIntegerField(
        _("Día de pago"),
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(31)],
        help_text=_("Día del mes en que se cobra (para la fecha del gasto)."),
    )
    duracion = models.CharField(
        _("Duración"),
        max_length=12,
        choices=Duracion.choices,
        default=Duracion.INDEFINIDA,
        help_text=_(
            "Sin fin: suscripciones y abonos, se piden hasta que lo des de baja. "
            "Con fin: planes en cuotas, dejan de pedirse al pagar la última."
        ),
    )
    cuotas_totales = models.PositiveSmallIntegerField(
        _("Cuotas totales"),
        null=True,
        blank=True,
        help_text=_("Solo si tiene fin: cuántas cuotas tiene el plan (ej: 12)."),
    )
    activo = models.BooleanField(
        _("Activo"),
        default=True,
        help_text=_("Desmarcalo cuando des de baja la suscripción: deja de pedirse."),
    )
    notas = models.TextField(_("Notas"), blank=True)
    created_at = models.DateTimeField(_("Creado"), auto_now_add=True)
    updated_at = models.DateTimeField(_("Actualizado"), auto_now=True)

    class Meta:
        verbose_name = _("Gasto recurrente")
        verbose_name_plural = _("Gastos recurrentes")
        ordering = ["-activo", "concepto"]

    def __str__(self):
        return self.concepto

    def clean(self):
        super().clean()
        if self.duracion == self.Duracion.EN_CUOTAS and not self.cuotas_totales:
            raise ValidationError(
                {"cuotas_totales": _("Si tiene fin, decí cuántas cuotas tiene el plan.")}
            )
        if self.duracion == self.Duracion.INDEFINIDA:
            self.cuotas_totales = None

    # --- cuotas ---------------------------------------------------------

    @property
    def tiene_fin(self) -> bool:
        return self.duracion == self.Duracion.EN_CUOTAS

    @property
    def ultima_cuota(self) -> int:
        """Número de la última cuota cargada (0 si todavía ninguna)."""
        if not self.pk:
            return 0
        maxima = self.gastos.aggregate(m=models.Max("cuota_actual"))["m"]
        return maxima or self.gastos.count()

    @property
    def proxima_cuota(self) -> int | None:
        return self.ultima_cuota + 1 if self.tiene_fin else None

    @property
    def terminado(self) -> bool:
        return bool(self.tiene_fin and self.cuotas_totales and self.ultima_cuota >= self.cuotas_totales)

    @property
    def monthly_equivalent(self) -> Decimal:
        monto = Decimal(self.monto or 0)
        if self.periodicidad == self.Periodicidad.ANUAL:
            return (monto / Decimal("12")).quantize(Decimal("0.01"))
        return monto.quantize(Decimal("0.01"))

    # --- período --------------------------------------------------------

    def gasto_del_periodo(self, hoy=None):
        """El gasto ya cargado que cubre el período actual: mismo mes si es
        mensual; los últimos 12 meses si es anual. None si falta."""
        hoy = hoy or timezone.localdate()
        if not self.pk:
            return None
        if self.periodicidad == self.Periodicidad.ANUAL:
            try:
                desde = hoy.replace(year=hoy.year - 1)
            except ValueError:  # 29 de febrero
                desde = hoy.replace(year=hoy.year - 1, day=28)
            return self.gastos.filter(fecha__gt=desde, fecha__lte=hoy).order_by("-fecha").first()
        return self.gastos.filter(fecha__year=hoy.year, fecha__month=hoy.month).first()

    def estado(self, hoy=None) -> str:
        if not self.activo:
            return self.Estado.PAUSADO
        if self.terminado:
            return self.Estado.TERMINADO
        if self.gasto_del_periodo(hoy):
            return self.Estado.CARGADO
        return self.Estado.PENDIENTE

    def fecha_sugerida(self, hoy=None):
        """El día de pago de este mes (si todavía no llegó, hoy)."""
        import calendar

        hoy = hoy or timezone.localdate()
        ultimo = calendar.monthrange(hoy.year, hoy.month)[1]
        fecha = hoy.replace(day=min(self.dia_de_pago, ultimo))
        return min(fecha, hoy)

    # --- acciones -------------------------------------------------------

    def cargar_pago(self, hoy=None, quien=""):
        """
        «Ya lo pagué»: crea el Gasto del período con los datos de la plantilla
        (y el número de cuota si tiene fin) y deja su egreso de caja
        CONFIRMADO (el que lo marca es quien confirma que la plata salió).
        No hace nada dos veces: si el período ya está cargado, terminado o
        dado de baja, avisa y no crea nada.
        """
        from django.db import transaction

        hoy = hoy or timezone.localdate()
        estado = self.estado(hoy)
        if estado != self.Estado.PENDIENTE:
            raise ValidationError(
                gettext("«%(c)s»: %(e)s, no hay nada para cargar.")
                % {"c": self.concepto, "e": self.Estado(estado).label.lower()}
            )
        with transaction.atomic():
            cuota = self.proxima_cuota
            g = Gasto(
                recurrente=self,
                categoria=self.categoria,
                area=self.area,
                medio_pago=self.medio_pago,
                proveedor=self.proveedor,
                concepto=self.concepto,
                monto=self.monto,
                fecha=self.fecha_sugerida(hoy),
                tipo=Gasto.Tipo.OPERATIVO,
                es_recurrente=True,
                periodicidad=self.periodicidad,
                cuota_actual=cuota,
                cuotas_totales=self.cuotas_totales if cuota else None,
                notas=(
                    gettext("Cargado desde Gastos recurrentes")
                    + (f" · {quien}" if quien else "")
                ),
            )
            g.full_clean()
            g.save()
            from caja.models import MovimientoCaja

            MovimientoCaja.objects.filter(
                gasto=g, origen_automatico=True, estado=MovimientoCaja.Estado.BORRADOR
            ).update(estado=MovimientoCaja.Estado.CONFIRMADO)
        return g

    @classmethod
    def vincular_si_corresponde(cls, gasto):
        """Si un gasto NUEVO se llama igual que un único gasto recurrente activo
        y sin terminar, lo vincula (y le pone el número de cuota)."""
        nombre = _normalizar(gasto.concepto)
        if not nombre:
            return None
        candidatos = [
            r for r in cls.objects.filter(activo=True)
            if _normalizar(r.concepto) == nombre and not r.terminado
        ]
        if len(candidatos) != 1:
            return None
        r = candidatos[0]
        gasto.recurrente = r
        gasto.es_recurrente = True
        gasto.periodicidad = r.periodicidad
        if r.tiene_fin and not gasto.cuota_actual:
            gasto.cuota_actual = r.proxima_cuota
            gasto.cuotas_totales = r.cuotas_totales
        return r


class TopeGasto(models.Model):
    """
    Tope (presupuesto) mensual por categoría de gasto. En el panel se compara el
    gasto real del período contra este tope y se avisa si se excede.
    """

    categoria = models.ForeignKey(
        CategoriaGasto,
        verbose_name=_("Categoría"),
        on_delete=models.PROTECT,
        related_name="topes",
        unique=True,
    )
    monto_mensual = models.DecimalField(
        _("Tope mensual ($)"),
        max_digits=12,
        decimal_places=2,
        default=Decimal("0"),
        help_text=_("Gasto máximo esperado por mes para esta categoría. 0 = sin tope."),
    )
    created_at = models.DateTimeField(_("Creado"), auto_now_add=True)
    updated_at = models.DateTimeField(_("Actualizado"), auto_now=True)

    class Meta:
        verbose_name = _("Tope de gasto (presupuesto)")
        verbose_name_plural = _("Topes de gasto (presupuestos)")
        ordering = ["categoria__nombre"]

    def __str__(self):
        from django.utils.translation import gettext
        return gettext("Tope %(categoria)s: $%(monto)s/mes") % {
            "categoria": self.categoria,
            "monto": self.monto_mensual,
        }


class PanelGastos(Gasto):
    """Proxy para tener en el admin la página 'Panel de gastos' (solo lectura)."""

    class Meta:
        proxy = True
        verbose_name = _("Panel de gastos")
        verbose_name_plural = _("Panel de gastos")

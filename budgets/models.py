import math
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy as _

from inventory.models import Aggregate, Filament


def _dec(value) -> Decimal:
    """
    Normaliza un valor a Decimal. Los DecimalField con default=0 son int en
    memoria hasta que el objeto pasa por la DB; sin esto, multiplicar dos
    campos recién creados da un int y `.quantize()` revienta.
    """
    return value if isinstance(value, Decimal) else Decimal(str(value or 0))


# ---- Precio recomendado (30/12/2026) ----
# La regla del dueño: el costo tiene que ser como mucho el 35 % del precio, o sea que de cada $100 que se
# cobran, $65 son ganancia (65 % SOBRE EL PRECIO, no sobre el costo: costo $10.000 → precio $28.571, no $16.500).
# En cada canal la ganancia objetivo se cuenta DESPUÉS de comisiones, impuestos, cargo fijo y envío, y cada
# canal tiene la suya (`CanalVenta.ganancia_objetivo_percent`: Mercado Libre 35 %, Página Web 60 %).
# El precio recomendado es solo una referencia: nunca pisa el precio cargado a mano.
GANANCIA_OBJETIVO_DIRECTA = Decimal("65")
# Debajo del objetivo pero a menos de estos puntos = amarillo; más lejos o perdiendo plata = rojo.
TOLERANCIA_AMARILLO = Decimal("15")


def redondear_precio(valor) -> Decimal:
    """Redondea un precio HACIA ARRIBA a los $100 (redondear para abajo dejaría la ganancia por debajo del objetivo)."""
    return (Decimal(math.ceil(_dec(valor) / Decimal("100"))) * Decimal("100")).quantize(Decimal("0.01"))


def estado_ganancia(margen, objetivo) -> str:
    """Semáforo de la ganancia sobre el precio: 'ok' (llega al objetivo), 'cerca' (a menos de
    TOLERANCIA_AMARILLO puntos) o 'bajo' (más lejos, o vendiendo a pérdida)."""
    margen, objetivo = _dec(margen), _dec(objetivo)
    if margen >= objetivo:
        return "ok"
    if margen > 0 and margen >= objetivo - TOLERANCIA_AMARILLO:
        return "cerca"
    return "bajo"


# ===========================================================================
#  COSTEO DE PRODUCTOS  +  PRESUPUESTOS
#
#  La idea:
#   - Producto: el costeo de UNA pieza/producto. Define materiales, máquina,
#     mano de obra y margen, y calcula su costo y precio de venta por unidad.
#     Se carga una sola vez y se reutiliza.
#   - Presupuesto: una cotización para un cliente. Agrupa varios productos
#     ya costeados, cada uno con su cantidad, y suma el total. Al aprobarlo,
#     descuenta del inventario la materia prima de todos sus productos.
# ===========================================================================


class Producto(models.Model):
    """
    Costeo de un producto/pieza. Describe el consumo de UNA unidad
    (líneas de filamento y agregados) más los costos de impresión, máquina
    y mano de obra, y calcula su costo y precio de venta unitario.
    """

    class Priority(models.IntegerChoices):
        ALTA = 1, _("Alta")
        MEDIA = 2, _("Media")
        BAJA = 3, _("Baja")
        SIN = 9, _("Sin prioridad")

    name = models.CharField(_("Nombre / pieza"), max_length=200)
    sku = models.CharField(
        _("SKU"),
        max_length=64,
        unique=True,
        blank=True,
        null=True,
        help_text=_(
            "Código único de catálogo, el mismo que usa este producto en la "
            "página web y en Mercado Libre (se autogenera ahí con el formato "
            "'MARCA-CATEGORIA-NNNNNN', ej. 'LUMY-COR-000037', opcionalmente "
            "con '-COLOR-TAMAÑO' al final si el producto los tiene cargados; "
            "ver `Product.generate_sku()` en el backend de la web). Cargalo a "
            "mano acá para poder ubicar rápido a qué costeo corresponde cada "
            "venta. Opcional: dejalo vacío si el producto todavía no se "
            "publicó en ningún canal."
        ),
    )
    description = models.TextField(_("Descripción"), blank=True)

    priority = models.PositiveSmallIntegerField(
        _("Prioridad en la cola"),
        choices=Priority.choices,
        default=Priority.SIN,
        help_text=_(
            "Define en qué orden entra a la cola de producción: prioridad más "
            "alta se imprime antes. 'Sin prioridad' va al final de la cola."
        ),
    )

    is_multicolor = models.BooleanField(
        _("Multicolor (AMS)"),
        default=False,
        help_text=_(
            "Marcá si la pieza usa varios colores/filamentos en simultáneo. "
            "Solo se puede imprimir en máquinas con AMS (ej. Bambu Lab), no en la Ender."
        ),
    )

    # --- Impresión y máquina ---
    # Las horas de máquina y el filamento ya NO viven acá: ahora están en cada
    # Pieza (ver modelo Pieza). El producto suma las piezas para sus totales.
    machine_cost_per_hour = models.DecimalField(
        _("Costo de máquina por hora"), max_digits=10, decimal_places=2, default=300
    )
    waste_percent = models.DecimalField(
        _("Merma de material (%)"),
        max_digits=5,
        decimal_places=2,
        default=5,
        help_text=_(
            "Desperdicio de filamento por purga (multicolor), soportes y fallas. "
            "Se aplica sobre el costo y el consumo de material."
        ),
    )

    # --- Mano de obra / post-proceso ---
    post_processing_minutes = models.DecimalField(
        _("Post-proceso por pieza (min)"),
        max_digits=7,
        decimal_places=2,
        default=1,
        help_text=_("Tiempo de armado, lijado, pintado, pegado de agregados, etc."),
    )
    labor_cost_per_hour = models.DecimalField(
        _("Costo de mano de obra por hora"), max_digits=10, decimal_places=2, default=5000
    )

    # --- Precio ---
    sale_price = models.DecimalField(
        _("Precio de venta"),
        max_digits=10,
        decimal_places=2,
        default=0,
        help_text=_(
            "Precio final al que se vende UNA unidad. Se carga a mano en base al "
            "costo (ver arriba); no se recalcula solo si cambian los costos."
        ),
    )

    # --- Ecommerce: sincronización con 3darg-backend ---
    # Este `Producto` representa el costeo de un "presupuesto" compartido
    # (ej: "Cortante 4cm", "Shaker grande"), NO un diseño puntual del
    # catálogo. Del otro lado, en 3darg-backend, esto crea/actualiza un
    # `CostTemplate` (identificado por una referencia estable, no por el
    # nombre — ver `external_ref` más abajo) al que después se enganchan,
    # a mano desde el admin de 3darg-backend, todos los `ProductVariant`
    # que comparten ese presupuesto. Ver `save()` más abajo y
    # `config/api_3darg.py::sync_costeo_ecommerce()`.
    es_producto_ecommerce = models.BooleanField(
        _("Es producto de ecommerce"),
        default=False,
        help_text=_(
            "Marcá esto cuando este costeo representa un presupuesto "
            "compartido por muchos diseños del catálogo de 3darg-backend "
            "(ej: \"Cortante 4cm\", \"Shaker grande\"), no un diseño puntual. "
            "Al guardar con esto activo, se le avisa a 3darg-backend para "
            "que cree o actualice el template de costo correspondiente "
            "('Nombre del template' abajo) con el precio y las medidas de "
            "acá — y republique en Mercado Libre los productos de catálogo "
            "que ya estén vinculados a ese template. Qué diseños/variantes "
            "quedan vinculados a cada template se elige a mano desde el "
            "admin de 3darg-backend, no se toca desde acá."
        ),
    )
    ecommerce_template_name = models.CharField(
        _("Nombre del template (3darg-backend)"),
        max_length=100,
        blank=True,
        help_text=_(
            "Obligatorio si 'Es producto de ecommerce' está marcado. Nombre "
            "libre del template de costo compartido (ej: \"Cortante 4cm\", "
            "\"Shaker grande\") — no hace falta que coincida con ningún "
            "valor fijo. La sincronización usa una referencia interna "
            "estable (el ID de este Producto) para encontrar el template "
            "del lado de 3darg-backend, así que renombrarlo acá más "
            "adelante no rompe el link ya hecho."
        ),
    )
    weight_kg = models.DecimalField(
        _("Peso (kg)"),
        max_digits=6,
        decimal_places=3,
        null=True,
        blank=True,
        help_text=_(
            "Mismo campo que `Product.weight_kg` en 3darg-backend (lo usa "
            "Mercado Libre para calcular el envío) — se sincroniza tal cual, "
            "sin conversión."
        ),
    )
    length_cm = models.DecimalField(_("Largo (cm)"), max_digits=6, decimal_places=2, null=True, blank=True)
    width_cm = models.DecimalField(_("Ancho (cm)"), max_digits=6, decimal_places=2, null=True, blank=True)
    height_cm = models.DecimalField(_("Alto (cm)"), max_digits=6, decimal_places=2, null=True, blank=True)

    # --- Archivo del modelo (solo local por ahora) ---
    gcode = models.TextField(
        _("G-code"),
        blank=True,
        help_text=_("Pegá acá el g-code del laminador (opcional)."),
    )
    model_file = models.FileField(
        _("Archivo .3mf / modelo"),
        upload_to="productos/",
        blank=True,
        help_text=_("Subí el .3mf o archivo del modelo (opcional, solo desarrollo local)."),
    )

    # --- Stock de productos terminados ---
    stock_quantity = models.PositiveIntegerField(
        _("Stock de productos terminados"),
        default=0,
        help_text=_(
            "Unidades de este producto ya terminadas (armadas) y disponibles "
            "para entregar sin imprimir. Sube al completar un pedido de stock."
        ),
    )
    min_stock = models.PositiveIntegerField(
        _("Stock mínimo de terminados"),
        default=0,
        help_text=_(
            "Cuántas unidades terminadas querés tener siempre en stock. Si el "
            "stock baja de este número, el producto aparece como 'a reponer'. "
            "0 = no se controla el mínimo."
        ),
    )

    is_active = models.BooleanField(_("Activo"), default=True)
    created_at = models.DateTimeField(_("Creado"), auto_now_add=True)
    updated_at = models.DateTimeField(_("Actualizado"), auto_now=True)

    # --- Costeo verificado (26/11/2026) ---
    # Alguien de Producción revisó que los datos de producción (piezas por impresión, minutos, gramos, merma,
    # insumos) son reales. `costeo_huella` es la foto de esos datos al verificarlos: si después cambia cualquiera,
    # la verificación se cae sola (ver `costeo_verificado`) y Roque no deja descontar stock con datos sin revisar.
    costeo_verificado_por = models.CharField(_("Costeo verificado por"), max_length=60, blank=True)
    costeo_verificado_el = models.DateTimeField(_("Costeo verificado el"), null=True, blank=True)
    costeo_huella = models.CharField(_("Huella del costeo verificado"), max_length=64, blank=True, editable=False)

    # --- Handoff diseño → producción ---
    diseno_listo = models.BooleanField(
        _("Diseño listo"),
        default=False,
        help_text=_(
            "Marcá cuando el modelo/gcode ya está terminado y revisado, listo "
            "para que producción lo tenga en cuenta al imprimir."
        ),
    )
    diseno_listo_at = models.DateTimeField(
        _("Diseño marcado listo el"), null=True, blank=True
    )

    # --- Etapa de diseño (27/11/2026) ---
    # Un producto nuevo (incluida una personalización, que es un producto propio) se da de alta apenas se vende, con
    # precio provisorio, y queda En diseño. Va y viene con el cliente (Esperando aprobación del cliente) y SOLO Lucas
    # (permiso `marcar_diseno_listo`) lo pasa a Diseño listo: eso cierra diseño y cotización y recién ahí se imprime.
    # `diseno_listo` (booleano) se mantiene como espejo de estado_diseno == LISTO porque lo usa todo el resto.
    class EstadoDiseno(models.TextChoices):
        EN_DISENO = "EN_DISENO", _("En diseño")
        ESPERANDO_CLIENTE = "ESPERANDO_CLIENTE", _("Esperando aprobación del cliente")
        LISTO = "LISTO", _("Diseño listo")

    RONDAS_SIN_CARGO = 1  # desde la 2ª ida y vuelta con el cliente se cobra el rediseño

    estado_diseno = models.CharField(
        _("Etapa de diseño"), max_length=20, choices=EstadoDiseno.choices, default=EstadoDiseno.EN_DISENO,
        help_text=_("En diseño → Esperando aprobación del cliente (se puede ir y volver) → Diseño listo. "
                    "Diseño listo lo marca solo Lucas: cierra el diseño y el precio."),
    )
    rondas_cliente = models.PositiveSmallIntegerField(
        _("Idas y vueltas con el cliente"), default=0,
        help_text=_("Suma 1 cada vez que el diseño se manda al cliente. Desde la 2ª se cobra rediseño."),
    )

    class Meta:
        verbose_name = _("Costeo de producto")
        verbose_name_plural = _("Costeo de productos")
        permissions = [
            ("marcar_diseno_listo", "Puede marcar Diseño listo (cierra diseño y cotización)"),
        ]
        # Por última modificación (el más reciente primero), no alfabético:
        # así lo que se tocó hace poco queda arriba del listado.
        ordering = ["-updated_at"]

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if self.es_producto_ecommerce and not self.ecommerce_template_name:
            raise ValidationError({
                "ecommerce_template_name": _(
                    "Elegí un nombre para el template de costo compartido, "
                    "así se puede sincronizar el precio/medidas con "
                    "3darg-backend."
                )
            })

    @property
    def cobra_rediseno(self) -> bool:
        return self.rondas_cliente > self.RONDAS_SIN_CARGO

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        previous_ready = False
        previous_estado = None
        if self.pk:
            prev = Producto.objects.filter(pk=self.pk).values("diseno_listo", "estado_diseno").first() or {}
            previous_ready = prev.get("diseno_listo") or False
            previous_estado = prev.get("estado_diseno")

        # Espejo entre la etapa y el booleano: manda lo que haya cambiado.
        E = Producto.EstadoDiseno
        if self.diseno_listo != previous_ready and self.estado_diseno == (previous_estado or self.estado_diseno):
            self.estado_diseno = E.LISTO if self.diseno_listo else E.EN_DISENO
        else:
            self.diseno_listo = self.estado_diseno == E.LISTO
        entra_a_cliente = self.estado_diseno == E.ESPERANDO_CLIENTE and previous_estado != E.ESPERANDO_CLIENTE
        if entra_a_cliente:
            self.rondas_cliente = (self.rondas_cliente or 0) + 1
            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                kwargs["update_fields"] = set(update_fields) | {"rondas_cliente", "diseno_listo", "estado_diseno"}

        just_marked_ready = self.diseno_listo and not previous_ready

        if just_marked_ready:
            self.diseno_listo_at = timezone.now()
        elif not self.diseno_listo:
            self.diseno_listo_at = None

        super().save(*args, **kwargs)

        if is_new:
            # Un producto nuevo arranca informando sus gastos de venta en
            # todos los canales activos (Mercado Libre, página web, etc.) sin
            # tener que agregarlos a mano uno por uno — ver `CanalVenta`.
            for canal in CanalVenta.objects.filter(is_active=True):
                ProductoCanalPrecio.objects.get_or_create(producto=self, canal=canal)

        if entra_a_cliente and self.cobra_rediseno:
            from config.slack import notificar

            notificar(
                "diseno_listo",
                f":moneybag: *{self.name}*: va la ida y vuelta n.º {self.rondas_cliente} con el cliente — "
                f"corresponde cobrar el rediseño.",
            )

        if just_marked_ready:
            self.liberar_pedidos_esperando()

            from config.slack import notificar

            notificar(
                "diseno_listo",
                f":white_check_mark: *{self.name}* tiene el diseño listo — ya se puede poner a imprimir.",
            )

        # Sincronización con 3darg-backend (ver `clean()`: con 'es_producto_ecommerce'
        # activo, 'ecommerce_template_name' siempre está cargado acá). `sync_result`
        # NO es un campo de DB — es un atributo transitorio para que
        # `ProductoAdmin.save_model()` muestre feedback inmediato de qué pasó.
        self.sync_result = None
        if self.es_producto_ecommerce and self.ecommerce_template_name:
            from config.api_3darg import sync_costeo_ecommerce

            self.sync_result = sync_costeo_ecommerce(self)

    @property
    def is_low_stock(self) -> bool:
        """True si se controla un mínimo y el stock de terminados está por debajo."""
        return self.min_stock > 0 and self.stock_quantity < self.min_stock

    @property
    def stock_to_make(self) -> int:
        """Unidades terminadas que faltan para llegar al mínimo (0 si está ok)."""
        return max(self.min_stock - self.stock_quantity, 0)

    # ---- Costos calculados (todos por UNA unidad) ----

    @property
    def waste_multiplier(self) -> Decimal:
        return Decimal("1") + (self.waste_percent / Decimal("100"))

    def huella_costeo(self) -> str:
        """Foto de los datos de producción: merma, piezas (unidades, piezas por impresión, minutos, gramos por
        filamento) e insumos. Si cambia cualquiera, cambia la huella."""
        import hashlib
        import json

        def n(x):  # 5 y 5.00 son lo mismo (en memoria vs. leído de la base)
            return f"{_dec(x):.2f}"

        piezas = sorted(
            [pp.pieza_id, pp.units_needed, pp.pieza.pieces_per_gcode, n(pp.pieza.print_time_minutes),
             sorted([fl.filament_id, n(fl.grams_used)] for fl in pp.pieza.filament_lines.all())]
            for pp in self.producto_piezas.select_related("pieza").all()
        )
        insumos = sorted([li.aggregate_id, n(li.quantity)] for li in self.aggregate_lines.all())
        datos = json.dumps([n(self.waste_percent), piezas, insumos], separators=(",", ":"))
        return hashlib.sha256(datos.encode()).hexdigest()

    @property
    def costeo_verificado(self) -> bool:
        return bool(self.costeo_huella) and self.costeo_huella == self.huella_costeo()

    def verificar_costeo(self, quien: str):
        """Con update() y no save(): verificar no cambia nada de lo que usa la tienda, así que no tiene que disparar
        la sincronización con 3darg-backend (que hace save() y, si la tienda tarda, frenaba la verificación)."""
        self.costeo_verificado_por = quien[:60]
        self.costeo_verificado_el = timezone.now()
        self.costeo_huella = self.huella_costeo()
        Producto.objects.filter(pk=self.pk).update(
            costeo_verificado_por=self.costeo_verificado_por, costeo_verificado_el=self.costeo_verificado_el,
            costeo_huella=self.costeo_huella)

    # ---- Totales de las piezas (sumatoria de todas las piezas del producto) ----

    @property
    def total_filament_grams(self) -> Decimal:
        """Gramos de filamento de UN producto: suma de todas sus piezas.

        Sin `.select_related("pieza")` a propósito: cuando el queryset de
        Producto viene con `prefetch_related("producto_piezas__pieza__...")`
        (changelist/admin/métricas, que son los lugares donde esto se llama
        en bucle sobre muchos productos), `self.producto_piezas.all()` sirve
        del cache ya prefetcheado — en cambio `.select_related(...).all()`
        clona el queryset y dispara una consulta nueva por cada llamada,
        ignorando el prefetch (era la causa real de las páginas lentas).
        """
        return sum(
            (pp.filament_grams for pp in self.producto_piezas.all()),
            Decimal("0"),
        ).quantize(Decimal("0.01"))

    @property
    def total_machine_hours(self) -> Decimal:
        """Horas de máquina de UN producto: suma de todas sus piezas."""
        return sum(
            (pp.machine_hours for pp in self.producto_piezas.all()),
            Decimal("0"),
        ).quantize(Decimal("0.01"))

    @property
    def print_time_hours(self) -> Decimal:
        """
        Compatibilidad: horas de impresión de UN producto. Antes era un campo;
        ahora se calcula sumando las piezas. Se mantiene el nombre para no romper
        el cálculo de la cola de producción.
        """
        return self.total_machine_hours

    @property
    def needs_ams(self) -> bool:
        """True si alguna pieza del producto necesita AMS (multicolor)."""
        return any(
            pp.pieza.requires_ams
            for pp in self.producto_piezas.all()
        )

    @property
    def material_cost(self) -> Decimal:
        """Costo de filamento de UN producto, sin merma (suma de las piezas)."""
        return sum(
            (pp.material_cost for pp in self.producto_piezas.all()),
            Decimal("0"),
        ).quantize(Decimal("0.01"))

    @property
    def material_waste_cost(self) -> Decimal:
        """Costo del desperdicio de material de UN producto."""
        return (self.material_cost * (self.waste_percent / Decimal("100"))).quantize(
            Decimal("0.01")
        )

    @property
    def aggregate_cost(self) -> Decimal:
        """Costo de agregados de UN producto."""
        return sum(
            (line.line_cost for line in self.aggregate_lines.all()), Decimal("0")
        )

    @property
    def machine_cost(self) -> Decimal:
        return (self.total_machine_hours * _dec(self.machine_cost_per_hour)).quantize(
            Decimal("0.01")
        )

    @property
    def labor_cost(self) -> Decimal:
        post_processing_hours = _dec(self.post_processing_minutes) / Decimal("60")
        return (post_processing_hours * _dec(self.labor_cost_per_hour)).quantize(
            Decimal("0.01")
        )

    @property
    def unit_cost(self) -> Decimal:
        """Costo total de producir UNA pieza."""
        return (
            self.material_cost
            + self.material_waste_cost
            + self.aggregate_cost
            + self.machine_cost
            + self.labor_cost
        ).quantize(Decimal("0.01"))

    @property
    def unit_price(self) -> Decimal:
        """Precio de venta por pieza: el que se cargó a mano en `sale_price`."""
        return _dec(self.sale_price).quantize(Decimal("0.01"))

    # ---- Costo "promedio" (si se aprovechan las sobrantes de cada corrida) ----
    # `unit_cost` carga la corrida entera al primer producto que la necesita
    # (es el costo real de esta unidad, imprimiéndola ahora, sola). Acá en
    # cambio se prorratea el material/máquina entre TODAS las unidades que
    # salen de cada corrida (no solo las que usa este producto): es el costo
    # promedio esperado si las piezas sobrantes se terminan usando en otros
    # pedidos (quedan en stock y no se vuelven a pagar). Los agregados y la
    # mano de obra son siempre por unidad real, no cambian entre uno y otro.

    @property
    def total_filament_grams_avg(self) -> Decimal:
        return sum(
            (pp.filament_grams_avg for pp in self.producto_piezas.all()),
            Decimal("0"),
        ).quantize(Decimal("0.01"))

    @property
    def total_machine_hours_avg(self) -> Decimal:
        return sum(
            (pp.machine_hours_avg for pp in self.producto_piezas.all()),
            Decimal("0"),
        ).quantize(Decimal("0.01"))

    @property
    def material_cost_avg(self) -> Decimal:
        """Costo de filamento promedio de UN producto, sin merma."""
        return sum(
            (pp.material_cost_avg for pp in self.producto_piezas.all()),
            Decimal("0"),
        ).quantize(Decimal("0.01"))

    @property
    def material_waste_cost_avg(self) -> Decimal:
        return (
            self.material_cost_avg * (self.waste_percent / Decimal("100"))
        ).quantize(Decimal("0.01"))

    @property
    def machine_cost_avg(self) -> Decimal:
        return (
            self.total_machine_hours_avg * _dec(self.machine_cost_per_hour)
        ).quantize(Decimal("0.01"))

    @property
    def unit_cost_avg(self) -> Decimal:
        """Costo promedio de UNA pieza si se aprovechan las sobrantes de corrida."""
        return (
            self.material_cost_avg
            + self.material_waste_cost_avg
            + self.aggregate_cost
            + self.machine_cost_avg
            + self.labor_cost
        ).quantize(Decimal("0.01"))

    @property
    def margin_percent(self) -> Decimal:
        """Margen resultante del precio cargado a mano sobre el costo PROMEDIO
        (asume que las piezas sobrantes de cada corrida se terminan vendiendo).
        Es un "markup": cuánto más caro vendés respecto de lo que te cuesta.
        0 si no hay costo."""
        cost = self.unit_cost_avg
        if cost <= 0:
            return Decimal("0.00")
        return (
            (self.unit_price - cost) / cost * Decimal("100")
        ).quantize(Decimal("0.01"))

    @property
    def margin_on_price_percent(self) -> Decimal:
        """Margen sobre el precio de venta: qué porcentaje del precio final
        (sobre el costo PROMEDIO) es ganancia. A diferencia de `margin_percent`
        (que compara la ganancia contra el costo), esto la compara contra lo
        que efectivamente cobrás — el dato que sirve para saber "de cada $100
        que factura este producto, cuánto es ganancia". 0 si no hay precio."""
        price = self.unit_price
        if price <= 0:
            return Decimal("0.00")
        return (
            (price - self.unit_cost_avg) / price * Decimal("100")
        ).quantize(Decimal("0.01"))

    @property
    def precio_recomendado(self):
        """Precio de venta directa (sin canal) para que el costo promedio sea el
        (100 − GANANCIA_OBJETIVO_DIRECTA) % del precio, redondeado hacia arriba a
        los $100. None si el producto todavía no tiene costo."""
        cost = self.unit_cost_avg
        if cost <= 0:
            return None
        return redondear_precio(cost / (Decimal("1") - GANANCIA_OBJETIVO_DIRECTA / Decimal("100")))

    @property
    def estado_ganancia(self) -> str:
        """'ok' / 'cerca' / 'bajo' según la ganancia sobre el precio actual; 'sin_precio' si no hay precio."""
        if self.unit_price <= 0:
            return "sin_precio"
        return estado_ganancia(self.margin_on_price_percent, GANANCIA_OBJETIVO_DIRECTA)

    # ---- Stock (consumo para una cantidad dada de productos) ----

    def aggregated_filament(self):
        """
        Junta el filamento de TODAS las piezas del producto y devuelve una lista
        de (Filament, gramos_por_producto_sin_merma), sumando por filamento.
        Cada pieza aporta gramos_por_corrida × corridas_de_gcode.
        """
        from collections import defaultdict

        grams = defaultdict(lambda: Decimal("0"))
        objs = {}
        for pp in self.producto_piezas.all():
            runs = pp.gcode_runs
            for line in pp.pieza.filament_lines.all():
                grams[line.filament_id] += _dec(line.grams_used) * runs
                objs[line.filament_id] = line.filament
        return [(objs[fid], total) for fid, total in grams.items()]

    def filament_grams_needed(self, grams_per_product, quantity) -> Decimal:
        """Gramos reales para `quantity` productos: gramos/producto × cantidad × merma."""
        return (
            _dec(grams_per_product) * quantity * self.waste_multiplier
        ).quantize(Decimal("0.01"))

    def aggregate_qty_needed(self, line, quantity) -> Decimal:
        """Unidades reales que consume una línea de agregado: por producto × cantidad."""
        return (line.quantity * quantity).quantize(Decimal("0.01"))


class ProductoAggregateLine(models.Model):
    """Una línea de agregado (insumo no-filamento) que entra en UNA unidad."""

    producto = models.ForeignKey(
        Producto, on_delete=models.CASCADE, related_name="aggregate_lines"
    )
    aggregate = models.ForeignKey(
        Aggregate, on_delete=models.PROTECT, related_name="producto_lines"
    )
    quantity = models.DecimalField(_("Cantidad"), max_digits=10, decimal_places=2)
    unit_cost = models.DecimalField(
        _("Costo por unidad (congelado)"),
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=_(
            "Costo por unidad guardado al costear. Si se deja vacío, se toma "
            "el precio actual del agregado."
        ),
    )

    class Meta:
        verbose_name = _("Línea de agregado")
        verbose_name_plural = _("Líneas de agregado")

    def __str__(self):
        return f"{self.aggregate} x{self.quantity}"

    def save(self, *args, **kwargs):
        if self.unit_cost is None and self.aggregate_id:
            self.unit_cost = self.aggregate.cost_per_unit
        super().save(*args, **kwargs)

    @property
    def effective_unit_cost(self) -> Decimal:
        if self.unit_cost is not None:
            return self.unit_cost
        return self.aggregate.cost_per_unit

    @property
    def line_cost(self) -> Decimal:
        return (self.quantity * self.effective_unit_cost).quantize(Decimal("0.01"))


# ===========================================================================
#  CANALES DE VENTA
#
#  Informan, para cada Producto, cuánto le queda de ganancia neta si se vende
#  en Mercado Libre, en la página web propia, o en cualquier otro canal que se
#  cargue — una vez descontados los gastos propios de vender ahí (comisión,
#  cargo fijo, envío, otros costos). No reemplaza a `Producto.sale_price` (el
#  precio "de lista"): cada canal puede pisarlo si conviene vender distinto en
#  cada uno (ej: más caro en Mercado Libre para compensar su comisión).
# ===========================================================================


class CanalVenta(models.Model):
    """
    Un canal de venta (Mercado Libre, página web propia, etc.) con sus costos
    típicos de vender ahí. Se carga una vez por canal y se reutiliza para
    informar el precio de venta de cada `Producto` en ese canal — ver
    `ProductoCanalPrecio`.
    """

    nombre = models.CharField(_("Canal"), max_length=60, unique=True)
    comision_percent = models.DecimalField(
        _("Comisión del canal (%)"),
        max_digits=5,
        decimal_places=2,
        default=0,
        help_text=_(
            "Comisión que cobra el canal sobre el precio de venta (ej: "
            "comisión de Mercado Libre, variable según categoría)."
        ),
    )
    costo_fijo = models.DecimalField(
        _("Cargo fijo por venta (default)"),
        max_digits=10,
        decimal_places=2,
        default=0,
        help_text=_(
            "Cargo fijo plano para este canal. Si cargás 'Tramos de cargo "
            "fijo' más abajo, el sistema calcula el cargo fijo solo según "
            "el precio de cada producto y este valor queda como respaldo "
            "(se usa solo si el precio de un producto no cae en ningún "
            "tramo cargado)."
        ),
    )
    costo_envio = models.DecimalField(
        _("Costo de envío promedio"),
        max_digits=10,
        decimal_places=2,
        default=0,
        help_text=_(
            "Costo de envío que asumís como vendedor en este canal, si "
            "aplica. Se puede pisar por producto en 'Gastos de venta y "
            "precio por canal' si uno en particular pesa/mide distinto."
        ),
    )
    otros_costos_percent = models.DecimalField(
        _("Otros costos variables (%)"),
        max_digits=5,
        decimal_places=2,
        default=0,
        help_text=_(
            "Otros costos variables del canal sobre el precio de venta "
            "(impuestos, pasarela de pago, etc.)."
        ),
    )
    ganancia_objetivo_percent = models.DecimalField(
        _("Ganancia objetivo (%)"),
        max_digits=5,
        decimal_places=2,
        default=GANANCIA_OBJETIVO_DIRECTA,
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("99"))],
        help_text=_(
            "Qué parte del precio tiene que quedar de ganancia limpia en este canal, después de "
            "comisión, impuestos, cargo fijo y envío. Con esto se calcula el precio recomendado "
            "de cada producto en el canal."
        ),
    )
    is_active = models.BooleanField(
        _("Activo"),
        default=True,
        help_text=_(
            "Los canales inactivos dejan de sumarse solos a los productos "
            "nuevos, pero no borran los precios por canal ya cargados."
        ),
    )
    order = models.PositiveIntegerField(_("Orden"), default=0)

    class Meta:
        verbose_name = _("Canal de venta")
        verbose_name_plural = _("Canales de venta")
        ordering = ["order", "nombre"]

    def __str__(self):
        return self.nombre

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        super().save(*args, **kwargs)
        if is_new:
            # Un canal nuevo (ej: se suma "Instagram Shop") arranca
            # informando a todos los productos activos que ya existían, no
            # solo a los que se carguen de acá en adelante.
            for producto in Producto.objects.filter(is_active=True):
                ProductoCanalPrecio.objects.get_or_create(producto=producto, canal=self)

    def cargo_fijo_para_precio(self, precio) -> Decimal:
        """Cargo fijo que corresponde a un precio de venta puntual, según
        los `CanalCargoFijoTramo` cargados para este canal (ej: Mercado
        Libre cobra un cargo fijo escalonado que baja o desaparece a partir
        de cierto precio). Si no hay tramos cargados para este canal, o el
        precio no cae en ninguno, devuelve el `costo_fijo` plano de
        siempre — no rompe nada en los canales que no usan tramos."""
        precio = _dec(precio)
        if not hasattr(self, "_tramos_en_memoria"):
            self._tramos_en_memoria = sorted(self.tramos_cargo_fijo.all(), key=lambda t: t.precio_desde, reverse=True)
        for tramo in self._tramos_en_memoria:
            if tramo.precio_desde <= precio and (tramo.precio_hasta is None or tramo.precio_hasta > precio):
                return _dec(tramo.cargo_fijo)
        return _dec(self.costo_fijo)


class CanalCargoFijoTramo(models.Model):
    """
    Un tramo de precio con su cargo fijo correspondiente, para canales que
    cobran el cargo fijo por venta de forma escalonada según el precio del
    producto (ej: Mercado Libre). Varios tramos por `CanalVenta` — ver
    `CanalVenta.cargo_fijo_para_precio()`, que elige el tramo que matchea el
    precio de venta efectivo de cada producto.
    """

    canal = models.ForeignKey(
        CanalVenta, on_delete=models.CASCADE, related_name="tramos_cargo_fijo"
    )
    precio_desde = models.DecimalField(
        _("Precio desde"),
        max_digits=10,
        decimal_places=2,
        help_text=_(
            "Este tramo aplica a partir de este precio (incluido). Cargá "
            "el tramo de precio más bajo con $0."
        ),
    )
    precio_hasta = models.DecimalField(
        _("Precio hasta"),
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=_(
            "Hasta este precio, sin incluirlo. Dejalo vacío en el último "
            "tramo (sin techo, ej: $33.000 en adelante)."
        ),
    )
    cargo_fijo = models.DecimalField(
        _("Cargo fijo en este tramo"), max_digits=10, decimal_places=2
    )

    class Meta:
        verbose_name = _("Tramo de cargo fijo")
        verbose_name_plural = _("Tramos de cargo fijo")
        ordering = ["canal", "precio_desde"]

    def __str__(self):
        hasta = f"${self.precio_hasta}" if self.precio_hasta is not None else "en adelante"
        return f"{self.canal.nombre}: ${self.precio_desde} a {hasta} → ${self.cargo_fijo}"


class ProductoCanalPrecio(models.Model):
    """
    Cuánto le queda de ganancia a `producto` si se vende en `canal`, una vez
    descontados los gastos propios de ese canal. El precio de venta en el
    canal se puede pisar acá; si se deja vacío, se usa el precio de venta
    general del producto (`Producto.sale_price`). Se crea solo: una fila por
    cada canal activo, al guardar el producto (o al dar de alta el canal) —
    ver `Producto.save()` / `CanalVenta.save()`.
    """

    producto = models.ForeignKey(
        Producto, on_delete=models.CASCADE, related_name="canal_precios"
    )
    canal = models.ForeignKey(
        CanalVenta, on_delete=models.PROTECT, related_name="producto_precios"
    )
    sale_price = models.DecimalField(
        _("Precio de venta en este canal"),
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=_(
            "Si se deja vacío, se usa el precio de venta general del "
            "producto (pestaña Precio)."
        ),
    )
    costo_envio_override = models.DecimalField(
        _("Costo de envío de este producto"),
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=_(
            "Si este producto tiene un costo de envío distinto al promedio "
            "del canal (por peso/tamaño), cargalo acá. Vacío = usa el "
            "costo de envío general del canal."
        ),
    )
    comision_override = models.DecimalField(
        _("Comisión en este producto (%)"),
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=_(
            "Si este producto paga una comisión distinta a la del canal "
            "(otra categoría de Mercado Libre, por ejemplo), cargala acá. "
            "Vacío = usa la comisión general del canal."
        ),
    )
    costo_fijo_override = models.DecimalField(
        _("Cargo fijo en este producto"),
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=_(
            "Si este producto paga un cargo fijo por venta distinto al del "
            "canal (el cargo fijo de Mercado Libre es escalonado por "
            "precio), cargalo acá. Vacío = usa el cargo fijo general del "
            "canal."
        ),
    )
    otros_costos_override = models.DecimalField(
        _("Otros costos variables en este producto (%)"),
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=_(
            "Si este producto tiene otros costos variables distintos al "
            "promedio del canal (ej: ofrecés un plan de cuotas distinto en "
            "esta publicación), cargalo acá. Vacío = usa el valor general "
            "del canal."
        ),
    )
    notas = models.CharField(_("Notas"), max_length=200, blank=True)

    class Meta:
        verbose_name = _("Precio por canal")
        verbose_name_plural = _("Precios por canal")
        constraints = [
            models.UniqueConstraint(
                fields=["producto", "canal"], name="unique_producto_canal"
            )
        ]
        ordering = ["canal__order", "canal__nombre"]

    def __str__(self):
        return f"{self.producto} · {self.canal}"

    @property
    def precio_efectivo(self) -> Decimal:
        """Precio de venta que se usa en este canal: el propio si se cargó,
        si no el precio de venta general del producto."""
        if self.sale_price is not None:
            return _dec(self.sale_price)
        return _dec(self.producto.sale_price)

    @property
    def costo_envio_efectivo(self) -> Decimal:
        """Costo de envío que se usa en este canal: el propio del producto
        si se cargó, si no el promedio del canal."""
        if self.costo_envio_override is not None:
            return _dec(self.costo_envio_override)
        return _dec(self.canal.costo_envio)

    @property
    def comision_efectiva(self) -> Decimal:
        """Comisión (%) que se usa en este canal: la propia del producto si
        se cargó, si no la general del canal."""
        if self.comision_override is not None:
            return _dec(self.comision_override)
        return _dec(self.canal.comision_percent)

    @property
    def costo_fijo_efectivo(self) -> Decimal:
        """Cargo fijo que se usa en este canal: el propio del producto si se
        cargó (override manual, máxima prioridad); si no, el que corresponda
        por tramo de precio según `CanalVenta.cargo_fijo_para_precio()`
        (que a su vez cae al `costo_fijo` plano si no hay tramos cargados)."""
        if self.costo_fijo_override is not None:
            return _dec(self.costo_fijo_override)
        return self.canal.cargo_fijo_para_precio(self.precio_efectivo)

    @property
    def otros_costos_efectivos(self) -> Decimal:
        """Otros costos variables (%) que se usan en este canal: los propios
        del producto si se cargaron, si no los generales del canal."""
        if self.otros_costos_override is not None:
            return _dec(self.otros_costos_override)
        return _dec(self.canal.otros_costos_percent)

    @property
    def gasto_comision(self) -> Decimal:
        return (
            self.precio_efectivo * self.comision_efectiva / Decimal("100")
        ).quantize(Decimal("0.01"))

    @property
    def gasto_otros_costos(self) -> Decimal:
        return (
            self.precio_efectivo * self.otros_costos_efectivos / Decimal("100")
        ).quantize(Decimal("0.01"))

    @property
    def gastos_de_venta(self) -> Decimal:
        """Total de gastos de vender UNA unidad en este canal: comisión +
        cargo fijo + envío + otros costos variables."""
        return (
            self.gasto_comision
            + self.gasto_otros_costos
            + self.costo_fijo_efectivo
            + self.costo_envio_efectivo
        ).quantize(Decimal("0.01"))

    @property
    def ganancia_neta(self) -> Decimal:
        """Lo que queda de ganancia por unidad vendida en este canal, después
        de descontar el costo de producción promedio y los gastos de venta
        del canal."""
        return (
            self.precio_efectivo - self.producto.unit_cost_avg - self.gastos_de_venta
        ).quantize(Decimal("0.01"))

    @property
    def margen_neto_percent(self) -> Decimal:
        """Ganancia neta como % del precio de venta en este canal. 0 si no
        hay precio cargado (ni propio ni general)."""
        precio = self.precio_efectivo
        if precio <= 0:
            return Decimal("0.00")
        return (self.ganancia_neta / precio * Decimal("100")).quantize(Decimal("0.01"))

    @property
    def ganancia_objetivo(self) -> Decimal:
        return _dec(self.canal.ganancia_objetivo_percent)

    def _cargo_fijo_para(self, precio) -> Decimal:
        if self.costo_fijo_override is not None:
            return _dec(self.costo_fijo_override)
        return self.canal.cargo_fijo_para_precio(precio)

    def margen_neto_para(self, precio, exacto=False) -> Decimal:
        """Ganancia neta (% del precio) que dejaría vender a `precio` en este canal (`exacto`: sin redondear)."""
        precio = _dec(precio)
        if precio <= 0:
            return Decimal("0.00")
        variable = (self.comision_efectiva + self.otros_costos_efectivos) / Decimal("100")
        ganancia = (
            precio - self.producto.unit_cost_avg - self.costo_envio_efectivo
            - self._cargo_fijo_para(precio) - precio * variable
        )
        margen = ganancia / precio * Decimal("100")
        return margen if exacto else margen.quantize(Decimal("0.01"))

    @property
    def precio_recomendado(self):
        """Precio en este canal para que, después de comisión, otros costos,
        cargo fijo y envío, quede `ganancia_objetivo` % del precio de ganancia:
        precio = (costo + envío + cargo fijo) ÷ (1 − objetivo − comisión − otros).
        El cargo fijo puede depender del precio (tramos de Mercado Libre): se
        busca el precio más bajo que llega al objetivo con el cargo de su tramo. None si no
        hay costo, o si el canal se lleva tanto que no hay precio que llegue al
        objetivo (ver `objetivo_imposible`)."""
        cost = self.producto.unit_cost_avg
        divisor = self._divisor_recomendado()
        if cost <= 0 or divisor <= 0:
            return None
        base = cost + self.costo_envio_efectivo
        # Con el cargo fijo de cada tramo fijo, la ganancia sube con el precio: el mínimo de cada tramo es su
        # comienzo o (base + cargo) ÷ divisor. Se prueban todos esos candidatos y se queda el más bajo que llega.
        if self.costo_fijo_override is not None:
            cargos, bordes = {_dec(self.costo_fijo_override)}, set()
        else:
            self.canal.cargo_fijo_para_precio(0)  # carga los tramos en memoria
            tramos = self.canal._tramos_en_memoria
            cargos = {_dec(self.canal.costo_fijo)} | {_dec(t.cargo_fijo) for t in tramos}
            bordes = {_dec(t.precio_desde) for t in tramos} | {_dec(t.precio_hasta) for t in tramos if t.precio_hasta}
        candidatos = {redondear_precio((base + cargo) / divisor) for cargo in cargos} | {redondear_precio(b) for b in bordes}
        validos = [c for c in candidatos if c > 0 and self.margen_neto_para(c, exacto=True) >= self.ganancia_objetivo]
        if validos:
            return min(validos)
        precio = max(candidatos)  # no debería pasar: subir de a $100 hasta que cierre
        for _ in range(1000):
            precio += Decimal("100")
            if self.margen_neto_para(precio, exacto=True) >= self.ganancia_objetivo:
                return precio
        return None

    def _divisor_recomendado(self) -> Decimal:
        return (
            Decimal("1") - self.ganancia_objetivo / Decimal("100")
            - (self.comision_efectiva + self.otros_costos_efectivos) / Decimal("100")
        )

    @property
    def objetivo_imposible(self) -> bool:
        """True si comisión + otros costos + objetivo suman 100 % o más: ningún precio alcanza."""
        return self._divisor_recomendado() <= 0

    @property
    def estado_ganancia(self) -> str:
        if self.precio_efectivo <= 0:
            return "sin_precio"
        return estado_ganancia(self.margen_neto_percent, self.ganancia_objetivo)


class Pieza(models.Model):
    """
    Un ítem de CATÁLOGO reutilizable: una pieza física que se puede usar en
    varios Productos a la vez (ej. una base de llavero que se reimprime igual
    para 10 diseños distintos). Cada pieza tiene sus propias líneas de
    filamento y su tiempo de máquina, cargados POR CORRIDA DE GCODE (una
    impresión que puede sacar varias piezas a la vez), y un `stock_quantity`
    que es un pool COMPARTIDO: sirve para cualquier producto que la use.

    Cuántas unidades de esta pieza lleva cada producto NO vive acá (ese
    número es "por producto", no "por pieza") — vive en `ProductoPieza.units_needed`.
    """

    name = models.CharField(_("Nombre de la pieza"), max_length=200)
    pieces_per_gcode = models.PositiveIntegerField(
        _("Piezas por corrida de gcode"),
        default=1,
        help_text=_("Cuántas unidades de esta pieza salen en UNA impresión (un gcode)."),
    )
    print_time_minutes = models.DecimalField(
        _("Minutos de máquina por corrida de gcode"),
        max_digits=8,
        decimal_places=2,
        default=0,
        help_text=_("Tiempo de impresión de UNA corrida del gcode (saca `piezas por gcode`)."),
    )
    requires_ams = models.BooleanField(
        _("Necesita AMS (multicolor)"),
        default=False,
        help_text=_(
            "Marcala si la pieza usa más de una línea de filamento (multicolor): "
            "debe ir a una máquina con AMS. Con esto marcado hacen falta 2 o más "
            "líneas de filamento; sin marcar, no puede haber más de una."
        ),
    )
    stock_quantity = models.PositiveIntegerField(
        _("Stock de piezas impresas"),
        default=0,
        help_text=_(
            "Unidades de esta pieza ya impresas y disponibles en stock. Es un "
            "pool compartido: si la pieza se usa en más de un producto, este "
            "stock sirve para cualquiera de ellos."
        ),
    )
    created_at = models.DateTimeField(_("Agregada el"), auto_now_add=True)

    class Meta:
        verbose_name = _("Pieza")
        verbose_name_plural = _("Piezas")
        ordering = ["name"]

    def __str__(self):
        return self.name

    # ---- Cálculos "por corrida de gcode" (no dependen de qué producto la usa) ----

    @property
    def filament_grams_per_run(self) -> Decimal:
        """Gramos de filamento de UNA corrida del gcode (sin merma)."""
        return sum(
            (_dec(line.grams_used) for line in self.filament_lines.all()), Decimal("0")
        )

    @property
    def machine_hours_per_run(self) -> Decimal:
        """Horas de máquina de UNA corrida del gcode."""
        return (_dec(self.print_time_minutes) / Decimal("60")).quantize(Decimal("0.01"))

    @property
    def material_cost_per_run(self) -> Decimal:
        """Costo de filamento de UNA corrida (sin merma)."""
        return sum(
            (line.line_cost for line in self.filament_lines.all()), Decimal("0")
        )

    def auto_requires_ams(self) -> bool:
        """True si la pieza tiene más de una línea de filamento (multicolor)."""
        return self.filament_lines.count() > 1


class PiezaFilamentLine(models.Model):
    """Una línea de filamento de UNA corrida de gcode de una pieza."""

    pieza = models.ForeignKey(
        Pieza, on_delete=models.CASCADE, related_name="filament_lines"
    )
    filament = models.ForeignKey(
        Filament, on_delete=models.PROTECT, related_name="pieza_lines"
    )
    grams_used = models.DecimalField(
        _("Gramos usados (por corrida)"), max_digits=10, decimal_places=2
    )
    unit_cost = models.DecimalField(
        _("Costo por gramo (congelado)"),
        max_digits=10,
        decimal_places=4,
        null=True,
        blank=True,
        help_text=_(
            "Costo por gramo guardado al momento de costear. Si se deja vacío, "
            "se toma el precio actual del filamento."
        ),
    )

    class Meta:
        verbose_name = _("Línea de filamento (pieza)")
        verbose_name_plural = _("Líneas de filamento (pieza)")

    def __str__(self):
        return f"{self.filament} - {self.grams_used}g"

    def save(self, *args, **kwargs):
        if self.unit_cost is None and self.filament_id:
            self.unit_cost = self.filament.cost_per_gram
        super().save(*args, **kwargs)

    @property
    def effective_unit_cost(self) -> Decimal:
        if self.unit_cost is not None:
            return self.unit_cost
        return self.filament.cost_per_gram

    @property
    def line_cost(self) -> Decimal:
        return (self.grams_used * self.effective_unit_cost).quantize(Decimal("0.01"))


def _liberar_pedidos_esperando(producto):
    """Pedidos ya confirmados con líneas de este producto que esperaban (Diseño listo o la ficha de costeo): las
    que ya pueden, descuentan su material y entran a la cola. Idempotente. Devuelve [(presupuesto_id, resultado)]."""
    hechos = []
    for presupuesto in Presupuesto.objects.filter(
        items__producto=producto, items__produccion_generada=False, stock_provisioned=True,
        status__in=[Presupuesto.Status.APPROVED, Presupuesto.Status.IN_PRODUCTION],
    ).distinct():
        hechos.append((presupuesto.pk, presupuesto.provisionar_items_listos()))
    return hechos


Producto.liberar_pedidos_esperando = _liberar_pedidos_esperando


class ProductoPieza(models.Model):
    """
    Cuántas unidades de una `Pieza` (ítem de catálogo) lleva UN `Producto`
    puntual. Reemplaza al viejo `Pieza.units_needed`: ese número es "por
    producto", no "por pieza" (la misma pieza puede llevar 3 unidades en un
    producto y 1 sola en otro).
    """

    producto = models.ForeignKey(
        Producto, on_delete=models.CASCADE, related_name="producto_piezas"
    )
    pieza = models.ForeignKey(
        Pieza, on_delete=models.PROTECT, related_name="producto_piezas"
    )
    units_needed = models.PositiveIntegerField(
        _("Unidades necesarias por producto"),
        default=1,
        help_text=_("Cuántas unidades de esta pieza lleva UN producto."),
    )
    order = models.PositiveIntegerField(_("Orden"), default=0)

    class Meta:
        verbose_name = _("Pieza del producto")
        verbose_name_plural = _("Piezas del producto")
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["producto", "pieza"], name="unique_producto_pieza"
            )
        ]

    def __str__(self):
        return f"{self.pieza.name} (×{self.units_needed})"

    # ---- Cálculos por UN producto (dependen de `units_needed`) ----

    @property
    def gcode_runs(self) -> int:
        """Corridas de gcode para UN producto: ceil(unidades / piezas por gcode)."""
        ppg = self.pieza.pieces_per_gcode or 1
        units = self.units_needed or 0
        if units <= 0:
            return 0
        return math.ceil(units / ppg)

    @property
    def filament_grams(self) -> Decimal:
        """Gramos de filamento para UN producto (corridas × gramos por corrida)."""
        return (self.pieza.filament_grams_per_run * self.gcode_runs).quantize(
            Decimal("0.01")
        )

    @property
    def machine_hours(self) -> Decimal:
        """Horas de máquina para UN producto (corridas × horas por corrida)."""
        hours_per_run = _dec(self.pieza.print_time_minutes) / Decimal("60")
        return (hours_per_run * self.gcode_runs).quantize(Decimal("0.01"))

    @property
    def material_cost(self) -> Decimal:
        """Costo de filamento para UN producto (corridas × costo por corrida)."""
        return (self.pieza.material_cost_per_run * self.gcode_runs).quantize(
            Decimal("0.01")
        )

    # ---- Cálculos "promedio" (si se aprovecha toda la sobrante de la corrida) ----
    # La corrida se paga entera aunque el producto solo use `units_needed` de las
    # `pieces_per_gcode` que salen: acá prorrateamos el costo/tiempo de la corrida
    # entre TODAS las unidades que salen (no solo las que usa este producto), para
    # estimar cuánto sale en promedio si esas sobrantes se terminan usando en
    # otros pedidos (quedan en `Pieza.stock_quantity` y no vuelven a costar).

    @property
    def filament_grams_avg(self) -> Decimal:
        """Gramos de filamento por UN producto, prorrateados sobre toda la corrida."""
        ppg = self.pieza.pieces_per_gcode or 1
        return (
            self.pieza.filament_grams_per_run / ppg * (self.units_needed or 0)
        ).quantize(Decimal("0.01"))

    @property
    def machine_hours_avg(self) -> Decimal:
        """Horas de máquina por UN producto, prorrateadas sobre toda la corrida."""
        ppg = self.pieza.pieces_per_gcode or 1
        hours_per_run = _dec(self.pieza.print_time_minutes) / Decimal("60")
        return (hours_per_run / ppg * (self.units_needed or 0)).quantize(Decimal("0.01"))

    @property
    def material_cost_avg(self) -> Decimal:
        """Costo de filamento por UN producto, prorrateado sobre toda la corrida."""
        ppg = self.pieza.pieces_per_gcode or 1
        return (
            self.pieza.material_cost_per_run / ppg * (self.units_needed or 0)
        ).quantize(Decimal("0.01"))


class StockPiezas(Pieza):
    """
    Proxy de Pieza para tener en el admin una página 'Stock de piezas':
    catálogo de piezas con su stock de unidades ya impresas (compartido entre
    todos los productos que las usan). El stock sube cuando se imprimen
    piezas y baja cuando se confirma un pedido que las usa.
    """

    class Meta:
        proxy = True
        verbose_name = _("Stock de piezas")
        verbose_name_plural = _("Stock de piezas")


class StockProductos(Producto):
    """
    Proxy de Producto para tener en el admin una página 'Stock de productos
    terminados': lista los productos con su stock de unidades ya armadas y su
    stock mínimo. El stock sube al completar un pedido marcado 'para stock' y
    baja al aprobar pedidos de cliente que lo consumen. Se puede ajustar a mano.
    """

    class Meta:
        proxy = True
        verbose_name = _("Stock de productos terminados")
        verbose_name_plural = _("Stock de productos terminados")


class Cliente(models.Model):
    """Cliente con su prioridad en la cola (27/11/2026). La prioridad es del CLIENTE, no del producto: todo lo que se
    imprime para un cliente entra a la cola con la prioridad que se le dio. Se crea solo con el nombre del presupuesto
    (sin distinguir mayúsculas), así no hay que cargar nada aparte."""

    nombre = models.CharField(_("Nombre"), max_length=150, unique=True)
    prioridad = models.PositiveSmallIntegerField(
        _("Prioridad en la cola"), choices=Producto.Priority.choices, default=Producto.Priority.SIN,
        help_text=_("Lo de este cliente se imprime antes cuanto más alta la prioridad. Cambiarla reordena sus pedidos "
                    "abiertos."),
    )
    notas = models.TextField(_("Notas"), blank=True)
    created_at = models.DateTimeField(_("Creado"), auto_now_add=True)

    class Meta:
        verbose_name = _("Cliente")
        verbose_name_plural = _("Clientes")
        ordering = ["prioridad", "nombre"]

    def __str__(self):
        return self.nombre

    @classmethod
    def para_nombre(cls, nombre):
        nombre = (nombre or "").strip()[:150]
        if not nombre:
            return None
        return cls.objects.filter(nombre__iexact=nombre).first() or cls.objects.create(nombre=nombre)

    def save(self, *args, **kwargs):
        cambio = False
        if self.pk:
            antes = Cliente.objects.filter(pk=self.pk).values_list("prioridad", flat=True).first()
            cambio = antes is not None and antes != self.prioridad
        super().save(*args, **kwargs)
        if cambio:
            Presupuesto.objects.filter(client_name__iexact=self.nombre, para_stock=False).exclude(
                status__in=[Presupuesto.Status.COMPLETED, Presupuesto.Status.CANCELLED]
            ).update(prioridad=self.prioridad)
            from production.scheduler import rebalance_idle_machines

            try:
                rebalance_idle_machines()
            except Exception:  # reordenar es una mejora: si falla no puede frenar el guardado del cliente
                pass


class PresupuestoNotApprovableError(Exception):
    """
    Se intentó aprobar un presupuesto que no está en estado aprobable.
    Evita descontar stock dos veces sobre el mismo presupuesto.
    """


class SenaFaltanteError(PresupuestoNotApprovableError):
    """Ya no se lanza (04/12/2026: la seña no frena la confirmación). Se deja para no romper a quien la importa."""


class DisenoNoListoError(Exception):
    """
    Se intentó aprobar (= mandar a la cola de producción) un presupuesto que
    incluye algún producto que necesita imprimirse pero todavía no tiene
    marcado 'Diseño listo' en su costeo.
    """


class Presupuesto(models.Model):
    """
    Cotización para un cliente. Agrupa varios productos ya costeados, cada uno
    con su cantidad, y suma el total. Al aprobarlo, descuenta del inventario
    la materia prima de todos sus productos.
    """

    class Status(models.TextChoices):
        DRAFT = "DRAFT", _("Borrador")
        SENT = "SENT", _("Enviado")
        APPROVED = "APPROVED", _("Aprobado")
        IN_PRODUCTION = "IN_PRODUCTION", _("En producción")
        # 27/11/2026: después de imprimir todo viene la post-impresión (limpieza, armado, pintura, embalaje) y
        # recién ahí queda listo para entregar. COMPLETED conserva su clave pero ahora significa ENTREGADO.
        POST_PRINT = "POST_PRINT", _("Post-impresión")
        READY = "READY", _("Listo para entregar")
        COMPLETED = "COMPLETED", _("Entregado")
        CANCELLED = "CANCELLED", _("Cancelado")

    class EstadoVenta(models.TextChoices):
        PENDIENTE = "PENDIENTE", _("Pendiente de pago")
        PARCIAL = "PARCIAL", _("Pago parcial")
        PAGADO = "PAGADO", _("Pagado")

    class MedioPago(models.TextChoices):
        EFECTIVO = "EFECTIVO", _("Efectivo")
        TRANSFERENCIA = "TRANSFERENCIA", _("Transferencia")
        MERCADOPAGO = "MERCADOPAGO", _("Mercado Pago")
        UALA = "UALA", _("Ualá")
        TARJETA = "TARJETA", _("Tarjeta")
        OTRO = "OTRO", _("Otro")

    # Medios de pago de "caja inmediata": la plata entra/sale el mismo día,
    # así que son los únicos que disparan la autogeneración de un borrador
    # de `MovimientoCaja`. Tarjeta (débito o crédito) y cualquier cuota
    # SIEMPRE se cargan a mano (acreditación diferida / liquidación propia).
    CAJA_INMEDIATA_MEDIOS_PAGO = {
        MedioPago.EFECTIVO,
        MedioPago.TRANSFERENCIA,
        MedioPago.MERCADOPAGO,
        MedioPago.UALA,
    }

    client_name = models.CharField(_("Cliente"), max_length=150)
    prioridad = models.PositiveSmallIntegerField(
        _("Prioridad en la cola"), choices=Producto.Priority.choices, default=Producto.Priority.SIN, editable=False,
        help_text=_("Sale de la prioridad del cliente (Clientes). Los pedidos para stock van al final."),
    )
    vendedor = models.CharField(
        _("Vendedor"), max_length=60, blank=True,
        help_text=_("Quién del equipo hizo la venta (lo completa Roque al registrar una venta)."),
    )
    description = models.TextField(_("Notas / descripción"), blank=True)

    para_stock = models.BooleanField(
        _("Pedido para reponer stock (sin cliente)"),
        default=False,
        help_text=_(
            "Marcá si es producción para tu stock interno, no para un cliente. "
            "Funciona igual que un pedido normal (se aprueba, se imprime, se "
            "completa); al completarse, las unidades terminadas suman al stock "
            "de productos terminados en vez de entregarse."
        ),
    )

    fixed_cost = models.DecimalField(
        _("Costo fijo por pedido"),
        max_digits=10,
        decimal_places=2,
        default=0,
        help_text=_("Costo que se cobra una sola vez por pedido (setup, envío, etc.)."),
    )
    round_to = models.DecimalField(
        _("Redondear total a múltiplo de"),
        max_digits=10,
        decimal_places=2,
        default=0,
        help_text=_("Ej: 100 redondea el total a la centena más cercana. 0 = sin redondeo."),
    )

    status = models.CharField(
        _("Estado"), max_length=20, choices=Status.choices, default=Status.DRAFT
    )

    # --- Cobro (independiente del estado de producción de arriba) ---
    estado_venta = models.CharField(
        _("Estado de venta"),
        max_length=20,
        choices=EstadoVenta.choices,
        default=EstadoVenta.PENDIENTE,
        help_text=_(
            "Si el cliente ya pagó este pedido. Es independiente del estado de "
            "producción (un pedido puede estar Aprobado o Completado y seguir "
            "Pendiente de pago)."
        ),
    )
    medio_pago = models.CharField(
        _("Método de pago"),
        max_length=20,
        choices=MedioPago.choices,
        blank=True,
        default="",
        help_text=_("Cómo pagó (o va a pagar) el cliente. Se puede dejar vacío."),
    )
    fecha_cobro = models.DateField(
        _("Fecha de cobro"),
        null=True,
        blank=True,
        help_text=_(
            "Cuándo entró realmente la plata (puede ser bien distinta de la fecha "
            "de aprobación). Se completa sola al marcar \"Pagado\" si está vacía, "
            "pero se puede ajustar a mano. La usa el Panel de caja para medir "
            "cobros reales por fecha, no por aprobación."
        ),
    )

    # --- Fechas por estado (reloj de producción) ---
    sent_at = models.DateTimeField(_("Enviado el"), null=True, blank=True)
    approved_at = models.DateTimeField(_("Aprobado el"), null=True, blank=True)
    production_started_at = models.DateTimeField(
        _("Producción iniciada el"), null=True, blank=True
    )
    production_finished_at = models.DateTimeField(
        _("Producción terminada el"), null=True, blank=True
    )
    ready_at = models.DateTimeField(_("Listo para entregar el"), null=True, blank=True)
    completed_at = models.DateTimeField(_("Entregado el"), null=True, blank=True)
    delivered_by = models.CharField(_("Entregado por"), max_length=60, blank=True)

    # --- Entrega ---
    due_date = models.DateTimeField(
        _("Fecha de entrega"),
        null=True,
        blank=True,
        help_text=_(
            "Se calcula sola con la cola de producción. Podés pisarla a mano: "
            "si la editás, queda fija y deja de recalcularse."
        ),
    )
    due_date_is_manual = models.BooleanField(
        _("Entrega fijada a mano"), default=False
    )

    # --- Envío (27/11/2026): cómo se entrega y cuánto cuesta ---
    class FormaEntrega(models.TextChoices):
        RETIRA = "RETIRA", _("Retira el cliente")
        MOTO = "MOTO", _("Moto / cadete")
        CORREO = "CORREO", _("Correo / transporte")
        OTRO = "OTRO", _("Otro")

    forma_entrega = models.CharField(
        _("Forma de entrega"), max_length=10, choices=FormaEntrega.choices, blank=True, default=""
    )
    costo_envio = models.DecimalField(
        _("Costo del envío"), max_digits=12, decimal_places=2, default=Decimal("0"),
        help_text=_("Lo que cuesta mandarlo (moto, correo). 0 si retira."),
    )
    envio_cobrado_al_cliente = models.BooleanField(
        _("Envío a cargo del cliente"), default=False,
        help_text=_("Marcá si el cliente paga el envío aparte del pedido."),
    )
    direccion_envio = models.CharField(_("Dirección de envío"), max_length=250, blank=True)
    seguimiento_envio = models.CharField(
        _("Seguimiento / empresa"), max_length=120, blank=True,
        help_text=_("Número de seguimiento o empresa de correo/cadete."),
    )

    stock_provisioned = models.BooleanField(
        _("Inventario descontado"),
        default=False,
        help_text=_(
            "Se marca al aprobar: ya se descontaron las piezas de stock, el "
            "filamento y los agregados. Evita descontar dos veces."
        ),
    )
    stock_reversed = models.BooleanField(
        _("Inventario devuelto"),
        default=False,
        help_text=_(
            "Se marca al cancelar un pedido aprobado: ya se devolvió al stock el "
            "material de lo que no se imprimió, las piezas y los agregados. "
            "Evita devolver dos veces."
        ),
    )
    finished_stock_added = models.BooleanField(
        _("Sumado al stock de terminados"),
        default=False,
        help_text=_(
            "Se marca al completar un pedido 'para stock': ya se sumaron sus "
            "unidades terminadas al stock de productos. Evita sumar dos veces."
        ),
    )

    # Editable (antes auto_now_add): se puede corregir la fecha de alta.
    created_at = models.DateTimeField(_("Creado"), default=timezone.now)
    updated_at = models.DateTimeField(_("Actualizado"), auto_now=True)

    class Meta:
        verbose_name = _("Presupuesto")
        verbose_name_plural = _("Presupuestos")
        ordering = ["-created_at"]

    def __str__(self):
        return f"#{self.pk} {self.client_name} ({self.get_status_display()})"

    def save(self, *args, **kwargs):
        # Al marcar "Pagado" (desde el listado de Ventas, el detalle del
        # presupuesto, o por código) completamos sola la fecha de cobro si
        # todavía está vacía — así el libro de caja tiene un dato sin que
        # haga falta cargarlo a mano en el caso más común. Si ya tiene una
        # fecha (cargada a mano o de un guardado anterior) no la pisamos.
        if self.estado_venta == self.EstadoVenta.PAGADO and not self.fecha_cobro:
            self.fecha_cobro = timezone.localdate()
            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                kwargs["update_fields"] = set(update_fields) | {"fecha_cobro"}
        # Prioridad del pedido = la del cliente (27/11/2026). Para stock va al final.
        if self.para_stock:
            self.prioridad = Producto.Priority.SIN
        else:
            cliente = Cliente.para_nombre(self.client_name)
            self.prioridad = cliente.prioridad if cliente else Producto.Priority.SIN
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            kwargs["update_fields"] = set(update_fields) | {"prioridad"}
        old = None
        if self.pk:
            old = (
                Presupuesto.objects.filter(pk=self.pk)
                .values("approved_at", "fecha_cobro")
                .first()
            )
        super().save(*args, **kwargs)
        self._autogenerar_movimiento_caja()
        if old:
            self._propagar_fechas(old)

    def _propagar_fechas(self, old):
        """
        Fechas editadas a mano → lo que depende de ellas:
          - `approved_at`: los movimientos de stock que se generaron AL
            APROBAR (descuento de material) pasan a la nueva fecha de
            aprobación. Se reconocen porque se crearon dentro de los 10
            minutos de la aprobación anterior; los de impresiones posteriores
            no se tocan. Ventas/métricas ya leen `approved_at`.
          - `fecha_cobro`: el borrador automático de caja del cobro pasa a la
            nueva fecha (si ya se confirmó en caja, no se toca).
        """
        import datetime as _dt

        from caja.models import MovimientoCaja

        old_approved = old.get("approved_at")
        if old_approved and self.approved_at and old_approved != self.approved_at:
            margen = _dt.timedelta(minutes=10)
            self.stock_movements.filter(
                created_at__gte=old_approved - margen,
                created_at__lte=old_approved + margen,
            ).update(created_at=self.approved_at)
        if self.fecha_cobro and old.get("fecha_cobro") != self.fecha_cobro:
            MovimientoCaja.sincronizar_fecha_borradores(self.fecha_cobro, presupuesto=self)

    def _autogenerar_movimiento_caja(self):
        """
        Si quedó "Pagado" con un medio de pago de caja inmediata (Efectivo,
        Transferencia, Mercado Pago o Ualá — tarjeta y cuotas SIEMPRE se
        cargan a mano), crea un borrador de `MovimientoCaja` (INGRESO) para
        que el dueño lo revise y confirme desde el Panel de caja. No se
        genera si no hay ninguna `CuentaCaja` configurada para ese medio de
        pago (ambiguo o sin configurar): en ese caso se carga a mano. Import
        diferido para evitar un ciclo (`caja` depende de `budgets`, no al
        revés). Idempotente: no duplica el borrador automático de un mismo
        presupuesto.
        """
        if self.estado_venta != self.EstadoVenta.PAGADO or not self.fecha_cobro:
            return
        if self.medio_pago not in self.CAJA_INMEDIATA_MEDIOS_PAGO:
            return
        if self.pk and self.pagos.exists():
            return  # con pagos cargados, cada pago genera su propio movimiento (ver PagoPresupuesto)

        from caja.models import CuentaCaja, MovimientoCaja

        if MovimientoCaja.objects.filter(
            presupuesto=self, origen_automatico=True
        ).exists():
            return

        # Sin cuenta configurada para ese medio, o ambiguo sin una que se llame igual que el medio: no se genera nada.
        cuenta = CuentaCaja.para_medio(self.medio_pago, self.get_medio_pago_display())
        if cuenta is None:
            return

        MovimientoCaja.crear_borrador_automatico(
            cuenta=cuenta,
            tipo=MovimientoCaja.Tipo.INGRESO,
            monto=self.total,
            fecha=self.fecha_cobro,
            concepto=gettext("Cobro presupuesto #%(pk)s — %(cliente)s")
            % {"pk": self.pk, "cliente": self.client_name},
            presupuesto=self,
        )

    # ---- Totales ----

    @property
    def items_total(self) -> Decimal:
        """Suma de todas las líneas (producto × cantidad), sin costo fijo."""
        return sum((item.line_total for item in self.items.all()), Decimal("0"))

    @property
    def subtotal(self) -> Decimal:
        return (self.items_total + self.fixed_cost).quantize(Decimal("0.01"))

    @property
    def total(self) -> Decimal:
        """Total final con redondeo (el margen ya está en cada producto)."""
        total = self.subtotal
        if self.round_to and self.round_to > 0:
            steps = (total / self.round_to).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
            total = (steps * self.round_to).quantize(Decimal("0.01"))
        return total

    # ---- Cobro por pagos (27/11/2026) ----
    # Los pagos se cargan uno por uno (PagoPresupuesto: seña, saldo, devolución). Si el pedido tiene pagos, el estado
    # de cobro y la fecha de cobro salen de ellos; si no tiene (pedidos viejos), siguen manuales como antes.
    @property
    def SENA_MINIMA(self) -> Decimal:
        """Seña mínima para confirmar (27/11/2026: 50 %). Configurable con SENA_MINIMA_PCT (0 = no se exige)."""
        from django.conf import settings

        return Decimal(str(getattr(settings, "SENA_MINIMA_PCT", 50))) / Decimal("100")

    @property
    def total_a_cobrar(self) -> Decimal:
        extra = self.costo_envio if self.envio_cobrado_al_cliente else Decimal("0")
        return (self.total + (extra or Decimal("0"))).quantize(Decimal("0.01"))

    @property
    def total_cobrado(self) -> Decimal:
        neto = Decimal("0")
        for p in self.pagos.all():
            neto += -p.monto if p.tipo == PagoPresupuesto.Tipo.DEVOLUCION else p.monto
        return neto.quantize(Decimal("0.01"))

    @property
    def saldo(self) -> Decimal:
        return (self.total_a_cobrar - self.total_cobrado).quantize(Decimal("0.01"))

    def sena_faltante(self) -> Decimal:
        """Cuánto falta cobrar para llegar a la seña mínima. 0 si no hace falta: pedidos para stock, o pedidos viejos
        sin pagos cargados pero marcados a mano como pago parcial o pagado."""
        if self.para_stock or self.total <= 0 or self.SENA_MINIMA <= 0:
            return Decimal("0")
        if not self.pagos.exists() and self.estado_venta in (self.EstadoVenta.PARCIAL, self.EstadoVenta.PAGADO):
            return Decimal("0")
        minimo = (self.total * self.SENA_MINIMA).quantize(Decimal("0.01"))
        return max(Decimal("0"), minimo - self.total_cobrado)

    def recalcular_cobro(self):
        """Estado de venta, medio y fecha de cobro a partir de los pagos cargados. No hace nada sin pagos."""
        pagos = list(self.pagos.order_by("fecha", "id"))
        if not pagos:
            return
        cobrado = self.total_cobrado
        if cobrado <= 0:
            estado = self.EstadoVenta.PENDIENTE
        elif cobrado < self.total_a_cobrar:
            estado = self.EstadoVenta.PARCIAL
        else:
            estado = self.EstadoVenta.PAGADO
        self.estado_venta = estado
        cobros = [p for p in pagos if p.tipo != PagoPresupuesto.Tipo.DEVOLUCION]
        if cobros:
            self.medio_pago = cobros[-1].medio_pago
        self.fecha_cobro = cobros[-1].fecha if (estado == self.EstadoVenta.PAGADO and cobros) else None
        Presupuesto.objects.filter(pk=self.pk).update(
            estado_venta=self.estado_venta, medio_pago=self.medio_pago, fecha_cobro=self.fecha_cobro,
            updated_at=timezone.now())

    @property
    def total_pieces(self) -> int:
        return sum(item.quantity for item in self.items.all())

    @property
    def profit_total(self) -> Decimal:
        """
        Beneficio total del pedido: lo que se cobra por cada línea menos su
        costo promedio de producción (mismo costo que usa el margen del
        producto). El costo fijo se suma entero: no tiene costo de producción
        asociado, es ganancia pura del pedido.
        """
        return (
            sum((item.line_profit for item in self.items.all()), Decimal("0"))
            + self.fixed_cost
        ).quantize(Decimal("0.01"))

    @property
    def is_ready_to_deliver(self) -> bool:
        """
        Pedido APROBADO de CLIENTE que se sirvió entero del stock (de productos
        terminados o de piezas) y por eso no generó ningún trabajo de producción:
        no hay nada que imprimir, está listo para entregar y marcar como
        Completado. Los pedidos para_stock no aplican (no se entregan: su
        terminado va al stock interno al completarse).
        """
        if self.para_stock:
            return False
        if self.status == Presupuesto.Status.READY:
            return True
        return (
            self.status == Presupuesto.Status.APPROVED
            and self.stock_provisioned
            and not self.jobs.exists()
            and not self.tiene_items_esperando_diseno
        )

    def terminar_post_impresion(self):
        """Post-impresión → Listo para entregar. Un pedido para stock no se entrega: pasa directo a Entregado
        (COMPLETED) y sus terminados se suman al stock. Devuelve False si no estaba en post-impresión."""
        Status = Presupuesto.Status
        if self.status != Status.POST_PRINT:
            return False
        old = self.status
        self.status = Status.COMPLETED if self.para_stock else Status.READY
        self.apply_status_change(old)
        self.save()
        return True

    def marcar_entregado(self, quien=""):
        """Listo para entregar (o servido entero de stock) → Entregado, con quién lo entregó."""
        if not self.is_ready_to_deliver:
            return False
        old = self.status
        self.status = Presupuesto.Status.COMPLETED
        self.delivered_by = (quien or "")[:60]
        self.apply_status_change(old)
        self.save()
        return True

    # ---- Producción / tiempos ----

    @property
    def total_print_hours(self) -> Decimal:
        """Horas de impresión del pedido: Σ productos × cantidad × horas/producto."""
        return sum(
            (
                Decimal(item.quantity) * _dec(item.producto.total_machine_hours)
                for item in self.items.select_related("producto").all()
            ),
            Decimal("0"),
        ).quantize(Decimal("0.01"))

    @property
    def total_post_processing_minutes(self) -> Decimal:
        """Suma del post-proceso de todos los productos del pedido × cantidad."""
        return sum(
            (
                Decimal(item.quantity) * _dec(item.producto.post_processing_minutes)
                for item in self.items.select_related("producto").all()
            ),
            Decimal("0"),
        ).quantize(Decimal("0.01"))

    @property
    def estimated_print_ready(self):
        """
        Momento estimado en que termina de imprimirse TODO el pedido: el máximo
        fin de impresión entre sus trabajos abiertos. None si no hay trabajos.
        """
        ends = [
            job.estimated_print_end
            for job in self.jobs.all()
            if job.is_open and job.estimated_print_end
        ]
        return max(ends) if ends else None

    @property
    def estimated_delivery(self):
        """
        Entrega estimada = fin de impresión de todo el pedido + post-proceso total.
        El post-proceso va en serie después de imprimir (lo hacés vos a mano).
        """
        from datetime import timedelta

        print_ready = self.estimated_print_ready
        if print_ready is None:
            return None
        return print_ready + timedelta(minutes=float(self.total_post_processing_minutes))

    def productos_sin_diseno_listo(self):
        """
        Sin modificar nada: si este presupuesto se aprobara AHORA, calcula qué
        productos necesitarían imprimirse (no se cubren 100% con el stock de
        terminados + stock de piezas) pero todavía no tienen marcado 'Diseño
        listo' en su costeo. Devuelve una lista de nombres (ordenada), vacía si
        no hay ninguno. Se usa para avisar/bloquear ANTES de aprobar.
        """
        return sorted({item.producto.name for item in self.items.select_related("producto").all()
                       if not item.produccion_generada and self._item_espera_diseno(item)})

    def _item_espera_diseno(self, item) -> bool:
        """La línea necesita imprimirse (no se cubre con stock de terminados ni de piezas) y su producto todavía no
        tiene Diseño listo: no se descuenta ni se encola hasta que lo tenga."""
        producto = item.producto
        if producto.diseno_listo or item.quantity <= 0:
            return False
        qty = item.quantity if self.para_stock else max(item.quantity - producto.stock_quantity, 0)
        if qty <= 0:
            return False
        for pp in producto.producto_piezas.select_related("pieza").all():
            units_required = pp.units_needed * qty
            if units_required > 0 and units_required - min(pp.pieza.stock_quantity, units_required) > 0:
                return True
        return False

    def _item_espera_costeo(self, item) -> bool:
        """La línea necesita producirse (no se cubre con stock de terminados) y su producto no tiene ficha de costeo
        (ninguna pieza cargada): no se sabe qué imprimir, así que espera a que se cargue la ficha."""
        producto = item.producto
        if item.quantity <= 0 or producto.producto_piezas.exists():
            return False
        qty = item.quantity if self.para_stock else max(item.quantity - producto.stock_quantity, 0)
        return qty > 0

    def productos_sin_costeo(self):
        """Como productos_sin_diseno_listo, pero para la ficha de costeo: productos que habría que producir y no
        tienen piezas cargadas."""
        return sorted({item.producto.name for item in self.items.select_related("producto").all()
                       if not item.produccion_generada and self._item_espera_costeo(item)})

    @property
    def tiene_items_esperando_diseno(self) -> bool:
        return self.stock_provisioned and self.items.filter(produccion_generada=False, quantity__gt=0).exists()

    def provisionar_items_listos(self):
        """Lucas marcó Diseño listo en algún producto: las líneas de este pedido que esperaban ese diseño pasan al
        precio final (si era provisorio), descuentan su stock/material y entran a la cola. Idempotente."""
        Status = Presupuesto.Status
        if self.status not in (Status.APPROVED, Status.IN_PRODUCTION) or not self.stock_provisioned:
            return None
        for item in self.items.select_related("producto").filter(produccion_generada=False):
            if item.precio_provisorio and item.producto.diseno_listo:
                item.unit_price = item.producto.unit_price
                item.precio_provisorio = False
                item.save(update_fields=["unit_price", "precio_provisorio"])
        with transaction.atomic():
            result = self._provision_production(solo_pendientes=True)
        self.refresh_delivery()
        self.recalcular_cobro()
        return result

    def _provision_production(self, solo_pendientes=False, credito_piezas=None):
        """
        Al APROBAR el pedido (= confirmarlo) hace de una sola vez todo el trabajo
        de inventario y cola, de forma idempotente (no descuenta dos veces):

          1. Recorre cada pieza que necesita cada producto. Lo que haya en STOCK
             DE PIEZAS se descuenta y NO se imprime; solo se manda a la cola lo
             que falta imprimir.
          2. Crea un trabajo de producción por cada pieza a imprimir, asignado a
             una máquina (respetando AMS), y descuenta su FILAMENTO del inventario
             ahí mismo (gramos por corrida × corridas × merma).
          3. Descuenta los AGREGADOS a nivel producto (× cantidad).

        El material se descuenta acá, al aprobar (no al imprimir), así las
        métricas de inventario y costos lo reflejan apenas se confirma el pedido.

        Devuelve {"from_stock": [...], "shortages": [...]}:
          - from_stock: piezas que salieron de stock (no se imprimen).
          - shortages: insumos cuyo stock no alcanzó al descontar.
        """
        from production.models import ProductionJob
        from production.scheduler import machine_free_times, next_order, recommend_machine

        from inventory.models import StockMovement

        result = {"from_stock": [], "from_finished": [], "shortages": [], "esperando_diseno": [], "esperando_costeo": []}
        primera_vez = not self.stock_provisioned
        if not primera_vez and not solo_pendientes:
            return result

        # 27/11/2026: las líneas cuyo producto todavía no tiene Diseño listo NO se descuentan ni se encolan (antes
        # bloqueaban la aprobación entera). Quedan esperando y se generan solas cuando Lucas marca Diseño listo.
        # 01/12/2026: igual con las líneas cuyo producto no tiene ficha de costeo (sin piezas no se sabe qué imprimir
        # ni cuánto filamento descontar; antes se daban por hechas con 0 trabajos y el pedido quedaba «listo para
        # entregar»). Se generan solas cuando se carga la ficha (ver ProductoPieza post_save).
        listos = []
        for item in self.items.select_related("producto").filter(produccion_generada=False):
            espera_diseno, espera_costeo = self._item_espera_diseno(item), self._item_espera_costeo(item)
            if espera_diseno:
                result["esperando_diseno"].append(item.producto.name)
            if espera_costeo:
                result["esperando_costeo"].append(item.producto.name)
            if not (espera_diseno or espera_costeo):
                listos.append(item)

        free = machine_free_times()

        # 0) Pedido de CLIENTE: primero servimos del stock de PRODUCTOS TERMINADOS
        #    (ya armados). Lo que sale de ahí no se produce ni consume piezas,
        #    material o agregados (esos ya se gastaron cuando se fabricó el stock).
        #    Los pedidos 'para stock' nunca consumen su propio stock: producen.
        produce_qty = {}  # item.id -> unidades que sí hay que producir
        for item in listos:
            qty = item.quantity
            if not self.para_stock and qty > 0:
                from_finished = min(item.producto.stock_quantity, qty)
                if from_finished > 0:
                    Producto.objects.filter(pk=item.producto_id).update(
                        stock_quantity=models.F("stock_quantity") - from_finished
                    )
                    item.from_finished_stock = from_finished
                    item.save(update_fields=["from_finished_stock"])
                    qty -= from_finished
                    result["from_finished"].append(
                        {"producto": str(item.producto), "units": from_finished}
                    )
            produce_qty[item.id] = qty

        # 1) Planificamos qué imprimir, descontando primero lo ya impreso de este pedido (al editarlo) y después
        #    el stock de piezas.
        credito = dict(credito_piezas or {})
        plan = []  # (item, pieza, unidades_a_imprimir)
        for item in listos:
            item_qty = produce_qty[item.id]
            if item_qty <= 0:
                continue
            for pp in item.producto.producto_piezas.select_related("pieza").all():
                pieza = pp.pieza
                units_required = pp.units_needed * item_qty
                if units_required <= 0:
                    continue
                ya_hecho = min(credito.get(pieza.pk, 0), units_required)
                if ya_hecho:
                    credito[pieza.pk] -= ya_hecho
                    units_required -= ya_hecho
                    if units_required <= 0:
                        continue
                from_stock = min(pieza.stock_quantity, units_required)
                if from_stock > 0:
                    Pieza.objects.filter(pk=pieza.pk).update(
                        stock_quantity=models.F("stock_quantity") - from_stock
                    )
                    result["from_stock"].append(
                        {
                            "pieza": pieza.name,
                            "producto": str(item.producto),
                            "units": from_stock,
                        }
                    )
                to_print = units_required - from_stock
                if to_print > 0:
                    plan.append((item, pieza, to_print))

        # Lo impreso de más (se bajó la cantidad al editar el pedido) va al stock de piezas.
        for pieza_id, sobra in credito.items():
            if sobra > 0:
                Pieza.objects.filter(pk=pieza_id).update(stock_quantity=models.F("stock_quantity") + sobra)
                result.setdefault("sobrante_a_stock", []).append({"pieza_id": pieza_id, "units": sobra})

        # 2) Creamos los trabajos (los más largos primero, para balancear las
        #    colas) y descontamos el filamento de cada uno.
        def _job_hours(pieza, to_print):
            runs = math.ceil(to_print / (pieza.pieces_per_gcode or 1))
            return (_dec(pieza.print_time_minutes) / Decimal("60")) * runs

        # Prioridad manual del producto primero (1=Alta … 9=Sin prioridad va al
        # final); a igual prioridad, el trabajo más largo se asigna antes.
        plan.sort(key=lambda t: -_job_hours(t[1], t[2]))  # todo el pedido comparte la prioridad del cliente

        for item, pieza, to_print in plan:
            print_hours = _job_hours(pieza, to_print)
            machine, free = recommend_machine(
                print_hours,
                _free_cache=free,
                requires_multicolor=pieza.requires_ams,
            )
            # Siempre al final de la cola de su máquina (08/12/2026, antes un pedido nuevo podía colarse).
            order = next_order(machine) if machine is not None else 0
            job = ProductionJob.objects.create(
                presupuesto=self,
                producto=item.producto,
                pieza=pieza,
                quantity=to_print,
                machine=machine,
                order=order,
            )
            # Descuenta el filamento de esta pieza ahora mismo (al aprobar).
            result["shortages"].extend(job.consume_stock())

        # 3) Agregados a nivel producto (× lo que se PRODUCE, no lo servido del
        #    stock de terminados, que ya traía sus agregados).
        for item in listos:
            item_qty = produce_qty[item.id]
            if item_qty <= 0:
                continue
            producto = item.producto
            for line in producto.aggregate_lines.select_related("aggregate").all():
                qty = producto.aggregate_qty_needed(line, item_qty)
                if qty <= 0:
                    continue
                agg = line.aggregate
                shortage = agg.deduct_stock(qty, allow_negative=True)
                note = gettext("Pedido #%(pk)s: %(producto)s ×%(qty)s") % {
                    "pk": self.pk,
                    "producto": producto,
                    "qty": item.quantity,
                }
                if shortage > 0:
                    note += gettext(" (faltaron %(shortage)s: quedó en negativo)") % {
                        "shortage": shortage
                    }
                    result["shortages"].append({"item": str(agg), "missing": shortage})
                StockMovement.objects.create(
                    aggregate=agg,
                    quantity=-qty,
                    reason=StockMovement.Reason.PRODUCTION,
                    related_presupuesto=self,
                    note=note,
                )

        for item in listos:
            item.produccion_generada = True
            item.save(update_fields=["produccion_generada"])
        self.stock_provisioned = True
        self.save(update_fields=["stock_provisioned", "updated_at"])
        if not primera_vez:
            return result

        from config.zapier import notificar

        notificar(
            "presupuesto_aprobado",
            {
                "presupuesto_id": self.pk,
                "cliente": self.client_name,
                "total": str(self.total),
                "total_piezas": self.total_pieces,
                "para_stock": self.para_stock,
                "faltantes": result["shortages"],
            },
        )
        return result

    def refresh_delivery(self):
        """
        Recalcula la cola completa y, si la entrega no fue fijada a mano,
        actualiza la fecha de entrega estimada del presupuesto.
        """
        from production.scheduler import persist_schedule

        persist_schedule()
        if not self.due_date_is_manual:
            # persist_schedule() actualizó los jobs en la DB; si la relación
            # estaba prefetcheada, limpiamos su caché para releer los tiempos
            # frescos al calcular la entrega.
            if hasattr(self, "_prefetched_objects_cache"):
                self._prefetched_objects_cache.pop("jobs", None)
            delivery = self.estimated_delivery
            if delivery is not None and delivery != self.due_date:
                self.due_date = delivery
                self.save(update_fields=["due_date", "updated_at"])

    # ---- Stock ----

    def check_stock_availability(self):
        """
        Suma el consumo de materia prima de todos los productos del presupuesto
        (cada uno × su cantidad) y devuelve los faltantes, sin modificar nada.
        """
        from collections import defaultdict

        fil_needed = defaultdict(Decimal)
        fil_obj = {}
        agg_needed = defaultdict(Decimal)
        agg_obj = {}

        for item in self.items.select_related("producto").all():
            producto = item.producto
            for filament, grams_per_product in producto.aggregated_filament():
                needed = producto.filament_grams_needed(grams_per_product, item.quantity)
                fil_needed[filament.id] += needed
                fil_obj[filament.id] = filament
            for line in producto.aggregate_lines.select_related("aggregate").all():
                needed = producto.aggregate_qty_needed(line, item.quantity)
                agg_needed[line.aggregate_id] += needed
                agg_obj[line.aggregate_id] = line.aggregate

        shortages = []
        for fid, needed in fil_needed.items():
            fil = fil_obj[fid]
            if not fil.has_enough_stock(needed):
                shortages.append(
                    {
                        "type": "filament",
                        "item": str(fil),
                        "needed": needed,
                        "available": fil.stock_grams,
                        "missing": max(needed - fil.stock_grams, Decimal("0")),
                    }
                )
        for aid, needed in agg_needed.items():
            agg = agg_obj[aid]
            if not agg.has_enough_stock(needed):
                shortages.append(
                    {
                        "type": "aggregate",
                        "item": str(agg),
                        "needed": needed,
                        "available": agg.stock_quantity,
                        "missing": max(needed - agg.stock_quantity, Decimal("0")),
                    }
                )
        return shortages

    def approve(self):
        """
        Pasa el presupuesto a APPROVED y lo mete a producción: descuenta el stock
        de piezas, genera los trabajos de las que hay que imprimir, descuenta su
        material (filamento + agregados) y calcula la entrega estimada.

        El material se descuenta acá, al aprobar (no al imprimir), así el consumo
        impacta de inmediato en las métricas de inventario y costos.
        Devuelve {"from_stock": [...], "shortages": [...]}.
        Solo se puede aprobar en estado Borrador o Enviado.
        """
        approvable_statuses = {Presupuesto.Status.DRAFT, Presupuesto.Status.SENT}
        if self.status not in approvable_statuses:
            raise PresupuestoNotApprovableError(
                gettext(
                    "No se puede aprobar el presupuesto #%(pk)s: su estado es "
                    "'%(status)s'. Solo se pueden aprobar presupuestos en estado "
                    "Borrador o Enviado."
                )
                % {"pk": self.pk, "status": self.get_status_display()}
            )
        # 04/12/2026 (dueño): la seña ya NO frena la confirmación; el único filtro es el OK de Lucas. Si falta, la
        # tarjeta del kanban lo marca en rojo («Falta cobrar la seña»).

        with transaction.atomic():
            self.status = Presupuesto.Status.APPROVED
            self.approved_at = timezone.now()
            self.save(update_fields=["status", "approved_at", "updated_at"])

            # Al aprobar, el pedido entra a producción: descuenta stock de piezas,
            # genera los trabajos, descuenta el material y arma la cola.
            result = self._provision_production()

        # Fuera de la transacción: recalcula cola y entrega.
        self.refresh_delivery()

        return result

    def apply_status_change(self, old_status):
        """
        Sincroniza las fechas de estado y dispara los efectos de producción
        cuando el estado se cambia "a mano" desde el admin (el dropdown del
        formulario, que no pasa por approve()).

        - Setea la fecha del nuevo estado si todavía está vacía (idempotente).
        - Al pasar a APROBADO, descuenta el inventario y genera la cola de
          producción (idempotente) y recalcula la entrega estimada.
        - Si el estado salta directo a EN PRODUCCIÓN o COMPLETADO sin haber
          pasado por APROBADO (p. ej. desde el dropdown del listado), igual
          se genera la cola/se descuenta el inventario acá: si no, el pedido
          queda mostrando un estado de producción que nunca se generó (sin
          trabajo asignado a ninguna máquina).
        Devuelve {"from_stock": [...], "shortages": [...]} si hubo
        aprobación/provisión, si no None.

        Pensado para llamarse DESPUÉS de guardar los ítems (en save_related),
        así _provision_production() ve los productos del presupuesto.
        """
        Status = Presupuesto.Status
        if old_status == self.status:
            return None

        now = timezone.now()
        result = None

        if self.status == Status.SENT and not self.sent_at:
            self.sent_at = now
        elif self.status == Status.APPROVED:
            if not self.approved_at:
                self.approved_at = now
            result = self._provision_production()
        elif self.status == Status.IN_PRODUCTION:
            if not self.stock_provisioned:
                if not self.approved_at:
                    self.approved_at = now
                result = self._provision_production()
            if not self.production_started_at:
                self.production_started_at = now
        elif self.status in (Status.POST_PRINT, Status.READY, Status.COMPLETED):
            if not self.stock_provisioned:
                if not self.approved_at:
                    self.approved_at = now
                result = self._provision_production()
            if not self.production_finished_at:
                self.production_finished_at = now
            if self.status in (Status.READY, Status.COMPLETED) and not self.ready_at:
                self.ready_at = now
            if self.status == Status.COMPLETED and not self.completed_at:
                self.completed_at = now
            # Pedido para stock: al completarlo, sus terminados van al stock.
            self.add_finished_to_stock()
        elif self.status == Status.CANCELLED:
            # Cancelar un pedido aprobado revierte el inventario y cancela su cola.
            result = self.cancel(old_status=old_status)

        self.save(
            update_fields=[
                "sent_at",
                "approved_at",
                "production_started_at",
                "production_finished_at",
                "ready_at",
                "completed_at",
                "updated_at",
            ]
        )

        if self.status == Status.APPROVED:
            self.refresh_delivery()

        return result

    ESTADOS_EDITABLES = ("APPROVED", "IN_PRODUCTION", "POST_PRINT", "READY")  # editar pedido confirmado

    DIAS_VENCIMIENTO = 10  # 27/11/2026: Enviado sin respuesta del cliente → se cancela solo y se avisa

    @classmethod
    def vencer_sin_respuesta(cls, dias=None, simular=False):
        """Cancela los presupuestos Enviados hace más de `dias` días (por defecto 10) y avisa a Slack para que le
        llegue a quien vendió y a Lucas. Devuelve la lista de lo vencido. Con simular=True no toca nada."""
        from datetime import timedelta

        from django.db.models import Q
        from django.db.models.functions import Coalesce

        dias = cls.DIAS_VENCIMIENTO if dias is None else dias
        limite = timezone.now() - timedelta(days=dias)
        qs = (cls.objects.filter(status=cls.Status.SENT)
              .annotate(_enviado=Coalesce("sent_at", "created_at"))
              .filter(Q(_enviado__lt=limite)).order_by("_enviado"))
        vencidos = []
        for p in qs:
            vencidos.append({"id": p.pk, "cliente": p.client_name, "vendedor": p.vendedor,
                             "enviado": timezone.localtime(p._enviado).date().isoformat()})
            if simular:
                continue
            nota = gettext("Cancelado solo: %(dias)s días sin respuesta del cliente (%(fecha)s).") % {
                "dias": dias, "fecha": timezone.localdate().isoformat()}
            p.description = (f"{p.description}\n\n{nota}" if p.description else nota)
            p.save(update_fields=["description", "updated_at"])
            p.cancel(old_status=cls.Status.SENT)
        if vencidos and not simular:
            from config.slack import notificar

            lineas = "\n".join(f"• #{v['id']} {v['cliente']} — vendió {v['vendedor'] or 'sin vendedor'}"
                                for v in vencidos)
            notificar("presupuesto_vencido", gettext(
                ":hourglass: Presupuestos cancelados por %(dias)s días sin respuesta:\n%(lineas)s")
                % {"dias": dias, "lineas": lineas})
        return vencidos

    def motivo_no_borrar(self) -> str:
        """Por qué este presupuesto NO se puede borrar ("" si se puede).

        Borrar no devuelve el material descontado al aprobar ni anula el cobro en caja (quedan huérfanos): una venta
        aprobada, en producción, completada, que descontó material sin devolverlo o que tiene un cobro CONFIRMADO en
        caja se CANCELA (Estado → Cancelado), no se borra. Se pueden borrar borradores, enviados y cancelados sin cobro
        confirmado (27/11/2026)."""
        from caja.models import MovimientoCaja

        Status = Presupuesto.Status
        if self.status in (Status.APPROVED, Status.IN_PRODUCTION, Status.POST_PRINT, Status.READY, Status.COMPLETED):
            return gettext("está %(estado)s: primero cancelalo (Estado → Cancelado) para devolver el material y anular "
                           "el cobro") % {"estado": self.get_status_display().lower()}
        if self.stock_provisioned and not self.stock_reversed:
            return gettext("descontó material que todavía no se devolvió: cancelalo primero")
        if MovimientoCaja.objects.filter(presupuesto=self, estado=MovimientoCaja.Estado.CONFIRMADO).exists():
            return gettext("tiene un cobro confirmado en caja: queda cancelado como registro (si el cobro fue un error, "
                           "anulalo primero en el Panel de caja)")
        return ""

    def cancel(self, old_status=None):
        """
        Cancela el pedido y, si estaba APROBADO o EN PRODUCCIÓN y todavía no se
        revirtió, devuelve el inventario que se había descontado al aprobar:

          - Trabajos en cola (no impresos): se cancelan y se DEVUELVE su filamento
            (no se van a imprimir, el material sigue en el estante).
          - Trabajos ya IMPRESOS: las piezas físicas pasan al stock de piezas. El
            filamento de esos ya se usó de verdad, así que no se devuelve.
          - Piezas que se habían tomado del stock de piezas: se devuelven.
          - Agregados: se devuelven completos (se usan recién al armar el pedido,
            y un pedido cancelado nunca llegó a armarse).

        No revierte si el pedido ya estaba ENTREGADO (COMPLETED).
        Idempotente vía `stock_reversed`. Devuelve un resumen
        {"filaments": [...], "aggregates": [...], "piezas": [...], "jobs_cancelled": n}.
        """
        from collections import defaultdict

        from production.models import HistorialImpresion, ProductionJob

        from inventory.models import Aggregate, Filament, StockMovement

        Status = Presupuesto.Status
        JobStatus = ProductionJob.Status
        summary = {
            "filaments": [],
            "aggregates": [],
            "piezas": [],
            "finished": [],
            "jobs_cancelled": 0,
        }

        prev = old_status if old_status is not None else self.status
        do_reverse = (
            self.stock_provisioned
            and not self.stock_reversed
            and prev in (Status.APPROVED, Status.IN_PRODUCTION, Status.POST_PRINT, Status.READY)
        )

        with transaction.atomic():
            if do_reverse:
                self._revertir_inventario(summary)

                self.stock_reversed = True
            else:
                # Nada que revertir: solo cancelamos los trabajos que quedaron
                # en cola (no tocamos los ya impresos).
                for job in self.jobs.exclude(
                    status__in=[JobStatus.DONE, JobStatus.CANCELLED]
                ):
                    job.status = JobStatus.CANCELLED
                    job.save(update_fields=["status"])
                    job.register_history(estado=HistorialImpresion.Estado.CANCELADO)
                    summary["jobs_cancelled"] += 1

            self.status = Status.CANCELLED
            self.save(update_fields=["status", "stock_reversed", "updated_at"])

            self._revert_movimientos_caja()

        return summary

    def _revertir_inventario(self, summary, conservar_iniciados=False, items_antes=None):
        """Devuelve lo que se descontó al generar la producción. Lo usan cancel() y recalcular_pedido().

        Con conservar_iniciados=True (editar un pedido) los trabajos impresos o imprimiéndose NO se tocan: se
        devuelven como crédito {pieza_id: unidades} para que la producción nueva no los vuelva a imprimir.
        """
        from collections import defaultdict

        from production.models import HistorialImpresion, ProductionJob

        from inventory.models import Aggregate, Filament, StockMovement

        JobStatus = ProductionJob.Status
        credito = defaultdict(int)
        # Al editar, lo que se devuelve se calcula sobre las líneas COMO ESTABAN al generar la producción (la foto
        # tomada antes de guardar la edición), no sobre las nuevas.
        items = items_antes if items_antes is not None else list(self.items.select_related("producto").all())
        jobs = list(
            self.jobs.select_related("pieza", "producto").exclude(
                status=JobStatus.CANCELLED
            )
        )
        # Cuánto se había encolado de cada pieza (impreso o por imprimir).
        queued_by_pieza = defaultdict(int)
        for job in jobs:
            if job.pieza_id:
                queued_by_pieza[job.pieza_id] += job.quantity

        for job in jobs:
            if conservar_iniciados and job.status in (JobStatus.DONE, JobStatus.PRINTING):
                # Al editar el pedido: lo impreso o imprimiéndose se queda y cuenta como ya hecho (crédito).
                if job.pieza_id:
                    credito[job.pieza_id] += job.quantity
                continue
            if job.status == JobStatus.DONE:
                # Ya impreso: las piezas del pedido pasan a stock. El
                # filamento ya se consumió de verdad (no se devuelve).
                if job.pieza_id and job.quantity:
                    Pieza.objects.filter(pk=job.pieza_id).update(
                        stock_quantity=models.F("stock_quantity")
                        + job.quantity
                    )
                    summary["piezas"].append(
                        {
                            "pieza": job.pieza.name,
                            "units": job.quantity,
                            "motivo": gettext("ya impresa"),
                        }
                    )
                continue

            # Trabajo en cola (no impreso): devolvemos su filamento.
            if job.stock_consumed:
                self._return_job_filament(
                    job, summary, Filament, StockMovement
                )
            job.status = JobStatus.CANCELLED
            job.save(update_fields=["status"])
            job.register_history(estado=HistorialImpresion.Estado.CANCELADO)
            summary["jobs_cancelled"] += 1

        # Piezas que se habían tomado del stock (no impresas): devolverlas.
        # Se reconstruye sobre lo que se PRODUJO (cantidad − lo servido del
        # stock de terminados), que es lo que generó piezas y agregados.
        required_by_pieza = defaultdict(int)
        pieza_obj = {}
        for item in items:
            produced = item.quantity - item.from_finished_stock
            if produced <= 0 or not item.produccion_generada:
                continue
            for pp in item.producto.producto_piezas.select_related("pieza").all():
                pieza = pp.pieza
                required_by_pieza[pieza.pk] += pp.units_needed * produced
                pieza_obj[pieza.pk] = pieza
        for pid, required in required_by_pieza.items():
            from_stock = required - queued_by_pieza.get(pid, 0)
            if from_stock > 0:
                Pieza.objects.filter(pk=pid).update(
                    stock_quantity=models.F("stock_quantity") + from_stock
                )
                summary["piezas"].append(
                    {
                        "pieza": pieza_obj[pid].name,
                        "units": from_stock,
                        "motivo": gettext("estaba en stock"),
                    }
                )

        # Agregados (a nivel producto): se devuelven por lo producido.
        for item in items:
            produced = item.quantity - item.from_finished_stock
            if produced <= 0 or not item.produccion_generada:
                continue
            producto = item.producto
            for line in producto.aggregate_lines.select_related(
                "aggregate"
            ).all():
                qty = producto.aggregate_qty_needed(line, produced)
                if qty <= 0:
                    continue
                agg = line.aggregate
                Aggregate.objects.filter(pk=agg.pk).update(
                    stock_quantity=models.F("stock_quantity") + qty
                )
                StockMovement.objects.create(
                    aggregate=agg,
                    quantity=qty,
                    reason=StockMovement.Reason.BUDGET_CANCELLED,
                    related_presupuesto=self,
                    note=gettext(
                        "Cancelación pedido #%(pk)s: %(producto)s ×%(qty)s"
                    )
                    % {"pk": self.pk, "producto": producto, "qty": produced},
                )
                summary["aggregates"].append({"item": str(agg), "units": qty})

        # Stock de PRODUCTOS TERMINADOS que se había servido al aprobar:
        # se devuelve (esas unidades nunca se entregaron).
        for item in items:
            if item.from_finished_stock > 0:
                Producto.objects.filter(pk=item.producto_id).update(
                    stock_quantity=models.F("stock_quantity")
                    + item.from_finished_stock
                )
                summary["finished"].append(
                    {
                        "producto": str(item.producto),
                        "units": item.from_finished_stock,
                    }
                )
                if items_antes is None:
                    item.from_finished_stock = 0
                    item.save(update_fields=["from_finished_stock"])
        return credito

    def foto_items(self):
        """Las líneas como están ahora (objetos en memoria): se toma ANTES de editar un pedido confirmado y se pasa a
        recalcular_pedido() para devolver lo correcto."""
        return list(self.items.select_related("producto").all())

    def desaprobar(self, status_antes=None):
        """Deshacer una aprobación recién hecha (27/11/2026, «Deshacer» de Roque): devuelve todo lo que se descontó
        y saca los trabajos de la cola; el pedido vuelve a Borrador o Enviado como estaba. Solo si no se empezó a
        imprimir nada. Devuelve el resumen de lo devuelto o lanza ValueError con el motivo."""
        from production.models import ProductionJob

        Status = Presupuesto.Status
        if self.status not in (Status.APPROVED, Status.IN_PRODUCTION):
            raise ValueError(gettext("ya no está aprobado (está %(e)s)") % {"e": self.get_status_display().lower()})
        if self.jobs.filter(status__in=[ProductionJob.Status.PRINTING, ProductionJob.Status.DONE]).exists():
            raise ValueError(gettext("ya se empezó a imprimir: si no va, cancelalo"))
        devuelto = {"filaments": [], "aggregates": [], "piezas": [], "finished": [], "jobs_cancelled": 0}
        with transaction.atomic():
            if self.stock_provisioned and not self.stock_reversed:
                self._revertir_inventario(devuelto)
            for job in self.jobs.exclude(status=ProductionJob.Status.CANCELLED):
                job.status = ProductionJob.Status.CANCELLED
                job.save(update_fields=["status"])
            self.items.update(produccion_generada=False, from_finished_stock=0)
            self.status = status_antes if status_antes in (Status.DRAFT, Status.SENT) else Status.SENT
            self.approved_at = None
            self.production_started_at = None
            self.stock_provisioned = False
            self.stock_reversed = False
            self.save(update_fields=["status", "approved_at", "production_started_at", "stock_provisioned",
                                     "stock_reversed", "updated_at"])
        return devuelto

    def recalcular_pedido(self, items_antes):
        """Editar un pedido ya confirmado (27/11/2026): después de cambiar líneas (cantidad, producto, color) se
        recalcula todo sobre lo nuevo.

          1. Se devuelve lo que no arrancó: trabajos en cola (y su filamento), piezas y terminados tomados del stock,
             agregados. Lo impreso o imprimiéndose se conserva.
          2. Se vuelve a generar la producción de todas las líneas: lo ya impreso cuenta como hecho y, si sobra
             (bajó la cantidad), va al stock de piezas.
          3. Si quedó algo por imprimir, el pedido vuelve a producción; se recalculan entrega y saldo.

        Devuelve el resumen de lo devuelto y lo generado, o None si el pedido no está en una etapa editable."""
        from production.models import ProductionJob

        Status = Presupuesto.Status
        if self.status not in self.ESTADOS_EDITABLES or not self.stock_provisioned or self.stock_reversed:
            return None
        devuelto = {"filaments": [], "aggregates": [], "piezas": [], "finished": [], "jobs_cancelled": 0}
        with transaction.atomic():
            credito = self._revertir_inventario(devuelto, conservar_iniciados=True, items_antes=items_antes)
            self.items.update(produccion_generada=False, from_finished_stock=0)
            result = self._provision_production(solo_pendientes=True, credito_piezas=credito)
            abiertos = self.jobs.exclude(status__in=[ProductionJob.Status.DONE, ProductionJob.Status.CANCELLED])
            if self.status in (Status.POST_PRINT, Status.READY) and (abiertos.exists()
                                                                    or self.tiene_items_esperando_diseno):
                iniciado = self.jobs.filter(
                    status__in=[ProductionJob.Status.PRINTING, ProductionJob.Status.DONE]).exists()
                self.status = Status.IN_PRODUCTION if iniciado else Status.APPROVED
                self.save(update_fields=["status", "updated_at"])
        self.sync_status_from_jobs()
        self.refresh_delivery()
        self.recalcular_cobro()
        return {"devuelto": devuelto, **result}

    def _revert_movimientos_caja(self):
        """
        Al cancelar, por cada `MovimientoCaja` vinculado a este presupuesto:
          - Si está CONFIRMADO (ya afectó el saldo real): se genera un
            contra-asiento (tipo opuesto, mismo monto, misma cuenta) en
            estado BORRADOR, para que el usuario lo revise y confirme — no
            se toca el saldo real solo, automáticamente.
          - Si está en BORRADOR (nunca se confirmó, nunca tocó el saldo
            real): simplemente se descarta.
        Los que ya estén DESCARTADOS no se tocan. Import diferido para
        evitar un ciclo (`caja` depende de `budgets`, no al revés).
        """
        from caja.models import MovimientoCaja

        # Los cobros cargados como pagos (seña/saldo) NO se revierten solos: la devolución, si la hay, se carga a
        # mano como un pago de tipo Devolución (decisión 27/11/2026).
        for mov in list(self.movimientos_caja.filter(pago_presupuesto__isnull=True)):
            if mov.estado == MovimientoCaja.Estado.CONFIRMADO:
                tipo_opuesto = (
                    MovimientoCaja.Tipo.EGRESO
                    if mov.tipo == MovimientoCaja.Tipo.INGRESO
                    else MovimientoCaja.Tipo.INGRESO
                )
                MovimientoCaja.crear_borrador_automatico(
                    cuenta=mov.cuenta,
                    tipo=tipo_opuesto,
                    monto=mov.monto,
                    fecha=timezone.localdate(),
                    concepto=gettext("Reversa por cancelación — %(concepto)s")
                    % {"concepto": mov.concepto},
                    presupuesto=self,
                )
            elif mov.estado == MovimientoCaja.Estado.BORRADOR:
                mov.estado = MovimientoCaja.Estado.DESCARTADO
                mov.save(update_fields=["estado"])

    def _return_job_filament(self, job, summary, Filament, StockMovement):
        """Devuelve al stock el filamento que consumió un trabajo no impreso y
        registra el movimiento de reversa. Lo usa cancel()."""
        if job.pieza_id:
            waste = job.producto.waste_multiplier
            runs = job.gcode_runs
            for line in job.pieza.filament_lines.select_related("filament").all():
                grams = (
                    Decimal(str(line.grams_used)) * runs * waste
                ).quantize(Decimal("0.01"))
                Filament.objects.filter(pk=line.filament_id).update(
                    stock_grams=models.F("stock_grams") + grams
                )
                StockMovement.objects.create(
                    filament_id=line.filament_id,
                    quantity=grams,
                    reason=StockMovement.Reason.BUDGET_CANCELLED,
                    related_presupuesto=self,
                    note=gettext("Cancelación pedido #%(pk)s: %(name)s ×%(qty)s")
                    % {"pk": self.pk, "name": job.pieza.name, "qty": job.quantity},
                )
                summary["filaments"].append(
                    {"item": str(line.filament), "grams": grams}
                )
        else:
            producto = job.producto
            for fil, grams_per_product in producto.aggregated_filament():
                grams = producto.filament_grams_needed(grams_per_product, job.quantity)
                Filament.objects.filter(pk=fil.pk).update(
                    stock_grams=models.F("stock_grams") + grams
                )
                StockMovement.objects.create(
                    filament=fil,
                    quantity=grams,
                    reason=StockMovement.Reason.BUDGET_CANCELLED,
                    related_presupuesto=self,
                    note=gettext("Cancelación pedido #%(pk)s: %(producto)s ×%(qty)s")
                    % {"pk": self.pk, "producto": producto, "qty": job.quantity},
                )
                summary["filaments"].append({"item": str(fil), "grams": grams})

    def add_finished_to_stock(self):
        """
        Si es un pedido 'para stock' que llegó a COMPLETADO, suma cada producto
        terminado al stock de productos terminados (Producto.stock_quantity).
        Idempotente vía `finished_stock_added`. Devuelve la lista de lo sumado.
        """
        if (
            not self.para_stock
            or self.finished_stock_added
            or self.status != Presupuesto.Status.COMPLETED
        ):
            return []

        added = []
        with transaction.atomic():
            for item in self.items.select_related("producto").all():
                if item.quantity <= 0:
                    continue
                Producto.objects.filter(pk=item.producto_id).update(
                    stock_quantity=models.F("stock_quantity") + item.quantity
                )
                added.append(
                    {"producto": str(item.producto), "units": item.quantity}
                )
            self.finished_stock_added = True
            self.save(update_fields=["finished_stock_added", "updated_at"])
        return added

    def sync_status_from_jobs(self):
        """
        Hace que el estado del presupuesto refleje la realidad de su cola de
        producción. Una vez aprobado, los TRABAJOS son la fuente de verdad de
        la etapa de producción:

          - todos los trabajos En cola            -> Aprobado
          - alguno Imprimiendo / alguno Impreso   -> En producción
          - todos los trabajos Impresos           -> Post-impresión

        Solo AVANZA la etapa (nunca retrocede ni des-aprueba) y solo actúa si
        el presupuesto ya está Aprobado o más adelante. Setea las fechas de
        estado que falten. Devuelve True si cambió el estado.

        Así el estado del presupuesto se mantiene solo a partir de la cola: el
        usuario trabaja la cola (acá o en 'Trabajos de producción') y el pedido
        avanza de etapa automáticamente.
        """
        from production.models import ProductionJob

        Status = Presupuesto.Status
        order = {Status.APPROVED: 1, Status.IN_PRODUCTION: 2, Status.POST_PRINT: 3, Status.READY: 4, Status.COMPLETED: 5}
        if self.status not in order:
            return False

        jobs = [
            j
            for j in self.jobs.all()
            if j.status != ProductionJob.Status.CANCELLED
        ]
        if not jobs:
            return False

        all_done = all(j.status == ProductionJob.Status.DONE for j in jobs)
        any_started = any(
            j.status in (ProductionJob.Status.PRINTING, ProductionJob.Status.DONE)
            for j in jobs
        )
        if all_done and not self.tiene_items_esperando_diseno:
            target = Status.POST_PRINT
        elif all_done:
            target = Status.IN_PRODUCTION
        elif any_started:
            target = Status.IN_PRODUCTION
        else:
            target = Status.APPROVED

        if order[target] <= order[self.status]:
            return False  # no retroceder ni cambios sin avance

        now = timezone.now()
        self.status = target
        if not self.production_started_at:
            self.production_started_at = now
        if target == Status.POST_PRINT and not self.production_finished_at:
            self.production_finished_at = now
        self.save(
            update_fields=[
                "status",
                "production_started_at",
                "production_finished_at",
                "updated_at",
            ]
        )
        if target == Status.POST_PRINT:
            # Avisa a Slack (canal "pedidos-listos") que ya se imprimieron
            # todas las piezas de este pedido.
            from config.slack import notificar

            notificar(
                "pedido_completado",
                gettext(
                    ":white_check_mark: Pedido #%(pedido)s — %(cliente)s: se "
                    "terminaron de imprimir todas las piezas. Pasa a post-impresión."
                )
                % {"pedido": self.pk, "cliente": self.client_name},
            )
        return True


class PagoPresupuesto(models.Model):
    """Un pago de un pedido (27/11/2026): seña, saldo o devolución. Con medio de caja inmediata genera su borrador
    de movimiento de caja (ingreso; egreso si es devolución). Al guardar o borrar, recalcula el cobro del pedido."""

    class Tipo(models.TextChoices):
        SENA = "SENA", _("Seña")
        SALDO = "SALDO", _("Pago / saldo")
        DEVOLUCION = "DEVOLUCION", _("Devolución al cliente")

    presupuesto = models.ForeignKey(Presupuesto, on_delete=models.CASCADE, related_name="pagos",
                                    verbose_name=_("Presupuesto"))
    tipo = models.CharField(_("Tipo"), max_length=12, choices=Tipo.choices, default=Tipo.SENA)
    monto = models.DecimalField(_("Monto"), max_digits=12, decimal_places=2)
    fecha = models.DateField(_("Fecha"), default=timezone.localdate)
    medio_pago = models.CharField(_("Medio de pago"), max_length=20, choices=Presupuesto.MedioPago.choices)
    notas = models.CharField(_("Notas"), max_length=200, blank=True)
    cargado_por = models.CharField(_("Cargado por"), max_length=60, blank=True)
    movimiento_caja = models.OneToOneField(
        "caja.MovimientoCaja", on_delete=models.SET_NULL, null=True, blank=True, editable=False,
        related_name="pago_presupuesto", verbose_name=_("Movimiento de caja"))
    created_at = models.DateTimeField(_("Creado"), auto_now_add=True)

    class Meta:
        verbose_name = _("Pago")
        verbose_name_plural = _("Pagos")
        ordering = ["fecha", "id"]

    def __str__(self):
        return f"{self.get_tipo_display()} ${self.monto} ({self.fecha})"

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.monto is not None and self.monto <= 0:
            raise ValidationError({"monto": _("El monto tiene que ser mayor a 0 (la devolución se elige en «Tipo»).")})

    def save(self, *args, **kwargs):
        nuevo = self.pk is None
        super().save(*args, **kwargs)
        if nuevo:
            self._crear_movimiento_caja()
        elif self.movimiento_caja_id:
            self._sincronizar_movimiento()
        self.presupuesto.recalcular_cobro()

    def delete(self, *args, **kwargs):
        from caja.models import MovimientoCaja

        mov = self.movimiento_caja
        presupuesto = self.presupuesto
        if mov is not None:
            if mov.estado == MovimientoCaja.Estado.BORRADOR:
                mov.estado = MovimientoCaja.Estado.DESCARTADO
                mov.save(update_fields=["estado"])
            elif mov.estado == MovimientoCaja.Estado.CONFIRMADO:
                MovimientoCaja.crear_borrador_automatico(
                    cuenta=mov.cuenta,
                    tipo=MovimientoCaja.Tipo.EGRESO if mov.tipo == MovimientoCaja.Tipo.INGRESO
                    else MovimientoCaja.Tipo.INGRESO,
                    monto=mov.monto, fecha=timezone.localdate(),
                    concepto=gettext("Reversa por pago borrado — %(concepto)s") % {"concepto": mov.concepto},
                    presupuesto=presupuesto)
        result = super().delete(*args, **kwargs)
        presupuesto.recalcular_cobro()
        return result

    def _concepto(self):
        p = self.presupuesto
        return gettext("%(tipo)s presupuesto #%(pk)s — %(cliente)s") % {
            "tipo": self.get_tipo_display(), "pk": p.pk, "cliente": p.client_name}

    def _crear_movimiento_caja(self):
        """Borrador en caja si el medio es de caja inmediata y hay UNA cuenta configurada para ese medio (si no, se
        carga a mano, igual que el cobro automático de siempre)."""
        from caja.models import CuentaCaja, MovimientoCaja

        if self.medio_pago not in Presupuesto.CAJA_INMEDIATA_MEDIOS_PAGO:
            return
        # 05/12/2026: con varias cuentas para el mismo medio (ej. «Mercado Pago», «Horas maquinas», «Mano de obra») se
        # usa la que se llama igual que el medio, como en compras y gastos. Antes no se generaba nada (sin avisar).
        cuenta = CuentaCaja.para_medio(self.medio_pago, self.get_medio_pago_display())
        if cuenta is None:
            return
        mov = MovimientoCaja.crear_borrador_automatico(
            cuenta=cuenta,
            tipo=MovimientoCaja.Tipo.EGRESO if self.tipo == self.Tipo.DEVOLUCION else MovimientoCaja.Tipo.INGRESO,
            monto=self.monto, fecha=self.fecha, concepto=self._concepto(), presupuesto=self.presupuesto)
        PagoPresupuesto.objects.filter(pk=self.pk).update(movimiento_caja=mov)
        self.movimiento_caja = mov

    def _sincronizar_movimiento(self):
        """Si se corrige el pago y su movimiento sigue en borrador, se corrige igual (uno confirmado no se toca)."""
        from caja.models import MovimientoCaja

        MovimientoCaja.objects.filter(pk=self.movimiento_caja_id, estado=MovimientoCaja.Estado.BORRADOR).update(
            monto=self.monto, fecha=self.fecha, concepto=self._concepto(),
            tipo=MovimientoCaja.Tipo.EGRESO if self.tipo == self.Tipo.DEVOLUCION else MovimientoCaja.Tipo.INGRESO)


class Metricas(Presupuesto):
    """
    Proxy de Presupuesto para tener en el admin una página propia de 'Panel de
    métricas' (KPIs de producción, inventario, costos y resultado). No crea
    tabla nueva: la vista se arma en el admin con budgets.metrics.

    Las ventas y el estado de cobro (antes secciones de esta misma página)
    ahora viven en su propia página, `MetricasVentas` ("Panel de ventas"),
    para no mezclar todo en un solo dashboard larguísimo.
    """

    class Meta:
        proxy = True
        verbose_name = _("Métrica")
        verbose_name_plural = _("Panel de métricas")


class MetricasVentas(Presupuesto):
    """
    Proxy de Presupuesto para tener en el admin una página propia de 'Panel de
    ventas': KPIs de ventas del período (facturación, conversión, margen,
    ranking de productos/clientes) y su estado de cobro. No crea tabla nueva:
    reusa el mismo motor de `budgets.metrics` que `Metricas`, mostrando solo
    el subconjunto de ventas/cobros (antes secciones "Ventas" y "Panel de
    ventas (cobros)" de esa página).
    """

    class Meta:
        proxy = True
        verbose_name = _("Venta")
        verbose_name_plural = _("Panel de ventas")


class PanelCostos(Presupuesto):
    """
    Proxy de Presupuesto para tener en el admin una página propia de 'Panel de
    costos': composición del costo de producción del período (material, mano
    de obra, máquina, agregados). No crea tabla nueva: reusa el mismo motor de
    `budgets.metrics` que `Metricas`/`MetricasVentas`, mostrando solo la
    sección de costos (antes parte del Panel de métricas, separada a su
    propia página para no amontonar todo en un único dashboard larguísimo).
    """

    class Meta:
        proxy = True
        verbose_name = _("Costo")
        verbose_name_plural = _("Panel de costos")


class PanelVentas(Presupuesto):
    """
    Proxy de Presupuesto para tener en el admin una página propia de 'Panel de
    ventas': todos los presupuestos ya aprobados (Aprobado en adelante), con su
    estado de venta (cobro) y método de pago editables desde el listado. No crea
    tabla nueva: comparte los mismos campos y datos que Presupuesto.
    """

    class Meta:
        proxy = True
        verbose_name = _("Venta")
        verbose_name_plural = _("Ventas")


class PresupuestoItem(models.Model):
    """
    Una línea de presupuesto: un producto ya costeado, con la cantidad de
    piezas para este cliente y el precio unitario congelado.
    """

    presupuesto = models.ForeignKey(
        Presupuesto, on_delete=models.CASCADE, related_name="items"
    )
    producto = models.ForeignKey(
        Producto,
        on_delete=models.PROTECT,
        related_name="presupuesto_items",
        limit_choices_to={"is_active": True},
    )
    quantity = models.PositiveIntegerField(_("Cantidad de piezas"), default=1)
    unit_price = models.DecimalField(
        _("Precio unitario (congelado)"),
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=_(
            "Precio por pieza guardado al armar el presupuesto. Si se deja "
            "vacío, se toma el precio actual del producto. Queda fijo aunque "
            "después cambie el costeo del producto."
        ),
    )
    from_finished_stock = models.PositiveIntegerField(
        _("Servido del stock de terminados"),
        default=0,
        help_text=_(
            "Unidades de esta línea que se sirvieron del stock de productos "
            "terminados al aprobar (no se produjeron). Se usa para devolver el "
            "stock si el pedido se cancela."
        ),
    )
    # 27/11/2026: un pedido se confirma aunque algún producto tenga el diseño pendiente. Esa línea no descuenta
    # nada ni entra a la cola hasta que Lucas marca Diseño listo; ahí se genera sola (ver provisionar_items_listos).
    produccion_generada = models.BooleanField(
        _("Producción generada"), default=False,
        help_text=_("Ya se descontó el stock/material de esta línea y se mandó a la cola."),
    )
    precio_provisorio = models.BooleanField(
        _("Precio provisorio"), default=False,
        help_text=_("El precio se tomó del producto cuando todavía estaba en diseño: se actualiza solo al precio "
                    "final cuando Lucas marca Diseño listo."),
    )

    class Meta:
        verbose_name = _("Producto del presupuesto")
        verbose_name_plural = _("Productos del presupuesto")

    def __str__(self):
        return f"{self.producto} x{self.quantity}"

    def save(self, *args, **kwargs):
        if self.unit_price is None and self.producto_id:
            self.unit_price = self.producto.unit_price
            self.precio_provisorio = not self.producto.diseno_listo
        super().save(*args, **kwargs)

    @property
    def effective_unit_price(self) -> Decimal:
        if self.unit_price is not None:
            return self.unit_price
        return self.producto.unit_price

    @property
    def line_total(self) -> Decimal:
        return (self.quantity * self.effective_unit_price).quantize(Decimal("0.01"))

    @property
    def line_cost(self) -> Decimal:
        """Costo (promedio) de producir esta línea: cantidad × costo promedio
        del producto (asume que las sobrantes de corrida también se venden)."""
        return (self.quantity * self.producto.unit_cost_avg).quantize(Decimal("0.01"))

    @property
    def line_profit(self) -> Decimal:
        """Beneficio de esta línea: lo que se cobra menos el costo promedio."""
        return (self.line_total - self.line_cost).quantize(Decimal("0.01"))


class Socio(models.Model):
    """
    Un socio del negocio, con su % de participación sobre el beneficio neto del
    período. Alimenta la "Distribución de ingresos" del Panel de métricas: cada
    socio activo se lleva `percentage`% del beneficio neto del período actual.
    Reparto simple (no acumula entre períodos ni lleva cuenta corriente de
    retiros/aportes).
    """

    name = models.CharField(_("Nombre"), max_length=100)
    percentage = models.DecimalField(
        _("Porcentaje de participación"),
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text=_("% del beneficio neto del período que le corresponde a este socio."),
    )
    is_active = models.BooleanField(
        _("Activo"),
        default=True,
        help_text=_("Los socios inactivos no aparecen en la Distribución de ingresos."),
    )
    order = models.PositiveIntegerField(_("Orden"), default=0)

    class Meta:
        verbose_name = _("Socio")
        verbose_name_plural = _("Socios")
        ordering = ["order", "name"]

    def __str__(self):
        return f"{self.name} ({self.percentage}%)"


class PedidoOnline(models.Model):
    """
    Notificación de una venta confirmada en la tienda online (3darg-backend,
    cualquier sub-marca) para que el dueño la revise y la cargue a mano como
    `Presupuesto` si corresponde poner a producir.

    A propósito NO dispara nada automático (ni Presupuesto, ni costeo, ni cola
    de impresión) — es solo el aviso con los datos necesarios para que una
    persona decida y cargue. Lo crea `PedidoOnlineCreateView` (API), llamado
    desde `orders/signals.py::_notify_presupuestos3d` en 3darg-backend cuando
    una `Order` pasa a `PAID`. El aviso "por mail" de ese mismo evento ya lo
    manda 3darg-backend (`_send_owner_notification_email`); este modelo cubre
    la parte "en el admin de presupuestos3d".
    """

    external_reference = models.CharField(
        _("Referencia externa"),
        max_length=80,
        unique=True,
        help_text=_(
            "external_reference de la Order en 3darg-backend (y de la "
            "preferencia de MercadoPago). Sirve para no duplicar el aviso si "
            "el webhook de origen reintenta."
        ),
    )
    brand_slug = models.CharField(_("Marca (slug)"), max_length=50)
    brand_name = models.CharField(_("Marca"), max_length=150, blank=True)

    customer_email = models.EmailField(_("Email del cliente"), blank=True)

    items = models.JSONField(
        _("Productos"),
        default=list,
        blank=True,
        help_text=_(
            "Snapshot de los items comprados: [{product_name, quantity, "
            "unit_price, sku, product_slug, variant_label, image_url}, ...]. "
            "Los campos `sku`/`product_slug`/`variant_label`/`image_url` son "
            "nuevos (2026-10-26) — pedidos avisados antes de ese cambio no "
            "los van a tener en items viejos, por eso siempre se leen con "
            "`.get()` y nunca se asume que están."
        ),
    )
    total_amount = models.DecimalField(_("Total"), max_digits=12, decimal_places=2)
    currency = models.CharField(_("Moneda"), max_length=10, default="ARS")

    payment_method = models.CharField(
        _("Medio de pago"),
        max_length=50,
        blank=True,
        help_text=_(
            "Texto legible (ej. \"Mercado Pago\", \"Transferencia bancaria\") "
            "tal como lo manda 3darg-backend — no es un choices propio de "
            "este sistema, solo informativo."
        ),
    )
    shipping_info = models.JSONField(
        _("Envío"),
        default=dict,
        blank=True,
        help_text=_(
            "Snapshot de envío al momento del pago: {method, modality, "
            "city, province}. A propósito NO incluye tracking — para el "
            "estado real y actualizado del envío, entrar al link de la "
            "orden (ver abajo)."
        ),
    )

    order_created_at = models.DateTimeField(
        _("Fecha de la orden"),
        null=True,
        blank=True,
        help_text=_("Cuándo se creó la Order en la tienda, no cuándo llegó este aviso."),
    )
    received_at = models.DateTimeField(_("Recibido"), auto_now_add=True)

    class Estado(models.TextChoices):
        PENDIENTE = "PENDIENTE", _("Pendiente")
        CONFIRMADO = "CONFIRMADO", _("Confirmado")
        RECHAZADO = "RECHAZADO", _("Rechazado")

    estado = models.CharField(
        _("Estado"),
        max_length=12,
        choices=Estado.choices,
        default=Estado.PENDIENTE,
        help_text=_(
            "Confirmá el pedido para avisarte a cargarlo como Presupuesto (si "
            "corresponde producirlo), o rechazalo si no se va a producir. No "
            "dispara nada automático — ver docstring de la clase."
        ),
    )
    revisado = models.BooleanField(
        _("Revisado"),
        default=False,
        help_text=_(
            "Se marca solo al Confirmar o Rechazar (ver `estado`) — no hace "
            "falta tocarlo a mano."
        ),
    )
    presupuesto = models.ForeignKey(
        Presupuesto,
        verbose_name=_("Presupuesto cargado"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="pedidos_online",
        help_text=_("Si lo cargaste como presupuesto, enlazalo acá (opcional)."),
    )

    raw_payload = models.JSONField(
        _("Payload crudo"), default=dict, blank=True,
        help_text=_("Body completo recibido de 3darg-backend, para auditoría/debug."),
    )

    class Meta:
        verbose_name = _("Pedido online")
        verbose_name_plural = _("Pedidos online")
        ordering = ["-received_at"]

    def __str__(self):
        return f"{self.brand_name or self.brand_slug} - {self.external_reference}"

    def save(self, *args, **kwargs):
        # `revisado` queda derivado de `estado` — así el admin viejo (list_filter
        # por `revisado`, usado por el dueño durante meses) sigue funcionando
        # igual sin tener que migrar datos ni tocar las vistas que ya lo leen,
        # y nunca puede quedar un pedido Confirmado/Rechazado marcado como no
        # revisado (o viceversa) por un update a mano de uno solo de los dos.
        self.revisado = self.estado != self.Estado.PENDIENTE
        super().save(*args, **kwargs)

    @property
    def reference_code(self):
        """
        Código corto para ubicar este pedido a simple vista (ej. para
        buscarlo contra lo que el cliente menciona). Reproduce EXACTO el
        mismo recorte que ya usa 3darg-backend del lado del comprador
        (`payments/services/transfer_notifications.py::reference_code()`):
        los primeros 8 caracteres de `external_reference` (siempre hex en
        minúscula, `uuid4().hex`) en mayúsculas. Es el mismo código que el
        cliente ya ve como "concepto" en el comprobante de transferencia o
        al consultar su pedido como invitado — no es un dato nuevo, es la
        misma referencia mostrada de forma más corta/legible.
        """
        return (self.external_reference or "")[:8].upper()


class HistorialPedidoProducido(PedidoOnline):
    """
    Proxy de solo lectura sobre `PedidoOnline`: lista, a modo informativo,
    los pedidos online cuyo `Presupuesto` vinculado ya llegó a
    `Presupuesto.Status.COMPLETED` (ver `budgets/admin.py::sync_status_from_jobs`
    y el flujo de `marcar_entregado` — es un estado real del negocio, se
    alcanza solo o a mano cuando el pedido ya se fabricó y entregó, no un
    criterio inventado para esta pantalla).

    No agrega ningún dato propio ni ninguna acción — es la misma fila de
    `PedidoOnline`, filtrada, para separar en el admin "lo que hay que
    decidir" (Pedido online) de "lo que ya se resolvió y se imprimió"
    (acá), sin mezclar ambas vistas en un único listado.
    """

    class Meta:
        proxy = True
        verbose_name = _("Historial venta eCommerce")
        verbose_name_plural = _("Historial ventas eCommerce")


class VentasEcommerce(PedidoOnline):
    """
    Proxy de solo lectura sobre `PedidoOnline`: dashboard de KPIs del canal
    ecommerce (facturación, cantidad de pedidos, ticket promedio, ranking de
    productos/clientes, desglose por marca), con el mismo patrón de período
    semana/mes/año que el Panel de ventas (`MetricasVentas`) — pero sobre
    pedidos CONFIRMADOS de la tienda online, no sobre `Presupuesto` aprobados.

    Separado del Panel de ventas (que mide los presupuestos a medida) porque
    son dos negocios con datos y granularidad distintos: `Presupuesto` no
    tiene ningún campo de canal/origen, y el único vínculo con un pedido
    online es el FK opcional `PedidoOnline.presupuesto` (se completa a mano,
    no es una fuente confiable para "qué facturación vino de ecommerce").
    Ver `budgets/ecommerce_metrics.py` para el motor de cálculo.

    Vive en el admin como "Panel ventas eCommerce" (`verbose_name_plural`),
    agrupado en la sección "Métricas" junto al resto de los dashboards de
    solo lectura (Panel de métricas, Panel de ventas, Panel de caja, Panel
    de costos, Panel de gastos) — no en "Ventas y presupuestos" (donde vive
    "Ventas"/`MetricasVentas`, el panel equivalente para los presupuestos a
    medida) ni en "eCommerce" (donde sí quedan "Pedido online" e "Historial
    de pedidos producidos": ambos son el flujo operativo del pedido en sí,
    mientras que este panel es un KPI de ventas, igual que "Ventas"/"Panel
    de ventas"). Ver `config/admin_dashboard.py::_SECTIONS`.
    """

    class Meta:
        proxy = True
        verbose_name = _("Venta eCommerce")
        verbose_name_plural = _("Panel ventas eCommerce")


class RegistroAgente(models.Model):
    """
    Auditoría de todo lo que Roque (agente de IA) escribe en el sistema: qué operación, sobre qué presupuesto,
    quién la aprobó en Telegram y qué resultó. La `clave` hace idempotente cada operación: si el mismo pedido
    llega dos veces (dos toques en el botón, un reintento), no se repite y se devuelve el mismo resultado.
    """

    creado = models.DateTimeField(_("Fecha"), auto_now_add=True)
    operacion = models.CharField(_("Operación"), max_length=20)  # crear | aprobar | cancelar
    clave = models.CharField(_("Clave de idempotencia"), max_length=80, unique=True)
    presupuesto = models.ForeignKey(
        Presupuesto, null=True, blank=True, on_delete=models.SET_NULL, related_name="registros_agente"
    )
    aprobo = models.CharField(_("Aprobó"), max_length=120)
    pedido = models.JSONField(_("Pedido recibido"), default=dict)
    resultado = models.JSONField(_("Resultado"), default=dict)

    class Meta:
        verbose_name = _("Registro de Roque")
        verbose_name_plural = _("Registros de Roque")
        ordering = ["-creado"]

    def __str__(self):
        return f"{self.creado:%d/%m %H:%M} {self.operacion} #{self.presupuesto_id} ({self.aprobo})"



@receiver(post_save, sender=ProductoPieza)
def _ficha_cargada_libera_pedidos(sender, instance, created, **kwargs):
    """Se cargó (o cambió) una pieza en la ficha de un producto: los pedidos confirmados que esperaban esa ficha
    entran a la cola. Va al final de la transacción (en el admin, después de guardar todas las piezas juntas)."""
    if kwargs.get("raw"):
        return
    producto_id = instance.producto_id

    def _liberar():
        prod = Producto.objects.filter(pk=producto_id).first()
        if prod and prod.producto_piezas.exists():
            prod.liberar_pedidos_esperando()

    transaction.on_commit(_liberar)

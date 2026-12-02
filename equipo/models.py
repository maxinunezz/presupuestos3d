"""
Módulo «Equipo»: lo que hasta el 02/12/2026 vivía en Notion (3DARG · HQ).

Reglas comunes (ver `1 Documentos/IT/PLAN_MODULO_NOTION_P3D.md` en el monorepo 3darg):
- Las opciones fijas (estados, categorías, prioridades) son listas del código: no se rompen desde la pantalla.
- Nada se borra de verdad desde la pantalla ni desde Roque: va a la papelera (`borrado_en`), y así sigue andando
  el «Deshacer» de Roque. `objects` no muestra lo que está en la papelera; `todos` sí.
- Cada alta, cambio o borrado queda en `Actividad` (quién, qué campo, antes y después). Reemplaza al «vigía» de
  Notion: Roque pregunta «¿qué cambió desde las 10:31?» en vez de comparar fotos.
- `notion_id` guarda de qué página de Notion vino cada fila: la copia de datos se puede repetir sin duplicar.
"""

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.db.models import Max
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


# ---------------------------------------------------------------- opciones compartidas

class Prioridad(models.TextChoices):
    ALTA = "Alta", "Alta"
    MEDIA = "Media", "Media"
    BAJA = "Baja", "Baja"


# ---------------------------------------------------------------- base

class _Vivos(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(borrado_en__isnull=True)


class EquipoBase(models.Model):
    notion_id = models.CharField(_("Id en Notion"), max_length=64, unique=True, null=True, blank=True,
                                 editable=False, help_text=_("De qué página de Notion vino (copia del 12/2026)."))
    creado = models.DateTimeField(_("Creado"), default=timezone.now, editable=False)
    editado = models.DateTimeField(_("Editado"), auto_now=True)
    creado_por = models.CharField(_("Creado por"), max_length=60, blank=True, editable=False)
    editado_por = models.CharField(_("Editado por"), max_length=60, blank=True, editable=False)
    borrado_en = models.DateTimeField(_("En la papelera desde"), null=True, blank=True, editable=False)

    todos = models.Manager()  # el primero es el de por defecto: el admin ve también la papelera
    objects = _Vivos()

    class Meta:
        abstract = True

    # Quien hace el cambio (lo setean el admin, la API o la copia de datos antes de guardar).
    _autor = ""

    def a_papelera(self, autor=""):
        self._autor = autor or self._autor
        self.borrado_en = timezone.now()
        self.save()

    def restaurar(self, autor=""):
        self._autor = autor or self._autor
        self.borrado_en = None
        self.save()


class Marca(models.Model):
    """Marcas del grupo (y presupuestos3d / personas, como las usaba Notion). Se agregan desde el admin."""

    slug = models.SlugField(_("Código"), max_length=40, unique=True)
    nombre = models.CharField(_("Nombre"), max_length=80)
    activa = models.BooleanField(_("Activa"), default=True)
    orden = models.PositiveSmallIntegerField(_("Orden"), default=0)

    class Meta:
        verbose_name = _("Marca")
        verbose_name_plural = _("Marcas")
        ordering = ["orden", "nombre"]

    def __str__(self):
        return self.nombre


class Persona(models.Model):
    """Quien puede ser responsable de algo. El nombre es el mismo que usa Roque (Lucas, Maxi, Dana, Miguel).
    `usuario` se completa cuando la persona tiene login en presupuestos3d."""

    nombre = models.CharField(_("Nombre"), max_length=40, unique=True)
    usuario = models.OneToOneField(settings.AUTH_USER_MODEL, verbose_name=_("Usuario"), null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="persona_equipo")
    activa = models.BooleanField(_("Activa"), default=True)

    class Meta:
        verbose_name = _("Persona")
        verbose_name_plural = _("Personas")
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


def _fk_marca(nombre=_("Marca")):
    return models.ForeignKey(Marca, verbose_name=nombre, null=True, blank=True, on_delete=models.PROTECT,
                             related_name="+")


def _fk_persona(nombre, related="+"):
    return models.ForeignKey(Persona, verbose_name=nombre, null=True, blank=True, on_delete=models.PROTECT,
                             related_name=related)


# ---------------------------------------------------------------- Tareas

class Proyecto(EquipoBase):
    class Etapa(models.TextChoices):
        MERCADO = "Mercado", "Mercado"
        COSTOS = "Costos", "Costos"
        DISENO = "Diseño", "Diseño"
        PRODUCCION = "Producción", "Producción"
        PACKAGING = "Packaging", "Packaging"
        LANZAMIENTO = "Lanzamiento", "Lanzamiento"
        VENDIENDO = "Vendiendo", "Vendiendo"
        PAUSADO = "Pausado", "Pausado"

    numero = models.PositiveIntegerField(_("N°"), unique=True, null=True, blank=True)
    titulo = models.CharField(_("Proyecto"), max_length=250)
    etapa = models.CharField(_("Etapa"), max_length=20, choices=Etapa.choices, default=Etapa.MERCADO)
    marca = _fk_marca()
    responsable = _fk_persona(_("Responsable"))
    prioridad = models.CharField(_("Prioridad"), max_length=10, choices=Prioridad.choices, blank=True)
    objetivo = models.TextField(_("Objetivo"), blank=True, help_text=_("Qué tiene que pasar para considerarlo exitoso"))
    fecha_objetivo = models.DateField(_("Fecha objetivo"), null=True, blank=True)
    costo_unitario = models.DecimalField(_("Costo unitario"), max_digits=14, decimal_places=2, null=True, blank=True)
    precio_venta = models.DecimalField(_("Precio de venta"), max_digits=14, decimal_places=2, null=True, blank=True)
    idea_origen = models.ForeignKey("Idea", verbose_name=_("Idea origen"), null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name="proyectos")
    cuerpo = models.TextField(_("Contenido"), blank=True, help_text=_("Texto en Markdown."))

    class Meta:
        verbose_name = _("Proyecto")
        verbose_name_plural = _("Proyectos")
        ordering = ["-creado"]

    def __str__(self):
        return self.titulo

    @property
    def margen_pct(self):
        if self.precio_venta and self.costo_unitario is not None and self.precio_venta > 0:
            return round((self.precio_venta - self.costo_unitario) / self.precio_venta * 100, 1)
        return None

    def save(self, *args, **kwargs):
        if self.numero is None:
            self.numero = (Proyecto.todos.aggregate(m=Max("numero"))["m"] or 0) + 1
        super().save(*args, **kwargs)


class Tarea(EquipoBase):
    class Estado(models.TextChoices):
        POR_HACER = "Por hacer", "Por hacer"
        EN_CURSO = "En curso", "En curso"
        HECHA = "Hecha", "Hecha"
        CANCELADA = "Cancelada", "Cancelada"

    CERRADAS = (Estado.HECHA, Estado.CANCELADA)

    class Categoria(models.TextChoices):  # cada una es un tema del grupo de Telegram
        DISENO = "Diseño", "Diseño"
        PEDIDOS_A_CONFIRMAR = "Pedidos a confirmar", "Pedidos a confirmar"
        PRODUCCION = "Producción", "Producción"
        PEDIDOS_LISTOS = "Pedidos listos", "Pedidos listos"
        ADMINISTRACION = "Administración", "Administración"
        VENTAS = "Ventas", "Ventas"
        IDEAS = "Ideas", "Ideas"
        GENERAL = "General", "General"
        IT = "IT", "IT"
        MARKETING = "Marketing", "Marketing"
        MANTENIMIENTO = "Mantenimiento", "Mantenimiento"

    class Tipo(models.TextChoices):
        CEO = "CEO / Estrategia", "CEO / Estrategia"
        VENTA = "Venta", "Venta"
        DISENO = "Diseño", "Diseño"
        PRODUCCION = "Producción", "Producción"
        POST = "Post-impresión", "Post-impresión"
        PACKAGING = "Packaging", "Packaging"
        ADMINISTRACION = "Administración", "Administración"
        IT = "IT", "IT"

    class Origen(models.TextChoices):
        AUDIO = "Audio", "Audio"
        SLACK = "Slack", "Slack"
        CLAUDE = "Claude", "Claude"
        MANUAL = "Manual", "Manual"
        TELEGRAM = "Telegram", "Telegram"

    numero = models.PositiveIntegerField(_("N°"), unique=True, null=True, blank=True,
                                         help_text=_("El #ID que usa Roque. Sigue la numeración de Notion."))
    titulo = models.CharField(_("Tarea"), max_length=500)
    estado = models.CharField(_("Estado"), max_length=20, choices=Estado.choices, default=Estado.POR_HACER)
    categoria = models.CharField(_("Categoría"), max_length=30, choices=Categoria.choices, blank=True)
    responsable = _fk_persona(_("Responsable"), related="tareas")
    tipo = models.CharField(_("Tipo"), max_length=30, choices=Tipo.choices, blank=True)
    prioridad = models.CharField(_("Prioridad"), max_length=10, choices=Prioridad.choices, blank=True)
    fecha = models.DateField(_("Fecha"), null=True, blank=True)
    hora = models.TimeField(_("Hora"), null=True, blank=True)
    horas_estimadas = models.DecimalField(_("Horas estimadas"), max_digits=7, decimal_places=2, null=True, blank=True)
    horas_reales = models.DecimalField(_("Horas reales"), max_digits=7, decimal_places=2, null=True, blank=True)
    notas = models.TextField(_("Notas"), blank=True)
    origen = models.CharField(_("Origen"), max_length=20, choices=Origen.choices, blank=True)
    presupuesto = models.ForeignKey("budgets.Presupuesto", verbose_name=_("Pedido (presupuesto)"), null=True,
                                    blank=True, on_delete=models.SET_NULL, related_name="tareas_equipo")
    brief = models.ForeignKey("BriefPedido", verbose_name=_("Pedido (brief)"), null=True, blank=True,
                              on_delete=models.SET_NULL, related_name="tareas")
    proyecto = models.ForeignKey(Proyecto, verbose_name=_("Proyecto"), null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="tareas")
    clave_auto = models.CharField(_("Tarea automática"), max_length=60, blank=True,
                                  help_text=_("Si la creó sola la etapa del pedido (diseno:12, imprimir, entregar…)."))
    terminada_en = models.DateTimeField(_("Terminada el"), null=True, blank=True)

    class Meta:
        verbose_name = _("Tarea")
        verbose_name_plural = _("Tareas")
        ordering = ["estado", "fecha", "-numero"]
        indexes = [models.Index(fields=["estado", "responsable"]), models.Index(fields=["fecha"]),
                   models.Index(fields=["editado"])]

    def __str__(self):
        return f"#{self.numero} {self.titulo}" if self.numero else self.titulo

    @property
    def abierta(self):
        return self.estado not in self.CERRADAS

    def save(self, *args, **kwargs):
        if self.numero is None:
            self.numero = (Tarea.todos.aggregate(m=Max("numero"))["m"] or 0) + 1
        if self.brief_id and not self.presupuesto_id:
            self.presupuesto_id = BriefPedido.todos.filter(pk=self.brief_id).values_list("presupuesto_id", flat=True).first()
        if self.estado in self.CERRADAS and not self.terminada_en:
            self.terminada_en = timezone.now()
        elif self.estado not in self.CERRADAS:
            self.terminada_en = None
        super().save(*args, **kwargs)


# ---------------------------------------------------------------- Pedidos (lo que no está en el presupuesto)

class Lead(EquipoBase):
    class Estado(models.TextChoices):
        NUEVO = "Nuevo", "Nuevo"
        CONTACTADO = "Contactado", "Contactado"
        COTIZACION = "Cotización informal", "Cotización informal"
        ESPERANDO = "Esperando respuesta", "Esperando respuesta"
        CONVERTIDO = "Convertido a Presupuesto", "Convertido a Presupuesto"
        PERDIDO = "Perdido", "Perdido"
        DESCARTADO = "Descartado", "Descartado"

    class Tipo(models.TextChoices):
        PRODUCTO = "Producto", "Producto"
        SERVICIO = "Servicio técnico", "Servicio técnico"
        DISENO = "Diseño a medida", "Diseño a medida"

    class Rubro(models.TextChoices):
        REPOSTERO = "Repostero", "Repostero"
        COMERCIO = "Comercio", "Comercio"
        EVENTOS = "Eventos", "Eventos"
        B2B = "Empresa B2B", "Empresa B2B"

    class Origen(models.TextChoices):
        WHATSAPP = "WhatsApp", "WhatsApp"
        WEB = "Web", "Web"
        INSTAGRAM = "Instagram", "Instagram"
        REFERIDO = "Referido", "Referido"
        FRIO = "Prospección en frío", "Prospección en frío"

    class Temperatura(models.TextChoices):
        FRIO = "Frío", "Frío"
        TIBIO = "Tibio", "Tibio"
        CALIENTE = "Caliente", "Caliente"

    class MotivoPerdida(models.TextChoices):
        PRECIO = "Precio", "Precio"
        TIEMPOS = "Tiempos de entrega", "Tiempos de entrega"
        COMPETENCIA = "Competencia", "Competencia"
        CANCELADO = "Proyecto cancelado", "Proyecto cancelado"

    nombre = models.CharField(_("Cliente"), max_length=200)
    contacto = models.CharField(_("Contacto"), max_length=300, blank=True)
    estado = models.CharField(_("Estado"), max_length=30, choices=Estado.choices, default=Estado.NUEVO)
    marca = _fk_marca()
    tipo = models.CharField(_("Tipo"), max_length=30, choices=Tipo.choices, blank=True)
    rubro = models.CharField(_("Rubro / Sector"), max_length=30, choices=Rubro.choices, blank=True)
    categoria_producto = models.CharField(_("Categoría de producto"), max_length=40, blank=True)
    origen = models.CharField(_("Origen del lead"), max_length=30, choices=Origen.choices, blank=True)
    temperatura = models.CharField(_("Temperatura"), max_length=10, choices=Temperatura.choices, blank=True)
    monto_aproximado = models.DecimalField(_("Monto aproximado"), max_digits=14, decimal_places=2, null=True,
                                           blank=True)
    fecha = models.DateField(_("Fecha"), null=True, blank=True)
    fecha_seguimiento = models.DateField(_("Fecha de seguimiento"), null=True, blank=True)
    proxima_accion = models.CharField(_("Próxima acción"), max_length=300, blank=True)
    motivo_perdida = models.CharField(_("Motivo de pérdida"), max_length=30, choices=MotivoPerdida.choices,
                                      blank=True)
    notas = models.TextField(_("Notas"), blank=True)
    cliente = models.ForeignKey("budgets.Cliente", verbose_name=_("Cliente en presupuestos3d"), null=True,
                                blank=True, on_delete=models.SET_NULL, related_name="leads_equipo")

    class Meta:
        verbose_name = _("Lead / consulta pre-venta")
        verbose_name_plural = _("Leads / consultas pre-venta")
        ordering = ["-creado"]

    def __str__(self):
        return self.nombre


class BriefPedido(EquipoBase):
    """El pedido tal como lo cuenta el cliente (lo que antes estaba en la base Pedidos de Notion y no está en el
    presupuesto). Los pedidos viejos de Notion sin presupuesto quedan acá con su estado de entonces."""

    class Material(models.TextChoices):
        PLA = "PLA", "PLA"
        PETG = "PETG", "PETG"
        TPU = "TPU", "TPU"
        RESINA = "Resina", "Resina"
        A_DEFINIR = "A definir", "A definir"

    class Packaging(models.TextChoices):
        ESTANDAR = "Estándar", "Estándar"
        PERSONALIZADO = "Personalizado", "Personalizado"
        SIN = "Sin packaging", "Sin packaging"

    class Categoria(models.TextChoices):
        CORTANTES = "Cortantes/Moldes", "Cortantes/Moldes"
        EMPAQUES = "Empaques/Blisters", "Empaques/Blisters"
        PIEZAS = "Piezas personalizadas", "Piezas personalizadas"
        CATALOGO = "Producto de catálogo", "Producto de catálogo"
        OTRO = "Otro", "Otro"

    numero = models.PositiveIntegerField(_("N° (Notion)"), null=True, blank=True)
    titulo = models.CharField(_("Pedido"), max_length=300)
    presupuesto = models.OneToOneField("budgets.Presupuesto", verbose_name=_("Presupuesto"), null=True, blank=True,
                                       on_delete=models.SET_NULL, related_name="brief")
    lead = models.ForeignKey(Lead, verbose_name=_("Cliente / lead"), null=True, blank=True,
                             on_delete=models.SET_NULL, related_name="pedidos")
    estado_notion = models.CharField(_("Estado en Notion"), max_length=30, blank=True,
                                     help_text=_("Solo para pedidos viejos sin presupuesto: el estado manda el presupuesto."))
    etapa_venta_notion = models.CharField(_("Etapa de venta en Notion"), max_length=30, blank=True)
    contacto = models.CharField(_("Contacto"), max_length=300, blank=True)
    marca = _fk_marca()
    categoria = models.CharField(_("Categoría"), max_length=30, choices=Categoria.choices, blank=True)
    que_quiere = models.TextField(_("Qué quiere"), blank=True)
    cantidad = models.DecimalField(_("Cantidad"), max_digits=10, decimal_places=2, null=True, blank=True)
    medidas = models.CharField(_("Medidas"), max_length=300, blank=True)
    material = models.CharField(_("Material"), max_length=20, choices=Material.choices, blank=True)
    colores = models.CharField(_("Colores"), max_length=300, blank=True)
    terminacion = models.JSONField(_("Terminación"), default=list, blank=True,
                                   help_text=_("Lijado, Pintado, Barnizado, Ensamblado, Sin terminación"))
    packaging = models.CharField(_("Packaging"), max_length=20, choices=Packaging.choices, blank=True)
    link_diseno = models.URLField(_("Link de diseño (Canva/Figma)"), max_length=500, blank=True)
    falta_definir = models.TextField(_("Falta definir"), blank=True)
    fecha_entrega = models.DateField(_("Fecha de entrega"), null=True, blank=True)
    fecha_comprometida = models.DateField(_("Fecha comprometida"), null=True, blank=True)
    fecha_probable = models.DateField(_("Fecha probable"), null=True, blank=True)
    precio = models.DecimalField(_("Precio"), max_digits=14, decimal_places=2, null=True, blank=True)
    precio_general = models.DecimalField(_("Precio general"), max_digits=14, decimal_places=2, null=True, blank=True)
    sena = models.DecimalField(_("Seña"), max_digits=14, decimal_places=2, null=True, blank=True)
    origen = models.CharField(_("Origen"), max_length=20, blank=True)
    vendedor = _fk_persona(_("Vendedor"))
    disena = _fk_persona(_("Diseña"))
    imprime = _fk_persona(_("Imprime"))
    cuerpo = models.TextField(_("Detalle"), blank=True, help_text=_("Referencias, mensajes originales (Markdown)."))

    class Meta:
        verbose_name = _("Pedido (brief)")
        verbose_name_plural = _("Pedidos (brief)")
        ordering = ["-creado"]

    def __str__(self):
        return self.titulo

    def save(self, *args, **kwargs):
        if self.numero is None:
            self.numero = (BriefPedido.todos.aggregate(m=Max("numero"))["m"] or 0) + 1
        super().save(*args, **kwargs)


# ---------------------------------------------------------------- Ideas

class Idea(EquipoBase):
    class Estado(models.TextChoices):
        NUEVA = "Nueva", "Nueva"
        EVALUANDO = "Evaluando", "Evaluando"
        APROBADA = "Aprobada", "Aprobada"
        DESCARTADA = "Descartada", "Descartada"

    class Tipo(models.TextChoices):
        PRODUCTO = "Producto", "Producto"
        CONTENIDO = "Contenido", "Contenido"
        NEGOCIO = "Negocio", "Negocio"
        DISENO = "Diseño", "Diseño"

    class Origen(models.TextChoices):
        AUDIO = "Audio", "Audio"
        SLACK = "Slack", "Slack"
        CLIENTE = "Cliente", "Cliente"
        CHARLA = "Charla", "Charla"
        MANUAL = "Manual", "Manual"
        TELEGRAM = "Telegram", "Telegram"

    titulo = models.CharField(_("Idea"), max_length=300)
    estado = models.CharField(_("Estado"), max_length=15, choices=Estado.choices, default=Estado.NUEVA)
    tipo = models.CharField(_("Tipo"), max_length=15, choices=Tipo.choices, blank=True)
    marca = _fk_marca()
    prioridad = models.CharField(_("Prioridad"), max_length=10, choices=Prioridad.choices, blank=True)
    impacto = models.PositiveSmallIntegerField(_("Impacto (1-5)"), null=True, blank=True,
                                               help_text=_("Cuánto puede vender o ahorrar"))
    esfuerzo = models.PositiveSmallIntegerField(_("Esfuerzo (1-5)"), null=True, blank=True,
                                                help_text=_("Cuánto trabajo lleva"))
    propuesta_por = _fk_persona(_("Propuesta por"))
    origen = models.CharField(_("Origen"), max_length=15, choices=Origen.choices, blank=True)
    notas = models.TextField(_("Notas"), blank=True)
    cuerpo = models.TextField(_("Contenido"), blank=True, help_text=_("Resumen, objetivo, plan por etapas (Markdown)."))

    class Meta:
        verbose_name = _("Idea")
        verbose_name_plural = _("Ideas")
        ordering = ["-creado"]

    def __str__(self):
        return self.titulo

    @property
    def puntaje(self):
        if self.impacto and self.esfuerzo:
            return round(self.impacto / self.esfuerzo, 2)
        return None


# ---------------------------------------------------------------- Proveedores, marcas, catálogo

class Proveedor(EquipoBase):
    class Categoria(models.TextChoices):
        FILAMENTOS = "Filamentos", "Filamentos"
        RESINAS = "Resinas", "Resinas"
        INSUMOS = "Insumos", "Insumos"
        HARDWARE = "Hardware", "Hardware"
        SERVICIOS = "Servicios", "Servicios"
        PACKAGING = "Packaging", "Packaging"

    nombre = models.CharField(_("Proveedor"), max_length=150, unique=True)
    categoria = models.CharField(_("Categoría"), max_length=15, choices=Categoria.choices, blank=True)
    contacto = models.CharField(_("Contacto"), max_length=300, blank=True)
    link = models.URLField(_("Link"), max_length=500, blank=True)
    marca = _fk_marca(_("Marca relacionada"))
    notas = models.TextField(_("Notas"), blank=True)

    class Meta:
        verbose_name = _("Proveedor")
        verbose_name_plural = _("Proveedores")
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class ProveedorMaterial(EquipoBase):
    """Un material que vende un proveedor, con el último precio conocido. Los precios nuevos se calculan desde las
    compras confirmadas de presupuestos3d (`precio_desde_compras`)."""

    proveedor = models.ForeignKey(Proveedor, verbose_name=_("Proveedor"), on_delete=models.CASCADE,
                                  related_name="materiales")
    material = models.CharField(_("Producto / material"), max_length=200)
    categoria = models.CharField(_("Categoría"), max_length=15, choices=Proveedor.Categoria.choices, blank=True)
    precio_unitario = models.DecimalField(_("Precio unitario"), max_digits=14, decimal_places=2, null=True,
                                          blank=True)
    notas = models.TextField(_("Notas"), blank=True)

    class Meta:
        verbose_name = _("Material de proveedor")
        verbose_name_plural = _("Materiales de proveedores")
        ordering = ["proveedor__nombre", "material"]
        constraints = [models.UniqueConstraint(fields=["proveedor", "material"], name="equipo_prov_material_unico")]

    def __str__(self):
        return f"{self.proveedor} · {self.material}"


class FichaMarca(EquipoBase):
    class TipoNegocio(models.TextChoices):
        ECOMMERCE = "Ecommerce", "Ecommerce"
        SERVICIOS = "Servicios", "Servicios"
        HIBRIDO = "Híbrido", "Híbrido"

    nombre = models.CharField(_("Marca"), max_length=100)
    marca = models.OneToOneField(Marca, verbose_name=_("Marca (código)"), null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="ficha")
    tipo_negocio = models.CharField(_("Tipo de negocio"), max_length=15, choices=TipoNegocio.choices, blank=True)
    cliente_ideal = models.TextField(_("Cliente ideal"), blank=True)
    propuesta_valor = models.TextField(_("Propuesta de valor"), blank=True)
    tono_voz = models.TextField(_("Tono de voz"), blank=True)
    estetica = models.TextField(_("Estética / paleta"), blank=True)
    redes = models.URLField(_("Redes"), max_length=500, blank=True)
    cuerpo = models.TextField(_("Contenido"), blank=True)

    class Meta:
        verbose_name = _("Ficha de marca")
        verbose_name_plural = _("Fichas de marca")
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class FichaVidriera(EquipoBase):
    """El «Catálogo de productos» de Notion: vidriera comercial por marca. El costo y el stock reales están en
    `budgets.Producto`; acá solo se engancha si corresponde."""

    class Estado(models.TextChoices):
        IDEA = "Idea", "Idea"
        DISENANDO = "Diseñando", "Diseñando"
        EN_VENTA = "En venta", "En venta"
        PAUSADO = "Pausado", "Pausado"

    nombre = models.CharField(_("Producto"), max_length=200)
    marca = _fk_marca()
    categoria = models.CharField(_("Categoría"), max_length=60, blank=True)
    estado = models.CharField(_("Estado"), max_length=15, choices=Estado.choices, default=Estado.IDEA)
    precio = models.DecimalField(_("Precio"), max_digits=14, decimal_places=2, null=True, blank=True)
    costo = models.DecimalField(_("Costo"), max_digits=14, decimal_places=2, null=True, blank=True)
    stock = models.DecimalField(_("Stock"), max_digits=10, decimal_places=2, null=True, blank=True)
    link_web = models.URLField(_("Link web"), max_length=500, blank=True)
    members_only = models.BooleanField(_("Members only"), default=False)
    notas = models.TextField(_("Notas"), blank=True)
    producto = models.ForeignKey("budgets.Producto", verbose_name=_("Producto en presupuestos3d"), null=True,
                                 blank=True, on_delete=models.SET_NULL, related_name="fichas_vidriera")

    class Meta:
        verbose_name = _("Producto de vidriera")
        verbose_name_plural = _("Catálogo (vidriera)")
        ordering = ["marca__orden", "nombre"]

    def __str__(self):
        return self.nombre


# ---------------------------------------------------------------- Contenido, backlog

class Publicacion(EquipoBase):
    class Canal(models.TextChoices):
        TIKTOK = "TikTok", "TikTok"
        INSTAGRAM = "Instagram", "Instagram"
        TELEGRAM = "Telegram", "Telegram"
        FACEBOOK = "Facebook", "Facebook"
        YOUTUBE = "YouTube", "YouTube"

    class Estado(models.TextChoices):
        IDEA = "Idea", "Idea"
        GUIONADO = "Guionado", "Guionado"
        GRABADO = "Grabado", "Grabado"
        EDITADO = "Editado", "Editado"
        PUBLICADO = "Publicado", "Publicado"

    titulo = models.CharField(_("Post"), max_length=300)
    fecha = models.DateField(_("Fecha"), null=True, blank=True)
    canal = models.CharField(_("Canal"), max_length=15, choices=Canal.choices, blank=True)
    estado = models.CharField(_("Estado"), max_length=15, choices=Estado.choices, default=Estado.IDEA)
    marca = _fk_marca()
    link = models.URLField(_("Link"), max_length=500, blank=True)
    notas = models.TextField(_("Notas"), blank=True)
    producto = models.ForeignKey(FichaVidriera, verbose_name=_("Producto relacionado"), null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="publicaciones")
    cuerpo = models.TextField(_("Guion / contenido"), blank=True)

    class Meta:
        verbose_name = _("Publicación")
        verbose_name_plural = _("Calendario de contenido")
        ordering = ["fecha", "titulo"]

    def __str__(self):
        return self.titulo


class ItemBacklog(EquipoBase):
    class Estado(models.TextChoices):
        IDEA = "Idea", "Idea"
        PENDIENTE = "Pendiente", "Pendiente"
        EN_PROGRESO = "En progreso", "En progreso"
        EN_STAGING = "En staging", "En staging"
        HECHO = "Hecho", "Hecho"

    class Tipo(models.TextChoices):
        DEV = "Dev", "Dev"
        MARKETING = "Marketing", "Marketing"
        OPS = "Ops", "Ops"
        DISENO = "Diseño", "Diseño"

    titulo = models.CharField(_("Tarea"), max_length=300)
    estado = models.CharField(_("Estado"), max_length=15, choices=Estado.choices, default=Estado.PENDIENTE)
    tipo = models.CharField(_("Tipo"), max_length=15, choices=Tipo.choices, blank=True)
    marca = _fk_marca()
    prioridad = models.CharField(_("Prioridad"), max_length=10, choices=Prioridad.choices, blank=True)
    notas = models.TextField(_("Notas"), blank=True)
    cuerpo = models.TextField(_("Contenido"), blank=True)

    class Meta:
        verbose_name = _("Ítem del backlog")
        verbose_name_plural = _("Backlog web / negocio")
        ordering = ["estado", "-creado"]

    def __str__(self):
        return self.titulo


# ---------------------------------------------------------------- Revisión semanal, bitácora

class RevisionSemanal(EquipoBase):
    titulo = models.CharField(_("Semana"), max_length=100)
    desde = models.DateField(_("Desde (lunes)"), db_index=True)
    hasta = models.DateField(_("Hasta"))
    ventas = models.DecimalField(_("Ventas de la semana"), max_digits=14, decimal_places=2, null=True, blank=True)
    pedidos_entregados = models.PositiveIntegerField(_("Pedidos entregados"), null=True, blank=True)
    horas_produccion = models.DecimalField(_("Horas producción"), max_digits=7, decimal_places=1, null=True,
                                           blank=True)
    horas_ceo = models.DecimalField(_("Horas CEO/ventas"), max_digits=7, decimal_places=1, null=True, blank=True)
    bloqueos = models.TextField(_("Bloqueos"), blank=True)
    foco = models.TextField(_("Foco próxima semana"), blank=True)
    decisiones = models.TextField(_("Decisiones"), blank=True, help_text=_("Las completa Lucas en la reunión del lunes."))
    informe = models.TextField(_("Informe ejecutivo"), blank=True)

    class Meta:
        verbose_name = _("Revisión semanal")
        verbose_name_plural = _("Revisiones semanales")
        ordering = ["-desde"]

    def __str__(self):
        return self.titulo

    @property
    def pct_ceo(self):
        total = (self.horas_ceo or 0) + (self.horas_produccion or 0)
        return round((self.horas_ceo or 0) / total * 100) if total else None


class Bitacora(EquipoBase):
    fecha = models.DateField(_("Fecha"))
    titulo = models.CharField(_("Día"), max_length=100)
    resumen = models.TextField(_("Resumen"), blank=True)
    decisiones = models.TextField(_("Decisiones"), blank=True)
    pendientes = models.TextField(_("Pendientes"), blank=True)
    alertas = models.TextField(_("Alertas"), blank=True)
    mensajes = models.PositiveIntegerField(_("Mensajes"), null=True, blank=True)
    cuerpo = models.TextField(_("Contenido"), blank=True)

    class Meta:
        verbose_name = _("Bitácora del grupo")
        verbose_name_plural = _("Bitácora del grupo")
        ordering = ["-fecha"]

    def __str__(self):
        return self.titulo


# ---------------------------------------------------------------- Páginas (Manual de Roque) y archivos

class Pagina(EquipoBase):
    slug = models.SlugField(_("Código"), max_length=80, unique=True, help_text=_("El Manual de Roque es «manual-roque»."))
    titulo = models.CharField(_("Título"), max_length=200)
    contenido = models.TextField(_("Contenido"), blank=True, help_text=_("Markdown."))

    class Meta:
        verbose_name = _("Página")
        verbose_name_plural = _("Páginas")
        ordering = ["titulo"]

    def __str__(self):
        return self.titulo


class VersionPagina(models.Model):
    pagina = models.ForeignKey(Pagina, on_delete=models.CASCADE, related_name="versiones")
    contenido = models.TextField()
    autor = models.CharField(max_length=60, blank=True)
    creada = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = _("Versión de página")
        verbose_name_plural = _("Versiones de páginas")
        ordering = ["-creada"]


class Archivo(models.Model):
    """Fotos de referencia, archivos de diseño y fotos de vidriera. Dónde se guardan los archivos nuevos está
    pendiente de decisión (Cloudinary o volumen); mientras tanto se guarda el link (`url`) y el nombre."""

    contenido_tipo = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    objeto_id = models.PositiveBigIntegerField()
    objeto = GenericForeignKey("contenido_tipo", "objeto_id")
    campo = models.CharField(_("Campo"), max_length=40, blank=True, help_text=_("fotos_referencia, archivos_diseno…"))
    nombre = models.CharField(_("Nombre"), max_length=255)
    url = models.URLField(_("Link"), max_length=2000, blank=True)
    notion_url_vence = models.BooleanField(default=False, editable=False,
                                           help_text=_("El link es de Notion y vence: hay que bajar el archivo."))
    creado = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = _("Archivo")
        verbose_name_plural = _("Archivos")
        indexes = [models.Index(fields=["contenido_tipo", "objeto_id"])]

    def __str__(self):
        return self.nombre


# ---------------------------------------------------------------- Registro de cambios

class Actividad(models.Model):
    class Accion(models.TextChoices):
        ALTA = "alta", "Alta"
        CAMBIO = "cambio", "Cambio"
        PAPELERA = "papelera", "A la papelera"
        RESTAURADO = "restaurado", "Restaurado"
        BORRADO = "borrado", "Borrado definitivo"

    cuando = models.DateTimeField(_("Cuándo"), default=timezone.now, db_index=True)
    modelo = models.CharField(_("Qué"), max_length=40)
    objeto_id = models.PositiveBigIntegerField(_("Id"))
    titulo = models.CharField(_("Título"), max_length=300, blank=True)
    accion = models.CharField(_("Acción"), max_length=12, choices=Accion.choices)
    autor = models.CharField(_("Quién"), max_length=60, blank=True)
    cambios = models.JSONField(_("Cambios"), default=dict, blank=True, help_text=_("{campo: [antes, después]}"))

    class Meta:
        verbose_name = _("Actividad")
        verbose_name_plural = _("Actividad")
        ordering = ["-cuando", "-id"]
        indexes = [models.Index(fields=["modelo", "objeto_id"])]

    def __str__(self):
        return f"{self.cuando:%d/%m %H:%M} {self.autor or '?'} {self.accion} {self.modelo} {self.titulo}"

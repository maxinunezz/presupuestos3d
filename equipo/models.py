"""
Kanban de producción (03/12/2026). Ver `1 Documentos/IT/PLAN_KANBAN_EQUIPO_P3D.md` en el monorepo 3darg.

- `Tarjeta`: una por pedido (tipo PEDIDO) o una tarea suelta del tablero «Taller y varios» (tipo TALLER).
  El número (T-0236) lo pone el sistema y no se puede cambiar ni reutilizar.
  En las de pedido, la ETAPA NO SE GUARDA A MANO: se calcula del pedido real (ver equipo/etapas.py).
  `etapa_vista` es solo la última etapa registrada, para dejar historial y avisar cuando cambia.
- `Comentario`, `Adjunto` y `Evento` (historial) cuelgan de la tarjeta. Nada se borra: los adjuntos van a la papelera.
- `Persona`: el nombre que usa Roque (Lucas, Maxi, Dana, Miguel), unido a su usuario y a su Telegram.
- `Pagina`: el Manual de Roque (con historial de versiones).
"""

from django.conf import settings
from django.db import models
from django.db.models import Max
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

NUMERO_INICIAL = 236  # las tareas de Notion llegaron hasta la #235: no se repiten números


class Persona(models.Model):
    nombre = models.CharField(_("Nombre"), max_length=40, unique=True)
    usuario = models.OneToOneField(settings.AUTH_USER_MODEL, verbose_name=_("Usuario"), null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="persona")
    telegram_id = models.BigIntegerField(_("Id de Telegram"), null=True, blank=True, unique=True,
                                         help_text=_("Para Roque IA: une el chat de la web con el de Telegram."))
    color = models.CharField(_("Color"), max_length=20, blank=True, help_text=_("lucas, maxi, dana, miguel…"))
    activa = models.BooleanField(_("Activa"), default=True)

    class Meta:
        verbose_name = _("Persona")
        verbose_name_plural = _("Personas")
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre

    @property
    def iniciales(self):
        return self.nombre[:2].upper()

    @classmethod
    def de_usuario(cls, user):
        if not user or not user.is_authenticated:
            return None
        return cls.objects.filter(usuario=user).first()

    @classmethod
    def por_nombre(cls, nombre):
        nombre = (nombre or "").strip()
        return cls.objects.filter(nombre__iexact=nombre).first() if nombre else None


class Tarjeta(models.Model):
    class Tipo(models.TextChoices):
        PEDIDO = "pedido", _("Pedido")
        TALLER = "taller", _("Taller y varios")

    class AreaTaller(models.TextChoices):
        DISENO = "diseno", _("Diseño")
        MARKETING = "marketing", _("Marketing y Contenido")
        ADMINISTRACION = "administracion", _("Administración")
        IT = "it", _("IT")
        MANTENIMIENTO = "mantenimiento", _("Mantenimiento")

    class EstadoTaller(models.TextChoices):
        IDEA = "idea", _("Ideas")  # lo que se podría hacer algún día: no cuenta como pendiente
        POR_HACER = "por_hacer", _("Por hacer")
        EN_CURSO = "en_curso", _("En curso")
        HECHA = "hecha", _("Hecha")

    numero = models.PositiveIntegerField(_("Número"), unique=True, editable=False)
    tipo = models.CharField(_("Tipo"), max_length=10, choices=Tipo.choices)
    presupuesto = models.OneToOneField("budgets.Presupuesto", verbose_name=_("Pedido"), null=True, blank=True,
                                       on_delete=models.PROTECT, related_name="tarjeta", editable=False)
    # Solo tablero «Taller y varios» (las de pedido toman todo del pedido)
    titulo = models.CharField(_("Título"), max_length=300, blank=True)
    estado_taller = models.CharField(_("Estado"), max_length=12, choices=EstadoTaller.choices, blank=True)
    # Varios (04/12/2026): las columnas son las áreas; el estado queda como etiqueta y filtro.
    area = models.CharField(_("Área"), max_length=16, choices=AreaTaller.choices, blank=True, default="")
    fecha = models.DateField(_("Fecha"), null=True, blank=True)

    dueno = models.ForeignKey(Persona, verbose_name=_("Dueño"), null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="tarjetas")
    # Si Lucas reasigna dentro de una etapa, se respeta hasta que la tarjeta cambie de etapa.
    dueno_manual_en = models.CharField(_("Dueño elegido a mano en la etapa"), max_length=20, blank=True,
                                       editable=False)
    etapa_vista = models.CharField(_("Última etapa registrada"), max_length=20, blank=True, editable=False)
    creada = models.DateTimeField(_("Creada"), default=timezone.now, editable=False)
    creada_por = models.CharField(_("Creada por"), max_length=60, blank=True, editable=False)
    actualizada = models.DateTimeField(_("Actualizada"), auto_now=True)
    archivada_en = models.DateTimeField(_("Archivada"), null=True, blank=True, editable=False,
                                        help_text=_("Taller: hecha hace mucho. Pedido: cancelado."))

    class Meta:
        verbose_name = _("Tarjeta")
        verbose_name_plural = _("Tarjetas")
        ordering = ["-numero"]
        permissions = [
            ("confirmar_pedido", "Puede confirmar pedidos desde el kanban (aprobar)"),
            ("disenio_cliente", "Puede mandar un diseño al cliente / volverlo a diseño"),
            ("terminar_post", "Puede terminar la post-impresión (pasar a listo para entregar)"),
            ("entregar_pedido", "Puede marcar pedidos como entregados"),
            ("reasignar_tarjeta", "Puede cambiar el dueño de una tarjeta"),
            ("ver_plata", "Ve montos en el kanban y en Inicio"),
            ("pedir_aprobacion", "Confirma pedidos, marca diseño listo y cambia estados, pero con aprobación de Lucas"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(tipo="pedido", presupuesto__isnull=False)
                           | models.Q(tipo="taller", presupuesto__isnull=True)),
                name="equipo_tarjeta_tipo_coherente"),
        ]

    def __str__(self):
        return f"{self.codigo} {self.titulo_corto}"

    @property
    def codigo(self):
        return f"T-{self.numero:04d}"

    @property
    def titulo_corto(self):
        if self.tipo == self.Tipo.TALLER:
            return self.titulo
        from .etapas import resumen_items
        return resumen_items(self.presupuesto)

    def save(self, *args, **kwargs):
        if self.pk:
            previo = Tarjeta.objects.filter(pk=self.pk).values("numero", "tipo", "presupuesto_id").first()
            if previo and (previo["numero"] != self.numero or previo["tipo"] != self.tipo
                           or previo["presupuesto_id"] != self.presupuesto_id):
                raise ValueError("El número, el tipo y el pedido de una tarjeta no se pueden cambiar.")
        elif not self.numero:
            ultimo = Tarjeta.objects.aggregate(m=Max("numero"))["m"] or (NUMERO_INICIAL - 1)
            self.numero = max(ultimo, NUMERO_INICIAL - 1) + 1
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Las tarjetas no se borran: se archivan.")


class Comentario(models.Model):
    tarjeta = models.ForeignKey(Tarjeta, on_delete=models.PROTECT, related_name="comentarios")
    autor = models.CharField(_("Autor"), max_length=60)
    texto = models.TextField(_("Comentario"))
    creado = models.DateTimeField(_("Creado"), default=timezone.now)
    editado = models.DateTimeField(_("Editado"), null=True, blank=True)
    origen = models.CharField(_("Origen"), max_length=12, default="web", help_text=_("web · telegram"))

    EDITABLE_MINUTOS = 10

    class Meta:
        verbose_name = _("Comentario")
        verbose_name_plural = _("Comentarios")
        ordering = ["creado"]

    def __str__(self):
        return f"{self.autor}: {self.texto[:60]}"

    def editable_por(self, nombre):
        return nombre == self.autor and (timezone.now() - self.creado).total_seconds() < self.EDITABLE_MINUTOS * 60


class Adjunto(models.Model):
    class Clase(models.TextChoices):
        IMAGEN = "imagen", _("Imagen")
        MODELO = "modelo", _("Archivo 3D")

    IMAGENES = ("jpg", "jpeg", "png", "webp", "heic", "heif", "gif")
    MODELOS = ("stl", "3mf", "obj", "step", "stp")

    tarjeta = models.ForeignKey(Tarjeta, on_delete=models.PROTECT, related_name="adjuntos")
    nombre = models.CharField(_("Nombre"), max_length=255)
    clase = models.CharField(_("Clase"), max_length=10, choices=Clase.choices)
    formato = models.CharField(_("Formato"), max_length=10)
    bytes = models.PositiveBigIntegerField(_("Tamaño"), default=0)
    almacen = models.CharField(_("Dónde está"), max_length=12, default="local", help_text=_("cloudinary · local"))
    ruta = models.CharField(_("Id en el almacenamiento"), max_length=500)
    subido_por = models.CharField(_("Subido por"), max_length=60)
    subido = models.DateTimeField(_("Subido"), default=timezone.now)
    origen = models.CharField(_("Origen"), max_length=12, default="web")
    borrado_en = models.DateTimeField(_("En la papelera desde"), null=True, blank=True)
    borrado_por = models.CharField(_("Mandado a la papelera por"), max_length=60, blank=True)

    class Meta:
        verbose_name = _("Adjunto")
        verbose_name_plural = _("Adjuntos")
        ordering = ["-subido"]

    def __str__(self):
        return self.nombre

    @classmethod
    def clase_de(cls, nombre):
        ext = nombre.rsplit(".", 1)[-1].lower() if "." in nombre else ""
        if ext in cls.IMAGENES:
            return cls.Clase.IMAGEN, ext
        if ext in cls.MODELOS:
            return cls.Clase.MODELO, ext
        return None, ext


class Evento(models.Model):
    """Historial de la tarjeta: etapa, dueño, comentarios, adjuntos, correcciones automáticas."""

    class Tipo(models.TextChoices):
        ALTA = "alta", _("Alta")
        ETAPA = "etapa", _("Cambio de etapa")
        DUENO = "dueno", _("Cambio de dueño")
        COMENTARIO = "comentario", _("Comentario")
        ADJUNTO = "adjunto", _("Adjunto")
        ACCION = "accion", _("Acción sobre el pedido")
        RECHAZO = "rechazo", _("No se pudo avanzar")
        CORRECCION = "correccion", _("Corrección automática")
        TALLER = "taller", _("Cambio en tarea de taller")

    tarjeta = models.ForeignKey(Tarjeta, on_delete=models.PROTECT, related_name="eventos")
    cuando = models.DateTimeField(default=timezone.now, db_index=True)
    autor = models.CharField(max_length=60, blank=True)
    tipo = models.CharField(max_length=12, choices=Tipo.choices)
    texto = models.CharField(max_length=500)
    datos = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name = _("Evento")
        verbose_name_plural = _("Historial")
        ordering = ["-cuando", "-id"]

    def __str__(self):
        return f"{self.cuando:%d/%m %H:%M} {self.autor} {self.texto}"


class Pagina(models.Model):
    slug = models.SlugField(_("Código"), max_length=80, unique=True)
    titulo = models.CharField(_("Título"), max_length=200)
    contenido = models.TextField(_("Contenido"), blank=True, help_text=_("Markdown."))
    editada = models.DateTimeField(_("Editada"), auto_now=True)
    editada_por = models.CharField(_("Editada por"), max_length=60, blank=True)

    class Meta:
        verbose_name = _("Página")
        verbose_name_plural = _("Páginas (Manual de Roque)")
        permissions = [("editar_manual", "Puede editar el Manual de Roque")]

    def __str__(self):
        return self.titulo


class VersionPagina(models.Model):
    pagina = models.ForeignKey(Pagina, on_delete=models.CASCADE, related_name="versiones")
    contenido = models.TextField()
    autor = models.CharField(max_length=60, blank=True)
    creada = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-creada"]


class CodigoContrasena(models.Model):
    """«Olvidé mi contraseña» (12/2026): código de 6 números que Roque manda por Telegram. Se guarda cifrado como una
    contraseña, vence a los 10 minutos, sirve una vez y se bloquea a los 5 intentos fallidos."""
    VENCE_MINUTOS = 10
    MAX_INTENTOS = 5
    MAX_POR_HORA = 3

    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="codigos_contrasena")
    codigo = models.CharField(max_length=128)
    creado = models.DateTimeField(auto_now_add=True)
    intentos = models.PositiveSmallIntegerField(default=0)
    usado = models.BooleanField(default=False)

    class Meta:
        verbose_name = _("Código para cambiar la contraseña")
        verbose_name_plural = _("Códigos para cambiar la contraseña")
        ordering = ["-creado"]

    @property
    def vigente(self):
        return (not self.usado and self.intentos < self.MAX_INTENTOS
                and timezone.now() - self.creado < timezone.timedelta(minutes=self.VENCE_MINUTOS))


class Solicitud(models.Model):
    """Algo que pidió alguien con «pedir_aprobacion» (Dana, 04/12/2026) y que se hace recién cuando Lucas lo aprueba.

    Lucas lo aprueba por Telegram (el circuito de aprobaciones de Roque: dos pasos, suplente IT a las 12 h) o desde
    Inicio en presupuestos3d. Al aprobarse, presupuestos3d lo hace con sus controles de siempre (seña, diseño, stock)."""

    class Accion(models.TextChoices):
        CONFIRMAR = "confirmar", _("Confirmar el pedido")
        DISENO_LISTO = "diseno_listo", _("Marcar diseño listo")
        ESTADO = "estado", _("Cambiar el estado del pedido")
        PRODUCTO_ETAPA = "producto_etapa", _("Cambiar la etapa de diseño de un producto")

    class Estado(models.TextChoices):
        PENDIENTE = "pendiente", _("Esperando a Lucas")
        APROBADA = "aprobada", _("Aprobada y hecha")
        RECHAZADA = "rechazada", _("Rechazada")
        FALLO = "fallo", _("Aprobada, pero no se pudo hacer")

    accion = models.CharField(_("Qué"), max_length=20, choices=Accion.choices)
    estado = models.CharField(_("Estado"), max_length=12, choices=Estado.choices, default=Estado.PENDIENTE)
    tarjeta = models.ForeignKey(Tarjeta, null=True, blank=True, on_delete=models.CASCADE, related_name="solicitudes")
    presupuesto = models.ForeignKey("budgets.Presupuesto", null=True, blank=True, on_delete=models.CASCADE,
                                    related_name="solicitudes_equipo")
    producto = models.ForeignKey("budgets.Producto", null=True, blank=True, on_delete=models.CASCADE,
                                 related_name="solicitudes_equipo")
    parametros = models.JSONField(default=dict, blank=True)
    pidio = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    pidio_nombre = models.CharField(max_length=60)
    creada = models.DateTimeField(auto_now_add=True)
    resuelta_en = models.DateTimeField(null=True, blank=True)
    resuelta_por = models.CharField(max_length=60, blank=True)
    resultado = models.TextField(blank=True)
    roque_operacion = models.IntegerField(null=True, blank=True, help_text=_("La aprobación del lado de Roque"))

    class Meta:
        verbose_name = _("Pedido de aprobación")
        verbose_name_plural = _("Pedidos de aprobación")
        ordering = ["-creada"]

    def __str__(self):
        return self.titulo

    @property
    def titulo(self):
        if self.accion == self.Accion.ESTADO:
            return f"Pasar el pedido #{self.presupuesto_id} a «{self.parametros.get('estado_nombre', '')}»"
        if self.accion == self.Accion.PRODUCTO_ETAPA:
            return f"Pasar «{self.parametros.get('producto_nombre', '')}» a «{self.parametros.get('etapa_nombre', '')}»"
        if self.accion == self.Accion.CONFIRMAR:
            return f"Confirmar el pedido #{self.presupuesto_id}"
        return f"Marcar diseño listo en el pedido #{self.presupuesto_id}"

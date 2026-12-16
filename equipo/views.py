"""Pantalla propia de presupuestos3d (Django + HTMX). Cada uno entra con su usuario; el kanban lo ven todos.

Las secciones que todavía no tienen pantalla propia (Métricas, Caja, Producción, Ventas, eCommerce, Inventario,
Gastos, Configuración) se muestran en el menú en el MISMO orden del admin y llevan a su página del admin, con los
mismos permisos de siempre.
"""
from datetime import datetime, time, timedelta

from django.contrib import admin
from django.contrib.auth.decorators import login_required
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.views import LoginView
from django.db.models import Count, Q
from django.http import FileResponse, Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.translation import gettext
from django.views.decorators.http import require_POST

from . import archivos, etapas, servicios
from .models import Adjunto, Comentario, Pagina, Persona, Tarjeta, VersionPagina

ICONOS_SECCION = {"metricas": "chart-no-axes-column", "caja": "wallet", "produccion": "printer",
                  "ventas_presupuestos": "file-text", "ecommerce": "shopping-bag", "inventario_compras": "package",
                  "gastos": "receipt", "configuracion": "settings", "otros": "ellipsis"}


# ---------------------------------------------------------------- menú y helpers

def _menu(request, activo):
    """Menú en el orden de siempre: lo nuevo arriba, después las secciones del admin que el usuario puede ver."""
    u = request.user
    # Orden del menú (05/12/2026): Inicio, Kanban (Producción, Tareas, Instrucciones), Roque AI (Chat, Registros,
    # Presupuestos, Manual) y después las secciones del admin en el orden de config/admin_dashboard.py.
    propio = [
        {"clave": "inicio", "nombre": "Inicio", "url": "/", "icono": "house"},
        {"clave": "kanban_grupo", "nombre": "Kanban", "url": "/kanban/", "icono": "square-kanban",
         "hijos": [{"clave": "kanban", "nombre": "Producción", "url": "/kanban/",
                    "contador": Tarjeta.objects.filter(tipo="pedido", archivada_en__isnull=True)
                                               .exclude(etapa_vista__in=["entregado", "cancelado", ""]).count()},
                   {"clave": "taller", "nombre": "Tareas", "url": "/taller/",
                    "contador": Tarjeta.objects.filter(tipo="taller", archivada_en__isnull=True)
                                               .exclude(estado_taller__in=["hecha", "idea"]).count()},
                   {"clave": "impresoras", "nombre": "Impresoras", "url": "/impresoras/"},
                   {"clave": "instrucciones", "nombre": "Instrucciones", "url": "/kanban/instrucciones/"}]},
        {"clave": "roque", "nombre": "Roque AI", "url": "/roque/", "icono": "bot",
         "hijos": [{"clave": "roque", "nombre": "Chat", "url": "/roque/"},
                   {"clave": "roque_calendario", "nombre": "Calendario", "url": "/roque/calendario/"},
                   {"clave": "roque_registro", "nombre": "Registros", "url": "/roque/registro/"}]},
    ]
    roque = propio[2]["hijos"]
    from .impresoras import puede_ver as _ve_impresoras
    if not _ve_impresoras(u):
        propio[1]["hijos"] = [h for h in propio[1]["hijos"] if h["clave"] != "impresoras"]
    secciones, config_url = [], None
    if u.is_staff:
        for app in admin.site.get_app_list(request):
            if app["app_label"] in ("equipo",):
                continue
            if app["app_label"] == "configuracion":  # no va en el menú: se entra por el engranaje, al lado de Salir
                config_url = "/configuracion/"
                continue
            if app["app_label"] == "roque":  # «Registros de Roque» del admin = Roque AI → Presupuestos
                for m in app["models"]:
                    if m.get("admin_url"):
                        roque.append({"clave": "roque_presupuestos", "nombre": "Presupuestos", "url": m["admin_url"],
                                      "admin": True})
                continue
            items = [{"nombre": str(m["name"]), "url": m.get("admin_url") or "#",
                      "activo": bool(m.get("admin_url")) and request.path.startswith(m["admin_url"])}
                     for m in app["models"] if m.get("admin_url")]
            igual = next((x for x in secciones if x["nombre"] == str(app["name"])), None)
            if igual:  # modelos sueltos de una app que ya tiene sección
                igual["items"] += items
            else:
                secciones.append({"nombre": str(app["name"]),
                                  "icono": ICONOS_SECCION.get(app["app_label"], "folder"), "items": items})
    for s in secciones:
        s["abierta"] = any(m["activo"] for m in s["items"])
    if servicios.puede(u, "equipo.editar_manual"):
        roque.append({"clave": "manual", "nombre": "Manual", "url": "/manual/"})
    final = []
    for item in propio:
        for h in item.get("hijos", []):
            h["activo"] = h["clave"] == activo or (h.get("admin") and request.path.startswith(h["url"]))
        item["activo"] = item["clave"] == activo or any(h["activo"] for h in item.get("hijos", []))
    config_activo = activo == "configuracion" or request.path.startswith(("/admin/auth/", "/admin/authtoken/"))
    return {"menu": propio, "menu_secciones": secciones, "menu_final": final, "yo": Persona.de_usuario(u),
            "config_url": config_url, "config_activo": config_activo,
            "yo_nombre": servicios.nombre_de(u), "ve_plata": servicios.ve_plata(u)}


def _ctx(request, activo, **extra):
    return {**_menu(request, activo), **extra}


def _es_htmx(request):
    return request.headers.get("HX-Request") == "true"


def _aviso(texto, deshacer=None, error=False):
    texto = gettext(texto)  # los mensajes fijos (y los de NoSePuede) salen en el idioma elegido
    return render_to_string("equipo/parciales/_aviso.html", {"texto": texto, "error": error, "oob": True})


@login_required
def configuracion(request):
    """Configuración (usuarios, grupos, tokens): ya no está en el menú, se entra por el engranaje al lado de Salir."""
    if not request.user.is_staff:
        raise Http404
    app = next((a for a in admin.site.get_app_list(request) if a["app_label"] == "configuracion"), None)
    if not app:
        raise Http404
    iconos = {"Group": "users", "User": "user", "TokenProxy": "key-round"}
    items = [{"nombre": str(m["name"]), "url": m["admin_url"], "agregar": m.get("add_url"),
              "icono": iconos.get(m["object_name"], "settings")} for m in app["models"] if m.get("admin_url")]
    return render(request, "equipo/configuracion.html", _ctx(request, "configuracion", items=items))


class _EntrarForm(AuthenticationForm):
    """16/12/2026: el teclado del celular pone la primera letra en mayúscula («Admin») y el usuario se guarda en
    minúscula, así que desde el celular «usuario o contraseña incorrectos» aunque estuvieran bien. Ahora el usuario
    no distingue mayúsculas (los espacios de más ya los saca Django)."""

    def clean_username(self):
        nombre = self.cleaned_data.get("username") or ""
        real = get_user_model().objects.filter(username__iexact=nombre).values_list("username", flat=True)[:2]
        return real[0] if len(real) == 1 else nombre


class Entrar(LoginView):
    template_name = "equipo/entrar.html"
    redirect_authenticated_user = True
    authentication_form = _EntrarForm


# ---------------------------------------------------------------- tarjetas para mostrar

class Vista:
    """Lo que la plantilla necesita de una tarjeta (calculado una vez)."""

    def __init__(self, t, user):
        self.t = t
        self.codigo = t.codigo
        self.dueno = t.dueno
        self.comentarios = getattr(t, "n_comentarios", None)
        self.adjuntos = getattr(t, "n_adjuntos", None)
        if t.tipo == Tarjeta.Tipo.PEDIDO:
            p = t.presupuesto
            self.pedido = p
            est = etapas.calcular(p)
            self.etapa, self.etapa_nombre = est.etapa, est.nombre
            self.traba, self.subestados = est.traba, est.subestados
            self.titulo = etapas.resumen_items(p)
            self.cliente = "Para stock" if p.para_stock else p.client_name
            self.fecha = timezone.localtime(p.due_date).date() if p.due_date else None
            sig = etapas.siguiente(est.etapa)
            self.siguiente = sig[1] if sig else None
            self.acciones = servicios.acciones(t, user)
            self.avanzar = next((a for a in self.acciones if a.avanza), None)
            # pedidos a Lucas que todavía esperan (Dana, 04/12/2026)
            self.esperando = [x.titulo for x in t.solicitudes.all() if x.estado == "pendiente"]
        else:
            self.pedido = None
            self.etapa = t.estado_taller
            self.etapa_nombre = t.get_estado_taller_display()
            self.traba, self.subestados, self.acciones, self.avanzar = None, [], [], None
            self.esperando = []
            self.titulo, self.cliente, self.fecha = t.titulo, "", t.fecha
        hoy = timezone.localdate()
        cerrada = self.etapa in ("entregado", "hecha")
        self.vencida = bool(self.fecha and self.fecha < hoy and not cerrada)
        self.es_hoy = bool(self.fecha and self.fecha == hoy)


def _tarjetas_pedido(user, solo=None):
    qs = (Tarjeta.objects.filter(tipo="pedido", archivada_en__isnull=True)
          .select_related("presupuesto", "dueno")
          .prefetch_related("presupuesto__items__producto", "presupuesto__jobs", "presupuesto__pagos", "solicitudes")
          .annotate(n_comentarios=Count("comentarios", distinct=True),
                    n_adjuntos=Count("adjuntos", filter=Q(adjuntos__borrado_en__isnull=True), distinct=True)))
    if solo is not None:
        qs = qs.filter(pk__in=solo)
    hace = timezone.now() - timedelta(days=etapas.DIAS_ENTREGADO)
    out = []
    for t in qs:
        v = Vista(t, user)
        if v.etapa in ("cancelado", "fuera"):
            continue
        if v.etapa == "entregado" and (t.presupuesto.completed_at or t.actualizada) < hace and not v.traba:
            continue
        out.append(v)
    return out


# ---------------------------------------------------------------- Inicio

@login_required
def inicio(request):
    yo = Persona.de_usuario(request.user)
    tarjetas = _tarjetas_pedido(request.user)
    hoy = timezone.localdate()
    mias = sorted([v for v in tarjetas if yo and v.dueno == yo and v.etapa != "entregado"],
                  key=lambda v: (not v.vencida, v.fecha or hoy + timedelta(days=999)))
    entregas = [v for v in tarjetas if v.fecha and hoy <= v.fecha <= hoy + timedelta(days=1)
                and v.etapa not in ("entregado",)]
    aprobar = [v for v in tarjetas if any(a.clave in ("confirmar", "diseno_listo") and not a.aprobacion for a in v.acciones)]
    trabadas = [v for v in tarjetas if v.traba and not v.traba.es_espera and v.etapa != "entregado"]
    taller = (Tarjeta.objects.filter(tipo="taller", archivada_en__isnull=True, dueno=yo)
              .exclude(estado_taller__in=["hecha", "idea"]) if yo else Tarjeta.objects.none())
    # Diseño listo sin presupuesto (05/12/2026): sin pedido no hay tarjeta en Producción; se avisa para cargarlo
    sin_presupuesto = []
    if request.user.is_staff and (servicios.puede(request.user, "equipo.confirmar_pedido")
                                  or servicios.puede(request.user, "equipo.disenio_cliente")):
        from budgets.models import Producto
        sin_presupuesto = list(Producto.objects.filter(
            estado_diseno=Producto.EstadoDiseno.LISTO, is_active=True, presupuesto_items__isnull=True,
            created_at__gte=timezone.now() - timedelta(days=14)).order_by("-updated_at")[:8])
    # Compras de la tienda online sin revisar (09/12/2026)
    from .context_processors import compras_tienda, ve_tienda
    tienda = compras_tienda() if request.user.is_staff and ve_tienda(request.user) else []
    stock_bajo = []
    if request.user.is_staff:
        from django.db.models import F

        from inventory.models import Filament
        stock_bajo = list(Filament.objects.filter(min_stock__gt=0, stock_grams__lt=F("min_stock"))[:8])
    from . import aprobaciones
    from .models import Solicitud
    para_aprobar = (list(Solicitud.objects.filter(estado="pendiente").select_related("tarjeta", "presupuesto", "producto"))
                    if aprobaciones.puede_aprobar(request.user) else [])
    mis_pedidos = list(Solicitud.objects.filter(pidio=request.user).order_by("-creada")[:6]) \
        if aprobaciones.con_aprobacion(request.user) else []
    return render(request, "equipo/inicio.html", _ctx(
        request, "inicio", mias=mias, entregas=entregas, aprobar=aprobar, trabadas=trabadas,
        para_aprobar=para_aprobar, mis_pedidos=mis_pedidos, sin_presupuesto=sin_presupuesto, tienda=tienda,
        taller=[Vista(t, request.user) for t in taller], stock_bajo=stock_bajo, hoy=hoy))


@login_required
@require_POST
def resolver_solicitud(request, pk):
    """Lucas aprueba o rechaza desde Inicio un pedido de aprobación (el mismo que le llegó por Telegram)."""
    from . import aprobaciones
    from .models import Solicitud

    if not aprobaciones.puede_aprobar(request.user):
        return HttpResponse(_aviso("Esto lo aprueba Lucas.", error=True), status=403)
    s = get_object_or_404(Solicitud, pk=pk)
    texto = aprobaciones.resolver(s, request.POST.get("aprobar") == "1", servicios.nombre_de(request.user))
    s.refresh_from_db()
    r = HttpResponse(_aviso(texto, error=s.estado == "fallo"))
    r["HX-Trigger"] = "tablero-cambio"  # la fila se va (el aviso va aparte, fuera de banda)
    return r


@login_required
def instrucciones(request):
    """Kanban → Instrucciones: cómo pasa una tarjeta de una etapa a otra (no se arrastra libremente)."""
    return render(request, "equipo/instrucciones.html", _ctx(request, "instrucciones"))


# ---------------------------------------------------------------- Kanban

@login_required
def kanban(request):
    yo = Persona.de_usuario(request.user)
    tarjetas = _tarjetas_pedido(request.user)
    f = request.GET
    if f.get("mias") and yo:
        tarjetas = [v for v in tarjetas if v.dueno == yo]
    if f.get("vencidas"):
        tarjetas = [v for v in tarjetas if v.vencida]
    if f.get("dueno"):
        tarjetas = [v for v in tarjetas if v.dueno and v.dueno.nombre == f["dueno"]]
    columnas = []
    for clave, nombre in etapas.ETAPAS:
        lista = sorted([v for v in tarjetas if v.etapa == clave],
                       key=lambda v: (not v.vencida, v.fecha or timezone.localdate() + timedelta(days=999)))
        columnas.append({"clave": clave, "nombre": nombre, "tarjetas": lista})
    ctx = _ctx(request, "kanban", columnas=columnas, personas=Persona.objects.filter(activa=True),
               filtros=f, total=len(tarjetas))
    if _es_htmx(request) and request.headers.get("HX-Target") == "tablero":
        return render(request, "equipo/parciales/_tablero.html", ctx)
    return render(request, "equipo/kanban.html", ctx)


def _tarjeta_por_codigo(codigo):
    try:
        numero = int(str(codigo).upper().replace("T-", ""))
    except ValueError:
        raise Http404
    return get_object_or_404(Tarjeta.objects.select_related("presupuesto", "dueno"), numero=numero)


def _render_tarjeta(request, t, motivo=None, status=200):
    if t.tipo == Tarjeta.Tipo.TALLER:
        html = render_to_string("equipo/parciales/_tarjeta_taller.html", {"v": Vista(t, request.user)}, request)
    else:
        vistas = _tarjetas_pedido(request.user, solo=[t.pk]) or [Vista(t, request.user)]
        html = render_to_string("equipo/parciales/_tarjeta.html", {"v": vistas[0], "motivo": motivo}, request)
    return HttpResponse(html, status=status)


@login_required
def ficha(request, codigo):
    t = _tarjeta_por_codigo(codigo)
    v = (_tarjetas_pedido(request.user, solo=[t.pk]) or [Vista(t, request.user)])[0]
    ctx = _ctx(request, "kanban" if t.tipo == "pedido" else "taller", v=v, t=t,
               etapas=etapas.ETAPAS, orden=etapas.ORDEN.get(v.etapa, -1),
               comentarios=t.comentarios.all(), adjuntos=t.adjuntos.filter(borrado_en__isnull=True),
               modelo3d=t.adjuntos.filter(borrado_en__isnull=True, formato__in=["stl", "3mf"]).first(),
               eventos=t.eventos.all()[:60], personas=Persona.objects.filter(activa=True),
               puede_reasignar=servicios.puede(request.user, "equipo.reasignar_tarjeta"),
               puede_unir=servicios.puede(request.user, "equipo.reasignar_tarjeta") or request.user.is_superuser,
               yo_nombre=servicios.nombre_de(request.user))
    ctx["en_panel"] = _es_htmx(request)
    ctx["volver"] = "/taller/" if t.tipo == "taller" else "/kanban/"
    if ctx["en_panel"]:
        return render(request, "equipo/parciales/_ficha.html", ctx)
    return render(request, "equipo/ficha.html", ctx)


@login_required
@require_POST
def accion(request, codigo, clave):
    t = _tarjeta_por_codigo(codigo)
    try:
        hecho = servicios.ejecutar(t, clave, request.user)
    except servicios.NoSePuede as exc:
        r = _render_tarjeta(request, t, motivo=str(exc), status=200)
        r["HX-Reswap"] = "outerHTML"
        r.write(_aviso(gettext("No se pudo: %(motivo)s") % {"motivo": gettext(str(exc))}, error=True))
        return r
    t.refresh_from_db()
    r = _render_tarjeta(request, t)
    r["HX-Trigger"] = "tablero-cambio"
    hecho = gettext(hecho)
    r.write(_aviso(f"{t.codigo}: {hecho[:1].lower()}{hecho[1:]}"))
    return r


@login_required
@require_POST
def comentar(request, codigo):
    t = _tarjeta_por_codigo(codigo)
    try:
        c = servicios.comentar(t, request.POST.get("texto"), request.user)
    except servicios.NoSePuede as exc:
        return HttpResponse(_aviso(str(exc), error=True))
    return render(request, "equipo/parciales/_comentario.html", {"c": c, "yo_nombre": servicios.nombre_de(request.user)})


@login_required
@require_POST
def editar_comentario(request, pk):
    c = get_object_or_404(Comentario, pk=pk)
    if not c.editable_por(servicios.nombre_de(request.user)):
        return HttpResponse(_aviso("Solo se puede editar tu comentario en los primeros 10 minutos.", error=True))
    texto = (request.POST.get("texto") or "").strip()
    if texto:
        c.texto, c.editado = texto[:5000], timezone.now()
        c.save(update_fields=["texto", "editado"])
    return render(request, "equipo/parciales/_comentario.html", {"c": c, "yo_nombre": servicios.nombre_de(request.user)})


@login_required
@require_POST
def adjuntar(request, codigo):
    t = _tarjeta_por_codigo(codigo)
    nuevos, errores = [], []
    for f in request.FILES.getlist("archivos"):
        try:
            nuevos.append(servicios.adjuntar(t, f, request.user))
        except (servicios.NoSePuede, RuntimeError) as exc:
            errores.append(f"{f.name}: {gettext(str(exc))}")
    html = "".join(render_to_string("equipo/parciales/_adjunto.html", {"a": a}, request) for a in nuevos)
    for e in errores:
        html += _aviso(e, error=True)
    return HttpResponse(html)


@login_required
@require_POST
def adjunto_papelera(request, pk):
    a = get_object_or_404(Adjunto, pk=pk)
    servicios.adjunto_a_papelera(a, request.user)
    return HttpResponse(_aviso(gettext("%(nombre)s quedó en la papelera") % {"nombre": a.nombre}))


@login_required
def archivo(request, pk):
    a = get_object_or_404(Adjunto, pk=pk, borrado_en__isnull=True)
    if a.almacen == "local":
        return FileResponse(archivos.abrir_local(a), filename=a.nombre, as_attachment=request.GET.get("bajar") == "1")
    return HttpResponseRedirect(archivos.url(a, miniatura=request.GET.get("mini") == "1"))


@login_required
@require_POST
def cambiar_dueno(request, codigo):
    t = _tarjeta_por_codigo(codigo)
    persona = Persona.objects.filter(pk=request.POST.get("persona") or 0).first()
    try:
        servicios.reasignar(t, persona, request.user)
    except servicios.NoSePuede as exc:
        return HttpResponse(_aviso(str(exc), error=True))
    r = HttpResponse(_aviso(gettext("%(codigo)s: ahora es de %(persona)s") % {"codigo": t.codigo, "persona": persona or gettext("nadie")}))
    r["HX-Trigger"] = "tablero-cambio"
    return r


@login_required
@require_POST
def unir_a_pedido(request, codigo):
    t = _tarjeta_por_codigo(codigo)
    try:
        destino = servicios.unir_a_pedido(t, request.POST.get("pedido"), request.user)
    except servicios.NoSePuede as exc:
        return HttpResponse(_aviso(str(exc), error=True))
    r = HttpResponse()
    r["HX-Redirect"] = f"/kanban/{destino.codigo}/"
    return r


# ---------------------------------------------------------------- Taller y varios

DIAS_HECHA_EN_TAREAS = 3  # 16/12/2026: una tarea hecha queda 3 días en Tareas y después solo se ve en el Historial


@login_required
def taller(request):
    """Varios (04/12/2026): una columna por área (Diseño, Marketing y Contenido, Administración, IT, Mantenimiento;
    «Sin área» solo si hay alguna). El estado es una etiqueta de la tarjeta y un filtro arriba."""
    qs = (Tarjeta.objects.filter(tipo="taller", archivada_en__isnull=True).select_related("dueno")
          .annotate(n_comentarios=Count("comentarios", distinct=True),
                    n_adjuntos=Count("adjuntos", filter=Q(adjuntos__borrado_en__isnull=True), distinct=True)))
    f = request.GET
    estado = f.get("estado") or ""
    if estado in Tarjeta.EstadoTaller.values:
        qs = qs.filter(estado_taller=estado)
    hace = timezone.now() - timedelta(days=DIAS_HECHA_EN_TAREAS)
    yo = Persona.de_usuario(request.user)
    if f.get("mias") and yo:
        qs = qs.filter(dueno=yo)
    orden = {"en_curso": 0, "por_hacer": 1, "idea": 2, "hecha": 3}
    tarjetas = sorted((t for t in qs if not (t.estado_taller == "hecha" and t.actualizada < hace and estado != "hecha")),
                      key=lambda t: (orden.get(t.estado_taller, 9), t.fecha or timezone.localdate() + timedelta(days=999),
                                     -t.numero))
    columnas = _columnas_taller(tarjetas, request.user)
    ctx = _ctx(request, "taller", columnas=columnas, personas=Persona.objects.filter(activa=True), filtros=f,
               estados=Tarjeta.EstadoTaller.choices, areas=Tarjeta.AreaTaller.choices)
    if _es_htmx(request) and request.headers.get("HX-Target") == "tablero":
        return render(request, "equipo/parciales/_tablero_taller.html", ctx)
    return render(request, "equipo/taller.html", ctx)


def _columnas_taller(tarjetas, user):
    """Una columna por área («Sin área» solo si hay alguna), como en el tablero de Tareas."""
    columnas = []
    sin_area = [t for t in tarjetas if not t.area]
    if sin_area:
        columnas.append({"clave": "", "nombre": "Sin área", "color": "entregado",
                         "tarjetas": [Vista(t, user) for t in sin_area]})
    for clave, nombre in Tarjeta.AreaTaller.choices:
        columnas.append({"clave": clave, "nombre": nombre, "color": COLOR_AREA[clave],
                         "tarjetas": [Vista(t, user) for t in tarjetas if t.area == clave]})
    return columnas


@login_required
def taller_historial(request):
    """Historial (16/12/2026): las tareas hechas este mes, con las mismas columnas por área que Tareas; las más
    recientes arriba. Se limpia solo el día 1 de cada mes (no se borra nada: lo de meses anteriores queda guardado).
    Es solo para mirar: no se arrastran (para reabrir una, se abre y se le cambia el estado)."""
    hoy = timezone.localdate()
    inicio_mes = timezone.make_aware(datetime.combine(hoy.replace(day=1), time.min))
    qs = (Tarjeta.objects.filter(tipo="taller", archivada_en__isnull=True, estado_taller="hecha",
                                 actualizada__gte=inicio_mes)
          .select_related("dueno").order_by("-actualizada", "-numero")
          .annotate(n_comentarios=Count("comentarios", distinct=True),
                    n_adjuntos=Count("adjuntos", filter=Q(adjuntos__borrado_en__isnull=True), distinct=True)))
    yo = Persona.de_usuario(request.user)
    if request.GET.get("mias") and yo:
        qs = qs.filter(dueno=yo)
    ctx = _ctx(request, "taller", columnas=_columnas_taller(list(qs), request.user), filtros=request.GET, historial=True,
               mes=hoy)
    if _es_htmx(request) and request.headers.get("HX-Target") == "tablero":
        return render(request, "equipo/parciales/_tablero_taller.html", ctx)
    return render(request, "equipo/taller_historial.html", ctx)


# colores de las columnas de Varios (reusa la paleta de las etapas)
COLOR_AREA = {"diseno": "diseno", "marketing": "confirmar", "administracion": "imprimir", "it": "imprimiendo",
              "mantenimiento": "post"}


@login_required
@require_POST
def taller_area(request, codigo, area):
    t = _tarjeta_por_codigo(codigo)
    try:
        servicios.area_taller(t, "" if area == "sin" else area, request.user)
    except servicios.NoSePuede as exc:
        return HttpResponse(_aviso(str(exc), error=True), status=400)
    r = _render_tarjeta(request, t)
    r["HX-Trigger"] = "tablero-cambio"
    return r


@login_required
@require_POST
def taller_nueva(request):
    try:
        dueno = Persona.objects.filter(pk=request.POST.get("dueno") or 0).first()
        fecha = request.POST.get("fecha") or None
        t = servicios.crear_taller(request.POST.get("titulo"), request.user, dueno=dueno, fecha=fecha,
                                   estado=request.POST.get("estado") or None, area=request.POST.get("area") or "")
    except servicios.NoSePuede as exc:
        return HttpResponse(_aviso(str(exc), error=True))
    r = _render_tarjeta(request, t)
    r["HX-Retarget"] = f"#lista-{t.area or 'sin'}"  # va a la columna de su área (el tablero igual se refresca)
    r.write(_aviso(gettext("%(codigo)s creada") % {"codigo": t.codigo}))
    r["HX-Trigger"] = "tablero-cambio"
    return r


@login_required
@require_POST
def taller_mover(request, codigo, estado):
    t = _tarjeta_por_codigo(codigo)
    try:
        servicios.mover_taller(t, estado, request.user)
    except servicios.NoSePuede as exc:
        return HttpResponse(_aviso(str(exc), error=True), status=400)
    r = _render_tarjeta(request, t)
    r["HX-Trigger"] = "tablero-cambio"  # el tablero se vuelve a pedir: la tarjeta queda en su columna sin recargar
    return r


# ---------------------------------------------------------------- Manual, búsqueda, Roque IA

@login_required
def manual(request):
    if not servicios.puede(request.user, "equipo.editar_manual"):
        raise Http404
    pag, _ = Pagina.objects.get_or_create(slug="manual-roque", defaults={"titulo": "Manual de Roque"})
    if request.method == "POST":
        if request.POST.get("version"):
            ver = get_object_or_404(VersionPagina, pk=request.POST["version"], pagina=pag)
            contenido = ver.contenido
        else:
            contenido = request.POST.get("contenido", "")
        if contenido != pag.contenido:
            pag.contenido, pag.editada_por = contenido, servicios.nombre_de(request.user)
            pag.save()
            VersionPagina.objects.create(pagina=pag, contenido=contenido, autor=pag.editada_por)
        return HttpResponseRedirect("/manual/?guardado=1")
    return render(request, "equipo/manual.html", _ctx(request, "manual", pagina=pag,
                                                     versiones=pag.versiones.all()[:30],
                                                     guardado=request.GET.get("guardado")))


@login_required
def buscar(request):
    q = (request.GET.get("q") or "").strip()
    res = []
    if len(q) >= 2:
        num = q.upper().replace("T-", "").replace("#", "")
        filtro = Q(titulo__icontains=q) | Q(presupuesto__client_name__icontains=q)
        if num.isdigit():
            filtro |= Q(numero=int(num)) | Q(presupuesto_id=int(num))
        for t in Tarjeta.objects.filter(filtro).select_related("presupuesto")[:12]:
            res.append({"codigo": t.codigo, "texto": (f"#{t.presupuesto_id} · {t.presupuesto.client_name} — "
                                                       if t.presupuesto_id else "") + t.titulo_corto,
                        "url": f"/kanban/{t.codigo}/"})
    return render(request, "equipo/parciales/_buscar.html", {"res": res, "q": q})


@login_required
def roque(request):
    from . import roque_chat
    return render(request, "equipo/roque.html", _ctx(request, "roque", **roque_chat.contexto(request)))


@login_required
def roque_registro(request):
    from . import roque_chat
    return render(request, "equipo/roque_registro.html",
                  _ctx(request, "roque_registro", **roque_chat.contexto_registro(request)))


@login_required
def roque_calendario(request):
    """Roque AI → Calendario (05/12/2026): tu agenda de Google + tus tarjetas con fecha. La agenda la trae el
    navegador apenas carga la página (/roque/calendario/datos/), porque Google puede tardar."""
    from . import roque_chat

    return render(request, "equipo/roque_calendario.html",
                  _ctx(request, "roque_calendario", hoy=timezone.localdate(), **roque_chat.contexto_calendario(request)))

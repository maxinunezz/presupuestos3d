"""Lo que se puede hacer con las tarjetas. Todo pasa por acá (pantalla, admin y API de Roque): mismas reglas.

- `sincronizar(presupuesto)`: crea la tarjeta si falta, registra el cambio de etapa y pone el dueño. La llaman la
  señal del pedido, los trabajos de producción y el control periódico (`manage.py sincronizar_kanban`).
- `acciones(tarjeta, user)`: los botones que le corresponden a ESA persona en ESA etapa.
- `ejecutar(tarjeta, accion, user)`: hace la operación REAL del pedido (aprobar, diseño listo, post-impresión,
  entregado) con los controles de siempre. Si no se puede, devuelve el motivo y no cambia nada.
"""
import logging
from dataclasses import dataclass

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import etapas
from .models import Adjunto, Comentario, Evento, Persona, Tarjeta

log = logging.getLogger(__name__)


def nombre_de(user):
    """Cómo se llama en el historial quien hace algo (la Persona unida al usuario, o su nombre de usuario)."""
    if isinstance(user, str):
        return user[:60]
    p = Persona.de_usuario(user)
    if p:
        return p.nombre
    if user and user.is_authenticated:
        return (user.get_short_name() or user.get_username())[:60]
    return "?"


def puede(user, permiso):
    """Permiso por GRUPO o asignado a la persona. A propósito NO alcanza con ser superusuario: Maxi es superusuario
    (IT) pero no aprueba pedidos (decisión del 26/11/2026). Así el kanban respeta los roles reales."""
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if not hasattr(user, "_permisos_reales"):
        # Ojo: user.get_group_permissions() devuelve TODOS los permisos si es superusuario; acá se leen a mano.
        from django.contrib.auth.models import Permission
        qs = Permission.objects.filter(Q(group__user=user) | Q(user=user)).values_list(
            "content_type__app_label", "codename")
        user._permisos_reales = {f"{app}.{codename}" for app, codename in qs}
    return permiso in user._permisos_reales


def ve_plata(user):
    return puede(user, "equipo.ver_plata")


# ---------------------------------------------------------------- sincronizar

def _debe_tener_tarjeta(p):
    est = etapas.calcular(p)
    return est.etapa not in ("fuera",) and not (est.etapa == "cancelado" and not hasattr(p, "tarjeta"))


@transaction.atomic
def sincronizar(p, autor="Sistema", correccion=False):
    """Pone al día la tarjeta del pedido `p`. Devuelve la tarjeta (o None si el pedido no va al tablero)."""
    est = etapas.calcular(p)
    t = Tarjeta.objects.select_for_update().filter(presupuesto=p).first()
    if t is None:
        if est.etapa in ("fuera", "cancelado"):
            return None
        hace = timezone.now() - timezone.timedelta(days=etapas.DIAS_ENTREGADO)
        if est.etapa == "entregado" and (p.completed_at or p.updated_at) < hace:
            return None  # pedidos entregados hace rato no ocupan número de tarjeta
        t = Tarjeta(tipo=Tarjeta.Tipo.PEDIDO, presupuesto=p, creada_por=autor)
        t.save()
        Evento.objects.create(tarjeta=t, autor=autor, tipo=Evento.Tipo.ALTA,
                              texto=f"Tarjeta creada para el pedido #{p.pk}")
    if est.etapa == t.etapa_vista or est.etapa == "fuera":
        return t
    antes = t.etapa_vista
    t.etapa_vista = est.etapa
    if est.etapa == "cancelado":
        t.archivada_en = timezone.now()
        texto = "El pedido se canceló: la tarjeta sale del tablero"
    else:
        t.archivada_en = None
        texto = f"Pasó a {est.nombre}" if antes else f"Está en {est.nombre}"
    if antes:
        Evento.objects.create(tarjeta=t, autor=autor, tipo=Evento.Tipo.CORRECCION if correccion else Evento.Tipo.ETAPA,
                              texto=texto, datos={"de": antes, "a": est.etapa})
    if est.etapa != "cancelado" and t.dueno_manual_en != est.etapa:
        nuevo = Persona.por_nombre(etapas.dueno_de(est.etapa, p))
        if nuevo != t.dueno:
            t.dueno = nuevo
            t.dueno_manual_en = ""
    t.save()
    return t


def sincronizar_todo(correccion=True):
    """Control periódico: toda tarjeta tiene que coincidir con su pedido. Devuelve [(codigo, de, a)] corregidas."""
    from budgets.models import Presupuesto

    corregidas = []
    abiertos = Presupuesto.objects.exclude(status__in=["CANCELLED"]).filter(
        created_at__gte=timezone.now() - timezone.timedelta(days=400))
    ids = set(abiertos.values_list("pk", flat=True)) | set(
        Tarjeta.objects.filter(tipo="pedido", archivada_en__isnull=True).values_list("presupuesto_id", flat=True))
    for p in Presupuesto.objects.filter(pk__in=ids).prefetch_related("items__producto", "jobs"):
        antes = Tarjeta.objects.filter(presupuesto=p).values_list("etapa_vista", flat=True).first()
        t = sincronizar(p, autor="Control automático", correccion=correccion)
        if t and antes is not None and antes != t.etapa_vista:
            corregidas.append((t.codigo, antes, t.etapa_vista))
    return corregidas


# ---------------------------------------------------------------- acciones

@dataclass
class Accion:
    clave: str
    texto: str
    avanza: bool = False      # mueve la tarjeta a la columna siguiente (se puede hacer arrastrando)
    confirmar: str = ""       # si no se puede deshacer, el texto de la confirmación
    url: str = ""             # acción que es ir a otra pantalla (la cola de impresión)
    aprobacion: bool = False  # no se hace al toque: queda pedida a Lucas (equipo.aprobaciones)


def acciones(t, user):
    """Botones que le tocan a `user` en la tarjeta `t`."""
    if t.tipo == Tarjeta.Tipo.TALLER or not user or not user.is_authenticated:
        return []
    from .aprobaciones import con_aprobacion

    est = etapas.calcular(t.presupuesto)
    out = []
    pide = con_aprobacion(user)  # Dana: lo hace, pero con aprobación de Lucas (aunque tenga permisos en el admin)
    esperando = {s.accion for s in t.solicitudes.filter(estado="pendiente")} if pide else set()
    if est.etapa == "confirmar" and pide:
        if "confirmar" not in esperando:
            out.append(Accion("confirmar", "Pedir a Lucas: confirmar pedido", aprobacion=True,
                              confirmar="Lucas recibe el pedido por Telegram. Cuando lo apruebe, el pedido se confirma."))
    elif est.etapa == "confirmar" and puede(user, "equipo.confirmar_pedido"):
        out.append(Accion("confirmar", "Confirmar pedido", avanza=True))
    elif est.etapa == "diseno":
        # «Confirmado» (05/12/2026): falta el diseño listo o el costeo de algún producto
        sin_costeo = [i.producto for i in t.presupuesto.items.select_related("producto").all()
                      if not i.produccion_generada and t.presupuesto._item_espera_costeo(i)]
        if sin_costeo and user.is_staff and user.has_perm("budgets.change_producto"):
            out.append(Accion("costeo", "Cargar el costeo", url=f"/admin/budgets/producto/{sin_costeo[0].pk}/change/"))
        if not _productos_en_diseno(t.presupuesto):
            return out
        if pide:
            if "diseno_listo" not in esperando:
                out.append(Accion("diseno_listo", "Pedir a Lucas: diseño listo", aprobacion=True,
                                  confirmar="Lucas recibe el pedido por Telegram. Cuando lo apruebe, se cierra el "
                                            "diseño y las piezas entran a la cola de impresión."))
        elif puede(user, "budgets.marcar_diseno_listo"):
            out.append(Accion("diseno_listo", "Marcar diseño listo", avanza=True,
                              confirmar="Cierra el diseño y el precio de los productos que esperan. "
                                        "Las piezas entran a la cola de impresión."))
        if puede(user, "equipo.disenio_cliente"):
            if any(s[2] for s in _subs(t)) or _alguno_cliente(t):
                out.append(Accion("volver_diseno", "Volver a diseño"))
            else:
                out.append(Accion("al_cliente", "Mandar al cliente"))
    elif est.etapa in ("imprimir", "imprimiendo") and (user.is_staff and user.has_perm("production.view_productionjob")):
        out.append(Accion("cola", "Ver la cola de impresión", url="/admin/production/colaproduccion/"))
    elif est.etapa == "post" and puede(user, "equipo.terminar_post"):
        out.append(Accion("terminar_post", "Pasar a Listo para entregar", avanza=True))
    elif est.etapa == "listo" and puede(user, "equipo.entregar_pedido"):
        out.append(Accion("entregar", "Marcar entregado", avanza=True,
                          confirmar="Se cierra el pedido. Esto no se puede deshacer desde acá."))
    return out


def _subs(t):
    return etapas.calcular(t.presupuesto).subestados


def _productos_en_diseno(p):
    return [i.producto for i in p.items.select_related("producto") if etapas._espera_diseno(p, i)]


def _alguno_cliente(t):
    from budgets.models import Producto
    return any(pr.estado_diseno == Producto.EstadoDiseno.ESPERANDO_CLIENTE for pr in _productos_en_diseno(t.presupuesto))


class NoSePuede(Exception):
    pass


def ejecutar(t, clave, user):
    """Hace la acción `clave` sobre la tarjeta. Devuelve el texto de lo que pasó; lanza NoSePuede con el motivo."""
    from budgets.models import DisenoNoListoError, PresupuestoNotApprovableError, Producto

    quien = nombre_de(user)
    permitidas = {a.clave: a for a in acciones(t, user)}
    if clave not in permitidas or permitidas[clave].url:
        motivo = "Esa acción no te corresponde en esta etapa."
        Evento.objects.create(tarjeta=t, autor=quien, tipo=Evento.Tipo.RECHAZO, texto=f"No se pudo: {motivo}")
        raise NoSePuede(motivo)
    if permitidas[clave].aprobacion:
        from . import aprobaciones

        aprobaciones.pedir(user, clave, tarjeta=t)
        return "Le pediste a Lucas que lo apruebe. La tarjeta avanza cuando él lo confirme"
    return hacer(t, clave, quien)


def hacer(t, clave, quien):
    """La acción en sí (ya decidido que se hace: por permiso propio o porque Lucas la aprobó)."""
    from budgets.models import DisenoNoListoError, PresupuestoNotApprovableError, Producto

    p = t.presupuesto
    E = Producto.EstadoDiseno
    try:
        with transaction.atomic():
            if clave == "confirmar":
                p.approve()
                hecho = "Confirmó el pedido"
            elif clave == "diseno_listo":
                prods = _productos_en_diseno(p)
                if not prods:
                    raise NoSePuede("No hay productos esperando diseño.")
                for pr in prods:
                    pr.estado_diseno = E.LISTO
                    pr.save()
                hecho = "Marcó diseño listo: " + ", ".join(pr.name for pr in prods)
            elif clave in ("al_cliente", "volver_diseno"):
                destino = E.ESPERANDO_CLIENTE if clave == "al_cliente" else E.EN_DISENO
                prods = [pr for pr in _productos_en_diseno(p) if pr.estado_diseno != destino]
                if not prods:
                    raise NoSePuede("No hay productos para cambiar.")
                for pr in prods:
                    pr.estado_diseno = destino
                    pr.save()
                hecho = ("Mandó al cliente: " if clave == "al_cliente" else "Volvió a diseño: ") + \
                    ", ".join(pr.name for pr in prods)
            elif clave == "terminar_post":
                if not p.terminar_post_impresion():
                    raise NoSePuede(f"El pedido no está en post-impresión (está {p.get_status_display().lower()}).")
                hecho = "Terminó la post-impresión"
            elif clave == "entregar":
                if not p.marcar_entregado(quien=quien):
                    raise NoSePuede("El pedido todavía no está listo para entregar.")
                hecho = "Marcó el pedido como entregado"
            else:
                raise NoSePuede("Acción desconocida.")
            Evento.objects.create(tarjeta=t, autor=quien, tipo=Evento.Tipo.ACCION, texto=hecho)
    except (DisenoNoListoError, PresupuestoNotApprovableError) as exc:
        Evento.objects.create(tarjeta=t, autor=quien, tipo=Evento.Tipo.RECHAZO, texto=f"No se pudo: {exc}"[:500])
        raise NoSePuede(str(exc)) from exc
    except NoSePuede as exc:
        Evento.objects.create(tarjeta=t, autor=quien, tipo=Evento.Tipo.RECHAZO, texto=f"No se pudo: {exc}"[:500])
        raise
    p.refresh_from_db()
    sincronizar(p, autor=quien)
    t.refresh_from_db()
    return hecho


def reasignar(t, persona, user):
    if not puede(user, "equipo.reasignar_tarjeta"):
        raise NoSePuede("Solo Lucas puede cambiar el dueño de una tarjeta.")
    antes = t.dueno
    t.dueno = persona
    t.dueno_manual_en = t.etapa_vista if t.tipo == Tarjeta.Tipo.PEDIDO else ""
    t.save()
    Evento.objects.create(tarjeta=t, autor=nombre_de(user), tipo=Evento.Tipo.DUENO,
                          texto=f"Cambió el dueño: {antes or 'nadie'} → {persona or 'nadie'}")


# ---------------------------------------------------------------- taller

def crear_taller(titulo, user, dueno=None, fecha=None, estado=None, area=""):
    titulo = (titulo or "").strip()
    if not titulo:
        raise NoSePuede("Escribí qué hay que hacer.")
    estado = estado or Tarjeta.EstadoTaller.POR_HACER
    if estado not in Tarjeta.EstadoTaller.values:
        raise NoSePuede("Estado inválido.")
    area = area or ""
    if area and area not in Tarjeta.AreaTaller.values:
        raise NoSePuede("Área inválida.")
    t = Tarjeta(tipo=Tarjeta.Tipo.TALLER, titulo=titulo[:300], estado_taller=estado, area=area,
                dueno=dueno, fecha=fecha, creada_por=nombre_de(user))
    t.save()
    Evento.objects.create(tarjeta=t, autor=nombre_de(user), tipo=Evento.Tipo.ALTA, texto="Tarea creada")
    return t


@transaction.atomic
def unir_a_pedido(t, numero_pedido, user):
    """Una tarea de Taller que en realidad era de un pedido real (pasó con lo traído de Notion): sus comentarios y
    adjuntos pasan a la tarjeta del pedido y la tarea se archiva. Devuelve la tarjeta del pedido."""
    from budgets.models import Presupuesto

    if not (puede(user, "equipo.reasignar_tarjeta") or getattr(user, "is_superuser", False)):
        raise NoSePuede("Solo Lucas (o IT) puede unir una tarea a un pedido.")
    if t.tipo != Tarjeta.Tipo.TALLER or t.archivada_en:
        raise NoSePuede("Solo se une una tarea abierta de Taller y varios.")
    try:
        p = Presupuesto.objects.get(pk=int(str(numero_pedido).strip().lstrip("#")))
    except (ValueError, Presupuesto.DoesNotExist):
        raise NoSePuede("No existe ese pedido. Cargalo primero en Presupuestos y después unilo.")
    destino = sincronizar(p, autor=nombre_de(user))
    if destino is None or destino.archivada_en:
        raise NoSePuede(f"El pedido #{p.pk} no está en el kanban (cancelado o entregado hace tiempo).")
    n_com = Comentario.objects.filter(tarjeta=t).update(tarjeta=destino)
    n_adj = Adjunto.objects.filter(tarjeta=t).update(tarjeta=destino)
    autor = nombre_de(user)
    Evento.objects.create(tarjeta=destino, autor=autor, tipo=Evento.Tipo.TALLER,
                          texto=f"Se le sumó {t.codigo} «{t.titulo[:80]}» de Taller y varios "
                                f"({n_com} comentarios, {n_adj} adjuntos)")
    t.archivada_en = timezone.now()
    t.save(update_fields=["archivada_en", "actualizada"])
    Evento.objects.create(tarjeta=t, autor=autor, tipo=Evento.Tipo.TALLER,
                          texto=f"Era del pedido #{p.pk}: pasó a {destino.codigo} y sale de Taller")
    return destino


def mover_taller(t, estado, user):
    if t.tipo != Tarjeta.Tipo.TALLER or estado not in Tarjeta.EstadoTaller.values:
        raise NoSePuede("Estado inválido.")
    if t.estado_taller == estado:
        return t
    antes = t.get_estado_taller_display()
    t.estado_taller = estado
    t.save()
    Evento.objects.create(tarjeta=t, autor=nombre_de(user), tipo=Evento.Tipo.TALLER,
                          texto=f"{antes} → {t.get_estado_taller_display()}")
    return t


def area_taller(t, area, user):
    """Cambia el área (la columna) de una tarea de Varios. «» = sin área."""
    area = area or ""
    if t.tipo != Tarjeta.Tipo.TALLER or (area and area not in Tarjeta.AreaTaller.values):
        raise NoSePuede("Área inválida.")
    if t.area == area:
        return t
    antes = t.get_area_display() or "Sin área"
    t.area = area
    t.save()
    Evento.objects.create(tarjeta=t, autor=nombre_de(user), tipo=Evento.Tipo.TALLER,
                          texto=f"Área: {antes} → {t.get_area_display() or 'Sin área'}")
    return t


# ---------------------------------------------------------------- comentarios y adjuntos

def comentar(t, texto, user, origen="web"):
    texto = (texto or "").strip()
    if not texto:
        raise NoSePuede("El comentario está vacío.")
    c = Comentario.objects.create(tarjeta=t, autor=nombre_de(user), texto=texto[:5000], origen=origen)
    Evento.objects.create(tarjeta=t, autor=c.autor, tipo=Evento.Tipo.COMENTARIO, texto="Comentó",
                          datos={"comentario": c.pk})
    return c


def adjuntar(t, archivo, user, origen="web"):
    from django.conf import settings

    from . import archivos

    clase, formato = Adjunto.clase_de(archivo.name)
    if not clase:
        raise NoSePuede("Ese tipo de archivo no se acepta: subí fotos (JPG, PNG, WEBP, HEIC) o archivos 3D (STL, 3MF).")
    tam = getattr(archivo, "size", 0) or 0
    if tam > settings.EQUIPO_ADJUNTO_MAX_MB * 1024 * 1024:
        raise NoSePuede(f"El archivo pesa más de {settings.EQUIPO_ADJUNTO_MAX_MB} MB.")
    almacen, ruta = archivos.guardar(t, archivo, clase, formato)
    a = Adjunto.objects.create(tarjeta=t, nombre=archivo.name[:255], clase=clase, formato=formato, bytes=tam,
                               almacen=almacen, ruta=ruta, subido_por=nombre_de(user), origen=origen)
    Evento.objects.create(tarjeta=t, autor=a.subido_por, tipo=Evento.Tipo.ADJUNTO, texto=f"Subió {a.nombre}",
                          datos={"adjunto": a.pk})
    return a


def adjunto_a_papelera(a, user):
    if a.borrado_en:
        return a
    a.borrado_en, a.borrado_por = timezone.now(), nombre_de(user)
    a.save(update_fields=["borrado_en", "borrado_por"])
    Evento.objects.create(tarjeta=a.tarjeta, autor=a.borrado_por, tipo=Evento.Tipo.ADJUNTO,
                          texto=f"Mandó a la papelera {a.nombre}", datos={"adjunto": a.pk})
    return a

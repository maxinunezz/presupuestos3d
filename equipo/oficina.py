"""La oficina de presupuestos3d (07/12/2026): el taller dibujado para la tele, con lo que se fabrica de verdad.

La oficina de Roque muestra QUIÉN trabaja (los agentes); esta muestra QUÉ se fabrica: cada pedido es una caja que
recorre el taller por las mismas etapas del kanban (mostrador → mesa de diseño → estante → impresoras →
post-impresión → listo → puerta), las impresoras con lo que tienen puesto, el filamento que usa la cola y el
pizarrón de «Taller y varios».

Reglas:
  - SIN montos (la tele la ve todo el taller): solo productos, clientes y estados.
  - No calcula nada propio: la etapa y la traba salen de `equipo.etapas.calcular`, igual que el kanban.
  - Filamento: solo el que necesita la cola abierta. Rojo = stock negativo (lo aprobado no alcanza); amarillo = bajo
    su mínimo. Los demás no se pintan (35 de 59 estaban bajo el mínimo y la pantalla quedaría siempre en rojo).
  - Caché de 20 s: la tele pide cada 5 s, la base se consulta como mucho 3 veces por minuto.
"""
import hmac
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.core.cache import cache
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import render
from django.utils import timezone

from . import etapas
from .models import Tarjeta

CACHE_SEG = 20

# Colores por nombre, para filamentos sin color_hex cargado.
COLORES = [("negro", "#222222"), ("blanco", "#f4f4f0"), ("gris", "#9a9a9a"), ("plata", "#c0c4c8"),
           ("rojo", "#d63a3a"), ("bordo", "#7a1f2b"), ("rosa", "#f19cbb"), ("fucsia", "#d6338a"),
           ("naranja", "#ef8a2c"), ("amarillo", "#f5c400"), ("dorado", "#d4a72c"), ("verde", "#3e9b4f"),
           ("celeste", "#7cc4ec"), ("azul", "#2f5fd0"), ("violeta", "#8a5bd6"), ("lila", "#b9a2e8"),
           ("marron", "#7a5233"), ("marrón", "#7a5233"), ("beige", "#e2cfa8"), ("piel", "#f1c9a0"),
           ("transparente", "#dfeef5"), ("natural", "#efe6cf")]


def _autorizado(request):
    if request.user.is_authenticated:
        return True
    token = settings.OFICINA_TOKEN
    return bool(token) and hmac.compare_digest(request.GET.get("k", ""), token)


def _hex(f):
    if f.color_hex and len(f.color_hex) == 7 and f.color_hex.startswith("#"):
        return f.color_hex
    nombre = f.color.lower()
    return next((h for clave, h in COLORES if clave in nombre), "#b8b0a2")


def _pedidos():
    qs = (Tarjeta.objects.filter(tipo=Tarjeta.Tipo.PEDIDO, archivada_en__isnull=True)
          .select_related("presupuesto")
          .prefetch_related("presupuesto__items__producto", "presupuesto__jobs", "presupuesto__pagos"))
    hace = timezone.now() - timedelta(days=etapas.DIAS_ENTREGADO)
    hoy = timezone.localdate()
    out = []
    for t in qs:
        p = t.presupuesto
        est = etapas.calcular(p)
        if est.etapa in ("cancelado", "fuera"):
            continue
        if est.etapa == "entregado" and (p.completed_at or t.actualizada) < hace and not est.traba:
            continue
        fecha = timezone.localtime(p.due_date).date() if p.due_date else None
        out.append({"codigo": t.codigo, "etapa": est.etapa, "titulo": etapas.resumen_items(p),
                    "cliente": "Para stock" if p.para_stock else p.client_name,
                    "traba": est.traba.texto if est.traba else "",
                    "espera": bool(est.traba and est.traba.es_espera),
                    "vencido": bool(fecha and fecha < hoy and est.etapa != "entregado"),
                    "fecha": fecha.isoformat() if fecha else ""})
    out.sort(key=lambda x: x["codigo"])
    return out


def _maquinas():
    from .impresoras import maquinas

    out = []
    for x in maquinas():
        m = x["m"]
        curso = x["en_curso"][0] if x["en_curso"] else None
        out.append({"nombre": m.name, "activa": m.is_active, "multicolor": m.supports_multicolor,
                    "imprimiendo": ({"titulo": curso["titulo"], "hechas": curso["hechas"], "corridas": curso["corridas"],
                                     "pedido": curso["pedido"],
                                     "desde": curso["job"].started_at.isoformat() if curso["job"].started_at else ""}
                                    if curso else None),
                    "cola": len(x["espera"]),
                    "siguiente": x["espera"][0]["titulo"] if x["espera"] else "",
                    "horas": round(float(x["horas_cola"]), 1)})
    return out


def _filamentos():
    from production.models import ProductionJob

    jobs = (ProductionJob.objects.filter(status__in=[ProductionJob.Status.PENDING, ProductionJob.Status.PRINTING])
            .select_related("pieza", "producto")
            .prefetch_related("pieza__filament_lines__filament",
                              "producto__producto_piezas__pieza__filament_lines__filament"))
    usados = {}
    for j in jobs:
        if j.pieza:
            fils = [line.filament for line in j.pieza.filament_lines.all()]
        elif j.producto:
            fils = [f for f, _ in j.producto.aggregated_filament()]
        else:
            fils = []
        for f in fils:
            usados[f.pk] = f
    out = []
    for f in usados.values():
        stock, minimo = float(f.stock_grams), float(f.min_stock)
        estado = "falta" if stock < 0 else ("bajo" if minimo and stock < minimo else "ok")
        out.append({"nombre": f"{f.material_type} {f.color}", "hex": _hex(f), "estado": estado,
                    "nivel": max(0.0, min(1.0, stock / max(minimo * 2, 1000.0)))})
    orden = {"falta": 0, "bajo": 1, "ok": 2}
    out.sort(key=lambda x: (orden[x["estado"]], x["nombre"]))
    return out


def _taller():
    E = Tarjeta.EstadoTaller
    areas = {clave: {"area": str(nombre), "por_hacer": 0, "en_curso": 0, "ideas": 0}
             for clave, nombre in Tarjeta.AreaTaller.choices}
    areas[""] = {"area": "Sin área", "por_hacer": 0, "en_curso": 0, "ideas": 0}
    qs = (Tarjeta.objects.filter(tipo=Tarjeta.Tipo.TALLER, archivada_en__isnull=True)
          .exclude(estado_taller=E.HECHA).values_list("area", "estado_taller"))
    for area, estado in qs:
        fila = areas.get(area or "", areas[""])
        fila[{E.POR_HACER: "por_hacer", E.EN_CURSO: "en_curso", E.IDEA: "ideas"}.get(estado, "por_hacer")] += 1
    return [a for a in areas.values() if a["por_hacer"] or a["en_curso"] or a["ideas"]]


def datos():
    d = cache.get("oficina_p3d")
    if d is None:
        pedidos = _pedidos()
        d = {"pedidos": pedidos, "maquinas": _maquinas(), "filamentos": _filamentos(), "taller": _taller(),
             "etapas": [{"clave": c, "nombre": n} for c, n in etapas.ETAPAS],
             "trabados": sum(1 for p in pedidos if p["traba"] and not p["espera"]),
             "hora": timezone.localtime().isoformat()}
        cache.set("oficina_p3d", d, CACHE_SEG)
    return d


def oficina(request):
    if not _autorizado(request):
        return redirect_to_login(request.get_full_path())
    return render(request, "equipo/oficina.html", {"k": request.GET.get("k", "")})


def datos_json(request):
    if not _autorizado(request):
        return HttpResponseForbidden("Sin permiso")
    return JsonResponse(datos())

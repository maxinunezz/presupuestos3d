"""
Reordena y reagrupa el índice del admin (la barra lateral y el "Inicio").

Por defecto Django ordena las apps y los modelos alfabéticamente, sin
relación con cómo se usa el negocio en el día a día. Acá se reemplaza ese
orden por uno pensado para el flujo real de trabajo:

- Primero "Métricas": los paneles de solo lectura que hoy viven repartidos
  en cada app (Panel de métricas, Panel de ventas, Panel ventas eCommerce,
  Panel de caja, Panel de costos, Panel de gastos) — lo primero que se mira
  al entrar. Panel de métricas/ventas/costos comparten el mismo motor de
  KPIs (budgets.metrics), separado en varias páginas (ventas/cobros; costos
  de producción; inventario/resultado) para no amontonar todo en un único
  dashboard larguísimo. "Panel ventas eCommerce" (proxy de `PedidoOnline`,
  no de `Presupuesto`) queda justo debajo de Panel de ventas: mismo rol de
  dashboard de KPIs que Panel de ventas cumple para los presupuestos a
  medida, pero del canal online, separado porque son dos negocios con datos
  distintos (`Presupuesto` no tiene campo de canal/origen para filtrar
  ecommerce de forma confiable; ver `budgets/ecommerce_metrics.py`). Panel
  de caja (app `caja`, nueva) mide otra cosa —plata real movimiento a
  movimiento, no devengado— pero es igual un dashboard de solo lectura, así
  que vive acá también, justo debajo de Panel ventas eCommerce. Las páginas
  operativas de esa app (Cuentas de caja, Movimientos de caja, donde se
  carga/confirma el libro diario) quedan en su propia sección "Caja",
  aparte. "Tablero de producción" (antes acá) pasó a encabezar la sección
  "Producción", justo arriba de "Cola de producción": es donde se opera el
  día a día de las máquinas, no un panel de KPIs.
- Después las apps de negocio (Producción, Ventas y presupuestos, eCommerce,
  Inventario y compras, Gastos), y dentro de cada una: primero lo operativo
  (lo que se toca seguido), al final los catálogos/configuración (lo que se
  carga una vez y no se vuelve a tocar). Dentro de "Ventas y presupuestos",
  "Ventas" (el panel, antes "Panel de ventas") queda primero —su versión
  para el canal online, "Panel ventas eCommerce", se agrupó en "Métricas"
  junto al resto de los dashboards de solo lectura, no acá—. Después sigue
  "Canales de venta" (antes perdido en la app real "Presupuestos", sin
  relación visible con las ventas) y "Presupuestos"; "Piezas" (mismo caso,
  antes también en "Presupuestos") pasó a quedar justo debajo de "Costeo de
  productos" (antes "Producto"), ya que es el catálogo que consume ese
  costeo. "Pedido online" (antes "Pedidos online pendientes", perdido en
  "Presupuestos") se separó en su propia sección "eCommerce": es el único
  modelo que viene de afuera (3darg-backend) y no del costeo/producción
  propio, así que no encajaba bien agrupado con el resto de "Ventas y
  presupuestos". Ahí mismo vive "Historial ventas eCommerce" (proxy de
  solo lectura sobre el mismo modelo, filtrado a los que ya llegaron a
  `Presupuesto.Status.COMPLETED`): separa "lo que hay que decidir" de "lo
  que ya se resolvió y se imprimió", sin mezclar ambas vistas en un único
  listado — "Panel ventas eCommerce" (en "Métricas") no encaja acá porque es
  un KPI de ventas, no el flujo operativo del pedido.
  Dentro de "Inventario y compras", "Totales de inventario" (antes en
  "Métricas") pasó a encabezar la sección, seguido de "Movimientos de
  stock" (el historial completo) y recién después lo operativo (Compras,
  Filamentos, Agregados y sus categorías), dejando "Ajustes manuales de
  stock" al final por ser lo que menos se toca del día a día. Dentro de
  "Producción", "Herramientas" (bienes de uso que no son impresoras: ej.
  termoformadora, mobiliario) y su categoría editable quedan al final,
  debajo de "Máquinas (impresoras)": se tocan poco y no hacen a la
  actividad principal del negocio.
- Al final "Configuración" (usuarios, grupos, tokens de API): administración
  del sistema, no del negocio.

Se implementa parchando `AdminSite.get_app_list` (en vez de declarar un
`AdminSite` propio) para no tener que tocar ningún `admin.site.register(...)`
existente en el resto del proyecto. `_SECTIONS` es la única fuente de verdad
del orden: cualquier modelo que se registre a futuro y no se agregue ahí
sigue apareciendo igual, agrupado por su app real al final de la lista (ver
`leftovers` abajo), para que nunca quede "perdido" del índice del admin.
"""
from django.contrib.admin.sites import AdminSite
from django.utils.translation import gettext_lazy as _

# Cada sección: (slug para CSS/anclas, título, [(app_label, nombre de la
# clase del modelo), ...]). El orden de las listas define el orden en
# pantalla, tanto de las secciones como de los modelos dentro de cada una.
_SECTIONS = [
    # Orden y nombres del menú pedidos por el dueño (05/12/2026). Los nombres cortos del menú van en NOMBRES.
    ("metricas", _("Métricas"), [
        ("budgets", "Metricas"), ("budgets", "MetricasVentas"), ("budgets", "VentasEcommerce"),
        ("budgets", "PanelCostos"), ("gastos", "PanelGastos"), ("caja", "PanelCaja"), ("budgets", "Socio"),
    ]),
    ("caja", _("Caja"), [("caja", "MovimientoCaja"), ("caja", "CuentaCaja")]),
    ("ventas_presupuestos", _("Ventas y Presupuestos"), [
        ("budgets", "PanelVentas"), ("budgets", "Presupuesto"), ("budgets", "Producto"), ("budgets", "Pieza"),
        ("budgets", "StockProductos"), ("budgets", "StockPiezas"), ("budgets", "Cliente"), ("budgets", "CanalVenta"),
    ]),
    ("ecommerce", _("eCommerce"), [("budgets", "PedidoOnline"), ("budgets", "HistorialPedidoProducido")]),
    ("gastos", _("Gastos"), [
        ("gastos", "Gasto"), ("gastos", "GastoRecurrente"), ("gastos", "TopeGasto"), ("gastos", "CategoriaGasto"),
        ("gastos", "MedioPagoGasto"), ("gastos", "AreaResponsable"),
    ]),
    ("produccion", _("Producción"), [
        ("production", "Tablero"), ("production", "ColaProduccion"), ("production", "ProductionJob"),
        ("production", "Prototipo"), ("production", "Maquina"), ("production", "Herramienta"),
        ("production", "HerramientaCategoria"),
    ]),
    ("inventario_compras", _("Inventario y Compras"), [
        ("inventory", "StockTotals"), ("inventory", "Compra"), ("inventory", "Filament"), ("inventory", "Aggregate"),
        ("inventory", "StockMovement"), ("inventory", "AjusteStock"), ("inventory", "AggregateCategory"),
    ]),
    ("otros", _("Otros"), [("moneda", "Cotizacion")]),
    # Roque AI (en el menú propio, no acá): los «Registros de Roque» se muestran como Roque AI → Presupuestos
    ("roque", _("Roque AI"), [("budgets", "RegistroAgente")]),
    ("configuracion", _("Configuración"), [("auth", "Group"), ("auth", "User"), ("authtoken", "TokenProxy")]),
]

# Nombre corto de cada modelo en el menú y en el índice (05/12/2026). La pantalla de cada uno conserva su título.
NOMBRES = {
    ("budgets", "Metricas"): _("General"), ("budgets", "MetricasVentas"): _("Ventas"),
    ("budgets", "VentasEcommerce"): _("eCommerce"), ("budgets", "PanelCostos"): _("Costos"),
    ("gastos", "PanelGastos"): _("Gastos"), ("caja", "PanelCaja"): _("Caja"),
    ("caja", "MovimientoCaja"): _("Movimientos"), ("caja", "CuentaCaja"): _("Cuentas"),
    ("budgets", "Cliente"): _("Registro de clientes"),
    ("budgets", "PedidoOnline"): _("Pedidos"), ("budgets", "HistorialPedidoProducido"): _("Historial de ventas"),
    ("gastos", "TopeGasto"): _("Topes de gasto"),
    ("production", "Maquina"): _("Maquinaria"), ("production", "HerramientaCategoria"): _("Categorías de herramientas"),
    ("inventory", "AggregateCategory"): _("Categorías de agregados"),
    ("budgets", "RegistroAgente"): _("Presupuestos"),
}


def _get_app_list(self, request, app_label=None):
    app_dict = self._build_app_dict(request, app_label)

    by_key = {}
    for app in app_dict.values():
        for model in app["models"]:
            by_key[(app["app_label"], model["object_name"])] = model

    used_keys = set()
    app_list = []
    for slug, title, keys in _SECTIONS:
        models = [{**by_key[key], "name": NOMBRES.get(key, by_key[key]["name"]), "object_name": key[1]}
                  for key in keys if key in by_key]
        if models:
            used_keys.update(key for key in keys if key in by_key)
            app_list.append(
                {
                    "name": title,
                    "app_label": slug,
                    # "#" no puede matchear ningún request.path real, así
                    # que esta sección "sintética" (junta modelos de varias
                    # apps distintas) nunca queda marcada como current-app
                    # por error; ver admin/app_list.html de Django.
                    "app_url": "#",
                    "has_module_perms": True,
                    "models": models,
                }
            )

    leftovers = {}
    for app in app_dict.values():
        remaining = [
            model
            for model in app["models"]
            if (app["app_label"], model["object_name"]) not in used_keys
        ]
        if remaining:
            leftover_app = dict(app)
            leftover_app["models"] = remaining
            leftovers[app["app_label"]] = leftover_app
    app_list.extend(sorted(leftovers.values(), key=lambda app: app["name"]))

    return app_list


def patch_admin_site():
    AdminSite.get_app_list = _get_app_list

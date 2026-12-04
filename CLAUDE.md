# CLAUDE.md

Contexto del proyecto para Claude. Leé esto antes de tocar nada.

## Qué es

Backend de gestión de **3darg**, un negocio de impresión 3D multi-marca en
Argentina. Es una app **Django** que centraliza el costeo de productos, los
presupuestos a clientes, el inventario (filamentos y agregados), las compras de
insumos, la cola de producción de las impresoras y un panel de métricas.

**Casi todo se opera desde el Django admin**, no desde una API. La API REST solo
expone recursos de inventario para un futuro front en Next.js (que corre aparte).

El dueño (usuario) escribe y prefiere las respuestas en **español (Argentina)**.
Construye la web él mismo; no es programador full-time, así que el código y los
mensajes del admin priorizan claridad.

## Stack

- **Python 3.12**, **Django 6.0.6**, **Django REST Framework 3.17**.
- **SQLite** en local (`db.sqlite3`); **Postgres en Railway** en producción vía
  `DATABASE_URL` (migrado desde Neon el 2026-10-08 — ver "Deploy en producción"
  abajo).
- **whitenoise** sirve los estáticos (storage con manifest comprimido).
- **xhtml2pdf (pisa)** para PDFs. **openpyxl** para export a Excel.
  **Chart.js** (servido local, no CDN) para los gráficos del admin.
- Deploy del servicio web en **Railway** (`presupuestos3d-web`, Dockerfile +
  gunicorn, desde el 2026-10-13 — ver "Deploy en producción" abajo), en el
  mismo proyecto Railway que la Postgres (red interna, sin la latencia del
  proxy público). **Vercel** (serverless, `presupuestos3d.vercel.app`) sigue
  desplegando en cada push y queda como respaldo funcional (mismo código,
  misma base), pero ya no es la URL de uso diario. `DEBUG=0` en prod en
  ambos; `ALLOWED_HOSTS`/`CSRF_TRUSTED_ORIGINS` por env var (`.up.railway.app`
  en Railway, `.vercel.app` en Vercel). El build debe correr `collectstatic`
  en los dos.

## Deploy en producción

El servicio web corre en **Railway** (proyecto `presupuestos3d`, servicio
`presupuestos3d-web`, Dockerfile + gunicorn) desde el **2026-10-13**, en el
mismo proyecto que la base de datos — ver subsección de abajo. **Vercel**
(`maxinunezzs-projects/presupuestos3d`, dominio `presupuestos3d.vercel.app`)
sigue desplegando en cada push (el `Dockerfile` no interfiere con su build
nativo de Python) y queda como respaldo funcional, pero ya no es la URL de
uso diario — mismo criterio que "Neon queda como respaldo histórico" más
abajo.

### Migración del servicio web: Vercel → Railway (2026-10-13)

Motivo: Vercel (`iad1`, US East) consultaba la Postgres de Railway
(`us-west2`) por el proxy TCP público, con ~294ms de latencia por *round
trip* — cada página que dispara varias queries lo sufre multiplicado
(Panel de métricas: ~12.6s; Panel de costos: ~12.1s; listado de Productos:
~4.5s). Mover el servicio web al mismo proyecto Railway que la base permite
usar la red interna (`<servicio>.railway.internal`, sub-milisegundo) en vez
del proxy público. Medido después del corte: Panel de métricas 12.6s→0.96s,
Panel de costos 12.1s→1.3s, listado de Productos 4.5s→1.4s.

- **URL de producción**: `https://presupuestos3d-web-production.up.railway.app`
  (dominio gratuito `*.up.railway.app` generado con `railway domain`). No hay
  un dominio propio comprado para presupuestos3d (a diferencia de `3darg.com`)
  — `presupuestos3d.vercel.app` siempre fue el dominio gratuito de Vercel, así
  que no hay DNS propio para redirigir a Railway; se optó por promover
  directamente la URL gratuita de Railway en vez de comprar un dominio o armar
  un puente de redirección.
- **`Dockerfile` + `start-server.sh`**: mismo patrón que `3darg-backend`
  (`python:3.12-slim`, `gunicorn`, espera a Postgres por TCP antes de migrar).
  Un detalle propio de este repo (no aplica a `3darg-backend`, que comitea
  `staticfiles/`): `staticfiles/`/`media/` están en `.gitignore`, así que no
  existen después del `COPY --chown=appuser:appuser . .`; y como `/app` lo
  crea `WORKDIR` mientras el build todavía corre como `root` (antes del
  `useradd`), `COPY --chown` no alcanza a darle permiso de escritura a
  `appuser` sobre el directorio padre. Sin el `RUN mkdir -p /app/staticfiles
  /app/media && chown -R appuser:appuser /app` explícito antes del `COPY`,
  `collectstatic` tira `PermissionError` en el primer deploy.
- **Variables de entorno** del servicio `presupuestos3d-web` (seteadas con
  `railway variable set`, no hardcodeadas): `DATABASE_URL` por referencia de
  servicio (`${{Postgres-rpE9.DATABASE_URL}}`, resuelve solo y queda
  sincronizada si cambia del lado de la Postgres), `SECRET_KEY` (generada
  nueva, propia de este servicio), `DEBUG=0`, `ALLOWED_HOSTS=.up.railway.app`,
  `CSRF_TRUSTED_ORIGINS=https://*.up.railway.app`.
- **Verificación end-to-end** hecha a mano contra la URL real (no solo con el
  test client local): navegación y render del admin, generación de PDF
  (xhtml2pdf) y Excel (openpyxl), estáticos servidos por whitenoise, y el
  flujo de escritura completo (sesión autenticada + CSRF + POST + commit en
  la DB real de Railway) con un alta/baja de prueba sobre `Socio`, limpiada
  después.
- **`3darg-backend` repuntado a la URL de Railway**: `3darg-backend` (otro
  repo/proyecto Railway, servicio `web`) tenía `PRESUPUESTOS3D_API_URL`
  apuntando a `https://presupuestos3d.vercel.app` (lo usa
  `orders/signals.py` para avisar `POST /api/pedidos-online/` cuando una
  venta online se confirma). Se actualizó a
  `https://presupuestos3d-web-production.up.railway.app` vía `railway
  variable set` + redeploy de ese servicio, así el aviso viaja directo a
  Railway en vez de rebotar por Vercel.
- **Variables que estaban solo en Vercel, faltaban en Railway** (detectadas
  comparando `vercel env ls production` contra `railway variables --service
  presupuestos3d-web`, y copiadas con `railway variable set` + redeploy):
  `API_3DARG_URL`/`API_3DARG_TOKEN` (sync de costeo → ecommerce, ver
  `config/api_3darg.py` arriba) y los cuatro `SLACK_WEBHOOK_*` (avisos de
  diseño listo/trabajo impreso/imprimiendo/pedido completado). El token de
  `API_3DARG_TOKEN` se regeneró consultando directo la Postgres de
  `3darg-backend` (`railway ssh --service web`, token ya existente del
  usuario `integracion_presupuestos3d`) en vez de adivinarlo; los
  `SLACK_WEBHOOK_*` se tomaron de `.env.local` (gitignored); el dueño
  confirmó que el negocio usa **el mismo canal de Slack** para avisos
  locales y de producción, así que no hace falta separarlos.
  Sin esto, Railway corría con estas integraciones apagadas (silenciosamente,
  por el patrón "vacío = no-op") aunque ya fuera la URL de uso diario.

### Migración de base de datos: Neon → Railway Postgres (2026-10-08)

La base de datos se migró de **Neon a Railway Postgres** el 2026-10-08
(motivo: unificar infra con `3darg-backend`, que también vive en Railway).

- Proyecto Railway `presupuestos3d`, servicio Postgres (`postgres-ssl` como
  template, igual que `3darg-backend`). A diferencia de ese otro proyecto,
  este Postgres **sí tiene un TCP proxy público habilitado**
  (`railway tcp-proxy create --port 5432`), porque hasta el 2026-10-13 era el
  único camino posible: Vercel está fuera de la red privada de Railway y no
  puede usar el host interno. Hoy ese proxy lo sigue usando el Vercel de
  respaldo (`DATABASE_URL` ahí apunta al endpoint público,
  `*.proxy.rlwy.net:<puerto>`); el servicio web nuevo en Railway
  (`presupuestos3d-web`) usa la referencia interna
  (`${{Postgres-rpE9.DATABASE_URL}}`, resuelve a `railway.internal`) y no
  pasa por el proxy.
- Migración ejecutada con `pg_dump`/`pg_restore` (no `dumpdata`/`loaddata`:
  más simple para una DB completa, sin preocuparse por FKs entre apps),
  verificada fila por fila contra Neon antes y después del corte final
  (cero mismatches en las 41 tablas).
- `DATABASE_URL` en Vercel repuntado de Neon a Railway vía
  `vercel env rm/add DATABASE_URL production` + `vercel redeploy
  <último-deploy> --target production` (preferido sobre `vercel --prod`
  desde el checkout local, que buildearía con archivos sueltos del working
  directory en vez del commit real).
- **Neon queda como respaldo histórico, ya no es la fuente de verdad** — no
  se borró, pero la app en producción ya no lee ni escribe ahí.
- `.env.production.local` (local, gitignored) guarda el `DATABASE_URL` de
  Neon para scripts de verificación/comparación puntuales. ⚠️ Su valor trae
  un `&` sin comillas en el query string (`...require&channel_binding=require`)
  — hacer `source` de este archivo en bash falla silenciosamente (el `&`
  backgroundea la asignación, la variable nunca queda exportada). Extraer el
  valor con `grep '^DATABASE_URL=' .env.production.local | cut -d= -f2-` en
  vez de `source`.

## Cómo correr (IMPORTANTE)

`python` no está en el PATH global y el `activate` falla si no estás primero en
la carpeta del proyecto. Siempre:

```bash
cd /home/pmaximiliano/presupuestos3d && source venv/bin/activate
python manage.py runserver 8001     # corre en el puerto 8001
python manage.py check
python manage.py makemigrations
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py shell -c "..."     # para probar lógica
```

## Estructura

```
config/          # proyecto Django (settings, urls, api_urls, wsgi/asgi)
inventory/       # filamentos, agregados, stock, movimientos, compras
budgets/         # costeo de productos, presupuestos, PDF cliente, métricas
production/      # máquinas, trabajos de impresión, scheduler, tableros
templates/       # templates a nivel proyecto (override de admin/base_site.html)
scripts/         # generar_instructivo.py (PDF manual del admin, standalone)
staticfiles/     # salida de collectstatic (artefacto)
media/           # uploads locales (.3mf/gcode) — efímero en prod
```

## Apps y modelos

### inventory
- **Filament**: pool de filamento (marca + tipo + color). Campos: `brand`,
  `material_type` (PLA/PETG/ABS/TPU/ASA/NYLON/OTHER), `color`, `cost_per_kg`,
  `stock_grams`, `min_stock`. Props: `cost_per_gram`, `is_low_stock`.
  ⚠️ No tiene campo `name` (es brand/material_type/color).
- **Aggregate**: insumos no-filamento (herrajes, packaging, etc.). `cost_per_unit`,
  `stock_quantity`, `min_stock`, `unit` (UNIT/PAIR/METER/GRAM).
- **StockMovement**: historial de stock. `reason` (PURCHASE/BUDGET_APPROVED/
  PRODUCTION/MANUAL_ADJUSTMENT/REPRINT_FAILURE). CheckConstraint:
  exactamente uno de {filament, aggregate} no-nulo. FKs `on_delete=PROTECT`.
- **Compra** + **CompraLine**: orden de compra; al `confirm()` suma stock,
  actualiza precios y registra movimientos. Idempotente (solo desde DRAFT).
- Proxies de admin: **StockTotals** (página "Totales de inventario"),
  **AjusteStock** (ajuste manual de stock).

### budgets
- **Producto**: costeo de un producto que se compone de **Piezas**. Los gramos
  de filamento y las horas de máquina viven en cada **Pieza** (el producto suma
  las piezas para sus totales). El producto define máquina ($/h), merma, mano de
  obra (post-proceso, por producto), agregados (por producto) y margen.
  `is_multicolor` / `needs_ams` (alguna pieza con AMS) → solo máquinas con AMS.
  `priority`: **ya no ordena la cola** (desde 27/11/2026 la prioridad es del
  CLIENTE, ver `Cliente` y "Circuito venta → diseño → producción" abajo). El campo
  sigue en la tabla pero salió del admin.
  Props: `total_filament_grams`, `total_machine_hours`, `material_cost`,
  `aggregate_cost`, `machine_cost`, `labor_cost`, `unit_cost`, `unit_price`,
  `aggregated_filament()`.
- **Pieza**: ítem de **catálogo reutilizable entre Productos** (ej. una base
  de llavero que se reimprime igual para 10 diseños distintos) — ya NO tiene
  FK a un `Producto` único. Campos "por corrida de gcode" (no dependen de qué
  producto la usa): `pieces_per_gcode` (cuántas salen por corrida),
  `print_time_minutes` (minutos de máquina por corrida), `requires_ams` (auto
  si >1 línea de filamento), `stock_quantity` (unidades ya impresas — pool
  **compartido**: sirve para cualquier producto que use la pieza). Props
  "por corrida": `filament_grams_per_run`, `machine_hours_per_run`,
  `material_cost_per_run`.
- **ProductoPieza**: cuántas unidades de una `Pieza` lleva UN `Producto`
  puntual (`units_needed`, `order`) — reemplaza al viejo `Pieza.units_needed`,
  porque ese número es "por producto" (la misma pieza puede llevar 3 unidades
  en un producto y 1 sola en otro), no "por pieza". FK `pieza` con
  `on_delete=PROTECT` (no se puede borrar una Pieza todavía usada por algún
  producto); FK `producto` con `CASCADE`. `UniqueConstraint(producto, pieza)`.
  Props "por producto" (dependen de `units_needed`): `gcode_runs =
  ceil(units_needed/ppg)`, `filament_grams`, `machine_hours`, `material_cost`
  (y variantes `_avg`) — multiplican los valores "por corrida" de `Pieza` por
  las corridas que hacen falta para ESTE producto.
- En el admin: el inline de Piezas dentro de `Producto` usa
  `autocomplete_fields` sobre `pieza` — buscás una pieza ya cargada por
  nombre (con el ícono "+" nativo de Django al lado para crear una nueva sin
  salir del producto) en vez de estar obligado a crear una pieza de cero cada
  vez. "Piezas" es un catálogo visible en el menú principal, con columna
  "Usada en" (qué productos la usan) y un inline de solo lectura con el mismo
  detalle.
- **PiezaFilamentLine** (`grams_used` por corrida, `unit_cost` congelado) /
  **ProductoAggregateLine** (`quantity`, `unit_cost` congelado).
  `stock_quantity` / `min_stock`: **stock de productos terminados** (armados,
  listos para entregar sin imprimir). Props `is_low_stock` / `stock_to_make`.
- Proxy de admin: **StockPiezas** (página "Stock de piezas") y **StockProductos**
  (página "Stock de productos terminados": stock de armados vs. mínimo).
- **Presupuesto**: cotización a un cliente. `status` (DRAFT/SENT/APPROVED/
  IN_PRODUCTION/POST_PRINT/READY/COMPLETED/CANCELLED — COMPLETED se muestra como
  «Entregado»), `fixed_cost`, fechas por estado
  (`sent_at`, `approved_at`, `production_started_at`, `production_finished_at`,
  `completed_at`), `due_date`. Props: `items_total`, `subtotal`, `total`,
  `total_pieces`, `total_print_hours`, `estimated_delivery`.
  - `approve()`: pasa a APPROVED, setea `approved_at`, descuenta inventario y
    genera la cola. **Descuenta stock AL APROBAR** (ver "Piezas y stock" abajo).
    Devuelve `{"from_stock": [...], "shortages": [...]}`. Idempotente vía
    `stock_provisioned`.
- **PresupuestoItem**: línea de presupuesto. `quantity`, `unit_price` (congelado
  al guardar). Props: `effective_unit_price`, `line_total`, `line_cost` (costo
  promedio de la línea), `line_profit` (beneficio de la línea).
  `Presupuesto.profit_total` suma el `line_profit` de todas las líneas + el
  `fixed_cost` del pedido (ganancia pura, sin costo de producción asociado).
- `Presupuesto.medio_pago` incluye **Ualá** (fintech/billetera usada seguido
  por el negocio) como choice propio, además de Efectivo/Transferencia/Mercado
  Pago/Tarjeta/Otro.
- Proxy de admin: **PanelVentas** ("Ventas", dentro de "Ventas y presupuestos",
  justo arriba de "Presupuestos"), pensado para reemplazar
  la planilla de ventas en Excel: un pedido aprobado por fila con producto,
  cantidad, precio unitario y fecha/mes (si el pedido tiene un solo producto,
  que es el caso más común, muestra ese ítem puntual; con varios productos los
  resume como "N productos" y suma cantidades/costos de todos). Beneficio y
  desglose de costos (Material, Mano de obra, Máquina, Extras/agregados) salen
  de las properties de `Producto`/`PresupuestoItem` ya existentes, sumadas por
  todos los ítems del pedido — no hay campos nuevos, es solo presentación.
  Estado de cobro y método de pago siguen editables desde el listado. Arriba
  del listado muestra un resumen de **Cobros** (cobrado/pendiente, por estado
  de cobro y por método de pago, sobre los pedidos listados según los filtros
  aplicados) — se movió ahí desde el Panel de ventas de Métricas, porque el
  estado de cobro y el método de pago se cargan justo en esta página.
- Proxy de admin: **Metricas** ("Panel de métricas": resultado + margen % +
  valor del inventario + distribución de ingresos entre socios, ver abajo),
  **MetricasVentas** ("Panel de ventas": enfoque puramente comercial
  —volumen y eficiencia de ventas, sin costos de producción ni rentabilidad—,
  separado de Métricas para no amontonar todo en un único dashboard
  larguísimo — ver abajo) y **PanelCostos** ("Panel de costos": composición
  del costo de producción e inventario/compras — ver abajo).
- **Socio**: un socio del negocio (`name`, `percentage` 0-100, `is_active`,
  `order`). CRUD normal en el admin (no es un proxy de solo lectura), sección
  "Métricas". Alimenta la "Distribución de ingresos" del Panel de métricas:
  cada socio activo se lleva `percentage`% del `beneficio_neto` del período
  actual. Reparto simple — no acumula entre períodos ni lleva cuenta
  corriente de retiros/aportes por socio.
- **PedidoOnline**: aviso de una venta confirmada en la tienda online
  (3darg-backend, cualquier sub-marca). Lo crea únicamente la API
  (`POST /api/pedidos-online/`, solo alta, `has_add_permission=False` en el
  admin) cuando una `Order` pasa a `PAID` del otro lado — ver
  `orders/signals.py::_notify_presupuestos3d` en 3darg-backend. Guarda
  `external_reference` (único, idempotente ante reintentos), `brand_slug`/
  `brand_name`, `customer_email`, `items` (snapshot producto/cantidad/precio),
  `total_amount`, `currency`, `order_created_at`, `raw_payload`. Campos
  `revisado` (bool) y `presupuesto` (FK opcional a `Presupuesto`) son lo único
  editable desde el admin — para que el dueño lo marque una vez que lo cargó a
  mano. **A propósito no genera `Presupuesto` ni descuenta inventario ni
  encola producción solo** — es un aviso para revisar y aprobar, no un
  disparador automático.
- **CanalVenta** + **ProductoCanalPrecio**: informan, en la pantalla de
  costeo de cada `Producto`, cuánto le queda de ganancia neta vendiendo en
  cada canal (hoy: Mercado Libre y la página web propia) una vez descontados
  los gastos propios de venderlo ahí. `CanalVenta` (CRUD normal, admin
  propio) define el costo típico del canal: `comision_percent`, `costo_fijo`
  ("Cargo fijo por venta (default)" — ver `CanalCargoFijoTramo` abajo),
  `costo_envio` (promedio que asume el vendedor), `otros_costos_percent`
  (impuestos/pasarela de pago), `is_active`, `order`.
  **`CanalCargoFijoTramo`** (inline dentro de `CanalVentaAdmin`, FK a
  `CanalVenta`, campos `precio_desde`/`precio_hasta`/`cargo_fijo`) resuelve
  el cargo fijo escalonado por precio de Mercado Libre sin tocar nada por
  producto: `CanalVenta.cargo_fijo_para_precio(precio)` busca el tramo cuyo
  rango `[precio_desde, precio_hasta)` contiene el precio (`precio_hasta`
  vacío = sin techo, último tramo) y devuelve su `cargo_fijo`; si no hay
  tramos cargados para el canal, o el precio no cae en ninguno, cae al
  `costo_fijo` plano de siempre (cero cambios de comportamiento hasta que el
  dueño cargue tramos reales — arrancan vacíos a propósito, igual que
  `CanalVenta` arrancó en 0).
  `ProductoCanalPrecio` (inline "Gastos de venta y precio por canal" dentro
  de `ProductoAdmin`, debajo de las Piezas/Agregados) es la línea por
  producto × canal: deja pisar, para ESE producto en ESE canal, el
  `sale_price` (si se deja vacío, usa `Producto.sale_price`),
  `costo_envio_override`, `comision_override`, `costo_fijo_override` y
  `otros_costos_override` (los cuatro últimos: vacío = usa el valor
  resuelto del `CanalVenta` — para `costo_fijo_efectivo` eso ya incluye el
  cálculo por tramos). Pensado para excepciones puntuales que los tramos NO
  cubren (ej: una publicación de ML con un plan de cuotas distinto al
  habitual) — **no hace falta tocar nada por default**, todo producto nuevo
  arranca usando los tramos/promedios del canal sin que el dueño tenga que
  cargar nada fila por fila. Props calculadas (dinero = `@property`, no
  columna, mismo criterio que el resto): `precio_efectivo`,
  `costo_envio_efectivo`, `comision_efectiva`, `costo_fijo_efectivo`,
  `otros_costos_efectivos`, `gasto_comision`, `gasto_otros_costos`,
  `gastos_de_venta` (total), `ganancia_neta` (sobre `unit_cost_avg` del
  producto) y `margen_neto_percent` — cada `_efectivo` resuelve "el override
  del producto si existe, si no el valor (resuelto) del `CanalVenta`" (mismo
  patrón para los cuatro, `costo_fijo_efectivo` es el único que además
  consulta tramos antes de caer al plano). Las filas se crean solas, no hace
  falta cargarlas a mano: al guardar un `Producto` nuevo se crea una fila por cada `CanalVenta`
  activo (`Producto.save()`), y al dar de alta un canal nuevo se hace
  backfill de todos los productos activos que ya existían
  (`CanalVenta.save()`). `ProductoAdmin` también muestra el `pk` del
  producto como campo de solo lectura ("ID interno") arriba de todo, para
  tenerlo a mano al cargar el producto en Mercado Libre o donde haga falta.
  Migración `0038_seed_canales_venta` sembró "Mercado Libre" y "Página Web"
  (costos en 0 — el dueño carga los reales desde el admin de `CanalVenta`);
  migración `0042_agregar_overrides_comision_cargo_fijo_otros_costos` sumó
  los tres overrides nuevos (comisión, cargo fijo, otros costos) al patrón
  que ya existía para `costo_envio_override`; migración
  `0043_agregar_tramos_cargo_fijo` creó `CanalCargoFijoTramo` (sin seed —
  el dueño carga los tramos reales de su cuenta de ML desde el admin).
- **`Producto.sku`**: CharField opcional (`unique=True, null=True, blank=True`
  — `null=True` a propósito, para que varios productos sin SKU cargado
  todavía no choquen entre sí por la unicidad). Es el mismo código que usa
  `Product.sku` en el backend de la página web (`3darg-backend`) y el mismo
  que se manda a Mercado Libre como atributo `SELLER_SKU` (ver
  `mercadolibre/services.py` en ese repo) — cargarlo acá a mano es lo que
  permite, a futuro, matchear una venta/publicación de cualquiera de los
  otros dos sistemas contra su costeo acá sin depender de que el nombre del
  producto coincida letra por letra.
  Formato (definido del lado de la web, `Product.generate_sku()`):
  `MARCA-CATEGORIA-NNNNNN[-VARIANTE]`, ej. `LUMY-COR-000037` o
  `MSL-ARO-000401-VERDE-M` si el producto tiene color/tamaño cargados ahí
  (solo informativos, no son variantes con stock propio). El código de
  marca/categoría es fijo una vez asignado — no cambia aunque el producto
  se recategorice después.
  Visible en `list_display`/`search_fields` y en el primer fieldset de
  `ProductoAdmin`, al lado del nombre. Hoy es solo informativo: no hay
  ningún proceso automático en este repo que lo complete ni que lo
  sincronice — es el dueño quien copia el SKU real al cargar el costeo.
- **Sync de costeo → ecommerce** (`es_producto_ecommerce`, `ecommerce_template_name`,
  `sale_price`, `weight_kg`/`length_cm`/`width_cm`/`height_cm`): checkbox + campos
  para que un `Producto` que representa un **presupuesto de costeo compartido**
  por muchos diseños (no un diseño puntual — ej. "Cortante mediano", el mismo
  precio/medidas aplica a Halloween, Navidad, etc.) empuje su precio y medidas
  hacia `3darg-backend`, que las propaga a todas las `ProductVariant` de
  catálogo ya vinculadas a ese presupuesto (y las vuelve a publicar en Mercado
  Libre si corresponde). Reemplaza al mecanismo viejo por `cutter_size`
  (enum fijo de 5 tamaños) — `ecommerce_template_name` es texto libre, sin
  límite de cantidad ni valores predefinidos.
  - `ecommerce_template_name` (CharField libre): nombre a mostrar del
    `CostTemplate` del lado de `3darg-backend` — puramente descriptivo, se
    puede renombrar en cualquier momento sin romper el vínculo ya armado allá
    (ver `external_ref` abajo).
  - `Producto.clean()` exige `ecommerce_template_name` si `es_producto_ecommerce`
    está tildado (si no, `sync_costeo_ecommerce()` no tendría nombre para
    mostrar del lado de 3darg-backend).
  - `Producto.save()` dispara `config/api_3darg.py::sync_costeo_ecommerce(self)`
    al final (después del aviso de Slack de "diseño listo"), y guarda el
    resultado en `self.sync_result` (atributo transitorio, NO es un campo de
    DB) para que `ProductoAdmin.save_model()` muestre feedback inmediato
    (`message_user`): cuántas variantes se actualizaron, cuántas se volvieron
    a publicar en Mercado Libre, y el detalle de cualquier error de ML por SKU.
  - **A propósito NO manda `category`/`subcategory`/`sku`/`ml_category_id`** —
    son del diseño puntual, no del presupuesto compartido; pisarlos en bloque
    rompería el catálogo. Solo viajan precio y medidas físicas, que sí son
    iguales para todos los diseños que comparten el mismo presupuesto.
  - `config/api_3darg.py::sync_costeo_ecommerce()`: `POST` a
    `{API_3DARG_URL}/api/products/costeo-sync/` con
    `{"external_ref": f"presupuestos3d:{producto.pk}", "nombre":
    producto.ecommerce_template_name, "sale_price": ...}` (+ medidas si están
    cargadas) y `Authorization: Token {API_3DARG_TOKEN}` (token del usuario
    staff `integracion_presupuestos3d` en `3darg-backend`). **`external_ref`,
    no el nombre, es la clave real de upsert** del `CostTemplate` allá — se
    arma a partir del `pk` de este `Producto`, así que renombrar
    `ecommerce_template_name` después no rompe el link ya hecho ni duplica el
    template. Mismo criterio "vacío = apagado, nunca rompe el guardado" que
    `config/zapier.py`/`config/slack.py`: sin
    `API_3DARG_URL`/`API_3DARG_TOKEN` configurados, o ante cualquier error de
    red/API, no hace nada más que loguearlo.
  - **El sync NUNCA crea productos de catálogo nuevos** y, si el `CostTemplate`
    recién se creó (primer sync de un presupuesto nuevo), no actualiza ninguna
    variante hasta que alguien lo vincule a mano del otro lado — ver
    `3darg-backend/CLAUDE.md` → "Integración inversa: sync de costeo →
    ecommerce" para el detalle del endpoint receptor y de esa vinculación
    manual (`ProductVariant.cost_template`, acción "Asignar template de costo").

### production
- **Maquina**: una impresora. `is_active`, `supports_multicolor` (la Bambu Lab
  con AMS sí, la Ender no). `cost_per_hour` (costo horario manual, se carga en
  alta/edición) y `total_hours_printed` (horas impresas acumuladas, de solo
  lectura). Prop `accumulated_depreciation` = horas impresas × costo por hora.
  `recalc_printed_hours()` recalcula desde cero sumando las horas de los
  trabajos DONE de la máquina; se dispara al marcar un trabajo como Impreso.
- **ProductionJob**: una **pieza** (campo `pieza`; `producto` queda de contexto)
  de un presupuesto en la cola de una máquina. `quantity` = unidades a imprimir.
  `status` (PENDING/PRINTING/DONE/CANCELLED), `order`, `machine`,
  `estimated_start/estimated_print_end` (snapshot del scheduler), `started_at`,
  `finished_at`, `stock_consumed`, `surplus_added`. Props: `gcode_runs`,
  `units_printed`, `surplus_units`, `print_hours`, `is_open`,
  `requires_multicolor`. `consume_stock()` descuenta el filamento (al aprobar);
  `register_surplus()` suma la sobrante al stock de la pieza (al imprimir).
  Trabajos viejos sin `pieza` siguen el modo anterior (a nivel producto).
- **HistorialImpresion**: registro histórico (snapshot) de un trabajo de una
  máquina. Lo crea automáticamente `ProductionJob.register_history(estado=...)`
  en dos momentos: al marcar un trabajo como **Impreso** (estado `IMPRESO`) y al
  **cancelarlo** (estado `CANCELADO`). Cubre todos los caminos: cambiar el estado
  del trabajo en `ProductionJobAdmin`, editarlo desde el inline de trabajos del
  Presupuesto (`PresupuestoAdmin.save_related`), y cancelar el pedido entero
  (`Presupuesto.cancel()` vía dropdown o acción masiva).
  Idempotente vía flag `history_added`; se resetea en `mark_obsolete()` para que
  la reimpresión vuelva a registrarse. Guarda copia de `titulo` (de
  `history_title()`), `cantidad`, `horas_impresion`, `estado` y `finalizado_el`,
  más FKs a `maquina` (CASCADE) y `presupuesto` (SET_NULL), así el historial
  sobrevive a cambios/borrados del trabajo. No registra trabajos sin máquina
  asignada. Se muestra como inline de solo lectura (`HistorialImpresionInline`)
  dentro de cada Máquina, ordenado por fecha descendente.
- Proxies de admin: **ColaProduccion** (tablero por máquina) y **Tablero**
  (panel general: qué se imprime, próximas entregas, qué comprar).

### gastos
Gastos **operativos / de estructura** del negocio (NO costos de producción ni
compras de insumos, que van por inventory). Sirve para el resultado operativo.
- **Gasto**: una erogación real con `fecha`. `categoria` (Administración /
  Comercialización / Suscripciones / IT / Otro), `tipo` (Operativo/Extraordinario,
  default Operativo — ver abajo), `concepto`, `monto`, `proveedor`,
  `medio_pago`, `es_recurrente` + `periodicidad` (Único/Mensual/Anual), `notas`.
  Prop `monthly_equivalent` (Mensual→monto, Anual→monto/12, no recurrente→0) para
  el run-rate. Se carga un Gasto por cada pago real (modelo basado en eventos).
- **TopeGasto**: tope (presupuesto) mensual por categoría (única por categoría).
- Proxy de admin: **PanelGastos** ("Panel de gastos"), página de solo lectura con
  **filtro por mes y año** (selector; mes 0 = todo el año). Muestra: total y
  desglose por categoría (tabla + torta, todos los tipos), evolución mensual
  (barras), comparativo vs período anterior (variación %), compromiso mensual
  recurrente (run-rate + proyección anual), **resultado operativo** (ventas
  aprobadas del período − gastos **operativos**, y gastos operativos/ventas %,
  con el resultado final informativo si hay extraordinarios), **gastos
  extraordinarios** (tabla aparte, informativo), control de **topes** por
  categoría, y acumulado anual + promedio mensual. Export a Excel (openpyxl, 6
  hojas). Lógica en `gastos/metrics.py`; ventas vienen de `Presupuesto.total`
  por `approved_at`.
- **Operativo vs. extraordinario** (`Gasto.tipo`): un gasto EXTRAORDINARIO es
  puntual y no representativo del negocio (viaje, imprevisto) — se carga igual
  como Gasto pero queda afuera del "resultado operativo vs ventas" del Panel de
  gastos y del `beneficio_neto` de Métricas, para que no distorsione la lectura
  de salud operativa. `gastos_operativos_total()`/`gastos_extraordinarios_total()`
  en `gastos/metrics.py` son los puntos de entrada; `budgets/metrics.py` los usa
  para `beneficio_neto` (solo operativos) y `beneficio_neto_final` (todos, para
  transparencia). Es independiente de `es_recurrente`. El total general
  (`total_gastos`, evolución, categorías, acumulado anual) sigue sumando TODOS
  los tipos: es la salida de caja real.

## Conceptos clave / reglas de negocio

- **Circuito venta → diseño → producción → entrega (decidido el 27/11/2026).**
  - *Etapas del pedido:* Borrador → Enviado → Aprobado (= confirmado) → En
    producción → **Post-impresión** (todo impreso; `sync_status_from_jobs` ya no
    salta a Completado) → **Listo para entregar** (acción «Terminar
    post-impresión»; los para stock van directo a Entregado y suman stock) →
    **Entregado** (= `COMPLETED`, acción «Marcar como entregado», guarda
    `completed_at` y `delivered_by`). Los COMPLETED viejos quedan como Entregado.
  - *Seña:* confirmar un pedido de cliente exige 50 % cobrado
    (`SenaFaltanteError`, subclase de `PresupuestoNotApprovableError`). Los pagos
    se cargan uno por uno en **PagoPresupuesto** (seña/saldo/devolución); cada
    uno con medio de caja inmediata crea su borrador en caja y
    `recalcular_cobro()` deja `estado_venta`/`medio_pago`/`fecha_cobro` solos.
    Sin pagos cargados (pedidos viejos) el cobro sigue manual. Al cancelar, los
    pagos NO se revierten: la devolución se carga a mano.
  - *Diseño:* un producto nuevo (una personalización es un producto propio) se
    da de alta apenas se vende, con precio provisorio, en `estado_diseno`
    En diseño ⇄ Esperando aprobación del cliente (`rondas_cliente` suma 1 por
    ida; desde la 2ª se avisa que se cobra rediseño) → Diseño listo. **Solo quien
    tiene el permiso `budgets.marcar_diseno_listo` (Lucas)** entra o sale de
    Diseño listo: cierra diseño y cotización. `diseno_listo` es espejo.
  - *Confirmar con diseño pendiente:* se puede. Las líneas cuyo producto no
    tiene Diseño listo no descuentan ni se encolan (`PresupuestoItem.
    produccion_generada=False`); al marcar Diseño listo,
    `provisionar_items_listos()` las genera y pasa el precio provisorio al final.
    El pedido no avanza a post-impresión mientras tenga líneas esperando.
  - *Faltante de material:* se aprueba igual (stock negativo) y se avisa que la
    fecha estimada no cuenta la espera de la compra.
  - *Prioridad por cliente:* **Cliente** (nombre + prioridad) se crea solo con
    el nombre del presupuesto; `Presupuesto.prioridad` la copia y la cola se
    ordena por `presupuesto__prioridad`. Para stock = Sin prioridad.
  - *Editar un pedido confirmado:* desde el admin se editan las líneas y
    `recalcular_pedido(items_antes)` devuelve lo no arrancado (sobre la foto de
    las líneas previas), conserva lo impreso/imprimiéndose como crédito y
    regenera la producción. Lo impreso de más va al stock de piezas.
  - *Vencimiento:* `manage.py vencer_presupuestos` cancela los Enviados con más
    de 10 días y avisa por Slack (`SLACK_WEBHOOK_PRESUPUESTO_VENCIDO`).
  - *Envío:* `forma_entrega`, `costo_envio`, `envio_cobrado_al_cliente`
    (suma al total a cobrar), `direccion_envio`, `seguimiento_envio`.
  - *Prototipos:* `production.Prototipo` + `PrototipoFilamento`: el filamento se
    descuenta al guardar (motivo «Prototipo») y se devuelve al borrar.
  - *Costeo verificado:* ya no se exige para aprobar. Los endpoints de verificar
    quedan hasta adaptar Roque.

- **El dinero es @property, no columna.** `Presupuesto.total`,
  `PresupuestoItem.line_total`, `Producto.unit_cost/unit_price` se calculan en
  Python. **No se pueden agregar con el ORM** (`Sum('total')` NO existe). Para
  sumar montos hay que iterar en Python (con `prefetch_related` para evitar
  N+1). A la escala del negocio es exacto y rápido.
- **Piezas y stock (descuento AL APROBAR).** `Presupuesto._provision_production()`
  corre al aprobar: por cada pieza necesaria (`units_needed × cantidad`) descuenta
  primero del **stock de piezas** (esas NO se imprimen), encola solo lo que falta
  imprimir (un `ProductionJob` **por pieza**, respetando AMS) y descuenta su
  **filamento** ahí mismo (`consume_stock`, flag `stock_consumed`). Los
  **agregados** se descuentan a nivel producto. Así el consumo impacta de
  inmediato en las métricas de inventario/costos, sin esperar a imprimir.
  Idempotente vía `Presupuesto.stock_provisioned`.
- **El consumo de producción puede dejar el stock NEGATIVO.** `deduct_stock`
  acepta `allow_negative` (default False = nunca negativo, para ajustes/compras).
  La producción lo llama con `allow_negative=True`: si aprobás más de lo que
  tenés, el stock queda en negativo y se registra el consumo completo en el
  ledger. Así el faltante queda visible de forma persistente (lo levanta el
  pronóstico de compra) y la reversa por cancelación devuelve lo justo.
- **Pronóstico de compra POST-aprobación** (`scheduler.material_forecast`): como
  el material ya se descontó al aprobar, el pronóstico NO proyecta consumo
  futuro: mira el **stock real** y lista todo lo que quedó **por debajo de su
  mínimo** (o en negativo). `shortfall = min_stock − stock`; `runs_out_at` = el
  primer trabajo en cola que usa ese insumo (cuándo hay que tenerlo en la
  máquina). Lo muestra el Tablero en "Comprar materia prima".
- **Reversa al cancelar** (`Presupuesto.cancel()`, idempotente vía
  `stock_reversed`): al cancelar un pedido **Aprobado/En producción** devuelve el
  inventario: filamento de los trabajos **no impresos** (los impresos ya lo
  usaron), las **piezas tomadas del stock**, las **piezas ya impresas** (pasan al
  stock de piezas) y los **agregados** completos. Cancela los trabajos en cola.
  Movimientos con motivo `BUDGET_CANCELLED`. No revierte desde COMPLETADO.
  Se dispara desde el dropdown (`apply_status_change`) o la acción masiva
  "Cancelar y devolver el inventario".
- **Pedido para stock (sin cliente).** `Presupuesto.para_stock=True` marca un
  pedido de reposición de stock interno (no para un cliente). Se aprueba,
  imprime y completa igual que cualquier pedido; la diferencia es al COMPLETAR:
  `add_finished_to_stock()` suma cada producto terminado a
  `Producto.stock_quantity` (idempotente vía `finished_stock_added`). Se dispara
  al llegar a COMPLETADO por `sync_status_from_jobs` o por el dropdown
  (`apply_status_change`). Si `client_name` queda vacío, el admin lo completa con
  "Reposición de stock". Un pedido para stock NUNCA consume su propio stock de
  terminados: siempre produce.
- **Pedido de cliente consume stock de terminados primero.** Al aprobar un
  pedido de CLIENTE (no `para_stock`), `_provision_production` sirve cada línea
  primero del `Producto.stock_quantity` (ya armado): lo servido NO se produce ni
  consume piezas/material/agregados. La cantidad servida se guarda en
  `PresupuestoItem.from_finished_stock`; el resto (`produce_qty = quantity −
  from_finished_stock`) sigue el flujo normal (stock de piezas → imprimir, +
  agregados). Orden de consumo: stock de terminados → stock de piezas → imprimir.
  Al cancelar, `cancel()` devuelve al `Producto.stock_quantity` lo servido
  (`from_finished_stock`, que luego se resetea a 0) y reconstruye piezas/agregados
  a devolver sobre `produced = quantity − from_finished_stock`.
- **Pedido listo para entregar (sin producción).** Si un pedido de cliente se
  sirve 100% del stock (de terminados o de piezas) y no genera ningún trabajo,
  `Presupuesto.is_ready_to_deliver` es True (APROBADO + `stock_provisioned` + sin
  jobs). El admin lo muestra con la columna «Sin producción» (✓ Listo para
  entregar), avisa al aprobar que no genera producción, y la acción masiva
  «Marcar como entregado» lo pasa a COMPLETADO.
- **Impresión obsoleta (reimprimir).** Si una impresión sale mal,
  `ProductionJob.mark_obsolete(scrap_grams)` la devuelve a la cola (PENDING) para
  reimprimirse. El filamento ya se había descontado al aprobar; de ese total,
  `scrap_grams` (lo que se gastó en la impresión fallida, cargado a mano) se
  PIERDE y la diferencia (total de la pieza − scrap, prorrateado por línea de
  filamento si es multicolor) vuelve al stock (movimiento `REPRINT_FAILURE`). El
  trabajo queda `stock_consumed=False`, así la reimpresión vuelve a descontar el
  total al marcarse Impresa: neto = total + scrap. Los **agregados NO se tocan**
  (se usan al armar la pieza ya impresa, y la pieza se reimprime igual). Se opera
  desde la acción del admin «Marcar impresión obsoleta (reimprimir)», que muestra
  un paso intermedio para cargar los gramos perdidos por trabajo.
- **Sobrante de gcode → stock.** Si una corrida saca de más
  (`pieces_per_gcode`), al marcar el trabajo **Impreso** la sobrante se suma a
  `Pieza.stock_quantity` (`ProductionJob.register_surplus()`, flag
  `surplus_added`). `finished_at` se setea al pasar a DONE (lo usan las métricas
  de producción).
- **Multicolor**: un `Producto.is_multicolor=True` solo se asigna a máquinas con
  `supports_multicolor=True`. El scheduler lo respeta y `ProductionJob.clean()`
  rechaza asignaciones inválidas.
- **Scheduler** (`production/scheduler.py`): cada máquina activa procesa su cola
  en orden. Ventana de carga 07:00–23:00 (un trabajo solo *arranca* dentro de la
  ventana; una vez arrancado imprime de corrido, puede cruzar la noche).
  Asignación balanceada greedy (la máquina que se libera antes).
  `persist_schedule()` guarda el snapshot de tiempos en cada job.
- **Métricas** (`budgets/metrics.py`): KPIs de ventas/producción/inventario por
  semana/mes/año. Ventas se miden por `approved_at`, producción por
  `finished_at`, compras por `confirmed_at`. `build_metrics()`/
  `template_context()` calculan SIEMPRE todos los datos (ventas, producción,
  inventario, costos, resultado) sin importar qué página los va a
  mostrar; es la vista de admin la que decide qué mostrar. Tres páginas en el
  admin, todas con el mismo motor:
  - **Panel de métricas** (proxy `Metricas`, sección "Métricas"): **resultado
    + valor del inventario + distribución de ingresos** — ingresos, costos de
    producción, gastos operativos y beneficio (bruto/neto/neto final), cada
    beneficio con su **margen %** (`margen_bruto_pct`/`margen_neto_pct` =
    beneficio / facturación). Debajo, **"Valor del inventario"**: foto a HOY
    (no del período) de cuánto dinero está inmovilizado en stock — materia
    prima (filamentos + agregados a costo actual) y productos/piezas
    terminados (a `unit_cost_avg`/costo de material+máquina por unidad),
    mostrados por separado y sumados. Al final, **"Distribución de
    ingresos"**: reparto simple del `beneficio_neto` del período entre los
    `Socio` activos según su `percentage` (sin cuenta corriente acumulada;
    avisa si los porcentajes cargados no suman 100%). Producción
    (piezas/horas/uso de máquinas) vive en el Tablero de producción; costos
    de producción e inventario/compras **del período** en el Panel de
    costos; ventas y cobros en el Panel de ventas/Ventas — todo enlazado
    desde acá para no duplicar contenido. Las tarjetas de Ingresos/Costos de
    producción/Gastos operativos llevan un subtexto explicando de dónde sale
    cada número (mismo patrón que ya tenían las de Beneficio), y el intro
    linkea también al Panel de gastos — para que se entienda sin tener que
    leer código que "Gastos operativos" acá es el mismo número que en el
    Panel de gastos (misma función `gastos_operativos_total()`, sin
    extraordinarios), solo que un período con pocos o ningún gasto operativo
    cargado puede dar un margen % que parece enorme/negativo si la
    facturación del período también es baja — no es un bug, es la fórmula
    beneficio/facturación con números chicos.
  - **Panel de ventas** (proxy `MetricasVentas`, sección "Métricas"):
    **enfoque puramente comercial** — responde "¿cómo estamos vendiendo y qué
    tan eficiente es el equipo comercial?", sin ningún indicador de
    rentabilidad (eso vive en Panel de métricas). Muestra 5 KPIs, en este
    orden (pedido puntual del dueño): Presupuestos aprobados (cantidad),
    Facturación aprobada, Ticket promedio, Conversión (% de presupuestos
    enviados que terminan aprobados) y Venta diaria promedio (facturación del
    período sobre la cantidad de días que tiene ese período — con la vista de
    mes, los días del mes). Debajo, el gráfico de Facturación por período, y
    al final el ranking de productos/clientes (2x2: Productos más vendidos
    por $ y por cantidad, Top clientes por $ y por cantidad). No tiene margen
    ni "Beneficio del mes" (se sacaron a propósito: distorsionan el objetivo
    de medir esfuerzo de ventas) ni Cobros (se movió al listado de
    `PanelVentas`, en "Ventas y presupuestos", porque el estado de cobro y el
    método de pago se cargan justo ahí). Cada página linkea a la otra, y el
    Panel de ventas también linkea al listado de Ventas para ver Cobros.
  - **Panel de costos** (proxy `PanelCostos`, sección "Métricas", entre Panel
    de ventas y Panel de gastos): composición del costo de producción del
    período (5 KPIs — material con merma, mano de obra, máquina, agregados,
    total — + gráfico de torta) con el desglose completo siempre visible (sin
    desplegable: materiales, agregados y máquinas usados en el período), y al
    final la sección "Inventario y costos" (gasto en compras, consumo de
    material, filamento consumido, insumos bajo stock mínimo). Sin ventas ni
    resultado. Antes vivían como secciones del Panel de métricas; se
    separaron a su propia página para no amontonar todo en un único
    dashboard larguísimo.
  Comparten `templates/admin/budgets/_metrics_base.html` (estilos, barra de
  período/mes/export, y el `<script>` que instancia Chart.js) vía bloques
  `mx_intro`/`mx_body`/`mx_charts`; `metricas.html`, `metricas_ventas.html` y
  `panel_costos.html` solo definen su propio contenido. `admin.py` comparte la
  lógica de `changelist_view` (parseo de período/mes, export a xlsx/pdf) en
  una base común `_MetricsDashboardAdmin`, con `MetricasAdmin`/
  `MetricasVentasAdmin`/`PanelCostosAdmin` como subclases finas (solo cambian
  `change_list_template`/`dashboard_title`/`pdf_template`/`pdf_slug`). Las
  tres páginas se pueden descargar en **Excel** (openpyxl, `export_xlsx()`,
  botón verde "Descargar Excel") y en **PDF** (xhtml2pdf/pisa,
  `render_metrics_pdf()`, botón rojo "Descargar PDF"), ambos vía
  `?export=xlsx`/`?export=pdf` en la URL del panel. El PDF usa un template
  propio por panel (`budgets/templates/budgets/metricas_pdf.html`,
  `metricas_ventas_pdf.html`, `panel_costos_pdf.html`, todos heredando de
  `metrics_pdf_base.html`): una versión imprimible simplificada (tablas, sin
  el chrome del admin ni Chart.js, que xhtml2pdf no ejecuta), reusando el
  mismo `template_context()` que ya arma la página HTML y el Excel. Ver
  `budgets/pdf.py` (`render_metrics_pdf`, `metrics_pdf_filename`).
  Por separado, el **Tablero de producción** (proxy `Tablero`, primero en la
  sección "Producción", justo arriba de Cola de producción) también reusa
  `build_metrics()`/`template_context()` (llamado directo desde
  `TableroAdmin.changelist_view`, sin extender `_metrics_base.html` para no
  arrastrar la barra de período/Excel) para mostrar arriba de todo una
  sección "Producción del mes": piezas impresas, horas impresas, % de
  reimpresión y cumplimiento de entregas, más un gráfico de horas por máquina
  y su tabla de uso.

## Admin: patrones usados

- **Modelos proxy** para páginas de solo lectura (`changelist_view` +
  `TemplateResponse` + `self.admin_site.each_context(request)` +
  `change_list_template` propio). Permisos `has_*_permission` en False.
- Templates de admin custom heredan de `admin/base_site.html`. Estilo del
  negocio: **blanco y negro** (fondo `#111`, texto blanco; nada de colores de
  marca salvo alertas en rojo).
- `templates/admin/base_site.html` agrega la **campanita de bajo stock** (via el
  context processor `inventory.context_processors.low_stock_alerts`).
- `list_editable` en el changelist llama `save_model`/`save_related` **una vez
  por fila** — ojo al recalcular cosas pesadas (ej. en MaquinaAdmin se difiere
  `persist_schedule` con un flag `request._needs_reschedule`).
- **Selector de idioma (i18n) en la navbar.** `base_site.html` agrega un
  `<select>` que postea a la vista `set_language` (`/i18n/setlang/`, ruteada en
  `config/urls.py`). `LocaleMiddleware` (entre Session y Common) detecta el idioma
  por cookie/sesión. `LANGUAGES = [('es', ...), ('en', ...)]`, `LOCALE_PATHS =
  [BASE_DIR/'locale']`, y el context processor `i18n` en TEMPLATES. El "chrome"
  del admin de Django (Add/Save/Home/...) ya trae traducciones es/en
  precompiladas. **Todas nuestras cadenas propias** (verbose_names, labels,
  help_texts, choices, descripciones de acciones, mensajes del admin y textos de
  los templates custom) están marcadas con `gettext`/`gettext_lazy` (Python) y
  `{% translate %}`/`{% blocktranslate %}` (templates), y se traducen al inglés
  vía `locale/en/LC_MESSAGES/django.mo`. El PDF del cliente queda en español a
  propósito. ⚠️ **gettext NO está instalado** (`xgettext`/`msgfmt` faltan), así
  que `makemessages`/`compilemessages` no corren: el `.mo` se genera con
  `python scripts/compile_messages.py` (compilador MO en Python puro; el catálogo
  vive en ese script como un dict por app que se fusiona). Para sumar/editar una
  traducción: marcala con gettext en el código, agregá el par ES→EN al sub-dict
  correspondiente y corré el script.
  - **Trampas al traducir** (ya resueltas, repetir si se agregan cadenas):
    (1) los f-strings no se pueden extraer → convertir a `gettext("… %(x)s …") %
    {"x": x}` con placeholders nombrados; (2) `gettext_lazy` devuelve un proxy que
    rompe `json.dumps` y `openpyxl` → envolver con `str(...)` en esos bordes;
    (3) en `{% blocktranslate %}` el msgid real usa `%(var)s` y **duplica el `%`
    literal** (`%%`); (4) no usar `\"` dentro de `{% translate "…" %}` (el
    templatizador lo rompe) → usar comillas simples en el tag: `{% translate '…"…"…' %}`.
    Para validar que los msgids de los templates están todos en el catálogo se
    puede extraer con `django.utils.translation.template.templatize`.

## Gotchas

- `POST /api/pedidos-online/` (ver `PedidoOnline` arriba) exige un usuario
  staff + DRF Token de integración (`TokenAuthentication`), usuario
  `integracion_3darg`. **Activo en producción desde 2026-10-08**: el usuario
  ya existía en la Postgres de Railway (vino en el restore desde Neon), se le
  confirmó `is_staff=True` y se le generó un token nuevo; `3darg-backend`
  (Railway, servicio `web`) tiene `PRESUPUESTOS3D_API_URL` (repuntada a
  `https://presupuestos3d-web-production.up.railway.app` el 2026-10-13, ver
  "Deploy en producción" arriba) y `PRESUPUESTOS3D_API_TOKEN` seteados y
  verificados con un `POST` de prueba real a este endpoint (201, registro
  borrado después). El aviso de venta ya no es no-op en prod.
- Activar el venv falla si no hacés `cd` al proyecto primero.
- `ManifestStaticFilesStorage`: cualquier `.js`/`.css` nuevo necesita
  `collectstatic`. Si un JS minificado trae `//# sourceMappingURL=...` apuntando
  a un `.map` inexistente, el post-procesado **falla** — hay que quitar ese
  comentario o incluir el `.map`. (Pasó con Chart.js.)
- `Filament` no tiene `name`. Usar `brand`/`material_type`/`color`.
- xhtml2pdf fragmenta los fondos de bloques con hijos que tienen padding/margin
  o `<ul>/<li>`; usar contenido inline (spans + `<br/>`) para fondos continuos.
- `USE_TZ=True`, zona `America/Argentina/Cordoba`. Para cálculos por día/semana
  usar `timezone.localtime` + `make_aware`.

## Convenciones

- Código, comentarios y textos del admin en **español**. Mensajes claros para
  alguien no técnico.
- No commitear sin que lo pidan. Crear commits nuevos (no `--amend`).
- Hay un agente `review` para verificar cambios end-to-end después de implementar.
- API REST: principalmente inventario (`/api/filaments`, `/api/aggregates`,
  `/api/stock-movements`). El resto del flujo va por el admin. Excepciones
  puntuales para integraciones con 3darg-backend (ver `budgets/api_views.py`):
  `POST /api/pedidos-online/` (avisos de venta online) y
  `GET /api/productos/costo/?sku=...` (costo promedio por SKU, para que
  3darg-backend calcule la ganancia neta por canal de venta sin tener que
  cargar el costo a mano).

## Flujo de trabajo

Reglas generales (ramas, checklist antes de pushear, rollback) en
`~/.claude/CLAUDE.md` (global, no repo-específico). Específico de este
proyecto:

- **Nunca commit/push directo a `master`** — autodeploya a Vercel (web) y es
  la rama que Railway sirve de datos vía Postgres compartido. Rama nueva por
  feature/fix, probar en el venv local antes de mergear.
- **No hay staging separado en Railway** para este proyecto tampoco (mismo
  gap que `3darg-backend`) — probar a fondo en local es el mínimo viable,
  especialmente en cambios a `budgets/` (costeo, `PedidoOnline`) o
  migraciones sobre datos reales de inventario/presupuestos.
- **Endpoints usados por `3darg-backend`** (`/api/pedidos-online/`,
  `/api/productos/costo/`) son contrato compartido entre dos repos — un
  cambio de forma de respuesta o de auth ahí rompe la integración del lado
  de `3darg-backend` sin que ese repo tenga ningún commit nuevo. Si se toca
  alguno de los dos, chequear `3darg-backend/orders/signals.py` y avisar/
  coordinar el deploy en ambos lados.
- **Tokens compartidos** (`PRESUPUESTOS3D_API_TOKEN`, usado por
  `3darg-backend` para autenticar contra estos endpoints): si se rota, hay
  que actualizar el valor en Railway de `3darg-backend` (servicio `web`) y en
  su `.env` local al mismo tiempo, o la integración queda rota en silencio
  (es "no-op sin romper nada" solo cuando la env var está vacía — si está
  seteada pero vencida, el `POST` falla).
- **Deploy**: `git push` a `master` autodeploya en Vercel (web) y Railway
  (si corresponde a ese servicio) — confirmar cuál de los dos lo sirve antes
  de asumir dónde mirar logs.
- **Bitácora de deploys**: Slack `#reportes-it` — mandar el mensaje siempre
  se confirma antes con el dueño, no es automático.

## Equipo: kanban de producción y pantalla propia (12/2026)
- App `equipo`: **una tarjeta por pedido** (`Tarjeta`, número fijo T-0236 que no se cambia ni se borra) cuya etapa se
  CALCULA del pedido real (`equipo/etapas.py`: estado del presupuesto + etapa de diseño + cola de impresión). Nadie
  la mueve a mano: los botones/arrastre ejecutan la operación real (`equipo/servicios.py::ejecutar`) con los controles
  de siempre. Señales en `equipo/signals.py` la ponen al día; `manage.py sincronizar_kanban` es el control periódico.
- Tablero «Taller y varios» (tarjetas tipo taller, sí se crean y mueven a mano), comentarios, adjuntos (Cloudinary con
  CLOUDINARY_URL; si no, storage local), historial (`Evento`), Manual de Roque (`Pagina` + versiones).
- Permisos del kanban por GRUPO (Dirección, Producción, Diseño, Ventas), no por superusuario (`servicios.puede`).
- Pantalla propia en `/` (login `/entrar/`): Inicio, Kanban, Taller y varios, Roque IA, Manual; el resto del menú lleva
  al admin en el mismo orden de `config/admin_dashboard.py`. Estilo en `equipo/static/equipo/p3d.css` (Pastel).
- API para Roque en `/api/equipo/` (EQUIPO_API_TOKEN). Roque IA llama a Roque (ROQUE_CHAT_URL + ROQUE_CHAT_TOKEN).
- Copia de Notion: `manage.py importar_de_notion <exportación> [--guardar]` (Manual + fichas de marca + tareas sueltas).

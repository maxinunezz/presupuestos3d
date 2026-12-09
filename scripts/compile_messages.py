#!/usr/bin/env python3
"""Compila los catálogos de traducción del proyecto SIN GNU gettext.

En este entorno no están instaladas las herramientas de línea de comandos de
gettext (`xgettext`/`msgfmt`), así que `manage.py makemessages` /
`compilemessages` no funcionan. Este script genera a mano los archivos
`locale/<lang>/LC_MESSAGES/django.po` (legible) y `django.mo` (binario que lee
Django vía el módulo `gettext` de la stdlib).

Sólo traducimos nuestras cadenas propias marcadas con gettext (sobre todo los
nombres de las apps que se ven en el índice del admin). El "chrome" del admin de
Django (Add/Change/Save/Home/etc.) ya viene con sus traducciones es/en
precompiladas, así que el selector de idioma de la navbar las cambia solo.

Para agregar/editar traducciones: editá el dict TRANSLATIONS y corré:

    python scripts/compile_messages.py
"""
from __future__ import annotations

import array
import struct
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Traducciones de nuestras cadenas propias. La clave es la cadena fuente en
# español (tal cual se pasa a gettext); el valor, su traducción al inglés.
# Las cadenas que no figuran acá quedan como están (en español) — incluyendo
# "Español"/"English", que a propósito se muestran siempre en su propio idioma.
#
# Se mantiene un sub-dict por app (más fácil de mantener) y se fusionan al final.
# Si una misma cadena fuente aparece en dos apps con distinta traducción, gana la
# del merge final / los OVERRIDES de abajo (un msgid = una sola traducción).

COMMON = {
    'Idioma': 'Language',
    'Inventario': 'Inventory',
    'Presupuestos': 'Budgets',
    'Producción': 'Production',
    'Gastos': 'Expenses',
    # Títulos de las secciones del índice del admin (ver
    # config/admin_dashboard.py), que reagrupa modelos de varias apps.
    'Métricas': 'Metrics',
    'Ventas y presupuestos': 'Sales and budgets',
    'Inventario y compras': 'Inventory and purchases',
    'Configuración': 'Settings',
}

INVENTORY = {
    'Otro': 'Other',
    'Marca': 'Brand',
    'Tipo de material': 'Material type',
    'Color': 'Color',
    'Color (hex)': 'Color (hex)',
    'Ej: #FF0000. Opcional, para mostrar una muestra de color en el front.':
        'E.g. #FF0000. Optional, to show a color swatch on the front end.',
    'Costo por kg': 'Cost per kg',
    'Stock disponible (g)': 'Available stock (g)',
    'Stock mínimo (g)': 'Minimum stock (g)',
    'Si el stock baja de este valor, salta la alerta de bajo stock '
    '(la campanita). En gramos. Ej: 1000 = 1 kg. Poné 0 para no avisar '
    'de este filamento.':
        'If stock drops below this value, the low-stock alert (the bell) is '
        'triggered. In grams. E.g. 1000 = 1 kg. Set 0 to disable alerts for '
        'this filament.',
    'Activo': 'Active',
    'Creado': 'Created',
    'Actualizado': 'Updated',
    'Filamento': 'Filament',
    'Filamentos': 'Filaments',
    'Herraje (argollas, llaveros, etc.)': 'Hardware (rings, keychains, etc.)',
    'Decoración (pegatinas, etc.)': 'Decoration (stickers, etc.)',
    'Unidad': 'Unit',
    'Par': 'Pair',
    'Metro': 'Meter',
    'Gramo': 'Gram',
    'Nombre': 'Name',
    'Categoría': 'Category',
    'Costo por unidad': 'Cost per unit',
    'Stock disponible': 'Available stock',
    'Stock mínimo': 'Minimum stock',
    'Si el stock baja de este valor, salta la alerta de bajo stock '
    '(la campanita). Va en la MISMA unidad del agregado: si se mide en '
    'unidades, poné unidades (ej: pelotas → 20); si se mide en gramos, '
    'poné gramos (ej: argollas → 200). Poné 0 para no avisar de este agregado.':
        'If stock drops below this value, the low-stock alert (the bell) is '
        'triggered. Use the SAME unit as the aggregate: if it is measured in '
        'units, enter units (e.g. balls → 20); if it is measured in grams, '
        'enter grams (e.g. rings → 200). Set 0 to disable alerts for this aggregate.',
    'Agregado': 'Aggregate',
    'Agregados': 'Aggregates',
    'Categoría de agregado': 'Aggregate category',
    'Categorías de agregado': 'Aggregate categories',
    'Totales de inventario': 'Inventory totals',
    'Compra': 'Purchase',
    'Presupuesto aprobado': 'Budget approved',
    'Producción (impresión)': 'Production (printing)',
    'Cancelación de presupuesto': 'Budget cancellation',
    'Ajuste manual': 'Manual adjustment',
    'Reimpresión por falla': 'Reprint due to failure',
    'Cantidad': 'Quantity',
    'Negativo = salida de stock. Positivo = entrada de stock.':
        'Negative = stock out. Positive = stock in.',
    'Motivo': 'Reason',
    'Presupuesto relacionado': 'Related budget',
    'Nota': 'Note',
    'Fecha': 'Date',
    'Movimiento de stock': 'Stock movement',
    'Movimientos de stock': 'Stock movements',
    'Un movimiento de stock debe estar vinculado a exactamente '
    'un Filamento o un Agregado (no ambos, no ninguno).':
        'A stock movement must be linked to exactly one Filament or one '
        'Aggregate (not both, not neither).',
    'Ajuste manual de stock': 'Manual stock adjustment',
    'Ajustes manuales de stock': 'Manual stock adjustments',
    'Borrador': 'Draft',
    'Confirmada': 'Confirmed',
    'Proveedor': 'Supplier',
    'N° de factura / remito': 'Invoice / delivery note no.',
    'Notas': 'Notes',
    'Estado': 'Status',
    'Confirmada el': 'Confirmed at',
    'Creada': 'Created',
    'Actualizada': 'Updated',
    'Compras': 'Purchases',
    'sin proveedor': 'no supplier',
    "No se puede confirmar la compra #%(pk)s: su estado es "
    "'%(status)s'. Solo se pueden confirmar "
    "compras en estado Borrador.":
        "Purchase #%(pk)s cannot be confirmed: its status is '%(status)s'. "
        "Only purchases in Draft status can be confirmed.",
    'Cantidad comprada': 'Quantity purchased',
    'Filamento: en gramos. Agregado: en unidades.':
        'Filament: in grams. Aggregate: in units.',
    'Precio pagado': 'Price paid',
    'Filamento: costo por kg. Agregado: costo por unidad. Si se deja '
    'vacío, se mantiene el precio actual del artículo.':
        "Filament: cost per kg. Aggregate: cost per unit. If left blank, the "
        "item's current price is kept.",
    'Línea de compra': 'Purchase line',
    'Líneas de compra': 'Purchase lines',
    'Una línea de compra debe estar vinculada a exactamente un '
    'Filamento o un Agregado (no ambos, no ninguno).':
        'A purchase line must be linked to exactly one Filament or one '
        'Aggregate (not both, not neither).',
    'Bajo stock': 'Low stock',
    'Sí (por debajo del mínimo)': 'Yes (below minimum)',
    'No (stock OK)': 'No (stock OK)',
    'Bajo': 'Low',
    'OK': 'OK',
    'Costo/g': 'Cost/g',
    'Estado stock': 'Stock status',
    'Costo de línea': 'Line cost',
    'Resumen': 'Summary',
    'Compra #%(pk)s confirmada: stock y precios actualizados.':
        'Purchase #%(pk)s confirmed: stock and prices updated.',
    'Total': 'Total',
    'Resumen de la compra': 'Purchase summary',
    'Guardá la compra y agregá líneas para ver el total.':
        'Save the purchase and add lines to see the total.',
    '<br><i>Borrador: todavía no impactó el inventario. Usá la acción '
    '“Confirmar compra” en la lista para sumar el stock.</i>':
        '<br><i>Draft: it has not affected inventory yet. Use the '
        '“Confirm purchase” action in the list to add the stock.</i>',
    '(sin líneas todavía)': '(no lines yet)',
    'TOTAL': 'TOTAL',
    'Confirmar compra(s) seleccionadas (suma stock)':
        'Confirm selected purchase(s) (adds stock)',
    'Ítem': 'Item',
    'Origen': 'Source',
    'Stock luego del ajuste': 'Stock after adjustment',
    'Elegí el filamento a ajustar (o un agregado, no ambos).':
        'Choose the filament to adjust (or an aggregate, not both).',
    'Elegí el agregado a ajustar (o un filamento, no ambos).':
        'Choose the aggregate to adjust (or a filament, not both).',
    'Cantidad a ajustar. POSITIVO suma al stock, NEGATIVO resta. '
    'Filamento en gramos, agregado en unidades. '
    'Ej: 500 agrega 500 g; -200 quita 200 g. '
    'Si querés dejar el stock en un valor exacto, fijate cuánto hay '
    'hoy y poné la diferencia.':
        'Quantity to adjust. POSITIVE adds to stock, NEGATIVE subtracts. '
        'Filament in grams, aggregate in units. '
        'E.g. 500 adds 500 g; -200 removes 200 g. '
        'If you want to set stock to an exact value, check how much there is '
        'today and enter the difference.',
    'Motivo del ajuste (ej: conteo físico, rotura, sobrante de '
    'impresión, carga inicial de stock).':
        'Reason for the adjustment (e.g. physical count, breakage, print '
        'surplus, initial stock load).',
    'Elegí exactamente un artículo: un Filamento o un Agregado '
    '(no ambos, no ninguno).':
        'Choose exactly one item: a Filament or an Aggregate (not both, not neither).',
    'Ingresá una cantidad distinta de cero.': 'Enter a non-zero quantity.',
    'Ingresó': 'Entered',
    'Marcar como Impreso': 'Mark as Printed',
    'Stock ajustado en %(delta)s%(unidad)s. Nuevo stock: %(resultante)s %(unidad)s.':
        'Stock adjusted by %(delta)s%(unidad)s. New stock: %(resultante)s %(unidad)s.',
    'Buscar marca, color, material o agregado…':
        'Search brand, color, material or aggregate…',
    'Buscar': 'Search',
    'Limpiar': 'Clear',
    'Ver:': 'View:',
    'Todo': 'All',
    'Solo filamentos': 'Filaments only',
    'Solo agregados': 'Aggregates only',
    'Stock (g)': 'Stock (g)',
    'Stock (kg)': 'Stock (kg)',
    'Costo/kg': 'Cost/kg',
    'Valor en stock': 'Stock value',
    'Sin filamentos para esta búsqueda.': 'No filaments for this search.',
    'TOTAL filamentos': 'TOTAL filaments',
    'Costo/u': 'Cost/unit',
    'Sin agregados para esta búsqueda.': 'No aggregates for this search.',
    'TOTAL agregados': 'TOTAL aggregates',
    'Valor total de inventario': 'Total inventory value',
    '(filtrado)': '(filtered)',
    'Al guardar, este usuario ya va a poder entrar al admin '
    '(queda con "Es staff" tildado automáticamente). Si además '
    'necesitás que vea y pueda editar todo igual que vos, '
    'abrilo de nuevo después de crearlo y tildá también '
    '"Es superusuario" (en la sección "Permisos").':
        'Once saved, this user will already be able to log into the admin '
        '("Staff status" is checked automatically). If you also need them to '
        'see and edit everything just like you, open it again after creating '
        'it and check "Superuser status" too (in the "Permissions" section).',
    'Usuario \'%(user)s\' creado con acceso al admin ("Es '
    'staff" tildado automáticamente). Si necesita los mismos '
    'permisos que vos, abrilo de nuevo y tildá también "Es '
    'superusuario".':
        'User \'%(user)s\' created with admin access ("Staff status" checked '
        'automatically). If they need the same permissions as you, open it '
        'again and check "Superuser status" too.',
    'Esto es solo un historial: se completa solo (compras, '
    'producción, ajustes, cancelaciones). No se puede cargar ni '
    'editar nada acá porque no cambiaría el stock real. Para '
    'corregir el stock a mano, usá "Ajustes manuales de stock".':
        'This is just a history log: it fills in on its own (purchases, '
        'production, adjustments, cancellations). Nothing can be added or '
        'edited here because it would not change the real stock. To fix '
        'stock by hand, use "Manual stock adjustments".',
}

GASTOS = {
    'Administración': 'Administration',
    'Comercialización': 'Marketing',
    'Suscripciones': 'Subscriptions',
    'IT': 'IT',
    'Categoría de gasto': 'Expense category',
    'Categorías de gasto': 'Expense categories',
    'Tipo': 'Type',
    'Operativo (estructura del negocio)': 'Operating (business structure)',
    'Extraordinario (puntual, no representativo)': 'Extraordinary (one-off, not representative)',
    'Operativo: gasto de estructura del negocio (entra en el resultado operativo vs ventas). '
    'Extraordinario: gasto puntual y no representativo (viajes, imprevistos) que se muestra '
    'aparte para no distorsionar el resultado.':
        "Operating: business-structure expense (counts toward the operating result vs sales). "
        "Extraordinary: one-off, not representative expense (trips, unforeseen costs) shown "
        "separately so it doesn't distort the result.",
    'Único (no se repite)': 'One-time (does not repeat)',
    'Mensual': 'Monthly',
    'Anual': 'Annual',
    'Efectivo': 'Cash',
    'Transferencia': 'Bank transfer',
    'Tarjeta de crédito': 'Credit card',
    'Débito automático': 'Automatic debit',
    'Concepto': 'Concept',
    'Qué gasto es (ej: Contador, Google Workspace, Publicidad Instagram).':
        'What the expense is (e.g.: Accountant, Google Workspace, Instagram Ads).',
    'Monto ($)': 'Amount ($)',
    'Fecha del gasto. Define en qué mes/año cae en el panel.':
        'Expense date. Determines which month/year it falls under in the dashboard.',
    'Medio de pago': 'Payment method',
    'Medios de pago': 'Payment methods',
    'Es recurrente': 'Is recurring',
    'Marcalo si es un gasto fijo que se repite (suscripción, abono). '
    'Se usa para calcular el compromiso mensual (run-rate).':
        'Check it if it is a fixed expense that repeats (subscription, plan). '
        'Used to compute the monthly commitment (run-rate).',
    'Periodicidad': 'Frequency',
    'Si es recurrente, cada cuánto se paga (para el compromiso mensual).':
        'If recurring, how often it is paid (for the monthly commitment).',
    'Cuota actual': 'Current installment',
    'Si este gasto es una cuota de un plan de pagos (ej: una impresora '
    'en 12 cuotas), qué número de cuota es este pago puntual (ej: 4 si '
    'es la cuota 4 de 12). Se usa junto con "Cuotas totales".':
        'If this expense is an installment of a payment plan (e.g.: a printer '
        'paid in 12 installments), which installment number this specific '
        'payment is (e.g.: 4 if it is installment 4 of 12). Used together with '
        '"Total installments".',
    'Cuotas totales': 'Total installments',
    'Cuántas cuotas tiene el plan de pagos en total. Completalo junto '
    'con "Cuota actual" para que la proyección anual del compromiso '
    'mensual no siga contando este gasto después de terminar de '
    'pagarse. Dejalo vacío si no aplica (gasto recurrente indefinido).':
        'How many installments the payment plan has in total. Fill it in '
        'together with "Current installment" so the annual projection of the '
        'monthly commitment stops counting this expense once it is fully paid '
        'off. Leave it empty if it does not apply (open-ended recurring '
        'expense).',
    'Completá tanto "Cuota actual" como "Cuotas totales", o '
    'dejá los dos vacíos.':
        'Fill in both "Current installment" and "Total installments", or '
        'leave both empty.',
    'La "Cuota actual" no puede ser mayor que las "Cuotas totales".':
        'The "Current installment" cannot be greater than the "Total installments".',
    'Marcá los gastos fijos (suscripciones, abonos) para que entren '
    'en el compromiso mensual del panel. Si es un plan de pagos en '
    'cuotas (ej: una impresora en 12 cuotas), completá "Cuota '
    'actual" y "Cuotas totales" para que la proyección anual no '
    'lo siga contando después de terminar de pagarse.':
        'Mark fixed expenses (subscriptions, plans) so they count toward the '
        'monthly commitment in the dashboard. If it is an installment payment '
        'plan (e.g.: a printer paid in 12 installments), fill in "Current '
        'installment" and "Total installments" so the annual projection stops '
        'counting it once it is fully paid off.',
    'Cuotas': 'Installments',
    'Cuota': 'Installment',
    'Gasto': 'Expense',
    'Tope mensual ($)': 'Monthly cap ($)',
    'Gasto máximo esperado por mes para esta categoría. 0 = sin tope.':
        'Maximum expected spend per month for this category. 0 = no cap.',
    'Tope de gasto (presupuesto)': 'Expense cap (budget)',
    'Topes de gasto (presupuestos)': 'Expense caps (budgets)',
    'Tope %(categoria)s: $%(monto)s/mes': 'Cap %(categoria)s: $%(monto)s/month',
    'Panel de gastos': 'Expenses dashboard',
    'Pago': 'Payment',
    'Recurrencia': 'Recurrence',
    'Marcá los gastos fijos (suscripciones, abonos) para que entren '
    'en el compromiso mensual del panel.':
        'Mark fixed expenses (subscriptions, plans) so they count '
        'toward the monthly commitment in the dashboard.',
    'Monto': 'Amount',
    'Todo el año': 'Whole year',
    'Enero': 'January', 'Febrero': 'February', 'Marzo': 'March',
    'Abril': 'April', 'Mayo': 'May', 'Junio': 'June',
    'Julio': 'July', 'Agosto': 'August', 'Septiembre': 'September',
    'Octubre': 'October', 'Noviembre': 'November', 'Diciembre': 'December',
    'Año %(year)s': 'Year %(year)s',
    'Gastos 3darg — %(period)s (%(range)s)': '3darg Expenses — %(period)s (%(range)s)',
    'Total de gastos': 'Total expenses',
    'Cantidad de gastos': 'Number of expenses',
    'Total %(prev)s': 'Total %(prev)s',
    'Variación vs período anterior': 'Change vs previous period',
    'Compromiso mensual recurrente': 'Recurring monthly commitment',
    'Proyección anual recurrente': 'Recurring annual projection',
    'Ventas del período': 'Sales for the period',
    'Resultado operativo (ventas − gastos)': 'Operating result (sales − expenses)',
    'Resultado operativo (ventas − gastos operativos)': 'Operating result (sales − operating expenses)',
    'Gastos sobre ventas': 'Expenses over sales',
    'Gastos operativos sobre ventas': 'Operating expenses over sales',
    'Gastos operativos del período': 'Operating expenses for the period',
    'Gastos extraordinarios del período': 'Extraordinary expenses for the period',
    'Resultado final (ventas − todos los gastos)': 'Final result (sales − all expenses)',
    'Extraordinarios': 'Extraordinary',
    'Acumulado año %(year)s': 'Year %(year)s cumulative',
    'Promedio mensual': 'Monthly average',
    'Por categoría': 'By category',
    '% del total': '% of total',
    'Evolución': 'Trend',
    'Mes': 'Month',
    'Gastos por mes — %(year)s': 'Expenses by month — %(year)s',
    'Recurrentes': 'Recurring',
    'Equivalente mensual': 'Monthly equivalent',
    'Topes': 'Caps',
    'Tope': 'Cap',
    '% usado': '% used',
    '¿Excedido?': 'Exceeded?',
    'Sí': 'Yes',
    'No': 'No',
    'Gastos operativos del negocio (administración, comercialización, suscripciones, IT)\n'
    '    por <b>fecha del gasto</b>. No incluye los <b>costos</b> de producción ni las compras de\n'
    '    insumos (eso va por Inventario y Métricas). El resultado operativo cruza estos gastos\n'
    '    con las ventas aprobadas del mismo período.':
        'Operating expenses of the business (administration, marketing, subscriptions, IT)\n'
        '    by <b>expense date</b>. It does not include production <b>costs</b> or supply\n'
        '    purchases (those go through Inventory and Metrics). The operating result crosses these\n'
        '    expenses with the approved sales of the same period.',
    'Ver': 'View',
    'Descargar Excel': 'Download Excel',
    'Descargar PDF': 'Download PDF',
    'Acumulado del año': 'Year to date',
    'Gastos por categoría': 'Expenses by category',
    'Desglose por categoría': 'Breakdown by category',
    'Cant.': 'Qty.',
    'vs ant.': 'vs prev.',
    'Resultado operativo (vs ventas)': 'Operating result (vs sales)',
    'Ventas aprobadas': 'Approved sales',
    'Gastos del período': 'Expenses for the period',
    'Gastos operativos': 'Operating expenses',
    'Ventas − Gastos': 'Sales − Expenses',
    'Ventas − Gastos operativos': 'Sales − Operating expenses',
    'Compromiso por mes': 'Commitment per month',
    'Proyección anual': 'Annual projection',
    'Gastos recurrentes del período': 'Recurring expenses for the period',
    'Equiv. mensual': 'Monthly equiv.',
    'No hay gastos recurrentes en este período.': 'There are no recurring expenses in this period.',
    'Gastos extraordinarios (informativo)': 'Extraordinary expenses (informational)',
    'Total extraordinario': 'Extraordinary total',
    'No hay gastos extraordinarios en este período.': 'There are no extraordinary expenses in this period.',
    'Control de topes por categoría': 'Cap control by category',
    'Restante': 'Remaining',
    'No hay topes cargados. Cargá topes mensuales en «Topes de gasto».':
        'No caps configured. Set monthly caps in «Expense caps».',
    'Área responsable': 'Responsible area',
    'Áreas responsables': 'Responsible areas',
    'Área del negocio responsable del gasto (opcional).':
        'Business area responsible for the expense (optional).',
    'Sin área': 'No area',
    'Gastos por área responsable': 'Expenses by responsible area',
    'Desglose por área responsable': 'Breakdown by responsible area',
    'Área': 'Area',
    'No hay áreas cargadas. Cargá áreas en «Áreas responsables».':
        'No areas configured. Set them up in «Responsible areas».',
}

BUDGETS = {
    ':white_check_mark: Pedido #%(pedido)s — %(cliente)s: se '
    'terminaron de imprimir todas las piezas.':
        ':white_check_mark: Order #%(pedido)s — %(cliente)s: all '
        'parts finished printing.',
    'Alta': 'High',
    'Media': 'Medium',
    'Baja': 'Low',
    'Sin prioridad': 'No priority',
    'Nombre / pieza': 'Name / part',
    'Descripción': 'Description',
    'Prioridad en la cola': 'Queue priority',
    "Define en qué orden entra a la cola de producción: prioridad más alta se imprime antes. 'Sin prioridad' va al final de la cola.": "Defines the order in which it enters the production queue: higher priority is printed first. 'No priority' goes to the end of the queue.",
    'Multicolor (AMS)': 'Multicolor (AMS)',
    'Marcá si la pieza usa varios colores/filamentos en simultáneo. Solo se puede imprimir en máquinas con AMS (ej. Bambu Lab), no en la Ender.': 'Check this if the part uses several colors/filaments at once. It can only be printed on AMS-equipped machines (e.g. Bambu Lab), not on the Ender.',
    'Costo de máquina por hora': 'Machine cost per hour',
    'Merma de material (%)': 'Material waste (%)',
    'Desperdicio de filamento por purga (multicolor), soportes y fallas. Se aplica sobre el costo y el consumo de material.': 'Filament wasted on purge (multicolor), supports and failures. Applied to material cost and consumption.',
    'Post-proceso por pieza (min)': 'Post-processing per part (min)',
    'Tiempo de armado, lijado, pintado, pegado de agregados, etc.': 'Time for assembly, sanding, painting, gluing add-ons, etc.',
    'Costo de mano de obra por hora': 'Labor cost per hour',
    'Precio de venta': 'Sale price',
    'Precio final al que se vende UNA unidad. Se carga a mano en base al costo (ver arriba); no se recalcula solo si cambian los costos.': 'Final price for ONE unit. Entered by hand based on the cost (see above); it does not recalculate automatically if costs change.',
    'G-code': 'G-code',
    'Pegá acá el g-code del laminador (opcional).': 'Paste the slicer g-code here (optional).',
    'Archivo .3mf / modelo': 'File .3mf / model',
    'Subí el .3mf o archivo del modelo (opcional, solo desarrollo local).': 'Upload the .3mf or model file (optional, local development only).',
    'Stock de productos terminados': 'Finished products stock',
    'Unidades de este producto ya terminadas (armadas) y disponibles para entregar sin imprimir. Sube al completar un pedido de stock.': 'Units of this product already finished (assembled) and available to deliver without printing. Increases when a stock order is completed.',
    'Stock mínimo de terminados': 'Minimum finished stock',
    "Cuántas unidades terminadas querés tener siempre en stock. Si el stock baja de este número, el producto aparece como 'a reponer'. 0 = no se controla el mínimo.": "How many finished units you always want in stock. If the stock falls below this number, the product appears as 'to restock'. 0 = minimum not tracked.",
    'Costeo de producto': 'Product costing',
    'Costeo de productos': 'Product costing',
    'Costo por unidad (congelado)': 'Cost per unit (frozen)',
    "Costo por unidad guardado al costear. Si se deja vacío, se toma el precio actual del agregado.": "Cost per unit saved at costing time. If left empty, the add-on's current price is used.",
    'Línea de agregado': 'Add-on line',
    'Líneas de agregado': 'Add-on lines',
    'Nombre de la pieza': 'Part name',
    'Unidades necesarias por producto': 'Units needed per product',
    'Cuántas unidades de esta pieza lleva UN producto.': 'How many units of this part ONE product requires.',
    'Piezas por corrida de gcode': 'Parts per gcode run',
    'Cuántas unidades de esta pieza salen en UNA impresión (un gcode).': 'How many units of this part come out of ONE print (a single gcode).',
    'Minutos de máquina por corrida de gcode': 'Machine minutes per gcode run',
    'Tiempo de impresión de UNA corrida del gcode (saca `piezas por gcode`).': 'Print time of ONE gcode run (yields `parts per gcode`).',
    'Necesita AMS (multicolor)': 'Requires AMS (multicolor)',
    'Marcala si la pieza usa más de una línea de filamento (multicolor): debe ir a una máquina con AMS. Con esto marcado hacen falta 2 o más líneas de filamento; sin marcar, no puede haber más de una.': 'Check it if the part uses more than one filament line (multicolor): it must go to an AMS machine. With this checked you need 2 or more filament lines; unchecked, there can be no more than one.',
    "Esta pieza tiene marcado 'Necesita AMS (multicolor)': cargá al menos 2 líneas de filamento (una por color).": "This part has 'Requires AMS (multicolor)' checked: load at least 2 filament lines (one per color).",
    "Para cargar más de una línea de filamento primero tenés que marcar 'Necesita AMS (multicolor)'.": "To load more than one filament line you first need to check 'Requires AMS (multicolor)'.",
    'Stock de piezas impresas': 'Printed parts stock',
    'Unidades de esta pieza ya impresas y disponibles en stock.': 'Units of this part already printed and available in stock.',
    'Orden': 'Order',
    'Pieza': 'Part',
    'Piezas': 'Parts',
    'Gramos usados (por corrida)': 'Grams used (per run)',
    'Costo por gramo (congelado)': 'Cost per gram (frozen)',
    "Costo por gramo guardado al momento de costear. Si se deja vacío, se toma el precio actual del filamento.": "Cost per gram saved at costing time. If left empty, the filament's current price is used.",
    'Línea de filamento (pieza)': 'Filament line (part)',
    'Líneas de filamento (pieza)': 'Filament lines (part)',
    'Stock de piezas': 'Parts stock',
    'Métrica': 'Metric',
    'Panel de métricas': 'Metrics panel',
    'Enviado': 'Sent',
    'Aprobado': 'Approved',
    'En producción': 'In production',
    'Completado': 'Completed',
    'Cancelado': 'Cancelled',
    'Cliente': 'Client',
    'Notas / descripción': 'Notes / description',
    'Pedido para reponer stock (sin cliente)': 'Order to restock (no client)',
    'Marcá si es producción para tu stock interno, no para un cliente. Funciona igual que un pedido normal (se aprueba, se imprime, se completa); al completarse, las unidades terminadas suman al stock de productos terminados en vez de entregarse.': 'Check this if it is production for your internal stock, not for a client. It works like a normal order (it is approved, printed, completed); when completed, the finished units are added to the finished products stock instead of being delivered.',
    'Costo fijo por pedido': 'Fixed cost per order',
    'Costo que se cobra una sola vez por pedido (setup, envío, etc.).': 'Cost charged once per order (setup, shipping, etc.).',
    'Redondear total a múltiplo de': 'Round total to a multiple of',
    'Ej: 100 redondea el total a la centena más cercana. 0 = sin redondeo.': 'E.g. 100 rounds the total to the nearest hundred. 0 = no rounding.',
    'Enviado el': 'Sent on',
    'Aprobado el': 'Approved on',
    '%(date)s a las %(time)s': '%(date)s at %(time)s',
    'Producción iniciada el': 'Production started on',
    'Producción terminada el': 'Production finished on',
    'Completado el': 'Completed on',
    'Fecha de entrega': 'Due date',
    'Se calcula sola con la cola de producción. Podés pisarla a mano: si la editás, queda fija y deja de recalcularse.': 'Calculated automatically from the production queue. You can override it manually: if you edit it, it stays fixed and stops recalculating.',
    'Entrega fijada a mano': 'Due date set manually',
    'Inventario descontado': 'Inventory deducted',
    'Se marca al aprobar: ya se descontaron las piezas de stock, el filamento y los agregados. Evita descontar dos veces.': 'Set on approval: parts from stock, filament and add-ons have already been deducted. Prevents double deduction.',
    'Inventario devuelto': 'Inventory returned',
    'Se marca al cancelar un pedido aprobado: ya se devolvió al stock el material de lo que no se imprimió, las piezas y los agregados. Evita devolver dos veces.': 'Set when an approved order is cancelled: the material of what was not printed, the parts and the add-ons have already been returned to stock. Prevents returning twice.',
    'Sumado al stock de terminados': 'Added to finished stock',
    "Se marca al completar un pedido 'para stock': ya se sumaron sus unidades terminadas al stock de productos. Evita sumar dos veces.": "Set when a 'for stock' order is completed: its finished units have already been added to the products stock. Prevents adding twice.",
    "No se puede aprobar el presupuesto #%(pk)s: su estado es '%(status)s'. Solo se pueden aprobar presupuestos en estado Borrador o Enviado.": "Budget #%(pk)s cannot be approved: its status is '%(status)s'. Only budgets in Draft or Sent status can be approved.",
    'Pedido #%(pk)s: %(producto)s ×%(qty)s': 'Order #%(pk)s: %(producto)s ×%(qty)s',
    ' (faltaron %(shortage)s: quedó en negativo)': ' (%(shortage)s missing: went negative)',
    'ya impresa': 'already printed',
    'estaba en stock': 'was in stock',
    'Cancelación pedido #%(pk)s: %(producto)s ×%(qty)s': 'Order cancellation #%(pk)s: %(producto)s ×%(qty)s',
    'Cancelación pedido #%(pk)s: %(name)s ×%(qty)s': 'Order cancellation #%(pk)s: %(name)s ×%(qty)s',
    'Cantidad de piezas': 'Number of parts',
    'Precio unitario (congelado)': 'Unit price (frozen)',
    'Precio de costeo (actual)': 'Costing price (current)',
    'Guardá para congelar el precio.': 'Save to freeze the price.',
    'Precio por pieza guardado al armar el presupuesto. Si se deja vacío, se toma el precio actual del producto. Queda fijo aunque después cambie el costeo del producto.': "Price per part saved when building the budget. If left empty, the product's current price is used. It stays fixed even if the product costing changes later.",
    'Servido del stock de terminados': 'Served from finished stock',
    'Unidades de esta línea que se sirvieron del stock de productos terminados al aprobar (no se produjeron). Se usa para devolver el stock si el pedido se cancela.': 'Units of this line served from the finished products stock on approval (not produced). Used to return stock if the order is cancelled.',
    'Producto del presupuesto': 'Budget product',
    'Productos del presupuesto': 'Budget products',
    'Por producto (corridas · gramos · horas)': 'Per product (runs · grams · hours)',
    'Guardá el producto para poder cargar el filamento de esta pieza.': 'Save the product to be able to load this part\'s filament.',
    '%(runs)s corrida/s · %(grams)s g · %(hours)s': '%(runs)s run/s · %(grams)s g · %(hours)s',
    'Costo de línea (por corrida)': 'Line cost (per run)',
    'Precio actual del filamento (referencia)': "Filament's current price (reference)",
    'Vacío = precio actual del filamento': 'Empty = filament\'s current price',
    'Para cargar el filamento de una pieza: completá sus datos acá abajo y guardá el producto (botón «Guardar y continuar editando»); en cada fila ya guardada va a aparecer un enlace «Modificar» para entrar a esa pieza y cargar sus líneas de filamento.': 'To load a part\'s filament: fill in its details below and save the product (the "Save and continue editing" button); each already-saved row will then show a "Change" link to go into that part and load its filament lines.',
    'Cálculo de la pieza': 'Part calculation',
    'Guardá la pieza y agregá su filamento para ver el cálculo.': 'Save the part and add its filament to see the calculation.',
    'Por UN producto:': 'Per ONE product:',
    'Corridas de gcode:': 'Gcode runs:',
    'Filamento:': 'Filament:',
    'Horas de máquina:': 'Machine hours:',
    'Costo de filamento:': 'Filament cost:',
    'Necesita AMS:': 'Requires AMS:',
    'Sin mínimo': 'No minimum',
    'Bajo mínimo': 'Below minimum',
    'Faltan para el mínimo': 'Needed to reach minimum',
    'Impresión y máquina': 'Printing and machine',
    'Mano de obra / post-proceso': 'Labor / post-processing',
    'Precio': 'Price',
    '1. Costeo': '1. Costing',
    '2. Precio': '2. Price',
    'Archivo del modelo': 'Model file',
    'Costo/pieza': 'Cost/part',
    'Precio/pieza': 'Price/part',
    'Resumen de costos': 'Cost summary',
    'Guardá el producto para ver el resumen de costos.': 'Save the product to see the cost summary.',
    'Costo y margen': 'Cost and margin',
    'Guardá el producto para ver el costo y el margen.': 'Save the product to see the cost and margin.',
    'Tu costo:': 'Your cost:',
    'Margen con el precio actual:': 'Margin with the current price:',
    'corrida/s': 'run/s',
    '(sin piezas todavía)': '(no parts yet)',
    'Piezas del producto:': 'Product parts:',
    'Total filamento:': 'Total filament:',
    'Total horas de máquina:': 'Total machine hours:',
    'Necesita AMS (multicolor):': 'Requires AMS (multicolor):',
    'Costos por producto:': 'Costs per product:',
    'Material:': 'Material:',
    'merma': 'waste',
    'Agregados:': 'Add-ons:',
    'Máquina:': 'Machine:',
    'Mano de obra:': 'Labor:',
    'Costo por producto:': 'Cost per product:',
    'imprimiendo esta unidad sola, ahora': 'printing just this unit, now',
    "No se puede aprobar: falta marcar 'Diseño listo' en el costeo de estos productos antes de mandarlos a la cola de producción: %(productos)s.": "Can't approve: you need to check 'Design ready' in the costing of these products before queuing them for production: %(productos)s.",
    "No se aprobó el presupuesto #%(pk)s: falta marcar 'Diseño listo' en el costeo de estos productos antes de mandarlos a la cola de producción: %(productos)s.": "Budget #%(pk)s was not approved: you need to check 'Design ready' in the costing of these products before queuing them for production: %(productos)s.",
    'Costo promedio por producto:': 'Average cost per product:',
    'si se aprovechan las piezas sobrantes de cada corrida en otros pedidos': 'if the leftover parts from each run get used in other orders',
    'Margen:': 'Margin:',
    'PRECIO DE VENTA:': 'SALE PRICE:',
    'Importe': 'Amount',
    'Horas impr.': 'Print hrs.',
    'Precio del pedido': 'Order price',
    'Producción y entrega': 'Production and delivery',
    'Fechas': 'Dates',
    'Documento': 'Document',
    'Presupuesto no encontrado.': 'Budget not found.',
    'PDF': 'PDF',
    'PDF cliente': 'Client PDF',
    'PDF para el cliente': 'PDF for the client',
    'Guardá el presupuesto para poder generar el PDF.': 'Save the budget to be able to generate the PDF.',
    'Descargar PDF para el cliente': 'Download PDF for the client',
    'Sin producción': 'No production',
    'Listo para entregar': 'Ready to deliver',
    'Total pedido': 'Order total',
    'Entrega': 'Delivery',
    'Guardá el presupuesto y aprobalo para generar la cola.': 'Save the budget and approve it to generate the queue.',
    'Todavía no hay trabajos de producción. Se generan al <b>aprobar</b> el presupuesto.': 'There are no production jobs yet. They are generated when you <b>approve</b> the budget.',
    '(sin máquina)': '(no machine)',
    '&nbsp;&nbsp;%(producto)s ×%(qty)s → <b>%(maquina)s</b> (%(hours)s, fin impr. %(fin)s, %(done)s/%(total)s corridas de gcode)<br>': '&nbsp;&nbsp;%(producto)s ×%(qty)s → <b>%(maquina)s</b> (%(hours)s, print end %(fin)s, %(done)s/%(total)s gcode runs)<br>',
    'Impresión total:': 'Total printing:',
    'Post-proceso total:': 'Total post-processing:',
    'ENTREGA ESTIMADA:': 'ESTIMATED DELIVERY:',
    'Reposición de stock': 'Stock replenishment',
    "Trabajo '%(job)s' impreso: %(surplus)s unidad(es) sobrante(s) se sumaron al stock de la pieza.": "Job '%(job)s' printed: %(surplus)s surplus unit(s) were added to the part stock.",
    "El pedido pasó a '%(status)s' según el estado de sus trabajos de producción.": "The order moved to '%(status)s' based on the status of its production jobs.",
    'Pedido de stock #%(pk)s completado: se sumó al stock de productos terminados — %(detalle)s.': 'Stock order #%(pk)s completed: added to the finished products stock — %(detalle)s.',
    'Resumen del presupuesto': 'Budget summary',
    'Guardá el presupuesto y agregá productos para ver el total.': 'Save the budget and add products to see the total.',
    'c/u': 'each',
    '(sin productos todavía)': '(no products yet)',
    '%(n)s pieza/s': '%(n)s part/s',
    'Productos:': 'Products:',
    'Costo fijo:': 'Fixed cost:',
    'Subtotal:': 'Subtotal:',
    'TOTAL:': 'TOTAL:',
    'Presupuesto #%(pk)s: se sirvieron del stock de productos terminados (no se vuelven a producir): %(detalle)s.': 'Budget #%(pk)s: served from the finished products stock (will not be produced again): %(detalle)s.',
    'Presupuesto #%(pk)s: se tomaron piezas del stock (no se vuelven a imprimir): %(detalle)s.': 'Budget #%(pk)s: parts were taken from stock (will not be printed again): %(detalle)s.',
    '%(item)s (faltaron %(missing)s)': '%(item)s (%(missing)s missing)',
    'Presupuesto #%(pk)s aprobado y en cola. Ojo: el stock no alcanzó al descontar: %(items)s. Quedó en cero y conviene reponer.': 'Budget #%(pk)s approved and queued. Note: stock was not enough when deducting: %(items)s. It reached zero and should be restocked.',
    'Presupuesto #%(pk)s aprobado y servido 100%% del stock: NO genera producción. Está LISTO PARA ENTREGAR — usá la acción «Marcar como entregado» para completarlo.': 'Budget #%(pk)s approved and served 100%% from stock: it does NOT generate production. It is READY TO DELIVER — use the «Mark as delivered» action to complete it.',
    'Presupuesto #%(pk)s aprobado: se descontó el inventario y se generó la cola de producción.': 'Budget #%(pk)s approved: inventory was deducted and the production queue was generated.',
    'Aprobar presupuesto(s) y generar cola de producción': 'Approve budget(s) and generate production queue',
    'Marcar como entregado (completar pedido listo de stock)': 'Mark as delivered (complete a stock-ready order)',
    'Presupuesto #%(pk)s: no está listo para entregar (o tiene producción pendiente, o no está aprobado/servido de stock). No se completó.': 'Budget #%(pk)s: not ready to deliver (either it has pending production, or it is not approved/served from stock). It was not completed.',
    'Presupuesto #%(pk)s marcado como entregado y completado.': 'Budget #%(pk)s marked as delivered and completed.',
    'Presupuesto #%(pk)s cancelado. No había inventario que devolver.': 'Budget #%(pk)s cancelled. There was no inventory to return.',
    '%(n)s trabajo(s) cancelado(s)': '%(n)s job(s) cancelled',
    'filamento devuelto: %(det)s': 'filament returned: %(det)s',
    'agregados devueltos: %(det)s': 'add-ons returned: %(det)s',
    'productos terminados devueltos: %(det)s': 'finished products returned: %(det)s',
    'piezas al stock: %(det)s': 'parts to stock: %(det)s',
    'Presupuesto #%(pk)s cancelado. Se revirtió el inventario — ': 'Budget #%(pk)s cancelled. Inventory was reverted — ',
    'Cancelar presupuesto(s) y devolver el inventario': 'Cancel budget(s) and return the inventory',
    'Presupuesto #%(pk)s ya estaba cancelado.': 'Budget #%(pk)s was already cancelled.',
    'Semana': 'Week',
    'Año': 'Year',
    'Sem ': 'Wk ',
    '%(n).1f días': '%(n).1f days',
    'Sin máquina': 'No machine',
    '%(conv)s/%(sent)s enviados': '%(conv)s/%(sent)s sent',
    'Métricas 3darg — %(period)s (%(range)s)': '3darg Metrics — %(period)s (%(range)s)',
    'VENTAS': 'SALES',
    'Facturación aprobada': 'Approved billing',
    'Presupuestos aprobados': 'Approved budgets',
    'Ticket promedio': 'Average ticket',
    'Venta diaria promedio': 'Average daily sales',
    'Enviados / Aprobados': 'Sent / Approved',
    'Tasa de conversión': 'Conversion rate',
    'Margen bruto': 'Gross margin',
    'Tiempo de ciclo (aprob.→entrega)': 'Cycle time (approval→delivery)',
    'PRODUCCIÓN': 'PRODUCTION',
    'Piezas impresas': 'Printed parts',
    'Horas impresas': 'Printed hours',
    'Reimpresiones por falla': 'Reprints due to failure',
    'Tasa de reimpresión': 'Reprint rate',
    'Cumplimiento de entrega': 'On-time delivery',
    'INVENTARIO / COSTOS': 'INVENTORY / COSTS',
    'Gasto en compras': 'Purchase spending',
    'N° de compras': 'No. of purchases',
    'Consumo de material ($)': 'Material consumption ($)',
    'Filamento consumido (g)': 'Filament consumed (g)',
    'Insumos bajo stock mínimo': 'Supplies below minimum stock',
    'Facturación': 'Billing',
    'Facturación por %(period)s': 'Billing per %(period)s',
    'Productos': 'Products',
    'Producto': 'Product',
    'Cantidad vendida': 'Quantity sold',
    'Clientes': 'Clients',
    'Máquina': 'Machine',
    'Trabajos': 'Jobs',
    'KPIs del negocio por período. Ventas por <b>fecha de aprobación</b>, producción por\n    <b>fin de impresión</b>, compras por <b>fecha de confirmación</b>. El embudo y el stock bajo\n    son una foto del estado actual (no dependen del período).': 'Business KPIs by period. Sales by <b>approval date</b>, production by\n    <b>print end</b>, purchases by <b>confirmation date</b>. The funnel and low stock\n    are a snapshot of the current state (independent of the period).',
    'Ventas': 'Sales',
    'Conversión': 'Conversion',
    'Tiempo de ciclo': 'Cycle time',
    'Embudo de estados (ahora)': 'Status funnel (now)',
    'Beneficio del mes': 'Profit this month',
    'Beneficio': 'Profit',
    'Top productos por beneficio:': 'Top products by profit:',
    'Productos más vendidos (cantidad)': 'Best-selling products (quantity)',
    'Sin ventas en el período.': 'No sales in the period.',
    'Productos más vendidos ($)': 'Best-selling products ($)',
    'Top clientes ($)': 'Top clients ($)',
    'Top clientes (cantidad)': 'Top clients (quantity)',
    'Ventas del negocio por período, por fecha de aprobación. Enfoque comercial: volumen y eficiencia de ventas, sin costos de producción ni rentabilidad.': (
        'Business sales by period, by approval date. Commercial focus: sales volume and '
        'efficiency, without production costs or profitability.'
    ),
    'Ver Cobros en el listado de Ventas': 'See Payments in the Sales list',
    'De la facturación de los pedidos listados abajo (según los filtros aplicados), cuánto ya se cobró y cuánto sigue pendiente.': (
        'Of the billing of the orders listed below (per the filters applied), how much has '
        'already been collected and how much is still pending.'
    ),
    'Sin ventas para mostrar.': 'No sales to show.',
    'Método': 'Method',
    'Horas impresas por máquina': 'Printed hours per machine',
    'Uso por máquina': 'Usage per machine',
    'Horas': 'Hours',
    'No se imprimió nada en el período.': 'Nothing was printed in the period.',
    'Inventario y costos': 'Inventory and costs',
    'Filamento consumido': 'Filament consumed',
    'Material': 'Material',
    'Mano de obra': 'Labor',
    'Máquina': 'Machine',
    'Agregados': 'Add-ons',
    'Material (con merma)': 'Material (with waste)',
    'Horas de máquina': 'Machine hours',
    'Costo de máquina': 'Machine cost',
    'Total costo de producción': 'Total production cost',
    'Top filamentos:': 'Top filaments:',
    'Top agregados:': 'Top add-ons:',
    'Impresoras más usadas (horas reales):': 'Most used printers (actual hours):',
    'COSTOS DE PRODUCCIÓN (período actual)': 'PRODUCTION COSTS (current period)',
    'RESULTADO (período actual)': 'RESULT (current period)',
    'Ingresos (facturación real)': 'Income (real billing)',
    'Costos de producción': 'Production costs',
    'Gastos operativos': 'Operating expenses',
    'Beneficio bruto (ingresos − producción)': 'Gross profit (income − production)',
    'Beneficio neto (− gastos operativos)': 'Net profit (− operating expenses)',
    'Composición del costo de producción': 'Production cost breakdown',
    'Ver desglose completo: materiales, agregados y máquinas del período':
        'View full breakdown: materials, add-ons and machines for the period',
    'Desglose completo: materiales, agregados y máquinas del período':
        'Full breakdown: materials, add-ons and machines for the period',
    'Materiales usados': 'Materials used',
    'Filamento': 'Filament',
    'Gramos': 'Grams',
    'Costo': 'Cost',
    'Sin consumo de material en el período.': 'No material used in the period.',
    'Agregados usados': 'Add-ons used',
    'Agregado': 'Add-on',
    'Cantidad': 'Quantity',
    'Sin consumo de agregados en el período.': 'No add-ons used in the period.',
    'Máquinas usadas': 'Machines used',
    'Sin producción terminada en el período.': 'No finished production in the period.',
    'Resultado': 'Result',
    'Ingresos': 'Income',
    'Beneficio bruto': 'Gross profit',
    'Beneficio neto': 'Net profit',
    'Ingresos − producción': 'Income − production',
    '− gastos operativos': '− operating expenses',
    'Gastos extraordinarios': 'Extraordinary expenses',
    'Gastos extraordinarios (informativo)': 'Extraordinary expenses (informational)',
    'Informativo, no afecta el beneficio neto': 'Informational, does not affect net profit',
    'Beneficio neto final': 'Final net profit',
    '− gastos operativos y extraordinarios': '− operating and extraordinary expenses',
    'Beneficio neto final (− gastos operativos y extraordinarios)':
        'Final net profit (− operating and extraordinary expenses)',
    'Beneficio neto − gastos extraordinarios': 'Net profit − extraordinary expenses',
    # Panel de ventas (cobros)
    'Estado de venta': 'Sale status',
    "Si el cliente ya pagó este pedido. Es independiente del estado de producción (un pedido puede estar Aprobado o Completado y seguir Pendiente de pago).":
        "Whether the client has already paid for this order. It is independent from the production status (an order can be Approved or Completed and still be Payment pending).",
    'Pendiente de pago': 'Payment pending',
    'Pago parcial': 'Partial payment',
    'Pagado': 'Paid',
    'Método de pago': 'Payment method',
    'Cómo pagó (o va a pagar) el cliente. Se puede dejar vacío.':
        'How the client paid (or will pay). It can be left empty.',
    'Tarjeta': 'Card',
    'Venta': 'Sale',
    'Panel de ventas': 'Sales panel',
    'Panel de ventas (cobros)': 'Sales panel (payments)',
    'Cobrado': 'Collected',
    'Pendiente de cobro': 'Pending collection',
    'Por estado de cobro': 'By payment status',
    'Por método de pago': 'By payment method',
    'PANEL DE VENTAS (cobros)': 'SALES PANEL (payments)',
    'Pedidos': 'Orders',
    'Sin especificar': 'Not specified',
    '$ / U': '$ / U',
    'Extras (agregados)': 'Extras (add-ons)',
    'Observaciones': 'Notes',
    '%(n)d productos': '%(n)d products',
    'Beneficio': 'Profit',
    # Split de Métricas en "Panel de métricas" (producción/inventario/costos/
    # resultado) + "Panel de ventas" (ventas/cobros), cada uno con su intro y
    # su link cruzado al otro.
    'KPIs del negocio por período: producción, inventario, costos y resultado. Producción por fin de impresión, compras por fecha de confirmación; el stock bajo es una foto del estado actual (no depende del período).':
        'Business KPIs by period: production, inventory, costs and result. Production by print end, purchases by confirmation date; low stock is a snapshot of the current state (independent of the period).',
    'Ver Panel de ventas (facturación, conversión, cobros)': 'View Sales panel (billing, conversion, payments)',
    'Ver Panel de métricas (producción, inventario, costos y resultado)': 'View Metrics panel (production, inventory, costs and result)',
    # Producción/costos se separaron del Panel de métricas: Producción pasó al
    # Tablero de producción, Costos de producción a su propio "Panel de
    # costos".
    'KPIs del negocio por período: inventario y resultado. Compras por fecha de confirmación; el stock bajo es una foto del estado actual (no depende del período).':
        'Business KPIs by period: inventory and result. Purchases by confirmation date; low stock is a snapshot of the current state (independent of the period).',
    'Ver Panel de costos (composición del costo de producción)': 'View Costs panel (production cost breakdown)',
    'Ver Tablero de producción (piezas impresas, horas, uso por máquina)': 'View Production board (pieces printed, hours, usage per machine)',
    'Ver Panel de métricas (producción, inventario y resultado)': 'View Metrics panel (production, inventory and result)',
    'Panel de costos': 'Costs panel',
    'Composición del costo de producción por período: material, mano de obra, máquina y agregados, promedio de lo aprobado. Sin ventas ni resultado.':
        'Production cost breakdown by period: material, labor, machine and add-ons, average of what was approved. No sales or result.',
    # "Inventario y costos" se separó del Panel de métricas al final del
    # Panel de costos: ahora Panel de métricas solo muestra Resultado.
    'Resultado del negocio por período: ingresos, costos de producción, gastos operativos y beneficio.':
        'Business result by period: revenue, production costs, operating expenses and profit.',
    'Ver Panel de costos (composición del costo de producción e inventario)':
        'View Costs panel (production cost breakdown and inventory)',
    'Ver Panel de gastos (desglose de gastos operativos por categoría)':
        'View Expenses panel (operating expenses breakdown by category)',
    'Material, mano de obra, máquina y agregados de lo vendido · ver desglose en Panel de costos':
        'Material, labor, machine and add-ons of what was sold · see breakdown in Costs panel',
    'Gastos de estructura del período (por fecha del gasto), sin extraordinarios · ver desglose en Panel de gastos':
        'Structural expenses for the period (by expense date), excluding extraordinary ones · see breakdown in Expenses panel',
    'Ver Panel de métricas (resultado)': 'View Metrics panel (result)',
    'Composición del costo de producción por período: material, mano de obra, máquina y agregados, promedio de lo aprobado. Inventario y compras abajo. Sin ventas ni resultado.':
        'Production cost breakdown by period: material, labor, machine and add-ons, average of what was approved. Inventory and purchases below. No sales or result.',
    'Producción del mes': 'Production this month',
    'Ventas del negocio por período, por fecha de aprobación.': 'Business sales by period, by approval date.',
    'Cobros': 'Payments',
    'De la Facturación de arriba, cuánto ya se cobró y cuánto sigue pendiente, según el estado de cobro y el método de pago cargados desde el listado de Ventas.':
        'Of the Billing above, how much has already been collected and how much is still pending, based on the payment status and payment method loaded from the Sales listing.',
    # Panel de métricas: margen % en Resultado, "Valor del inventario" (foto
    # actual) y "Distribución de ingresos" (reparto del beneficio neto entre
    # los socios, modelo Socio nuevo).
    'Resultado del negocio por período: ingresos, costos de producción, gastos operativos, beneficio (con margen %%), valor del inventario y reparto entre socios.':
        'Business result by period: revenue, production costs, operating expenses, profit (with margin %%), inventory value and partner split.',
    'Valor del inventario': 'Inventory value',
    'Materia prima': 'Raw material',
    'Filamentos + agregados': 'Filaments + add-ons',
    'Productos y piezas terminados': 'Finished products and pieces',
    'Ya fabricados, a la espera de venderse/armarse': 'Already made, waiting to be sold/assembled',
    'Total inmovilizado': 'Total tied up',
    'Distribución de ingresos': 'Income distribution',
    'Socio': 'Partner',
    'Le corresponde': 'Share',
    # budgets/models.py — modelo Socio
    'Nombre': 'Name',
    'Porcentaje de participación': 'Profit share percentage',
    '% del beneficio neto del período que le corresponde a este socio.':
        '%% of the period\'s net profit that goes to this partner.',
    'Activo': 'Active',
    'Los socios inactivos no aparecen en la Distribución de ingresos.':
        'Inactive partners do not appear in the Income distribution.',
    'Socios': 'Partners',
    # Export a Excel: margen %, valor del inventario y distribución de ingresos
    'Margen bruto (%)': 'Gross margin (%)',
    'Margen neto (%)': 'Net margin (%)',
    'VALOR DEL INVENTARIO (foto actual)': 'INVENTORY VALUE (current snapshot)',
    'Materia prima (filamentos y agregados)': 'Raw material (filaments and add-ons)',
    'Total': 'Total',
    'DISTRIBUCIÓN DE INGRESOS (reparto del beneficio neto del período)':
        'INCOME DISTRIBUTION (split of the period\'s net profit)',
    # Fecha de cobro (Presupuesto) — dispara la autogeneración de un
    # MovimientoCaja borrador (ver app `caja`).
    'Fecha de cobro': 'Payment date',
    'Cuándo entró realmente la plata (puede ser bien distinta de la fecha de aprobación). Se completa sola al marcar "Pagado" si está vacía, pero se puede ajustar a mano. La usa el Panel de caja para medir cobros reales por fecha, no por aprobación.':
        'When the money actually came in (can be quite different from the approval date). It is filled in automatically when marked as "Paid" if it is empty, but it can be adjusted by hand. The Cash flow panel uses it to measure real payments by date, not by approval.',
}

PRODUCTION = {
    'de': 'from',
    'Activa': 'Active',
    'Si está inactiva, no se le asignan trabajos nuevos ni cuenta para la cola.':
        'If inactive, no new jobs are assigned to it and it does not count toward the queue.',
    'Imprime multicolor (AMS)': 'Prints multicolor (AMS)',
    'Marcá si la máquina puede imprimir piezas de varios colores en '
    'simultáneo (ej. Bambu Lab con AMS). La Ender no lo soporta.':
        'Check this if the machine can print parts in several colors at once '
        '(e.g. Bambu Lab with AMS). The Ender does not support it.',
    'Costo por hora ($/h)': 'Cost per hour ($/h)',
    'Costo horario de la máquina (amortización, energía, mantenimiento). '
    'Se usa para calcular la depreciación acumulada: horas impresas × este costo.':
        'Hourly cost of the machine (amortization, power, maintenance). '
        'Used to compute accumulated depreciation: hours printed × this cost.',
    'Horas impresas (acumuladas)': 'Hours printed (accumulated)',
    'Horas de impresión de los trabajos ya terminados en esta máquina. '
    'Se recalcula automáticamente al marcar un trabajo como Impreso.':
        'Print hours of the jobs already finished on this machine. '
        'Recalculated automatically when a job is marked as Printed.',
    'Máquina (impresora)': 'Machine (printer)',
    'Máquinas (impresoras)': 'Machines (printers)',
    'En cola': 'Queued',
    'Imprimiendo': 'Printing',
    'Impreso': 'Printed',
    'Pieza concreta que imprime este trabajo. Si está vacío es un '
    'trabajo a nivel producto (modo anterior).':
        'Specific part this job prints. If empty, it is a product-level '
        'job (legacy mode).',
    'Cantidad de piezas a imprimir': 'Quantity of parts to print',
    'Unidades de la pieza que hay que imprimir para este pedido.':
        'Units of the part that must be printed for this order.',
    'Máquina asignada. El sistema recomienda una, podés cambiarla.':
        'Assigned machine. The system recommends one, you can change it.',
    'Orden en la cola': 'Order in the queue',
    'Posición dentro de la cola de la máquina (menor = primero).':
        "Position within the machine's queue (lower = first).",
    'Inicio estimado': 'Estimated start',
    'Fin de impresión estimado': 'Estimated print end',
    'Inicio real': 'Actual start',
    'Fin real': 'Actual end',
    'Material descontado': 'Material deducted',
    'Se marca cuando se descontó el filamento de este trabajo (al aprobar el pedido).':
        "Set when this job's filament has been deducted (when the order is approved).",
    'Sobrante sumado a stock': 'Surplus added to stock',
    'Se marca cuando, al imprimirse, la sobrante del último gcode se '
    'sumó al stock de la pieza.':
        'Set when, upon printing, the surplus of the last gcode was '
        "added to the part's stock.",
    'Guardado en el historial': 'Saved to history',
    'Se marca cuando, al imprimirse, el trabajo se guardó en el '
    'historial de la máquina. Evita duplicar el registro.':
        'Set when, upon printing, the job was saved to the '
        "machine's history. Prevents duplicate records.",
    '%(nombre)s ×%(qty)s — Pedido #%(pid)s (%(cliente)s)':
        '%(nombre)s ×%(qty)s — Order #%(pid)s (%(cliente)s)',
    'Título': 'Title',
    'Horas de impresión': 'Print hours',
    'Finalizado el': 'Finished on',
    'Impresión del historial': 'History print',
    'Historial de impresiones': 'Print history',
    'Trabajo de producción': 'Production job',
    'Trabajos de producción': 'Production jobs',
    'Tablero de producción': 'Production dashboard',
    "'%(nombre)s' es multicolor y '%(machine)s' no "
    "imprime multicolor. Asigná una máquina con AMS.":
        "'%(nombre)s' is multicolor and '%(machine)s' does not "
        "print multicolor. Assign a machine with AMS.",
    'Solo se puede marcar obsoleta una impresión por pieza.':
        'Only a per-part print can be marked obsolete.',
    'Solo se puede marcar obsoleta una impresión En cola o '
    'Imprimiendo (todavía no terminada).':
        'Only a Queued or Printing print (not yet finished) can be '
        'marked obsolete.',
    'Esta impresión no tiene material descontado, no hay nada que '
    'reponer.':
        'This print has no material deducted, there is nothing to '
        'restock.',
    'Impresión %(pieza)s (%(producto)s) ×%(quantity)s':
        'Print %(pieza)s (%(producto)s) ×%(quantity)s',
    ' (faltaron %(shortage)s g: quedó en negativo)':
        ' (%(shortage)s g short: went negative)',
    'Impresión %(producto)s ×%(quantity)s':
        'Print %(producto)s ×%(quantity)s',
    'Impresión obsoleta %(pieza)s (%(producto)s): '
    'se perdieron %(scrap)s g, vuelven %(devuelto)s g al stock. '
    'Se reimprime.':
        'Obsolete print %(pieza)s (%(producto)s): '
        '%(scrap)s g were lost, %(devuelto)s g return to stock. '
        'It will be reprinted.',
    'Trabajos en cola': 'Jobs in queue',
    'Depreciación acumulada': 'Accumulated depreciation',
    "'%(name)s' quedó inactiva: %(count)s trabajo(s) en cola se "
    "liberaron (sin máquina). Reasignalos a otra impresora.":
        "'%(name)s' became inactive: %(count)s job(s) in queue were "
        "released (no machine). Reassign them to another printer.",
    "'%(name)s' dejó de imprimir multicolor: %(count)s trabajo(s) "
    "multicolor en cola se liberaron (sin máquina). Reasignalos a "
    "una impresora con AMS.":
        "'%(name)s' stopped printing multicolor: %(count)s multicolor "
        "job(s) in queue were released (no machine). Reassign them to "
        "a printer with AMS.",
    'Marcar impresión obsoleta (reimprimir)': 'Mark print obsolete (reprint)',
    'Diseño': 'Design',
    '▶ Marcar como Imprimiendo': '▶ Mark as Printing',
    '✅ Marcar como Impreso': '✅ Mark as Printed',
    '%(count)s trabajo(s) se ignoraron (ya estaban Impresos o '
    'Cancelados).':
        '%(count)s job(s) were ignored (already Printed or Cancelled).',
    '%(count)s trabajo(s) actualizados.': '%(count)s job(s) updated.',
    ':package: *%(pieza)s* (x%(cantidad)s) del pedido '
    '#%(pedido)s — %(cliente)s se terminó de imprimir.':
        ':package: *%(pieza)s* (x%(cantidad)s) from order '
        '#%(pedido)s — %(cliente)s finished printing.',
    ':arrow_forward: *%(pieza)s* (x%(cantidad)s) del pedido '
    '#%(pedido)s — %(cliente)s se puso a imprimir en '
    '*%(maquina)s*. Fin estimado: %(fin)s.':
        ':arrow_forward: *%(pieza)s* (x%(cantidad)s) from order '
        '#%(pedido)s — %(cliente)s started printing on '
        '*%(maquina)s*. Estimated finish: %(fin)s.',
    '%(count)s trabajo(s) no se pueden marcar obsoletos '
    '(deben ser por pieza, En cola/Imprimiendo y con material '
    'descontado). Se ignoraron.':
        '%(count)s job(s) cannot be marked obsolete '
        '(they must be per-part, Queued/Printing and with material '
        'deducted). They were ignored.',
    '%(grams)s g de %(item)s': '%(grams)s g of %(item)s',
    "Impresión '%(job)s' marcada obsoleta y devuelta a la cola: "
    "se perdieron %(scrap)s g; volvieron al stock "
    "%(devuelto)s. Se reimprime y vuelve a descontar el "
    "material al terminar.":
        "Print '%(job)s' marked obsolete and returned to the queue: "
        "%(scrap)s g were lost; %(devuelto)s returned to stock. "
        "It will be reprinted and will deduct the material again when finished.",
    '0 g': '0 g',
    'Marcar impresiones obsoletas': 'Mark prints obsolete',
    'Inicio est.': 'Est. start',
    'Fin impr. est.': 'Est. print end',
    'Fin impr. real': 'Actual print end',
    "Trabajo '%(obj)s' impreso: %(surplus)s unidad(es) sobrante(s) "
    "se sumaron al stock de la pieza.":
        "Job '%(obj)s' printed: %(surplus)s surplus unit(s) "
        "were added to the part's stock.",
    "El presupuesto #%(id)s pasó a "
    "'%(status)s' según su cola de "
    "producción.":
        "Budget #%(id)s moved to "
        "'%(status)s' according to its production "
        "queue.",
    'Cola de producción': 'Production queue',
    'Libre ahora': 'Free now',
    'Ventana de carga: <b>%(window)s</b>. Las máquinas imprimen de corrido (un trabajo\n'
    '    puede cruzar la noche), pero un trabajo nuevo solo arranca dentro de esa franja.\n'
    '    El post-proceso se suma después, sobre la fecha de entrega de cada presupuesto.':
        'Loading window: <b>%(window)s</b>. Machines print continuously (a job\n'
        '    may cross the night), but a new job only starts within that window.\n'
        "    Post-processing is added afterward, on each quote's delivery date.",
    'Cola por máquina': 'Queue per machine',
    'Libre:': 'Free:',
    'Inicio': 'Start',
    'Fin impr.': 'Print end',
    'imprimiendo': 'printing',
    'Sin trabajos en cola.': 'No jobs in queue.',
    'No hay máquinas activas. Cargá máquinas en "Máquinas (impresoras)".':
        'There are no active machines. Add machines under "Machines (printers)".',
    '%(n)s trabajo(s) sin máquina asignada.':
        '%(n)s job(s) with no machine assigned.',
    'Asignales una máquina en "Trabajos de producción" para que entren a la cola.':
        'Assign them a machine under "Production jobs" so they enter the queue.',
    '%(n)s trabajo(s) siguen como "imprimiendo" pero su fin estimado ya pasó.':
        '%(n)s job(s) are still "printing" but their estimated finish already passed.',
    'Seguramente ya terminaron: marcalos como "Impreso" en la cola o en "Trabajos de producción" (el estado nunca cambia solo).':
        'They probably finished already: mark them as "Printed" in the queue or under "Production jobs" (the status never changes on its own).',
    'atrasado': 'overdue',
    '¿Marcar este trabajo como Impreso?': 'Mark this job as Printed?',
    'Ese trabajo ya estaba Impreso o Cancelado.': 'That job was already Printed or Cancelled.',
    "Trabajo '%(job)s' marcado como Impreso.": "Job '%(job)s' marked as Printed.",
    'Empezar': 'Start',
    'Ese trabajo ya no está En cola.': 'That job is no longer In queue.',
    "Trabajo '%(job)s' arrancado (Imprimiendo).": "Job '%(job)s' started (Printing).",
    "Trabajo '%(job)s' se pasó a la máquina libre '%(maquina)s' para no dejarla parada.":
        "Job '%(job)s' was moved to the free machine '%(maquina)s' so it doesn't sit idle.",
    'Últimos impresos por máquina': 'Latest prints per machine',
    'Finalizado': 'Finished',
    'Todavía no hay impresiones terminadas.': 'No finished prints yet.',
    'Cola total': 'Full queue',
    'Máquina / estado': 'Machine / status',
    'No hay trabajos en cola.': 'There are no jobs in the queue.',
    'Vista general de producción. Ventana de carga <b>%(window)s</b>. Los tiempos son\n'
    '    estimados según la cola actual; el post-proceso se suma sobre la entrega de cada presupuesto.':
        'Production overview. Loading window <b>%(window)s</b>. Times are\n'
        "    estimated from the current queue; post-processing is added on each quote's delivery.",
    'imprimiendo ahora': 'printing now',
    'en cola (sin arrancar)': 'queued (not started)',
    'horas de impresión pendientes': 'pending print hours',
    'minutos de impresión pendientes': 'minutes of pending printing',
    '= %(total_pending_hours_equiv)s': '= %(total_pending_hours_equiv)s',
    'pedidos en producción': 'orders in production',
    'Qué se está imprimiendo': 'What is printing',
    'próximo': 'next',
    'Termina:': 'Finishes:',
    '%(n)s en cola en esta máquina': '%(n)s queued on this machine',
    'Libre — sin trabajos en cola.': 'Free — no jobs in queue.',
    'No hay máquinas activas.': 'There are no active machines.',
    'Máquinas fuera de servicio': 'Machines out of service',
    'inactiva': 'inactive',
    'Sin nota. Anotá qué está roto en la máquina (campo "Notas").':
        'No note. Write down what is broken on the machine ("Notes" field).',
    'Trabajos sin máquina asignada': 'Jobs with no machine assigned',
    'Estos trabajos no tienen impresora asignada (sin máquina o máquina inactiva). Asignales una desde "Trabajos de producción" para que entren en la cola.':
        'These jobs have no printer assigned (no machine or inactive machine). Assign one from "Production jobs" so they enter the queue.',
    'Próximas entregas': 'Upcoming deliveries',
    'Entrega estimada': 'Estimated delivery',
    '(fijada a mano)': '(set manually)',
    'No hay pedidos en producción con fecha de entrega.':
        'There are no orders in production with a delivery date.',
    'Comprar materia prima': 'Buy raw material',
    'Después de aprobar los pedidos, estos insumos quedaron por debajo del mínimo (un stock negativo significa que ya te comprometiste con más de lo que tenías). Comprá al menos lo indicado antes de la fecha en que la máquina lo necesita.':
        'After approving the orders, these supplies fell below the minimum (a negative stock means you already committed to more than you had). Buy at least the indicated amount before the date the machine needs it.',
    'Stock actual (g)': 'Current stock (g)',
    'Mínimo (g)': 'Minimum (g)',
    'Comprar (g)': 'Buy (g)',
    'Se necesita aprox.': 'Needed approx.',
    'Stock actual': 'Current stock',
    'Mínimo': 'Minimum',
    'Comprar': 'Buy',
    'Todos los insumos están por encima de su stock mínimo. No hace falta comprar.':
        'All supplies are above their minimum stock. No need to buy.',
    'Estas impresiones salieron mal y se van a <b>reimprimir</b>. Cargá cuántos\n'
    '    <b>gramos de filamento se perdieron</b> en cada impresión fallida. La diferencia\n'
    '    entre el total de la pieza y lo perdido <b>vuelve al stock de filamento</b>; la\n'
    '    pieza vuelve a la cola y al reimprimirse vuelve a descontar el material completo.\n'
    '    Los agregados no se tocan (se usan recién al armar la pieza ya impresa).':
        'These prints came out wrong and will be <b>reprinted</b>. Enter how many\n'
        '    <b>grams of filament were lost</b> on each failed print. The difference\n'
        "    between the part's total and what was lost <b>returns to filament stock</b>; the\n"
        '    part goes back to the queue and, when reprinted, deducts the full material again.\n'
        '    Aggregates are not touched (they are used only when assembling the already-printed part).',
    'Impresión': 'Print',
    'Pieza / Producto': 'Part / Product',
    'Total filamento (g)': 'Total filament (g)',
    'Gramos perdidos (obsoleto)': 'Grams lost (obsolete)',
    'Marcar obsoletas y reimprimir': 'Mark obsolete and reprint',
    'Cancelar': 'Cancel',
    'No se puede perder más que el total de filamento de la pieza.':
        "You cannot lose more than the part's total filament.",
    'Trabajo': 'Job',
    'Máquina': 'Machine',
    'Corridas de gcode': 'Gcode runs',
    'Abierto': 'Open',
    'Cierre': 'Closed',
    'Tramo de impresión': 'Print segment',
    'Tramos de impresión': 'Print segments',
    "Trabajo '%(obj)s' pasado de máquina mientras imprimía: "
    "las corridas que ya se hicieron quedan a nombre de la "
    "máquina anterior; de acá en más cuentan para "
    "'%(maquina)s'.":
        "Job '%(obj)s' moved to another machine while printing: "
        "the runs already done stay credited to the "
        "previous machine; from now on they count for "
        "'%(maquina)s'.",
    "Trabajo '%(obj)s' no se le cambió la máquina desde acá "
    "porque está Imprimiendo: abrí el trabajo (o usá "
    "\"Cambiar de máquina\" desde la cola/tablero) para "
    "reasignarlo sin perder de dónde salió cada corrida.":
        "Job '%(obj)s' was not moved to another machine from "
        "here because it is Printing: open the job (or use "
        "\"Change machine\" from the queue/dashboard) to "
        "reassign it without losing which machine did which run.",
    'Cambiar de máquina': 'Change machine',
    'Corrida impresa': 'Run printed',
    'Pedido impreso': 'Order printed',
    '¿Marcar este pedido como impreso?': 'Mark this order as printed?',
    'Este trabajo está Imprimiendo. ¿Confirmás cambiarlo de máquina? '
    'Las corridas que ya se hicieron van a quedar a nombre de la '
    'máquina anterior.':
        'This job is Printing. Are you sure you want to change its '
        'machine? The runs already done will stay credited to the '
        'previous machine.',
    # production/models.py — HerramientaCategoria / Herramienta / MantenimientoHerramienta
    'Categoría de herramienta': 'Tool category',
    'Categorías de herramienta': 'Tool categories',
    'Ej: Termoformadora de mesa, Sacabocados manual.':
        'E.g.: Tabletop thermoformer, Manual hole punch.',
    'Categoría': 'Category',
    'Número de serie': 'Serial number',
    'Ubicación': 'Location',
    'Fecha de compra': 'Purchase date',
    'Costo de adquisición ($)': 'Acquisition cost ($)',
    'Comprobante / factura': 'Receipt / invoice',
    'Referencia del comprobante (ej: "Factura A 0001-00001234"). No '
    'se adjunta archivo: lo subido a /media no persiste en producción '
    '(Vercel es serverless).':
        'Reference for the receipt (e.g.: "Invoice A 0001-00001234"). No '
        'file is attached: anything uploaded to /media does not persist '
        'in production (Vercel is serverless).',
    'Medio de pago': 'Payment method',
    'Cómo se pagó. Efectivo/Transferencia/Mercado Pago/Ualá generan '
    'un borrador en el Panel de caja para revisar y confirmar; '
    'Tarjeta y cuotas se cargan a mano.':
        'How it was paid. Cash/Bank transfer/Mercado Pago/Ualá generate '
        'a draft in the Cash panel to review and confirm; Card and '
        'installments are always entered by hand.',
    'Mercado Pago': 'Mercado Pago',
    'Ualá': 'Ualá',
    'Cuota actual': 'Current installment',
    'Si se compró en cuotas, qué número de cuota es este pago puntual '
    '(se carga igual que un Gasto: una cuota por pago real).':
        'If it was bought in installments, which installment number this '
        'particular payment is (entered the same way as an Expense: one '
        'installment per real payment).',
    'Cuotas totales': 'Total installments',
    'Se deprecia': 'Depreciates',
    'Activalo solo si este bien tiene valor de reventa y tiene sentido '
    'depreciarlo (ej: una termoformadora). Dejalo apagado para '
    'herramientas sin valor de reventa (ej: un sacabocados).':
        'Turn it on only if this asset has resale value and it makes '
        'sense to depreciate it (e.g. a thermoformer). Leave it off for '
        'tools with no resale value (e.g. a hole punch).',
    'Vida útil (meses)': 'Useful life (months)',
    'Requerido si "Se deprecia" está activo.':
        'Required if "Depreciates" is on.',
    'Valor residual ($)': 'Residual value ($)',
    'Valor estimado al final de la vida útil (puede ser 0).':
        'Estimated value at the end of its useful life (can be 0).',
    'Fecha de baja': 'Retirement date',
    'Motivo de baja': 'Retirement reason',
    'Precio de venta ($)': 'Sale price ($)',
    'Si se vendió, cuánto se cobró por ella.':
        'If sold, how much it was sold for.',
    'En reparación': 'Under repair',
    'De baja': 'Retired',
    'Vendida': 'Sold',
    'Herramienta / bien de uso': 'Tool / fixed asset',
    'Herramientas': 'Tools',
    'Completá la vida útil (en meses) para depreciar este bien.':
        'Fill in the useful life (in months) to depreciate this asset.',
    'Compra herramienta #%(pk)s — %(nombre)s':
        'Tool purchase #%(pk)s — %(nombre)s',
    'Costo ($)': 'Cost ($)',
    'Proveedor / técnico': 'Supplier / technician',
    'Mantenimiento': 'Maintenance',
    'Mantenimientos': 'Maintenance records',
    # production/admin.py — HerramientaAdmin
    'Depreciación mensual': 'Monthly depreciation',
    'Valor contable neto': 'Net book value',
    'Identificación': 'Identification',
    'Adquisición': 'Acquisition',
    'Depreciación (opcional)': 'Depreciation (optional)',
    'Activá "Se deprecia" solo si este bien tiene valor de reventa y '
    'tiene sentido depreciarlo (ej: una termoformadora). Para '
    'herramientas sin valor de reventa (ej: un sacabocados), dejalo '
    'apagado.':
        'Turn on "Depreciates" only if this asset has resale value and '
        'it makes sense to depreciate it (e.g. a thermoformer). For '
        'tools with no resale value (e.g. a hole punch), leave it off.',
    'Baja / venta': 'Retirement / sale',
}

CAJA = {
    # caja/models.py — CuentaCaja
    'Nombre': 'Name',
    'Cuenta de caja': 'Cash account',
    'Cuentas de caja': 'Cash accounts',
    'Saldo inicial': 'Starting balance',
    'Monto real que esta cuenta tenía al momento de arrancar a usarla en el sistema, para no empezar en $0 artificial.':
        'The real amount this account had when it started being used in the system, so it does not start at an artificial $0.',
    'Fecha del saldo inicial': 'Starting balance date',
    'Desde cuándo vale el saldo inicial. Los movimientos confirmados se suman desde esta fecha en adelante.':
        'Since when the starting balance is valid. Confirmed movements are added from this date onward.',
    'Medio de pago que recibe': 'Payment method it receives',
    'Si esta cuenta recibe los cobros/pagos de un medio de pago puntual (ej: Efectivo, Mercado Pago), configuralo acá para que el sistema arme solo el borrador de caja al marcar un presupuesto como Pagado con ese medio. Dejalo vacío si esta cuenta no recibe autogeneración.':
        'If this account receives payments made with a specific payment method (e.g. Cash, Mercado Pago), configure it here so the system builds the cash draft automatically when a budget is marked as Paid with that method. Leave it empty if this account does not get autogeneration.',
    'Activa': 'Active',
    'Orden': 'Order',
    # caja/models.py — MovimientoCaja
    'Movimiento de caja': 'Cash movement',
    'Movimientos de caja': 'Cash movements',
    'Cuenta': 'Account',
    'Fecha': 'Date',
    'Fecha real del movimiento de plata (no la fecha del documento de origen, si tiene uno).':
        'The real date the money moved (not the date of the source document, if it has one).',
    'Tipo': 'Type',
    'Ingreso': 'Income',
    'Egreso': 'Expense',
    'Monto': 'Amount',
    'Siempre positivo; el signo lo da el tipo (Ingreso/Egreso).':
        'Always positive; the sign is given by the type (Income/Expense).',
    'Concepto': 'Concept',
    'Estado': 'Status',
    'Borrador': 'Draft',
    'Confirmado': 'Confirmed',
    'Descartado': 'Discarded',
    'Los movimientos cargados a mano nacen Confirmados. Los que genera el sistema automáticamente nacen en Borrador, para revisarlos y confirmarlos antes de que afecten el saldo real.':
        'Movements entered by hand start out Confirmed. Those generated automatically by the system start as Draft, so they can be reviewed and confirmed before affecting the real balance.',
    'Generado automáticamente': 'Automatically generated',
    'Si lo generó el sistema (a diferencia de cargado a mano).':
        'Whether the system generated it (as opposed to entered by hand).',
    'Presupuesto': 'Budget',
    'Compra': 'Purchase',
    'Gasto': 'Expense',
    'Herramienta': 'Tool',
    'El monto tiene que ser mayor a cero.': 'The amount must be greater than zero.',
    'Un movimiento de caja puede estar vinculado a lo sumo a un solo documento de origen (Presupuesto, Compra, Gasto o Herramienta).':
        'A cash movement can be linked to at most one source document (Budget, Purchase, Expense or Tool).',
    # caja/models.py — PanelCaja
    'Caja': 'Cash',
    'Panel de caja': 'Cash panel',
    # caja/admin.py
    'Saldo actual': 'Current balance',
    'Confirmar seleccionados': 'Confirm selected',
    'Movimiento #%(pk)s: %(error)s': 'Movement #%(pk)s: %(error)s',
    '%(n)s movimiento(s) confirmado(s).': '%(n)s movement(s) confirmed.',
    'Descartar seleccionados': 'Discard selected',
    '%(n)s movimiento(s) descartado(s).': '%(n)s movement(s) discarded.',
    # caja/templates/admin/caja/panel_caja.html
    'Este es el libro diario de caja <b>real</b>: cuándo entra y sale la plata de verdad, movimiento a movimiento, por cuenta. Es distinto del devengado que mide el':
        'This is the <b>real</b> cash daybook: when money actually comes in and out, movement by movement, by account. It is different from the accrual basis measured by the',
    '(costo de lo consumido, facturación por fecha de aprobación).':
        '(cost of what was consumed, billing by approval date).',
    'Descargar Excel': 'Download Excel',
    'Ingresos reales del período': 'Actual income for the period',
    'Egresos reales del período': 'Actual expenses for the period',
    'Saldo del período': 'Period balance',
    'Ingresos − Egresos': 'Income − Expenses',
    'Pendientes de confirmar': 'Pending confirmation',
    'Ver bandeja de revisión': 'See review inbox',
    '%(n_ingresos)s movimientos confirmados': '%(n_ingresos)s confirmed movements',
    '%(n_egresos)s movimientos confirmados': '%(n_egresos)s confirmed movements',
    'Saldo por cuenta (hoy)': 'Balance by account (today)',
    'No hay cuentas de caja activas cargadas.': 'No active cash accounts loaded.',
    'Total': 'Total',
    'Movimientos del período': 'Movements for the period',
    'No hay movimientos confirmados en este período.': 'No confirmed movements in this period.',
    # caja/metrics.py — export a Excel
    'Panel de caja 3darg — %(period)s (%(range)s)': 'Cash panel 3darg — %(period)s (%(range)s)',
    # gastos/models.py — autogeneración de MovimientoCaja al pagar un Gasto
    'Gasto #%(pk)s — %(concepto)s': 'Expense #%(pk)s — %(concepto)s',
}

# Cadenas de {% blocktranslate %}: el msgid real que arma Django usa
# %(var)s para las variables y DUPLICA el % literal (%%). Estas claves se
# verificaron extrayendo el msgid exacto con django ...template.templatize.
BLOCKTRANS = {
    # gastos/panel.html
    '%(n_gastos)s gasto(s)': '%(n_gastos)s expense(s)',
    'vs %(prev_label)s': 'vs %(prev_label)s',
    'antes: %(prev_total)s': 'before: %(prev_total)s',
    '%(meses_transcurridos)s mes(es)': '%(meses_transcurridos)s month(s)',
    'Evolución mensual (%(sel_year)s)': 'Monthly trend (%(sel_year)s)',
    '%% usado': '%% used',
    (
        'Gastos del negocio (administración, comercialización, suscripciones, IT)\n'
        '    por <b>fecha del gasto</b>. No incluye los <b>costos</b> de producción ni las compras de\n'
        '    insumos (eso va por Inventario y Métricas). Los totales, la evolución y el desglose por\n'
        '    categoría de esta sección incluyen <b>todos</b> los gastos; el resultado operativo vs ventas\n'
        '    usa solo los <b>operativos</b> (los extraordinarios se muestran aparte, más abajo).'
    ): (
        'Business expenses (administration, marketing, subscriptions, IT) by\n'
        '    <b>expense date</b>. It does not include production <b>costs</b> or supply purchases (those\n'
        '    go through Inventory and Metrics). The totals, trend and category breakdown in this section\n'
        '    include <b>all</b> expenses; the operating result vs sales uses only the <b>operating</b>\n'
        '    ones (extraordinary expenses are shown separately, below).'
    ),
    (
        'Solo gastos <b>operativos</b> (estructura del negocio). Los\n'
        '    <b>extraordinarios</b> (viajes, imprevistos) se muestran aparte, más abajo, para\n'
        '    no distorsionar esta lectura.'
    ): (
        'Only <b>operating</b> expenses (business structure). <b>Extraordinary</b>\n'
        '    expenses (trips, unforeseen costs) are shown separately, below, so they don\'t\n'
        '    distort this reading.'
    ),
    (
        'Incluyendo los %(gastos_extraordinarios)s de gastos extraordinarios del\n'
        '    período, el resultado final es %(resultado_final)s.'
    ): (
        'Including the %(gastos_extraordinarios)s of extraordinary expenses for the\n'
        '    period, the final result is %(resultado_final)s.'
    ),
    (
        'Gastos puntuales y no representativos del período (viajes, imprevistos).\n'
        '    No entran en el resultado operativo de arriba.'
    ): (
        "One-off, not representative expenses for the period (trips, unforeseen costs).\n"
        "    They don't count toward the operating result above."
    ),
    # budgets/metricas.html
    'Facturación por %(pl)s': 'Billing per %(pl)s',
    '%(reprints)s por falla': '%(reprints)s due to failure',
    '%(total_ent)s con fecha': '%(total_ent)s with a date',
    '%(n_compras)s compra/s': '%(n_compras)s purchase/s',
    (
        'Del período actual, sobre lo aprobado. Es el costo PROMEDIO de cada\n'
        '    producto: prorratea material y máquina asumiendo que las sobrantes de cada corrida se\n'
        '    terminan usando o vendiendo. No queda "congelado": si después cambia el costeo de un\n'
        '    producto, este número recalcula con el costo actual, aunque el período ya haya pasado.'
    ): (
        'For the current period, over what was approved. This is the AVERAGE cost of each\n'
        '    product: it prorates material and machine time assuming the leftovers from each run end\n'
        '    up being used or sold. It is not "frozen": if a product\'s costing changes later, this\n'
        '    number recalculates with the current cost, even if the period has already passed.'
    ),
    (
        'Ingresos (facturación real del período, sin cancelados ni pedidos para\n'
        '    stock) menos costos de producción menos gastos operativos (del Panel de gastos, por fecha\n'
        '    del gasto).'
    ): (
        'Income (real billing for the period, excluding cancelled orders and stock\n'
        '    orders) minus production costs minus operating expenses (from the Expenses panel, by expense\n'
        '    date).'
    ),
    (
        'Ingresos (facturación real del período, sin cancelados ni pedidos para\n'
        '    stock) menos costos de producción menos gastos operativos (del Panel de gastos, por fecha\n'
        '    del gasto). Los gastos <b>extraordinarios</b> (viajes, imprevistos) quedan afuera del\n'
        '    beneficio neto para no distorsionarlo; se muestran aparte, informativos.'
    ): (
        'Income (real billing for the period, excluding cancelled orders and stock\n'
        '    orders) minus production costs minus operating expenses (from the Expenses panel, by expense\n'
        '    date). <b>Extraordinary</b> expenses (trips, unforeseen costs) are left out of net\n'
        '    profit so they don\'t distort it; they are shown separately, for information.'
    ),
    (
        '<b>Beneficio neto</b> es el que refleja la salud operativa del negocio funcionando\n'
        '    normal (sin los extraordinarios). <b>Beneficio neto final</b> es lo que realmente quedó en el\n'
        '    período, incluyendo lo excepcional: es informativo, no el que hay que mirar para juzgar si el\n'
        '    negocio anda bien, porque un gasto puntual grande puede hundirlo un mes sin que eso signifique\n'
        '    un problema de fondo.'
    ): (
        '<b>Net profit</b> is the one that reflects the operating health of the business\n'
        '    running normally (without the extraordinary expenses). <b>Final net profit</b> is what actually\n'
        '    was left in the period, including the exceptional: it is informational, not the one to look at\n'
        '    to judge whether the business is doing well, because one big one-off expense can sink it for a\n'
        '    month without that being an underlying problem.'
    ),
    (
        'De los Ingresos de arriba, cuánto ya se cobró y cuánto sigue pendiente,\n'
        '    según el estado de cobro y el método de pago cargados en el Panel de ventas.'
    ): (
        'Of the Income above, how much has already been collected and how much is still\n'
        '    pending, based on the payment status and payment method loaded in the Sales panel.'
    ),
    # budgets/metricas.html — margen %, valor del inventario, distribución de
    # ingresos entre socios.
    'Ingresos − producción · %(margen_bruto_pct)s de margen':
        'Income − production · %(margen_bruto_pct)s margin',
    '− gastos operativos · %(margen_neto_pct)s de margen':
        '− operating expenses · %(margen_neto_pct)s margin',
    'Beneficio bruto − gastos operativos · %(margen_neto_pct)s de margen':
        'Gross profit − operating expenses · %(margen_neto_pct)s margin',
    (
        'Foto del inventario a HOY, no del período: cuánto dinero hay inmovilizado en\n'
        '    stock, valuado a costo actual. No es una venta ni un gasto, es capital\n'
        '    guardado en materia prima y en productos/piezas ya fabricados.'
    ): (
        "Snapshot of inventory as of TODAY, not the period: how much money is tied up\n"
        "    in stock, valued at current cost. It is not a sale or an expense, it's capital\n"
        "    held in raw material and in already-made products/pieces."
    ),
    (
        'Reparto del <b>Beneficio neto</b> del período entre los socios, según el %% que\n'
        '    tiene cargado cada uno. Es un reparto simple del período actual, no una cuenta corriente\n'
        '    acumulada entre socios.'
    ): (
        "Split of the period's <b>Net profit</b> among the partners, according to the %%\n"
        "    each one has assigned. It's a simple split of the current period, not an accumulated\n"
        "    running balance between partners."
    ),
    'Los porcentajes cargados suman %(socios_pct_total)s%%, no 100%%: revisá los socios activos.':
        "The percentages loaded add up to %(socios_pct_total)s%%, not 100%%: check the active partners.",
    'No hay socios activos cargados. Agregalos desde "Socios" en el admin para ver el reparto acá.':
        'No active partners loaded. Add them from "Partners" in the admin to see the split here.',
    # budgets/templates/budgets/*_pdf.html — export a PDF de los paneles de
    # métricas (versión corta de los textos de arriba, para la hoja impresa).
    'Generado el %(generated_at)s': 'Generated on %(generated_at)s',
    'Facturación de los %(n_aprobados)s pedidos aprobados del período (sin cancelados ni pedidos para stock)':
        'Billing from the %(n_aprobados)s orders approved in the period (excluding cancelled and stock orders)',
    'Foto del inventario a HOY, no del período.': 'Snapshot of inventory as of TODAY, not the period.',
    'No hay socios activos cargados.': 'No active partners loaded.',
}

# Pantallas nuevas (app equipo: kanban, taller, Roque IA, inicio, entrar), 04/12/2026.
# Van primero en el merge: si una cadena ya estaba traducida en otra app, gana esa.
EQUIPO = {
    # aprobaciones de Lucas e instrucciones del kanban (04/12)
    'Instrucciones': 'Instructions',
    'Cómo pasa una tarjeta de una etapa a la otra': 'How a card moves from one stage to the next',
    'Lo primero': 'First things first',
    'En «Tareas» cada tarjeta es un pedido. La etapa sale del pedido real: no se arrastra a cualquier columna.': "In «Tasks» each card is an order. Its stage comes from the real order: you can't drag it to any column.",
    'Para que avance, se hace lo que el pedido necesita (cobrar la seña, terminar el diseño, imprimir…). Cuando la acción es tuya, la tarjeta tiene un botón. También podés arrastrarla, pero solo a la columna siguiente y solo si ese botón está.': 'To move it forward, do what the order needs (collect the deposit, finish the design, print…). When the action is yours, the card has a button. You can also drag it, but only to the next column and only if that button is there.',
    'Los tableros se actualizan solos: al toque con lo que hacés vos y en unos segundos con lo que hacen los demás.': 'Boards update on their own: instantly with what you do and within seconds with what others do.',
    'En «Varios» (lo que no es de un pedido) sí podés arrastrar las tarjetas entre Ideas, Por hacer, En curso y Hecha, o usar los botones de la ficha.': "In «Misc» (anything that isn't an order) you can drag cards between Ideas, To do, In progress and Done, or use the buttons in the card.",
    'Las etapas, en orden': 'The stages, in order',
    'El presupuesto está en Borrador o Enviado.': 'The quote is Draft or Sent.',
    'Para avanzar:': 'To move forward:',
    'cargar la seña (al menos el 50%) en el pedido y tocar «Confirmar pedido». Lo confirma Lucas; Dana lo pide y Lucas lo aprueba. Si falta la seña, la tarjeta lo avisa en rojo.': 'record the deposit (at least 50%) on the order and tap «Confirm order». Lucas confirms it; Dana requests it and Lucas approves. If the deposit is missing, the card says so in red.',
    'El pedido está confirmado, pero algún producto no tiene el diseño listo.': "The order is confirmed, but some product's design isn't ready.",
    'Dana usa «Mandar al cliente» o «Volver a diseño» mientras se ajusta. Cuando está aprobado, «Marcar diseño listo»: lo marca Lucas; Dana lo pide y Lucas lo aprueba. Ahí las piezas entran a la cola de impresión.': "Dana uses «Send to customer» or «Back to design» while it's adjusted. Once approved, «Mark design ready»: Lucas marks it; Dana requests it and Lucas approves. Then the parts enter the print queue.",
    'Las piezas ya están en la cola de impresión y todavía no empezó ninguna.': 'The parts are in the print queue and none has started yet.',
    'en Producción → Cola, tocar «Empezar» en un trabajo. La tarjeta pasa sola a Imprimiendo.': 'in Production → Queue, tap «Start» on a job. The card moves to Printing on its own.',
    'Hay impresiones en curso o ya terminadas.': 'Some prints are running or already finished.',
    'en la Cola, marcar cada trabajo como impreso («Corrida impresa» o «Pedido impreso»). Cuando están todos, la tarjeta pasa sola a Post-impresión.': "in the Queue, mark each job as printed («Run printed» or «Order printed»). When they're all done, the card moves to Post-processing on its own.",
    'Limpieza, armado, pintura y embalaje.': 'Cleaning, assembly, painting and packing.',
    '«Pasar a Listo para entregar» en la tarjeta (Lucas, Maxi o Dana).': '«Move to Ready to deliver» on the card (Lucas, Maxi or Dana).',
    'Está terminado y esperando que lo retiren o se envíe.': "It's finished and waiting to be picked up or shipped.",
    '«Marcar entregado» en la tarjeta (Lucas, Maxi o Dana). No se puede deshacer desde el tablero.': "«Mark delivered» on the card (Lucas, Maxi or Dana). It can't be undone from the board.",
    'Queda a la vista 14 días. Si el cliente todavía debe plata, la tarjeta dice «Cobrar saldo».': 'It stays visible for 14 days. If the customer still owes money, the card says «Collect balance».',
    'Lo que necesita la aprobación de Lucas': "What needs Lucas's approval",
    'Dana puede confirmar pedidos, marcar diseño listo, cambiar el estado de un presupuesto (por ejemplo, pasarlo a Enviado) y cambiar la etapa de diseño de un producto, pero no se hace al toque: se le pide a Lucas.': "Dana can confirm orders, mark designs ready, change a quote's status (for example, to Sent) and change a product's design stage, but it doesn't happen right away: Lucas is asked.",
    'A Lucas le llega por Telegram, con Roque, y también lo ve en Inicio («Para aprobar»). Si no responde en 12 horas, lo puede aprobar Maxi.': "Lucas gets it on Telegram through Roque and also sees it on Home («To approve»). If he doesn't answer within 12 hours, Maxi can approve it.",
    'Mientras tanto, la tarjeta muestra «Esperando aprobación de Lucas». Cuando él aprueba, se hace sola con los controles de siempre (seña, diseño, stock).': "Meanwhile the card shows «Waiting for Lucas's approval». When he approves, it happens on its own with the usual checks (deposit, design, stock).",
    'Dana ve la plata (montos, cobros, caja), pero no la cambia: los pagos y movimientos se los pide a Roque y los aprueba Lucas.': "Dana sees the money (amounts, payments, cash) but doesn't change it: she asks Roque for payments and movements and Lucas approves them.",
    'Tarjetas que salen del tablero': 'Cards that leave the board',
    'Los pedidos cancelados.': 'Cancelled orders.',
    'Los entregados hace más de 14 días.': 'Orders delivered more than 14 days ago.',
    'Los presupuestos de más de 45 días que nunca se confirmaron.': 'Quotes older than 45 days that were never confirmed.',
    'Las tarjetas archivadas por limpieza: vuelven solas si su pedido cambia de etapa.': 'Cards archived during cleanup: they come back on their own if their order changes stage.',
    'Para aprobar': 'To approve',
    'Lo pidió': 'Requested by',
    'No se hace y se le avisa a quien lo pidió': "It won't be done and the requester is notified",
    '¿Rechazar?': 'Reject?',
    'Rechazar': 'Reject',
    '¿Aprobar?': 'Approve?',
    'Aprobar': 'Approve',
    'Lo que le pediste a Lucas': 'What you asked Lucas for',
    'Esperando aprobación de Lucas': "Waiting for Lucas's approval",
    'Pedir a Lucas: confirmar pedido': 'Ask Lucas: confirm order',
    'Pedir a Lucas: diseño listo': 'Ask Lucas: design ready',
    'Lucas recibe el pedido por Telegram. Cuando lo apruebe, el pedido se confirma.': 'Lucas gets the request on Telegram. Once he approves, the order is confirmed.',
    'Lucas recibe el pedido por Telegram. Cuando lo apruebe, se cierra el diseño y las piezas entran a la cola de impresión.': 'Lucas gets the request on Telegram. Once he approves, the design is closed and the parts enter the print queue.',
    'Le pediste a Lucas que lo apruebe. La tarjeta avanza cuando él lo confirme': 'You asked Lucas to approve it. The card moves when he confirms',
    '«%(p)s»: le pediste a Lucas que lo apruebe. La etapa cambia cuando él lo confirme.': '«%(p)s»: you asked Lucas to approve it. The stage changes when he confirms.',
    'Pedido #%(pk)s: le pediste a Lucas que lo pase a «%(estado)s». Queda como estaba hasta que él lo apruebe.': 'Order #%(pk)s: you asked Lucas to move it to «%(estado)s». It stays as it was until he approves.',
    'Esperando a Lucas': 'Waiting for Lucas',
    'Aprobada y hecha': 'Approved and done',
    'Rechazada': 'Rejected',
    'Aprobada, pero no se pudo hacer': "Approved, but it couldn't be done",
    'Esto lo aprueba Lucas.': 'Lucas approves this.',
    'Pedido de aprobación': 'Approval request',
    'Pedidos de aprobación': 'Approval requests',
    'Confirmar el pedido': 'Confirm the order',
    'Marcar diseño listo': 'Mark design ready',
    'Cambiar el estado del pedido': 'Change the order status',
    'Cambiar la etapa de diseño de un producto': "Change a product's design stage",
    # Calendario de Roque AI (05/12)
    'Calendario': 'Calendar',
    'Tu agenda de Google y tus tarjetas con fecha. Solo la ves vos': 'Your Google calendar and your dated cards. Only you can see it',
    'Acordame…': 'Remind me…',
    'Trayendo tu agenda…': 'Loading your calendar…',
    'Qué': 'What',
    'Ej.: pagar el monotributo': 'E.g.: pay the monthly tax',
    'Día': 'Day',
    'Hora (vacío = todo el día)': 'Time (empty = all day)',
    'Avisarme': 'Notify me',
    'A la hora': 'At the time',
    '10 minutos antes': '10 minutes before',
    '1 hora antes': '1 hour before',
    '1 día antes': '1 day before',
    'Se anota en tu Google Calendar y Roque te escribe por Telegram a la hora del aviso.': 'It goes to your Google Calendar and Roque messages you on Telegram at reminder time.',
    'Anotar': 'Save',
    'Anterior': 'Previous',
    'Siguiente': 'Next',
    'Semana': 'Week',
    'Mes': 'Month',
    'Conectá tu Google para ver tu agenda: escribile /google a Roque en Telegram. Mientras tanto ves tus tarjetas con fecha.': 'Connect your Google to see your calendar: send /google to Roque on Telegram. Meanwhile you see your dated cards.',
    'Tu Google': 'Your Google',
    'Recordatorios de Roque': 'Roque reminders',
    'Tus tarjetas': 'Your cards',
    'Borrar recordatorio': 'Delete reminder',
    'Se borra de tu Google Calendar': 'It is removed from your Google Calendar',
    '¿Borrar el recordatorio?': 'Delete the reminder?',
    'Borrar': 'Delete',
    'No me pude conectar con Roque para traer tu agenda. Probá en un rato.': "I couldn't reach Roque to load your calendar. Try again in a while.",
    # Confirmado y costeo (05/12)
    'Confirmado': 'Confirmed',
    'Cargar el costeo': 'Add the costing',
    'Falta el diseño listo': 'Design not ready yet',
    'Diseño listo sin presupuesto': 'Design ready without a quote',
    'Cargá el presupuesto para que aparezca en Producción': 'Create the quote so it shows up in Production',
    'Lucas ya lo confirmó, pero a algún producto le falta el diseño listo o el costeo (la ficha del producto). La tarjeta dice qué falta.': "Lucas already confirmed it, but some product is missing its ready design or its costing (the product sheet). The card says what's missing.",
    'Dana usa «Mandar al cliente» o «Volver a diseño» mientras se ajusta; cuando está aprobado, «Marcar diseño listo» (lo marca Lucas; Dana lo pide y Lucas lo aprueba). Si falta el costeo, «Cargar el costeo» lleva a la ficha del producto. Con las cuatro cosas (presupuesto, OK de Lucas, diseño listo y costeo) pasa solo a Para imprimir.': "Dana uses «Send to customer» or «Back to design» while it's adjusted; once approved, «Mark design ready» (Lucas marks it; Dana requests it and Lucas approves). If the costing is missing, «Add the costing» opens the product sheet. With all four (quote, Lucas's OK, ready design and costing) it moves to Ready to print on its own.",
    'Si un producto tiene el diseño listo pero no tiene presupuesto, no hay tarjeta: aparece en Inicio como «Diseño listo sin presupuesto» para cargarlo.': "If a product's design is ready but it has no quote, there's no card: it shows up on Home as «Design ready without a quote» so it can be created.",
    # menú nuevo (05/12)
    'Roque AI': 'Roque AI',
    'Registros': 'Logs',
    'Manual': 'Manual',
    'Producción': 'Production',
    'Tareas': 'Tasks',
    'Ventas y Presupuestos': 'Sales & Quotes',
    'Inventario y Compras': 'Inventory & Purchases',
    'Otros': 'Other',
    'General': 'General',
    'Costos': 'Costs',
    'Movimientos': 'Movements',
    'Cuentas': 'Accounts',
    'Registro de clientes': 'Customer registry',
    'Pedidos': 'Orders',
    'Historial de ventas': 'Sales history',
    'Topes de gasto': 'Expense limits',
    'Maquinaria': 'Machinery',
    'Categorías de herramientas': 'Tool categories',
    'Categorías de agregados': 'Add-on categories',
    'Roque AI todavía no está conectado a Roque. Lo activa IT': 'Roque AI is not connected to Roque yet. IT turns it on',
    'En «Producción» cada tarjeta es un pedido. La etapa sale del pedido real: no se arrastra a cualquier columna.': "In «Production» each card is an order. Its stage comes from the real order: you can't drag it to any column.",
    '«Tareas» (lo que no es de un pedido) está ordenado por área: Diseño, Marketing y Contenido, Administración, IT y Mantenimiento. Arrastrando una tarjeta a otra columna le cambiás el área. El estado (Idea, Por hacer, En curso, Hecha) está en la tarjeta: se cambia desde la ficha y se filtra arriba.': "«Tasks» (anything that isn't an order) is sorted by area: Design, Marketing & Content, Administration, IT and Maintenance. Dragging a card to another column changes its area. The status (Idea, To do, In progress, Done) is on the card: change it from the card details and filter it at the top.",
    # Varios por área (04/12)
    'Sin área': 'No area',
    'Área': 'Area',
    'Marketing y Contenido': 'Marketing & Content',
    'Mantenimiento': 'Maintenance',
    'IT': 'IT',
    'Estado': 'Status',
    'Lo que no es de un pedido, ordenado por área. El estado de cada tarea está en la tarjeta y en los filtros': "Anything that isn't an order, sorted by area. Each task's status is on the card and in the filters",
    '«Varios» (lo que no es de un pedido) está ordenado por área: Diseño, Marketing y Contenido, Administración, IT y Mantenimiento. Arrastrando una tarjeta a otra columna le cambiás el área. El estado (Idea, Por hacer, En curso, Hecha) está en la tarjeta: se cambia desde la ficha y se filtra arriba.': "«Misc» (anything that isn't an order) is sorted by area: Design, Marketing & Content, Administration, IT and Maintenance. Dragging a card to another column changes its area. The status (Idea, To do, In progress, Done) is on the card: change it from the card details and filter it at the top.",
    # la seña no frena (04/12)
    'Falta cobrar la seña': 'Deposit not collected yet',
    'tocar «Confirmar pedido». Lo confirma Lucas; Dana (y cualquiera que no sea Lucas) lo pide y Lucas lo aprueba. El único filtro es el OK de Lucas: la seña no frena, pero si falta, la tarjeta muestra «Falta cobrar la seña» en rojo hasta que se cobre.': "tap «Confirm order». Lucas confirms it; Dana (and anyone other than Lucas) requests it and Lucas approves. The only gate is Lucas's OK: the deposit doesn't block it, but if it's missing the card shows «Deposit not collected yet» in red until it's paid.",
    'Mientras tanto, la tarjeta muestra «Esperando aprobación de Lucas». Cuando él aprueba, se hace sola con los controles de siempre (diseño, stock).': "Meanwhile the card shows «Waiting for Lucas's approval». When he approves, it happens on its own with the usual checks (design, stock).",
    'Pedido #%(pk)s confirmado sin la seña completa: faltan $%(falta)s.': 'Order #%(pk)s confirmed without the full deposit: $%(falta)s missing.',
    'Seña pendiente (50%):': 'Pending deposit (50%):',
    # kanban como desplegable (04/12)
    'Tareas': 'Tasks', 'Varios': 'Misc', 'Todos': 'All',
    # autoguardado de los listados (04/12)
    'Cambia el estado del pedido: puede mover stock, plata y avisar al equipo.': 'This changes the order status: it may move stock and money and notify the team.',
    'Cambia el estado de cobro de la venta: puede mover la caja y las métricas.': 'This changes the payment status of the sale: it may affect cash and metrics.',
    'Cambia el estado del pedido online: puede mover stock y ventas.': 'This changes the online order status: it may move stock and sales.',
    'Cambia el estado del trabajo: puede descontar filamento y avanzar el pedido.': 'This changes the job status: it may use filament and advance the order.',
    'Cambia el movimiento de caja: puede cambiar el saldo de la cuenta.': 'This changes the cash movement: it may change the account balance.',
    # olvidé mi contraseña y configuración (04/12)
    'Código correcto. Ahora elegí tu contraseña nueva': 'Code is correct. Now choose your new password',
    'Seguir': 'Continue', 'Pasó demasiado tiempo. Pedí un código nuevo.': 'Too much time passed. Request a new code.',
    'Poné tu usuario, tu mail o tu nombre y te mandamos un código para cambiar la contraseña':
        'Enter your username, email or name and we will send you a code to change your password',
    'Usuario, mail o nombre': 'Username, email or name',
    'Si los datos coinciden con alguien del equipo, te mandamos un código a tu mail y, si tenés Telegram unido, también por Roque. Vence en 10 minutos':
        'If it matches someone on the team, we sent a code to your email and, if you have Telegram linked, also through Roque. It expires in 10 minutes',
    '¿No te llegó? Revisá spam y el chat privado con Roque, o': "Didn't get it? Check spam and your private chat with Roque, or",
    'Si no tenés mail cargado ni Telegram unido, pedile a IT que te la cambie':
        "If you have neither an email nor Telegram linked, ask IT to change it",
    'Tu código para cambiar la contraseña de presupuestos3d': 'Your code to change your presupuestos3d password',
    '🔑 Tu código para cambiar la contraseña de presupuestos3d es %(codigo)s\nVence en %(minutos)s minutos. Si no lo pediste vos, ignoralo y avisale a IT.':
        "🔑 Your code to change your presupuestos3d password is %(codigo)s\nIt expires in %(minutos)s minutes. If you didn't request it, ignore it and tell IT.",
    'Cambiaste tu contraseña de presupuestos3d': 'You changed your presupuestos3d password',
    '✅ Cambiaste tu contraseña de presupuestos3d. Si no fuiste vos, avisale a IT ya mismo.':
        "✅ You changed your presupuestos3d password. If it wasn't you, tell IT right away.",
    '¿Olvidaste tu contraseña?': 'Forgot your password?',
    'Olvidé mi contraseña · presupuestos3d': 'Forgot password · presupuestos3d',
    'Poné tu usuario y Roque te manda por Telegram un código para cambiar la contraseña':
        'Enter your username and Roque will send you a code on Telegram to change your password',
    'Mandarme el código': 'Send me the code', 'Volver a entrar': 'Back to sign in',
    'Contraseña nueva · presupuestos3d': 'New password · presupuestos3d',
    'Si el usuario «%(usuario)s» tiene Telegram unido, Roque te mandó un código por privado. Vence en 10 minutos.':
        'If the user «%(usuario)s» has Telegram linked, Roque sent you a private code. It expires in 10 minutes.',
    'Código': 'Code', 'Contraseña nueva': 'New password', 'Repetila': 'Repeat it',
    'Cambiar la contraseña': 'Change password',
    '¿No te llegó? Revisá el chat privado con Roque, o': "Didn't get it? Check your private chat with Roque, or",
    'pedí otro código': 'request another code',
    'Si no tenés Telegram unido, pedile a IT que te la cambie': "If you don't have Telegram linked, ask IT to change it",
    'Listo, cambiaste tu contraseña. Entrá con la nueva': 'Done, your password was changed. Sign in with the new one',
    'El código venció o ya no sirve. Pedí uno nuevo.': 'The code expired or is no longer valid. Request a new one.',
    'El código no es correcto.': 'The code is not correct.',
    'Demasiados intentos. Pedí un código nuevo.': 'Too many attempts. Request a new code.',
    'Usuarios, grupos de permisos y claves de acceso': 'Users, permission groups and access keys',
    'Agregar': 'Add',
    # menú, marco y barra
    'Inicio': 'Home', 'Kanban': 'Kanban', 'Taller y varios': 'Workshop & misc', 'Taller': 'Workshop',
    'Roque IA': 'Roque AI', 'Chat': 'Chat', 'Registro': 'Log', 'Manual de Roque': "Roque's manual",
    'Menú': 'Menu', 'Secciones': 'Sections', 'Más': 'More', 'Claro / oscuro': 'Light / dark', 'Salir': 'Log out',
    'Cerrar': 'Close', '¿Seguro?': 'Are you sure?', 'Sí': 'Yes', 'Todavía no': 'Not yet',
    'Buscá pedido, cliente o T-0236': 'Search order, customer or T-0236', 'No encontré nada con «': 'Nothing found for «',
    'Alertas de bajo stock': 'Low stock alerts', 'Bajo stock': 'Low stock', 'Stock OK': 'Stock OK',
    'Quedan': 'Left', 'mínimo': 'minimum', 'Todo el stock está por encima del mínimo. ✓': 'All stock is above the minimum. ✓',
    'Presupuestos3D': 'Presupuestos3D',
    # entrar
    'Entrar · presupuestos3d': 'Sign in · presupuestos3d', 'Entrar': 'Sign in', 'Usuario': 'Username',
    'Contraseña': 'Password', 'Entrá con tu usuario y contraseña': 'Sign in with your username and password',
    'Usuario o contraseña incorrectos. Probá de nuevo': 'Wrong username or password. Try again',
    # inicio
    'Hola': 'Hi', 'Esto es lo tuyo para hoy': "Here's what you have today", 'Mis tarjetas': 'My cards',
    'No tenés tarjetas a tu nombre': 'You have no cards assigned', 'Ver el kanban': 'Open the kanban',
    'Entregas de hoy y mañana': 'Deliveries today and tomorrow', 'Hoy': 'Today', 'Mañana': 'Tomorrow',
    'No hay entregas para hoy ni mañana': 'No deliveries today or tomorrow', 'Esperan tu aprobación': 'Waiting for your approval',
    # Campana de pedidos y rollo de insumos (08/12/2026)
    'Alertas de pedidos': 'Order alerts', 'Pedidos con alertas': 'Orders with alerts', 'Pedidos al día': 'Orders up to date',
    'Ningún pedido trabado. ✓': 'No blocked orders. ✓', 'Stock bajo de insumos': 'Low supply stock',
    'Alertas': 'Alerts', 'Stock bajo': 'Low stock',
    # kanban y tarjetas
    'Un pedido por tarjeta. Avanza solo cuando el pedido avanza': 'One order per card. It only moves when the order moves',
    'Nuevo pedido': 'New order', 'Mías': 'Mine', 'Vencidas': 'Overdue', 'Dueño': 'Owner', 'Sin dueño': 'No owner',
    'Nada en esta etapa': 'Nothing in this stage', 'Número fijo': 'Fixed number',
    'Número fijo: no se puede cambiar': "Fixed number: it can't be changed", 'Comentarios': 'Comments', 'Adjuntos': 'Attachments',
    'No se pudo': "Couldn't do it", 'No se pudo: %(motivo)s': "Couldn't do it: %(motivo)s",
    'A confirmar': 'To confirm', 'Diseño': 'Design', 'Para imprimir': 'To print', 'Imprimiendo': 'Printing',
    'Post-impresión': 'Post-processing', 'Listo para entregar': 'Ready to deliver', 'Entregado': 'Delivered',
    'Falta la seña: cargala para confirmar el pedido': 'Deposit missing: record it to confirm the order',
    'Hay productos sin diseño listo: se diseñan al confirmar': 'Some products have no finished design: they get designed after confirming',
    'Cobrar saldo': 'Collect the balance', 'esperando al cliente': 'waiting for the customer', 'en diseño': 'in design',
    'falta ficha de costeo': 'costing sheet missing', 'Esperando que el cliente apruebe el diseño': 'Waiting for the customer to approve the design',
    'Esperando que Lucas marque «Diseño listo»': 'Waiting for Lucas to mark «Design ready»',
    'Falta la ficha de costeo: no se sabe qué imprimir': "Costing sheet missing: we don't know what to print",
    'Confirmar pedido': 'Confirm order', 'Marcar diseño listo': 'Mark design ready', 'Volver a diseño': 'Back to design',
    'Mandar al cliente': 'Send to customer', 'Ver la cola de impresión': 'Open the print queue',
    'Pasar a Listo para entregar': 'Move to Ready to deliver', 'Marcar entregado': 'Mark delivered',
    'Cierra el diseño y el precio de los productos que esperan. Las piezas entran a la cola de impresión.':
        'Locks the design and price of the waiting products. The parts go into the print queue.',
    'Se cierra el pedido. Esto no se puede deshacer desde acá.': "The order gets closed. This can't be undone from here.",
    'Confirmó el pedido': 'Confirmed the order', 'Terminó la post-impresión': 'Finished post-processing',
    'Marcó el pedido como entregado': 'Marked the order as delivered',
    # ficha
    'Entrega': 'Delivery', 'vencida': 'overdue', 'Productos': 'Products', 'Notas del pedido': 'Order notes', 'Saldo': 'Balance',
    'Cambiar…': 'Change…', 'Pasar a': 'Move to', 'Comentar': 'Comment', 'Escribí un comentario…': 'Write a comment…',
    'Todavía no hay comentarios': 'No comments yet', 'Soltá fotos o archivos 3D': 'Drop photos or 3D files',
    'JPG, PNG, WEBP, HEIC · STL, 3MF': 'JPG, PNG, WEBP, HEIC · STL, 3MF', 'Cámara / Archivo': 'Camera / File',
    'arrastrá para girar': 'drag to rotate', 'Historial': 'History', 'Bajar': 'Download', 'editado': 'edited',
    'por Telegram': 'via Telegram', 'Mandar a la papelera': 'Move to trash',
    'El archivo va a la papelera (se puede recuperar desde el admin).': 'The file goes to the trash (it can be restored from the admin).',
    '¿Es de un pedido real? N° de pedido': 'Is it from a real order? Order no.', 'Ej.: 188': 'E.g.: 188',
    'Unir al pedido': 'Link to order', 'Unir': 'Link',
    'Los comentarios y adjuntos pasan a la tarjeta del pedido y esta tarea sale de Taller. No se puede deshacer.':
        "Comments and attachments move to the order's card and this task leaves the Workshop. It can't be undone.",
    'Pedido': 'Order',
    # taller
    'Lo que no es de un pedido: arreglos, mantenimiento, compras del taller, y las ideas para más adelante':
        "What isn't part of an order: repairs, maintenance, workshop purchases, and ideas for later",
    'Nueva tarea': 'New task', 'Dónde va': 'Where it goes', 'Por hacer': 'To do', 'En curso': 'In progress', 'Hecha': 'Done',
    'Ideas': 'Ideas', 'Ideas (para más adelante)': 'Ideas (for later)', 'Qué hay que hacer': 'What needs to be done',
    'Ej.: Reparar Ender 3v3': 'E.g.: Repair Ender 3v3', 'De quién': 'Whose', 'Para cuándo (opcional)': 'Due date (optional)',
    'Cancelar': 'Cancel', 'Crear tarea': 'Create task',
    # roque ia
    'Tu chat privado con Roque: el mismo de Telegram, sincronizado': 'Your private chat with Roque: the same as on Telegram, in sync',
    'Roque IA todavía no está conectado a Roque. Lo activa IT': "Roque AI isn't connected to Roque yet. IT turns it on",
    'Tu usuario todavía no está unido a tu Telegram. Pedíselo a IT (Equipo → Personas)':
        "Your user isn't linked to your Telegram yet. Ask IT (Team → People)",
    'Roque puede hacer lo mismo que por Telegram, con tus permisos': 'Roque can do the same as on Telegram, with your permissions',
    'Trayendo la conversación…': 'Loading the conversation…', 'Adjuntar foto o archivo': 'Attach photo or file',
    'Escribile a Roque…': 'Write to Roque…', 'Mandar': 'Send', 'Escribile a Roque como en Telegram': 'Write to Roque like on Telegram',
    '¿Qué tengo para hoy?': 'What do I have today?', '¿Qué filamentos están bajos?': 'Which filaments are low?',
    'Telegram': 'Telegram', 'No me pude conectar con Roque. Probá en un rato.': "Couldn't reach Roque. Try again in a bit.",
    'No le llegó a Roque. Probá de nuevo.': "It didn't reach Roque. Try again.",
    'Registro de Roque': "Roque's log", 'Trayendo el registro…': 'Loading the log…',
    'Todo lo que el equipo le pidió a Roque y qué pasó con cada cosa': 'Everything the team asked Roque for and what happened with each',
    'Lo que le pediste a Roque y qué pasó con cada cosa': 'What you asked Roque for and what happened with each',
    'Todas las personas': 'Everyone', 'Todo tipo': 'All types', 'movimiento': 'entry', 'últimos 90 días': 'last 90 days',
    'Todavía no hay nada en el registro': 'Nothing in the log yet',
    'Venta': 'Sale', 'Compra / gasto': 'Purchase / expense', 'Alta de producto': 'New product', 'Aprobar': 'Approve',
    'Cancelar pedido': 'Cancel order', 'Registrar pago': 'Record payment', 'Terminar post-impresión': 'Finish post-processing',
    'Envío': 'Shipping', 'Editar pedido': 'Edit order', 'Etapa de diseño': 'Design stage', 'Prioridad': 'Priority',
    'Prototipo': 'Prototype', 'Esperando aprobación': 'Waiting for approval', 'Hecho': 'Done', 'Rechazado': 'Rejected',
    'Falló': 'Failed', 'Esperando respuesta': 'Waiting for an answer', 'Respondida': 'Answered',
    'Eligiendo producto': 'Choosing product', 'Controlada': 'Checked', 'Registrada': 'Recorded', 'Cancelada': 'Cancelled',
    # manual
    'Roque lee esta página antes de cada mensaje. Frases cortas, una idea por línea':
        'Roque reads this page before every message. Short sentences, one idea per line',
    'Guardado. Roque lo usa desde su próximo mensaje': 'Saved. Roque uses it from his next message on',
    'Última edición': 'Last edited', 'Guardar': 'Save', 'Versiones': 'Versions', 'Volver a esta': 'Restore this one',
    'Todavía no hay versiones': 'No versions yet',
    # moneda (cotización del dólar MEP)
    'Cotización del dólar': 'Dollar exchange rate', 'Cotizaciones del dólar': 'Dollar exchange rates',
    'Fecha': 'Date', 'Venta (pesos por dólar)': 'Sell (pesos per dollar)', 'Compra (pesos por dólar)': 'Buy (pesos per dollar)',
    'Día de mercado al que corresponde': 'Market day it belongs to', 'Fuente': 'Source', 'Hora de la fuente': 'Source time',
    'Guardada': 'Saved',
    'Los montos se guardan en pesos y se muestran en dólares con la cotización MEP del día':
        'Amounts are stored in pesos and shown in dollars using the day\'s MEP rate',
    # avisos y errores
    '%(nombre)s quedó en la papelera': '%(nombre)s was moved to the trash',
    '%(codigo)s: ahora es de %(persona)s': '%(codigo)s: now belongs to %(persona)s', 'nadie': 'nobody',
    '%(codigo)s creada': '%(codigo)s created',
    'Solo se puede editar tu comentario en los primeros 10 minutos.': 'You can only edit your comment during the first 10 minutes.',
    'No hay productos esperando diseño.': 'No products are waiting for design.', 'No hay productos para cambiar.': 'No products to change.',
    'El pedido todavía no está listo para entregar.': "The order isn't ready to deliver yet.", 'Acción desconocida.': 'Unknown action.',
    'Solo Lucas puede cambiar el dueño de una tarjeta.': "Only Lucas can change a card's owner.",
    'Escribí qué hay que hacer.': 'Write what needs to be done.', 'Estado inválido.': 'Invalid status.',
    'Solo Lucas (o IT) puede unir una tarea a un pedido.': 'Only Lucas (or IT) can link a task to an order.',
    'Solo se une una tarea abierta de Taller y varios.': 'Only an open Workshop & misc task can be linked.',
    'No existe ese pedido. Cargalo primero en Presupuestos y después unilo.': "That order doesn't exist. Create it in Budgets first and then link it.",
    'El comentario está vacío.': 'The comment is empty.',
    'Ese tipo de archivo no se acepta: subí fotos (JPG, PNG, WEBP, HEIC) o archivos 3D (STL, 3MF).':
        "That file type isn't accepted: upload photos (JPG, PNG, WEBP, HEIC) or 3D files (STL, 3MF).",
}

# Mi perfil (08/12/2026)
PERFIL = {
    'Mi perfil': 'My profile', 'Tu usuario, tus datos y tu contraseña': 'Your username, details and password',
    'Mis datos': 'My details', 'Guardar mis datos': 'Save my details', 'Apellido': 'Last name', 'Mail': 'Email',
    'Cambiar la contraseña': 'Change password', 'Listo, guardé tus datos': 'Done, your details are saved',
    'Listo, cambié tu contraseña. Te avisamos por mail y por Telegram': 'Done, your password changed. We let you know by email and Telegram',
    'Con este entrás. Letras, números y @ . + - _': 'You sign in with this. Letters, numbers and @ . + - _',
    'Para recibir el código si te olvidás la contraseña': 'To get the code if you forget your password',
    'Mínimo 8 caracteres, que no sea solo números ni muy parecida a tu usuario': 'At least 8 characters, not only numbers and not too similar to your username',
    'Ese mail ya lo usa otra persona del equipo.': 'Someone else on the team already uses that email.',
    'Tu contraseña de presupuestos3d cambió': 'Your presupuestos3d password changed',
    'Tu contraseña de presupuestos3d se cambió desde «Mi perfil». Si no fuiste vos, avisale a IT ya.':
        "Your presupuestos3d password was changed from «My profile». If it wasn't you, tell IT right away.",
}

IMPRESORAS_HECHO = {  # 09/12/2026: «Hecho» para cualquier pedido desde Impresoras
    '¿Ya está hecho aunque no esté en la cola? Tocá «Hecho» y pasa a Listo para entregar.':
        "Already made even if it's not in the queue? Tap «Done» and it moves to Ready to deliver.",
    'Es un borrador: al marcarlo hecho también queda aprobado.': "It's a draft: marking it done also approves it.",
    '¿El pedido está hecho? Pasa a Listo para entregar; lo que tenga en la cola queda impreso y lo que no entró a la cola no descuenta filamento.':
        "Is the order made? It moves to Ready to deliver; whatever is in the queue is marked printed and whatever never entered the queue does not use up filament.",
    'Compra en la tienda': 'Online store purchase', 'revisala y cargala como presupuesto': 'review it and load it as a budget',
}

# OVERRIDES: resuelven choques de la misma cadena entre apps (un msgid =
# una sola traducción). "Presupuesto" debe ser SIEMPRE "Budget" (no "Quote").
OVERRIDES = {
    'Presupuesto': 'Budget',
    'Inicio': 'Home',  # menú de las pantallas nuevas y migas del admin
    # Unidades (etapa 2): en inglés se ve y se carga en el sistema imperial, así que las etiquetas dicen esa unidad.
    'Costo por kg': 'Cost per lb (US$)', 'Costo por gramo (congelado)': 'Cost per oz (US$, frozen)',
    'Stock disponible (g)': 'Available stock (oz)', 'Stock mínimo (g)': 'Minimum stock (oz)',
    'Gramos usados (por corrida)': 'Filament per run (oz)', 'Gramos': 'Filament (oz)',
    'Peso (kg)': 'Weight (lb)', 'Largo (cm)': 'Length (in)', 'Ancho (cm)': 'Width (in)', 'Alto (cm)': 'Height (in)',
    '%(runs)s corrida/s · %(grams)s · %(hours)s': '%(runs)s run/s · %(grams)s · %(hours)s',
    'Stock': 'Stock', 'Costo': 'Cost', 'Stock actual': 'Current stock', 'Mínimo': 'Minimum', 'Comprar': 'Buy',
    'Stock disponible': 'Available stock', 'Cantidad': 'Quantity',
}

_EN = {}
for _d in (EQUIPO, COMMON, INVENTORY, GASTOS, BUDGETS, PRODUCTION, CAJA, BLOCKTRANS, PERFIL, IMPRESORAS_HECHO, OVERRIDES):
    _EN.update(_d)

TRANSLATIONS = {'en': _EN}


def write_po(path: Path, catalog: dict[str, str], lang: str) -> None:
    lines = [
        'msgid ""',
        'msgstr ""',
        '"Content-Type: text/plain; charset=UTF-8\\n"',
        '"Content-Transfer-Encoding: 8bit\\n"',
        f'"Language: {lang}\\n"',
        '',
    ]
    for src, dst in catalog.items():
        src_esc = src.replace('\\', '\\\\').replace('"', '\\"')
        dst_esc = dst.replace('\\', '\\\\').replace('"', '\\"')
        lines.append(f'msgid "{src_esc}"')
        lines.append(f'msgstr "{dst_esc}"')
        lines.append('')
    path.write_text('\n'.join(lines), encoding='utf-8')


def write_mo(path: Path, catalog: dict[str, str]) -> None:
    """Genera un .mo binário (formato GNU MO) desde un dict.

    Basado en el algoritmo de Tools/i18n/msgfmt.py de CPython.
    """
    # La entrada vacía ("") con las cabeceras es obligatoria.
    items = {'': 'Content-Type: text/plain; charset=UTF-8\n'}
    items.update(catalog)

    keys = sorted(items.keys())
    offsets = []
    ids = b''
    strs = b''
    for key in keys:
        msgid = key.encode('utf-8')
        msgstr = items[key].encode('utf-8')
        offsets.append((len(ids), len(msgid), len(strs), len(msgstr)))
        ids += msgid + b'\x00'
        strs += msgstr + b'\x00'

    keystart = 7 * 4 + 16 * len(keys)
    valuestart = keystart + len(ids)
    koffsets = []
    voffsets = []
    for o1, l1, o2, l2 in offsets:
        koffsets += [l1, o1 + keystart]
        voffsets += [l2, o2 + valuestart]
    offsets_arr = array.array('i', koffsets + voffsets)

    output = struct.pack(
        'Iiiiiii',
        0x950412DE,        # magic
        0,                 # version
        len(keys),         # number of entries
        7 * 4,             # start of key index
        7 * 4 + len(keys) * 8,  # start of value index
        0, 0,              # size/offset of hash table
    )
    output += offsets_arr.tobytes()
    output += ids
    output += strs
    path.write_bytes(output)


def main() -> None:
    for lang, catalog in TRANSLATIONS.items():
        out_dir = BASE_DIR / 'locale' / lang / 'LC_MESSAGES'
        out_dir.mkdir(parents=True, exist_ok=True)
        write_po(out_dir / 'django.po', catalog, lang)
        write_mo(out_dir / 'django.mo', catalog)
        print(f'  {lang}: {len(catalog)} cadenas -> {out_dir}/django.(po|mo)')
    print('OK')


if __name__ == '__main__':
    main()

"""
Arma los «Gastos recurrentes» a partir de lo que ya está cargado (01/12/2026).

    python manage.py preparar_gastos_recurrentes            # solo muestra qué haría
    python manage.py preparar_gastos_recurrentes --aplicar  # lo hace

Qué hace (y qué NO):
- Crea una plantilla por cada gasto que se repite (lista PLANTILLAS de abajo), con categoría, área, medio, monto y
  día de pago tomados del último gasto real que coincide.
- A los gastos YA cargados que coinciden les completa: vínculo a la plantilla, «Es recurrente», periodicidad y, en
  los planes en cuotas, el número de cuota que falte (siguiendo el orden de las fechas).
- Si en Caja hay un egreso cargado a mano para uno de estos gastos pero quedó atado al gasto de otro mes (o a otro
  gasto), lo ata al gasto del mismo mes. No cambia montos ni fechas de caja.
- NO crea ni borra gastos, y no cambia montos, fechas ni conceptos de gastos. Los cambios a gastos se hacen con
  `update()` para no disparar la autogeneración de borradores de caja.
- Se puede correr varias veces: lo que ya está hecho lo saltea.
"""
from django.core.management.base import BaseCommand
from django.db import transaction

from caja.models import MovimientoCaja
from gastos.models import Gasto, GastoRecurrente, _normalizar

R = GastoRecurrente
PLANTILLAS = [
    # concepto de la plantilla, nombres con que aparece en gastos/caja, periodicidad, duración, cuotas
    ("Cuota impresora Bambu A1", ["Cuota impresora Bambu A1", "Bambu A1 Combo"], R.Periodicidad.MENSUAL,
     R.Duracion.EN_CUOTAS, 12),
    ("Suscripción Claude", ["Suscripción Claude", "Claude"], R.Periodicidad.MENSUAL, R.Duracion.INDEFINIDA, None),
    ("Suscripción Tripo", ["Suscripción Tripo"], R.Periodicidad.MENSUAL, R.Duracion.INDEFINIDA, None),
    ("Suscripción Meli+", ["Suscripción Meli+"], R.Periodicidad.MENSUAL, R.Duracion.INDEFINIDA, None),
    ("Suscripción runaway", ["Suscripción runaway"], R.Periodicidad.MENSUAL, R.Duracion.INDEFINIDA, None),
    ("Dominio 3darg.com (Vercel)", ["Dominio 3darg.com (Vercel)"], R.Periodicidad.ANUAL, R.Duracion.INDEFINIDA, None),
]


class Command(BaseCommand):
    help = "Crea los gastos recurrentes (plantillas) y ordena los gastos ya cargados que les corresponden."

    def add_arguments(self, parser):
        parser.add_argument("--aplicar", action="store_true", help="Hacer los cambios (sin esto solo los muestra).")

    def handle(self, *args, aplicar=False, **opts):
        self.cambios = 0
        with transaction.atomic():
            for concepto, nombres, periodicidad, duracion, cuotas in PLANTILLAS:
                self._una(concepto, {_normalizar(n) for n in nombres}, periodicidad, duracion, cuotas)
            if not aplicar:
                transaction.set_rollback(True)
        self.stdout.write("")
        if aplicar:
            self.stdout.write(self.style.SUCCESS(f"Listo: {self.cambios} cambios aplicados."))
        else:
            self.stdout.write(self.style.WARNING(
                f"Prueba: {self.cambios} cambios para hacer. Nada se guardó. Para hacerlos: --aplicar"))

    def _log(self, texto):
        self.cambios += 1
        self.stdout.write(f"   · {texto}")

    def _una(self, concepto, nombres, periodicidad, duracion, cuotas):
        gastos = [g for g in Gasto.objects.select_related("categoria", "area", "medio_pago").order_by("fecha", "id")
                  if _normalizar(g.concepto) in nombres]
        self.stdout.write(f"\n■ {concepto}: {len(gastos)} gasto(s) cargado(s)")
        plantilla = R.objects.filter(concepto=concepto).first()
        if plantilla:
            self.stdout.write("   (la plantilla ya existe)")
        else:
            if not gastos:
                self.stdout.write("   sin gastos cargados: no se crea la plantilla")
                return
            ultimo = gastos[-1]
            plantilla = R(
                concepto=concepto, categoria=ultimo.categoria, area=ultimo.area, medio_pago=ultimo.medio_pago,
                proveedor=ultimo.proveedor, monto=ultimo.monto, periodicidad=periodicidad,
                dia_de_pago=ultimo.fecha.day, duracion=duracion, cuotas_totales=cuotas,
                notas="Creada a partir de los gastos ya cargados (01/12/2026).",
            )
            plantilla.full_clean()
            plantilla.save()
            fin = f"con fin, {cuotas} cuotas" if cuotas else "sin fin"
            self._log(f"plantilla nueva: $ {plantilla.monto} {plantilla.get_periodicidad_display().lower()}, {fin}, "
                      f"{plantilla.categoria} / {plantilla.area or 'sin área'} / {plantilla.medio_pago or 'sin medio'}, "
                      f"día {plantilla.dia_de_pago}")

        cuota_previa = 0
        for g in gastos:
            cambios = {}
            if g.recurrente_id != plantilla.pk:
                cambios["recurrente"] = plantilla
            if not g.es_recurrente:
                cambios["es_recurrente"] = True
            if g.periodicidad != periodicidad:
                cambios["periodicidad"] = periodicidad
            if cuotas:
                cuota = g.cuota_actual or cuota_previa + 1
                if g.cuota_actual != cuota or g.cuotas_totales != cuotas:
                    cambios.update(cuota_actual=cuota, cuotas_totales=cuotas)
                cuota_previa = cuota
            if cambios:
                Gasto.objects.filter(pk=g.pk).update(**cambios)
                legible = ", ".join(
                    f"{k}={'#' + str(v.pk) if k == 'recurrente' else v}" for k, v in cambios.items())
                self._log(f"gasto #{g.pk} ({g.fecha:%d/%m/%Y}, {g.concepto}, $ {g.monto}): {legible}")

        # Egresos de caja cargados a mano que quedaron atados al gasto de otro mes (o a otro gasto).
        for m in MovimientoCaja.objects.filter(tipo=MovimientoCaja.Tipo.EGRESO).select_related("gasto"):
            if _normalizar(m.concepto) not in nombres:
                continue
            destino = plantilla.gastos.filter(fecha__year=m.fecha.year, fecha__month=m.fecha.month).first()
            if not destino or destino.pk == m.gasto_id:
                continue
            if MovimientoCaja.objects.filter(gasto=destino).exclude(pk=m.pk).exists():
                self.stdout.write(f"   ! egreso de caja #{m.pk} ({m.fecha:%d/%m/%Y}, {m.concepto}): el gasto "
                                  f"#{destino.pk} de ese mes ya tiene su egreso, no lo toco")
                continue
            antes = f"#{m.gasto_id} ({m.gasto.fecha:%d/%m/%Y} {m.gasto.concepto})" if m.gasto_id else "ninguno"
            MovimientoCaja.objects.filter(pk=m.pk).update(gasto=destino)
            self._log(f"egreso de caja #{m.pk} ({m.fecha:%d/%m/%Y}, {m.concepto}, $ {m.monto}): estaba atado al gasto "
                      f"{antes} → ahora al gasto #{destino.pk} ({destino.fecha:%d/%m/%Y})")

"""Control del kanban: toda tarjeta tiene que coincidir con su pedido. Si alguna no coincide, se corrige y se
lista (el que lo corre periódicamente puede avisar en el tema IT). Uso: python manage.py sincronizar_kanban"""
from django.core.management.base import BaseCommand

from equipo.servicios import sincronizar_todo


class Command(BaseCommand):
    help = "Pone al día todas las tarjetas del kanban con el estado real de sus pedidos."

    def handle(self, **kw):
        corregidas = sincronizar_todo(correccion=True)
        for codigo, de, a in corregidas:
            self.stdout.write(f"{codigo}: {de} → {a}")
        self.stdout.write(self.style.SUCCESS(f"Listo: {len(corregidas)} tarjeta(s) corregida(s)."))

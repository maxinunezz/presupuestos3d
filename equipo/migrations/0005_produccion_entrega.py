"""Producción y Diseño también pueden marcar un pedido como entregado desde el kanban, y Diseño además pasa la
post-impresión a «Listo para entregar» (pedido del dueño, 04/12/2026). Hasta ahora «Marcar entregado» lo veía solo
Dirección. Diseño sigue sin ver plata."""
from django.db import migrations

DAR = {"Producción": ["entregar_pedido"], "Diseño": ["terminar_post", "entregar_pedido"]}


def dar(apps, schema_editor):
    from django.apps import apps as global_apps
    from django.contrib.auth.management import create_permissions
    for cfg in global_apps.get_app_configs():  # en una base nueva el permiso todavía no existe (igual que en 0002)
        create_permissions(cfg, verbosity=0)
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    for grupo, codenames in DAR.items():
        g = Group.objects.filter(name=grupo).first()
        for c in codenames:
            perm = Permission.objects.filter(content_type__app_label="equipo", codename=c).first()
            if perm and g:
                g.permissions.add(perm)


def sacar(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    for grupo, codenames in DAR.items():
        g = Group.objects.filter(name=grupo).first()
        for c in codenames:
            perm = Permission.objects.filter(content_type__app_label="equipo", codename=c).first()
            if perm and g:
                g.permissions.remove(perm)


class Migration(migrations.Migration):
    dependencies = [("equipo", "0004_codigo_contrasena")]
    operations = [migrations.RunPython(dar, sacar)]

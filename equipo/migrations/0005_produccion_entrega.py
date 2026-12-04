"""Producción también puede marcar un pedido como entregado desde el kanban (pedido del dueño, 04/12/2026): hasta ahora
solo Dirección veía «Marcar entregado» en las tarjetas de «Listo para entregar»."""
from django.db import migrations


def dar(apps, schema_editor):
    from django.apps import apps as global_apps
    from django.contrib.auth.management import create_permissions
    for cfg in global_apps.get_app_configs():  # en una base nueva el permiso todavía no existe (igual que en 0002)
        create_permissions(cfg, verbosity=0)
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    perm = Permission.objects.filter(content_type__app_label="equipo", codename="entregar_pedido").first()
    g = Group.objects.filter(name="Producción").first()
    if perm and g:
        g.permissions.add(perm)


def sacar(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    perm = Permission.objects.filter(content_type__app_label="equipo", codename="entregar_pedido").first()
    g = Group.objects.filter(name="Producción").first()
    if perm and g:
        g.permissions.remove(perm)


class Migration(migrations.Migration):
    dependencies = [("equipo", "0004_codigo_contrasena")]
    operations = [migrations.RunPython(dar, sacar)]

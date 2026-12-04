"""Personas, grupos de permisos del kanban y la página del Manual de Roque.

Grupos (los permisos del kanban se miran por grupo, no por ser superusuario):
- Dirección (Lucas): confirma pedidos, diseño listo, post-impresión, entrega, reasigna, ve plata, edita el Manual.
- Producción (Maxi): termina la post-impresión, ve plata, edita el Manual.
- Diseño (Dana): manda diseños al cliente / los vuelve a diseño. No ve plata.
- Ventas (Miguel, cuando tenga usuario): sin acciones en el kanban; comenta y adjunta como todos.
Usuarios de hoy: admin = Maxi, admin2 = Lucas, admin3 = Dana (si no existen, no se hace nada).
"""
from django.db import migrations

PERSONAS = [("Lucas", "admin2", "lucas"), ("Maxi", "admin", "maxi"), ("Dana", "admin3", "dana"), ("Miguel", None, "miguel")]
GRUPOS = {
    "Dirección": ["equipo.confirmar_pedido", "budgets.marcar_diseno_listo", "equipo.disenio_cliente",
                  "equipo.terminar_post", "equipo.entregar_pedido", "equipo.reasignar_tarjeta", "equipo.ver_plata",
                  "equipo.editar_manual"],
    "Producción": ["equipo.terminar_post", "equipo.ver_plata", "equipo.editar_manual"],  # + entregar_pedido (0005)
    "Diseño": ["equipo.disenio_cliente"],  # + terminar_post y entregar_pedido (0005)
    "Ventas": [],
}
MIEMBROS = {"admin2": "Dirección", "admin": "Producción", "admin3": "Diseño"}


def cargar(apps, schema_editor):
    from django.contrib.auth.management import create_permissions
    from django.apps import apps as global_apps

    for cfg in global_apps.get_app_configs():
        create_permissions(cfg, verbosity=0)
    User = apps.get_model("auth", "User")
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    Persona = apps.get_model("equipo", "Persona")
    Pagina = apps.get_model("equipo", "Pagina")
    for nombre, usuario, color in PERSONAS:
        u = User.objects.filter(username=usuario).first() if usuario else None
        p, _ = Persona.objects.get_or_create(nombre=nombre, defaults={"color": color})
        if u and not Persona.objects.filter(usuario=u).exclude(pk=p.pk).exists():
            p.usuario = u
            p.save()
    for grupo, permisos in GRUPOS.items():
        g, _ = Group.objects.get_or_create(name=grupo)
        for pp in permisos:
            app, codename = pp.split(".")
            perm = Permission.objects.filter(content_type__app_label=app, codename=codename).first()
            if perm:
                g.permissions.add(perm)
    for usuario, grupo in MIEMBROS.items():
        u = User.objects.filter(username=usuario).first()
        if u:
            u.groups.add(Group.objects.get(name=grupo))
    Pagina.objects.get_or_create(slug="manual-roque", defaults={"titulo": "Manual de Roque", "contenido": ""})


class Migration(migrations.Migration):
    dependencies = [("equipo", "0001_initial"), ("auth", "0012_alter_user_first_name_max_length"),
                    ("budgets", "0062_prioridad_por_cliente"), ("production", "0014_prototipos")]
    operations = [migrations.RunPython(cargar, migrations.RunPython.noop)]

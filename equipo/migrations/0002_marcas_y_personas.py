from django.db import migrations

MARCAS = [("3darg", "3DARG"), ("lumy", "Lumy"), ("printgym", "Print&Gym"), ("minislam", "MiniSlam"),
          ("cyberweed", "CyberWeed"), ("aveit", "Aveit"), ("presupuestos3d", "presupuestos3d")]
PERSONAS = ["Lucas", "Maxi", "Dana", "Miguel"]


def cargar(apps, schema_editor):
    Marca, Persona = apps.get_model("equipo", "Marca"), apps.get_model("equipo", "Persona")
    for i, (slug, nombre) in enumerate(MARCAS):
        Marca.objects.get_or_create(slug=slug, defaults={"nombre": nombre, "orden": i})
    for n in PERSONAS:
        Persona.objects.get_or_create(nombre=n)


class Migration(migrations.Migration):
    dependencies = [("equipo", "0001_initial")]
    operations = [migrations.RunPython(cargar, migrations.RunPython.noop)]

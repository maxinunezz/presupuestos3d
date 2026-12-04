from django import template

from moneda import unidades as u

register = template.Library()

register.filter("gramos", lambda v, d=0: u.gramos(v, int(d)))
register.filter("kilos", lambda v: u.kilos(v))
register.filter("centimetros", lambda v: u.centimetros(v))
register.filter("por_kg", lambda v: u.por_kg(v))
register.filter("sufijo", lambda v: u.sufijo(v))

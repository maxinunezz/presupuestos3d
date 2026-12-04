"""Dónde se guardan los adjuntos de las tarjetas.

- Con CLOUDINARY_URL (producción y prueba): Cloudinary, en EQUIPO_CLOUDINARY_CARPETA, con nombre aleatorio. Las
  fotos se suben como imagen (Cloudinary convierte HEIC del iPhone y arma miniaturas); STL/3MF como archivo común.
- Sin CLOUDINARY_URL (desarrollo y pruebas automáticas): el storage local de Django.

Los links nunca se muestran sueltos: la pantalla pasa por /archivo/<id>/, que exige estar logueado.
Se usa la API HTTP de Cloudinary directamente (subida firmada), sin sumar dependencias.
"""
import hashlib
import time
import uuid
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.core.files.storage import default_storage


def _cloud():
    u = urlparse(settings.CLOUDINARY_URL or "")
    if u.scheme != "cloudinary" or not u.hostname:
        return None
    return {"cloud": u.hostname, "key": u.username, "secret": u.password}


def _firma(params, secret):
    base = "&".join(f"{k}={params[k]}" for k in sorted(params))
    return hashlib.sha1((base + secret).encode()).hexdigest()


def guardar(tarjeta, archivo, clase, formato):
    """Sube el archivo. Devuelve (almacen, ruta)."""
    c = _cloud()
    nombre = f"{tarjeta.codigo}-{uuid.uuid4().hex[:16]}"
    if not c:
        ruta = default_storage.save(f"kanban/{tarjeta.codigo}/{nombre}.{formato}", archivo)
        return "local", ruta
    recurso = "image" if clase == "imagen" else "raw"
    public_id = nombre if recurso == "image" else f"{nombre}.{formato}"
    params = {"folder": settings.EQUIPO_CLOUDINARY_CARPETA, "public_id": public_id, "timestamp": int(time.time())}
    archivo.seek(0)
    r = requests.post(f"https://api.cloudinary.com/v1_1/{c['cloud']}/{recurso}/upload",
                      data={**params, "api_key": c["key"], "signature": _firma(params, c["secret"])},
                      files={"file": (archivo.name, archivo.read())}, timeout=120)
    if r.status_code >= 400:
        raise RuntimeError(f"Cloudinary rechazó el archivo ({r.status_code}): {r.text[:200]}")
    datos = r.json()
    return "cloudinary", f"{recurso}:{datos['public_id']}:{datos.get('format') or formato}"


def url(adjunto, miniatura=False):
    """Link para ver o bajar el adjunto (lo usa la vista /archivo/<id>/)."""
    if adjunto.almacen == "local":
        return default_storage.url(adjunto.ruta)
    c = _cloud()
    recurso, public_id, formato = adjunto.ruta.split(":", 2)
    base = f"https://res.cloudinary.com/{c['cloud'] if c else 'sin-config'}/{recurso}/upload"
    if recurso == "raw":
        return f"{base}/fl_attachment/{public_id}" if not miniatura else f"{base}/{public_id}"
    if miniatura:
        return f"{base}/c_fill,w_480,h_480,q_auto,f_jpg/{public_id}.jpg"
    if formato in ("heic", "heif"):
        return f"{base}/q_auto,f_jpg/{public_id}.jpg"
    return f"{base}/{public_id}.{formato}"


def abrir_local(adjunto):
    return default_storage.open(adjunto.ruta, "rb")

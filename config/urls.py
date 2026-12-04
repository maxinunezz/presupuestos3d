"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.http import HttpResponseRedirect, JsonResponse
from django.urls import include, path

from config.admin_dashboard import patch_admin_site

# Reordena/reagrupa el índice del admin (ver config/admin_dashboard.py).
patch_admin_site()

urlpatterns = [
    # Healthcheck de Railway: mientras el deploy nuevo no responda acá, sigue sirviendo el anterior.
    path('salud/', lambda request: JsonResponse({'ok': True}), name='salud'),
    # Una sola pantalla para entrar: el login del admin (que con el marco nuevo se veía roto) manda a /entrar/
    path('admin/login/', lambda r: HttpResponseRedirect('/entrar/' + ('?' + r.GET.urlencode() if r.GET else ''))),
    path('admin/', admin.site.urls),
    path('api/', include('config.api_urls')),
    # Vista set_language para el selector de idioma del admin (POST con 'language').
    path('i18n/', include('django.conf.urls.i18n')),
    # Pantalla propia (kanban, Taller y varios, Roque IA, Manual): ver equipo/views.py
    path('', include('equipo.urls')),
]

# En desarrollo, servir los archivos subidos (ej: los .3mf de los productos).
# En producción (Vercel) el storage es efímero; esto queda pendiente.
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

from django.contrib.auth.views import LogoutView
from django.urls import path

from . import contrasena, roque_chat, views

urlpatterns = [
    path("", views.inicio, name="inicio"),
    path("entrar/", views.Entrar.as_view(), name="entrar"),
    path("salir/", LogoutView.as_view(), name="salir"),
    path("entrar/olvide/", contrasena.olvide, name="contrasena_olvide"),
    path("entrar/nueva/", contrasena.nueva, name="contrasena_nueva"),
    path("configuracion/", views.configuracion, name="configuracion"),
    path("kanban/instrucciones/", views.instrucciones, name="kanban_instrucciones"),
    path("solicitudes/<int:pk>/resolver/", views.resolver_solicitud, name="solicitud_resolver"),
    path("kanban/", views.kanban, name="kanban"),
    path("kanban/<str:codigo>/", views.ficha, name="kanban_ficha"),
    path("kanban/<str:codigo>/accion/<str:clave>/", views.accion, name="kanban_accion"),
    path("kanban/<str:codigo>/comentar/", views.comentar, name="kanban_comentar"),
    path("kanban/<str:codigo>/adjuntar/", views.adjuntar, name="kanban_adjuntar"),
    path("kanban/<str:codigo>/dueno/", views.cambiar_dueno, name="kanban_dueno"),
    path("kanban/<str:codigo>/unir/", views.unir_a_pedido, name="kanban_unir"),
    path("comentario/<int:pk>/editar/", views.editar_comentario, name="comentario_editar"),
    path("adjunto/<int:pk>/papelera/", views.adjunto_papelera, name="adjunto_papelera"),
    path("archivo/<int:pk>/", views.archivo, name="archivo"),
    path("taller/", views.taller, name="taller"),
    path("taller/nueva/", views.taller_nueva, name="taller_nueva"),
    path("taller/<str:codigo>/mover/<str:estado>/", views.taller_mover, name="taller_mover"),
    path("taller/<str:codigo>/area/<str:area>/", views.taller_area, name="taller_area"),
    path("manual/", views.manual, name="manual"),
    path("buscar/", views.buscar, name="buscar"),
    path("roque/", views.roque, name="roque"),
    path("roque/registro/", views.roque_registro, name="roque_registro"),
    path("roque/registro/datos/", roque_chat.registro_datos, name="roque_registro_datos"),
    path("roque/mensajes/", roque_chat.mensajes, name="roque_mensajes"),
    path("roque/enviar/", roque_chat.enviar, name="roque_enviar"),
    path("roque/boton/", roque_chat.boton, name="roque_boton"),
]

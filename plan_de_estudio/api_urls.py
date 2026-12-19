from django.urls import path

from . import api_views

app_name = 'planeacion_api'

urlpatterns = [
    # A. Autenticación y Perfil Docente
    path('auth/login/', api_views.api_login, name='api_login'),
    path('auth/logout/', api_views.api_logout, name='api_logout'),
    path('auth/me/', api_views.api_me, name='api_me'),

    # B. Catálogos, Recursos y Ranking
    path('catalogos/', api_views.api_catalogos, name='api_catalogos'),
    path('recursos/', api_views.api_recursos, name='api_recursos'),
    path('ranking/', api_views.api_ranking_docentes, name='api_ranking'),

    # C. Asignaciones del Docente (solo lectura)
    path('asignaciones/', api_views.api_asignaciones_list, name='api_asignaciones_list'),
    path(
        'asignaciones/<int:asignacion_id>/',
        api_views.api_asignacion_detail,
        name='api_asignacion_detail',
    ),
    path(
        'asignaciones/<int:asignacion_id>/planeacion/',
        api_views.api_asignacion_planeacion,
        name='api_asignacion_planeacion',
    ),
    path(
        'asignaciones/<int:asignacion_id>/contexto-silabo/',
        api_views.api_asignacion_contexto_silabo,
        name='api_asignacion_contexto_silabo',
    ),
    path(
        'asignaciones/<int:asignacion_id>/contexto-guia/',
        api_views.api_asignacion_contexto_guia,
        name='api_asignacion_contexto_guia',
    ),
    path(
        'asignaciones/<int:asignacion_id>/contexto-examen/',
        api_views.api_asignacion_contexto_examen,
        name='api_asignacion_contexto_examen',
    ),

    # D. Sílabos
    path(
        'asignaciones/<int:asignacion_id>/silabos/',
        api_views.api_asignacion_silabos,
        name='api_asignacion_silabos',
    ),
    path(
        'silabos/<int:silabo_id>/',
        api_views.api_silabo_detail,
        name='api_silabo_detail',
    ),

    # E. Guías de Estudio Independiente
    path(
        'asignaciones/<int:asignacion_id>/guias/',
        api_views.api_asignacion_guias,
        name='api_asignacion_guias',
    ),
    path(
        'silabos/<int:silabo_id>/guia/',
        api_views.api_silabo_guia,
        name='api_silabo_guia',
    ),
    path(
        'guias/<int:guia_id>/',
        api_views.api_guia_detail,
        name='api_guia_detail',
    ),

    # F. Proyectos de Examen
    path(
        'asignaciones/<int:asignacion_id>/examenes/',
        api_views.api_asignacion_examenes,
        name='api_asignacion_examenes',
    ),
    path(
        'examenes/estimar/',
        api_views.api_examen_estimar,
        name='api_examen_estimar',
    ),
    path(
        'examenes/<int:examen_id>/',
        api_views.api_examen_detail,
        name='api_examen_detail',
    ),

    # G. Generación Asistida con IA
    path(
        'ia/generar-silabo/',
        api_views.api_ia_generar_silabo,
        name='api_ia_generar_silabo',
    ),
    path(
        'ia/generar-guia/',
        api_views.api_ia_generar_guia,
        name='api_ia_generar_guia',
    ),
    path(
        'ia/generar-examen/',
        api_views.api_ia_generar_examen,
        name='api_ia_generar_examen',
    ),

    # H. Descargas de Documentos Oficiales
    path(
        'asignaciones/<int:asignacion_id>/descargar/excel/',
        api_views.api_descargar_excel,
        name='api_descargar_excel',
    ),
    path(
        'asignaciones/<int:asignacion_id>/descargar/secuencia-didactica/',
        api_views.api_descargar_secuencia_didactica,
        name='api_descargar_secuencia_didactica',
    ),
    path(
        'asignaciones/<int:asignacion_id>/descargar/plan-tematico/',
        api_views.api_descargar_plan_tematico,
        name='api_descargar_plan_tematico',
    ),
    path(
        'asignaciones/<int:asignacion_id>/descargar/documento-adjunto/',
        api_views.api_descargar_documento_adjunto,
        name='api_descargar_documento_adjunto',
    ),
    path(
        'examenes/<int:examen_id>/descargar/proyecto/',
        api_views.api_descargar_proyecto_examen,
        name='api_descargar_proyecto_examen',
    ),
    path(
        'examenes/<int:examen_id>/descargar/estudiante/',
        api_views.api_descargar_examen_estudiante,
        name='api_descargar_examen_estudiante',
    ),
]

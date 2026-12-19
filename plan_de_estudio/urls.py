from django.contrib import admin
from django.urls import path, include
from django.views.generic import RedirectView
from plan_de_estudio import views, pwa_views, exam_views
from django.conf.urls.static import static
from django.conf import settings


urlpatterns = [
    # PWA y Trusted Web Activity (TWA)
    path('manifest.json', pwa_views.manifest_view, name='pwa_manifest'),
    path('sw.js', pwa_views.service_worker_view, name='pwa_sw'),
    path('offline/', pwa_views.offline_view, name='pwa_offline'),
    path('.well-known/assetlinks.json', pwa_views.assetlinks_view, name='pwa_assetlinks'),
    path('app/version.json', pwa_views.app_version_view, name='app_version'),
    path('app/descargar-apk/', pwa_views.app_download_view, name='app_download_apk'),

    #path('admin/', admin.site.urls),
    path('',views.inicio, name='inicio'),
    path('eventos/', include('eventos.urls')),
    path('api/eventos/', include('eventos.api_urls')),
    path('api/planeacion/', include('plan_de_estudio.api_urls')),
    path('acerca/', views.acerca_de, name='acerca'),
    path('admin/',admin.site.urls,),
    path('login/', views.login_view, name='login'),
    path('plan_de_estudio/',views.plan_estudio, name= 'plan_de_estudio'),
    path('detalle_silabo/',views.detalle_silabo,name='detalle_silabo'),
    path('detalle_silabo/<str:codigo>/', views.detalle_silabo, name='detalle_silabo_codigo'),
    path('guia-autodidactica/', views.guia_autodidactica, name='guia_autodidactica'),
    path('guia-autodidactica/<str:codigo>/', views.guia_autodidactica, name='guia_autodidactica_codigo'),
    path('secuencia-didactica/', views.secuencia_didactica, name='secuencia_didactica'),
    path('secuencia-didactica/<str:codigo>/', views.secuencia_didactica, name='secuencia_didactica_codigo'),
    path('generar_excel2/', views.generar_excel_original, name='generar_excel_original'),
    path('generar_excel/', views.generar_excel_original, name='generar_excel'),
    path('generar_docx/', views.generar_docx, name='generar_docx'),
    path('descargar-secuencia-didactica/', views.descargar_secuencia_didactica, name='descargar_secuencia_didactica'),
    path('descargar-secuencia-didactica/<str:codigo>/', views.descargar_secuencia_didactica, name='descargar_secuencia_didactica_codigo'),
    path('logout/', views.logout_view, name='logout'),
    path('success_view/', views.success_view, name='success_view'),
    path('generar-silabo/', views.generar_silabo, name='generar_silabo'),
    path('generar-estudio-independiente/', views.generar_estudio_independiente, name='generar_estudio_independiente'),
    
    # Rutas para formularios de sílabo y guía
    path('formulario_silabo/<int:asignacion_id>/', views.ver_formulario_silabo, name='ver_formulario_silabo'),
    path('formulario_guia/<int:asignacion_id>/', views.ver_formulario_guia, name='ver_formulario_guia'),
    path('guardar_silabo/<int:asignacion_id>/', views.guardar_silabo, name='guardar_silabo'),
    path('guardar-guia/<int:silabo_id>/', views.guardar_guia, name='guardar_guia'),

    # Rutas para Proyecto de Examen (Evaluaciones en Encuentros 4, 8 y 11)
    path('formulario_examen/<int:asignacion_id>/', exam_views.ver_formulario_examen, name='ver_formulario_examen'),
    path('guardar_examen/<int:asignacion_id>/', exam_views.guardar_examen, name='guardar_examen'),
    path('generar-proyecto-examen/', exam_views.generar_proyecto_examen, name='generar_proyecto_examen'),
    path('examenes/<int:asignacion_id>/', exam_views.detalle_examenes, name='detalle_examenes'),
    path('examen/actualizar/<int:examen_id>/', exam_views.actualizar_examen, name='actualizar_examen'),
    path('examen/descargar/<int:examen_id>/', exam_views.descargar_proyecto_examen, name='descargar_proyecto_examen'),
    path('examen/descargar-estudiante/<int:examen_id>/', exam_views.descargar_examen_estudiante, name='descargar_examen_estudiante'),
    path('centro-de-recursos/', views.vista_tutoriales, name='tutoriales'),
    path(
        'tutoriales/',
        RedirectView.as_view(pattern_name='tutoriales', permanent=False),
        name='tutoriales_legacy_redirect',
    ),

    # Ruta para cargar guía específica de un sílabo
    path('cargar_guia/<int:silabo_id>/', views.cargar_guia, name='cargar_guia'),
    path('silabo/actualizar/<int:silabo_id>/', views.actualizar_silabo, name='actualizar_silabo'),
    path('guia/actualizar/<int:guia_id>/', views.actualizar_guia, name='actualizar_guia'),
    
    # Rutas para el login/oauth de Google Classroom 
    path('google/authorize/', views.google_authorize_view, name='google_authorize'),
    path('oauth2callback/', views.google_oauth2callback_view, name='oauth2callback'),

    # Ruta para ver planeación completa (sílabos y guías)
    path('ver_planeacion/<int:asignacion_id>/', views.ver_planeacion, name='ver_planeacion'),

    # Ranking de cumplimiento docente
    path('ranking-docentes/', views.ranking_docentes, name='ranking_docentes'),

    # Rutas legales (Política de Privacidad y Términos de Servicio)
    path('privacidad/', views.politicas_privacidad, name='privacidad'),
    path('terminos/', views.terminos_servicio, name='terminos'),
]
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

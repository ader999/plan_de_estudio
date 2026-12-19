import datetime
import json
import logging
import os
import threading

from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import Count, Q
from django.http import FileResponse, HttpResponse
from django.urls import reverse
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from . import ai_generators, exam_views, pwa_views, views
from .api_permissions import (
    get_asignacion_or_error,
    get_examen_or_error,
    get_guia_or_error,
    get_silabo_or_error,
)
from .api_serializers import (
    AsignacionPlanEstudioSerializer,
    DocenteProfileSerializer,
    GuiaSerializer,
    ModeloIADocenteSerializer,
    ProyectoExamenSerializer,
    SilaboSerializer,
    normalizar_estado_examenes,
)
from .document_generators import _poblar_hoja_excel_asignacion
from .documento_proyecto_examen import (
    generar_documento_examen_estudiante,
    generar_documento_proyecto_examen,
)
from .documento_secuencia_didactica import generar_documento_secuencia_didactica
from .models import (
    AsignacionPlanEstudio,
    CORTE_POR_EVALUACION,
    ConfiguracionSistema,
    ENCUENTROS_EXAMEN,
    ENCUENTRO_POR_EVALUACION,
    Guia,
    ModeloIAConfig,
    ProyectoExamen,
    Silabo,
    TOTAL_ENCUENTROS_SILABO,
    TOTAL_EXAMENES,
    TRIMESTRES_ROMANOS,
    obtener_max_encuentros_guia,
)
from .ranking_utils import construir_ranking_docentes
from .template_utils import get_excel_template
from .trimestre_utils import parsear_trimestre_lectivo
from .utils.ai_normalizer import (
    normalizar_respuesta_examen,
    normalizar_respuesta_guia,
    normalizar_respuesta_silabo,
)
from .utils.curriculum_planner import (
    calcular_corte_y_presupuesto,
    calcular_puntajes_por_corte,
    calcular_tiempos_y_fechas,
    construir_historial_compacto,
    construir_mapa_maestro,
    extraer_contexto_asignatura,
    formatear_contexto_curricular,
    obtener_corte_para_encuentro,
)
from .utils.exam_utils import (
    MAX_HOJAS_IA,
    MIN_HOJAS_IA,
    MIN_PAGINAS_EXAMEN_EXCLUSIVO,
    calcular_puntaje_examen_disponible,
    estimar_paginas_examen,
    normalizar_items_examen_entrada,
    obtener_estado_examenes_asignacion,
    validar_items_examen,
    verificar_examen_bloqueando_encuentro,
)

logger = logging.getLogger(__name__)


# ============================================================================
# HELPERS INTERNOS
# ============================================================================


def _config_dict(config=None):
    if config is None:
        config = ConfiguracionSistema.get_solo()
    max_guias = obtener_max_encuentros_guia(config=config)
    return {
        'permitir_descarga_plan_tematico': bool(config.permitir_descarga_plan_tematico),
        'mostrar_ranking_docentes': bool(config.mostrar_ranking_docentes),
        'habilitar_ultimo_encuentro_guia': bool(config.habilitar_ultimo_encuentro_guia),
        'max_encuentros_guia': max_guias,
        'total_encuentros_silabo': TOTAL_ENCUENTROS_SILABO,
        'total_examenes': TOTAL_EXAMENES,
        'encuentros_examen': list(ENCUENTROS_EXAMEN),
    }


def _choices_to_list(choices):
    return [{'value': val, 'label': label} for val, label in choices]


def _get_modelos_ia_payload():
    modelos_qs = (
        ModeloIAConfig.objects.filter(activo=True, disponible_docentes=True)
        .select_related('proveedor_custom')
        .order_by('orden', 'id')
    )
    if modelos_qs.exists():
        return ModeloIADocenteSerializer(modelos_qs, many=True).data

    return [
        {
            'id': None,
            'value': 'google',
            'nombre_mostrar': 'Google - Gemini',
            'proveedor': 'google',
            'proveedor_nombre': 'Google Gemini',
            'modelo_id': 'google',
            'orden': 0,
        },
        {
            'id': None,
            'value': 'openai',
            'nombre_mostrar': 'OpenAI - o4-mini',
            'proveedor': 'openai',
            'proveedor_nombre': 'OpenAI',
            'modelo_id': 'openai',
            'orden': 1,
        },
        {
            'id': None,
            'value': 'deepseek',
            'nombre_mostrar': 'DeepSeek - Chat',
            'proveedor': 'deepseek',
            'proveedor_nombre': 'DeepSeek',
            'modelo_id': 'deepseek',
            'orden': 2,
        },
    ]


def _resolver_modelo_ia_docente(raw_modelo):
    """
    Valida el selector de modelo IA solicitado por el docente.
    Acepta IDs de ModeloIAConfig activos y disponibles para docentes, o nombres legados.
    """
    if raw_modelo is None or str(raw_modelo).strip() == '':
        primero = (
            ModeloIAConfig.objects.filter(activo=True, disponible_docentes=True)
            .order_by('orden', 'id')
            .first()
        )
        return (str(primero.id) if primero else 'google'), None

    modelo_str = str(raw_modelo).strip()
    if modelo_str.isdigit():
        existe = ModeloIAConfig.objects.filter(
            id=int(modelo_str), activo=True, disponible_docentes=True
        ).exists()
        if not existe:
            msg = 'El modelo de IA seleccionado no está disponible o no está activo para docentes.'
            return None, Response({'error': msg, 'detail': msg}, status=status.HTTP_400_BAD_REQUEST)
        return modelo_str, None

    if modelo_str.lower() in ('google', 'openai', 'deepseek'):
        return modelo_str.lower(), None

    msg = f"Modelo de IA '{modelo_str}' no válido."
    return None, Response({'error': msg, 'detail': msg}, status=status.HTTP_400_BAD_REQUEST)


def _validation_error_response(exc):
    if hasattr(exc, 'message_dict'):
        errors = {field: msgs[0] for field, msgs in exc.message_dict.items() if msgs}
        detail = '; '.join(f'{field}: {"; ".join(msgs)}' for field, msgs in exc.message_dict.items())
    else:
        errors = {'__all__': exc.messages[0] if exc.messages else str(exc)}
        detail = '; '.join(exc.messages) if getattr(exc, 'messages', None) else str(exc)
    return Response(
        {'detail': detail, 'error': detail, 'errors': errors},
        status=status.HTTP_400_BAD_REQUEST,
    )


def _sincronizar_contadores_desde_anotaciones(asignaciones):
    """Sincroniza en memoria/BD contadores si difieren respecto a los conteos reales anotados."""
    for a in asignaciones:
        s_db = getattr(a, 'silabos_db', None)
        g_db = getattr(a, 'guias_db', None)
        e_db = getattr(a, 'examenes_db', None)
        campos = []
        if s_db is not None and s_db > 0 and a.silabos_creados != s_db:
            a.silabos_creados = s_db
            campos.append('silabos_creados')
        if g_db is not None and g_db > 0 and a.guias_creadas != g_db:
            a.guias_creadas = g_db
            campos.append('guias_creadas')
        if e_db is not None and e_db > 0 and a.examenes_creados != e_db:
            a.examenes_creados = e_db
            campos.append('examenes_creados')
        if campos:
            a.save(update_fields=campos)


def _siguiente_encuentro_silabo(asignacion):
    existentes = set(asignacion.silabo_set.values_list('encuentros', flat=True))
    return next((n for n in range(1, TOTAL_ENCUENTROS_SILABO + 1) if n not in existentes), None)


def _serializar_slots_examenes(asignacion, estado_planeacion):
    examenes = list(
        ProyectoExamen.objects.filter(asignacion_plan=asignacion).order_by('numero_evaluacion')
    )
    examenes_map = {ex.numero_evaluacion: ex for ex in examenes}
    slots = []
    for num_eval, enc_hito in ((1, 4), (2, 8), (3, 11)):
        ex = examenes_map.get(num_eval)
        puntaje_info = calcular_puntaje_examen_disponible(asignacion, num_eval)
        slots.append({
            'numero_evaluacion': num_eval,
            'encuentro': enc_hito,
            'corte': CORTE_POR_EVALUACION[num_eval],
            'desbloqueado': estado_planeacion['silabos_creados'] >= enc_hito,
            'completado': ex is not None,
            'examen': ProyectoExamenSerializer(ex).data if ex else None,
            'puntaje_info': puntaje_info,
        })
    return slots


def _servir_archivo_plan(file_field, missing_msg):
    if not file_field or not getattr(file_field, 'name', ''):
        return Response({'detail': missing_msg}, status=status.HTTP_404_NOT_FOUND)
    nombre_archivo = os.path.basename(file_field.name)
    try:
        file_handle = file_field.open('rb')
        getattr(file_handle, 'file', None)
    except Exception as exc:
        logger.warning("No se pudo abrir archivo '%s': %s", file_field.name, exc)
        return Response(
            {'detail': f"No se pudo descargar el archivo '{nombre_archivo}' desde el almacenamiento."},
            status=status.HTTP_404_NOT_FOUND,
        )
    return FileResponse(file_handle, as_attachment=True, filename=nombre_archivo)


# ============================================================================
# A. AUTENTICACIÓN Y PERFIL DOCENTE
# ============================================================================


@api_view(['POST'])
@permission_classes([AllowAny])
def api_login(request):
    """Inicia sesión docente con username y password y retorna el Token DRF."""
    raw_username = request.data.get('username')
    raw_password = request.data.get('password')

    username = (
        raw_username.strip()
        if isinstance(raw_username, str)
        else (str(raw_username).strip() if raw_username is not None else '')
    )
    password = (
        raw_password.strip()
        if isinstance(raw_password, str)
        else (str(raw_password).strip() if raw_password is not None else '')
    )

    if not username or not password:
        return Response(
            {'detail': 'Se requieren el nombre de usuario y la contraseña.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    user = authenticate(request, username=username, password=password)
    if not user:
        return Response(
            {'detail': 'Credenciales inválidas. Por favor verifica usuario y contraseña.'},
            status=status.HTTP_401_UNAUTHORIZED,
        )

    token, _ = Token.objects.get_or_create(user=user)
    login(request, user)

    return Response({
        'token': token.key,
        'user': DocenteProfileSerializer(user).data,
        'config': _config_dict(),
        'detail': f'Bienvenido {user.get_full_name() or user.username}',
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_logout(request):
    """Cierra la sesión y revoca el Token DRF del docente."""
    try:
        request.user.auth_token.delete()
    except Exception:
        pass
    logout(request)
    return Response({'detail': 'Sesión cerrada correctamente.'})


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_me(request):
    """Obtiene el perfil del docente autenticado, configuración del sistema y estado de Google Classroom."""
    return Response({
        'user': DocenteProfileSerializer(request.user).data,
        'config': _config_dict(),
        'google_authorize_url': reverse('google_authorize'),
    })


# ============================================================================
# B. CATÁLOGOS Y RECURSOS
# ============================================================================


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_catalogos(request):
    """Retorna listas de opciones para formularios de Sílabo, Guía, Examen y Modelos IA."""
    config = ConfiguracionSistema.get_solo()
    return Response({
        'config': _config_dict(config),
        'silabo_choices': {
            'unidad': _choices_to_list(Silabo.UNIDAD_LIST),
            'eje_transversal': _choices_to_list(Silabo.EJE_TRANSVERSAL_LIST),
            'modalidad': _choices_to_list(Silabo.MODALIDAD_LIST),
            'tecnica_evaluacion': _choices_to_list(Silabo.TECNICA_EVALUACION_LIST),
            'tipo_evaluacion': _choices_to_list(Silabo.TIPO_EVALUACION_LIST),
            'periodo_tiempo_programado': _choices_to_list(Silabo.PERIODO_TIEMPO_LIST),
            'agente_evaluador': _choices_to_list(Silabo.AGENTE_EVALUADOR_LIST),
            'instrumento_evaluacion': _choices_to_list(Silabo.INSTRUMENTO_EVALUACION_LIST),
            'tipo_primer_momento': _choices_to_list(Silabo.TIPO_PRIMER_MOMENTO_LIST),
            'tipo_segundo_momento_claseteoria': _choices_to_list(
                Silabo.TIPO_SEGUNDO_MOMENTO_TEORIA_LIST
            ),
            'tipo_segundo_momento_practica': _choices_to_list(
                Silabo.TIPO_SEGUNDO_MOMENTO_PRACTICA_LIST
            ),
            'tipo_tercer_momento': _choices_to_list(Silabo.TIPO_TERCER_MOMENTO_LIST),
        },
        'guia_choices': {
            'unidad': _choices_to_list(Silabo.UNIDAD_LIST),
            'tipo_objetivo': _choices_to_list(Guia.TIPO_OBJETIVO_LIST),
            'tecnica_evaluacion': _choices_to_list(Silabo.TECNICA_EVALUACION_LIST),
            'tipo_evaluacion': _choices_to_list(Silabo.TIPO_EVALUACION_LIST),
            'instrumento_evaluacion': _choices_to_list(Silabo.INSTRUMENTO_EVALUACION_LIST),
            'agente_evaluador': _choices_to_list(Silabo.AGENTE_EVALUADOR_LIST),
            'periodo_tiempo_programado': _choices_to_list(Silabo.PERIODO_TIEMPO_LIST),
        },
        'examen_choices': {
            'modalidad': _choices_to_list(ProyectoExamen.MODALIDAD_CHOICES),
            'tipo_examen': _choices_to_list(ProyectoExamen.TIPO_EXAMEN_CHOICES),
            'numero_evaluacion': [
                {'value': val, 'label': label}
                for val, label in ProyectoExamen.NUMERO_EVALUACION_CHOICES
            ],
            'hojas_ia_opciones': list(range(MIN_HOJAS_IA, MAX_HOJAS_IA + 1)),
            'min_paginas_exclusivo': MIN_PAGINAS_EXAMEN_EXCLUSIVO,
        },
        'modelos_ia': _get_modelos_ia_payload(),
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_recursos(request):
    """Retorna URLs seguras de tutoriales y metadatos de la APK/app."""
    from django.core.files.storage import default_storage

    login_video_path = 'tutoriales/Iniciarsecion.mp4'
    general_tutorial_path = 'tutoriales/tutorial.mp4'
    login_video_url = None
    general_tutorial_url = None

    try:
        if default_storage.exists(login_video_path):
            login_video_url = default_storage.url(login_video_path)
    except Exception as exc:
        logger.warning("No se pudo obtener URL de '%s': %s", login_video_path, exc)

    try:
        if default_storage.exists(general_tutorial_path):
            general_tutorial_url = default_storage.url(general_tutorial_path)
    except Exception as exc:
        logger.warning("No se pudo obtener URL de '%s': %s", general_tutorial_path, exc)

    return Response({
        'login_video_url': login_video_url,
        'silabo_video_url': general_tutorial_url,
        'guia_video_url': general_tutorial_url,
        'apk_info': pwa_views.get_latest_apk_metadata(),
    })


# ============================================================================
# C. ASIGNACIONES DEL DOCENTE (SOLO LECTURA)
# ============================================================================


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_asignaciones_list(request):
    """Lista las asignaciones de planes de estudio pertenecientes únicamente al docente autenticado."""
    config = ConfiguracionSistema.get_solo()
    max_guias = obtener_max_encuentros_guia(config=config)

    qs = (
        AsignacionPlanEstudio.objects.filter(usuario=request.user)
        .select_related(
            'plan_de_estudio',
            'plan_de_estudio__asignatura',
            'plan_de_estudio__carrera',
            'plan_de_estudio__pr',
            'plan_de_estudio__pc',
            'plan_de_estudio__cr',
            'plan_de_estudio__plan_tematico_ref',
        )
        .prefetch_related(
            'examenes_set',
            'plan_de_estudio__plantematicos_asociados',
            'plan_de_estudio__programas_2026_asociados',
        )
        .annotate(
            silabos_db=Count('silabo_set', distinct=True),
            guias_db=Count('silabo_set__guias', distinct=True),
            examenes_db=Count('examenes_set', distinct=True),
        )
        .order_by('-id')
    )

    trimestre_lectivo = (request.GET.get('trimestre_lectivo') or '').strip()
    if trimestre_lectivo:
        qs = qs.filter(trimestre_lectivo=trimestre_lectivo)

    codigo = (request.GET.get('codigo') or '').strip()
    if codigo:
        qs = qs.filter(plan_de_estudio__codigo__iexact=codigo)

    con_silabos = (request.GET.get('con_silabos') or '').strip().lower()
    if con_silabos in ('true', '1', 'yes', 'si'):
        qs = qs.filter(silabos_db__gt=0)

    search = (request.GET.get('search') or '').strip()
    if search:
        qs = qs.filter(
            Q(plan_de_estudio__asignatura__nombre__icontains=search)
            | Q(plan_de_estudio__codigo__icontains=search)
            | Q(plan_de_estudio__carrera__nombre__icontains=search)
        )

    asignaciones = list(qs)
    _sincronizar_contadores_desde_anotaciones(asignaciones)

    serializer_ctx = {
        'request': request,
        'config_sistema': config,
        'max_guias': max_guias,
    }
    serialized = AsignacionPlanEstudioSerializer(
        asignaciones, many=True, context=serializer_ctx
    ).data

    pendientes_count = sum(
        1 for item in serialized if not item['estado_planeacion']['esta_completada']
    )
    completadas_count = len(serialized) - pendientes_count

    estado_filtro = (request.GET.get('estado') or 'todas').strip().lower()
    if estado_filtro == 'pendientes':
        filtradas = [
            item for item in serialized if not item['estado_planeacion']['esta_completada']
        ]
    elif estado_filtro == 'completadas':
        filtradas = [
            item for item in serialized if item['estado_planeacion']['esta_completada']
        ]
    else:
        filtradas = serialized

    return Response({
        'resumen': {
            'total': len(serialized),
            'pendientes': pendientes_count,
            'completadas': completadas_count,
            'max_guias': max_guias,
            'total_silabos': TOTAL_ENCUENTROS_SILABO,
            'total_examenes': TOTAL_EXAMENES,
        },
        'asignaciones': filtradas,
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_asignacion_detail(request, asignacion_id):
    """Retorna el detalle de una asignación del docente junto a puntajes por corte y exámenes."""
    asignacion, err = get_asignacion_or_error(request, asignacion_id)
    if err:
        return err

    exam_views._sincronizar_contadores_asignacion(asignacion)
    config = ConfiguracionSistema.get_solo()
    max_guias = obtener_max_encuentros_guia(config=config)

    ctx = {'request': request, 'config_sistema': config, 'max_guias': max_guias}
    asig_data = AsignacionPlanEstudioSerializer(asignacion, context=ctx).data
    estado = asig_data['estado_planeacion']

    silabos = list(asignacion.silabo_set.select_related('guia').prefetch_related('guias').order_by('encuentros'))
    resumen_silabos = [
        {
            'id': s.id,
            'encuentros': s.encuentros,
            'fecha': s.fecha.isoformat() if s.fecha else None,
            'unidad': s.unidad,
            'nombre_de_la_unidad': s.nombre_de_la_unidad,
            'puntaje': s.puntaje,
            'tiene_guia': bool(s.guia_id or s.guias.all()),
            'guia_id': s.guia_id or (s.guias.all()[0].id if s.guias.all() else None),
        }
        for s in silabos
    ]

    return Response({
        'asignacion': asig_data,
        'puntajes_por_corte': calcular_puntajes_por_corte(asignacion, incluir_examenes=True),
        'resumen_silabos': resumen_silabos,
        'resumen_examenes': _serializar_slots_examenes(asignacion, estado),
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_asignacion_planeacion(request, asignacion_id):
    """Equivalente JSON de `ver_planeacion`: detalle completo de encuentros 1..11 (sílabo, guía, examen)."""
    asignacion, err = get_asignacion_or_error(request, asignacion_id)
    if err:
        return err

    exam_views._sincronizar_contadores_asignacion(asignacion)
    config = ConfiguracionSistema.get_solo()
    max_guias = obtener_max_encuentros_guia(config=config)
    ctx = {'request': request, 'config_sistema': config, 'max_guias': max_guias}

    silabos = list(
        Silabo.objects.filter(asignacion_plan=asignacion)
        .select_related('guia')
        .prefetch_related('guias')
        .order_by('encuentros')
    )
    silabo_map = {s.encuentros: s for s in silabos}

    guias = list(
        Guia.objects.filter(silabo__asignacion_plan=asignacion).select_related('silabo')
    )
    guia_map = {}
    for g in guias:
        if g.silabo_id and g.silabo:
            guia_map[g.silabo.encuentros] = g
        elif g.numero_encuentro:
            guia_map[g.numero_encuentro] = g

    examenes = list(
        ProyectoExamen.objects.filter(asignacion_plan=asignacion).order_by('numero_evaluacion')
    )
    examen_map = {ex.encuentro: ex for ex in examenes}

    total_encuentros = TOTAL_ENCUENTROS_SILABO
    if silabos:
        total_encuentros = max([s.encuentros for s in silabos] + [TOTAL_ENCUENTROS_SILABO])

    encuentros = []
    for num in range(1, total_encuentros + 1):
        silabo_item = silabo_map.get(num)
        guia_item = guia_map.get(num)
        if not guia_item and silabo_item:
            for g in silabo_item.guias.all():
                guia_item = g
                break

        silabo_data = SilaboSerializer(silabo_item).data if silabo_item else None
        guia_data = GuiaSerializer(guia_item).data if guia_item else None
        examen_item = examen_map.get(num)
        examen_data = ProyectoExamenSerializer(examen_item).data if examen_item else None

        tiene_silabo = silabo_item is not None
        tiene_guia = guia_data is not None and len(guia_data.get('tareas', [])) > 0
        requiere_guia = (num <= max_guias) or tiene_guia
        es_encuentro_examen = num in ENCUENTROS_EXAMEN
        tiene_examen = examen_item is not None

        encuentros.append({
            'numero': num,
            'corte': obtener_corte_para_encuentro(num),
            'tiene_silabo': tiene_silabo,
            'tiene_guia': tiene_guia,
            'requiere_guia': requiere_guia,
            'es_encuentro_examen': es_encuentro_examen,
            'tiene_examen': tiene_examen,
            'completo': (
                tiene_silabo
                and (tiene_guia or not requiere_guia)
                and (tiene_examen or not es_encuentro_examen)
            ),
            'silabo': silabo_data,
            'guia': guia_data,
            'examen': examen_data,
        })

    return Response({
        'asignacion': AsignacionPlanEstudioSerializer(asignacion, context=ctx).data,
        'puntajes_por_corte': calcular_puntajes_por_corte(asignacion, incluir_examenes=True),
        'silabos_count': sum(1 for e in encuentros if e['tiene_silabo']),
        'guias_count': sum(1 for e in encuentros if e['tiene_guia']),
        'examenes_count': sum(1 for e in encuentros if e['tiene_examen']),
        'total_examenes': TOTAL_EXAMENES,
        'max_guias': max_guias,
        'total_encuentros': total_encuentros,
        'encuentros': encuentros,
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_asignacion_contexto_silabo(request, asignacion_id):
    """Retorna el contexto previo y sugerencias para crear el próximo sílabo de la asignación."""
    asignacion, err = get_asignacion_or_error(request, asignacion_id)
    if err:
        return err

    exam_views._sincronizar_contadores_asignacion(asignacion)
    max_guias = obtener_max_encuentros_guia()
    proximo_encuentro = _siguiente_encuentro_silabo(asignacion)
    silabos_creados = asignacion.silabo_set.count()

    bloqueo_examen = (
        verificar_examen_bloqueando_encuentro(asignacion, proximo_encuentro)
        if proximo_encuentro is not None
        else None
    )

    puede_crear = True
    razon_bloqueo = ''
    if proximo_encuentro is None:
        puede_crear = False
        razon_bloqueo = f'Ya se han completado los {TOTAL_ENCUENTROS_SILABO} sílabos para {asignacion.plan_de_estudio}.'
    elif bloqueo_examen is not None:
        num_eval_bloq, enc_bloq = bloqueo_examen
        puede_crear = False
        razon_bloqueo = (
            f'Debe completar el Proyecto de Examen #{num_eval_bloq} (Encuentro {enc_bloq}) '
            f'antes de continuar con el sílabo del encuentro {proximo_encuentro}.'
        )

    plan_tematico = asignacion.plan_de_estudio.get_plan_tematico_efectivo()
    programa_2026 = asignacion.plan_de_estudio.programas_2026_asociados.first()
    mostrar_ia = bool(plan_tematico) or bool(programa_2026)

    valores_iniciales = {
        'codigo': asignacion.plan_de_estudio.codigo,
        'encuentros': proximo_encuentro,
    }
    if proximo_encuentro is not None:
        unidad_info = None
        try:
            ctx_info = extraer_contexto_asignatura(asignacion.plan_de_estudio)
            mapa = construir_mapa_maestro(ctx_info['unidades'])
            enc_plan = mapa['por_encuentro'].get(proximo_encuentro)
            if enc_plan:
                unidad_info = enc_plan['unidad_dict']
                valores_iniciales['unidad_sugerida'] = enc_plan['unidad_romano']
                valores_iniciales['nombre_unidad_sugerido'] = enc_plan['unidad_nombre']
        except ValueError:
            pass

        presupuesto = calcular_corte_y_presupuesto(
            asignacion, proximo_encuentro, es_guia=False, max_guias=max_guias
        )
        tiempos = calcular_tiempos_y_fechas(
            asignacion, proximo_encuentro, unidad_info=unidad_info, max_guias=max_guias
        )
        valores_iniciales.update({
            'fecha_sugerida': tiempos['fecha_encuentro'],
            'corte_sugerido': presupuesto['corte'],
            'presupuesto_sugerido': presupuesto,
            'tiempos_sugeridos': tiempos,
        })

    return Response({
        'asignacion_id': asignacion.id,
        'puede_crear': puede_crear,
        'razon_bloqueo': razon_bloqueo,
        'proximo_encuentro': proximo_encuentro,
        'silabos_creados': silabos_creados,
        'previous_scores': calcular_puntajes_por_corte(asignacion),
        'mostrar_ia': mostrar_ia,
        'valores_iniciales': valores_iniciales,
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_asignacion_contexto_guia(request, asignacion_id):
    """Retorna el contexto y sílabo pendiente para crear la siguiente guía de estudio."""
    asignacion, err = get_asignacion_or_error(request, asignacion_id)
    if err:
        return err

    exam_views._sincronizar_contadores_asignacion(asignacion)
    max_guias = obtener_max_encuentros_guia()
    silabos_creados = asignacion.silabo_set.count()
    guias_creadas = Guia.objects.filter(silabo__asignacion_plan=asignacion).count()

    silabo_id_param = (request.GET.get('silabo_id') or '').strip()
    silabo = None
    if silabo_id_param:
        if not silabo_id_param.isdigit():
            return Response(
                {'detail': 'El parámetro silabo_id debe ser un número entero.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        silabo = Silabo.objects.filter(
            id=int(silabo_id_param), asignacion_plan=asignacion
        ).first()
        if silabo is None:
            return Response(
                {'detail': 'No se encontró el sílabo en esta asignación.'},
                status=status.HTTP_404_NOT_FOUND,
            )
    else:
        silabo = views._obtener_silabo_pendiente_guia(asignacion, max_guias=max_guias)

    puede_crear = True
    razon_bloqueo = ''
    guia_existente = Guia.objects.filter(silabo=silabo).first() if silabo else None
    encuentro_guia = silabo.encuentros if silabo else None

    if silabo and silabo.encuentros > max_guias and not guia_existente:
        puede_crear = False
        razon_bloqueo = (
            f'El encuentro {silabo.encuentros} no requiere guía de estudio independiente '
            f'(máximo actual: {max_guias} guías).'
        )
    elif silabo and guia_existente:
        puede_crear = False
        razon_bloqueo = (
            f'El sílabo del encuentro {silabo.encuentros} ya tiene una guía asociada (ID {guia_existente.id}).'
        )
    elif not silabo:
        puede_crear = False
        if guias_creadas >= max_guias:
            razon_bloqueo = (
                f'Ya se han completado las {max_guias} guías de estudio para {asignacion.plan_de_estudio}.'
            )
        elif silabos_creados == 0:
            razon_bloqueo = 'Debe crear al menos un sílabo antes de generar guías de estudio.'
        else:
            encuentros_con_guia = set(
                Guia.objects.filter(silabo__asignacion_plan=asignacion).values_list(
                    'silabo__encuentros', flat=True
                )
            )
            encuentro_guia = next(
                (n for n in range(1, max_guias + 1) if n not in encuentros_con_guia),
                min(guias_creadas + 1, max_guias),
            )
            razon_bloqueo = (
                f'Todos los sílabos creados ya tienen guía asociada. '
                f'Cree primero el sílabo del encuentro {encuentro_guia}.'
            )

    plan_tematico = asignacion.plan_de_estudio.get_plan_tematico_efectivo()
    programa_2026 = asignacion.plan_de_estudio.programas_2026_asociados.first()
    mostrar_ia = bool(plan_tematico) or bool(programa_2026)

    silabo_pendiente_data = None
    valores_iniciales = {}
    if silabo:
        silabo_pendiente_data = {
            'id': silabo.id,
            'encuentros': silabo.encuentros,
            'fecha': silabo.fecha.isoformat() if silabo.fecha else None,
            'unidad': silabo.unidad,
            'nombre_de_la_unidad': silabo.nombre_de_la_unidad,
            'guia_existente_id': guia_existente.id if guia_existente else None,
        }
        if silabo.encuentros <= max_guias:
            unidad_info = None
            try:
                ctx_info = extraer_contexto_asignatura(asignacion.plan_de_estudio)
                mapa = construir_mapa_maestro(ctx_info['unidades'])
                enc_plan = mapa['por_encuentro'].get(silabo.encuentros)
                if enc_plan:
                    unidad_info = enc_plan['unidad_dict']
            except ValueError:
                pass
            presupuesto = calcular_corte_y_presupuesto(
                asignacion, silabo.encuentros, es_guia=True, max_guias=max_guias
            )
            tiempos = calcular_tiempos_y_fechas(
                asignacion,
                silabo.encuentros,
                unidad_info=unidad_info,
                silabo=silabo,
                max_guias=max_guias,
            )
            valores_iniciales = {
                'fecha': silabo.fecha.isoformat() if silabo.fecha else tiempos['fecha_encuentro'],
                'unidad': silabo.unidad,
                'nombre_de_la_unidad': silabo.nombre_de_la_unidad,
                'corte_sugerido': presupuesto['corte'],
                'presupuesto_sugerido': presupuesto,
                'tiempos_sugeridos': tiempos,
            }

    exclude_guia_id = guia_existente.id if guia_existente else None
    return Response({
        'asignacion_id': asignacion.id,
        'puede_crear': puede_crear,
        'razon_bloqueo': razon_bloqueo,
        'silabo_pendiente': silabo_pendiente_data,
        'encuentro': encuentro_guia,
        'silabos_creados': silabos_creados,
        'guias_creadas': guias_creadas,
        'max_guias': max_guias,
        'previous_scores': calcular_puntajes_por_corte(asignacion, exclude_guia_id=exclude_guia_id),
        'mostrar_ia': mostrar_ia,
        'valores_iniciales': valores_iniciales,
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_asignacion_contexto_examen(request, asignacion_id):
    """Retorna el contexto, puntaje disponible y valores por defecto para un Proyecto de Examen."""
    asignacion, err = get_asignacion_or_error(request, asignacion_id)
    if err:
        return err

    exam_views._sincronizar_contadores_asignacion(asignacion)
    max_guias = obtener_max_encuentros_guia()
    estado = normalizar_estado_examenes(
        obtener_estado_examenes_asignacion(asignacion, max_guias=max_guias)
    )

    eval_param = (request.GET.get('evaluacion') or '').strip()
    num_eval = None
    puede_crear = False
    razon_bloqueo = ''
    examen_existente_id = None

    if eval_param:
        if not eval_param.isdigit() or int(eval_param) not in (1, 2, 3):
            return Response(
                {'detail': 'El parámetro evaluacion debe ser 1, 2 o 3.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        num_eval = int(eval_param)
        existente = ProyectoExamen.objects.filter(
            asignacion_plan=asignacion, numero_evaluacion=num_eval
        ).first()
        if existente:
            examen_existente_id = existente.id
            puede_crear = False
            razon_bloqueo = (
                f'El Proyecto de Examen #{num_eval} ya existe (ID {existente.id}). '
                'Puede editarlo mediante PUT/PATCH.'
            )
        else:
            enc_req = ENCUENTRO_POR_EVALUACION[num_eval]
            if estado['silabos_creados'] >= enc_req:
                puede_crear = True
            else:
                puede_crear = False
                razon_bloqueo = (
                    f'La Evaluación #{num_eval} (Encuentro {enc_req}) solo se activa '
                    f'al completar el sílabo del encuentro {enc_req}.'
                )
    else:
        num_eval = estado['siguiente_evaluacion']
        puede_crear = estado['puede_generar_examen']
        razon_bloqueo = estado['razon_bloqueo_examen']

    puntaje_info = None
    valores_iniciales = {}
    encuentro = None
    periodo_corte = None
    if num_eval is not None:
        encuentro = ENCUENTRO_POR_EVALUACION[num_eval]
        periodo_corte = CORTE_POR_EVALUACION[num_eval]
        puntaje_info = calcular_puntaje_examen_disponible(asignacion, num_eval)
        if puntaje_info['bloqueado_por_puntaje'] and puede_crear:
            puede_crear = False
            razon_bloqueo = (
                f"No hay puntos disponibles en {periodo_corte} "
                f"(acumulado actual: {puntaje_info['acumulado_total']}/100 pts)."
            )
        defaults = exam_views._datos_defecto_encabezado(asignacion, num_eval)
        valores_iniciales = {
            'fecha': defaults['fecha'].isoformat(),
            'anio_lectivo': defaults['anio_lectivo'],
            'trimestre': defaults['trimestre'],
            'carrera_texto': defaults['carrera_texto'],
            'codigo_grupo': '',
            'modalidad': 'Por encuentro',
            'tipo_examen': 'De corte evaluativo',
            'municipio': 'Municipio Jalapa',
            'hojas_objetivo_ia': MIN_HOJAS_IA,
        }

    plan_tematico = asignacion.plan_de_estudio.get_plan_tematico_efectivo()
    programa_2026 = asignacion.plan_de_estudio.programas_2026_asociados.first()
    mostrar_ia = bool(plan_tematico) or bool(programa_2026) or asignacion.silabo_set.exists()

    return Response({
        'asignacion_id': asignacion.id,
        'puede_crear': puede_crear,
        'razon_bloqueo': razon_bloqueo,
        'examen_existente_id': examen_existente_id,
        'numero_evaluacion': num_eval,
        'encuentro': encuentro,
        'periodo_corte': periodo_corte,
        'puntaje_info': puntaje_info,
        'mostrar_ia': mostrar_ia,
        'hojas_ia_opciones': list(range(MIN_HOJAS_IA, MAX_HOJAS_IA + 1)),
        'min_paginas_exclusivo': MIN_PAGINAS_EXAMEN_EXCLUSIVO,
        'valores_iniciales': valores_iniciales,
    })


# ============================================================================
# D. SÍLABOS (CREAR / LEER / EDITAR)
# ============================================================================


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def api_asignacion_silabos(request, asignacion_id):
    """Lista los sílabos de una asignación docente o crea el siguiente sílabo."""
    asignacion, err = get_asignacion_or_error(request, asignacion_id)
    if err:
        return err

    if request.method == 'GET':
        silabos = (
            Silabo.objects.filter(asignacion_plan=asignacion)
            .select_related('asignacion_plan', 'guia')
            .prefetch_related('guias')
            .order_by('encuentros')
        )
        return Response({
            'asignacion_id': asignacion.id,
            'total': silabos.count(),
            'silabos': SilaboSerializer(silabos, many=True).data,
        })

    # POST: Crear nuevo sílabo
    data = dict(request.data)
    raw_enc = data.get('encuentros')
    if raw_enc in (None, ''):
        encuentros = _siguiente_encuentro_silabo(asignacion)
        if encuentros is None:
            return Response(
                {
                    'detail': f'Ya se han completado los {TOTAL_ENCUENTROS_SILABO} sílabos para esta asignación.',
                    'codigo': 'SILABOS_COMPLETOS',
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        data['encuentros'] = encuentros
    else:
        try:
            encuentros = int(raw_enc)
        except (ValueError, TypeError):
            return Response(
                {'detail': 'El número de encuentro debe ser un entero entre 1 y 11.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not (1 <= encuentros <= TOTAL_ENCUENTROS_SILABO):
            return Response(
                {'detail': 'El número de encuentro debe estar entre 1 y 11.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

    if Silabo.objects.filter(asignacion_plan=asignacion, encuentros=encuentros).exists():
        return Response(
            {
                'detail': f'Ya existe un sílabo registrado para el encuentro {encuentros}.',
                'codigo': 'ENCUENTRO_DUPLICADO',
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    bloqueo_examen = verificar_examen_bloqueando_encuentro(asignacion, encuentros)
    if bloqueo_examen is not None:
        num_eval_bloq, enc_bloq = bloqueo_examen
        return Response(
            {
                'detail': (
                    f'Debe completar el Proyecto de Examen #{num_eval_bloq} (Encuentro {enc_bloq}) '
                    f'antes de guardar el sílabo del encuentro {encuentros}.'
                ),
                'codigo': 'EXAMEN_PENDIENTE',
                'numero_evaluacion': num_eval_bloq,
                'encuentro_examen': enc_bloq,
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    serializer = SilaboSerializer(data=data)
    if not serializer.is_valid():
        return Response(
            {'detail': 'Errores de validación', 'errors': serializer.errors},
            status=status.HTTP_400_BAD_REQUEST,
        )

    validated = dict(serializer.validated_data)
    validated['codigo'] = asignacion.plan_de_estudio.codigo
    validated['encuentros'] = encuentros
    validated['asignacion_plan'] = asignacion

    silabo = Silabo(**validated)
    try:
        silabo.full_clean()
        silabo.save()
    except ValidationError as exc:
        return _validation_error_response(exc)

    asignacion.silabos_creados = asignacion.silabo_set.count()
    asignacion.save(update_fields=['silabos_creados'])

    estado = normalizar_estado_examenes(obtener_estado_examenes_asignacion(asignacion))
    return Response(
        {
            'detail': f'Sílabo del encuentro {silabo.encuentros} guardado correctamente.',
            'silabo': SilaboSerializer(silabo).data,
            'estado_planeacion': estado,
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(['GET', 'PUT', 'PATCH'])
@permission_classes([IsAuthenticated])
def api_silabo_detail(request, silabo_id):
    """Obtiene o actualiza un sílabo existente perteneciente al docente autenticado."""
    silabo, err = get_silabo_or_error(request, silabo_id)
    if err:
        return err

    asignacion = silabo.asignacion_plan
    if request.method == 'GET':
        return Response({
            'silabo': SilaboSerializer(silabo).data,
            'previous_scores': calcular_puntajes_por_corte(asignacion, exclude_silabo_id=silabo.id),
        })

    partial = request.method == 'PATCH'
    serializer = SilaboSerializer(silabo, data=request.data, partial=partial)
    if not serializer.is_valid():
        return Response(
            {'detail': 'Errores de validación', 'errors': serializer.errors},
            status=status.HTTP_400_BAD_REQUEST,
        )

    for attr, val in serializer.validated_data.items():
        if attr in ('asignacion_plan', 'encuentros', 'codigo', 'guia'):
            continue
        setattr(silabo, attr, val)

    try:
        silabo.full_clean()
        silabo.save()
    except ValidationError as exc:
        return _validation_error_response(exc)

    return Response({
        'detail': f'Sílabo del encuentro {silabo.encuentros} actualizado correctamente.',
        'silabo': SilaboSerializer(silabo).data,
        'previous_scores': calcular_puntajes_por_corte(asignacion, exclude_silabo_id=silabo.id),
    })


# ============================================================================
# E. GUÍAS DE ESTUDIO INDEPENDIENTE (CREAR / LEER / EDITAR)
# ============================================================================


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_asignacion_guias(request, asignacion_id):
    """Lista todas las guías de estudio independiente de una asignación del docente."""
    asignacion, err = get_asignacion_or_error(request, asignacion_id)
    if err:
        return err

    guias = (
        Guia.objects.filter(silabo__asignacion_plan=asignacion)
        .select_related('silabo', 'silabo__asignacion_plan')
        .order_by('numero_encuentro')
    )
    return Response({
        'asignacion_id': asignacion.id,
        'total': guias.count(),
        'guias': GuiaSerializer(guias, many=True).data,
    })


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def api_silabo_guia(request, silabo_id):
    """Obtiene o crea la guía de estudio independiente asociada a un sílabo del docente."""
    silabo, err = get_silabo_or_error(request, silabo_id)
    if err:
        return err

    max_guias = obtener_max_encuentros_guia()
    existing_guia = Guia.objects.filter(silabo=silabo).select_related('silabo').first()

    if request.method == 'GET':
        if not existing_guia:
            msg = (
                f'El encuentro {silabo.encuentros} corresponde al cierre de curso y no requiere guía de estudio independiente.'
                if silabo.encuentros > max_guias
                else 'Este sílabo aún no tiene una guía de estudio asociada.'
            )
            return Response({'detail': msg}, status=status.HTTP_404_NOT_FOUND)
        return Response({
            'guia': GuiaSerializer(existing_guia).data,
            'previous_scores': calcular_puntajes_por_corte(
                silabo.asignacion_plan, exclude_guia_id=existing_guia.id
            ),
        })

    # POST: Crear guía para el sílabo
    if existing_guia:
        return Response(
            {
                'detail': 'Este sílabo ya tiene una guía asociada. Use PUT/PATCH sobre la guía existente para actualizarla.',
                'codigo': 'GUIA_EXISTENTE',
                'guia_id': existing_guia.id,
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    if silabo.encuentros > max_guias:
        return Response(
            {
                'detail': (
                    f'El encuentro {silabo.encuentros} no requiere guía de estudio independiente. '
                    f'Solo se permiten guías para los encuentros 1 al {max_guias}.'
                ),
                'codigo': 'ENCUENTRO_SIN_GUIA',
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    serializer = GuiaSerializer(data=request.data)
    if not serializer.is_valid():
        return Response(
            {'detail': 'Errores de validación', 'errors': serializer.errors},
            status=status.HTTP_400_BAD_REQUEST,
        )

    validated = dict(serializer.validated_data)
    guia = Guia(silabo=silabo, numero_encuentro=silabo.encuentros, **validated)
    try:
        guia.full_clean()
        guia.save()
    except ValidationError as exc:
        return _validation_error_response(exc)

    silabo.guia = guia
    silabo.save(update_fields=['guia'])

    asignacion = silabo.asignacion_plan
    asignacion.guias_creadas = Guia.objects.filter(
        silabo__asignacion_plan=asignacion
    ).count()
    asignacion.save(update_fields=['guias_creadas'])

    from .services.google_classroom import subir_tareas_desde_guia

    thread = threading.Thread(target=subir_tareas_desde_guia, args=(guia,))
    thread.start()

    estado = normalizar_estado_examenes(
        obtener_estado_examenes_asignacion(asignacion, max_guias=max_guias)
    )
    return Response(
        {
            'detail': f'Guía del encuentro {guia.numero_encuentro} guardada correctamente.',
            'guia': GuiaSerializer(guia).data,
            'estado_planeacion': estado,
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(['GET', 'PUT', 'PATCH'])
@permission_classes([IsAuthenticated])
def api_guia_detail(request, guia_id):
    """Obtiene o actualiza una guía de estudio existente del docente."""
    guia, err = get_guia_or_error(request, guia_id)
    if err:
        return err

    asignacion = guia.silabo.asignacion_plan
    if request.method == 'GET':
        return Response({
            'guia': GuiaSerializer(guia).data,
            'previous_scores': calcular_puntajes_por_corte(asignacion, exclude_guia_id=guia.id),
        })

    partial = request.method == 'PATCH'
    serializer = GuiaSerializer(guia, data=request.data, partial=partial)
    if not serializer.is_valid():
        return Response(
            {'detail': 'Errores de validación', 'errors': serializer.errors},
            status=status.HTTP_400_BAD_REQUEST,
        )

    for attr, val in serializer.validated_data.items():
        if attr in ('silabo', 'numero_encuentro'):
            continue
        setattr(guia, attr, val)

    try:
        guia.full_clean()
        guia.save()
    except ValidationError as exc:
        return _validation_error_response(exc)

    return Response({
        'detail': f'Guía del encuentro {guia.numero_encuentro} actualizada correctamente.',
        'guia': GuiaSerializer(guia).data,
        'previous_scores': calcular_puntajes_por_corte(asignacion, exclude_guia_id=guia.id),
    })


# ============================================================================
# F. PROYECTOS DE EXAMEN (CREAR / LEER / EDITAR / ESTIMADOR)
# ============================================================================


def _extraer_hojas_ia_o_error(raw_val):
    if raw_val in (None, '', 0, '0'):
        return None, None
    try:
        h_val = int(raw_val)
    except (ValueError, TypeError):
        return None, Response(
            {'detail': f'hojas_objetivo_ia debe estar entre {MIN_HOJAS_IA} y {MAX_HOJAS_IA}.'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not (MIN_HOJAS_IA <= h_val <= MAX_HOJAS_IA):
        return None, Response(
            {'detail': f'hojas_objetivo_ia debe estar entre {MIN_HOJAS_IA} y {MAX_HOJAS_IA}.'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return h_val, None


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def api_asignacion_examenes(request, asignacion_id):
    """Lista los 3 slots de Proyecto de Examen de una asignación o crea uno desbloqueado."""
    asignacion, err = get_asignacion_or_error(request, asignacion_id)
    if err:
        return err

    exam_views._sincronizar_contadores_asignacion(asignacion)
    max_guias = obtener_max_encuentros_guia()

    if request.method == 'GET':
        estado = normalizar_estado_examenes(
            obtener_estado_examenes_asignacion(asignacion, max_guias=max_guias)
        )
        return Response({
            'asignacion_id': asignacion.id,
            'estado_examenes': estado,
            'slots': _serializar_slots_examenes(asignacion, estado),
        })

    # POST: Crear nuevo ProyectoExamen
    data = request.data
    try:
        num_eval = int(data.get('numero_evaluacion'))
    except (ValueError, TypeError):
        return Response(
            {'detail': 'Número de evaluación inválido (debe ser 1, 2 o 3).'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if num_eval not in (1, 2, 3):
        return Response(
            {'detail': 'Número de evaluación inválido (debe ser 1, 2 o 3).'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    existente = ProyectoExamen.objects.filter(
        asignacion_plan=asignacion, numero_evaluacion=num_eval
    ).first()
    if existente:
        return Response(
            {
                'detail': f'Ya existe un Proyecto de Examen registrado para la evaluación #{num_eval}. Use PUT/PATCH para editarlo.',
                'codigo': 'EXAMEN_EXISTENTE',
                'examen_id': existente.id,
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    enc_hito = ENCUENTRO_POR_EVALUACION[num_eval]
    corte = CORTE_POR_EVALUACION[num_eval]
    silabos_count = max(asignacion.silabos_creados or 0, asignacion.silabo_set.count())
    if silabos_count < enc_hito:
        return Response(
            {
                'detail': (
                    f'El Proyecto de Examen #{num_eval} solo se habilita después de completar '
                    f'el sílabo del encuentro {enc_hito} (sílabos actuales: {silabos_count}).'
                ),
                'codigo': 'EXAMEN_BLOQUEADO',
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    puntaje_info = calcular_puntaje_examen_disponible(asignacion, num_eval)
    if puntaje_info['bloqueado_por_puntaje']:
        return Response(
            {
                'detail': (
                    f"No quedan puntos disponibles en {corte} "
                    f"(acumulado actual: {puntaje_info['acumulado_total']}/100 pts entre sílabos y guías)."
                ),
                'codigo': 'SIN_PUNTAJE_DISPONIBLE',
                'puntaje_info': puntaje_info,
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    es_valido, items_limpios, errores, estimacion = validar_items_examen(
        data.get('items'), puntaje_info['puntaje_disponible']
    )
    if not es_valido:
        return Response(
            {
                'detail': ' '.join(errores),
                'errors': errores,
                'estimacion': estimacion,
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    defaults = exam_views._datos_defecto_encabezado(asignacion, num_eval)
    fecha_raw = str(data.get('fecha') or defaults['fecha'].isoformat()).strip()
    try:
        fecha_obj = datetime.date.fromisoformat(fecha_raw[:10])
    except ValueError:
        return Response(
            {'detail': 'La fecha del examen no es válida (use YYYY-MM-DD).'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    modalidad = str(data.get('modalidad') or 'Por encuentro').strip()
    if modalidad not in dict(ProyectoExamen.MODALIDAD_CHOICES):
        return Response(
            {'detail': f"Modalidad '{modalidad}' no válida."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    tipo_examen = str(data.get('tipo_examen') or 'De corte evaluativo').strip()
    if tipo_examen not in dict(ProyectoExamen.TIPO_EXAMEN_CHOICES):
        return Response(
            {'detail': f"Tipo de examen '{tipo_examen}' no válido."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    hojas_ia, err_hojas = _extraer_hojas_ia_o_error(data.get('hojas_objetivo_ia'))
    if err_hojas:
        return err_hojas

    from decimal import Decimal

    examen = ProyectoExamen(
        asignacion_plan=asignacion,
        silabo=defaults['silabo_hito'],
        numero_evaluacion=num_eval,
        encuentro=enc_hito,
        periodo_corte=corte,
        fecha=fecha_obj,
        anio_lectivo=str(data.get('anio_lectivo') or defaults['anio_lectivo']).strip()[:20],
        trimestre=str(data.get('trimestre') or defaults['trimestre']).strip()[:20],
        codigo_grupo=str(data.get('codigo_grupo') or '').strip()[:100],
        carrera_texto=str(data.get('carrera_texto') or defaults['carrera_texto']).strip()[:255],
        modalidad=modalidad,
        tipo_examen=tipo_examen,
        municipio=str(data.get('municipio') or 'Municipio Jalapa').strip()[:100],
        items_json=items_limpios,
        puntaje_total=sum(it['puntaje'] for it in items_limpios),
        paginas_estimadas=min(
            Decimal('99.9'), Decimal(f"{float(estimacion['paginas_estimadas']):.1f}")
        ),
        hojas_objetivo_ia=hojas_ia,
    )

    try:
        examen.full_clean()
        examen.save()
    except ValidationError as exc:
        return _validation_error_response(exc)
    except IntegrityError:
        return Response(
            {'detail': 'Ya existe un Proyecto de Examen registrado para esta evaluación.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    asignacion.examenes_creados = ProyectoExamen.objects.filter(asignacion_plan=asignacion).count()
    asignacion.save(update_fields=['examenes_creados'])

    estado = normalizar_estado_examenes(
        obtener_estado_examenes_asignacion(asignacion, max_guias=max_guias)
    )
    return Response(
        {
            'detail': f'Proyecto de Examen #{examen.numero_evaluacion} guardado correctamente.',
            'examen': ProyectoExamenSerializer(examen).data,
            'estimacion': estimacion,
            'puntaje_info': calcular_puntaje_examen_disponible(asignacion, num_eval),
            'estado_planeacion': estado,
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(['GET', 'PUT', 'PATCH'])
@permission_classes([IsAuthenticated])
def api_examen_detail(request, examen_id):
    """Obtiene o actualiza un Proyecto de Examen existente perteneciente al docente."""
    examen, err = get_examen_or_error(request, examen_id)
    if err:
        return err

    asignacion = examen.asignacion_plan
    puntaje_info = calcular_puntaje_examen_disponible(asignacion, examen.numero_evaluacion)

    if request.method == 'GET':
        return Response({
            'examen': ProyectoExamenSerializer(examen).data,
            'puntaje_info': puntaje_info,
            'estimacion': estimar_paginas_examen(examen.items_json or []),
        })

    if puntaje_info['bloqueado_por_puntaje']:
        return Response(
            {
                'detail': (
                    f"No quedan puntos disponibles en {examen.periodo_corte} "
                    f"(acumulado actual: {puntaje_info['acumulado_total']}/100 pts)."
                ),
                'codigo': 'SIN_PUNTAJE_DISPONIBLE',
                'puntaje_info': puntaje_info,
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    data = request.data
    partial = request.method == 'PATCH'

    if 'items' in data or not partial:
        raw_items = data.get('items')
    else:
        raw_items = examen.items_json

    es_valido, items_limpios, errores, estimacion = validar_items_examen(
        raw_items, puntaje_info['puntaje_disponible']
    )
    if not es_valido:
        return Response(
            {'detail': ' '.join(errores), 'errors': errores, 'estimacion': estimacion},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if 'fecha' in data or not partial:
        fecha_raw = str(data.get('fecha') or '').strip()
        try:
            examen.fecha = datetime.date.fromisoformat(fecha_raw[:10])
        except ValueError:
            return Response(
                {'detail': 'La fecha del examen no es válida (use YYYY-MM-DD).'},
                status=status.HTTP_400_BAD_REQUEST,
            )

    if 'modalidad' in data or not partial:
        modalidad = str(data.get('modalidad') or examen.modalidad or 'Por encuentro').strip()
        if modalidad not in dict(ProyectoExamen.MODALIDAD_CHOICES):
            return Response(
                {'detail': f"Modalidad '{modalidad}' no válida."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        examen.modalidad = modalidad

    if 'tipo_examen' in data or not partial:
        tipo_examen = str(
            data.get('tipo_examen') or examen.tipo_examen or 'De corte evaluativo'
        ).strip()
        if tipo_examen not in dict(ProyectoExamen.TIPO_EXAMEN_CHOICES):
            return Response(
                {'detail': f"Tipo de examen '{tipo_examen}' no válido."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        examen.tipo_examen = tipo_examen

    if 'hojas_objetivo_ia' in data:
        hojas_ia, err_hojas = _extraer_hojas_ia_o_error(data.get('hojas_objetivo_ia'))
        if err_hojas:
            return err_hojas
        examen.hojas_objetivo_ia = hojas_ia

    if 'anio_lectivo' in data:
        examen.anio_lectivo = str(data.get('anio_lectivo') or examen.anio_lectivo).strip()[:20]
    if 'trimestre' in data:
        examen.trimestre = str(data.get('trimestre') or examen.trimestre).strip()[:20]
    if 'codigo_grupo' in data:
        examen.codigo_grupo = str(data.get('codigo_grupo') or '').strip()[:100]
    if 'carrera_texto' in data:
        examen.carrera_texto = str(data.get('carrera_texto') or examen.carrera_texto).strip()[:255]
    if 'municipio' in data:
        examen.municipio = str(data.get('municipio') or 'Municipio Jalapa').strip()[:100]

    from decimal import Decimal

    examen.items_json = items_limpios
    examen.puntaje_total = sum(it['puntaje'] for it in items_limpios)
    examen.paginas_estimadas = min(
        Decimal('99.9'), Decimal(f"{float(estimacion['paginas_estimadas']):.1f}")
    )

    try:
        examen.full_clean()
        examen.save()
    except ValidationError as exc:
        return _validation_error_response(exc)

    return Response({
        'detail': f'Proyecto de Examen #{examen.numero_evaluacion} actualizado correctamente.',
        'examen': ProyectoExamenSerializer(examen).data,
        'estimacion': estimacion,
        'puntaje_info': puntaje_info,
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_examen_estimar(request):
    """Estimador en vivo de páginas y validación de apartados/puntaje para Proyectos de Examen."""
    data = request.data
    raw_items = data.get('items', [])
    items_norm = normalizar_items_examen_entrada(raw_items)
    estimacion = estimar_paginas_examen(items_norm)

    puntaje_info = None
    puntaje_req = data.get('puntaje_requerido')
    asignacion_id = data.get('asignacion_id')
    num_eval_raw = data.get('numero_evaluacion')

    if asignacion_id is not None:
        asignacion, err = get_asignacion_or_error(request, asignacion_id)
        if err:
            return err
        try:
            num_eval = int(num_eval_raw)
            if num_eval not in (1, 2, 3):
                raise ValueError()
        except (ValueError, TypeError):
            return Response(
                {'detail': 'numero_evaluacion debe ser 1, 2 o 3.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        puntaje_info = calcular_puntaje_examen_disponible(asignacion, num_eval)
        puntaje_req = puntaje_info['puntaje_disponible']

    validacion = None
    if puntaje_req is not None:
        try:
            puntaje_req_int = int(puntaje_req)
        except (ValueError, TypeError):
            return Response(
                {'detail': 'puntaje_requerido debe ser un número entero.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        es_valido, _, errores, estimacion = validar_items_examen(raw_items, puntaje_req_int)
        validacion = {
            'es_valido': es_valido,
            'puntaje_requerido': puntaje_req_int,
            'errores': errores,
        }

    return Response({
        'items_normalizados': items_norm,
        'estimacion': estimacion,
        'puntaje_info': puntaje_info,
        'validacion': validacion,
    })


# ============================================================================
# G. GENERACIÓN ASISTIDA CON IA
# ============================================================================


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_ia_generar_silabo(request):
    """Genera un borrador JSON de Sílabo asistido por IA para una asignación del docente."""
    data = request.data
    asignacion_id = data.get('asignacion_id') or data.get('plan')
    if not asignacion_id:
        return Response(
            {'error': 'Debe proporcionar asignacion_id.', 'detail': 'Debe proporcionar asignacion_id.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    asignacion, err = get_asignacion_or_error(request, asignacion_id)
    if err:
        return err

    modelo_raw = data.get('modelo') if data.get('modelo') is not None else data.get('modelo_select')
    modelo_resuelto, err_modelo = _resolver_modelo_ia_docente(modelo_raw)
    if err_modelo:
        return err_modelo

    raw_enc = data.get('encuentro')
    if raw_enc in (None, ''):
        encuentro = _siguiente_encuentro_silabo(asignacion)
        if encuentro is None:
            return Response(
                {'error': 'Ya se han completado los 11 sílabos para esta asignación.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
    else:
        try:
            encuentro = int(raw_enc)
        except (ValueError, TypeError):
            return Response(
                {'error': 'El número de encuentro debe ser un número válido.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not (1 <= encuentro <= TOTAL_ENCUENTROS_SILABO):
            return Response(
                {'error': 'El número de encuentro debe estar entre 1 y 11.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

    if Silabo.objects.filter(asignacion_plan=asignacion, encuentros=encuentro).exists():
        return Response(
            {'error': f'Ya existe un sílabo para el encuentro {encuentro}.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    bloqueo_examen = verificar_examen_bloqueando_encuentro(asignacion, encuentro)
    if bloqueo_examen is not None:
        num_eval_bloq, enc_bloq = bloqueo_examen
        return Response(
            {
                'error': (
                    f'Debe completar el Proyecto de Examen #{num_eval_bloq} (Encuentro {enc_bloq}) '
                    f'antes de generar el sílabo del encuentro {encuentro}.'
                )
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        contexto_info = extraer_contexto_asignatura(asignacion.plan_de_estudio)
    except ValueError as exc:
        return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    max_guias = obtener_max_encuentros_guia()
    mapa = construir_mapa_maestro(contexto_info['unidades'])
    enc_plan = mapa['por_encuentro'][encuentro]
    presupuesto = calcular_corte_y_presupuesto(
        asignacion, encuentro, es_guia=False, max_guias=max_guias
    )
    tiempos = calcular_tiempos_y_fechas(
        asignacion,
        encuentro,
        unidad_info=enc_plan['unidad_dict'],
        max_guias=max_guias,
    )
    historial = construir_historial_compacto(asignacion, encuentro)
    contexto_curricular = formatear_contexto_curricular(contexto_info, mapa, encuentro)

    json_filepath = os.path.join(settings.BASE_DIR, 'static', 'data', 'datos.json')
    try:
        with open(json_filepath, 'r', encoding='utf-8') as json_file:
            datos_estructura = json.load(json_file)
        primer_encuentro = datos_estructura.get('primer_encuentro', {})
    except Exception as exc:
        return Response(
            {'error': f'Error al cargar el archivo de estructura JSON: {exc}'},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    sin_guia_este_encuentro = encuentro > max_guias
    nota_cierre = ''
    if encuentro == 11:
        if sin_guia_este_encuentro:
            nota_cierre = (
                f"\nREGLA ESPECIAL DE CIERRE (ENCUENTRO 11 DE 11 — SIN GUÍA DE ESTUDIO INDEPENDIENTE): "
                f"Este es el ÚLTIMO día de clase del trimestre ({tiempos['fecha_encuentro']}). "
                f"NO se deja tarea ni guía de estudio independiente porque las {max_guias} guías cerraron en el Encuentro {max_guias} y hoy se cierra todo el acumulado del III Corte Evaluativo. "
                "Realiza síntesis, integración final y evaluación final presencial dentro del mismo encuentro; en `tipo_tercer_momento` usa `[\"Realimentación del aprendizaje\"]` y NO orientes estudio independiente ni dejes exposiciones o entregas pendientes para después."
            )
        else:
            nota_cierre = (
                f"\nREGLA ESPECIAL DE CIERRE (ENCUENTRO 11): Este es el ÚLTIMO encuentro del trimestre ({tiempos['fecha_encuentro']}). "
                "Realiza síntesis e integración final en el aula y evaluación final dentro del mismo encuentro; NO dejes exposiciones ni defensas pendientes para semanas posteriores."
            )

    reglas_variedad = ''
    if historial['tecnicas_clase_recientes']:
        reglas_variedad = (
            '\nDIVERSIFICACIÓN DIDÁCTICA OBLIGATORIA (evita repetir exactamente las técnicas/instrumentos recientes): '
            + '; '.join(historial['tecnicas_clase_recientes'])
        )

    prompt_completo = f"""
        Instrucciones: Crea el sílabo para el Encuentro {encuentro} de 11 y devuélvelo únicamente como un objeto JSON válido.

        Plan de estudio: {str(asignacion.plan_de_estudio)}
        Asignatura: {asignacion.plan_de_estudio.asignatura.nombre}
        Fecha del encuentro: {tiempos['fecha_encuentro']} ({tiempos['ciclo_nombre']})

        PRESUPUESTO EVALUATIVO Y CARGA HORARIA (OBLIGATORIO):
        - Corte Evaluativo obligatorio (`periodo_tiempo_programado`): "{presupuesto['corte']}"
        - Acumulado previo en {presupuesto['corte']} (sílabos + guías): {presupuesto['usado_corte']}/100 pts (saldo disponible: {presupuesto['saldo_corte']}/100 pts).
        - Puntaje asignado a este sílabo (`puntaje`): {presupuesto['presupuesto_objetivo']} puntos (máximo estricto permitido: {presupuesto['presupuesto_max']} puntos).
        - Duración del encuentro presencial (`tiempo_primer_momento + tiempo_segundo_momento_teorica + tiempo_segundo_momento_practica + tiempo_tercer_momento`): DEBE sumar ~{tiempos['min_clase_objetivo']} minutos (plan total: {tiempos['horas_presenciales_plan']}h en 11 encuentros; desglose sugerido: 1er momento {tiempos['t1_sugerido']} min, 2do momento teoría {tiempos['t2_teorica_sugerido']} min, 2do momento práctica {tiempos['t2_practica_sugerido']} min, 3er momento {tiempos['t3_sugerido']} min).{nota_cierre}

        {contexto_curricular}

        HISTORIAL COMPACTO DE ENCUENTROS ANTERIORES (TEMAS EN CLASE Y TAREAS EN GUÍAS — PROHIBIDO REPETIR):
        {historial['resumen_texto']}{reglas_variedad}

        Utiliza la siguiente estructura de datos y opciones disponibles:

        UNIDADES DISPONIBLES:
        {', '.join(u[0] for u in Silabo.UNIDAD_LIST)}

        EJES TRANSVERSALES DISPONIBLES:
        {', '.join(e[0] for e in Silabo.EJE_TRANSVERSAL_LIST)}

        TIPOS DE PRIMER MOMENTO DIDÁCTICO:
        {', '.join(t[0] for t in Silabo.TIPO_PRIMER_MOMENTO_LIST)}

        TIPOS DE SEGUNDO MOMENTO DIDÁCTICO (TEORÍA):
        {', '.join(t[0] for t in Silabo.TIPO_SEGUNDO_MOMENTO_TEORIA_LIST)}

        TIPOS DE SEGUNDO MOMENTO DIDÁCTICO (PRÁCTICA):
        {', '.join(t[0] for t in Silabo.TIPO_SEGUNDO_MOMENTO_PRACTICA_LIST)}

        TIPOS DE TERCER MOMENTO DIDÁCTICO (máximo 2 opciones en arreglo JSON):
        {', '.join(t[0] for t in Silabo.TIPO_TERCER_MOMENTO_LIST)}

        TÉCNICAS DE EVALUACIÓN DISPONIBLES (máximo 2 opciones exactas en arreglo JSON):
        {', '.join(t[0] for t in Silabo.TECNICA_EVALUACION_LIST)}

        TIPOS DE EVALUACIÓN DISPONIBLES (máximo 2 opciones exactas en arreglo JSON):
        {', '.join(t[0] for t in Silabo.TIPO_EVALUACION_LIST)}

        INSTRUMENTOS DE EVALUACIÓN DISPONIBLES (1 opción exacta):
        {', '.join(t[0] for t in Silabo.INSTRUMENTO_EVALUACION_LIST)}

        AGENTES EVALUADORES DISPONIBLES (máximo 2 opciones exactas en arreglo JSON):
        {', '.join(t[0] for t in Silabo.AGENTE_EVALUADOR_LIST)}

        PERIODOS DE TIEMPO DISPONIBLES (1 opción exacta):
        {', '.join(t[0] for t in Silabo.PERIODO_TIEMPO_LIST)}

        EJEMPLO DE ESTRUCTURA (primer encuentro):
        ```
        {json.dumps(primer_encuentro, indent=2, ensure_ascii=False)}
        ```

        INSTRUCCIONES ESPECÍFICAS:
        1. Respeta estrictamente la ASIGNACIÓN OBLIGATORIA: `"unidad": "{enc_plan['unidad_romano']}"`, `"nombre_de_la_unidad": "{enc_plan['unidad_nombre']}"`.
        2. Desarrolla únicamente la fracción {enc_plan['sesion_en_unidad']}/{enc_plan['sesiones_unidad']} correspondiente del contenido temático de esa unidad, dando continuidad lógica sin repetir contenidos ya impartidos.
        3. En `actividad_aprendizaje` (trabajo práctico presencial en aula), diseña una dinámica presencial DIFERENTE y complementaria a las tareas ya asignadas en las Guías de Estudio Independiente.
        4. Varía las técnicas didácticas (`tipo_segundo_momento_*`, `tecnica_evaluacion`, `instrumento_evaluacion`) y los ejes transversales respecto a encuentros previos cuando sea pedagógicamente pertinente.
        5. Usa exactamente `"codigo": "{asignacion.plan_de_estudio.codigo}"`, `"encuentros": {encuentro}`, `"fecha": "{tiempos['fecha_encuentro']}"`, `"periodo_tiempo_programado": "{presupuesto['corte']}"`, `"puntaje": {presupuesto['presupuesto_objetivo']}` (<= {presupuesto['presupuesto_max']}), y los dos campos enteros `"tiempo_segundo_momento_teorica"` y `"tiempo_segundo_momento_practica"`.
        6. En campos de selección múltiple (`tipo_tercer_momento`, `eje_transversal`, `tecnica_evaluacion`, `tipo_evaluacion`, `agente_evaluador`) devuelve un arreglo JSON con 1 o máximo 2 valores EXACTOS de las listas anteriores.
        7. Devuelve únicamente un objeto JSON válido con la misma estructura que el ejemplo proporcionado.
    """

    try:
        config_ia = ai_generators.get_default_config(modelo_resuelto)
        raw_data = ai_generators.generar_respuesta_ai(
            prompt_completo,
            modelo_resuelto,
            tipo_respuesta='silabo',
            **config_ia,
        )
        silabo_data = normalizar_respuesta_silabo(
            raw_data,
            plan_codigo=asignacion.plan_de_estudio.codigo,
            encuentro=encuentro,
            unidad_default=enc_plan['unidad_romano'],
            nombre_unidad_default=enc_plan['unidad_nombre'],
            unidad_forzada=enc_plan['unidad_romano'],
            corte_forzado=presupuesto['corte'],
            puntaje_objetivo=presupuesto['presupuesto_objetivo'],
            puntaje_max=presupuesto['presupuesto_max'],
            forzar_exacto=presupuesto['es_ultimo_en_corte'],
            sin_guia_encuentro=sin_guia_este_encuentro,
            minutos_clase_objetivo=tiempos['min_clase_objetivo'],
            fecha_objetivo=tiempos['fecha_encuentro'],
        )
    except Exception as exc:
        logger.exception('Error en api_ia_generar_silabo')
        return Response(
            {'error': f'Error inesperado: {exc}'},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    return Response({
        'silabo_data': silabo_data,
        'encuentro': encuentro,
        'presupuesto': presupuesto,
        'tiempos': tiempos,
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_ia_generar_guia(request):
    """Genera un borrador JSON de Guía de Estudio Independiente asistido por IA."""
    data = request.data
    silabo_id = data.get('silabo_id')
    asignacion_id = data.get('asignacion_id')

    if not silabo_id and not asignacion_id:
        return Response(
            {'error': 'Debe proporcionar silabo_id o asignacion_id.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    modelo_resuelto, err_modelo = _resolver_modelo_ia_docente(data.get('modelo'))
    if err_modelo:
        return err_modelo

    try:
        numero_actividades = int(data.get('numero_actividades', 4))
    except (ValueError, TypeError):
        return Response(
            {'error': 'El número de actividades debe ser un número válido.'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not (1 <= numero_actividades <= 4):
        return Response(
            {'error': 'El número de actividades debe estar entre 1 y 4.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    max_guias = obtener_max_encuentros_guia()

    silabo = None
    asignacion = None
    if silabo_id not in (None, '', 'null'):
        silabo, err_s = get_silabo_or_error(request, silabo_id)
        if err_s:
            return err_s
        asignacion = silabo.asignacion_plan
        if asignacion_id not in (None, '', 'null') and str(asignacion.id) != str(asignacion_id):
            return Response(
                {'error': 'El sílabo indicado no pertenece a la asignación especificada.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        encuentro = silabo.encuentros
    else:
        asignacion, err_a = get_asignacion_or_error(request, asignacion_id)
        if err_a:
            return err_a
        raw_enc = data.get('encuentro')
        if raw_enc not in (None, ''):
            try:
                encuentro = int(raw_enc)
            except (ValueError, TypeError):
                return Response(
                    {'error': 'El número de encuentro debe ser un número válido.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if not (1 <= encuentro <= max_guias):
                return Response(
                    {'error': f'El número de encuentro para la guía debe estar entre 1 y {max_guias}.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            silabo = Silabo.objects.filter(
                asignacion_plan=asignacion, encuentros=encuentro
            ).first()
        if not silabo:
            silabo = views._obtener_silabo_pendiente_guia(asignacion, max_guias=max_guias)
            if silabo:
                encuentro = silabo.encuentros
            else:
                return Response(
                    {'error': 'No hay sílabo disponible sin guía. Cree primero el sílabo correspondiente.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

    if silabo.encuentros > max_guias or encuentro > max_guias:
        enc_rechazado = max(silabo.encuentros or 0, encuentro or 0)
        return Response(
            {
                'error': (
                    f'El encuentro {enc_rechazado} no requiere guía de estudio independiente '
                    f'(máximo permitido: {max_guias} guías).'
                )
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    if Guia.objects.filter(silabo=silabo).exists():
        return Response(
            {'error': f'Ya existe una guía para este sílabo (Encuentro {silabo.encuentros}).'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    contexto_curricular = None
    enc_plan = None
    try:
        contexto_info = extraer_contexto_asignatura(asignacion.plan_de_estudio)
        mapa = construir_mapa_maestro(contexto_info['unidades'])
        enc_plan = mapa['por_encuentro'].get(encuentro)
        if enc_plan:
            contexto_curricular = formatear_contexto_curricular(contexto_info, mapa, encuentro)
    except ValueError:
        enc_plan = None

    if not enc_plan:
        enc_plan = {
            'encuentro': encuentro,
            'unidad_romano': silabo.unidad,
            'unidad_nombre': silabo.nombre_de_la_unidad,
            'sesion_en_unidad': 1,
            'sesiones_unidad': 1,
            'corte': obtener_corte_para_encuentro(encuentro),
            'unidad_dict': {'horas_teoricas': 0, 'horas_practicas': 0, 'horas_independientes': 0},
        }
        contexto_curricular = (
            f'Unidad del Sílabo: {silabo.unidad} — {silabo.nombre_de_la_unidad}\n'
            f'Contenido Temático: {silabo.contenido_tematico}'
        )

    presupuesto = calcular_corte_y_presupuesto(
        asignacion, encuentro, es_guia=True, max_guias=max_guias
    )
    tiempos = calcular_tiempos_y_fechas(
        asignacion,
        encuentro,
        unidad_info=enc_plan['unidad_dict'],
        silabo=silabo,
        numero_actividades=numero_actividades,
        max_guias=max_guias,
    )
    historial = construir_historial_compacto(asignacion, encuentro)

    json_filepath = os.path.join(settings.BASE_DIR, 'static', 'data', 'guia_ejemplo.json')
    try:
        with open(json_filepath, 'r', encoding='utf-8') as json_file:
            datos_estructura = json.load(json_file)
        ejemplo_guia = datos_estructura.get('ejemplo_guia', {})
    except Exception as exc:
        return Response(
            {'error': f'Error al cargar el archivo guía de ejemplo: {exc}'},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    info_silabo_actual = f"""
        SÍLABO PRESENCIAL DE ESTE ENCUENTRO ({silabo.encuentros}) — COMPLEMENTAR SIN REPETIR EN CASA:
        - Código: {silabo.codigo} | Fecha: {silabo.fecha}
        - Unidad y Tema en clase: {silabo.unidad} ({silabo.nombre_de_la_unidad}) — {silabo.contenido_tematico}
        - Objetivos en clase: C={silabo.objetivo_conceptual} | P={silabo.objetivo_procedimental} | A={silabo.objetivo_actitudinal}
        - Desarrollo en aula (no duplicar): Teoría ({silabo.tipo_segundo_momento_claseteoria}): {silabo.clase_teorica} | Práctica ({silabo.tipo_segundo_momento_practica}): {silabo.clase_practica}
        - Actividad realizada en aula (diferenciar): {silabo.actividad_aprendizaje} | Eval clase: {silabo.tecnica_evaluacion} / {silabo.instrumento_evaluacion} ({silabo.puntaje} pts)
    """

    nota_cierre = ''
    if encuentro == 11:
        nota_cierre = (
            f"\nREGLA DE CIERRE DEL CURSO (ENCUENTRO 11 — {tiempos['fecha_encuentro']}): "
            f"TODAS las tareas (fecha_entrega_1..{numero_actividades}) DEBEN entregarse entre {tiempos['fecha_entrega_min']} y {tiempos['fecha_entrega_max']}. "
            "PROHIBIDO programar fechas de entrega, exposiciones o defensas posteriores al cierre del curso."
        )
    elif encuentro == max_guias and max_guias < TOTAL_ENCUENTROS_SILABO:
        nota_cierre = (
            f"\nREGLA DE CIERRE DE ESTUDIO INDEPENDIENTE (GUÍA {encuentro} DE {max_guias}): "
            f"Esta es la ÚLTIMA guía de estudio independiente del trimestre (el Encuentro {TOTAL_ENCUENTROS_SILABO} es el cierre presencial y NO lleva guía ni tarea). "
            f"TODAS las tareas (fecha_entrega_1..{numero_actividades}) DEBEN entregarse entre {tiempos['fecha_entrega_min']} y {tiempos['fecha_entrega_max']}, antes del último día de clases."
        )

    reglas_variedad = ''
    if historial['tecnicas_guia_recientes']:
        reglas_variedad = (
            '\nVARIEDAD EVALUATIVA OBLIGATORIA (no repitas la misma técnica/instrumento en todas las tareas): '
            + '; '.join(historial['tecnicas_guia_recientes'])
        )

    prompt_completo = f"""
        Instrucciones: Crea una guía de estudio independiente para el Encuentro {encuentro} de {max_guias} (sobre {TOTAL_ENCUENTROS_SILABO} encuentros presenciales) y devuélvela únicamente como un objeto JSON válido.

        Plan de estudio: {str(asignacion.plan_de_estudio)}
        Asignatura: {asignacion.plan_de_estudio.asignatura.nombre}
        Fecha del encuentro y guía (`fecha`): {tiempos['fecha_encuentro']} ({tiempos['ciclo_nombre']})

        PRESUPUESTO EVALUATIVO Y CARGA HORARIA (OBLIGATORIO):
        - Corte Evaluativo obligatorio (`periodo_tiempo_programado_1..{numero_actividades}`): "{presupuesto['corte']}"
        - Acumulado previo en {presupuesto['corte']} (sílabos + guías): {presupuesto['usado_corte']}/100 pts (saldo disponible: {presupuesto['saldo_corte']}/100 pts).
        - PRESUPUESTO TOTAL DE ESTA GUÍA (`puntaje_1 + ... + puntaje_{numero_actividades}`): DEBE sumar {presupuesto['presupuesto_objetivo']} puntos (máximo estricto permitido: {presupuesto['presupuesto_max']} puntos). NO asignes 100 puntos a la guía completa.
        - CARGA HORARIA INDEPENDIENTE (`tiempo_minutos_1 + ... + tiempo_minutos_{numero_actividades}`): DEBE sumar ~{tiempos['min_indep_objetivo']} minutos en total (~{tiempos['min_por_tarea_aprox']} min por tarea; plan total: {tiempos['horas_independientes_plan']}h distribuidas en {max_guias} guías de estudio independiente).
        - VENTANA DE ENTREGA (`fecha_entrega_1..{numero_actividades}`): entre {tiempos['fecha_entrega_min']} y {tiempos['fecha_entrega_max']}.{nota_cierre}

        {contexto_curricular}

        {info_silabo_actual}

        HISTORIAL COMPACTO DE ENCUENTROS Y GUÍAS PREVIAS (TODAS LAS TAREAS — PROHIBIDO REPETIR):
        {historial['resumen_texto']}{reglas_variedad}

        TIPOS DE OBJETIVO DISPONIBLES:
        {', '.join(t[0] for t in Guia.TIPO_OBJETIVO_LIST)}

        TÉCNICAS DE EVALUACIÓN DISPONIBLES:
        {', '.join(t[0] for t in Silabo.TECNICA_EVALUACION_LIST)}

        TIPOS DE EVALUACIÓN DISPONIBLES:
        {', '.join(t[0] for t in Silabo.TIPO_EVALUACION_LIST)}

        INSTRUMENTOS DE EVALUACIÓN DISPONIBLES:
        {', '.join(t[0] for t in Silabo.INSTRUMENTO_EVALUACION_LIST)}

        AGENTES EVALUADORES DISPONIBLES:
        {', '.join(t[0] for t in Silabo.AGENTE_EVALUADOR_LIST)}

        PERIODOS DE TIEMPO DISPONIBLES:
        {', '.join(t[0] for t in Silabo.PERIODO_TIEMPO_LIST)}

        EJEMPLO DE ESTRUCTURA DE GUÍA:
        ```
        {json.dumps(ejemplo_guia, indent=2, ensure_ascii=False, cls=ai_generators.DateTimeEncoder)}
        ```

        INSTRUCCIONES ESPECÍFICAS:
        1. Genera EXACTAMENTE {numero_actividades} tareas de estudio independiente (del 1 al {numero_actividades}) en la unidad `"unidad": "{enc_plan['unidad_romano']}"`, `"nombre_de_la_unidad": "{enc_plan['unidad_nombre']}"`.
        2. Las tareas deben profundizar o aplicar desde casa/laboratorio la sesión {enc_plan['sesion_en_unidad']}/{enc_plan['sesiones_unidad']} de esta unidad, siendo DIFERENTES a la dinámica presencial del sílabo y a las tareas de guías previas.
        3. Asigna `"numero_encuentro": {encuentro}`, `"fecha": "{tiempos['fecha_encuentro']}"`, `"periodo_tiempo_programado_N": "{presupuesto['corte']}"`, fechas de entrega dentro de [{tiempos['fecha_entrega_min']} .. {tiempos['fecha_entrega_max']}], tiempos que sumen ~{tiempos['min_indep_objetivo']} minutos y puntajes que sumen {presupuesto['presupuesto_objetivo']} puntos (<= {presupuesto['presupuesto_max']}).
        4. Utiliza tipos de objetivo (`Conceptual`, `Procedimental`, `Actitudinal`), técnicas e instrumentos variados entre las {numero_actividades} tareas.
        5. Sigue exactamente la misma estructura JSON que el ejemplo proporcionado, incluyendo solo bloques/campos hasta `tarea_{numero_actividades}`.
    """

    try:
        config_ia = ai_generators.get_default_config(modelo_resuelto)
        raw_data = ai_generators.generar_respuesta_ai(
            prompt_completo,
            modelo_resuelto,
            tipo_respuesta='guia',
            **config_ia,
        )
        guia_data = normalizar_respuesta_guia(
            raw_data,
            numero_actividades=numero_actividades,
            encuentro=encuentro,
            unidad_default=enc_plan['unidad_romano'],
            nombre_unidad_default=enc_plan['unidad_nombre'],
            unidad_forzada=enc_plan['unidad_romano'],
            fecha_objetivo=tiempos['fecha_encuentro'],
            corte_default=presupuesto['corte'],
            forzar_corte=True,
            presupuesto_objetivo=presupuesto['presupuesto_objetivo'],
            presupuesto_max=presupuesto['presupuesto_max'],
            forzar_exacto=presupuesto['es_ultimo_en_corte'],
            minutos_totales_objetivo=tiempos['min_indep_objetivo'],
            fecha_entrega_min=tiempos['fecha_entrega_min'],
            fecha_entrega_max=tiempos['fecha_entrega_max'],
            max_encuentros=max_guias,
        )
    except Exception as exc:
        logger.exception('Error en api_ia_generar_guia')
        return Response(
            {'error': f'Error inesperado: {exc}'},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    return Response({
        'guia_data': guia_data,
        'silabo_id': silabo.id,
        'encuentro': encuentro,
        'presupuesto': presupuesto,
        'tiempos': tiempos,
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_ia_generar_examen(request):
    """Genera el contenido de un Proyecto de Examen (4 a 8 hojas) asistido por IA."""
    data = request.data
    asignacion_id = data.get('asignacion_id')
    if not asignacion_id:
        return Response(
            {'error': 'Debe proporcionar asignacion_id.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    asignacion, err = get_asignacion_or_error(request, asignacion_id)
    if err:
        return err

    modelo_raw = data.get('modelo') if data.get('modelo') is not None else data.get('modelo_select')
    modelo_resuelto, err_modelo = _resolver_modelo_ia_docente(modelo_raw)
    if err_modelo:
        return err_modelo

    try:
        num_eval = int(data.get('numero_evaluacion'))
        if num_eval not in (1, 2, 3):
            raise ValueError()
    except (ValueError, TypeError):
        return Response(
            {'error': 'Número de evaluación inválido (1, 2 o 3).'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        numero_hojas = int(data.get('numero_hojas', MIN_HOJAS_IA))
    except (ValueError, TypeError):
        return Response(
            {'error': f'La cantidad de hojas debe estar entre {MIN_HOJAS_IA} y {MAX_HOJAS_IA}.'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not (MIN_HOJAS_IA <= numero_hojas <= MAX_HOJAS_IA):
        return Response(
            {'error': f'La IA solo genera proyectos de examen entre {MIN_HOJAS_IA} y {MAX_HOJAS_IA} hojas.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    enc_hito = ENCUENTRO_POR_EVALUACION[num_eval]
    silabos_count = max(asignacion.silabos_creados or 0, asignacion.silabo_set.count())
    if silabos_count < enc_hito and not ProyectoExamen.objects.filter(
        asignacion_plan=asignacion, numero_evaluacion=num_eval
    ).exists():
        return Response(
            {'error': f'Debe completar primero el sílabo del encuentro {enc_hito} para generar este examen.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    puntaje_info = calcular_puntaje_examen_disponible(asignacion, num_eval)
    puntaje_objetivo = puntaje_info['puntaje_disponible']
    if puntaje_info['bloqueado_por_puntaje']:
        return Response(
            {
                'error': (
                    f"No hay puntos disponibles en {puntaje_info['corte']} "
                    f"(acumulado actual: {puntaje_info['acumulado_total']}/100 pts)."
                )
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    contexto_corte = exam_views._construir_contexto_corte_para_ia(asignacion, num_eval)
    defaults = exam_views._datos_defecto_encabezado(asignacion, num_eval)

    apartados_objetivo = min(10, max(5, numero_hojas + 1))
    lineas_meta = int(25 + (numero_hojas - 1) * 38)
    palabras_minimas = int(numero_hojas * 340)

    prompt_completo = f"""
Instrucciones: Eres un catedrático universitario especialista en evaluación educativa de la Universidad Martín Lutero (UML).
Debes diseñar el **PROYECTO DE EXAMEN** completo y riguroso para la Evaluación #{num_eval} ({contexto_corte['corte']}, Encuentro {enc_hito}) y devolverlo ÚNICAMENTE como un objeto JSON válido.

DATOS DE LA ASIGNATURA:
- Asignatura: {asignacion.plan_de_estudio.asignatura.nombre} ({asignacion.plan_de_estudio.codigo})
- Carrera: {asignacion.plan_de_estudio.carrera.nombre}
- Año/Trimestre del plan: {asignacion.plan_de_estudio.año} / {asignacion.plan_de_estudio.trimestre}
- Trimestre lectivo: {asignacion.trimestre_lectivo_display}
- Evaluación: #{num_eval} — {contexto_corte['corte']} (Encuentro {enc_hito})
- Fecha sugerida: {defaults['fecha'].isoformat()}

REGLAS OBLIGATORIAS DE PUNTAJE Y EXTENSIÓN ({numero_hojas} HOJAS):
1. PUNTAJE TOTAL EXACTO: La suma de `"puntaje"` de todos los apartados DEBE ser EXACTAMENTE **{puntaje_objetivo} puntos** (acumulado previo en sílabos+guías: {puntaje_info['acumulado_total']}/100 pts).
2. EXTENSIÓN OBLIGATORIA DE **{numero_hojas} HOJAS** EN FORMATO HORIZONTAL:
   - Diseña exactamente **{apartados_objetivo} apartados variados** (I, II, III, IV, ...), alcanzando al menos **{palabras_minimas} palabras reales** (~{lineas_meta} líneas de tabla) entre objetivos, ejercicios propuestos detallados y posibles respuestas completas.
   - NO redactes exámenes cortos ni superficiales. Cada apartado debe contener múltiples sub-ítems numerados (1, 2, 3, 4...), escenarios aplicados, casos prácticos contextualizados, problemas paso a paso, análisis crítico, cuadros comparativos, selección múltiple con justificación, verdadero/falso justificado o desarrollo argumentativo profundo.
   - En `"posibles_respuestas"` incluye la clave de respuesta completa, desarrollada y verificable (criterios detallados, cálculos paso a paso, respuestas exactas para cada sub-ítem; evita poner únicamente "Criterios propios" sin explicar los elementos mínimos que debe demostrar el estudiante).
3. COHERENCIA CURRICULAR ESTRICTA: Evalúa ÚNICAMENTE los contenidos y objetivos cubiertos en los encuentros {contexto_corte['encuentros_corte']} del {contexto_corte['corte']}.

PROGRAMA DE ASIGNATURA (UNIDADES DEL CORTE):
{contexto_corte['resumen_programa']}

SÍLABOS Y GUÍAS IMPARTIDOS EN EL {contexto_corte['corte'].upper()}:
{contexto_corte['resumen_silabos']}

FORMATO JSON EXACTO REQUERIDO:
{{
  "fecha": "{defaults['fecha'].isoformat()}",
  "anio_lectivo": "{defaults['anio_lectivo']}",
  "trimestre": "{defaults['trimestre']}",
  "items": [
    {{
      "numero": "I",
      "objetivo": "Objetivo de evaluación específico y medible alineado al corte.",
      "ejercicios": "I. [Tipo de ejercicio]\\nInstrucciones claras para el estudiante...\\n1. Sub-ejercicio detallado...\\n2. Sub-ejercicio detallado...",
      "posibles_respuestas": "I. Solución modelo y criterios de calificación:\\n1. Respuesta completa esperada...\\n2. Respuesta completa esperada...",
      "puntaje": 10,
      "detalle_puntaje": "2 c/u = 10 pts"
    }}
  ]
}}

Devuelve únicamente el JSON válido sin texto adicional fuera del JSON.
"""

    try:
        config_ia = ai_generators.get_default_config(modelo_resuelto)
        if 'max_output_tokens' in config_ia:
            config_ia['max_output_tokens'] = max(14000, config_ia['max_output_tokens'])
        if 'max_tokens' in config_ia:
            config_ia['max_tokens'] = max(12000, config_ia['max_tokens'])

        raw_data = ai_generators.generar_respuesta_ai(
            prompt_completo,
            modelo_resuelto,
            tipo_respuesta='examen',
            **config_ia,
        )
        datos_norm = normalizar_respuesta_examen(
            raw_data,
            puntaje_objetivo=puntaje_objetivo,
            numero_hojas=numero_hojas,
            fecha_default=defaults['fecha'].isoformat(),
            anio_lectivo_default=defaults['anio_lectivo'],
            trimestre_default=defaults['trimestre'],
        )
    except Exception as exc:
        logger.exception('Error en api_ia_generar_examen')
        return Response(
            {'error': f'Error al generar el proyecto de examen: {exc}'},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    return Response({
        'examen_data': datos_norm,
        'estimacion': datos_norm['estimacion'],
        'puntaje_info': puntaje_info,
    })


# ============================================================================
# H. DESCARGAS OFICIALES DE DOCUMENTOS
# ============================================================================


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_descargar_excel(request, asignacion_id):
    """Genera y descarga el archivo Excel oficial (.xlsx) de la asignación del docente."""
    asignacion, err = get_asignacion_or_error(request, asignacion_id)
    if err:
        return err

    silabos = list(
        Silabo.objects.filter(asignacion_plan=asignacion)
        .select_related('guia')
        .order_by('encuentros')
    )
    if not silabos:
        return Response(
            {'detail': 'Esta asignación aún no tiene sílabos para exportar a Excel.'},
            status=status.HTTP_404_NOT_FOUND,
        )

    wb = get_excel_template('plantilla_original.xlsx')
    ws = wb.worksheets[1]
    _poblar_hoja_excel_asignacion(
        ws,
        asignacion.plan_de_estudio,
        asignacion.usuario,
        silabos,
        max_silabos=TOTAL_ENCUENTROS_SILABO,
    )

    asig_limpia = views._limpiar_segmento_archivo(asignacion.plan_de_estudio.asignatura.nombre)
    user_limpio = views._limpiar_segmento_archivo(asignacion.usuario.username)
    filename = f'silabo_{user_limpio}_{asig_limpia}.xlsx'

    response = HttpResponse(
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    wb.save(response)
    return response


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_descargar_secuencia_didactica(request, asignacion_id):
    """Genera y descarga la Secuencia Didáctica oficial (.docx) de una asignación del docente."""
    asignacion, err = get_asignacion_or_error(request, asignacion_id)
    if err:
        return err

    silabos = (
        Silabo.objects.filter(asignacion_plan=asignacion)
        .select_related(
            'asignacion_plan',
            'asignacion_plan__usuario',
            'asignacion_plan__plan_de_estudio',
            'asignacion_plan__plan_de_estudio__asignatura',
            'asignacion_plan__plan_de_estudio__carrera',
            'guia',
        )
        .prefetch_related('guias')
        .order_by('encuentros')
    )
    if not silabos.exists():
        return Response(
            {'detail': 'Esta asignación aún no tiene sílabos para generar la secuencia didáctica.'},
            status=status.HTTP_404_NOT_FOUND,
        )

    silabos_agrupados = views._agrupar_silabos(silabos, por_asignacion=True)
    nombre_usuario = asignacion.usuario.get_full_name() or asignacion.usuario.username
    anio_actual = datetime.datetime.now().year
    output = generar_documento_secuencia_didactica(
        silabos_agrupados, nombre_usuario, anio_actual
    )

    plan_ref = asignacion.plan_de_estudio
    codigo_limpio = views._limpiar_segmento_archivo(plan_ref.codigo)
    asig_limpia = views._limpiar_segmento_archivo(plan_ref.asignatura.nombre)
    partes = ['secuencia_didactica']
    if codigo_limpio:
        partes.append(codigo_limpio)
    if asig_limpia:
        partes.append(asig_limpia)
    filename = f"{'_'.join(partes)}.docx"

    response = HttpResponse(
        output.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_descargar_proyecto_examen(request, examen_id):
    """Genera y descarga el Proyecto de Examen completo (.docx horizontal) del docente."""
    examen, err = get_examen_or_error(request, examen_id)
    if err:
        return err

    output = generar_documento_proyecto_examen(examen)
    asig_limpia = views._limpiar_segmento_archivo(
        examen.asignacion_plan.plan_de_estudio.asignatura.nombre
    )
    filename = f'Proyecto_Examen_Eval{examen.numero_evaluacion}_{asig_limpia}.docx'

    response = HttpResponse(
        output.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_descargar_examen_estudiante(request, examen_id):
    """Genera y descarga la versión aplicable al estudiante (.docx vertical) del examen."""
    examen, err = get_examen_or_error(request, examen_id)
    if err:
        return err

    output = generar_documento_examen_estudiante(examen)
    asig_limpia = views._limpiar_segmento_archivo(
        examen.asignacion_plan.plan_de_estudio.asignatura.nombre
    )
    filename = f'Examen_Estudiante_Eval{examen.numero_evaluacion}_{asig_limpia}.docx'

    response = HttpResponse(
        output.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_descargar_plan_tematico(request, asignacion_id):
    """Descarga el archivo de Plan Temático adjunto al Plan_de_estudio si está habilitado."""
    asignacion, err = get_asignacion_or_error(request, asignacion_id)
    if err:
        return err

    config = ConfiguracionSistema.get_solo()
    if not config.permitir_descarga_plan_tematico:
        return Response(
            {'detail': 'La descarga de planes temáticos está deshabilitada por administración.'},
            status=status.HTTP_403_FORBIDDEN,
        )

    return _servir_archivo_plan(
        asignacion.plan_de_estudio.plan_tematico,
        'Esta asignatura no tiene un archivo de plan temático cargado.',
    )


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_descargar_documento_adjunto(request, asignacion_id):
    """Descarga el documento adjunto del Plan_de_estudio de la asignación del docente."""
    asignacion, err = get_asignacion_or_error(request, asignacion_id)
    if err:
        return err

    return _servir_archivo_plan(
        asignacion.plan_de_estudio.documento_adjunto,
        'Esta asignatura no tiene un documento adjunto cargado.',
    )


# ============================================================================
# I. RANKING DE CUMPLIMIENTO DOCENTE (SOLO LECTURA)
# ============================================================================


def _serializar_docente_ranking_entry(entry):
    return {k: v for k, v in entry.items() if k != 'docente'}


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_ranking_docentes(request):
    """Tablero de ranking y seguimiento de cumplimiento docente en formato JSON."""
    config = ConfiguracionSistema.get_solo()
    es_admin = request.user.is_staff or request.user.is_superuser
    if not config.mostrar_ranking_docentes and not es_admin:
        return Response(
            {
                'detail': 'La sección de Ranking Docente está habilitada únicamente para administradores en este momento.'
            },
            status=status.HTTP_403_FORBIDDEN,
        )

    alcance_param = (request.GET.get('alcance') or '').strip()
    alcance_explicito = alcance_param in ('actual', 'todas')
    alcance = alcance_param if alcance_explicito else 'actual'
    orden = (request.GET.get('orden') or 'mayor').strip()

    carrera_raw = (request.GET.get('carrera') or '').strip()
    carrera_id = int(carrera_raw) if carrera_raw.isdigit() else None

    trimestre_raw = (request.GET.get('trimestre') or '').strip()
    valid_trimestres = {code for code, _ in TRIMESTRES_ROMANOS}
    trimestre = trimestre_raw if trimestre_raw in valid_trimestres else None

    trimestre_lectivo_raw = (request.GET.get('trimestre_lectivo') or '').strip()
    trimestre_lectivo = (
        trimestre_lectivo_raw if parsear_trimestre_lectivo(trimestre_lectivo_raw) else None
    )

    estado = (request.GET.get('estado') or 'todos').strip()
    if estado not in {'todos', 'cumplido', 'en_progreso', 'pendientes', 'sin_avance'}:
        estado = 'todos'

    query = (request.GET.get('q') or '').strip()

    ranking_data = construir_ranking_docentes(
        alcance=alcance,
        orden=orden,
        carrera_id=carrera_id,
        trimestre=trimestre,
        trimestre_lectivo=trimestre_lectivo,
        estado=estado,
        query=query,
        alcance_explicito=alcance_explicito,
    )

    docentes_clean = [_serializar_docente_ranking_entry(d) for d in ranking_data['docentes']]
    cuadro_honor_clean = [
        _serializar_docente_ranking_entry(d) for d in ranking_data['cuadro_honor']
    ]
    prioridad_clean = [
        _serializar_docente_ranking_entry(d) for d in ranking_data['prioridad_seguimiento']
    ]
    mi_posicion = next(
        (d for d in docentes_clean if d['docente_id'] == request.user.id), None
    )

    return Response({
        'alcance': ranking_data['alcance'],
        'auto_fallback_todas': ranking_data['auto_fallback_todas'],
        'orden': ranking_data['orden'],
        'ciclo_nombre': ranking_data['ciclo_nombre'],
        'ciclo_codigo_actual': ranking_data['ciclo_codigo_actual'],
        'ciclo_filtrado_nombre': ranking_data['ciclo_filtrado_nombre'],
        'ciclos_futuros': ranking_data['ciclos_futuros'],
        'inicio_ciclo': ranking_data['inicio_ciclo'].isoformat(),
        'fin_ciclo': ranking_data['fin_ciclo'].isoformat(),
        'total_asignaciones_ciclo': ranking_data['total_asignaciones_ciclo'],
        'total_asignaciones_historico': ranking_data['total_asignaciones_historico'],
        'resumen': ranking_data['resumen'],
        'mi_posicion': mi_posicion,
        'docentes': docentes_clean,
        'cuadro_honor': cuadro_honor_clean,
        'prioridad_seguimiento': prioridad_clean,
        'esperado_silabos': ranking_data['esperado_silabos'],
        'esperado_guias': ranking_data['esperado_guias'],
        'esperado_examenes': ranking_data['esperado_examenes'],
        'esperado_entregables_asignacion': ranking_data['esperado_entregables_asignacion'],
        'carreras_disponibles': [
            {'id': c.id, 'nombre': c.nombre} for c in ranking_data['carreras_disponibles']
        ],
        'trimestres_disponibles': _choices_to_list(ranking_data['trimestres_disponibles']),
        'trimestres_lectivos_disponibles': _choices_to_list(
            ranking_data['trimestres_lectivos_disponibles']
        ),
    })

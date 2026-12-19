import datetime
from io import BytesIO
import tempfile
import time
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.contrib.auth.models import User
from docx import Document
from openpyxl import load_workbook
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from plan_de_estudio.models import (
    AsignacionPlanEstudio,
    Asignatura,
    Carrera,
    ConfiguracionSistema,
    CredencialesGoogle,
    Guia,
    ModeloIAConfig,
    Plan_de_estudio,
    ProgramaAsignatura2026,
    ProyectoExamen,
    Silabo,
)
from plan_de_estudio.trimestre_utils import obtener_trimestre_lectivo_de_fecha


def _build_silabo_payload(encuentros=1, puntaje=10, sin_evaluacion=None, **overrides):
    data = {
        'encuentros': encuentros,
        'fecha': '2026-06-06',
        'unidad': 'Unidad I',
        'nombre_de_la_unidad': 'Fundamentos de Programación',
        'contenido_tematico': 'Variables, tipos de datos y operadores.',
        'objetivo_conceptual': 'Identificar tipos de datos básicos.',
        'objetivo_procedimental': 'Aplicar operadores en expresiones.',
        'objetivo_actitudinal': 'Valorar la claridad en el código.',
        'tipo_primer_momento': 'Evaluación diagnóstica',
        'detalle_primer_momento': 'Preguntas exploratorias iniciales.',
        'tiempo_primer_momento': 15,
        'recursos_primer_momento': 'Pizarra y proyector.',
        'tipo_segundo_momento_claseteoria': 'Conferencia',
        'clase_teorica': 'Exposición sobre tipos primitivos y memoria.',
        'tipo_segundo_momento_practica': 'Taller',
        'clase_practica': 'Resolución guiada de ejercicios en computadora.',
        'tiempo_segundo_momento_teorica': 50,
        'tiempo_segundo_momento_practica': 50,
        'recursos_segundo_momento': 'Computadoras y guía de ejercicios.',
        'tipo_tercer_momento': ['Orientación del estudio independiente'],
        'detalle_tercer_momento': 'Explicación de la guía de trabajo autónomo.',
        'tiempo_tercer_momento': 15,
        'recursos_tercer_momento': 'Aula virtual.',
        'eje_transversal': ['Tecnología de la información y comunicación'],
        'detalle_eje_transversal': 'Uso ético y eficiente de herramientas digitales.',
        'actividad_aprendizaje': 'Quiz diagnóstico en aula.',
        'tecnica_evaluacion': ['Preguntas'],
        'tipo_evaluacion': ['Formativa'],
        'periodo_tiempo_programado': 'I Corte Evaluativo',
        'tiempo_minutos': 20,
        'agente_evaluador': ['Heteroevaluación'],
        'instrumento_evaluacion': 'Listas de cotejo',
        'criterios_evaluacion': 'Exactitud y participación.',
        'puntaje': puntaje,
    }
    if sin_evaluacion is not None:
        data['sin_evaluacion_dinamica'] = sin_evaluacion
    data.update(overrides)
    return data


def _build_guia_flat_payload(puntaje_1=10, **overrides):
    data = {
        'fecha': '2026-06-06',
        'unidad': 'Unidad I',
        'nombre_de_la_unidad': 'Fundamentos de Programación',
        'tipo_objetivo_1': 'Procedimental',
        'objetivo_aprendizaje_1': 'Implementar algoritmos secuenciales.',
        'contenido_tematico_1': 'Estructuras secuenciales en Python.',
        'actividad_aprendizaje_1': 'Resolver 5 ejercicios prácticos en casa.',
        'tecnica_evaluacion_1': 'Trabajo en grupo',
        'tipo_evaluacion_1': 'Formativa',
        'instrumento_evaluacion_1': 'Rúbrica',
        'criterios_evaluacion_1': 'Código funcional y comentado.',
        'agente_evaluador_1': ['Heteroevaluación'],
        'tiempo_minutos_1': 90,
        'recursos_didacticos_1': 'Guía PDF y compilador.',
        'periodo_tiempo_programado_1': 'I Corte Evaluativo',
        'puntaje_1': puntaje_1,
        'fecha_entrega_1': '2026-06-12',
    }
    data.update(overrides)
    return data


def _build_examen_items_largos(puntaje_total=50):
    texto_largo = (
        '1. Analice detalladamente el caso de estudio planteado para la organización regional, '
        'identificando las variables operativas, riesgos de arquitectura, requerimientos funcionales '
        'y restricciones presupuestarias documentadas en el escenario propuesto. ' * 6
    )
    resp_larga = (
        '1. Solución modelo esperada: el estudiante debe desglosar cada componente arquitectónico, '
        'justificar el criterio de selección tecnológica, calcular el impacto cuantitativo y '
        'presentar la matriz de mitigación de riesgos paso a paso conforme a los criterios del corte. ' * 6
    )
    p1 = puntaje_total // 2
    p2 = puntaje_total - p1
    return [
        {
            'numero': 'I',
            'objetivo': 'Evaluar la capacidad de análisis estructural del corte evaluativo.',
            'ejercicios': f'I. Análisis de caso aplicado.\n{texto_largo}',
            'posibles_respuestas': f'I. Criterios y solución completa:\n{resp_larga}',
            'puntaje': p1,
            'detalle_puntaje': f'{p1} pts',
        },
        {
            'numero': 'II',
            'objetivo': 'Comprobar la resolución práctica de problemas de diseño.',
            'ejercicios': f'II. Resolución de problemas integradores.\n{texto_largo}',
            'posibles_respuestas': f'II. Respuesta desarrollada y rúbrica:\n{resp_larga}',
            'puntaje': p2,
            'detalle_puntaje': f'{p2} pts',
        },
    ]


class PlaneacionTeacherAPITestCase(TestCase):
    """Pruebas integrales de la API REST de Planeación estrictamente para docentes."""

    def setUp(self):
        self.patcher_crear = patch('plan_de_estudio.signals.crear_clase_e_invitar_maestro')
        self.patcher_subir = patch('plan_de_estudio.services.google_classroom.subir_tareas_desde_guia')
        self.mock_crear = self.patcher_crear.start()
        self.mock_subir = self.patcher_subir.start()

        self.client = APIClient()
        self.docente_a = User.objects.create_user(
            username='docente_a',
            password='password123',
            first_name='María',
            last_name='Gómez',
            email='maria@uml.edu.ni',
        )
        self.docente_b = User.objects.create_user(
            username='docente_b',
            password='password123',
            first_name='Carlos',
            last_name='López',
            email='carlos@uml.edu.ni',
        )
        self.staff_docente = User.objects.create_user(
            username='admin_docente',
            password='password123',
            first_name='Admin',
            last_name='Staff',
            is_staff=True,
            is_superuser=True,
        )

        self.token_a, _ = Token.objects.get_or_create(user=self.docente_a)
        self.token_b, _ = Token.objects.get_or_create(user=self.docente_b)
        self.token_staff, _ = Token.objects.get_or_create(user=self.staff_docente)

        self.carrera = Carrera.objects.create(
            nombre='Ingeniería en Sistemas API',
            codigo='ISAPI01',
            cine_2011=11,
            cine_2013=22,
            area_formacion='Tecnologías de la información',
            area_disiplinaria=1,
        )
        self.asig_1 = Asignatura.objects.create(nombre='Algoritmos API')
        self.asig_2 = Asignatura.objects.create(nombre='Bases de Datos API')

        self.plan_1 = Plan_de_estudio.objects.create(
            carrera=self.carrera,
            año='I',
            trimestre='I',
            pensol='2026',
            codigo='ALG101',
            asignatura=self.asig_1,
            horas_presenciales=24,
            horas_estudio_independiente=70,
        )
        self.plan_2 = Plan_de_estudio.objects.create(
            carrera=self.carrera,
            año='II',
            trimestre='II',
            pensol='2026',
            codigo='BD202',
            asignatura=self.asig_2,
            horas_presenciales=24,
            horas_estudio_independiente=70,
        )

        self.programa_1 = ProgramaAsignatura2026.objects.create(
            plan_estudio=self.plan_1,
            fundamentacion='Fundamentación de algoritmos.',
            relacion_unidades='Progresiva.',
            aportes_perfil='Lógica computacional.',
            valores='Responsabilidad.',
            ejes_transversales='Tecnología.',
            objetivo_conceptual='Comprender algoritmos.',
            objetivo_procedimental='Diseñar soluciones.',
            objetivo_actitudinal='Trabajar con orden.',
            unidad_1_nombre='Fundamentos de Programación',
            unidad_1_horas_teoricas=6,
            unidad_1_horas_practicas=6,
            unidad_1_horas_independientes=35,
            unidad_1_objetivos_especificos='Analizar algoritmos básicos.',
            unidad_1_contenido='Variables, condicionales y bucles.',
            unidad_2_nombre='Estructuras de Datos',
            unidad_2_horas_teoricas=6,
            unidad_2_horas_practicas=6,
            unidad_2_horas_independientes=35,
            unidad_2_objetivos_especificos='Aplicar listas y diccionarios.',
            unidad_2_contenido='Arreglos, listas y funciones.',
        )

        self.ciclo_actual = obtener_trimestre_lectivo_de_fecha()
        self.asig_doc_a = AsignacionPlanEstudio.objects.create(
            usuario=self.docente_a,
            plan_de_estudio=self.plan_1,
            trimestre_lectivo=self.ciclo_actual,
            bloque='Primer bloque - 8:00',
        )
        self.asig_doc_b = AsignacionPlanEstudio.objects.create(
            usuario=self.docente_b,
            plan_de_estudio=self.plan_2,
            trimestre_lectivo=self.ciclo_actual,
            bloque='Segundo bloque - 10:20',
        )

        self.modelo_docente = ModeloIAConfig.objects.create(
            proveedor='google',
            nombre_mostrar='Gemini Docente Test',
            modelo_id='gemini-2.5-flash',
            api_key='SECRET_DOCENTE_KEY_123456',
            disponible_docentes=True,
            activo=True,
            orden=1,
        )
        self.modelo_solo_admin = ModeloIAConfig.objects.create(
            proveedor='openai',
            nombre_mostrar='GPT Admin Only',
            modelo_id='gpt-4o',
            api_key='SECRET_ADMIN_KEY_999999',
            disponible_docentes=False,
            activo=True,
            orden=2,
        )
        self.modelo_inactivo = ModeloIAConfig.objects.create(
            proveedor='deepseek',
            nombre_mostrar='DeepSeek Inactivo',
            modelo_id='deepseek-chat',
            api_key='SECRET_INACTIVE_KEY_000',
            disponible_docentes=True,
            activo=False,
            orden=3,
        )

    def tearDown(self):
        time.sleep(0.05)
        self.patcher_crear.stop()
        self.patcher_subir.stop()

    def _auth(self, token):
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {token.key}')

    # ------------------------------------------------------------------------
    # 1. AUTENTICACIÓN Y PERFIL
    # ------------------------------------------------------------------------
    def test_auth_login_me_and_logout(self):
        # Credenciales faltantes
        res_empty = self.client.post('/api/planeacion/auth/login/', {}, format='json')
        self.assertEqual(res_empty.status_code, status.HTTP_400_BAD_REQUEST)

        # Credenciales inválidas
        res_bad = self.client.post(
            '/api/planeacion/auth/login/',
            {'username': 'docente_a', 'password': 'wrong'},
            format='json',
        )
        self.assertEqual(res_bad.status_code, status.HTTP_401_UNAUTHORIZED)

        # Login exitoso con espacios alrededor
        CredencialesGoogle.objects.create(
            usuario=self.docente_a,
            token='tok',
            token_uri='https://oauth2.googleapis.com/token',
            client_id='cid',
            client_secret='csec',
            scopes='https://www.googleapis.com/auth/classroom.courses',
            foto_perfil='https://example.com/foto.png',
        )
        res_ok = self.client.post(
            '/api/planeacion/auth/login/',
            {'username': '  docente_a  ', 'password': '  password123  '},
            format='json',
        )
        self.assertEqual(res_ok.status_code, status.HTTP_200_OK)
        token_key = res_ok.data['token']
        self.assertEqual(res_ok.data['user']['username'], 'docente_a')
        self.assertEqual(res_ok.data['user']['full_name'], 'María Gómez')
        self.assertTrue(res_ok.data['user']['is_google_linked'])
        self.assertNotIn('is_superuser', res_ok.data['user'])
        self.assertNotIn('is_staff', res_ok.data['user'])

        # /auth/me/
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {token_key}')
        res_me = self.client.get('/api/planeacion/auth/me/')
        self.assertEqual(res_me.status_code, status.HTTP_200_OK)
        self.assertEqual(res_me.data['user']['username'], 'docente_a')
        self.assertIn('config', res_me.data)

        # /auth/logout/ revoca el token
        res_out = self.client.post('/api/planeacion/auth/logout/')
        self.assertEqual(res_out.status_code, status.HTTP_200_OK)

        self.client.logout()
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {token_key}')
        res_after = self.client.get('/api/planeacion/auth/me/')
        self.assertEqual(res_after.status_code, status.HTTP_401_UNAUTHORIZED)

    # ------------------------------------------------------------------------
    # 2. CATÁLOGOS Y RECURSOS (SIN FUGAS DE API KEYS)
    # ------------------------------------------------------------------------
    def test_catalogos_y_recursos_seguros(self):
        self._auth(self.token_a)
        res_cat = self.client.get('/api/planeacion/catalogos/')
        self.assertEqual(res_cat.status_code, status.HTTP_200_OK)
        self.assertIn('silabo_choices', res_cat.data)
        self.assertIn('guia_choices', res_cat.data)
        self.assertIn('examen_choices', res_cat.data)
        self.assertIn('modelos_ia', res_cat.data)

        modelos = res_cat.data['modelos_ia']
        ids = [m['id'] for m in modelos]
        self.assertIn(self.modelo_docente.id, ids)
        self.assertNotIn(self.modelo_solo_admin.id, ids)
        self.assertNotIn(self.modelo_inactivo.id, ids)
        for m in modelos:
            self.assertNotIn('api_key', m)
            self.assertNotIn('api_key_enmascarada', m)

        with patch(
            'plan_de_estudio.pwa_views.get_latest_apk_metadata',
            return_value={'latest_version_code': 5, 'available': True},
        ):
            res_rec = self.client.get('/api/planeacion/recursos/')
        self.assertEqual(res_rec.status_code, status.HTTP_200_OK)
        self.assertIn('apk_info', res_rec.data)
        self.assertEqual(res_rec.data['apk_info']['latest_version_code'], 5)

    # ------------------------------------------------------------------------
    # 3. AISLAMIENTO ESTRICTO ENTRE DOCENTES (INCLUSO STAFF)
    # ------------------------------------------------------------------------
    def test_aislamiento_estricto_entre_docentes(self):
        # Crear sílabo, guía y examen en asignación de docente B
        sil_b = Silabo.objects.create(
            asignacion_plan=self.asig_doc_b,
            codigo=self.plan_2.codigo,
            **_build_silabo_payload(encuentros=4, puntaje=50),
        )
        guia_b = Guia.objects.create(
            silabo=sil_b,
            numero_encuentro=4,
            **_build_guia_flat_payload(puntaje_1=10),
        )
        exam_b = ProyectoExamen.objects.create(
            asignacion_plan=self.asig_doc_b,
            silabo=sil_b,
            numero_evaluacion=1,
            encuentro=4,
            periodo_corte='I Corte Evaluativo',
            fecha=datetime.date(2026, 6, 20),
            anio_lectivo='2026',
            trimestre='II',
            items_json=_build_examen_items_largos(40),
            puntaje_total=40,
            paginas_estimadas=3.5,
        )

        # Docente A y Staff/Superuser no deben ver asignaciones ajenas ni operar sobre ellas
        for token in (self.token_a, self.token_staff):
            self._auth(token)
            res_list = self.client.get('/api/planeacion/asignaciones/')
            self.assertEqual(res_list.status_code, status.HTTP_200_OK)
            asig_ids = [a['id'] for a in res_list.data['asignaciones']]
            self.assertNotIn(self.asig_doc_b.id, asig_ids)

            blocked_gets = [
                f'/api/planeacion/asignaciones/{self.asig_doc_b.id}/',
                f'/api/planeacion/asignaciones/{self.asig_doc_b.id}/planeacion/',
                f'/api/planeacion/asignaciones/{self.asig_doc_b.id}/contexto-silabo/',
                f'/api/planeacion/asignaciones/{self.asig_doc_b.id}/contexto-guia/',
                f'/api/planeacion/asignaciones/{self.asig_doc_b.id}/contexto-examen/',
                f'/api/planeacion/asignaciones/{self.asig_doc_b.id}/silabos/',
                f'/api/planeacion/asignaciones/{self.asig_doc_b.id}/guias/',
                f'/api/planeacion/asignaciones/{self.asig_doc_b.id}/examenes/',
                f'/api/planeacion/silabos/{sil_b.id}/',
                f'/api/planeacion/silabos/{sil_b.id}/guia/',
                f'/api/planeacion/guias/{guia_b.id}/',
                f'/api/planeacion/examenes/{exam_b.id}/',
                f'/api/planeacion/asignaciones/{self.asig_doc_b.id}/descargar/excel/',
                f'/api/planeacion/asignaciones/{self.asig_doc_b.id}/descargar/secuencia-didactica/',
                f'/api/planeacion/examenes/{exam_b.id}/descargar/proyecto/',
                f'/api/planeacion/examenes/{exam_b.id}/descargar/estudiante/',
            ]
            for url in blocked_gets:
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN, f'Falló 403 en GET {url}')

            resp_ia = self.client.post(
                '/api/planeacion/ia/generar-silabo/',
                {'asignacion_id': self.asig_doc_b.id, 'encuentro': 1},
                format='json',
            )
            self.assertEqual(resp_ia.status_code, status.HTTP_403_FORBIDDEN)

    # ------------------------------------------------------------------------
    # 4. ASIGNACIONES: LISTADO, FILTROS, DETALLE, PLANEACIÓN Y CONTEXTO
    # ------------------------------------------------------------------------
    def test_asignaciones_filtros_detalle_y_contextos(self):
        self._auth(self.token_a)
        res_all = self.client.get('/api/planeacion/asignaciones/?estado=pendientes')
        self.assertEqual(res_all.status_code, status.HTTP_200_OK)
        self.assertEqual(res_all.data['resumen']['total'], 1)
        self.assertEqual(res_all.data['resumen']['pendientes'], 1)
        self.assertEqual(res_all.data['asignaciones'][0]['id'], self.asig_doc_a.id)

        res_search = self.client.get('/api/planeacion/asignaciones/?search=ALG101&con_silabos=true')
        self.assertEqual(res_search.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_search.data['asignaciones']), 0)

        res_det = self.client.get(f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/')
        self.assertEqual(res_det.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_det.data['resumen_examenes']), 3)

        res_plan = self.client.get(f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/planeacion/')
        self.assertEqual(res_plan.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_plan.data['encuentros']), 11)

        res_ctx_s = self.client.get(
            f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/contexto-silabo/'
        )
        self.assertEqual(res_ctx_s.status_code, status.HTTP_200_OK)
        self.assertTrue(res_ctx_s.data['puede_crear'])
        self.assertEqual(res_ctx_s.data['proximo_encuentro'], 1)
        self.assertTrue(res_ctx_s.data['mostrar_ia'])

        res_ctx_g = self.client.get(
            f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/contexto-guia/'
        )
        self.assertEqual(res_ctx_g.status_code, status.HTTP_200_OK)
        self.assertFalse(res_ctx_g.data['puede_crear'])

        res_ctx_e = self.client.get(
            f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/contexto-examen/'
        )
        self.assertEqual(res_ctx_e.status_code, status.HTTP_200_OK)
        self.assertFalse(res_ctx_e.data['puede_crear'])

    # ------------------------------------------------------------------------
    # 5 y 7. SÍLABOS + EXÁMENES + BLOQUEO SECUENCIAL
    # ------------------------------------------------------------------------
    def test_silabos_crud_sin_evaluacion_y_bloqueo_examen(self):
        self._auth(self.token_a)

        # Validación max_choices=2 en MultiSelectListField
        bad_multi = _build_silabo_payload(
            encuentros=1,
            eje_transversal=['Investigación', 'Medio ambiente', 'Cultura de paz'],
        )
        res_bad = self.client.post(
            f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/silabos/',
            bad_multi,
            format='json',
        )
        self.assertEqual(res_bad.status_code, status.HTTP_400_BAD_REQUEST)

        # Crear sílabos 1..4 (probando sin_evaluacion_dinamica=True en encuentro 1)
        res_s1 = self.client.post(
            f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/silabos/',
            _build_silabo_payload(encuentros=1, sin_evaluacion=True),
            format='json',
        )
        self.assertEqual(res_s1.status_code, status.HTTP_201_CREATED)
        s1_id = res_s1.data['silabo']['id']
        self.assertEqual(res_s1.data['silabo']['puntaje'], 0)
        self.assertTrue(res_s1.data['silabo']['sin_evaluacion_dinamica_activa'])

        # Encuentro duplicado rechazado
        res_dup = self.client.post(
            f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/silabos/',
            _build_silabo_payload(encuentros=1),
            format='json',
        )
        self.assertEqual(res_dup.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(res_dup.data['codigo'], 'ENCUENTRO_DUPLICADO')

        # PATCH actualización preservando encuentros y codigo
        res_patch = self.client.patch(
            f'/api/planeacion/silabos/{s1_id}/',
            {'contenido_tematico': 'Contenido actualizado.', 'encuentros': 9, 'codigo': 'HACK'},
            format='json',
        )
        self.assertEqual(res_patch.status_code, status.HTTP_200_OK)
        self.assertEqual(res_patch.data['silabo']['encuentros'], 1)
        self.assertEqual(res_patch.data['silabo']['codigo'], 'ALG101')
        self.assertEqual(res_patch.data['silabo']['contenido_tematico'], 'Contenido actualizado.')

        # Completar sílabos 2, 3 y 4
        for enc in (2, 3, 4):
            r = self.client.post(
                f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/silabos/',
                _build_silabo_payload(encuentros=enc, puntaje=10),
                format='json',
            )
            self.assertEqual(r.status_code, status.HTTP_201_CREATED)

        # Intentar crear sílabo 5 sin Proyecto de Examen #1 -> bloqueado (400 EXAMEN_PENDIENTE)
        res_bloq = self.client.post(
            f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/silabos/',
            _build_silabo_payload(encuentros=5, puntaje=10, periodo_tiempo_programado='II Corte Evaluativo'),
            format='json',
        )
        self.assertEqual(res_bloq.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(res_bloq.data['codigo'], 'EXAMEN_PENDIENTE')

        # Estimador en vivo: rechaza examen corto (<= 2 páginas) y puntaje erróneo
        res_est = self.client.post(
            '/api/planeacion/examenes/estimar/',
            {
                'asignacion_id': self.asig_doc_a.id,
                'numero_evaluacion': 1,
                'items': [
                    {
                        'numero': 'I',
                        'objetivo': 'Corto',
                        'ejercicios': 'Uno',
                        'posibles_respuestas': 'Dos',
                        'puntaje': 70,
                    }
                ],
            },
            format='json',
        )
        self.assertEqual(res_est.status_code, status.HTTP_200_OK)
        self.assertFalse(res_est.data['validacion']['es_valido'])
        self.assertEqual(res_est.data['puntaje_info']['puntaje_disponible'], 70)

        # Crear Examen #1 inválido (corto) -> 400
        res_ex_short = self.client.post(
            f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/examenes/',
            {
                'numero_evaluacion': 1,
                'items': [
                    {
                        'numero': 'I',
                        'objetivo': 'Corto',
                        'ejercicios': 'Uno',
                        'posibles_respuestas': 'Dos',
                        'puntaje': 70,
                    }
                ],
            },
            format='json',
        )
        self.assertEqual(res_ex_short.status_code, status.HTTP_400_BAD_REQUEST)

        # Crear Examen #1 válido (70 pts restantes, > 2 páginas) -> 201
        items_validos = _build_examen_items_largos(70)
        res_ex_ok = self.client.post(
            f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/examenes/',
            {
                'numero_evaluacion': 1,
                'fecha': '2026-06-27',
                'hojas_objetivo_ia': 4,
                'items': items_validos,
            },
            format='json',
        )
        self.assertEqual(res_ex_ok.status_code, status.HTTP_201_CREATED)
        examen_id = res_ex_ok.data['examen']['id']
        self.assertEqual(res_ex_ok.data['examen']['puntaje_total'], 70)

        # Actualizar Examen #1 via PATCH
        res_ex_patch = self.client.patch(
            f'/api/planeacion/examenes/{examen_id}/',
            {'codigo_grupo': 'IS-2026-A'},
            format='json',
        )
        self.assertEqual(res_ex_patch.status_code, status.HTTP_200_OK)
        self.assertEqual(res_ex_patch.data['examen']['codigo_grupo'], 'IS-2026-A')

        # Ahora el sílabo 5 sí se puede crear
        res_s5 = self.client.post(
            f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/silabos/',
            _build_silabo_payload(
                encuentros=5,
                puntaje=10,
                periodo_tiempo_programado='II Corte Evaluativo',
            ),
            format='json',
        )
        self.assertEqual(res_s5.status_code, status.HTTP_201_CREATED)

    # ------------------------------------------------------------------------
    # 6. GUÍAS DE ESTUDIO INDEPENDIENTE (FLAT + STRUCTURED + E11 TOGGLE)
    # ------------------------------------------------------------------------
    def test_guias_crud_structured_y_regla_encuentro_11(self):
        self._auth(self.token_a)
        sil_1 = Silabo.objects.create(
            asignacion_plan=self.asig_doc_a,
            codigo=self.plan_1.codigo,
            **_build_silabo_payload(encuentros=1, puntaje=10),
        )
        sil_2 = Silabo.objects.create(
            asignacion_plan=self.asig_doc_a,
            codigo=self.plan_1.codigo,
            **_build_silabo_payload(encuentros=2, puntaje=10),
        )
        sil_11 = Silabo.objects.create(
            asignacion_plan=self.asig_doc_a,
            codigo=self.plan_1.codigo,
            **_build_silabo_payload(
                encuentros=11,
                puntaje=10,
                periodo_tiempo_programado='III Corte Evaluativo',
            ),
        )

        # Crear guía 1 con campos planos y cadenas vacías en tareas 2..4
        flat_payload = _build_guia_flat_payload(
            puntaje_1=15,
            tiempo_minutos_2='',
            puntaje_2='',
            fecha_entrega_2='',
            tipo_objetivo_2='',
            tecnica_evaluacion_2='',
            tipo_evaluacion_2='',
            instrumento_evaluacion_2='',
            periodo_tiempo_programado_2='',
        )
        res_g1 = self.client.post(
            f'/api/planeacion/silabos/{sil_1.id}/guia/',
            flat_payload,
            format='json',
        )
        self.assertEqual(res_g1.status_code, status.HTTP_201_CREATED)
        g1_id = res_g1.data['guia']['id']
        self.assertEqual(len(res_g1.data['guia']['tareas']), 1)

        # Verificar enlace bilateral y contador
        sil_1.refresh_from_db()
        self.asig_doc_a.refresh_from_db()
        self.assertEqual(sil_1.guia_id, g1_id)
        self.assertEqual(self.asig_doc_a.guias_creadas, 1)

        # POST duplicado debe devolver 400 con guia_id
        res_dup = self.client.post(
            f'/api/planeacion/silabos/{sil_1.id}/guia/',
            flat_payload,
            format='json',
        )
        self.assertEqual(res_dup.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(res_dup.data['guia_id'], g1_id)

        # Crear guía 2 usando formato estructurado `tareas` con 2 actividades
        structured_payload = {
            'fecha': '2026-06-13',
            'unidad': 'Unidad I',
            'nombre_de_la_unidad': 'Fundamentos de Programación',
            'tareas': [
                {
                    'tipo_objetivo': 'Conceptual',
                    'objetivo_aprendizaje': 'Definir funciones puras.',
                    'contenido_tematico': 'Funciones y parámetros.',
                    'actividad_aprendizaje': 'Elaborar mapa conceptual.',
                    'tecnica_evaluacion': 'Organizador gráfico',
                    'tipo_evaluacion': 'Formativa',
                    'instrumento_evaluacion': 'Rúbrica',
                    'criterios_evaluacion': 'Claridad conceptual.',
                    'agente_evaluador': ['Autoevaluación'],
                    'tiempo_minutos': 60,
                    'recursos_didacticos': 'Lectura base.',
                    'periodo_tiempo_programado': 'I Corte Evaluativo',
                    'puntaje': 10,
                    'fecha_entrega': '2026-06-19',
                },
                {
                    'tipo_objetivo': 'Procedimental',
                    'objetivo_aprendizaje': 'Codificar módulos reutilizables.',
                    'contenido_tematico': 'Modularización.',
                    'actividad_aprendizaje': 'Programar 3 funciones de utilidad.',
                    'tecnica_evaluacion': 'Proyecto',
                    'tipo_evaluacion': 'Sumativa',
                    'instrumento_evaluacion': 'Listas de cotejo',
                    'criterios_evaluacion': 'Pruebas unitarias aprobadas.',
                    'agente_evaluador': ['Heteroevaluación'],
                    'tiempo_minutos': 90,
                    'recursos_didacticos': 'IDE Python.',
                    'periodo_tiempo_programado': 'I Corte Evaluativo',
                    'puntaje': 10,
                    'fecha_entrega': '2026-06-19',
                },
            ],
        }
        res_g2 = self.client.post(
            f'/api/planeacion/silabos/{sil_2.id}/guia/',
            structured_payload,
            format='json',
        )
        self.assertEqual(res_g2.status_code, status.HTTP_201_CREATED)
        g2_id = res_g2.data['guia']['id']
        self.assertEqual(len(res_g2.data['guia']['tareas']), 2)

        # Actualizar guía 2 reduciendo a 1 tarea con `tareas`
        res_g2_patch = self.client.patch(
            f'/api/planeacion/guias/{g2_id}/',
            {'tareas': [structured_payload['tareas'][0]]},
            format='json',
        )
        self.assertEqual(res_g2_patch.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_g2_patch.data['guia']['tareas']), 1)

        # Con max_encuentros_guia=10 (por defecto), crear guía para E11 está bloqueado
        res_e11_bloq = self.client.post(
            f'/api/planeacion/silabos/{sil_11.id}/guia/',
            _build_guia_flat_payload(puntaje_1=10, periodo_tiempo_programado_1='III Corte Evaluativo'),
            format='json',
        )
        self.assertEqual(res_e11_bloq.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(res_e11_bloq.data['codigo'], 'ENCUENTRO_SIN_GUIA')

        # Si se restaura habilitar_ultimo_encuentro_guia=True, permite crear guía E11
        cfg = ConfiguracionSistema.get_solo()
        cfg.habilitar_ultimo_encuentro_guia = True
        cfg.save()
        res_e11_ok = self.client.post(
            f'/api/planeacion/silabos/{sil_11.id}/guia/',
            _build_guia_flat_payload(puntaje_1=10, periodo_tiempo_programado_1='III Corte Evaluativo'),
            format='json',
        )
        self.assertEqual(res_e11_ok.status_code, status.HTTP_201_CREATED)
        g11_id = res_e11_ok.data['guia']['id']

        # Aunque luego se vuelva a desactivar, una guía E11 histórica sigue siendo editable por PATCH
        cfg.habilitar_ultimo_encuentro_guia = False
        cfg.save()
        res_e11_patch = self.client.patch(
            f'/api/planeacion/guias/{g11_id}/',
            {'nombre_de_la_unidad': 'Unidad de Cierre Actualizada'},
            format='json',
        )
        self.assertEqual(res_e11_patch.status_code, status.HTTP_200_OK)

    # ------------------------------------------------------------------------
    # 8. GENERACIÓN ASISTIDA CON IA
    # ------------------------------------------------------------------------
    def test_ia_generacion_silabo_guia_y_examen(self):
        self._auth(self.token_a)

        # Rechazar modelo admin-only o inactivo
        for bad_model_id in (self.modelo_solo_admin.id, self.modelo_inactivo.id):
            res_bad_mod = self.client.post(
                '/api/planeacion/ia/generar-silabo/',
                {
                    'asignacion_id': self.asig_doc_a.id,
                    'encuentro': 1,
                    'modelo': str(bad_model_id),
                },
                format='json',
            )
            self.assertEqual(res_bad_mod.status_code, status.HTTP_400_BAD_REQUEST)

        # Generar sílabo con IA mockeada
        fake_silabo_ai = _build_silabo_payload(encuentros=1, puntaje=10)
        with patch('plan_de_estudio.ai_generators.generar_respuesta_ai', return_value=fake_silabo_ai):
            res_ia_s = self.client.post(
                '/api/planeacion/ia/generar-silabo/',
                {
                    'asignacion_id': self.asig_doc_a.id,
                    'encuentro': 1,
                    'modelo': str(self.modelo_docente.id),
                },
                format='json',
            )
        self.assertEqual(res_ia_s.status_code, status.HTTP_200_OK)
        self.assertEqual(res_ia_s.data['silabo_data']['encuentros'], 1)
        self.assertEqual(res_ia_s.data['silabo_data']['codigo'], 'ALG101')

        # Crear sílabos 1..4 para probar IA de guía (E1) y de examen (Eval 1)
        sil_1 = Silabo.objects.create(
            asignacion_plan=self.asig_doc_a,
            codigo=self.plan_1.codigo,
            **_build_silabo_payload(encuentros=1, puntaje=10),
        )
        for enc in (2, 3, 4):
            Silabo.objects.create(
                asignacion_plan=self.asig_doc_a,
                codigo=self.plan_1.codigo,
                **_build_silabo_payload(encuentros=enc, puntaje=10),
            )
        self.asig_doc_a.silabos_creados = 4
        self.asig_doc_a.save(update_fields=['silabos_creados'])

        fake_guia_ai = {
            'numero_encuentro': 1,
            'fecha': '2026-06-06',
            'unidad': 'Unidad I',
            'nombre_de_la_unidad': 'Fundamentos de Programación',
            **_build_guia_flat_payload(puntaje_1=10),
        }
        with patch('plan_de_estudio.ai_generators.generar_respuesta_ai', return_value=fake_guia_ai):
            res_ia_g = self.client.post(
                '/api/planeacion/ia/generar-guia/',
                {
                    'silabo_id': sil_1.id,
                    'numero_actividades': 1,
                    'modelo': str(self.modelo_docente.id),
                },
                format='json',
            )
        self.assertEqual(res_ia_g.status_code, status.HTTP_200_OK)
        self.assertEqual(res_ia_g.data['guia_data']['numero_encuentro'], 1)
        self.assertEqual(res_ia_g.data['silabo_id'], sil_1.id)

        fake_exam_ai = {
            'fecha': '2026-06-27',
            'anio_lectivo': '2026',
            'trimestre': 'II',
            'items': _build_examen_items_largos(60),
        }
        with patch('plan_de_estudio.ai_generators.generar_respuesta_ai', return_value=fake_exam_ai):
            res_ia_e = self.client.post(
                '/api/planeacion/ia/generar-examen/',
                {
                    'asignacion_id': self.asig_doc_a.id,
                    'numero_evaluacion': 1,
                    'numero_hojas': 4,
                    'modelo': str(self.modelo_docente.id),
                },
                format='json',
            )
        self.assertEqual(res_ia_e.status_code, status.HTTP_200_OK)
        self.assertEqual(
            sum(it['puntaje'] for it in res_ia_e.data['examen_data']['items']),
            60,
        )

    # ------------------------------------------------------------------------
    # 9. DESCARGAS OFICIALES (EXCEL, DOCX, EXAMEN, PLAN TEMÁTICO, ADJUNTO)
    # ------------------------------------------------------------------------
    def test_descargas_oficiales_y_reglas_de_acceso(self):
        self._auth(self.token_a)

        # Sin sílabos -> 404 JSON
        res_empty_xlsx = self.client.get(
            f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/descargar/excel/'
        )
        self.assertEqual(res_empty_xlsx.status_code, status.HTTP_404_NOT_FOUND)

        sil_1 = Silabo.objects.create(
            asignacion_plan=self.asig_doc_a,
            codigo=self.plan_1.codigo,
            **_build_silabo_payload(encuentros=4, puntaje=50),
        )
        guia_1 = Guia.objects.create(
            silabo=sil_1,
            numero_encuentro=4,
            **_build_guia_flat_payload(puntaje_1=10),
        )
        sil_1.guia = guia_1
        sil_1.save(update_fields=['guia'])

        exam_1 = ProyectoExamen.objects.create(
            asignacion_plan=self.asig_doc_a,
            silabo=sil_1,
            numero_evaluacion=1,
            encuentro=4,
            periodo_corte='I Corte Evaluativo',
            fecha=datetime.date(2026, 6, 20),
            anio_lectivo='2026',
            trimestre='II',
            items_json=_build_examen_items_largos(40),
            puntaje_total=40,
            paginas_estimadas=3.5,
        )

        # Excel (.xlsx válido)
        res_xlsx = self.client.get(
            f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/descargar/excel/'
        )
        self.assertEqual(res_xlsx.status_code, status.HTTP_200_OK)
        wb = load_workbook(BytesIO(res_xlsx.content))
        self.assertGreaterEqual(len(wb.worksheets), 2)

        # Secuencia Didáctica (.docx válido)
        res_seq = self.client.get(
            f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/descargar/secuencia-didactica/'
        )
        self.assertEqual(res_seq.status_code, status.HTTP_200_OK)
        doc_seq = Document(BytesIO(res_seq.content))
        self.assertTrue(len(doc_seq.paragraphs) > 0)

        # Proyecto de Examen (.docx válido) y Versión Estudiante (.docx válido)
        res_ex_doc = self.client.get(
            f'/api/planeacion/examenes/{exam_1.id}/descargar/proyecto/'
        )
        self.assertEqual(res_ex_doc.status_code, status.HTTP_200_OK)
        doc_ex = Document(BytesIO(res_ex_doc.content))
        self.assertTrue(len(doc_ex.tables) > 0)

        res_est_doc = self.client.get(
            f'/api/planeacion/examenes/{exam_1.id}/descargar/estudiante/'
        )
        self.assertEqual(res_est_doc.status_code, status.HTTP_200_OK)
        doc_est = Document(BytesIO(res_est_doc.content))
        self.assertTrue(len(doc_est.paragraphs) > 0)

        # Plan temático y Documento adjunto con almacenamiento temporal
        with tempfile.TemporaryDirectory() as tmpdir:
            with override_settings(MEDIA_ROOT=tmpdir):
                self.plan_1.plan_tematico = SimpleUploadedFile(
                    'plan_alg.pdf', b'%PDF-1.4 contenido plan', content_type='application/pdf'
                )
                self.plan_1.documento_adjunto = SimpleUploadedFile(
                    'adj_alg.pdf', b'%PDF-1.4 contenido adjunto', content_type='application/pdf'
                )
                self.plan_1.save()

                res_pt = self.client.get(
                    f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/descargar/plan-tematico/'
                )
                self.assertEqual(res_pt.status_code, status.HTTP_200_OK)
                self.assertEqual(b''.join(res_pt.streaming_content), b'%PDF-1.4 contenido plan')

                res_adj = self.client.get(
                    f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/descargar/documento-adjunto/'
                )
                self.assertEqual(res_adj.status_code, status.HTTP_200_OK)
                self.assertEqual(b''.join(res_adj.streaming_content), b'%PDF-1.4 contenido adjunto')

                # Deshabilitar descarga de plan temático -> 403
                cfg = ConfiguracionSistema.get_solo()
                cfg.permitir_descarga_plan_tematico = False
                cfg.save()

                res_pt_off = self.client.get(
                    f'/api/planeacion/asignaciones/{self.asig_doc_a.id}/descargar/plan-tematico/'
                )
                self.assertEqual(res_pt_off.status_code, status.HTTP_403_FORBIDDEN)

    # ------------------------------------------------------------------------
    # 10. RANKING DE CUMPLIMIENTO DOCENTE
    # ------------------------------------------------------------------------
    def test_ranking_docentes_api_y_visibilidad(self):
        self._auth(self.token_a)
        res_rank = self.client.get('/api/planeacion/ranking/')
        self.assertEqual(res_rank.status_code, status.HTTP_200_OK)
        self.assertIn('resumen', res_rank.data)
        self.assertIn('mi_posicion', res_rank.data)
        self.assertEqual(res_rank.data['mi_posicion']['docente_id'], self.docente_a.id)
        for doc_entry in res_rank.data['docentes']:
            self.assertNotIn('docente', doc_entry)

        # Si el administrador desactiva mostrar_ranking_docentes, el docente recibe 403
        cfg = ConfiguracionSistema.get_solo()
        cfg.mostrar_ranking_docentes = False
        cfg.save()
        res_rank_off = self.client.get('/api/planeacion/ranking/')
        self.assertEqual(res_rank_off.status_code, status.HTTP_403_FORBIDDEN)

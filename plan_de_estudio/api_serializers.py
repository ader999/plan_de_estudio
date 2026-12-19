from django.core.exceptions import ObjectDoesNotExist
from django.urls import reverse
from rest_framework import serializers

from .models import (
    AsignacionPlanEstudio,
    Asignatura,
    Carrera,
    ConfiguracionSistema,
    Guia,
    ModeloIAConfig,
    Plan_de_estudio,
    ProyectoExamen,
    Silabo,
    TOTAL_ENCUENTROS_SILABO,
    obtener_max_encuentros_guia,
)
from .utils.exam_utils import obtener_estado_examenes_asignacion


def normalizar_estado_examenes(estado):
    """Convierte sets y tuplas de obtener_estado_examenes_asignacion en tipos JSON seguros."""
    pendiente = estado.get('examen_pendiente_bloqueo')
    if isinstance(pendiente, (tuple, list)) and len(pendiente) >= 2:
        pendiente_json = {
            'numero_evaluacion': pendiente[0],
            'encuentro': pendiente[1],
        }
    elif isinstance(pendiente, dict):
        pendiente_json = pendiente
    else:
        pendiente_json = None

    return {
        **estado,
        'examenes_hechos': sorted(int(x) for x in (estado.get('examenes_hechos') or [])),
        'examen_pendiente_bloqueo': pendiente_json,
    }


class MultiSelectListField(serializers.Field):
    """Campo DRF para serializar y validar django-multiselectfield como arreglo JSON."""

    def __init__(self, choices, max_choices=2, allow_empty=True, **kwargs):
        self.choice_keys = [str(k) for k, _ in choices]
        self.choice_set = set(self.choice_keys)
        self.max_choices = max_choices
        self.allow_empty = allow_empty
        super().__init__(**kwargs)

    def to_representation(self, value):
        if value is None or value == '' or value == []:
            return []
        if isinstance(value, str):
            return [item.strip() for item in value.split(',') if item.strip()]
        return [str(item) for item in value if item not in (None, '')]

    def to_internal_value(self, data):
        if data is None or data == '':
            items = []
        elif isinstance(data, str):
            items = [item.strip() for item in data.split(',') if item.strip()]
        elif isinstance(data, (list, tuple, set)):
            items = [
                str(item).strip()
                for item in data
                if item not in (None, '') and str(item).strip()
            ]
        else:
            raise serializers.ValidationError('Debe enviar una lista de opciones válida.')

        cleaned = []
        seen = set()
        for item in items:
            if item not in self.choice_set:
                raise serializers.ValidationError(
                    f"Opción inválida: '{item}'. Opciones permitidas: {', '.join(self.choice_keys)}."
                )
            if item not in seen:
                seen.add(item)
                cleaned.append(item)

        if not self.allow_empty and not cleaned:
            raise serializers.ValidationError('Debe seleccionar al menos una opción.')

        if self.max_choices is not None and len(cleaned) > self.max_choices:
            raise serializers.ValidationError(
                f'Puede seleccionar como máximo {self.max_choices} opciones.'
            )

        return cleaned


class DocenteProfileSerializer(serializers.Serializer):
    """Perfil del docente autenticado (sin flags ni rutas administrativas)."""

    id = serializers.IntegerField(read_only=True)
    username = serializers.CharField(read_only=True)
    first_name = serializers.CharField(read_only=True)
    last_name = serializers.CharField(read_only=True)
    full_name = serializers.SerializerMethodField()
    email = serializers.EmailField(read_only=True)
    is_google_linked = serializers.SerializerMethodField()
    google_profile_picture = serializers.SerializerMethodField()

    def get_full_name(self, obj):
        return obj.get_full_name() or obj.username

    def _get_credenciales_google(self, obj):
        try:
            return obj.credenciales_google
        except ObjectDoesNotExist:
            return None

    def get_is_google_linked(self, obj):
        return self._get_credenciales_google(obj) is not None

    def get_google_profile_picture(self, obj):
        cred = self._get_credenciales_google(obj)
        return cred.foto_perfil if cred else None


class ModeloIADocenteSerializer(serializers.ModelSerializer):
    """Catálogo seguro de modelos IA activos para docentes (nunca expone api_key)."""

    value = serializers.SerializerMethodField()
    proveedor_nombre = serializers.ReadOnlyField(source='proveedor_display_nombre')

    class Meta:
        model = ModeloIAConfig
        fields = [
            'id',
            'value',
            'nombre_mostrar',
            'proveedor',
            'proveedor_nombre',
            'modelo_id',
            'orden',
        ]
        read_only_fields = fields

    def get_value(self, obj):
        return str(obj.id)


class CarreraReadSerializer(serializers.ModelSerializer):
    class Meta:
        model = Carrera
        fields = [
            'id',
            'nombre',
            'codigo',
            'cine_2011',
            'cine_2013',
            'area_formacion',
            'area_disiplinaria',
        ]
        read_only_fields = fields


class AsignaturaReadSerializer(serializers.ModelSerializer):
    class Meta:
        model = Asignatura
        fields = ['id', 'nombre']
        read_only_fields = fields


class PlanDeEstudioReadSerializer(serializers.ModelSerializer):
    asignatura = AsignaturaReadSerializer(read_only=True)
    carrera = CarreraReadSerializer(read_only=True)
    total_horas = serializers.SerializerMethodField()
    pr_nombre = serializers.SerializerMethodField()
    pc_nombre = serializers.SerializerMethodField()
    cr_nombre = serializers.SerializerMethodField()
    tiene_plan_tematico_archivo = serializers.SerializerMethodField()
    tiene_documento_adjunto = serializers.SerializerMethodField()
    tiene_programa_ia = serializers.SerializerMethodField()
    plan_tematico_download_url = serializers.SerializerMethodField()
    documento_adjunto_download_url = serializers.SerializerMethodField()

    class Meta:
        model = Plan_de_estudio
        fields = [
            'id',
            'codigo',
            'año',
            'trimestre',
            'pensol',
            'horas_presenciales',
            'horas_estudio_independiente',
            'total_horas',
            'asignatura',
            'carrera',
            'pr_nombre',
            'pc_nombre',
            'cr_nombre',
            'tiene_plan_tematico_archivo',
            'tiene_documento_adjunto',
            'tiene_programa_ia',
            'plan_tematico_download_url',
            'documento_adjunto_download_url',
        ]
        read_only_fields = fields

    def get_total_horas(self, obj):
        return (obj.horas_presenciales or 0) + (obj.horas_estudio_independiente or 0)

    def get_pr_nombre(self, obj):
        return obj.pr.nombre if obj.pr_id and obj.pr else None

    def get_pc_nombre(self, obj):
        return obj.pc.nombre if obj.pc_id and obj.pc else None

    def get_cr_nombre(self, obj):
        return obj.cr.nombre if obj.cr_id and obj.cr else None

    def get_tiene_plan_tematico_archivo(self, obj):
        return bool(obj.plan_tematico and getattr(obj.plan_tematico, 'name', ''))

    def get_tiene_documento_adjunto(self, obj):
        return bool(obj.documento_adjunto and getattr(obj.documento_adjunto, 'name', ''))

    def get_tiene_programa_ia(self, obj):
        if obj.plan_tematico_ref_id:
            return True
        if any(True for _ in obj.plantematicos_asociados.all()):
            return True
        return any(True for _ in obj.programas_2026_asociados.all())

    def get_plan_tematico_download_url(self, obj):
        if not self.get_tiene_plan_tematico_archivo(obj):
            return None
        config = self.context.get('config_sistema')
        if config is None:
            config = ConfiguracionSistema.get_solo()
        if not config.permitir_descarga_plan_tematico:
            return None
        asignacion_id = self.context.get('asignacion_id')
        if not asignacion_id:
            return None
        return reverse(
            'planeacion_api:api_descargar_plan_tematico',
            kwargs={'asignacion_id': asignacion_id},
        )

    def get_documento_adjunto_download_url(self, obj):
        if not self.get_tiene_documento_adjunto(obj):
            return None
        asignacion_id = self.context.get('asignacion_id')
        if not asignacion_id:
            return None
        return reverse(
            'planeacion_api:api_descargar_documento_adjunto',
            kwargs={'asignacion_id': asignacion_id},
        )


class AsignacionPlanEstudioSerializer(serializers.ModelSerializer):
    """Serializador de asignaciones docentes con estado completo de avance y bloqueos."""

    trimestre_lectivo_display = serializers.ReadOnlyField()
    trimestre_lectivo_detalle = serializers.ReadOnlyField()
    plan_de_estudio = serializers.SerializerMethodField()
    estado_planeacion = serializers.SerializerMethodField()
    puede_crear_silabo = serializers.SerializerMethodField()
    puede_crear_guia = serializers.SerializerMethodField()
    razon_bloqueo_guia = serializers.SerializerMethodField()
    puede_crear_examen = serializers.SerializerMethodField()
    mostrar_ia_silabo_guia = serializers.SerializerMethodField()
    mostrar_ia_examen = serializers.SerializerMethodField()

    class Meta:
        model = AsignacionPlanEstudio
        fields = [
            'id',
            'trimestre_lectivo',
            'trimestre_lectivo_display',
            'trimestre_lectivo_detalle',
            'bloque',
            'fecha_asignacion',
            'curso_classroom_id',
            'curso_classroom_url',
            'plan_de_estudio',
            'silabos_creados',
            'guias_creadas',
            'examenes_creados',
            'estado_planeacion',
            'puede_crear_silabo',
            'puede_crear_guia',
            'razon_bloqueo_guia',
            'puede_crear_examen',
            'mostrar_ia_silabo_guia',
            'mostrar_ia_examen',
        ]
        read_only_fields = fields

    def _get_max_guias(self):
        max_guias = self.context.get('max_guias')
        if max_guias is None:
            config = self.context.get('config_sistema')
            max_guias = obtener_max_encuentros_guia(config=config)
        return max_guias

    def _get_estado_raw(self, obj):
        cache = getattr(obj, '_api_estado_planeacion', None)
        if cache is None:
            max_guias = self._get_max_guias()
            examenes_map = {ex.numero_evaluacion: ex for ex in obj.examenes_set.all()}
            raw = obtener_estado_examenes_asignacion(
                obj, max_guias=max_guias, examenes_por_eval=examenes_map
            )
            cache = normalizar_estado_examenes(raw)
            obj._api_estado_planeacion = cache
        return cache

    def get_plan_de_estudio(self, obj):
        ctx = {**self.context, 'asignacion_id': obj.id}
        return PlanDeEstudioReadSerializer(obj.plan_de_estudio, context=ctx).data

    def get_estado_planeacion(self, obj):
        return self._get_estado_raw(obj)

    def get_puede_crear_silabo(self, obj):
        return not self._get_estado_raw(obj)['silabo_deshabilitado']

    def _evaluar_bloqueo_guia(self, obj):
        estado = self._get_estado_raw(obj)
        silabos = estado['silabos_creados']
        guias = estado['guias_creadas']
        max_guias = self._get_max_guias()

        if silabos == 0:
            return False, 'Debe crear al menos un sílabo primero'
        if guias >= max_guias:
            return False, f'Ya se han completado las {max_guias} guías'
        if guias >= silabos:
            return False, 'Debe crear el siguiente sílabo antes de continuar con más guías'
        return True, ''

    def get_puede_crear_guia(self, obj):
        puede, _ = self._evaluar_bloqueo_guia(obj)
        return puede

    def get_razon_bloqueo_guia(self, obj):
        _, razon = self._evaluar_bloqueo_guia(obj)
        return razon

    def get_puede_crear_examen(self, obj):
        return self._get_estado_raw(obj)['puede_generar_examen']

    def get_mostrar_ia_silabo_guia(self, obj):
        plan = obj.plan_de_estudio
        if plan.plan_tematico_ref_id:
            return True
        if any(True for _ in plan.plantematicos_asociados.all()):
            return True
        return any(True for _ in plan.programas_2026_asociados.all())

    def get_mostrar_ia_examen(self, obj):
        return self.get_mostrar_ia_silabo_guia(obj) or (self._get_estado_raw(obj)['silabos_creados'] > 0)


class SilaboSerializer(serializers.ModelSerializer):
    """Serializador completo de Sílabo con MultiSelectField y modo sin_evaluacion_dinamica."""

    asignacion_plan_id = serializers.ReadOnlyField(source='asignacion_plan.id')
    codigo = serializers.CharField(max_length=20, required=False, allow_blank=True)
    encuentros = serializers.IntegerField(
        min_value=1, max_value=TOTAL_ENCUENTROS_SILABO, required=False
    )
    tipo_tercer_momento = MultiSelectListField(
        choices=Silabo.TIPO_TERCER_MOMENTO_LIST, max_choices=2, allow_empty=False
    )
    eje_transversal = MultiSelectListField(
        choices=Silabo.EJE_TRANSVERSAL_LIST, max_choices=2, allow_empty=False
    )
    actividad_aprendizaje = serializers.CharField(
        required=False, allow_blank=True, allow_null=True
    )
    tecnica_evaluacion = MultiSelectListField(
        choices=Silabo.TECNICA_EVALUACION_LIST,
        max_choices=2,
        allow_empty=True,
        required=False,
        default=list,
    )
    tipo_evaluacion = MultiSelectListField(
        choices=Silabo.TIPO_EVALUACION_LIST,
        max_choices=2,
        allow_empty=True,
        required=False,
        default=list,
    )
    periodo_tiempo_programado = serializers.ChoiceField(
        choices=Silabo.PERIODO_TIEMPO_LIST,
        required=False,
        allow_blank=True,
        allow_null=True,
    )
    tiempo_minutos = serializers.IntegerField(min_value=0, required=False, allow_null=True)
    agente_evaluador = MultiSelectListField(
        choices=Silabo.AGENTE_EVALUADOR_LIST,
        max_choices=2,
        allow_empty=True,
        required=False,
        default=list,
    )
    instrumento_evaluacion = serializers.ChoiceField(
        choices=Silabo.INSTRUMENTO_EVALUACION_LIST,
        required=False,
        allow_blank=True,
        allow_null=True,
    )
    criterios_evaluacion = serializers.CharField(
        required=False, allow_blank=True, allow_null=True
    )
    puntaje = serializers.IntegerField(min_value=0, required=False, allow_null=True)

    sin_evaluacion_dinamica = serializers.BooleanField(
        required=False, default=False, write_only=True
    )
    sin_evaluacion_dinamica_activa = serializers.SerializerMethodField()
    guia_id = serializers.SerializerMethodField()
    tiene_guia = serializers.SerializerMethodField()

    class Meta:
        model = Silabo
        fields = [
            'id',
            'asignacion_plan_id',
            'codigo',
            'encuentros',
            'fecha',
            'unidad',
            'nombre_de_la_unidad',
            'contenido_tematico',
            'objetivo_conceptual',
            'objetivo_procedimental',
            'objetivo_actitudinal',
            'tipo_primer_momento',
            'detalle_primer_momento',
            'tiempo_primer_momento',
            'recursos_primer_momento',
            'tipo_segundo_momento_claseteoria',
            'clase_teorica',
            'tipo_segundo_momento_practica',
            'clase_practica',
            'tiempo_segundo_momento_teorica',
            'tiempo_segundo_momento_practica',
            'recursos_segundo_momento',
            'tipo_tercer_momento',
            'detalle_tercer_momento',
            'tiempo_tercer_momento',
            'recursos_tercer_momento',
            'eje_transversal',
            'detalle_eje_transversal',
            'sin_evaluacion_dinamica',
            'sin_evaluacion_dinamica_activa',
            'actividad_aprendizaje',
            'tecnica_evaluacion',
            'tipo_evaluacion',
            'periodo_tiempo_programado',
            'tiempo_minutos',
            'agente_evaluador',
            'instrumento_evaluacion',
            'criterios_evaluacion',
            'puntaje',
            'guia_id',
            'tiene_guia',
        ]
        read_only_fields = [
            'id',
            'asignacion_plan_id',
            'sin_evaluacion_dinamica_activa',
            'guia_id',
            'tiene_guia',
        ]

    def _resolve_guia_id(self, obj):
        if obj.guia_id:
            return obj.guia_id
        for g in obj.guias.all():
            return g.id
        return None

    def get_guia_id(self, obj):
        return self._resolve_guia_id(obj)

    def get_tiene_guia(self, obj):
        return self._resolve_guia_id(obj) is not None

    def get_sin_evaluacion_dinamica_activa(self, obj):
        actividad = (obj.actividad_aprendizaje or '').strip().lower()
        return 'no se realizará evaluación' in actividad and (obj.puntaje or 0) == 0

    def to_internal_value(self, data):
        if not isinstance(data, dict):
            return super().to_internal_value(data)

        mutable = dict(data)
        for int_field in ('tiempo_minutos', 'puntaje'):
            if mutable.get(int_field) == '':
                mutable[int_field] = None

        if self.instance is not None:
            mutable.pop('encuentros', None)
            mutable.pop('codigo', None)
            mutable.pop('asignacion_plan', None)
            mutable.pop('asignacion_plan_id', None)
            mutable.pop('guia', None)
            mutable.pop('guia_id', None)

        sin_eval = mutable.get('sin_evaluacion_dinamica')
        if sin_eval in (True, 'true', 'True', '1', 1, 'on'):
            mutable['sin_evaluacion_dinamica'] = True
            mutable['actividad_aprendizaje'] = 'No se realizará evaluación en clase'
            mutable['tecnica_evaluacion'] = []
            mutable['tipo_evaluacion'] = []
            mutable['periodo_tiempo_programado'] = ''
            mutable['tiempo_minutos'] = 0
            mutable['agente_evaluador'] = []
            mutable['instrumento_evaluacion'] = ''
            mutable['criterios_evaluacion'] = 'No se realizará evaluación en clase'
            mutable['puntaje'] = 0

        return super().to_internal_value(mutable)

    def validate(self, attrs):
        attrs.pop('sin_evaluacion_dinamica', None)
        return attrs


class GuiaSerializer(serializers.ModelSerializer):
    """Serializador de Guía de Estudio Independiente (campos planos y arreglo estructurado `tareas`)."""

    silabo_id = serializers.ReadOnlyField(source='silabo.id')
    asignacion_plan_id = serializers.SerializerMethodField()
    numero_encuentro = serializers.IntegerField(read_only=True)
    tareas = serializers.SerializerMethodField()

    agente_evaluador_1 = MultiSelectListField(
        choices=Silabo.AGENTE_EVALUADOR_LIST, max_choices=2, allow_empty=False
    )

    # Tareas 2..4 explícitamente opcionales y tolerantes a None
    tipo_objetivo_2 = serializers.ChoiceField(
        choices=Guia.TIPO_OBJETIVO_LIST, required=False, allow_null=True
    )
    tecnica_evaluacion_2 = serializers.ChoiceField(
        choices=Silabo.TECNICA_EVALUACION_LIST, required=False, allow_null=True
    )
    tipo_evaluacion_2 = serializers.ChoiceField(
        choices=Silabo.TIPO_EVALUACION_LIST, required=False, allow_null=True
    )
    instrumento_evaluacion_2 = serializers.ChoiceField(
        choices=Silabo.INSTRUMENTO_EVALUACION_LIST, required=False, allow_null=True
    )
    periodo_tiempo_programado_2 = serializers.ChoiceField(
        choices=Silabo.PERIODO_TIEMPO_LIST, required=False, allow_null=True
    )
    agente_evaluador_2 = MultiSelectListField(
        choices=Silabo.AGENTE_EVALUADOR_LIST,
        max_choices=2,
        allow_empty=True,
        required=False,
        allow_null=True,
    )

    tipo_objetivo_3 = serializers.ChoiceField(
        choices=Guia.TIPO_OBJETIVO_LIST, required=False, allow_null=True
    )
    tecnica_evaluacion_3 = serializers.ChoiceField(
        choices=Silabo.TECNICA_EVALUACION_LIST, required=False, allow_null=True
    )
    tipo_evaluacion_3 = serializers.ChoiceField(
        choices=Silabo.TIPO_EVALUACION_LIST, required=False, allow_null=True
    )
    instrumento_evaluacion_3 = serializers.ChoiceField(
        choices=Silabo.INSTRUMENTO_EVALUACION_LIST, required=False, allow_null=True
    )
    periodo_tiempo_programado_3 = serializers.ChoiceField(
        choices=Silabo.PERIODO_TIEMPO_LIST, required=False, allow_null=True
    )
    agente_evaluador_3 = MultiSelectListField(
        choices=Silabo.AGENTE_EVALUADOR_LIST,
        max_choices=2,
        allow_empty=True,
        required=False,
        allow_null=True,
    )

    tipo_objetivo_4 = serializers.ChoiceField(
        choices=Guia.TIPO_OBJETIVO_LIST, required=False, allow_null=True
    )
    tecnica_evaluacion_4 = serializers.ChoiceField(
        choices=Silabo.TECNICA_EVALUACION_LIST, required=False, allow_null=True
    )
    tipo_evaluacion_4 = serializers.ChoiceField(
        choices=Silabo.TIPO_EVALUACION_LIST, required=False, allow_null=True
    )
    instrumento_evaluacion_4 = serializers.ChoiceField(
        choices=Silabo.INSTRUMENTO_EVALUACION_LIST, required=False, allow_null=True
    )
    periodo_tiempo_programado_4 = serializers.ChoiceField(
        choices=Silabo.PERIODO_TIEMPO_LIST, required=False, allow_null=True
    )
    agente_evaluador_4 = MultiSelectListField(
        choices=Silabo.AGENTE_EVALUADOR_LIST,
        max_choices=2,
        allow_empty=True,
        required=False,
        allow_null=True,
    )

    _TAREA_BASES = (
        'tipo_objetivo',
        'objetivo_aprendizaje',
        'contenido_tematico',
        'actividad_aprendizaje',
        'tecnica_evaluacion',
        'tipo_evaluacion',
        'instrumento_evaluacion',
        'criterios_evaluacion',
        'agente_evaluador',
        'tiempo_minutos',
        'recursos_didacticos',
        'periodo_tiempo_programado',
        'puntaje',
        'fecha_entrega',
    )

    class Meta:
        model = Guia
        fields = [
            'id',
            'silabo_id',
            'asignacion_plan_id',
            'numero_encuentro',
            'fecha',
            'unidad',
            'nombre_de_la_unidad',
            'tareas',
            # Tarea 1
            'tipo_objetivo_1',
            'objetivo_aprendizaje_1',
            'contenido_tematico_1',
            'actividad_aprendizaje_1',
            'tecnica_evaluacion_1',
            'tipo_evaluacion_1',
            'instrumento_evaluacion_1',
            'criterios_evaluacion_1',
            'agente_evaluador_1',
            'tiempo_minutos_1',
            'recursos_didacticos_1',
            'periodo_tiempo_programado_1',
            'puntaje_1',
            'fecha_entrega_1',
            # Tarea 2
            'tipo_objetivo_2',
            'objetivo_aprendizaje_2',
            'contenido_tematico_2',
            'actividad_aprendizaje_2',
            'tecnica_evaluacion_2',
            'tipo_evaluacion_2',
            'instrumento_evaluacion_2',
            'criterios_evaluacion_2',
            'agente_evaluador_2',
            'tiempo_minutos_2',
            'recursos_didacticos_2',
            'periodo_tiempo_programado_2',
            'puntaje_2',
            'fecha_entrega_2',
            # Tarea 3
            'tipo_objetivo_3',
            'objetivo_aprendizaje_3',
            'contenido_tematico_3',
            'actividad_aprendizaje_3',
            'tecnica_evaluacion_3',
            'tipo_evaluacion_3',
            'instrumento_evaluacion_3',
            'criterios_evaluacion_3',
            'agente_evaluador_3',
            'tiempo_minutos_3',
            'recursos_didacticos_3',
            'periodo_tiempo_programado_3',
            'puntaje_3',
            'fecha_entrega_3',
            # Tarea 4
            'tipo_objetivo_4',
            'objetivo_aprendizaje_4',
            'contenido_tematico_4',
            'actividad_aprendizaje_4',
            'tecnica_evaluacion_4',
            'tipo_evaluacion_4',
            'instrumento_evaluacion_4',
            'criterios_evaluacion_4',
            'agente_evaluador_4',
            'tiempo_minutos_4',
            'recursos_didacticos_4',
            'periodo_tiempo_programado_4',
            'puntaje_4',
            'fecha_entrega_4',
        ]
        read_only_fields = ['id', 'silabo_id', 'asignacion_plan_id', 'numero_encuentro']

    def get_asignacion_plan_id(self, obj):
        return obj.silabo.asignacion_plan_id if obj.silabo_id and obj.silabo else None

    def get_tareas(self, obj):
        tareas = []
        for idx in range(1, 5):
            obj_apr = getattr(obj, f'objetivo_aprendizaje_{idx}', None)
            act_apr = getattr(obj, f'actividad_aprendizaje_{idx}', None)
            cont_tem = getattr(obj, f'contenido_tematico_{idx}', None)
            tipo_obj = getattr(obj, f'tipo_objetivo_{idx}', None)
            if not any((obj_apr, act_apr, cont_tem, tipo_obj)):
                continue
            agentes = getattr(obj, f'agente_evaluador_{idx}', None)
            if isinstance(agentes, str):
                agentes_list = [a.strip() for a in agentes.split(',') if a.strip()]
            elif agentes:
                agentes_list = [str(a) for a in agentes if a]
            else:
                agentes_list = []

            fecha_ent = getattr(obj, f'fecha_entrega_{idx}', None)
            tareas.append({
                'numero': idx,
                'tipo_objetivo': tipo_obj or '',
                'objetivo_aprendizaje': obj_apr or '',
                'contenido_tematico': cont_tem or '',
                'actividad_aprendizaje': act_apr or '',
                'tecnica_evaluacion': getattr(obj, f'tecnica_evaluacion_{idx}', None) or '',
                'tipo_evaluacion': getattr(obj, f'tipo_evaluacion_{idx}', None) or '',
                'instrumento_evaluacion': getattr(obj, f'instrumento_evaluacion_{idx}', None) or '',
                'criterios_evaluacion': getattr(obj, f'criterios_evaluacion_{idx}', None) or '',
                'agente_evaluador': agentes_list,
                'tiempo_minutos': getattr(obj, f'tiempo_minutos_{idx}', None),
                'recursos_didacticos': getattr(obj, f'recursos_didacticos_{idx}', None) or '',
                'periodo_tiempo_programado': getattr(obj, f'periodo_tiempo_programado_{idx}', None) or '',
                'puntaje': getattr(obj, f'puntaje_{idx}', None),
                'fecha_entrega': fecha_ent.isoformat() if fecha_ent else None,
            })
        return tareas

    def to_internal_value(self, data):
        if not isinstance(data, dict):
            return super().to_internal_value(data)

        mutable = dict(data)
        mutable.pop('numero_encuentro', None)
        mutable.pop('silabo', None)
        mutable.pop('silabo_id', None)

        if 'tareas' in mutable:
            tareas_in = mutable.pop('tareas')
            if not isinstance(tareas_in, list) or not (1 <= len(tareas_in) <= 4):
                raise serializers.ValidationError(
                    {'tareas': 'Debe proporcionar entre 1 y 4 tareas en el arreglo `tareas`.'}
                )
            for idx in range(1, 5):
                if idx <= len(tareas_in):
                    item = tareas_in[idx - 1]
                    if not isinstance(item, dict):
                        raise serializers.ValidationError(
                            {'tareas': f'La tarea #{idx} debe ser un objeto JSON válido.'}
                        )
                    for base in self._TAREA_BASES:
                        if base in item:
                            mutable[f'{base}_{idx}'] = item[base]
                        elif f'{base}_{idx}' in item:
                            mutable[f'{base}_{idx}'] = item[f'{base}_{idx}']
                else:
                    for base in self._TAREA_BASES:
                        mutable[f'{base}_{idx}'] = [] if base == 'agente_evaluador' else None

        # Normalizar cadenas vacías en campos opcionales de tareas 2..4 a None
        for idx in (2, 3, 4):
            for base in self._TAREA_BASES:
                key = f'{base}_{idx}'
                if key in mutable and mutable[key] == '':
                    mutable[key] = [] if base == 'agente_evaluador' else None

        return super().to_internal_value(mutable)


class ProyectoExamenSerializer(serializers.ModelSerializer):
    """Serializador de lectura para Proyecto de Examen con enlaces de descarga."""

    asignacion_plan_id = serializers.ReadOnlyField(source='asignacion_plan.id')
    silabo_id = serializers.ReadOnlyField(source='silabo.id')
    items = serializers.JSONField(source='items_json', read_only=True)
    paginas_estimadas = serializers.FloatField(read_only=True)
    download_proyecto_url = serializers.SerializerMethodField()
    download_estudiante_url = serializers.SerializerMethodField()

    class Meta:
        model = ProyectoExamen
        fields = [
            'id',
            'asignacion_plan_id',
            'silabo_id',
            'numero_evaluacion',
            'encuentro',
            'periodo_corte',
            'fecha',
            'anio_lectivo',
            'trimestre',
            'codigo_grupo',
            'carrera_texto',
            'modalidad',
            'tipo_examen',
            'municipio',
            'items',
            'puntaje_total',
            'paginas_estimadas',
            'hojas_objetivo_ia',
            'creado_el',
            'actualizado_el',
            'download_proyecto_url',
            'download_estudiante_url',
        ]
        read_only_fields = fields

    def get_download_proyecto_url(self, obj):
        return reverse('planeacion_api:api_descargar_proyecto_examen', kwargs={'examen_id': obj.id})

    def get_download_estudiante_url(self, obj):
        return reverse('planeacion_api:api_descargar_examen_estudiante', kwargs={'examen_id': obj.id})

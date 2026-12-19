from django.shortcuts import get_object_or_404
from rest_framework import permissions, status
from rest_framework.response import Response

from .models import AsignacionPlanEstudio, Guia, ProyectoExamen, Silabo


def _resolve_asignacion(obj):
    """Resuelve la AsignacionPlanEstudio asociada a un recurso de planeación."""
    if isinstance(obj, AsignacionPlanEstudio):
        return obj
    if isinstance(obj, (Silabo, ProyectoExamen)):
        return getattr(obj, 'asignacion_plan', None)
    if isinstance(obj, Guia):
        silabo = getattr(obj, 'silabo', None)
        return getattr(silabo, 'asignacion_plan', None) if silabo else None
    return None


class IsAsignacionOwner(permissions.BasePermission):
    """
    Permite acceso únicamente al docente propietario de la asignación de plan de estudio.
    La app de planeación es estrictamente para uso docente: incluso cuentas staff/superuser
    solo pueden consultar y modificar sus propias asignaciones.
    """

    message = 'No tienes permiso para acceder a esta planeación.'

    def has_object_permission(self, request, view, obj):
        if not (request.user and request.user.is_authenticated):
            return False
        asignacion = _resolve_asignacion(obj)
        return bool(asignacion and asignacion.usuario_id == request.user.id)


def _check_asignacion_owner(request, asignacion, mensaje_prohibido):
    if not asignacion or asignacion.usuario_id != request.user.id:
        return Response({'detail': mensaje_prohibido}, status=status.HTTP_403_FORBIDDEN)
    return None


def get_asignacion_or_error(request, asignacion_id):
    """Obtiene una AsignacionPlanEstudio verificando que pertenezca al docente autenticado."""
    asignacion = get_object_or_404(
        AsignacionPlanEstudio.objects.select_related(
            'usuario',
            'plan_de_estudio',
            'plan_de_estudio__asignatura',
            'plan_de_estudio__carrera',
            'plan_de_estudio__pr',
            'plan_de_estudio__pc',
            'plan_de_estudio__cr',
        ),
        id=asignacion_id,
    )
    err = _check_asignacion_owner(
        request, asignacion, 'No tienes permiso para acceder a esta asignación.'
    )
    if err is not None:
        return None, err
    return asignacion, None


def get_silabo_or_error(request, silabo_id):
    """Obtiene un Sílabo verificando que su asignación pertenezca al docente autenticado."""
    silabo = get_object_or_404(
        Silabo.objects.select_related(
            'asignacion_plan',
            'asignacion_plan__usuario',
            'asignacion_plan__plan_de_estudio',
            'asignacion_plan__plan_de_estudio__asignatura',
            'asignacion_plan__plan_de_estudio__carrera',
            'guia',
        ).prefetch_related('guias'),
        id=silabo_id,
    )
    err = _check_asignacion_owner(
        request, silabo.asignacion_plan, 'No tienes permiso para acceder a este sílabo.'
    )
    if err is not None:
        return None, err
    return silabo, None


def get_guia_or_error(request, guia_id):
    """Obtiene una Guía verificando que su asignación pertenezca al docente autenticado."""
    guia = get_object_or_404(
        Guia.objects.select_related(
            'silabo',
            'silabo__asignacion_plan',
            'silabo__asignacion_plan__usuario',
            'silabo__asignacion_plan__plan_de_estudio',
            'silabo__asignacion_plan__plan_de_estudio__asignatura',
            'silabo__asignacion_plan__plan_de_estudio__carrera',
        ),
        id=guia_id,
    )
    asignacion = guia.silabo.asignacion_plan if guia.silabo else None
    err = _check_asignacion_owner(
        request, asignacion, 'No tienes permiso para acceder a esta guía.'
    )
    if err is not None:
        return None, err
    return guia, None


def get_examen_or_error(request, examen_id):
    """Obtiene un ProyectoExamen verificando que su asignación pertenezca al docente autenticado."""
    examen = get_object_or_404(
        ProyectoExamen.objects.select_related(
            'asignacion_plan',
            'asignacion_plan__usuario',
            'asignacion_plan__plan_de_estudio',
            'asignacion_plan__plan_de_estudio__asignatura',
            'asignacion_plan__plan_de_estudio__carrera',
            'silabo',
        ),
        id=examen_id,
    )
    err = _check_asignacion_owner(
        request, examen.asignacion_plan, 'No tienes permiso para acceder a este proyecto de examen.'
    )
    if err is not None:
        return None, err
    return examen, None

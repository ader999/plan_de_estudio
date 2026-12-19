# API REST de Planeación Académica (Solo Docentes)

Documentación de referencia para conectar clientes móviles y de escritorio al módulo de planeación docente de **PLANEAUML**.

> **Alcance y seguridad**: Esta API está restringida exclusivamente al flujo docente. No expone rutas del panel administrativo (`/admin/`), no permite gestionar catálogos institucionales ni otros docentes, nunca expone `api_key` de modelos de IA y restringe cada asignación, sílabo, guía, examen y descarga al usuario propietario (`asignacion.usuario_id == request.user.id`), incluso cuando la cuenta tiene permisos `staff` o `superuser`.

---

## Base URL y Autenticación

- **Prefijo base**: `/api/planeacion/`
- **Autenticación DRF**: `TokenAuthentication` (y `SessionAuthentication` opcional).
- **Cabecera requerida en endpoints protegidos**:
  ```http
  Authorization: Token <token>
  ```

---

## 1. Autenticación y Perfil Docente

| Método | Ruta | Permiso | Descripción |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/planeacion/auth/login/` | `AllowAny` | Autentica con `username` y `password` (recorta espacios laterales). Devuelve `token`, `user`, `config` y `detail`. |
| `POST` | `/api/planeacion/auth/logout/` | `IsAuthenticated` | Revoca el Token DRF del usuario y cierra la sesión. |
| `GET` | `/api/planeacion/auth/me/` | `IsAuthenticated` | Devuelve `user` (sin flags administrativos), `config` y `google_authorize_url`. |

---

## 2. Catálogos, Recursos y Ranking

| Método | Ruta | Permiso | Descripción |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/planeacion/catalogos/` | `IsAuthenticated` | Devuelve `config`, `silabo_choices`, `guia_choices`, `examen_choices` y `modelos_ia` (solo activos y con `disponible_docentes=True`, sin claves API). |
| `GET` | `/api/planeacion/recursos/` | `IsAuthenticated` | Devuelve URLs de tutoriales (`login_video_url`, `silabo_video_url`, `guia_video_url`) y metadatos `apk_info`. |
| `GET` | `/api/planeacion/ranking/` | `IsAuthenticated` | Ranking de cumplimiento docente en JSON (incluye `resumen`, `mi_posicion`, `docentes`, `cuadro_honor`, `prioridad_seguimiento`). Respeta `mostrar_ranking_docentes` (`403` si está deshabilitado para docentes). |

### Parámetros de consulta en `GET /api/planeacion/ranking/`
- `alcance`: `actual` (defecto, con fallback automático a `todas` si el ciclo actual aún no tiene asignaciones) o `todas`.
- `orden`: `mayor` (defecto) o `menor`.
- `carrera`: ID numérico de carrera.
- `trimestre`: `I`, `II`, `III`, `IV`.
- `trimestre_lectivo`: código `AAAA-T` (ej. `2026-IV`).
- `estado`: `todos`, `cumplido`, `en_progreso`, `pendientes`, `sin_avance`.
- `q`: texto de búsqueda por docente, asignatura, código o carrera.

---

## 3. Asignaciones del Docente (Solo Lectura)

| Método | Ruta | Descripción |
| :--- | :--- | :--- |
| `GET` | `/api/planeacion/asignaciones/` | Lista las asignaciones del docente autenticado con `resumen` y progreso detallado (`estado_planeacion`, bloqueos y banderas `puede_crear_*`). |
| `GET` | `/api/planeacion/asignaciones/<asignacion_id>/` | Detalle de la asignación, `puntajes_por_corte`, `resumen_silabos` y `resumen_examenes` (slots 1..3). |
| `GET` | `/api/planeacion/asignaciones/<asignacion_id>/planeacion/` | Equivalente JSON de `ver_planeacion`: encuentros `1..11` con `silabo`, `guia`, `examen` y banderas de avance. |
| `GET` | `/api/planeacion/asignaciones/<asignacion_id>/contexto-silabo/` | Próximo encuentro disponible, bloqueo por examen pendiente, `previous_scores`, `mostrar_ia` y sugerencias curriculares. |
| `GET` | `/api/planeacion/asignaciones/<asignacion_id>/contexto-guia/` | Sílabo pendiente de guía (o `?silabo_id=<id>`), `max_guias`, `previous_scores` y valores sugeridos. |
| `GET` | `/api/planeacion/asignaciones/<asignacion_id>/contexto-examen/` | Evaluación desbloqueada (o `?evaluacion=1|2|3`), `puntaje_info` restante del corte y valores iniciales. |

### Filtros en `GET /api/planeacion/asignaciones/`
- `estado`: `todas` (defecto), `pendientes`, `completadas`.
- `trimestre_lectivo`: código `AAAA-T`.
- `codigo`: código exacto (case-insensitive) del plan de estudio.
- `con_silabos`: `true` o `1` para listar solo asignaciones con al menos un sílabo.
- `search`: búsqueda por asignatura, código o carrera.

---

## 4. Sílabos

| Método | Ruta | Descripción |
| :--- | :--- | :--- |
| `GET` | `/api/planeacion/asignaciones/<asignacion_id>/silabos/` | Lista todos los sílabos de la asignación ordenados por encuentro. |
| `POST` | `/api/planeacion/asignaciones/<asignacion_id>/silabos/` | Crea un nuevo sílabo (por defecto para el siguiente encuentro pendiente). Valida duplicados (`ENCUENTRO_DUPLICADO`) y bloqueo secuencial por examen (`EXAMEN_PENDIENTE`). |
| `GET` | `/api/planeacion/silabos/<silabo_id>/` | Obtiene el detalle del sílabo y `previous_scores` (excluyendo al propio sílabo). |
| `PUT` / `PATCH` | `/api/planeacion/silabos/<silabo_id>/` | Actualiza el sílabo preservando `asignacion_plan`, `encuentros` y `codigo`. |

### Notas del payload de Sílabo
- Los campos `MultiSelectField` (`tipo_tercer_momento`, `eje_transversal`, `tecnica_evaluacion`, `tipo_evaluacion`, `agente_evaluador`) aceptan y retornan **arreglos JSON de cadenas** (máximo 2 elementos).
- `sin_evaluacion_dinamica: true` (write-only) rellena automáticamente los campos de evaluación dinámica con `"No se realizará evaluación en clase"`, arreglos vacíos y puntaje `0`.

---

## 5. Guías de Estudio Independiente

| Método | Ruta | Descripción |
| :--- | :--- | :--- |
| `GET` | `/api/planeacion/asignaciones/<asignacion_id>/guias/` | Lista todas las guías de la asignación ordenadas por `numero_encuentro`. |
| `GET` | `/api/planeacion/silabos/<silabo_id>/guia/` | Obtiene la guía asociada a un sílabo (`404` si aún no existe). |
| `POST` | `/api/planeacion/silabos/<silabo_id>/guia/` | Crea la guía para el sílabo (rechaza `GUIA_EXISTENTE` o `ENCUENTRO_SIN_GUIA` si `encuentros > max_encuentros_guia`). Sincroniza enlace bilateral y contador, y dispara envío asíncrono a Google Classroom. |
| `GET` | `/api/planeacion/guias/<guia_id>/` | Obtiene el detalle de la guía y `previous_scores` (excluyendo la propia guía). |
| `PUT` / `PATCH` | `/api/planeacion/guias/<guia_id>/` | Actualiza la guía (incluyendo guías históricas del encuentro 11 existentes). |

### Formatos de entrada soportados en Guías
1. **Campos planos**: `tipo_objetivo_1..4`, `objetivo_aprendizaje_1..4`, etc. (las cadenas vacías `""` en campos opcionales de tareas 2..4 se normalizan a `None`).
2. **Arreglo estructurado `tareas`** (1 a 4 objetos): cada objeto con `tipo_objetivo`, `objetivo_aprendizaje`, `contenido_tematico`, `actividad_aprendizaje`, `tecnica_evaluacion`, `tipo_evaluacion`, `instrumento_evaluacion`, `criterios_evaluacion`, `agente_evaluador` (lista), `tiempo_minutos`, `recursos_didacticos`, `periodo_tiempo_programado`, `puntaje` y `fecha_entrega`.

---

## 6. Proyectos de Examen

| Método | Ruta | Descripción |
| :--- | :--- | :--- |
| `GET` | `/api/planeacion/asignaciones/<asignacion_id>/examenes/` | Retorna `estado_examenes` y los 3 `slots` (`1` en E4, `2` en E8, `3` en E11) con `puntaje_info`. |
| `POST` | `/api/planeacion/asignaciones/<asignacion_id>/examenes/` | Crea un Proyecto de Examen validando desbloqueo (`EXAMEN_BLOQUEADO`), puntaje exacto del corte (`100 - acumulado`, o `SIN_PUNTAJE_DISPONIBLE`) y extensión > 2.0 páginas. |
| `GET` | `/api/planeacion/examenes/<examen_id>/` | Detalle del examen, `puntaje_info` y `estimacion`. |
| `PUT` / `PATCH` | `/api/planeacion/examenes/<examen_id>/` | Actualiza el examen revalidando apartados, puntaje exacto y extensión > 2.0 páginas. |
| `POST` | `/api/planeacion/examenes/estimar/` | Estimador en vivo de páginas/líneas y validación contra `puntaje_requerido` o `(asignacion_id, numero_evaluacion)`. |

---

## 7. Generación Asistida con IA

| Método | Ruta | Body esperado |
| :--- | :--- | :--- |
| `POST` | `/api/planeacion/ia/generar-silabo/` | `{"asignacion_id": int, "encuentro": int?, "modelo": str?}` |
| `POST` | `/api/planeacion/ia/generar-guia/` | `{"silabo_id": int?, "asignacion_id": int?, "encuentro": int?, "numero_actividades": 1..4?, "modelo": str?}` |
| `POST` | `/api/planeacion/ia/generar-examen/` | `{"asignacion_id": int, "numero_evaluacion": 1..3, "numero_hojas": 4..8?, "modelo": str?}` |

- `modelo` acepta el `id` (como cadena) de un `ModeloIAConfig` activo con `disponible_docentes=True`, o bien los nombres legados `'google'`, `'openai'` y `'deepseek'`. Cualquier modelo inactivo o exclusivo de administración devuelve `HTTP 400`.

---

## 8. Descargas Oficiales

Todas validan propiedad del docente autenticado (`403` si pertenece a otro usuario, `404` si no hay datos o falta el archivo):

| Método | Ruta | Formato |
| :--- | :--- | :--- |
| `GET` | `/api/planeacion/asignaciones/<asignacion_id>/descargar/excel/` | `.xlsx` oficial (`plantilla_original.xlsx`) |
| `GET` | `/api/planeacion/asignaciones/<asignacion_id>/descargar/secuencia-didactica/` | `.docx` Secuencia Didáctica |
| `GET` | `/api/planeacion/asignaciones/<asignacion_id>/descargar/plan-tematico/` | Archivo adjunto de Plan Temático (`403` si `permitir_descarga_plan_tematico=False`) |
| `GET` | `/api/planeacion/asignaciones/<asignacion_id>/descargar/documento-adjunto/` | Documento adjunto del plan de estudio |
| `GET` | `/api/planeacion/examenes/<examen_id>/descargar/proyecto/` | `.docx` Proyecto de Examen (horizontal) |
| `GET` | `/api/planeacion/examenes/<examen_id>/descargar/estudiante/` | `.docx` Examen para Estudiante (vertical) |

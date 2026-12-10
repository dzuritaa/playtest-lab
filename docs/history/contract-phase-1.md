> **Historical archive (gtc-web):** This document was written in Spanish during the original development of Playtest Lab inside `gtc-web`. It is preserved for historical context only and references files, settings modules, migrations, and commands that do not exist in standalone Playtest Lab. For current documentation, see [docs/architecture.md](../architecture.md), [docs/operations.md](../operations.md), [docs/versioning.md](../versioning.md), and [docs/adding-an-adapter.md](../adding-an-adapter.md).

# Playtest Lab: contrato del piloto, fase 1

> Estado: contrato v1.0 y receptor E3 validados en local; instrumentación pendiente · Responsable de producto/administración: David Zurita · Revisado: 2026-10-31 · Fuentes: alcance acordado del piloto, GTC `8bb9571e5d39ff0d32398d8d6064f977fdf53657` como base y The Awakening `ae38ec0b6800ab267f2720c2addfe48f1e053285`

Especificación para implementar E2–E4 sin volver a decidir qué significa una partida, una acción o su duración. El alcance es interno: menos de 10 testers, acceso privado por proyecto y seis meses de conservación. El foco es gameplay y decisiones del jugador. Este directorio contiene ejemplos y herramientas offline; no registra partidas humanas ni habilita un endpoint.

**Avance E2–E5:** [configuración, receptor, integración y revisión privados implementados en local](playtests-phases-e2-e7.md), con recepción apagada por defecto. [Validación runtime compartida](../../apps/playtests/contract.py) evita diferencias con el checker. La validación histórica E1 se conserva abajo; el origen real del iframe y el piloto siguen pendientes de E7.

El contrato se mantiene aquí para que pueda versionarse con el receptor. La documentación general de GTC enlaza este archivo. No moverlo a la carpeta `Documentation/` excluida de Git.

## Artefactos y validación

- [Esquema JSON Schema 2020-12](../../contracts/playtests/v1/batch.schema.json): estructura común y adaptador `awakening-1`, propiedades cerradas.
- [Adaptador `awakening-2`](awakening-2.md) (2026-11-12): The Awakening 0.4.0, ruleset `alignment-3`, con las acciones `scatter` y `silence`.
- [Adaptador `awakening-3`](awakening-3.md) (2026-11-21): amenazas y respuestas, fotos anuales, velocidad y cierre voluntario; build 0.6.0 con `alignment-4`.
- [Adaptador `awakening-4`](awakening-4.md) (2026-11-21): talentos, bury/restore, opciones al aparecer amenazas y sellos en fotos anuales; build 0.7.0 con `alignment-5`.
- [Adaptador `awakening-6`](awakening-6.md) (2026-11-23): Madness regional, sitios acelerados y respiros tras resolver amenazas; build 0.9.0 con `alignment-7`.
- [Adaptador `awakening-5`](awakening-5.md) (2026-11-22): remates invocados, rito detenido y rendimientos por talento; build 0.8.0 con `alignment-6`.
- [Límites iniciales](../../contracts/playtests/v1/limits.json): fuente de constantes del contrato; requieren ensayo integrado antes de producción.
- [Manifest de fixtures](../../contracts/playtests/v1/fixtures/manifest.json): lotes válidos, entradas históricas incompatibles y resultados esperados.
- [Mediciones reproducibles](../../contracts/playtests/v1/measurements.json) y [captura del motor](../../contracts/playtests/evidence/awakening-probe.json).
- [Validador offline](../../contracts/playtests/validate.py): llama a la validación runtime compartida para esquema, límites y reglas dentro de un lote. Las garantías transaccionales del receptor se prueban por separado en E3.

Desde la raíz de `gtc-web`, tanto en Bash como PowerShell:

```text
uv run --script contracts/playtests/validate.py --self-test
uv run --script contracts/playtests/validate.py --json contracts/playtests/v1/fixtures/new-run.json
uv run --script contracts/playtests/validate.py --help
```

`uv` prepara una dependencia de desarrollo aislada, `jsonschema==4.23.0`; no modifica requirements ni requiere variables de Django. Códigos de salida: `0` válido, `1` entrada rechazada o verificación fallida, `2` uso/dependencia incorrectos. El checker lee archivos y no escribe datos ni llama proveedores. `--json` emite resultados estructurados, sin imprimir los payloads.

## Identidad, acceso y almacenamiento

Decisión técnica para E2: reutilizar `alumni.Studio` y `alumni.Project`. Crear `PlaytestProject` con relación uno a uno protegida (`PROTECT`) al proyecto; estado habilitado/archivado y asignaciones propias (`PlaytestMembership`). No cambiar la condición de egresado del directorio público.

David administra equipos, proyectos, builds, rondas y asignaciones desde admin. La pertenencia al estudio no concede permisos del Lab. Operador autorizado administra; lector asignado consulta/descarga; revisor asignado consulta y registra decisiones. Verificar cuenta activa y permiso en cada consulta, descarga y mutación, incluyendo admin. No usar únicamente los grupos globales de Django como prueba de acceso a un juego.

El borrado de un `Project`/`Studio` vinculado queda protegido; el editor y admin muestran archivo/cierre como alternativa, sin 500 ni pérdida de historial. La baja de cuenta desactiva sus asignaciones y permite reasignar responsabilidad; no borra datos de otros miembros. Verificar este impacto antes de aplicar E2.

Modelo mínimo: `PlaytestProject → Build → Round → Run → Session/Event/BatchReceipt`, más tester por proyecto+ronda y decisión por ronda. Nombres de clases salvo `PlaytestProject`/`PlaytestMembership` son orientativos. Los identificadores públicos son UUIDv4; los PK existentes del portafolio no se exponen como credenciales.

- Una ronda fija juego, build, adaptador, reglas, ventana de recepción y pregunta de diseño. La build es un identificador inmutable asociado al commit/exportación; cambiar la build exige otra ronda.
- El `collection_id` es público, aleatorio y revocable, asociado por el servidor a una única ronda y build. No da lectura ni demuestra autenticidad humana. Validar los `build_id`/`round_id` del cuerpo contra esa asociación.
- `tester_id` aleatorio se crea tras aceptar, se guarda por proyecto+ronda y relaciona sus partidas en ese almacenamiento/origen. Sin nombre, correo, fingerprinting ni seguimiento entre rondas/dispositivos. No equivale a persona única verificada.
- `run_id` se crea al iniciar, se mantiene al guardar/reanudar y nunca se deriva de seed. Una nueva partida genera otro ID. `session_id` cambia al abrir/reanudar una instancia de captura; cada lote contiene una sola sesión.
- `event_id` y `sequence` se asignan al capturar. Secuencia global de partida, empezando en 1, persistida antes de publicar eventos. Guardar y reanudar no la reinicia. `batch_id` identifica contenido inmutable durante sus reintentos.
- La primera recepción puede ser de un lote posterior al inicio. Guardar cobertura provisional con huecos; no inventar dificultad o primeras elecciones hasta recibir los eventos correspondientes. La identidad de tester, build, ronda y cobertura no puede cambiar entre lotes de una misma partida.

## Qué registrar y dónde capturarlo

`schema_version = "1.0"`, `adapter = "awakening-1"`, `participation_version = "playtests-v1"`. El jugador puede jugar sin aceptar. Registrar únicamente después de aceptar; la versión enviada no prueba que una persona real haya aceptado. El cliente debe detener captura/envíos y retirar pendientes al revocar participación. Los datos ya recibidos requieren gestión explícita del operador.

| Evento | Definición y punto de captura en el juego |
|---|---|
| `run_started` | Tras confirmar dificultad y crear estado en `main.begin`. Secuencia 1, mes 0, fase `placing`, reloj cero. Incluye dificultad, seed y ruleset; aceptar antes de iniciar evita perder el comienzo. |
| `capture_started` | Alternativa de secuencia 1 al aceptar durante una partida anterior. `coverage=partial`, reloj cero de observación, dificultad/seed/ruleset actuales y mes actual. No implica que sea el comienzo real de la partida. |
| `session_started` | Inicio/reanudación de captura en esa sesión, con reloj cero y modo `new`, `resume` o `partial`. No es un reinicio de partida. |
| `starting_region_selected` | Solo al aceptar `place_starting_foothold`, mes 0. La fase pasa de `placing` a `playing` en este evento. Abrir/ver un panel regional no es elegir región inicial. |
| `action_performed` | Solo tras `perform_action.ok`, con acción, región y gasto efectivo. La primera acción aceptada de una partida completa es su primer poder. La colocación inicial, doctrina y rito final se muestran por separado. |
| `doctrine_selected` | Tras `choose_specialization.ok`; doctrina permanente y gasto efectivo. No inferirla del primer poder. |
| `awakening_started` | Tras `start_awakening.ok`; gasto del rito y paso de `alignment` a `awakening`. No duplicar su gasto en otro evento. |
| `phase_changed` | Transición de simulación `playing → alignment`, con `from_phase` y fase nueva en el evento. Si aparece otra transición de fase, revisar el adaptador; no extraerla del texto del log. |
| `checkpoint_reached` | `tutorial_completed` al aceptar `complete_tutorial`, si ocurre en una partida capturada; `first_site_ready` al primer sitio preparado real, con región. Solo la primera vez por partida. Un tutorial ya completado antes no genera un evento retroactivo. |
| `time_checkpoint` | Contadores periódicos y al cambiar foco/visibilidad/menú o guardar. No representa una acción del jugador. |
| `capture_gap` | Cobertura perdida por almacenamiento/cola/conflicto/tiempo desconocido; cantidad de eventos perdida cuando se conoce, `null` en otro caso. Nunca usar cero para representar desconocido. |
| `run_finished` | `won/awakened`, `lost/world_awareness` o `lost/deadline`, al cambiar el estado real; fase `ended`. Deadline corresponde al mes 224 en este ruleset. No copiar texto libre de `resultReason` como contrato. |
| `run_abandoned` | Solo por abandono explícito o reemplazo de una partida aún no terminada; fase `ended`. Antes de `main.abandon` o de sustituir un guardado, conservar el evento y la cola antigua. Cierre, silencio o corte de red no son abandono. |

No se registran pulsaciones, movimientos del mouse ni frames. Los intentos rechazados y paneles inspeccionados quedan fuera de v1.0; si una ronda necesita investigarlos, se agrega una extensión versionada. El primer poder es desconocido si el historial anterior a la captura es parcial, aunque se vea una acción nueva.

Los campos de seed se limitan a 64 caracteres en el adaptador. La UI de E4 debe advertir que la seed se envía y no debe contener datos personales. Si una seed antigua excede el límite, permitir jugar/exportar localmente y explicar la incompatibilidad de captura; no truncarla y atribuirle otra seed en silencio.

### Gastos y progreso

**Rulesets admitidos (2026-11-02):** `alignment-1` (The Awakening 0.2.0) y `alignment-2` (0.3.0: mantenimiento de sitios, ocultamiento con precio según awareness y presión sobre sitios durante la alineación). El adaptador sigue siendo `awakening-1` porque acciones, regiones, doctrinas y eventos no cambian. Cada build registra su ruleset (`0005_playtestbuild_ruleset_alignment_2`); no comparar rondas de rulesets distintos como una misma población. El receptor rechaza con `422 unsupported_version` un `run_started`/`capture_started` cuyo ruleset difiera del de su build. El registro de versiones del juego está en `cd-the_awekening/docs/playtests/versiones.md`.

Las acciones válidas de `awakening-1` son las 12 de `GameData.ACTION_IDS` hasta 0.3.6 (`awakening-2` agrega `scatter` y `silence`); dificultad `easy/normal/hard`; las ocho regiones y tres doctrinas están fijadas en el esquema. Cualquier cambio exige revisar el adaptador, no aceptar IDs arbitrarios.

`spent` contiene influencia, dread y seguidores **consumidos**, todos no negativos. Usar diferencias de los contadores de gasto del motor para operaciones aceptadas: `influenceSpent`, `dreadSpent`, `sacrificed`. Esto distingue consumo de ganancias simultáneas. Incluye doctrina y rito final, no solo `perform_action`. No tomar el costo genérico de la UI: el costo de sitios, amenazas y manifestaciones depende del estado/doctrina.

El resultado y la dificultad contextualizan decisiones y recorrido; no se prioriza tasa de victoria como objetivo del Lab. Las fases medibles son `placing`, `playing`, `alignment`, `awakening`; `ended` es terminal y no acumula tiempo de juego. El ritmo/claridad de los menús previos a crear una partida queda fuera de v1.0.

## Reloj, reanudación y cobertura

Cada evento tiene contadores **acumulados de su sesión**, en milisegundos: `elapsed_ms = simulation_ms + planning_ms + background_ms + excluded_ms`. El reloj nunca retrocede; varias acciones instantáneas pueden compartir tiempo. Secuencia global ordena eventos; el reloj es local a la sesión y no se usa para ordenar sesiones.

- `simulation_ms`: partida visible/en primer plano, activa, con simulación realmente avanzando. Usar las mismas condiciones que `_process` (`_holds`, pantalla, estado y velocidad), sin reutilizar `_elapsed`: ese acumulador se reinicia y depende de la velocidad.
- `planning_ms`: partida visible/en primer plano pero simulación detenida; incluye guía, doctrina, menú y pausa voluntaria mientras sigue abierta la partida. Cuenta dentro del tiempo de juego, sin asegurar que el jugador esté pensando.
- `background_ms`: aplicación sin foco o página oculta, independientemente de que `state.speed` sea cero. No suma duración de juego. Escuchar visibilidad web y foco por separado; volver al foco no convierte el intervalo anterior en planificación.
- `excluded_ms`: tiempo observado fuera de la pantalla de partida o después de terminar. No suma duración. Si se suspende/termina la captura, no es necesario continuar midiendo después del resultado.

Duración observada de juego = simulación + planificación. El tiempo entre cierres de aplicación no se suma a ninguna sesión. Persistir contadores cada cinco segundos y en transiciones; emitir checkpoint cada veinte segundos. En reanudación, crear sesión nueva con cero; sumar diferencias/checkpoints por sesión, nunca sumar cada acumulado repetidamente. Para medir etapas, atribuir la diferencia hasta una transición a la fase anterior; el instante de transición inicia la fase nueva. Los cambios de fase implícitos de región, rito y resultado sustituyen un `phase_changed` adicional.

Si el equipo se suspende, el navegador no informa visibilidad o un cierre abrupto pierde el último tramo, no completarlo con tiempo calendario: emitir gap/mostrar cobertura observada. No interpretar ausencia de checkpoint final como cero ni como abandono. Si faltan secuencias, no atribuir una duración exacta a una fase atravesada durante ese hueco.

Guardar identificadores, reloj y secuencia junto con el guardado; cola y registros de partidas previas sobreviven a un nuevo juego. La migración de E4 agrega metadatos de captura al sobre del guardado sin cambiar reglas del estado ni descartar saves v2 válidos. Los saves actuales no contienen identidad/tiempo: al aceptar durante uno, usar `capture_started`, cobertura parcial y reloj cero; no reutilizar los últimos 100 logs como recorrido completo.

**Varias pestañas:** admitir una única instancia de captura por partida y almacenamiento. E4 debe usar un bloqueo de propietario con renovación y recuperación ante cierre. Una segunda pestaña puede jugar con aviso de captura detenida; no continuar la misma secuencia en paralelo. Si el mecanismo local falla, el servidor rechaza colisión de secuencia/ID con contenido distinto y no mezcla sesiones. Probar pérdida de bloqueo, cierre abrupto y reapertura; no prometer bloqueo entre dispositivos ni builds que no compartan almacenamiento.

**Build nueva:** la cola pendiente conserva su build/ronda original. Reanudar bajo otra build no mezcla eventos con el run anterior: cierra la sesión de captura conocida sin inventar un resultado y, si se acepta participar en la nueva ronda, abre una captura parcial con nuevo run/tester de esa ronda. No se promete continuidad analítica entre builds en v1.0.

## Recepción y errores para E3

Ruta prevista `POST /api/playtests/v1/batches/`. HTTPS, `Content-Type: application/json`, sin cookies de cuenta GTC. El cliente envía exactamente el cuerpo del esquema, sin credenciales de lectura. El servidor valida primero bytes/JSON/límites, luego asociación y permisos de recepción, y finalmente escribe lote y eventos en una transacción.

Responder `201` en nueva recepción y `200` en repetición idéntica, con `receipt_id`, `batch_id`, `accepted_events` y `run_expires_at` UTC. La recepción repetida devuelve el recibo original; `accepted_events` es el conteo de eventos nuevos de esa recepción original, no un incremento en cada reintento. Si un evento ya estaba en otro lote idéntico, no se vuelve a contar. No confirmar antes del commit. Un cliente no calcula totales contando confirmaciones.

El campo opcional `comment` contiene `comment_id` y texto de hasta 1.000 caracteres; máximo diez comentarios por partida. Se deduplica por proyecto+run+comment_id con las mismas reglas de conflicto. Para comentar después del final, crear otro lote con el evento final ya confirmado y el comentario nuevo: el evento no se vuelve a contar ni altera su reloj. El recibo incluye `accepted_comment` para confirmar ese comentario. Escapar texto en las vistas y no evaluarlo como instrucciones; nunca pedir datos personales. Comentario, eventos y recibo se escriben en la misma transacción y vencen con la partida.

Idempotencia por proyecto+batch y proyecto+run+event, con unicidad adicional proyecto+run+secuencia. Comparar contenido normalizado en servidor: objetos ordenados por clave, números enteros equivalentes (`1` y `1.0`) normalizados a entero, UTF-8 y sin espacios; claves duplicadas y números no finitos se rechazan antes. Mantener IDs y contenido de eventos en reintentos. Una colisión de ID o secuencia con contenido distinto rechaza todo el lote; no sobreescribe ni acepta parcialmente. Probar carreras en PostgreSQL en E3; el checker offline no acredita esa garantía.

El servidor también valida invariantes entre lotes: identidad/build/ronda/cobertura inmutables, secuencia y relojes consistentes dentro de cada sesión, un solo resultado terminal y ausencia de acciones nuevas posteriores a él. Los reintentos de eventos anteriores y comentarios finales siguen permitidos dentro de las ventanas. Con huecos de secuencia, conservar evidencia provisional sin inventar transiciones; revalidar al llegar lo pendiente. El orden de llegada HTTP no decide el orden del juego ni convierte dos sesiones simultáneas en una sola.

| HTTP / código | Comportamiento del cliente |
|---|---|
| `400 invalid_json` | No reintentar automáticamente el mismo cuerpo; conservar diagnóstico sin datos personales. |
| `413 payload_too_large` | Dividir antes de envío; si ya se intentó, crear nuevos IDs de lote manteniendo IDs de eventos. |
| `415 unsupported_media_type` | Corregir integración; no insistir. |
| `422 schema_invalid/unsupported_version` | No reintentar el lote incompatible; permitir exportación y avisar cobertura. |
| `404 collection_unavailable` | No revelar existencia de otros proyectos. Detener nuevos envíos a esa colección. |
| `403 origin_denied` | Corregir el origen exacto y su asignación a la ronda; no reintentar con otro origen inventado. |
| `409 content_conflict/session_conflict` | Conservar copia local, detener la rama de captura conflictiva y no sobrescribir. |
| `410 collection_closed/run_expired` | No recrear datos ni reintentar; retirar pendientes afectados según política informada. |
| `429 quota_exceeded` | Respetar `Retry-After`; conservar pendientes dentro de sus límites/TTL. |
| `503 collection_paused` o fallo de red/servidor | Reintentar con espera creciente y variación aleatoria, respetando `Retry-After`. |

Los errores incluirán código estable y, si corresponde, campo/cantidad permitida; nunca reflejar el contenido completo. Lectura/descarga usan login, asignación por proyecto y permisos propios en rutas privadas. CORS se limita al origen comprobado de la build; verificar preflight y POST desde itch.io. La excepción de CSRF, si hace falta para este endpoint sin cookies, es local al receptor y no modifica las demás vistas de GTC.

## Límites iniciales y ventanas

Constantes en `limits.json`; los límites del esquema y del checker deben coincidir. Son un presupuesto conservador del piloto sustentado por un replay, **no una capacidad de Railway comprobada**. Ajustarlos requiere medir en E4/E6 y actualizar contrato, fixtures y versión si se rompe compatibilidad.

| Límite | Valor inicial y aplicación |
|---|---|
| Cuerpo / evento | 64 KiB por petición sin compresión; 2 KiB por evento normalizado. Leer con cota; rechazar Content-Encoding comprimido en v1. |
| JSON / lote | Profundidad 12; 1–64 eventos; dividir en cliente por bytes y cantidad. |
| Frecuencia normal | Emitir cada 20 s o 32 eventos; intentar pronto inicio/final, con separación mínima de 5 s entre nuevos lotes salvo final. No enviar por frame. |
| Reintentos | Espera de 1 s hasta 120 s, con variación ±20%; respetar límites y `Retry-After`. Una sola petición en vuelo por cliente. |
| Cola local | 5.000 eventos o 8 MiB, el primero que se alcance; TTL de siete días desde captura. Señalar pérdida y gap; nunca descartar sin indicarlo. |
| Partida / sesión | 20.000 eventos por partida y 64 sesiones; contador de sesión máximo siete días. Ante una interrupción mayor, cerrar observación conocida y crear otra sesión con cobertura explícita. |
| Tasa de recepción | 12 peticiones/min por run (incluidos reintentos), 120/min por proyecto y 240/min global; ráfaga máxima de 6 por run. La cuota por IP es secundaria y debe considerar testers detrás del mismo NAT. |
| Cuota de proyecto | 50.000 eventos o 128 MiB de payload nuevo por día UTC; 500.000 eventos o 1 GiB de payload retenido. Reintentos idénticos no consumen cuota de eventos/bytes nuevos, pero sí tasa de peticiones. |
| Recibos (concretado en E3) | Máximo 2.000 por partida; cada recibo nuevo cuenta 256 bytes estimados además del payload nuevo. Acota lotes distintos con eventos ya recibidos, sin cobrar dos veces el mismo recibo. |
| Consulta | Páginas de 50 partidas/eventos, máximo 100; filtros de juego/build/ronda obligatorios antes de agregar. Exportaciones de ronda acotadas/por lotes; no cargar todo el historial en RAM. |
| Ventana de ronda | Hasta 30 días desde apertura, fijada al habilitar. Se puede cerrar antes; no extender ni reabrir. Para continuar, crear otra ronda. Aceptar pendientes hasta siete días después del cierre; luego `410`. |

Resolver límites de solicitudes en el borde y en la aplicación antes de exposición; la caché SQL existente no acredita protección ante saturación. Contabilizar bytes como payload compacto sin duplicar eventos/lotes idénticos; medir por separado el tamaño real de PostgreSQL e índices. La cuota de payload no es una promesa de tamaño de disco.

La ventana máxima de recepción de 37 días es menor que la retención. Permite eliminar datos de una partida vencida sin una lista eterna de IDs de tester: a los seis meses su ronda ya rechaza cualquier lote, aunque el payload haya sido purgado. Conservar solo metadatos no personales de la ronda (ID, ventana, estado, build). Un ID de colección desconocido o eliminado también rechaza. No ampliar retrospectivamente esa ventana: rompería esta garantía y requiere otro mecanismo de expiración.

## Retención, notas y respaldos

Seis meses calendario desde la **primera recepción de la partida**, incluso si llegó un lote fuera de orden. Fijar `expires_at` una sola vez con fecha del servidor; si el día no existe en el mes destino, usar su último día. El reloj del cliente, reanudaciones, comentarios y reintentos no extienden el plazo. Excluir datos vencidos de lectura/exportación de inmediato y purgar físicamente en mantenimiento acotado, con diagnóstico si queda pendiente.

Eliminar eventos, sesiones detalladas, reportes, cuerpos/recibos vinculados y comentarios al vencer su partida; eliminar la identidad del tester cuando no queden partidas vigentes de esa ronda que la necesiten. No recrear datos al reintentar. Decisiones de diseño separadas pueden conservar pregunta, observaciones generales y conclusión, sin copiar payloads ni mantener IDs de tester; desvincular referencias a evidencia borrada mostrando «evidencia vencida».

La exportación local conserva sus propios datos: informar que el operador gestiona esas copias. E6 comprobó dump/restauración con datos sintéticos y documentó la política de copias; aplicar vencimientos antes de volver a servir una restauración. La caducidad efectiva en el proveedor sigue siendo un requisito antes de E7. No afirmar eliminación de backups antiguos sin verificar su política. No habilitar el piloto real hasta probar purga y definir el tratamiento operativo de copias.

## Evidencia de fase 1 y límites de su validación

GTC: `check` sin incidencias, `makemigrations --check --dry-run` sin cambios y **37 pruebas de alumni aprobadas** usando SQLite en memoria y proveedores de test. No se ejecutó la suite completa ni ensayos de concurrencia PostgreSQL en esta fase; quedan en E2/E3 según su alcance.

Juego: **15 pruebas Godot aprobadas**, incluyendo los nueve replays de referencia y guardados. La [sonda reproducible](../../contracts/playtests/evidence/probe_awakening.gd) ejecutó el motor sin abrir guardados personales, verificó guardado/recarga en memoria al mes 100 y exportó una partida ganada. Los 118 comandos aceptados y gastos provienen del motor actual. Se conservan reporte y save reales generados por ese replay, sin usuarios humanos ni telemetría nueva.

Para repetir la sonda, después del import de Godot, con rutas absolutas ajustadas al checkout:

```text
godot --headless --path "/ruta/cd-the_awekening/godot" --script "/ruta/gtc-web/contracts/playtests/evidence/probe_awakening.gd"
```

La salida `PLAYTEST_PROBE=` es JSON de evidencia. No usar esta sonda para medir tiempo humano: las duraciones de los fixtures son **sintéticas**. La suite comprueba once lotes válidos, rechazo de casos incompatibles y los totales de un recorrido de dos sesiones; también concilia el gasto del stream de referencia con el reporte del motor. Los fixtures no acreditan funcionamiento de red, bloqueo de pestañas, reloj web, idempotencia del receptor ni permisos futuros.

El reporte acumulado actual mide 17.373 bytes en JSON compacto; el evento más grande del stream de ejemplo, 345 bytes, y el lote más grande de 32 eventos, 11.314 bytes. Estas medidas justifican el margen inicial de bytes para este replay; no estiman tráfico humano, latencia ni almacenamiento SQL. Detalles y hash en `measurements.json`.

**Estado de salida:** E1 define identidad, métricas, esquema, fixtures, errores, ventanas, límites y criterios para E2–E4. No hay receptor público, migraciones nuevas, cambios al juego, despliegue ni capacidad productiva verificada.


## Integración posterior — E4

El adaptador Godot ya implementa este contrato. [Evidencia sintética E4](../../contracts/playtests/evidence/phase-4/validation-results.json), [streams de comandos](../../contracts/playtests/evidence/phase-4/awakening-streams.json) y [prueba de recepción](../../apps/playtests/test_awakening_adapter.py). El formato v1 no cambió. Reabrir conserva pendientes pero espera renovación de participación antes de enviarlos; desde The Awakening 0.3.1 (2026-11-02) el juego recuerda la respuesta explícita por ronda y dispositivo hasta que el jugador la detiene, sin casillas premarcadas. El arranque/reintento, guardado antiguo, reloj web y escritor único se comprobaron con una exportación release en HTTPS local. Los datos de E1 de arriba siguen siendo la línea base histórica; las verificaciones E4 no acreditan el host de itch.io, un teléfono físico ni despliegue.


## Consulta posterior — E5

La interfaz de revisión usa secuencias y acumulados de sesión del contrato para calcular elecciones, gastos, tiempos y cobertura. Conserva desconocidos y separa tiempo sin fase atribuible ante huecos. [Evidencia E5](../../contracts/playtests/evidence/phase-5/validation-results.json) y [definiciones de los reportes](playtests-phases-e2-e7.md#definiciones-y-límites-del-resumen). No se modificó el payload v1. La exportación histórica E4 emitía menús/guía como excluidos aunque el texto E1 los incluía en planificación. E6 corrige el adaptador para cumplir E1; E5 conserva los contadores recibidos sin reinterpretar datos históricos. Comparar solo builds con la misma política de reloj y abrir una build/ronda nueva para E7.


## Operación posterior — E6

Purga física acotada con simulación predeterminada, presupuesto retenido exacto, observación global sin IDs y diagnóstico privado implementados. No cambia el wire v1 ni los límites de ventana/eventos. La migración `0004` registra el cargo de metadatos de cada recibo (default legado: 256 bytes) y contadores por hora sin payload. [Guía operativa](playtests-phases-e2-e7.md#operación-y-retención--e6) y [evidencia E6](../../contracts/playtests/evidence/phase-6/validation-results.json).

Pruebas locales: nueve clientes, 32 eventos por lote cada 20 s; respuesta p95 de 190,77 ms. Proyecto de 500.000 eventos: exceso rechazado con 429 y resumen autenticado de la imagen final en 4.382,22 ms. Son mediciones locales para un operador; no modifican las cuotas ni prometen capacidad del proveedor. Restauración PostgreSQL sintética comprobada antes de purgar y reabrir; no se configuraron backups, scheduler o borde en Railway. E7 sigue pendiente.

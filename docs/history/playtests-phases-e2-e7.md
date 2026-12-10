> **Historical archive (gtc-web):** This document was written in Spanish during the original development of Playtest Lab inside `gtc-web`. It is preserved for historical context only and references files, settings modules, migrations, and commands that do not exist in standalone Playtest Lab. For current documentation, see [docs/architecture.md](../architecture.md), [docs/operations.md](../operations.md), [docs/versioning.md](../versioning.md), and [docs/adding-an-adapter.md](../adding-an-adapter.md).

# Playtest Lab — configuración, recepción, revisión y operación (E2–E6)

## Actualización 0.9.0 — Awakening v6 (código local, sin desplegar)

El [contrato awakening-6](awakening-6.md) usa
`alignment-7`. Añade `madness`, `madness_dread` y `quickened_sites` en fotos
anuales; `madness_after` solo en manifest/sacrifice; y `grace_months` en cada
resolución de amenaza (positivo solo para counter/silence). Conserva las
métricas v5. Partida, cohorte y export muestran Madness media/máxima de los
valores regionales recibidos, Dread acumulado aproximado por suma de fotos,
máximo de sitios acelerados, cantidad de respiros y meses concedidos. No se
interpolan fotos ni intervalos de protección. La migración aditiva
`0013_awakening_6_alignment_7` amplía las opciones de build sin cambiar datos,
permisos ni recepción. Los fixtures son sintéticos; la emisión real de 0.9.0
se integra en la ola 2 del juego.

## Actualización 0.8.0 — Awakening v5 (código local, sin desplegar)

El [contrato awakening-5](awakening-5.md) usa
`alignment-6`. Añade invocaciones de remates, meses de rito y sus bloqueos,
rendimientos acumulados por talento en fotos anuales, duración requerida del
rito y avance por sacrificio. El Lab conserva las métricas v4 y muestra estos
datos en partida, cohorte y export. Usa el último acumulado por talento y
partida, sin sumar fotos ni interpolar meses ausentes. La migración aditiva
`0012_awakening_5_alignment_6` amplía las opciones de build; no habilita recepción
ni modifica datos históricos. Los fixtures v5 son sintéticos; la emisión real
de 0.8.0 se integra en la ola 2 del juego.

## Actualización 0.7.0 — Awakening v4 (código local, sin desplegar)

El [contrato awakening-4](awakening-4.md) usa
`alignment-5` y reemplaza doctrina por talentos. El Lab resume reparto de ramas,
fotos anuales con sellos sin usar, usos observados de bury/restore y amenazas
acorraladas al aparecer, además de lo que ya resumía v3. Las fotos acumuladas no
se suman a comandos recibidos y una captura parcial no inventa compras anteriores.
La migración aditiva `0011_awakening_4_alignment_5` amplía las opciones de build;
no transforma partidas ni habilita recepción. La emisión real de Unity queda para
la ola 2. Los fixtures v4 son sintéticos y no contienen IDs productivos.


> Estado: E1–E6 desplegadas para QA privada en Railway; E7 con Android y piloto pendientes · Responsable de administración: David Zurita · Revisado: 2026-10-31 · Fuente: modelos, vistas, admin y pruebas de este módulo

Estas entregas permiten configurar juegos, builds, rondas y asignaciones por proyecto, recibir lotes de forma durable, revisar partidas y mantener su retención. Los datos son privados aunque el portafolio del juego esté publicado. El receptor `POST /api/playtests/v1/batches/` está implementado, pero apagado por defecto. La integración de The Awakening, la revisión privada y la operación están comprobadas en local. E7 ya desplegó servidor y mantenimiento en Railway, verificó el receptor HTTPS con datos sintéticos y dejó una build configurada en el draft existente de itch.io. Android físico y el piloto con decisión de gameplay siguen pendientes. Las secciones de verificación E3–E6 conservan el alcance histórico de cada entrega; el estado actual se detalla al final.


## Actualización 2026-11-03 — segundo adaptador y resúmenes

Lane Heroes añade el adaptador `laneheroes-1` y las reglas `prototype-1`, con
contrato y reportes independientes. La migración aditiva `0007` guarda resúmenes
versionados en las partidas; las rondas con resúmenes vigentes consultan estos
datos sin recorrer payloads. La reconstrucción por bloques, su compatibilidad,
conservación y rollback se documentan en el [contrato de Lane Heroes](laneheroes-1.md).
Web y mantenimiento están desplegados con migraciones `0007` y `0008`.
Se reconstruyeron los 45 resúmenes existentes conservando 45 partidas y 1.060
eventos. Una QA nativa HTTPS separada añadió una partida sintética de cinco
eventos; la QA quedó pausada y el piloto humano, en borrador. Salud y readiness
responden 200; mantenimiento/purga registraron éxito después del despliegue.
Suite PostgreSQL final: 668 pruebas. La evidencia operativa está en
`output/playtests-laneheroes/validation-results.json` (ignorada por Git).

El despliegue inicial fue manual desde un snapshot identificado. Los siguientes
despliegues del repositorio deben conservar ambos adaptadores y las migraciones
`0007` y `0008`. Mantener un backend compatible con ambos juegos mientras existan
datos o colas de Lane.

Los encabezados y verificaciones E2–E7 siguientes conservan su fecha histórica.
La copia remota adicional está preparada en `ops/remote_backup.py`; todavía
requiere elegir y configurar el destino y comprobar una restauración desde él.


## Administración

Después de aplicar las migraciones en un entorno de desarrollo/prueba:

1. Entrar a `/admin/` con una cuenta GTC activa y staff que tenga `playtests.manage_playtests`. Un superusuario activo ya tiene ese permiso. Los permisos estándar de modelos del Lab o pertenecer al estudio no bastan para administrarlo. No se asigna este permiso a cuentas reales mediante la migración.
2. Crear el estudio y juego en las secciones existentes del admin si no están registrados; pueden permanecer sin publicar. Para un operador que no sea superusuario, la creación del portafolio requiere también los permisos de `alumni` correspondientes. El permiso del Lab no concede administración del resto de GTC.
3. En **Playtest Lab → Proyectos de Playtest Lab**, vincular el juego. Habilitarlo cuando esté listo para preparar una ronda. Una vez guardada, esa vinculación no se cambia a otro juego.
4. En **Asignaciones de Playtest Lab**, elegir proyecto, cuenta GTC, rol lector/revisor y acceso activo. El jugador que envíe telemetría en fases posteriores no necesitará estas asignaciones ni cuenta GTC. Los lectores/revisores no necesitan ser egresados ni staff.
5. Registrar la build y su commit o identificador de exportación. Proyecto, referencia, adaptador y reglas son inmutables; para cambiar la exportación, crear otra build. En **cambios de esta build** anotar versión, fecha, qué cambió respecto de la build anterior y por qué; se muestra en la ronda y en la lista del proyecto, entra en el export y puede corregirse después.
6. Registrar la ronda con pregunta de diseño, perfil buscado y cierre previsto. Usar la acción **Abrir rondas seleccionadas** para fijar apertura y ventana de hasta 30 días. La recepción permanece pausada por defecto. Pregunta, perfil, build y ventana no se cambian después de abrir.
7. Usar **Cerrar rondas seleccionadas** para anticipar el cierre. No se pueden reabrir ni extender: crear otra ronda. Los metadatos muestran hasta siete días adicionales para pendientes, como exige el contrato de E1.

**Revocar recolección** es definitivo para ese identificador de ronda. Pausar es reversible; revocar no. `PLAYTESTS_COLLECTION_ENABLED` es `false` por defecto, y cada ronda también empieza pausada. La propiedad `accepts_collection` expresa elegibilidad de configuración, no demuestra una recepción persistida.

Antes de abrir una ronda de navegador, guardar **origen HTTPS de la build** sin ruta ni barra final. También debe estar en `PLAYTESTS_ALLOWED_ORIGINS`. La comparación es exacta: no se permiten comodines, `null`, credenciales CORS ni orígenes de otros proyectos. Una ronda ya abierta conserva su origen; si falta o cambia, crear otra. No presuponer cuál es el origen del iframe de itch.io: verificarlo en E4/E7.

Para retirar acceso, desmarcar **acceso activo** de la asignación. Se aplica en la siguiente petición. La baja de cuenta también desactiva sus asignaciones. Para archivar un juego, desmarcar **habilitado** y marcar **archivado**; las personas asignadas pueden seguir consultando sus metadatos. No se ofrece borrado de configuración en el admin.

## Lectura privada de metadatos

Rutas GET/HEAD con login:

- `/playtests/projects/`: proyectos asignados; operadores autorizados ven todos.
- `/playtests/projects/<uuid>/`: metadatos de un proyecto.
- `/playtests/projects/<uuid>/builds/<uuid>/`: una build de ese proyecto.
- `/playtests/projects/<uuid>/rounds/<uuid>/`: una ronda de ese proyecto.
- `/playtests/projects/<uuid>/export/`: JSON adjunto de configuración, acotado a 100 builds y 100 rondas, sin telemetría.

Estas rutas conservan sus respuestas JSON de configuración; la interfaz E5 usa rutas de revisión separadas. Cada vista aplica `PlaytestProject.objects.visible_to(user)` y limita los objetos hijos al proyecto autorizado. Un UUID de otro juego devuelve 404; POST no modifica configuración. Respuestas privadas usan `Cache-Control: private, no-store` y `X-Robots-Tag: noindex, nofollow`. El export no incluye cuentas ni asignaciones de otras personas.

`permissions.can_review` distingue lector y revisor en las notas de E5. Las rutas de revisión y descarga reutilizan el ámbito del proyecto y prueban su aislamiento por separado de estas rutas de configuración.

## Datos, migración y reversión

`0001_initial` crea cuatro tablas y sus índices/constraints; no carga juegos ni cuentas, no modifica registros históricos y no abre rondas. `PlaytestProject.project` usa `PROTECT`; también se protegen sus builds/rondas. El editor existente captura `ProtectedError` y explica cómo archivar en vez de generar un 500. El borrado individual y masivo del portafolio desde admin conserva la protección nativa de Django.

La migración se aplica por el procedimiento existente antes de servir el código. No aplicarla sobre `db.sqlite3` personal ni producción como parte de las pruebas. Usar `config.settings.test` o un PostgreSQL desechable para desarrollo automatizado. No se despliega ni se cambia configuración Railway al instalar estos archivos.

E3 añade `0002_playtestratewindow_playtestround_browser_origin_and_more`: ocho tablas de partidas, testers, sesiones, eventos, comentarios, recibos, cuotas y límites de tasa, más el origen de navegador de cada ronda. El origen de rondas existentes queda vacío; no se reabren ni se habilitan automáticamente. No se asignan nombres/correos a testers. Los datos recibidos no se registran como modelos editables del admin.

Ante rollback, mantener las tablas y la capa de protección/permisos del Lab. Volver a un binario que desconoce estas relaciones puede causar errores al borrar proyectos por las claves foráneas pendientes. Preferir deshabilitar acceso/recolección y corregir hacia adelante; no revertir la migración con configuración o datos que deban conservarse. Un rollback de código no autoriza eliminar tablas.

## Validación

```text
python manage.py check --settings=config.settings.test
python manage.py makemigrations --check --dry-run --settings=config.settings.test
python manage.py test apps.playtests apps.alumni apps.accounts --settings=config.settings.test --noinput
```

Para PostgreSQL temporal usar `config.settings.ci` y un `DATABASE_URL` del entorno desechable. Las pruebas crean solo cuentas y proyectos sintéticos. Cubren dos estudios y juegos distintos del mismo estudio, operador/lector/revisor/no asignado/anónimo/inactivo, revocación, baja de cuenta, descargas, manipulación de IDs, permisos de admin, creación y ciclo de rondas, inmutabilidad y constraints de base. Las verificaciones de E4/E5 se registran abajo; la retención física y la carga local están verificadas en E6; la capacidad productiva se verifica antes de E7.

El [contrato de E1](../../contracts/playtests/README.md) sigue siendo la referencia del formato de eventos y los límites de recepción.

## Receptor durable de E3

`POST /api/playtests/v1/batches/` acepta JSON UTF-8 validado con el mismo esquema/checker offline. No usa cuenta/cookies como autorización; el identificador público de colección limita el destino, sin probar autenticidad humana. La excepción de CSRF del Lab se limita a este endpoint. GET responde 405; no se puede usar el recibo como credencial de lectura. Las rutas privadas anteriores mantienen sus permisos.

El servidor guarda eventos, comentario y recibo en una transacción. Un lote nuevo devuelve 201; el reintento idéntico devuelve 200 y el mismo recibo. Se deduplican eventos aunque lleguen en lotes diferentes, y un ID/secuencia con contenido distinto produce 409 sin escritura parcial. Se conserva el orden por secuencia, no por llegada HTTP. Los huecos quedan marcados; completar un hueco vuelve a validar relojes, fases y sesiones, sin mezclar partidas concurrentes.

Se serializan escrituras del mismo proyecto para aplicar cuotas de datos y evitar carreras. Las tasas global/proyecto/run se consumen en transacciones separadas: también cuentan solicitudes rechazadas y reintentos, sin consumir cuota de eventos nuevos. El control por run combina 12 peticiones/minuto y ráfaga de seis. Las claves de tasa caducadas se limpian en grupos de hasta 32 por petición para no acumular claves arbitrarias. El límite SQL protege admisión; no sustituye controles del borde frente a saturación.

Además de los límites de E1, se permiten hasta 2.000 recibos por partida. Cada recibo nuevo consume 256 bytes de presupuesto estimado, además de payloads nuevos, para acotar lotes con eventos repetidos. El recibo idéntico no vuelve a consumir cuota de datos. Los valores están en `contracts/playtests/v1/limits.json`; `PLAYTESTS_INGESTION_LIMITS` es un override de código/pruebas, no una entrada del cliente.

Las validaciones entre lotes recorren como máximo 20.000 eventos de una partida. Ese techo es un límite de trabajo, no una medición de capacidad de Railway; E6 mide memoria/latencia local con ese techo; comprobar además el host real antes de abrir el servicio. No hay promesa de telemetría humana auténtica ni de reconstrucción de información que el cliente no envió.

La primera recepción fija vencimiento seis meses calendario después, con ajuste al último día del mes cuando corresponda. Reintentar no lo extiende. El queryset `PlaytestRun.objects.visible_to(user)` excluye partidas vencidas y proyectos no asignados; E5 lo reutiliza y prueba sus rutas. E6 implementa la purga física y libera únicamente el presupuesto retenido; nunca devuelve cuota diaria. No habilitar recepción real antes de configurar y verificar el mantenimiento en ese entorno.

E3 fue verificada con 590 pruebas PostgreSQL y cinco carreras de dos conexiones, build Docker y HTTP real contra Gunicorn local con origen sintético. Se comprobó persistencia SQL de cinco eventos, un recibo y una partida tras envío/reintento. No acredita origen real de itch.io, transporte desde Godot/teléfono ni capacidad productiva. Recepción y despliegue siguen apagados/pendientes en servicios reales.


## Adaptador de The Awakening — E4

El checkout vecino del juego añade consentimiento explícito (por apertura en E4; desde 0.3.1, recordado por ronda y dispositivo hasta detenerlo), eventos en comandos aceptados, reloj por sesión, cobertura parcial, cola persistente y envío con recibo. Guía del adaptador (external game repository) y [evidencia E4](../../contracts/playtests/evidence/phase-4/validation-results.json). Los identificadores de colección son públicos; el adaptador no distribuye credenciales de lectura. La configuración incluida permanece deshabilitada.

`test_awakening_adapter.py` reproduce tres streams sintéticos generados por los comandos reales del juego: 13 lotes, 272 eventos y tres comentarios. Verifica el esquema, gastos/resultados, llegada fuera de orden y recibo idéntico al repetir. Durante E4, la suite del Lab sumaba 57 pruebas PostgreSQL; el juego, 29. Se comprobó además HTTP nativo y una exportación web con HTTPS/CORS, guardado antiguo, dos ventanas, segundo plano, corte/reapertura y confirmación durable. Los tiempos son de automatización, no conducta humana. El ensayo no acredita itch.io, teléfono físico, purga ni capacidad productiva; E6 verifica purga/carga local abajo y E7 conserva los controles del host real. No hay migración E4 ni cambios de permisos.

## Revisión privada — E5

Entrada: `/playtests/`, también desde **Mi cuenta → Playtest Lab** si hay un juego visible. Las rutas JSON E2 anteriores se conservan; las pantallas nuevas están bajo `/playtests/review/projects/<project_id>/`.

- Proyecto: selección de build y acceso a sus rondas.
- Ronda: dificultad y filtro por ID de tester, distribuciones de elecciones con desconocidos, gasto por acción/región, tiempos observados por fase, resultados y partidas paginadas. Cada ronda mantiene su build; no se combinan builds.
- Partida: elecciones recibidas, reloj/cobertura, recorrido de 50 eventos por página en orden de secuencia, gastos, comentarios y vínculos al mismo ID en esa ronda. El enlace «Ver todas» conserva el ámbito de la ronda.
- `.../rounds/<round_id>/export/`: resumen filtrado y reportes de partidas vigentes.
- `.../rounds/<round_id>/runs/<run_id>/export/`: recorrido completo de una partida, con sesiones y comentarios. No se trunca a la página visible; está acotado por el máximo contractual de 20.000 eventos por partida. La descarga queda bajo control de quien la realiza.

Todas las consultas/descargas usan `visible_to` y fijan proyecto+ronda; una cuenta del estudio sin asignación no entra. Los UUID ajenos y las partidas vencidas responden 404; filtros inválidos, 400. Un lector consulta/descarga; un revisor u operador registra decisiones con POST y CSRF. Revocar la asignación se aplica en la siguiente petición. También se comprueban parámetros de build, tester y seguimiento contra su proyecto/ronda.

HTML completo y fragmentos HTMX usan `private, no-store`, `noindex, nofollow`, `Vary: Cookie, HX-Request, HX-Target` y `Referrer-Policy: same-origin`. No se incluye GA4 ni el banner en las pantallas del Lab, aunque estén configurados en el sitio. `hx-history="false"` evita snapshots de los reportes en localStorage; las URL pueden cambiar sin guardar el contenido en la caché de historial. Se conserva el flujo GET/POST convencional sin JavaScript. No se modificó el consentimiento de marketing del resto de GTC.

### Definiciones y límites del resumen

`reporting.py` procesa eventos distintos ya recibidos, no lotes ni recibos. Dificultad/seed provienen del evento inicial; sin él son desconocidas. Región y doctrina requieren sus eventos explícitos. El primer poder requiere captura desde inicio y un prefijo continuo, sin avisos de pérdida antes de esa acción. Una captura parcial conserva primer poder desconocido, aunque tenga acciones observadas. Un hueco posterior no borra una elección inicial ya comprobada.

Los gastos suman `spent` de acciones, doctrina y rito, separados por recurso y región cuando aplica. Son usos/gastos observados; un hueco no se interpreta como consumo cero. Los resultados distinguen victoria, derrota, abandono explícito y sin final confirmado. «IDs de tester» no equivale a personas verificadas; no se enlazan identidades entre rondas.

El tiempo suma el último acumulado de cada sesión, sin volver a sumar cada checkpoint. Simulación + planificación forman juego observado; segundo plano y excluido quedan aparte. Un intervalo hasta una transición corresponde a la fase anterior. Solo se atribuye fase entre eventos adyacentes de la misma sesión, sin `capture_gap` en sus extremos. El acumulado recibido que atraviesa un hueco sigue en los totales, pero aparece **sin fase atribuible**; no se reparte por suposición. Un reloj recibido sin ancla inicial también queda sin fase. Los cierres de aplicación no añaden tiempo. Un tramo con inicio y cierre observados se distingue de un tramo parcial; una fase sin eventos dice «Sin observación».

La mediana incluye solo victorias/derrotas y se denomina **duración observada**: junto a ella se muestran tamaño de muestra, finalizadas con cobertura incompleta, partidas sin final y abandonos. No se afirma que las duraciones parciales sean duraciones totales. La implementación muestra los contadores que emitió el adaptador; la exportación histórica E4 clasificaba guía/menús como excluido. E6 corrige el adaptador para incluirlos en planificación según E1, sin reescribir históricos ni pendientes. Comparar builds con la misma política de reloj y verificarla en el host real. E5 no reclasifica intervalos a partir de acciones o texto.

El resumen transmite filas SQL por bloques y no conserva todos los payloads de una ronda en memoria. Sigue recorriendo sus eventos vigentes en cada consulta; E6 verificó latencia/memoria con las cuotas acordadas en local; repetir la comprobación en el host antes de habilitar producción. No se añadió caché ni un proceso de agregación que pueda conservar datos vencidos. Los reportes de partidas se paginan a 50; las decisiones, a 20.

### Decisiones y migración

`0003_playtestdecision` añade una tabla con pregunta, evidencia general, limitaciones, decisión, plan de comprobación y build/ronda de seguimiento opcionales. Las referencias deben pertenecer al mismo juego; una partida de evidencia debe pertenecer a la ronda actual y estar vigente. La build de seguimiento se deduce de su ronda cuando no se elige por separado. El admin sigue configurando juegos/rondas; las decisiones se registran en la revisión cotidiana.

No se copian automáticamente payloads ni IDs de tester a las notas. Se rechazan UUID, correos y claves típicas de payload en el texto; esto no anonimiza cualquier redacción libre. Quien revisa debe evitar nombres y otros detalles personales. El vínculo a evidencia usa `SET_NULL`: al vencer deja de ofrecer enlace y, tras la purga de E6, puede desaparecer conservando la decisión y la etiqueta «Evidencia vencida o retirada». En E5 se probó esa relación con fixtures; E6 implementa y verifica la purga operativa en bases sintéticas.

Aplicar migraciones por el procedimiento normal antes de servir E5. La migración es aditiva y no cambia eventos, cuotas, contrato ni permisos de recepción. Para rollback de código, conservar la tabla de decisiones y las anteriores; no revertir la migración si hay decisiones que deban conservarse.

### Verificaciones E5

Suite completa: 612 pruebas PostgreSQL aprobadas. Tras ajustes de etiquetas y política de referencia, el cierre del Lab pasó 78 pruebas PostgreSQL (21 nuevas de E5), con cinco casos de concurrencia. Browser automatizado con CSP activo: escritorio 1440×1000 y móvil emulado 390×844, filtros HTMX, mismo flujo sin JavaScript, descargas completas, notas con CSRF, exclusión de terceros y sin overflow del documento. [Evidencia E5](../../contracts/playtests/evidence/phase-5/validation-results.json). Todos los datos son sintéticos; no acredita teléfono físico, itch.io ni capacidad productiva. La evidencia E6 se registra abajo; E7 sigue pendiente y la recepción real permanece deshabilitada.

## Operación y retención — E6

`purge_playtests` simula por defecto. El modo `--apply` elimina partidas vencidas con eventos, sesiones, recibos y comentarios; desvincula notas mediante `SET_NULL` y elimina testers que ya no tienen partidas. El vencimiento permanece en seis meses calendario desde primera recepción. Solo permite borrar cuando la ventana de carga de la ronda terminó o fue revocada: conserva la protección frente a recreación sin almacenar IDs indefinidamente.

```sh
python manage.py purge_playtests --settings=config.settings.prod
python manage.py purge_playtests --apply --limit 25 --batch-size 1 --time-budget 15 --settings=config.settings.prod
python manage.py playtest_status --check --settings=config.settings.prod
```

Ejecutar esos comandos únicamente en el entorno administrado y con la versión/migraciones verificadas. Las pruebas locales usan `config.settings.ci` y PostgreSQL desechable. `--dry-run` no borra, limpia tasas ni escribe heartbeat. La salida JSON es estable; errores van a stderr y una aplicación incompleta termina con código 1. `--limit` admite 1–1000, `--batch-size` 1–10 y `--time-budget` hasta 120 segundos. Este último limita el inicio de grupos; no constituye un plazo máximo estricto del proceso.

La purga toma el mismo bloqueo de proyecto que la recepción, con esperas SQL acotadas en PostgreSQL. Procesa por defecto una partida por transacción y hasta 25 por ejecución. Libera eventos/bytes **retenidos**, manteniendo intactos los contadores diarios. Cada recibo guarda su cargo de metadatos para poder descontarlo exactamente. Si el presupuesto no alcanza, revierte ese grupo, informa `accounting_mismatch` y continúa los demás. No corrige el presupuesto en silencio:

```sh
python manage.py reconcile_playtest_budget --project UUID_DEL_PROYECTO_LAB --settings=config.settings.prod
# Tras revisar el resultado y el respaldo:
python manage.py reconcile_playtest_budget --project UUID_DEL_PROYECTO_LAB --apply --settings=config.settings.prod
```

La reconciliación simula por defecto, conserva detalle y cuota diaria, y recorre todo el detalle retenido de ese proyecto; usarla en una ventana controlada. El parámetro es el UUID del proyecto **del Lab**. Una purga parcial debe repetirse hasta `complete=true`, sin vencidos ni testers huérfanos. Si aparece `blocked_runs`, revisar las fechas y cerrar/revocar la ronda; no ampliar ventanas ni borrar manualmente la protección.

`run_maintenance` ejecuta la purga al final, después de notificaciones, newsletter y media. Intenta todos los trabajos aunque falle alguno. Configurar y comprobar el scheduler existente antes de abrir recepción; añadir código no lo programa en Railway. El heartbeat de purga es independiente del general. Con `MAINTENANCE_MAX_AGE_MINUTES` activo, `/readyz/` señala purga ausente/antigua, fallo y retraso sostenido; `/healthz/` conserva su función de liveness. `playtest_status --check` es más estricto: falla ante cualquier partida vencida, tester huérfano o fallo registrado.

### Diagnóstico y alcance de las señales

`playtest_status` y `/playtests/operations/` muestran diagnóstico global agregado; la ruta requiere operador GTC y no concede este acceso a lectores/revisores. No muestra identificadores de proyecto, partida o tester. Informa retención/heartbeat, presupuestos estimados, tamaño de ocho tablas principales de detalle/operación con sus índices en PostgreSQL y tráfico de las últimas 24 horas. Esa medida física no incluye toda la base, WAL ni backups. Las relaciones pueden conservar espacio reutilizable después de un DELETE.

`PlaytestTrafficHour` guarda únicamente contadores globales por hora UTC: solicitudes POST admitidas por la tasa global, bytes leídos con cota, eventos/payload nuevos, duplicados, rechazos, conflictos, cuotas y latencia por intervalos. Preflight, recepción global apagada y rechazos previos a admisión global no escriben esas métricas. No representa todo el tráfico del borde ni confirma autenticidad del jugador. La latencia interna excluye la escritura de observación; el p95 es el límite superior del intervalo y puede ser `null` en el intervalo abierto >=2500 ms. Las pruebas HTTP miden por separado la petición completa. Fallar la observación no revierte un recibo durable.

La purga retira hasta 1.000 ventanas de tasa vencidas y 1.000 horas operativas de más de 14 días por ejecución. Los logs del Lab usan códigos y status; el filtro de Django oculta sus rutas/argumentos. No activar access logs con IP, cuerpos o URLs privadas sin una política equivalente en el proveedor. El control SQL no sustituye límites y tamaño de cuerpo en el borde.

### Migración, recuperación y capacidad local

`0004_playtesttraffichour_playtestreceipt_metadata_bytes` añade la tabla agregada y `metadata_bytes` con default de aplicación y de base de datos de 256, compatible con el escritor anterior. No reescribe los payloads ni cambia el wire v1. Conservar estas tablas y el trabajador de purga durante un rollback; apagar recepción no suspende retención. El runbook canónico (original `gtc-web` documentation) detalla pausa, respaldo, cuarentena y restauración. La política propuesta de copias privadas cifradas con caducidad de siete días debe configurarse y verificarse en el proveedor antes del piloto; esta entrega no cambia Railway.

E6 pasó 636 pruebas PostgreSQL del proyecto, incluidas 102 del Lab y ocho casos de concurrencia. Nueve clientes enviaron tres lotes de 32 eventos, cada 20 segundos: 27 respuestas 201, p95 de 190,77 ms y cero errores en páginas críticas. Un proyecto sintético al máximo de 500.000 eventos (25 partidas) rechazó el exceso con 429; el resumen autenticado de la imagen final respondió en 4.382,22 ms, dentro del presupuesto local de 5 s para un operador. No se midieron revisores pesados concurrentes ni capacidad de Railway. [Evidencia E6](../../contracts/playtests/evidence/phase-6/validation-results.json).

El reloj de The Awakening ahora clasifica menús/guía abiertos durante una partida como planificación, cumpliendo E1; segundo plano mantiene prioridad. Pasan 30 pruebas Godot y la prueba HTTPS Web con persistencia/reintentos reales. No se reescriben trazas ni pendientes anteriores: E7 debe usar otra build/ronda para distinguir esta política de la exportación histórica E4.


## Estado de QA E7

El servidor y el cron están desplegados con las cuatro migraciones. Solo existe la ronda QA técnica de The Awakening habilitada; estudio y juego conservan su portafolio privado y únicamente el operador GTC tiene la asignación. No se habilitó acceso de otros estudios ni se invitó a jugadores desde la automatización.

La entrada del contenedor ahora supervisa Nginx y Gunicorn. El API del Lab recibe un máximo de 64 KiB y una admisión frontal de 4 solicitudes/s por instancia, con ráfaga 32; OPTIONS no consume esa tasa. Los rechazos 413/429 conservan CORS exacto y Retry-After cuando corresponde. Las cuotas SQL del contrato siguen aplicando por proyecto, partida y globalmente. Los demás paths conservan el comportamiento de Django. Operación del contenedor y chequeo CI (original `gtc-web` ops runbook).

David eligió respaldos cifrados externos a Railway en esta máquina. La copia real se restauró en PostgreSQL aislado y allí se aplicaron las cuatro migraciones sin pendientes. Los temporizadores locales ejecutan copia diaria a las **14:00 America/Guayaquil** y limpieza horaria de copias vencidas a siete días; requieren el equipo encendido. El runner, las claves y los datos tienen permisos privados y los dumps no entran al repositorio ni al contexto Docker. Runbook del respaldo (original `gtc-web` ops runbook).

El draft de itch.io conserva su visibilidad y el archivo anterior; la nueva build QA pide participación explícita. Se observó el origen `https://html-classic.itch.zone`. El receptor real confirmó cinco eventos sintéticos con reintento 200 y conflicto 409, y el SDK de la exportación real confirmó dificultad, región inicial, primer poder y gasto de recursos desde el CDN. Esto no acredita todavía el contexto de iframe en el teléfono: Android y el seguimiento con jugadores forman el cierre pendiente de E7.

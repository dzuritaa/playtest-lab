> **Historical archive (gtc-web):** This document was written in Spanish during the original development of Playtest Lab inside `gtc-web`. It is preserved for historical context only and references files, settings modules, migrations, and commands that do not exist in standalone Playtest Lab. For current documentation, see [docs/architecture.md](../architecture.md), [docs/operations.md](../operations.md), [docs/versioning.md](../versioning.md), and [docs/adding-an-adapter.md](../adding-an-adapter.md).

# The Awakening — contrato de playtest v3

`adapter=awakening-3`, `schema_version=1.0`. La build 0.6.0 usa `alignment-4`.
También admite `alignment-3` para medir la misma instrumentación sobre la línea base
sin el cooldown mundial. Las rondas se mantienen separadas por build y reglas.

Se conservan los eventos, las 14 acciones, regiones, doctrinas, reloj, secuencias,
consentimiento y recepción de [awakening-2](awakening-2.md). El endpoint
sigue siendo `POST /api/playtests/v1/batches/` y los límites son los de
[v1/limits.json](../../contracts/playtests/v1/limits.json): 2 KiB por evento, 64 KiB por lote, hasta 64 eventos
por petición; Unity sella hasta 32. No contiene identificadores productivos.
`awakening-1` y `awakening-2` conservan sus esquemas y resúmenes.

## Eventos nuevos

Los ejemplos muestran `type` y `data`; el sobre conserva `event_id`, `sequence`,
`phase`, `game_month` y `clock`. Los números de estos ejemplos son sintéticos.

```json
{"type":"threat_spawned","data":{"region":"africa","kind":"occult","severity":2,"due_month":20}}
```

Se emite al aparecer una amenaza. `kind`: `raid`, `investigation` u `occult`;
`severity`: 1–3; `due_month`: mes absoluto de simulación, posterior a `game_month`.
Una región tiene como máximo una amenaza activa. Región, tipo, severidad y plazo
permiten relacionar su aparición y su resolución cuando ambos eventos se recibieron.

```json
{"type":"threat_resolved","data":{"region":"africa","kind":"occult","severity":2,"due_month":20,"response":"ignored","legal_responses":["counter","scatter","silence"],"losses":{"followers":24,"preparation_months":6,"income_per_month":0.48,"cells":0,"sites":0}}}
```

`response`: `counter`, `scatter`, `silence` o `ignored`. `ignored` significa que la
amenaza golpeó/venció sin respuesta; su vencimiento ya debe haberse alcanzado.
`legal_responses` contiene las respuestas que `PreviewAction` permitía en el estado
inmediatamente anterior al comando o al avance que resolvió la amenaza. En un
vencimiento, es la última oportunidad de responder antes del siguiente tick. Puede
estar vacío; no incluye `ignored`, que no es un comando. Una respuesta elegida debe
figurar en esa lista, sin repetidos.

`losses` mide el golpe de la amenaza: seguidores muertos, meses de preparación
quitados por el golpe (toda la preparación si destruye el sitio; antes del posible
progreso de ese mes), ingreso regional
bruto perdido por mes y células/sitios destruidos. El contador de pérdidas de
población evita confundir muertos con el reclutamiento simultáneo. El ingreso no
incluye el multiplicador mundial de awareness. Los números son cero si hubo una
respuesta: el gasto de Influence/Dread y el costo temporal de dispersarse siguen
en `action_performed.spent` y en las reglas de `scatter`; no se suman otra vez como
pérdidas. Una amenaza dispersada puede dejar un sitio temporalmente sin apoyo sin
destruirlo.

```json
{"type":"month_snapshot","data":{"awareness":25,"influence":100,"dread":70,"followers":320,"cells":3,"funded_sites":2,"ready_sites":1}}
```

Se emite al terminar cada mes múltiplo de 12 (12, 24…216), una sola vez por mes.
Los seguidores y células son totales mundiales; una célula dispersada sigue siendo
célula. Sitio financiado = `Invested`, aunque esté dormido o sin apoyo. Sitio listo
= financiado, preparación completa, activo, no dispersado y con seguidores
suficientes (`Derived.ReadySites`). Es una foto, no un gasto ni una interpolación.
En una captura parcial no se reconstruyen fotos anteriores.

```json
{"type":"speed_changed","data":{"previous":1,"new":2}}
```

Valores: 0 pausa, 1 normal, 2 rápida. Solo se emite si cambia; incluye pausa por
pérdida de foco, alineación y final, además de elecciones explícitas. No mide la
velocidad anterior al inicio de la captura.

Los avances largos se observan mes a mes y respetan la parada del motor en la
alineación. El cambio de fase precede a las observaciones de la fase nueva. Las
observaciones del tick terminal conservan la fase activa previa y se emiten antes
de `run_finished`, que es siempre el último evento nuevo de la partida. Los
reintentos y comentarios finales pueden volver a incluirlo sin duplicarlo.

## Cierre voluntario

```json
{"type":"run_finished","data":{"outcome":"lost","reason":"conceded"}}
```

`reason` agrega `conceded` a `awakened`, `world_awareness` y `deadline`. Solo
`awakened` corresponde a `won`. El cierre voluntario es una partida terminada,
distinta de `run_abandoned`, que conserva sus dos motivos anteriores.

## Lab y migración

El adaptador v3 guarda conteos por amenaza/respuesta, decisiones con alternativas
y pérdidas, fotos anuales, cambios de velocidad y causa final. La curva de ronda
muestra la mediana de awareness por mes y el número de partidas con foto; puede
cambiar la población entre años. Ausencia de evento no significa cero. Los huecos
y las capturas parciales siguen visibles; no se afirma que toda amenaza esté
resuelta. El resumen usa `awakening-3:1`; los resúmenes v1/v2 no se invalidan.

La migración `0010_awakening_3_alignment_4` agrega opciones a los campos `adapter`
y `ruleset` de `PlaytestBuild`; no convierte rondas ni modifica eventos guardados.
Integrar y desplegar GTC, aplicar sus migraciones y comprobar la recepción antes
de abrir la ronda 0.6.0. No abrirla contra un receptor que aún no conoce v3.

## Fixtures y validación

[fixtures/manifest.json](../../contracts/playtests/awakening-3/fixtures/manifest.json) enumera válidos, inválidos y los
streams. `fixtures/unity/` contiene cuerpos exactos sellados por
`PlaytestContractTests` (cuatro lotes sintéticos) y por `GameSessionTests` (siete
lotes de la traza real `strategy-early-rlyeh`). No son datos de personas y no miden
tiempo humano. Para regenerar desde el repo del juego:

```sh
AWAKENING_PLAYTEST_BATCH_OUTPUT=/tmp/awakening-3-generated dotnet test core-tests/Tests
```

Copiar `batch-01.json`…`batch-04.json` y
`batch-session-strategy-early-rlyeh-*.json` a `fixtures/unity/`. Los demás fixtures
son mutaciones sintéticas explícitas, incluido el cierre `conceded` con
`alignment-4`. Las pruebas del Lab reciben los streams reales, reconcilian el
comentario terminal fuera de orden, verifican idempotencia y renderizan los resúmenes.

```sh
uv run --script contracts/playtests/validate.py --self-test --json
uv run --script contracts/playtests/validate.py contracts/playtests/awakening-3/fixtures/unity/*.json contracts/playtests/awakening-3/fixtures/conceded.json
DATABASE_URL=sqlite:////tmp/awakening-3-tests.sqlite3 uv run --no-project --python 3.12 --with-requirements requirements/dev.txt python manage.py test apps.playtests
```

Los archivos `invalid-*.json` y los restantes listados en `invalid_batches` deben
ser rechazados. `--self-test` verifica ambos grupos sin acceso a una base de datos.

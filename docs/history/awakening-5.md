> **Historical archive (gtc-web):** This document was written in Spanish during the original development of Playtest Lab inside `gtc-web`. It is preserved for historical context only and references files, settings modules, migrations, and commands that do not exist in standalone Playtest Lab. For current documentation, see [docs/architecture.md](../architecture.md), [docs/operations.md](../operations.md), [docs/versioning.md](../versioning.md), and [docs/adding-an-adapter.md](../adding-an-adapter.md).

# The Awakening — contrato de playtest v5

Build 0.8.0: `adapter="awakening-5"`, `schema_version="1.0"`,
`ruleset="alignment-6"`. Deriva de [awakening-4](awakening-4.md).
Todo lo que no cambia aquí conserva el contrato v4, incluidos talentos,
gastos, amenazas, fotos anuales, reloj y secuencias.
Los adaptadores históricos conservan sus esquemas y resúmenes.

Endpoint: `POST /api/playtests/v1/batches/`. Se mantienen los límites de
[v1](contract-phase-1.md), el consentimiento y el sobre exacto del evento:
`{event_id, sequence, type, phase, game_month, clock, data}`.
Los siguientes ejemplos son objetos `data`. Todos los campos mostrados son
obligatorios y no se admiten campos adicionales ni `null`.
Los fixtures distinguen ejemplos sintéticos y exports reales de sesiones del juego 0.8.0.

## Inicio y captura parcial

`run_started` y `capture_started` cambian únicamente `ruleset`:

```json
{"difficulty":"normal","seed":"synthetic-v5","ruleset":"alignment-6"}
```

Se conservan `difficulty=easy|normal|hard`, `seed` de 1–64 caracteres,
secuencia inicial 1 y reloj cero. `run_started` usa mes 0, fase `placing`
y cobertura `from_start`; `capture_started` usa cobertura `partial`.

## Remate invocado

Nuevo `capstone_invoked`, inmediatamente después de una invocación aceptada:

```json
{"talent":"world_forgets","awareness_before":70,"awareness_after":45,"threats_cancelled":2}
```

- `talent`: patrón `^[a-z][a-z0-9_]{0,63}$`, igual que `talent_taken`.
  No hay catálogo cerrado: `great_procession`, `world_forgets` y
  `dreams_of_rlyeh` son los ids de alignment-6, no un enum contractual.
- `awareness_before`, `awareness_after`: números de 0 a 100, medidos antes y
  después del comando. No se fija una reducción de 25 en el servidor.
- `threats_cancelled`: entero de 0 a 8, amenazas canceladas por ese comando.
- Fase `playing|alignment|awakening`, sin `spent` ni región. Un mismo talento
  invocable solo puede aparecer una vez por partida, incluso entre lotes.

Los remates pasivos no producen este evento: se conocen por `talent_taken`,
`awakening_started.required` o `action_performed.rite_advanced`.
Cada amenaza cancelada también emite `threat_resolved` con `response="forgotten"`
y las cinco pérdidas en cero, después de `capstone_invoked`. No es una respuesta
legal local: `legal_responses` conserva solo `counter|scatter|silence`. El Lab
cuenta estas amenazas como resueltas y olvidadas, nunca ignoradas. `offering`
se retira de v5; los adaptadores históricos lo conservan.

## Mes del rito

Nuevo `rite_month` al cerrar cada mes que **comenzó con el rito en curso**:

```json
{"progress":3,"required":12,"advancing":false,"blockers":[{"region":"africa","reason":"scattered"},{"region":"europe","reason":"unsupported"}]}
```

- `progress`: entero de 0 a `required`, progreso al terminar el tick mensual.
- `required`: entero 8 o 12, fijado al iniciar el rito y constante en todos los
  eventos recibidos de esa partida.
- `advancing`: bool que informa si el tick mensual hizo avanzar el rito.
  No cuenta avances por sacrificios entre ticks.
- `blockers`: array de 0–8 objetos exactos `{region, reason}`. `region` usa las
  ocho regiones v4, sin repetir región en el mismo evento. `reason` es
  `scattered|unsupported|dormant|destroyed|unprepared`.

El juego compara el progreso antes y después del tick para `advancing` y
consulta `Forecast.Rite` sobre los sitios resultantes en el límite del tick
(`ElapsedMonths - 1` en una copia), para observar su bloqueo actual en lugar de
pronosticar la recuperación del próximo mes. Así incluye amenazas ocultas y
mantenimiento ocurridos en ese tick. Si avanza, `blockers=[]`; si no, incluye
solo los bloqueos observados durante el rito detenido. `unprepared` señala
un sitio al que una amenaza quitó meses de preparación.
No se emite al iniciar el rito ni tras acciones sin cambio de mes.
El tick terminal se registra **antes** de `run_finished`, con fase explícita
`awakening` aunque el estado resultante ya esté terminado, igual que las
observaciones v4 usan la fase anterior al cierre.

Una sola observación por `game_month`, de 1 a 224, y **como máximo 24 por
partida**: al alcanzar 24 se deja de emitir `rite_month`, sin completar meses
ausentes. El límite y la unicidad se verifican también al reconciliar lotes.
Las capturas parciales pueden empezar con un rito ya iniciado; no necesitan
inventar `awakening_started`. El servidor admite huecos y no deduce progreso
continuo ni duración total a partir de las observaciones.

## Inicio del rito

`awakening_started` conserva `spent` y exige `required`:

```json
{"spent":{"influence":20,"dread":35,"followers":0},"required":8}
```

`spent` conserva números de 0 a 1.000.000.000 para los tres recursos.
`required` es 8 o 12, duración efectiva **después** del comando aceptado.
Fase `awakening`. Su gasto se cuenta una sola vez como rito final.

## Sacrificio durante el rito

`action_performed` solo añade `rite_advanced` si `action="sacrifice"` y la fase
de observación es `awakening`:

```json
{"action":"sacrifice","region":"africa","spent":{"influence":0,"dread":0,"followers":12},"rite_advanced":true}
```

`rite_advanced` es bool obligatorio en **todos** los sacrificios durante el rito,
incluido `false` si el comando no lo adelantó. Se calcula comparando el progreso
antes y después del comando; no se deduce del nombre del talento.
Se prohíbe el campo en otras acciones o fases. El sacrificio que termina la
partida conserva fase de observación `awakening`, antes de `run_finished`.
El resto del objeto y el gasto mantienen v4.

## Foto anual con rendimiento

`month_snapshot` suma el objeto obligatorio `yields`:

```json
{"awareness":25,"influence":300,"dread":70,"followers":320,"cells":3,"funded_sites":2,"ready_sites":1,"talents":2,"unused_slots":1,"bury_uses":1,"yields":{"martyrs":0,"quiet_friends":35.5}}
```

Cada clave usa el patrón de id de talento y cada valor es un número acumulado
finito de 0 a 1.000.000.000, con la unidad propia de ese talento. Se envía una
entrada por **cada talento tomado**, incluso si rindió cero, y ninguna de
talentos sin tomar: `len(yields) == talents`, máximo seis entradas. El juego
recorre `State.Talents` y usa `GameEngine.TalentYieldOf(State, id)`, incluido cero.
El servidor no copia un catálogo de ids o unidades.

Se mantienen meses 12, 24…216, fase `playing|alignment|awakening` y los límites
v4 de los otros diez campos. En un prefijo completo se verifica la propiedad
contra las compras observadas. Tras huecos o en cobertura parcial pueden
aparecer talentos cuya compra no se recibió, pero no desaparecer talentos ya
observados. No se reconstruyen las compras ausentes ni se suma el acumulado
entre fotos sucesivas. No se agrega una foto fuera del calendario al terminar.

## Resúmenes del Lab

`awakening-5:2` conserva todas las métricas v4 y añade:

- Invocaciones con talento, mes, awareness antes/después y amenazas canceladas.
  La cohorte muestra cantidad, meses observados y mes mediano por id.
- Meses del rito recibidos, meses detenidos (`advancing=false`), progreso,
  duración requerida y bloqueos por región. Las causas cuentan una vez por mes;
  varias regiones o razones en un mes no alargan artificialmente la duración.
  En cohorte el denominador son los meses recibidos, no meses estimados.
- Cantidad de sacrificios observados con `rite_advanced=true`.
- Último acumulado recibido por talento y mes de esa foto. La cohorte suma y
  calcula la mediana de **una muestra por partida y talento**, con su cantidad
  de partidas con dato. Nunca combina las unidades de talentos diferentes.
  Una compra sin foto posterior sigue sin rendimiento conocido; una muestra
  recibida de cero es un cero real. No se presenta la última foto como total
  final de la partida ni se supone crecimiento después de ella.

Las vistas privadas de partida, cohorte y cronología y el export incluyen los
nuevos datos; las versiones anteriores mantienen su presentación.

## Migración, verificación y entrega

`0012_awakening_5_alignment_6` amplía las opciones de build. El registro solo
empareja `awakening-5` con `alignment-6`. No transforma datos históricos,
crea builds/rondas, habilita recepción ni cambia permisos. Esta entrega no
aplica migraciones a una base persistente, hace push ni despliega.
Ante rollback de código, conservar migración y datos v5 y deshabilitar recepción
v5 si el binario anterior no la entiende; no reinterpretar partidas como v4.

```bash
uv run --script contracts/playtests/validate.py --self-test --json
uv run --no-project --python 3.12 --with-requirements requirements/dev.txt python manage.py test apps.playtests --settings=config.settings.test --noinput
uv run --no-project --python 3.12 --with-requirements requirements/dev.txt python manage.py check --settings=config.settings.test
uv run --no-project --python 3.12 --with-requirements requirements/dev.txt python manage.py makemigrations --check --dry-run --settings=config.settings.test
```

`fixtures/manifest.json` distingue lotes válidos, rechazos esperados y streams
completos/parciales. Los rechazos cubren las formas nuevas y las restricciones
v4. Las pruebas también reconcilian invocaciones, límites mensuales, duración
fija y propiedad entre lotes; verifican recepción fuera de orden, idempotencia,
resumen persistido, vistas y export.

Los exports reales y sus expectativas están en `fixtures/manifest.json`,
`engine_streams`. Se validan tanto sus lotes como sus streams y resúmenes.
Las pruebas usan SQLite en memoria; no validan concurrencia PostgreSQL ni
recepción en producción.

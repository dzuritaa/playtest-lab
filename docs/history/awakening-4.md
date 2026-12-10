> **Historical archive (gtc-web):** This document was written in Spanish during the original development of Playtest Lab inside `gtc-web`. It is preserved for historical context only and references files, settings modules, migrations, and commands that do not exist in standalone Playtest Lab. For current documentation, see [docs/architecture.md](../architecture.md), [docs/operations.md](../operations.md), [docs/versioning.md](../versioning.md), and [docs/adding-an-adapter.md](../adding-an-adapter.md).

# The Awakening — contrato de playtest v4

Build 0.7.0: `adapter="awakening-4"`, `schema_version="1.0"`,
`ruleset="alignment-5"`. Parte de [awakening-3](awakening-3.md);
conserva sus eventos y semántica salvo los cambios explícitos de esta página.
`doctrine_selected` deja de existir. Los adaptadores anteriores siguen disponibles
con sus contratos y resúmenes históricos.

Endpoint: `POST /api/playtests/v1/batches/`. Mismos límites, consentimiento,
cobertura, secuencias, reloj por sesión y recepción durable de
[v1](contract-phase-1.md). Cada evento conserva exactamente el sobre
`{event_id, sequence, type, phase, game_month, clock, data}`. Los ejemplos de abajo
son los objetos `data`, sin campos adicionales ni valores nulos. Todos sus campos
son obligatorios. Los ejemplos e identificadores de configuración son sintéticos. Los fixtures
`unity-*` contienen los cuerpos sellados reales de `GameSession` en las pruebas Core,
sin ejecutar el cliente Unity ni contactar un receptor.

## Inicio y captura parcial

`run_started.data` y `capture_started.data`:

```json
{"difficulty":"normal","seed":"synthetic-v4","ruleset":"alignment-5"}
```

`difficulty`: `easy|normal|hard`; `seed`: string de 1–64 caracteres.
`run_started` conserva secuencia 1, mes 0, fase `placing`, reloj cero y cobertura
`from_start`. `capture_started` conserva secuencia 1, reloj cero y cobertura
`partial`; describe las reglas de la partida reanudada.

## Talento tomado

`talent_taken.data`, después de `TakeTalent.ok`:

```json
{"talent":"bought_press","branch":"hidden_hand","tier":2,"slot":3,"spent":{"influence":100,"dread":0,"followers":0}}
```

- `talent`: ID estable de `GameData.Talents`, snake_case minúsculo, patrón
  `^[a-z][a-z0-9_]{0,63}$`. Los nombres del catálogo los define el juego; el servidor
  no copia ese catálogo ni deduce la rama del ID.
- `branch`: `congregation|hidden_hand|harbinger`.
- `tier`: entero 1–3.
- `slot`: entero 1–6, ordinal del sello **consumido**, equivalente al número de
  talentos tomados después del comando. No es el número de sellos abiertos ni el
  tier. El máximo contractual cubre los seis sellos de Easy; no valida calendarios
  ni precios sujetos a balance.
- `spent`: gasto efectivo del comando aceptado. `influence`, `dread` y `followers`
  son números de 0 a 1.000.000.000, incluso cuando valen cero.

Solo en fases `playing|alignment|awakening`. Un talento no se repite y los `slot`
observados crecen estrictamente. Se admiten saltos por capturas parciales o huecos;
no se reconstruyen compras ausentes. El gasto entra una sola vez como
`kind=talent_taken`, `action=talent:<id>`, sin región; nunca como rito final.

## Acciones

`action_performed.data` conserva su forma; añade `bury` y `restore`:

```json
{"action":"bury","region":"africa","spent":{"influence":50,"dread":0,"followers":0}}
```

```json
{"action":"restore","region":"africa","spent":{"influence":90,"dread":0,"followers":0}}
```

`action` acepta `recruit|expand|sacrifice|reveal|hide|conceal|manifest|prepare|counter|
scatter|silence|exploit|convert|reveal_figure|bury|restore`. Región y `spent`
conservan sus restricciones v3. Emitir solo tras un comando aceptado; el gasto es
el efectivo, incluidos talentos o dificultad que lo modifiquen.

## Amenaza al aparecer

`threat_spawned.data`:

```json
{"region":"africa","kind":"occult","severity":2,"due_month":26,"legal_responses":["scatter"],"cornered":true}
```

`region`: las ocho regiones de v3. `kind`: `raid|investigation|occult`;
`severity`: entero 1–3; `due_month`: entero 0–240 y mayor que `game_month`.
`legal_responses`: array de 0–3 valores únicos `counter|scatter|silence`, en el
orden de `Threats.Options` filtrado por `Ok`. No admite `ignored`.
`cornered`: bool, verdadero exactamente cuando no están disponibles `counter`
ni `silence`; `scatter` no cambia esa condición. Se valida la coherencia del bool
con la lista. Observar el estado **después de aparecer la amenaza**, antes de otra
acción o tick. Solo fases `playing|alignment|awakening`.

`threat_resolved.response` añade `offering`: un sacrificio aceptado con el talento
`offerings` termina la amenaza. No se registra como `ignored`. Conserva `losses`
en cero: el sacrificio se contabiliza solo en `action_performed.spent.followers`,
no como daño de la amenaza. `offering` no tiene que estar en `legal_responses`,
que conserva únicamente las tres opciones de `Threats.Options`; no cambia la
definición de `cornered`. La validación no reconstruye talentos ni seguidores
anteriores a una captura parcial. Los resúmenes de partida y cohorte cuentan
ofrendas por separado y las incluyen en el total resuelto.

Sus `legal_responses` describen
el estado antes de resolver; pueden diferir de las que había al aparecer.
No se trasladan opciones ni el bool de aparición a la resolución.

## Foto anual

`month_snapshot.data`:

```json
{"awareness":25,"influence":300,"dread":70,"followers":320,"cells":3,"funded_sites":2,"ready_sites":1,"talents":2,"unused_slots":1,"bury_uses":1}
```

Conserva los siete campos v3: `awareness` 0–100; `influence`, `dread` y `followers`
0–1.000.000.000; `cells`, `funded_sites`, `ready_sites` enteros 0–8, con
`ready_sites <= funded_sites <= cells`. Añade:

- `talents`: entero 0–6, `State.Talents.Count`.
- `unused_slots`: entero 0–6, `GameEngine.TalentSlotsUnused(State)`.
  `talents + unused_slots <= 6`.
- `bury_uses`: entero 0–20.000, contador acumulado `State.BuryUses` desde el inicio
  de la partida, aunque la captura sea parcial. No es un gasto ni un delta.

Se emite una vez al cerrar cada mes 12, 24…216, en fase
`playing|alignment|awakening`. No se completan fotos anteriores al consentimiento.

## Lab, migración y límites de interpretación

`awakening-4:2` conserva awareness anual, amenazas/respuestas, pérdidas, velocidad,
causas de cierre, reloj, fases y gasto de v3. Añade:

- Reparto por rama: cuenta `talent_taken`; el porcentaje usa el total de talentos
  observados. Una partida puede contar en varias ramas. La cohorte también indica
  cuántas partidas tienen compras observadas de cada rama.
- Meses con sellos sin usar: solo fotos recibidas con `unused_slots > 0`. La cohorte
  muestra por mes las partidas con sellos sin usar y las partidas con foto. No
  equivale a todos los meses de espera ni permite medir cuánto duró la espera.
- Usos de bury/restore: cuenta `action_performed` recibidos. No suma `bury_uses`
  de las fotos; ese contador se muestra aparte por partida.
- Amenazas acorraladas: cuenta `threat_spawned.cornered`, sin inferir apariciones
  desde resoluciones aisladas. No afirma que una amenaza siguiera acorralada al vencer.

Las compras anteriores a una captura parcial siguen desconocidas incluso si una
foto informa el total. No se muestra una doctrina desconocida en partidas v4.

`0011_awakening_4_alignment_5` amplía las opciones de build y el registro vincula
exclusivamente `awakening-4` con `alignment-5`. No transforma datos históricos,
abre rondas, habilita recepción ni toca permisos. Aplicarla mediante el flujo
normal del despliegue; esta entrega solo crea el archivo de migración. Ante un
rollback de código, conservar la migración y los datos v4; deshabilitar recepción
v4 si el binario anterior no la entiende. No revertir datos para leerlos como v3.

## Verificación offline y fixtures

```bash
uv run --script contracts/playtests/validate.py --self-test --json
uv run --script contracts/playtests/validate.py --json contracts/playtests/awakening-4/fixtures/batch-01.json
uv run --no-project --python 3.12 --with-requirements requirements/dev.txt python manage.py test apps.playtests --settings=config.settings.test --noinput
```

`fixtures/manifest.json` enumera lotes sintéticos, exports reales de Core y rechazos de eventos retirados, reglas antiguas, talentos,
sellos, opciones, acorralamiento, gastos y fotos. `validate.py --self-test` comprueba
también la reconciliación del stream v4. Las pruebas Django comprueban recepción
fuera de orden, idempotencia, resumen persistido, vistas privadas y export.
Los exports `unity-batch-manual-alignment5-*` proceden de una partida de órdenes
manuales sin recursos otorgados: 94 eventos, los tres talentos de Harbinger,
6 bury, 1 restore y 7 ofrendas. Los otros dos streams cubren una amenaza acorralada
con estado de frontera controlado y una captura parcial `alignment-5`.
`engine_streams` permite verificar también su orden y reconciliación offline.
En el juego, `core-tests/check-playtest-contract.sh /tmp/gtc-awakening-4` vuelve a
exportar y validar partidas actuales contra este mismo esquema.

Verificado en esta entrega sobre SQLite en memoria: `validate.py --self-test`
aceptó 33 lotes y rechazó 69 casos esperados (v1 + v3 + v4); suite `apps.playtests`
con 141 pruebas, 9 omitidas por requerir bloqueos de PostgreSQL. `manage.py check`
sin incidencias y `makemigrations --check --dry-run` sin cambios pendientes.
No se aplicó la migración fuera de la base efímera de pruebas ni se desplegó.

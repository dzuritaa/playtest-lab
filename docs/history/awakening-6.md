> **Historical archive (gtc-web):** This document was written in Spanish during the original development of Playtest Lab inside `gtc-web`. It is preserved for historical context only and references files, settings modules, migrations, and commands that do not exist in standalone Playtest Lab. For current documentation, see [docs/architecture.md](../architecture.md), [docs/operations.md](../operations.md), [docs/versioning.md](../versioning.md), and [docs/adding-an-adapter.md](../adding-an-adapter.md).

# The Awakening — contrato de playtest v6

Build 0.9.0: `adapter="awakening-6"`, `schema_version="1.0"`,
`ruleset="alignment-7"`. Deriva de [awakening-5](awakening-5.md).
Conserva sus eventos, talentos, capstones, rito, yields, reloj, secuencias y
límites. Los adaptadores históricos mantienen sus esquemas y resúmenes.

Endpoint: `POST /api/playtests/v1/batches/`. Se mantienen el consentimiento,
los límites de [v1](contract-phase-1.md) y el sobre exacto de cada evento. Los campos
nuevos son obligatorios donde se indica; no admiten `null` ni campos extra.
No se incorporan umbrales, costos o fórmulas de balance al validador.

## Inicio y captura parcial

`run_started` y `capture_started` usan `ruleset="alignment-7"`.
El resto de sus campos y reglas de cobertura no cambia.

## Foto anual de Madness

`month_snapshot` añade tres campos obligatorios:

```json
{"madness":{"africa":60,"europe":0},"madness_dread":3,"quickened_sites":1}
```

- `madness`: objeto con valores numéricos finitos entre 0 y 100, inclusive.
  Solo incluye regiones con culto; debe incluirlas aunque su Madness sea cero.
  Puede ser `{}`. Claves permitidas: `north_america`, `latin_america`, `europe`,
  `africa`, `middle_east`, `south_asia`, `east_asia`, `oceania`. El receptor
  valida claves y rangos, pero no reconstruye qué regiones tienen culto.
- `madness_dread`: número finito mayor o igual a cero, Dread por mes aportado
  por Madness en el estado observado. No es un contador acumulado.
- `quickened_sites`: entero entre 0 y 8, sitios que en ese momento se preparan
  más rápido por Madness. Se informa la condición del juego, sin copiar el
  umbral de balance en el servidor.

Se mantienen las fotos de los meses 12, 24…216, sus fases, los otros once
campos y las reglas de `yields`: una entrada por talento tomado, incluidos los
ceros, último acumulado por talento. Los mismos 12 ids del juego siguen vigentes;
el contrato conserva el patrón abierto de ids. `dreams_of_rlyeh` puede rendir
antes del rito: no hay restricción de fase para sus yields en una foto válida.

## Madness después de una acción

`action_performed` exige `madness_after` si `action` es `manifest` o `sacrifice`,
en cualquier fase admitida para esas acciones. Es un número finito entre 0 y 100
que representa la Madness regional **después** de la acción aceptada:

```json
{"action":"manifest","region":"africa","spent":{"influence":0,"dread":20,"followers":0},"madness_after":60}
```

El campo está prohibido en todas las otras acciones. Los sacrificios durante
el rito también conservan `rite_advanced` obligatorio; fuera de esa fase sigue
prohibido. No se añade `madness_after` a `threat_resolved` ni a otros eventos.

## Respiro después de resolver una amenaza

`threat_resolved` añade `grace_months`, entero obligatorio entre 0 y 24:

```json
{"region":"africa","kind":"occult","severity":2,"due_month":88,"response":"silence","legal_responses":["scatter","silence"],"losses":{"followers":0,"preparation_months":0,"income_per_month":0,"cells":0,"sites":0},"grace_months":6}
```

Indica los meses de protección contra amenazas nuevas concedidos por esa
resolución. Puede ser positivo solo si `response` es `counter` o `silence`;
estos también admiten cero. Para `scatter`, `ignored` y `forgotten` debe ser
cero. Se conserva la validación v5 de respuestas legales y pérdidas. No existe
un evento separado `threat_grace`; `threat_spawned` no cambia.

## Resúmenes del Lab

`awakening-6:1` conserva las métricas v5 y añade en partida, cohorte y export:

- `madness_samples`, `madness_mean`, `madness_max`: cantidad, media y máximo
  de los valores regionales recibidos en fotos anuales. Cada par región/foto
  pesa igual, también en cohorte. Una región omitida no cuenta como cero;
  sin valores regionales, media y máximo son desconocidos (`null`).
- `madness_dread_approx`: suma de `madness_dread` de las fotos recibidas,
  etiquetada **Dread de Madness acumulado (aproximación)**. No integra los
  meses entre fotos, no multiplica por doce y no estima el total real ganado.
- `quickened_sites_max`: máximo recibido de `quickened_sites`.
  Sin fotos, este máximo y la aproximación de Dread son desconocidos (`null`);
  una foto que informa cero conserva ese cero observado.
- `grace_periods_count`, `grace_months_total`: cantidad de resoluciones con
  `grace_months > 0` y suma de sus meses concedidos. No se unen intervalos ni se
  deducen meses protegidos únicos o resoluciones ausentes.

La cronología conserva los objetos recibidos, incluidos los nuevos campos.
Los huecos y las capturas parciales no generan muestras sintéticas.

## Fixtures y validación

`fixtures/manifest.json` separa 19 lotes válidos, 65 lotes inválidos, un
stream completo sintético de tres lotes, tres capturas parciales y dos streams
reales del motor (12 lotes, 350 eventos). Ninguno contiene identificadores
productivos. El stream sintético incluye ambos respiros (`counter` y `silence`),
Madness, sitios acelerados, capstones, yields y rito detenido.

Los exports reales salen de `GameSession` en el commit del juego `39f3021`,
mediante `PlaytestAlignment7Tests.RealMadnessPoliciesExportNormalAndEasyBatches`.
Reproducen la política Harbinger (`terror`) con órdenes aceptadas, sin otorgar
recursos ni modificar estados: Normal con semilla `measure-0` (184 eventos,
victoria en mes 213) y Easy con `dreams` (166 eventos, victoria en mes 208).
Ambos observan Madness, sitios acelerados, `counter`, `silence`, yields y
sacrificios que adelantan el rito; Normal también incluye `manifest`. El
manifiesto conserva cobertura, procedencia y resultados esperados del resumen.

Para regenerarlos desde el repo del juego, con IDs locales de prueba:

```sh
AWAKENING_PLAYTEST_BATCH_OUTPUT=/tmp/awakening6-real-batches dotnet test core-tests/Tests --filter FullyQualifiedName~PlaytestAlignment7Tests.RealMadnessPoliciesExportNormalAndEasyBatches
```

Los UUID de eventos/partidas se generan de nuevo; se preservan las decisiones y
los resultados. El validador también comprueba los dos streams completos con
`--self-test`; los tests del Lab verifican sus resúmenes contra el manifiesto.

```sh
uv run --no-project --python 3.12 --with-requirements requirements/dev.txt python contracts/playtests/validate.py --self-test --json
uv run --no-project --python 3.12 --with-requirements requirements/dev.txt python manage.py test apps.playtests --settings=config.settings.test --noinput
```

## Migración y compatibilidad

`0013_awakening_6_alignment_7` amplía las opciones de build para admitir la
pareja nueva. No transforma partidas, no habilita recepción ni modifica rondas.
Aplicarla por el procedimiento de despliegue existente cuando se publique el
servidor; este trabajo solo prepara código local. Mantener los adaptadores y
las migraciones históricas mientras existan sus datos o colas pendientes.

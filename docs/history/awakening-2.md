> **Historical archive (gtc-web):** This document was written in Spanish during the original development of Playtest Lab inside `gtc-web`. It is preserved for historical context only and references files, settings modules, migrations, and commands that do not exist in standalone Playtest Lab. For current documentation, see [docs/architecture.md](../architecture.md), [docs/operations.md](../operations.md), [docs/versioning.md](../versioning.md), and [docs/adding-an-adapter.md](../adding-an-adapter.md).

# The Awakening — contrato de playtest v2

`adapter=awakening-2`, `schema_version=1.0`, `ruleset=alignment-3` (The Awakening 0.4.0, 2026-11-12).
El endpoint sigue siendo `POST /api/playtests/v1/batches/` y los límites compartidos están en
`v1/limits.json`.

## Qué cambia respecto de `awakening-1`

- **Acciones:** el [esquema](../../contracts/playtests/awakening-2/batch.schema.json) admite 14 acciones. Se agregan `scatter`
  (dispersar la célula ante una amenaza) y `silence` (silenciar a los testigos con Dread). Las
  otras 12 no cambian.
- **Ruleset:** solo `alignment-3`. `awakening-1` sigue aceptando `alignment-1` y `alignment-2`
  con sus 12 acciones; un lote `awakening-1` con `scatter` o `silence` se rechaza con 422.
- **Sin cambios:** eventos, campos, regiones, doctrinas, fases, reloj, reglas de secuencia y
  resumen. Los dos adaptadores comparten `apps/playtests/adapters/awakening.py`.

`spent` de las acciones nuevas sigue la regla común (diferencias de los contadores de gasto del
motor): `scatter` no gasta Influence, Dread ni seguidores, su coste es tiempo; `silence` gasta
Dread según la severidad y la doctrina. La awareness que suma una acción no forma parte de `spent`.

No comparar rondas `alignment-3` con rondas anteriores como una misma población: una amenaza
tiene ahora tres respuestas y `reveal` solo suma awareness la primera vez en cada región.

## Fixture

[`fixtures/threat-answers.json`](../../contracts/playtests/awakening-2/fixtures/threat-answers.json): partida corta con una amenaza
dispersada, otra silenciada y otra obstruida. Tiempos sintéticos.

El registro de versiones del juego está en `cd-the_awekening/docs/playtests/versiones.md`.

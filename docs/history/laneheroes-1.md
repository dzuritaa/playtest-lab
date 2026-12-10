> **Historical archive (gtc-web):** This document was written in Spanish during the original development of Playtest Lab inside `gtc-web`. It is preserved for historical context only and references files, settings modules, migrations, and commands that do not exist in standalone Playtest Lab. For current documentation, see [docs/architecture.md](../architecture.md), [docs/operations.md](../operations.md), [docs/versioning.md](../versioning.md), and [docs/adding-an-adapter.md](../adding-an-adapter.md).

# Lane Heroes — contrato de playtest v1

`adapter=laneheroes-1`, `schema_version=1.0`, `ruleset=prototype-1`.
El endpoint sigue siendo `POST /api/playtests/v1/batches/`. El registro explícito
`apps/playtests/adapters/` selecciona esquema, reglas de secuencia y resumen; los
límites compartidos permanecen en `v1/limits.json`. Awakening conserva su esquema
y sus reglas anteriores. Un adaptador desconocido responde 422; una build/ronda
incompatible, 404, sin persistencia parcial.

## Identidad y recorrido

Una partida empieza al observar la preparación y contiene un intento de combate.
Termina en victoria, derrota o abandono explícito. `playthrough_id` agrupa los
intentos de una demo dentro del mismo tester y ronda; `attempt` distingue intentos
aunque el número de partida del juego se repita al perder. `session_id` identifica
la apertura de captura. No se utilizan meses, regiones ni recursos de Awakening.

El prototipo no guarda el combate en curso. Reabrir conserva pendientes, equipo y
victorias, pero el combate sin final queda como tal; el siguiente intento abre
otra partida. Reiniciar progreso es abandono explícito cuando había captura
activa y empieza otro recorrido. Aceptar durante combate genera cobertura parcial.
No se reconstruyen decisiones, tiempos ni inicios de oleada anteriores.

## Eventos

El [esquema](../../contracts/playtests/laneheroes-1/batch.schema.json) cierra todas las propiedades y acota arrays,
identificadores, tipos, valores y tamaños. Los relojes acumulados mantienen la
partición compartida de simulación, planificación, segundo plano y excluido.

| Evento | Qué demuestra |
|---|---|
| `run_started` / `capture_started` | Contexto observado: equipo, reglas, parámetros, victorias previas, recorrido e intento. |
| `session_started` | Apertura de captura con reloj cero. |
| `equipment_changed` | Equipo realmente asignado y si hubo guía para equipar el Talismán. |
| `battle_started` | Inicio real del combate, equipo efectivo y multiplicador enemigo. |
| `wave_started` / `wave_finished` | Oleada, amenazas al comenzar y estado observado de los tres héroes. |
| `swap_performed` | Héroes/carriles intercambiados, recarga y escudo realmente añadido. |
| `swap_rejected` | Intento rechazado por recarga o destino inválido. No registra movimientos del mouse. |
| `ultimate_used` | Uso consumido, objetivos y daño/escudo/congelación realmente aplicados; cero objetivos conserva efecto cero. |
| `hero_fallen` | Héroes caídos; amenaza fatal cuando es conocida y única. |
| `reward_granted` | Talismán añadido al inventario por primera vez. |
| `run_finished` | Victoria tras tres oleadas o derrota con héroes caídos; no se infiere del silencio. |
| `run_abandoned` | Reinicio/reemplazo/salida explícita. Cerrar la aplicación no genera este evento. |
| `time_checkpoint` / `capture_gap` | Tiempo observado y límites de cobertura. |

La build guía y obliga a equipar el Talismán antes del segundo combate. Ese evento
no prueba descubrimiento espontáneo ni que el jugador comprendió su efecto.
Los intentos rechazados tampoco prueban por sí solos confusión. La duración del
bot de pruebas no es una medición humana.

## Reportes, límites y conservación

La ronda muestra intercambios, rechazos, ultimates sin objetivo, equipo guiado,
recompensas, cobertura y duración observada. La partida conserva fases y detalle
paginado de eventos. Los filtros de dificultad/región/doctrina pertenecen solo a
Awakening. La exportación declara el adaptador y mantiene permisos de proyecto.

La migración `0007` añade `summary` y `summary_version` a la propia partida y amplía
las opciones de build; no modifica los payloads históricos. La migración `0008`
conserva defaults SQL para inserciones de instancias anteriores durante un
despliegue o rollback. El resumen se guarda
en la transacción de recepción y solo se usa con su versión vigente. Reintentos
idénticos no lo duplican; llenar huecos lo recalcula. Vence y se elimina con la
partida. Las cuotas existentes estiman payloads/recibos; no representan bytes
físicos completos de PostgreSQL, índices, resúmenes, WAL o respaldos.

Los históricos sin resumen vigente usan cálculo desde eventos durante la
transición. Reconstruir antes de aumentar tráfico:

```sh
python manage.py rebuild_playtest_summaries --dry-run --settings=config.settings.prod
python manage.py rebuild_playtest_summaries --apply --limit 100 --time-budget 15 --settings=config.settings.prod
```

Repetir bloques hasta `complete=true`. Para forzar una revisión completa, usar
`--force` y continuar con `--after` igual al `next_after` devuelto. El comando
excluye vencidos y comparte el bloqueo de proyecto con recepción/purga. GET no
escribe resúmenes. No crea agregados durables que sobrevivan a la retención.

Rollback: pausar la ronda nueva y conservar las columnas y los datos. Mientras
existan colas o datos retenidos de Lane, mantener un backend que conozca ambos adaptadores. No
revertir migraciones ni borrar almacenamiento para volver al binario anterior.

## Reproducción

`fixtures/two-battles.json` es un ejemplo sintético pequeño. `native-stream.json`
proviene de los hooks reales del juego: un reinicio y dos victorias de un bot,
con parámetros normales; no es una sesión humana ni una conclusión de balance.
Las pruebas Django validan y reciben ambos ejemplos, reintentos, huecos, permisos,
resúmenes, vencimiento y reconstrucción. El archivo nativo se regenera con
`LANE_PLAYTEST_TRACE_OUTPUT` en `tests/playtest_test.gd` del checkout del juego.

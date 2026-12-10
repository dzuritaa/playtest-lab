# `laneheroes-1` Adapter Contract

- **Envelope:** `schema_version = "1.0"` ([v1/envelope.schema.json](../v1/envelope.schema.json))
- **Adapter ID:** `laneheroes-1` (status: `active` in [registry.json](../registry.json))
- **Rulesets:** `prototype-1`
- **Schema:** [batch.schema.json](batch.schema.json)
- **Fixtures:** [fixtures/manifest.json](fixtures/manifest.json)
- **Implementation:** `apps.playtests.adapters.laneheroes`

Defines combat-attempt telemetry for *Lane Heroes* (`preparation`, `battle`, `ended` phases; lane swaps, ultimates, waves, equipment changes, and rewards) using the shared v1 envelope without Awakening-specific fields.

See [docs/versioning.md](../../../docs/versioning.md) for compatibility rules and [docs/history/laneheroes-1.md](../../../docs/history/laneheroes-1.md) for the original Spanish delivery notes from `gtc-web`.

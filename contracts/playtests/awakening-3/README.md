# `awakening-3` Adapter Contract

- **Envelope:** `schema_version = "1.0"` ([v1/envelope.schema.json](../v1/envelope.schema.json))
- **Adapter ID:** `awakening-3` (status: `deprecated` in [registry.json](../registry.json))
- **Rulesets:** `alignment-3`, `alignment-4`
- **Schema:** [batch.schema.json](batch.schema.json)
- **Fixtures:** [fixtures/manifest.json](fixtures/manifest.json)
- **Implementation:** `apps.playtests.adapters.awakening3`

Adds `threat_spawned`, `threat_resolved`, `month_snapshot`, `speed_changed`, and voluntary concession (`reason = "conceded"`) on top of `awakening-2`.

See [docs/versioning.md](../../../docs/versioning.md) for compatibility rules and [docs/history/awakening-3.md](../../../docs/history/awakening-3.md) for the original Spanish delivery notes from `gtc-web`.

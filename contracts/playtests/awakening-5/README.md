# `awakening-5` Adapter Contract

- **Envelope:** `schema_version = "1.0"` ([v1/envelope.schema.json](../v1/envelope.schema.json))
- **Adapter ID:** `awakening-5` (status: `deprecated` in [registry.json](../registry.json))
- **Rulesets:** `alignment-6`
- **Schema:** [batch.schema.json](batch.schema.json)
- **Fixtures:** [fixtures/manifest.json](fixtures/manifest.json)
- **Implementation:** `apps.playtests.adapters.awakening5`

Adds `capstone_invoked`, `rite_month`, `awakening_started.required`, `action_performed.rite_advanced` for sacrifices during the rite, `threat_resolved.response = "forgotten"`, and per-talent `yields` in `month_snapshot`.

See [docs/versioning.md](../../../docs/versioning.md) for compatibility rules and [docs/history/awakening-5.md](../../../docs/history/awakening-5.md) for the original Spanish delivery notes from `gtc-web`.

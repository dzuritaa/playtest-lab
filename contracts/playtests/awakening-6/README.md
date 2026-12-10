# `awakening-6` Adapter Contract

- **Envelope:** `schema_version = "1.0"` ([v1/envelope.schema.json](../v1/envelope.schema.json))
- **Adapter ID:** `awakening-6` (status: `active` in [registry.json](../registry.json))
- **Rulesets:** `alignment-7`
- **Schema:** [batch.schema.json](batch.schema.json)
- **Fixtures:** [fixtures/manifest.json](fixtures/manifest.json)
- **Implementation:** `apps.playtests.adapters.awakening6`

Adds regional `madness`, `madness_dread`, and `quickened_sites` to `month_snapshot`, `madness_after` on `manifest`/`sacrifice` actions, and `grace_months` on `threat_resolved`.

See [docs/versioning.md](../../../docs/versioning.md) for compatibility rules and [docs/history/awakening-6.md](../../../docs/history/awakening-6.md) for the original Spanish delivery notes from `gtc-web`.

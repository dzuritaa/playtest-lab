# `awakening-4` Adapter Contract

- **Envelope:** `schema_version = "1.0"` ([v1/envelope.schema.json](../v1/envelope.schema.json))
- **Adapter ID:** `awakening-4` (status: `deprecated` in [registry.json](../registry.json))
- **Rulesets:** `alignment-5`
- **Schema:** [batch.schema.json](batch.schema.json)
- **Fixtures:** [fixtures/manifest.json](fixtures/manifest.json)
- **Implementation:** `apps.playtests.adapters.awakening4`

Replaces `doctrine_selected` with `talent_taken`, adds `bury` and `restore` actions, cornered-threat spawn tracking, `offering` threat responses, and annual snapshot talent/slot/bury counters.

See [docs/versioning.md](../../../docs/versioning.md) for compatibility rules and [docs/history/awakening-4.md](../../../docs/history/awakening-4.md) for the original Spanish delivery notes from `gtc-web`.

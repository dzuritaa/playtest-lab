# Verifiable data labels

Each scheduled `standard-1` round publishes a declaration derived from the immutable build definition, public client configuration, comment policy, contract constants and self-declared operator settings. Read it before consent; check your own local export afterwards. Optional historical adapters are not covered.

## Read and check offline

Keep the code the game shows before consent (16 hex characters, possibly grouped). Export your local record from the game’s playtest menu. [Get the verifier](standard-telemetry.md#developer-cli): download the CLI or clone this repository to run the uv script.

Download `/playtests/labels/ROUND_ID/label.json` from the operator over HTTPS. The adjacent `/playtests/labels/ROUND_ID/` page is public, in English or Spanish. Both return `Cache-Control: no-store` and `X-Robots-Tag: noindex`. The JSON ETag is its full SHA-256.

```bash
playtest label label.json --markdown
playtest verify-export export.json --label label.json --expect-sha256 "CODE_SHOWN_IN_GAME"
# From a checkout, no Django installation or server required:
uv run --script contracts/playtests/verify_export.py --label label.json export.json --expect-sha256 "CODE_SHOWN_IN_GAME"
uv run --script contracts/playtests/verify_export.py --self-test
```

Append `--json` for a machine-readable report. Exit codes: 0 pass, 1 failure or invalid input, 2 usage error. The commands never upload data. The offline wrapper installs only `jsonschema==4.23.0` through uv; after that dependency is cached, checking needs no network.

The verifier checks the closed export shape, the embedded public configuration, every batch through `apps.playtests.contract.validate_bytes`, every event through `playtest_lab.definitions.validate_events`, and deduplicated run streams through the same helpers as `playtest validate`. It checks matching destination, round, build, collection, closing time, synthetic flag and definition. Disabled comments fail; enabled comments must fit the published effective length and unique-comment count limits. The report discloses capture gaps, omitted history and unbound older exports. The first line says `LIMITED PASS` if a matching file lacks a label hash, contains no events, has capture gaps or omits history. The JSON verdict stays `pass` and the exit code stays 0. Check `export_bound` for the hash match. A true `complete_record` requires a nonempty, validated event stream without detected gaps or omissions. It cannot establish that the game recorded everything. Keep the quotes around the code when copying it with spaces. Expected hashes accept uppercase or lowercase and whitespace grouping (including Get-FileHash and certutil output hex). A supplied 16-hex prefix is reported as `prefix_matched` and is only for recognition. Full hashes are compared for export binding.

Inputs are strict JSON (duplicate keys and non-finite numbers rejected), at most 64 KiB per label and 8 MiB per export. Reports contain names, batch indexes and sequences, never comment text, property values or player/run/session/event IDs. `envelope_invalid` may carry the safe contract code in `name` and schema path in `field`.

## Version 1 format and fingerprint

`label_format` is `playtest-lab-data-label`; `label_version` is 1. Every object is closed. [The pure implementation](../playtest_lab/label.py) defines `LABEL_SCHEMA`; [the canonical synthetic fixture](../contracts/playtests/label-1/label.json) shows every field. Labels contain operator name/contact; game title/studio; destination; round IDs, close, late-upload grace and synthetic flag; envelope, adapter, random identifiers, relative clock fields, per-event sequence, run coverage (`from_start`/`partial`), session modes (`new`/`resume`/`partial`), capture-gap reasons and nullable missing-event count with its bounds, event types, outcomes and the exact build definition; comment storage, effective limits and redaction; server-added fields, retention, access and erasure declarations. No question, player profile, source revision, release notes, browser origin, ingestion budget or credential is published.

The canonical UTF-8 bytes follow RFC 8785 (JCS) within the label domain: ASCII keys, Unicode strings without normalization, booleans, null, integers and finite numbers with absolute value at most 1e9. Keys are sorted, separators have no whitespace, integral floats become integers, negative zero becomes zero, and ECMAScript decimal/exponent notation is used. Tests include Appendix B IEEE-754 vectors within this domain. The JSON endpoint serves exactly those bytes, without a trailing newline:

```bash
sha256sum label.json
# Windows PowerShell:
# Get-FileHash label.json -Algorithm SHA256
# Windows cmd:
# certutil -hashfile label.json SHA256
```

The verifier canonicalizes parsed JSON, so pretty-printed copies have the same fingerprint. The label never contains its own hash. `label_sha256` is optional in old client configurations and required to bind a new export to a declaration. The Unity SDK exposes `LabelSha256` and `LabelUrl` before consent; the tutorial shows the grouped 16-hex prefix and URL. Its local export retains the full hash.

`PLAYTESTS_OPERATOR_NAME` is 1–120 characters. Label text rejects control/format characters and line/paragraph separators at the schema boundary; game/studio models and operator settings enforce the same policy. Set `PLAYTESTS_OPERATOR_CONTACT` to a monitored public HTTPS or mailto URL before distributing settings for a new human round. Invalid values prevent startup. A missing contact blocks first opening of a human `standard-1` round. Synthetic rounds and older frozen labels can lack a contact. In that case, ask the organizer how to reach the operator privately. A published address does not prove that anyone monitors it.

To ask for server deletion, save your `tester_id` from the game or a local export. Send only this ID privately to the operator. Stopping sharing clears the Unity client's local records and leaves earlier uploads and separately saved exports in place. The operator handles [server erasure](threat-model.md) separately.

Before opening, changing names, operator settings, destination or effective comment policy changes the draft label; download the client configuration again after a change. **At first opening, the round stores immutable canonical label bytes and their full SHA-256.** The page, JSON endpoint and client configuration use that snapshot thereafter, even after game/studio renames or server settings/policy changes. Pause and resume keep the same snapshot. A closed or revoked round cannot reopen; create a new round to publish changed declarations. Existing opened `standard-1` rounds are snapshotted by migration using settings at upgrade time; their earlier consent bytes cannot be reconstructed. Existing exports made before this upgrade may fail binding and must not be treated as renewed consent. The endpoint is not a label history. The player keeps the code shown at consent and compares against it; keeping a copy of the original JSON is not required. Hashes establish content equality, not authorship.

Setting a scheduled close makes a draft label public to anyone with the round link, including before the build is released. The UUID is unguessable, but the link reveals the title, studio and build definition to its holder.

## Finding codes

| Code | Severity | Meaning |
|---|---|---|
| `label_hash_mismatch` | fail | Supplied full hash or prefix differs. |
| `export_bound_to_other_label` | fail | Embedded full hash differs. |
| `export_not_bound` | warning | Older configuration has no hash; declarations still checked. |
| `configuration_differs_from_label` | fail | A public configuration field differs (field name only). |
| `envelope_invalid` | fail | Shared envelope/adapter validation rejected a batch. |
| `identifier_mismatch` | fail | Batch adapter/collection/round/build differs. |
| `undeclared_comment` | fail | Comment recorded although label says comments are not stored. |
| `undeclared_checkpoint` | fail | Checkpoint name is absent from the definition. |
| `undeclared_custom_event` | fail | Custom event name is absent. |
| `undeclared_property` | fail | Property name is absent. |
| `missing_property` | fail | A declared required property is missing. |
| `value_not_declared` | fail | Declared property's type, range or option rejects its value. |
| `comment_limit_exceeded` | fail | Effective length or distinct comments-per-run limit exceeded. |
| `conflicting_local_event` | fail | Duplicate local event has different content or session. |
| `stream_invalid` | fail | Shared sequence/clock/lifecycle validation failed, or one run changed coverage between batches. |
| `capture_gaps` | info | Run stream is incomplete or has capture gaps. |
| `history_omitted` | info | SDK omitted observations; check is partial. |

`not_checked` always lists `other_network_channels`, `server_storage_and_deletion`, `operator_identity`, `wall_clock_window`, `network_metadata`; it adds `omitted_history` when applicable. Invalid input stops before record checks; human output starts with `FAIL  Invalid input`. Finding classification only describes failures decided by shared validators; it does not substitute a second event validator.

## 1. What the label proves and what it does not

The label is a **declaration bound to enforcement**, not a certificate. The claims below are worded so a technical reviewer can check each one against the code.

### What a PASS establishes

When `verify-export` passes, these statements hold for the files checked:

1. **Same label as at consent.** The label file's SHA-256 equals the `label_sha256` stored in the build's client configuration, which the export embeds. If the player also passes `--expect-sha256` (the value shown at consent), the label is the one displayed then. If the export has no `label_sha256` (an older build), the tool says the export is "not bound" and checks declarations only.
2. **Same collection target.** The configuration the game used names the same server, round, build, collection, closing time, synthetic flag and definition as the label.
3. **Everything recorded is declared.** Every batch in the export passes the closed v1 envelope and `standard-1` schemas, and the export has no comment if the label says comments are not stored. Every event type, checkpoint, custom event, property name and property value (type, bounds, predefined options) is declared in the label's definition. These are the same checks the server applies before storing a batch.

### What the label states that the export cannot show

These come from the published server code, not from the player's file. The label and the page say so.

- The reference server rejects undeclared checkpoints, events and properties at ingestion (closed schemas plus definition check). It discards comments when the round does not store them (`ingestion.py:338`). It sets expiry six calendar months after first receipt (`contract_limits.six_months_after`). These hold **if the operator runs unmodified Playtest Lab code**. The label cannot prove which code the operator runs.

### What the label does not prove (stated on the page and in the docs)

| Limit | Why | What we say |
|---|---|---|
| **Other channels in the game** | The game binary can ship other SDKs (ads, analytics, crash reporting) or make its own network calls. No server can prove what a client binary sends. The threat model already rules out client attestation (`docs/threat-model.md`, "No client attestation / DRM"). | "This label covers data sent through Playtest Lab. It does not cover other code in the game." |
| **What the server stores, copies or deletes** | Purge execution, backups and database access are up to the host. Readiness fails when the purge is stale, but only the operator sees that. | "Retention is enforced by scheduled purge in the published code; the label cannot show that this operator runs it or what backups hold." |
| **Operator identity** | The name and contact are self-declared environment settings. There is no PKI and no signature. | "Declared by the operator; not verified by Playtest Lab." |
| **Completeness of the local record** | The SDK caps history at 1,024 observations, expires it after 7 days and discloses `history_omitted`. Dropped records cannot be checked. | The verifier reports `history_omitted` and marks the check as partial. |
| **Integrity of the export file** | The export is the player's own editable file. A PASS lets a player check their own record. It is not evidence against a player, and an operator cannot use it as certification. | "This check is for your own record." |
| **Harmlessness of declared fields** | A declared integer or option can still describe a person (for example, `age_band`). | The label makes such fields visible before consent. Judging them is up to the reader. |
| **Network metadata** | IP address and User-Agent reach the host like any HTTP request. The reference Nginx turns off access logs on playtest routes, and the app does not store them. Neither can be checked from outside. | Stated in plain words on the page. |
| **Wall-clock window** | Exported events carry relative clocks, not wall time. | The window is declared and enforced by the server; the verifier lists it as "not checked". |
| **Legal compliance** | — | The label is not a compliance statement (LOPDP, GDPR, COPPA). |
| **Authorship of the label** | A hash identifies content, not its author. Authority comes from fetching the label over HTTPS from the operator's server. | Authority comes from the HTTPS URL you fetched it from; compare it with the declared destination ("Data is sent to"). Signatures are out of scope. |
| **Short hash at consent** | A 16-hex prefix lets a person recognize the label. It does not resist an adversary. | The verifier always compares the full 64-hex hash stored in the export. |

**One-sentence claim a reviewer can accept:** *Each round publishes a machine-readable label derived from the same build definition the server enforces, and a player can check offline that everything in their own local record is declared on the label they agreed to; the check covers the Playtest Lab channel, not the rest of the game, and not what the operator does with stored data.*


## Deferred work

Signed labels, public label history, binary auditing, other SDKs/engines, player-initiated deletion authorization and legal mappings remain out of scope. Comprehension testing with players, teachers and parents is future co-design work; synthetic fixtures and a screenshot do not establish that people understand the label.

# Governance

Playtest Lab currently has one maintainer, **David Zurita** (GitHub: [dzuritaa](https://github.com/dzuritaa)). The maintainer decides which changes are merged and released. There is no committee, elected representation, shared custody, or guaranteed maintenance service. Using or contributing to the project does not give someone merge access or a vote.

## Proposals and objections

Anyone, including a player, educator, or studio, can [open an issue](https://github.com/dzuritaa/playtest-lab/issues) to propose or object to a contract, event, default, or documentation change. No code contribution is required. Use the [proposal or objection form](https://github.com/dzuritaa/playtest-lab/issues/new?template=proposal_or_objection.yml), or comment on an existing issue to disagree with a proposal.

Describe the design question, the event or field affected, why it is needed or harmful, and a smaller alternative if possible. For an objection, explain the privacy, consent, accessibility, or compatibility concern. Use fictional examples: never post player telemetry, identifiers, credentials, or deletion requests containing private records. Report vulnerabilities through [SECURITY.md](SECURITY.md), and direct a player's server-data deletion request to the operator of that installation.

The maintainer evaluates proposals and objections. Contract-change pull requests should link the proposal, record the decision and reasons, and address unresolved objections explicitly, including a reason when an objection is not adopted. This is a public review process, not a promise of consensus, a response deadline, or independent appeal. [CONTRIBUTING.md](CONTRIBUTING.md) describes implementation and verification requirements; the [Code of Conduct](CODE_OF_CONDUCT.md) applies to participation. There is currently no second person to review a Code of Conduct report or an objection about the maintainer's own conduct or decisions. Until one exists, such reports can still be filed privately, and the decision and its reasons will be recorded; this is a known limit, not an independent process.

## Contract and event decisions

The maintainer accepts or rejects upstream contract versions under the existing [versioning and compatibility rules](docs/versioning.md). Breaking transport changes require a new envelope and endpoint; changes to an adapter's events or invariants require a new adapter version. Published fixtures retain their meaning. Derived summary changes use a summary version and rebuild rather than rewriting raw observations. Adapter retirement follows the documented upload-window and retention requirements.

For `standard-1`, each installation's operator chooses checkpoints and typed custom events for a build. The definition is immutable once saved: a changed observation requires a new build, not an edit to old evidence. This does not itself change the shared wire contract or require upstream approval. Players can decline collection or stop sharing through the integrated client's consent controls; those controls do not give players an upstream contract vote. The integrator must explain collection, and the host operator controls access, server-side deletion, and backups.

## Continuity if the maintainer stops

The [MIT license](LICENSE) allows others to retain, modify, redistribute, fork, and self-host the published code, with its license notice. An existing installation does not require a GTC account or a maintainer-operated service. Operators can retain a source copy and locked dependencies, keep their own database backups, export review data as JSON, and run the documented purge and erasure commands without the upstream maintainer. See [operations](docs/operations.md) and [deployment and backup restoration](deploy/README.md), including reapplying the hash-only erasure ledger after a restore.

Detailed observations expire after six calendar months from first ingestion. Operators must keep scheduled purge running, verify its heartbeat, and manage backups; generalized design decisions survive telemetry deletion. A fork or export does not remove those responsibilities or automatically transfer a hosted installation, credentials, repository access, or release authority. There is currently no designated successor or co-maintainer, and continued hosting, security updates, and support are not guaranteed if the maintainer is unavailable.

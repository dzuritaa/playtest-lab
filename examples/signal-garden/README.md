# Signal Garden: independent synthetic integration

Signal Garden is a fictional relay puzzle used to test the generic path. It is not a published game or an external studio pilot. Its checkpoints are `workshop_entered`, `relay_repaired`, `garden_powered`; `relay_attempt` records `solved`, `rotations` and `tool`. None requires a custom Python adapter or report template.

Start with `playtest init --manifest --server-url <server> --project-id <project>`, then copy the definition from `playtest.spec.example.json` into your generated manifest. Preserve the generated IDs and upcoming closing time: the example's IDs/date are illustrative. Follow [the complete CLI workflow](../../docs/agent-workflow.md), keeping this integration in a synthetic round.

The HTTP integration test (`IndependentCliTests`) uses a real local HTTP server and the CLI to validate, dry-run, apply twice, export client configuration, open a round, ingest independent events, read status/report, and create another build with a new event and an empty human round. It checks idempotence, custom property reporting and separation of synthetic data. The optional Unity integration below drives the existing SDK with the same public configuration.

## Unity SDK integration

Copy `Unity/` into an isolated Unity 6 project's `Assets/Tests/SignalGarden`, install the SDK as a local package and the Unity Test Framework. Generate/export a synthetic round configuration with the CLI. Set `PLAYTEST_LAB_INDEPENDENT_CONFIG` to its absolute path and `PLAYTEST_LAB_INDEPENDENT_EXPORT` to a new export path. Run the `SignalGardenIntegrationTests` PlayMode test. This invokes the SDK's normal consent, capture, HTTP queue, receipt handling and local export; it rejects human-round configurations. No read/configuration credential is passed to Unity.

Afterwards, use `playtest status`, `playtest report`, and `playtest validate <local-export>` to check the received run and exported record. The test's consent action is synthetic automation, not evidence of a person consenting or understanding a game.

## Local execution evidence

The [recorded synthetic result](../../docs/evidence/independent-cli.json) comes from Unity 6.3.25f1 driving the SDK against an isolated core-only server, then reading status/report and validating the player export with the native Linux CLI. Six observations were received and the local export had no capture gaps. This verifies integration, not player behavior or an external developer’s autonomy.

## External pilot still required

Give a developer who did not author Playtest Lab an installed server, project credential, native CLI, SDK and public documentation. Ask them to instrument their own game, without supplying extra instructions during the attempt. They choose the design question and observations.

Record time to first accepted run, rejected events, each assistance request or panel intervention, and the first useful observation. They then add an event in a new build, run a separate human round with opt-in and record which design decision its evidence supports. A second attempt must use only the corrected public documentation.

Acceptance: independent completion without server/template changes or author assistance, useful self-defined observations, successful next-build iteration, and an explicit account of evidence limits. Do not label an automated SDK run, this fictional puzzle or an author-assisted session as an external pilot or proof of autonomous LLM use.

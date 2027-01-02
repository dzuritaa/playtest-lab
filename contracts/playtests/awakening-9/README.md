# Awakening 9 · The relic and the counter-ritual

Game 0.16.0 uses `awakening-9` with `alignment-14` and the existing 1.0 envelope. Keep the [v8 contract](../awakening-8/) for batches from earlier builds. Register a separate build and round before testing the new client.

## Changes from v8

- `run_started` and `capture_started` require boolean `legacy`. A migrated campaign reports `true`, even though this build sends `alignment-14`. Use the Campaign filter to separate those runs. The origin is unknown when the first event is missing.
- `page_opened` can occur during expansion, alignment or awakening. The game offers one to four choices. The affordable subset can be empty. The three new page IDs and their commands appear below.
- `action_performed` also accepts `intercept` and `sabotage`. The recorded region is the target. Follow the timeline to see whether the player recruited, sent a whisper or took a different action after the relic.
- `month_snapshot` and `investigation_changed` carry the integer fields `knowledge` (0–4), `circles` (0–3 active) and `containment` (0–48 points). The cult's own protection against the Breach is a separate mechanic.
- `investigation_changed` also requires `clue` (origin region), `target` (Vale's destination), `due` (absolute month, 0–248) and `diverted` (boolean). An empty region means none. A future due month without a destination can indicate a respite. Compare the origin and destination to follow a decoy.
- `run_finished` accepts `lost` with reason `contained` in months 216–224. Three circles contributing one point each per month from month 201 can reach 48 in month 216.

| Page | Commands |
| --- | --- |
| `relic` | `kill_witnesses`, `allow_inquiry`, `wake_relic` |
| `revelation` | `read_wire` |
| `translation` | `take_manuscript`, `summon_storm`, `turn_bell`, `let_pass` |

The run detail shows the last recorded investigation state. Points may advance between observations. Use the terminal reason to count defeats by containment. Missing actions or events in partial or interrupted captures cannot establish that a player ignored an option.

[Sample batch](fixtures/relic.json) · [Schema](batch.schema.json)

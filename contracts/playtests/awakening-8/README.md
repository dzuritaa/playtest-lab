# Awakening 8 · narrative pages

| Game version | Ruleset |
| --- | --- |
| 0.12.0 | `alignment-10` |
| 0.13.0 | `alignment-11` |
| 0.14.0 | `alignment-12` |
| 0.15.0 | `alignment-13` |

All four versions use the same event format. The ruleset on `run_started` or `capture_started` must match the build. Builds using `alignment-8` or `alignment-9` stay on [awakening-7](../awakening-7/).

Awakening 0.12.0 keeps the v7 event shapes and adds `page_opened`: the narrative page (`page`), its region, the Influence held, the choices offered and the ones the player could pay (`legal`, always a subset of `choices`). The game sends this event each time a page becomes current. An empty `legal` list means the player could afford none of the offered choices. A missing action may reflect incomplete capture. It does not establish that a player ignored the page.

The action list adds the choices of the pact, the sleepless ward and the census. A choice can spend Influence and followers at once.

In `alignment-13`, the census page and the payment can refer to different regions. The region on `page_opened` identifies the largest active cell. The region on the `yield_names` action identifies the cell that pays.

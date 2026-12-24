# Playtest Lab product vision

**A small game team should be able to decide what to change in its next build and test that decision with players who choose whether to share their data.**

Our first priority is **independent studios in Latin America testing their own games**. We want a small team to be able to run a playtest on a limited budget, control its data and explain the evidence behind a decision. Students, teachers and game jam organizers can use the same process to learn how to test a design.

Players should know what the game will record before they decide. They should be able to decline and keep playing, or opt in and check their own record afterward.

## The problems we work on

| What gets in the way | What Playtest Lab should make possible |
| --- | --- |
| A team sees that few runs reached a checkpoint. It cannot tell where the recording stopped. | Inspect the sequence of events, coverage and gaps before interpreting the count. |
| A designer wants to test a different idea but adding an observation requires custom server work. | Define checkpoints and events for a new build using the standard integration. Keep earlier definitions intact. |
| A player has to decide whether to share without knowing what will leave their device. | Explain the round before consent, let the player decline and give them a way to check their own record. |
| The team loses the reasoning behind a change between builds. | Keep the question, evidence, limitations, decision and follow-up together, even after detailed records expire. |

## From a question to a second playtest

A dashboard can tell a team how many runs reached a checkpoint. Playtest Lab connects that count to a **design decision the team can revisit**. Start with the decision at stake, then choose the smallest set of observations that could change it.

Consider the fictional puzzle in [Signal Garden](docs/walkthrough.md#3-read-observations-with-their-limits).

1. **Ask.** Does the cue help players notice the prism before they try to repair the relay?
2. **Observe.** Record which tool they try first and whether they repair the relay. Explain those events to players before the round.
3. **Check the evidence.** The synthetic demo has three observed runs, two endings and only one complete recording. A missing first attempt could change the answer. Ask players what they noticed before concluding that they missed the cue.
4. **Decide.** Write down whether to change the cue, leave it alone or gather better evidence. Include what would make the team reconsider.
5. **Test again.** Run a separate round on the next build. Compare the same observations where the definitions and conditions still match. Record what remains uncertain.

This example illustrates a method. The demo cannot establish how real players perceive the puzzle.

## Five principles for product decisions

- **Accessibility.** A developer should be able to connect a game using public instructions and familiar tools. Teachers should be able to demonstrate the workflow with synthetic data.
- **Autonomy.** Teams choose their host and retain access to their data. The [MIT license](LICENSE), documented contracts and exports let them continue without a GameTime Continuum account.
- **Player privacy.** Collect only what the question requires. Make sharing voluntary and explain how to stop, export retained records and request deletion. Keep detailed data for a limited time.
- **Evidence-based design.** Show sample size, missing observations and competing explanations. Gameplay events describe actions. Interviews and observation can help explain intent.
- **Iteration.** Make it easy to revisit a decision in another round. Preserve the reasoning without copying private player records into long-lived notes.

## Scope and trade-offs

Playtest Lab focuses on short playtests of a particular build. Continuous tracking across games, advertising profiles and automated judgments of player skill or enjoyment fall outside that purpose. Teams can use other analysis tools, including their own AI tools, without making any external service a prerequisite for reviewing a round.

The [data label and offline verifier](docs/data-label.md) let players compare a supplied export with the round's declarations. That check cannot prove that other game code sent nothing else or that the operator deleted every copy.

When proposing a feature, describe the decision it helps someone make, the evidence it needs and how to test whether it helped. Could the same question be answered with less data? What happens when a player declines or a recording is incomplete? For example, showing the coverage behind a checkpoint count helps a team decide whether to repeat a test. A permanent player identifier adds risk without helping answer that question.

In the long run, a studio should be able to switch engines or hosts and keep the same research process and player safeguards. The [Unity 6 desktop SDK](packages/unity/README.md) is the first supported integration. Pilot feedback should guide which platforms come next.

## How we will measure progress

**Our first external pilot succeeds when a studio uses evidence from its own game to make a design decision and tests that decision in another build without help from GameTime Continuum.** A change that fails to improve the experience can still teach the team something. The test is whether the team can explain what it learned and decide what to do next.

For each [independent pilot](docs/standard-telemetry.md#pilot-acceptance), record time to the first accepted run and the first useful observation separately. Track where teams need help, whether they can explain a limitation and how many return to check a decision in another build. Ask players to show how they would decline, inspect a record and find the deletion contact.

Report the number of teams that started alongside the number that reached each step. Separate assisted sessions from independent attempts and synthetic checks from human playtests. A finding of insufficient evidence is useful when the team can explain what to test next.

See the [roadmap](README.md#roadmap) for current priorities and [governance](GOVERNANCE.md) for how to propose changes.

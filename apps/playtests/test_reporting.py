from django.test import SimpleTestCase

from adapters_builtin.awakening_reporting import summarize_run


def event(sequence, kind, *, phase="playing", clock=0, simulation=0, background=0, excluded=0, data=None):
    return {
        "sequence": sequence,
        "type": kind,
        "phase": phase,
        "game_month": 0,
        "clock": {
            "elapsed_ms": clock,
            "simulation_ms": simulation,
            "planning_ms": clock - simulation - background - excluded,
            "background_ms": background,
            "excluded_ms": excluded,
        },
        "data": data or {},
    }


class ReportingTests(SimpleTestCase):
    def test_first_received_power_is_unknown_for_partial_capture(self):
        rows = [
            ("a", event(1, "capture_started", data={"difficulty": "normal", "seed": "fixture"})),
            ("a", event(2, "session_started")),
            (
                "a",
                event(
                    3,
                    "action_performed",
                    clock=1000,
                    data={
                        "action": "recruit",
                        "region": "africa",
                        "spent": {"influence": 30, "dread": 0, "followers": 0},
                    },
                ),
            ),
        ]
        report = summarize_run(rows, "partial")
        self.assertIsNone(report["first_action"])

    def test_session_counters_and_transition_intervals_are_not_double_counted(self):
        rows = [
            ("a", event(1, "run_started", phase="placing", data={"difficulty": "normal", "seed": "known"})),
            ("a", event(2, "session_started", phase="placing")),
            ("a", event(3, "starting_region_selected", clock=1000, data={"region": "africa"})),
            (
                "a",
                event(
                    4,
                    "action_performed",
                    clock=5000,
                    simulation=2000,
                    background=1000,
                    data={
                        "action": "recruit",
                        "region": "africa",
                        "spent": {"influence": 30, "dread": 0, "followers": 0},
                    },
                ),
            ),
            ("a", event(5, "phase_changed", phase="alignment", clock=9000, simulation=5000, background=1000)),
            ("b", event(6, "session_started", phase="alignment")),
            (
                "b",
                event(
                    7,
                    "awakening_started",
                    phase="awakening",
                    clock=2000,
                    simulation=1000,
                    data={"spent": {"influence": 0, "dread": 100, "followers": 0}},
                ),
            ),
            (
                "b",
                event(
                    8,
                    "run_finished",
                    phase="ended",
                    clock=6000,
                    simulation=4000,
                    data={"outcome": "won", "reason": "awakened"},
                ),
            ),
        ]
        report = summarize_run(rows, "from_start")
        self.assertEqual(report["clock"]["elapsed_ms"], 15000)
        self.assertEqual(report["observed_ms"], 14000)
        self.assertEqual(report["sessions"], 2)
        self.assertEqual([phase["observed_ms"] for phase in report["phases"]], [1000, 7000, 2000, 4000])
        self.assertEqual(report["first_action"], "recruit")
        self.assertEqual(report["starting_region"], "africa")
        self.assertEqual(report["spent"], {"influence": 30, "dread": 100, "followers": 0})
        self.assertTrue(report["complete"])
        self.assertTrue(all(phase["bounded"] for phase in report["phases"]))

    def test_gap_keeps_counter_totals_but_does_not_assign_crossed_phase(self):
        rows = [
            ("a", event(1, "run_started", phase="placing", data={"difficulty": "easy"})),
            ("a", event(2, "session_started", phase="placing")),
            (
                "a",
                event(
                    5,
                    "action_performed",
                    clock=6000,
                    data={
                        "action": "expand",
                        "region": "europe",
                        "spent": {"influence": 40, "dread": 0, "followers": 0},
                    },
                ),
            ),
        ]
        report = summarize_run(rows, "from_start")
        self.assertEqual(report["observed_ms"], 6000)
        self.assertEqual(report["unattributed_clock"]["planning_ms"], 6000)
        self.assertEqual(report["missing_sequences"], 2)
        self.assertIsNone(report["first_action"])
        self.assertIsNone(report["starting_region"])
        self.assertEqual(report["outcome"], "unfinished")

    def test_later_gap_does_not_erase_known_first_choice(self):
        rows = [
            ("a", event(1, "run_started", phase="placing", data={"difficulty": "easy"})),
            ("a", event(2, "session_started", phase="placing")),
            ("a", event(3, "starting_region_selected", data={"region": "africa"})),
            (
                "a",
                event(
                    4,
                    "action_performed",
                    data={
                        "action": "recruit",
                        "region": "africa",
                        "spent": {"influence": 0, "dread": 0, "followers": 0},
                    },
                ),
            ),
            ("a", event(7, "time_checkpoint", clock=5000)),
        ]
        report = summarize_run(rows, "from_start")
        self.assertEqual(report["first_action"], "recruit")
        self.assertEqual(report["missing_sequences"], 2)

    def test_capture_gap_before_first_power_and_missing_start_stay_unknown(self):
        rows = [
            ("a", event(1, "run_started", phase="placing", data={"difficulty": "normal"})),
            ("a", event(2, "capture_gap", phase="placing", clock=1000)),
            (
                "a",
                event(
                    3,
                    "action_performed",
                    clock=2000,
                    data={
                        "action": "recruit",
                        "region": "africa",
                        "spent": {"influence": 0, "dread": 0, "followers": 0},
                    },
                ),
            ),
        ]
        report = summarize_run(rows, "from_start")
        self.assertIsNone(report["first_action"])
        self.assertEqual(report["capture_gaps"], 1)
        self.assertEqual(report["unattributed_clock"]["elapsed_ms"], 2000)
        no_start = summarize_run(rows[2:], "from_start")
        self.assertIsNone(no_start["difficulty"])
        self.assertIsNone(no_start["first_action"])
        self.assertEqual(no_start["unattributed_clock"]["elapsed_ms"], 2000)

    def test_cohort_median_declares_finished_sample_and_unfinished_runs(self):
        from adapters_builtin.awakening_reporting import summarize_cohort

        reports = []
        for status, duration in [("won", 1000), ("lost", 3000), ("unfinished", 100000), ("abandoned", 500)]:
            report = summarize_run([("a", event(3, "time_checkpoint", clock=duration))], "partial")
            report.update(outcome=status, tester_id="one")
            reports.append(report)
        cohort = summarize_cohort(reports)
        self.assertEqual(cohort["finished_median_ms"], 2000)
        self.assertEqual(cohort["finished"], 2)
        self.assertEqual(cohort["unfinished"], 1)
        self.assertEqual(cohort["abandoned"], 1)
        self.assertEqual(cohort["testers"], 1)
        self.assertEqual(cohort["runs"], 4)
        self.assertEqual(cohort["choices"]["first_action"][0]["count"], 4)
        self.assertEqual(cohort["finished_incomplete"], 2)

"""Localization tests: English source strings and compiled Spanish catalog."""

from django.core.exceptions import ValidationError
from django.core.management import load_command_class
from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils.translation import override

from .adapters import ADAPTERS
from .models import PlaytestBuild, PlaytestMembership, PlaytestProject
from .replay import replay
from .test_ingestion_incremental import STREAMS, load_stream
from .test_review import ReviewFixture


class LocalizationTests(ReviewFixture):
    def test_review_round_renders_in_english_and_spanish(self):
        self.client.force_login(self.reviewer)
        url = self.route()

        en = self.client.get(url, HTTP_ACCEPT_LANGUAGE="en")
        self.assertEqual(en.status_code, 200)
        self.assertContains(en, '<html lang="en">')
        self.assertContains(en, "Observed choices")
        self.assertContains(en, "Apply filter")
        self.assertContains(en, "Download per-run details")
        self.assertContains(en, "Record a gameplay decision")
        self.assertContains(self.client.get(url, {"decision": "new"}, HTTP_ACCEPT_LANGUAGE="en"), "Save decision")
        self.assertContains(en, "Difficulty")
        self.assertContains(en, "First power")

        es = self.client.get(url, HTTP_ACCEPT_LANGUAGE="es")
        self.assertEqual(es.status_code, 200)
        self.assertContains(es, '<html lang="es">')
        self.assertContains(es, "Elecciones observadas")
        self.assertContains(es, "Aplicar filtro")
        self.assertContains(es, "Descargar detalle por partida")
        self.assertContains(es, "Registrar una decisión de gameplay")
        self.assertContains(self.client.get(url, {"decision": "new"}, HTTP_ACCEPT_LANGUAGE="es"), "Guardar decisión")
        self.assertContains(es, "Dificultad")
        self.assertContains(es, "Primer poder")

    def test_index_and_run_follow_active_language(self):
        self.client.force_login(self.reader)

        index_en = self.client.get(reverse("playtests:index"), HTTP_ACCEPT_LANGUAGE="en")
        self.assertContains(index_en, '<html lang="en">')
        self.assertContains(index_en, "Your games")
        self.assertContains(index_en, "Review rounds")

        index_es = self.client.get(reverse("playtests:index"), HTTP_ACCEPT_LANGUAGE="es")
        self.assertContains(index_es, '<html lang="es">')
        self.assertContains(index_es, "Tus juegos")
        self.assertContains(index_es, "Revisar rondas")

        run_en = self.client.get(self.route("run"), HTTP_ACCEPT_LANGUAGE="en")
        self.assertContains(run_en, '<html lang="en">')
        self.assertContains(run_en, "Chronological timeline")
        self.assertContains(run_en, "Download run")

        run_es = self.client.get(self.route("run"), HTTP_ACCEPT_LANGUAGE="es")
        self.assertContains(run_es, '<html lang="es">')
        self.assertContains(run_es, "Recorrido cronológico")
        self.assertContains(run_es, "Descargar recorrido")

    def test_error_messages_translate_for_active_locale(self):
        self.client.force_login(self.reader)

        bad_en = self.client.get(self.route(), {"difficulty": "bogus"}, HTTP_ACCEPT_LANGUAGE="en")
        self.assertEqual(bad_en.status_code, 400)
        self.assertEqual(bad_en.content.decode(), "Invalid filter.")

        bad_es = self.client.get(self.route(), {"difficulty": "bogus"}, HTTP_ACCEPT_LANGUAGE="es")
        self.assertEqual(bad_es.status_code, 400)
        self.assertEqual(bad_es.content.decode(), "Filtro no válido.")


class DomainLocalizationTests(SimpleTestCase):
    def test_model_metadata_and_validation_follow_active_language(self):
        for language, project, role, error in (
            ("en", "Playtest Lab project", "Reader", "Unknown adapter."),
            ("es", "proyecto de Playtest Lab", "Lector", "Adaptador desconocido."),
        ):
            with self.subTest(language=language), override(language):
                self.assertEqual(str(PlaytestProject._meta.verbose_name), project)
                self.assertEqual(str(PlaytestMembership.Role.labels[0]), role)
                with self.assertRaises(ValidationError) as caught:
                    PlaytestBuild(adapter="unknown").clean()
                self.assertEqual(caught.exception.message_dict, {"adapter": [error]})

    def test_summary_ids_survive_locale_changes_and_labels_translate_at_render_time(self):
        for adapter, files in STREAMS.values():
            envelope, items = load_stream(files)
            summaries = []
            for language in ("en", "es"):
                with override(language):
                    _, report, state = replay(adapter, items, envelope["coverage"])
                    summaries.append(report)
                    self.assertEqual(state.result(), report)
            with self.subTest(adapter=adapter):
                self.assertEqual(summaries[0], summaries[1])

                # No translated strings may enter durable derived JSON.
                def check_ids(value):
                    if isinstance(value, dict):
                        self.assertNotIn("label", value)
                        self.assertNotIn("reason_label", value)
                        for child in value.values():
                            check_ids(child)
                    elif isinstance(value, list):
                        for child in value:
                            check_ids(child)

                check_ids(summaries[0])
                state_version = ADAPTERS[adapter].state_version
                assert state_version is not None
                self.assertTrue(state_version.endswith(ADAPTERS[adapter].summary_version))

        telemetry = {"telemetry_v3": True, "reasons": [{"id": "conceded", "count": 1}]}
        template = "adapters_builtin/awakening/_awakening3.html"
        with override("en"):
            en = render_to_string(template, {"telemetry": telemetry, "cohort": True})
        with override("es"):
            es = render_to_string(template, {"telemetry": telemetry, "cohort": True})
        self.assertIn("Voluntary concession: 1", en)
        self.assertIn("Cierre voluntario: 1", es)

    def test_import_help_is_a_plain_string_for_argparse(self):
        command = load_command_class("apps.playtests", "import_playtest_config")
        self.assertIsInstance(command.help, str)
        parser = command.create_parser("manage.py", "import_playtest_config")
        self.assertIn("--include-runs", parser.format_help())

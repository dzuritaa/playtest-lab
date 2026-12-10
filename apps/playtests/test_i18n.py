"""Localization tests: English source strings and compiled Spanish catalog."""

from django.urls import reverse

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
        self.assertContains(en, "Download summary")
        self.assertContains(en, "Save decision")
        self.assertContains(en, "Difficulty")
        self.assertContains(en, "First power")

        es = self.client.get(url, HTTP_ACCEPT_LANGUAGE="es")
        self.assertEqual(es.status_code, 200)
        self.assertContains(es, '<html lang="es">')
        self.assertContains(es, "Elecciones observadas")
        self.assertContains(es, "Aplicar filtro")
        self.assertContains(es, "Descargar resumen")
        self.assertContains(es, "Guardar decisión")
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

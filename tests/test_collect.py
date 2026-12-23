#!/usr/bin/env python3
"""Testes das regras duras do coletor. Somente biblioteca padrão."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import collect  # noqa: E402


class TestExtractNumbers(unittest.TestCase):
    def test_rejects_absurd_death_count(self):
        # Falha real do Open Outbreak: "175 216" mortes na tabela.
        result = collect.extract_numbers(
            "Mortes 175216 máximo em 7 dias; 9 casos confirmados")
        self.assertFalse(result["reliable"])
        self.assertIsNone(result["deaths"])
        self.assertIsNone(result["confirmed"])

    def test_rejects_year_as_case_count(self):
        result = collect.extract_numbers(
            "Em 2026 casos confirmados de MERS foram relatados na China")
        self.assertIsNone(result["confirmed"])

    def test_rejects_percentage(self):
        result = collect.extract_numbers(
            "Letalidade de 37% mortes entre os casos notificados")
        self.assertIsNone(result["deaths"])

    def test_accepts_portuguese_number_words(self):
        result = collect.extract_numbers(
            "China confirma três casos confirmados de MERS, incluindo uma morte")
        self.assertTrue(result["reliable"])
        self.assertEqual(result["confirmed"], 3)
        self.assertEqual(result["deaths"], 1)

    def test_accepts_english_number_words(self):
        result = collect.extract_numbers(
            "Three confirmed cases of MERS, including one death, in Urumqi")
        self.assertTrue(result["reliable"])
        self.assertEqual(result["confirmed"], 3)
        self.assertEqual(result["deaths"], 1)

    def test_accepts_digits_next_to_keyword(self):
        result = collect.extract_numbers(
            "367 contatos sob observação; 3 casos confirmados e 1 morte")
        self.assertEqual(result["confirmed"], 3)
        self.assertEqual(result["deaths"], 1)

    def test_deaths_cannot_exceed_confirmed(self):
        result = collect.extract_numbers(
            "Relato fala em 2 casos confirmados e 5 mortes")
        self.assertFalse(result["reliable"])
        self.assertIsNone(result["confirmed"])
        self.assertIsNone(result["deaths"])

    def test_absence_is_none_not_zero(self):
        result = collect.extract_numbers(
            "OMS investiga origem de casos de MERS na China")
        self.assertTrue(result["reliable"])
        self.assertIsNone(result["confirmed"])
        self.assertIsNone(result["suspected"])
        self.assertIsNone(result["deaths"])

    def test_suspected_extracted_separately(self):
        result = collect.extract_numbers(
            "Autoridades investigam quatro casos suspeitos de MERS")
        self.assertEqual(result["suspected"], 4)
        self.assertIsNone(result["confirmed"])

    def test_number_without_keyword_not_extracted(self):
        result = collect.extract_numbers(
            "367 pessoas tiveram contato com os pacientes de MERS")
        self.assertIsNone(result["confirmed"])
        self.assertIsNone(result["suspected"])
        self.assertIsNone(result["deaths"])


class TestClassification(unittest.TestCase):
    def test_who_is_official(self):
        self.assertEqual(collect.classify("https://www.who.int/news/item/x"),
                         "official")

    def test_ecdc_is_official(self):
        self.assertEqual(
            collect.classify("https://www.ecdc.europa.eu/en/news-events/x"),
            "official")

    def test_gov_domains_are_official(self):
        for url in ("https://www.gov.br/saude/x",
                    "https://www.cdc.gov/mers/x",
                    "https://www.gov.uk/government/news/x",
                    "https://www.moh.gov.sa/x"):
            self.assertEqual(collect.classify(url), "official", url)

    def test_media_is_not_official(self):
        for url in ("https://www.bbc.com/news/x",
                    "https://www.uol.com.br/vivabem/x",
                    "https://g1.globo.com/saude/x"):
            self.assertEqual(collect.classify(url), "media", url)

    def test_google_news_uses_source_domain(self):
        self.assertEqual(
            collect.classify("https://news.google.com/rss/articles/abc",
                             "https://www.who.int"),
            "official")
        self.assertEqual(
            collect.classify("https://news.google.com/rss/articles/abc",
                             "https://www.bbc.com"),
            "media")


class TestDedupe(unittest.TestCase):
    def _signal(self, title, url):
        return {"title": title, "url": url}

    def test_dedupes_same_url_with_tracking_params(self):
        signals = [
            self._signal("China confirma casos de MERS",
                         "https://example.com/noticia?utm_source=x"),
            self._signal("Outra manchete sobre MERS",
                         "https://example.com/noticia"),
        ]
        self.assertEqual(len(collect.dedupe(signals)), 1)

    def test_dedupes_similar_titles(self):
        signals = [
            self._signal("China confirma três casos de MERS em Urumqi - Fonte A",
                         "https://a.example/1"),
            self._signal("China confirma três casos de MERS em Urumqi - Fonte B",
                         "https://b.example/2"),
        ]
        self.assertEqual(len(collect.dedupe(signals)), 1)

    def test_keeps_different_titles(self):
        signals = [
            self._signal("China confirma três casos de MERS em Urumqi",
                         "https://a.example/1"),
            self._signal("Catar registra casos de MERS em trabalhadores de camelos",
                         "https://b.example/2"),
        ]
        self.assertEqual(len(collect.dedupe(signals)), 2)


class TestOfficialConfirmation(unittest.TestCase):
    def test_media_signal_marked_when_official_publishes_same_place(self):
        media = {
            "tier": "media", "location_key": "urumqi-cn",
            "published_at": "2026-12-19T10:00:00+00:00",
            "status": "reported_awaiting_official_confirmation",
            "confirmed_by": None,
        }
        official = {
            "tier": "official", "location_key": "china",
            "published_at": "2026-12-20T02:00:00+00:00",
            "source_name": "OMS", "url": "https://www.who.int/x",
            "status": "official", "confirmed_by": None,
        }
        result = collect.apply_official_confirmation([media, official])
        self.assertEqual(result[0]["status"], "confirmed_by_official")
        self.assertEqual(result[0]["confirmed_by"]["url"],
                         "https://www.who.int/x")

    def test_media_signal_without_official_stays_awaiting(self):
        media = {
            "tier": "media", "location_key": "brazil",
            "published_at": "2026-12-22T10:00:00+00:00",
            "status": "reported_awaiting_official_confirmation",
            "confirmed_by": None,
        }
        result = collect.apply_official_confirmation([media])
        self.assertEqual(result[0]["status"],
                         "reported_awaiting_official_confirmation")


class TestLocationAndFilter(unittest.TestCase):
    def test_detects_urumqi(self):
        self.assertEqual(collect.detect_location("Casos em Urumqi, Xinjiang")[0],
                         "urumqi-cn")

    def test_mers_filter(self):
        self.assertTrue(collect.mentions_mers("Novo caso de MERS-CoV"))
        self.assertFalse(collect.mentions_mers("Gripe sazonal em alta"))


if __name__ == "__main__":
    unittest.main()


class TestRecencyAndDomainCap(unittest.TestCase):
    def test_old_signal_not_recent(self):
        signal = {"published_at": "2019-03-20T07:00:00+00:00"}
        self.assertFalse(collect.is_recent(signal, "2026-12-23T13:00:00+00:00"))

    def test_domain_cap_keeps_officials(self):
        signals = [
            {"tier": "media", "source_domain": "agregador.example"}
            for _ in range(10)
        ] + [{"tier": "official", "source_domain": "who.int"} for _ in range(10)]
        kept = collect.cap_media_per_domain(signals)
        self.assertEqual(
            sum(1 for s in kept if s["tier"] == "media"),
            collect.MAX_MEDIA_PER_DOMAIN)
        self.assertEqual(sum(1 for s in kept if s["tier"] == "official"), 10)

    def test_old_official_does_not_confirm_new_media(self):
        media = {
            "tier": "media", "location_key": "china",
            "published_at": "2026-12-23T10:00:00+00:00",
            "status": "reported_awaiting_official_confirmation",
            "confirmed_by": None,
        }
        official = {
            "tier": "official", "location_key": "china",
            "published_at": "2026-10-01T02:00:00+00:00",
            "source_name": "OMS", "url": "https://www.who.int/x",
            "status": "official", "confirmed_by": None,
        }
        result = collect.apply_official_confirmation([media, official])
        self.assertEqual(result[0]["status"],
                         "reported_awaiting_official_confirmation")


class TestDedupeLocations(unittest.TestCase):
    def test_official_reports_different_countries_not_deduped(self):
        signals = [
            {"title": "Middle East respiratory syndrome (MERS) - China",
             "url": "https://www.who.int/emergencies/disease-outbreak-news/item/2026-DON638"},
            {"title": "Middle East respiratory syndrome (MERS) – Qatar",
             "url": "https://www.who.int/emergencies/disease-outbreak-news/item/2026-DON626"},
        ]
        self.assertEqual(len(collect.dedupe(signals)), 2)


class TestQuoteDates(unittest.TestCase):
    def test_dates_get_double_quotes(self):
        self.assertEqual(collect.quote_dates("caso em 20/12/2026 confirmado"),
                         'caso em "20/12/2026" confirmado')
        self.assertEqual(collect.quote_dates('ja citado "20/12/2026"'),
                         'ja citado "20/12/2026"')

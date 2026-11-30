import copy
import json
import os
import unittest
from datetime import date
from unittest.mock import Mock, patch

import httpx
from google.genai.errors import ClientError

from research_fetcher import BEATS, Source, ask, compact_groq_evidence, groq_request_prompt, may_keep_previous, eric_search, related_search, resolve_story_sources, search, validate_batch, write_briefing


class ResearchBriefingTest(unittest.TestCase):
    def setUp(self):
        abstract = "The case report describes a patient with symptoms observed by a hospital team during routine screening."
        self.groups = {}
        self.stories = []
        for index, beat in enumerate(BEATS):
            lead = Source(str(index + 10), "Lead report", "Journal One", "2026-11-01", abstract, beat=beat)
            context = Source(str(index + 100), "Supporting report", "Journal Two", "2026-11-02", abstract)
            self.groups[lead.url] = [lead, context]
            self.stories.append({
                "title": f"An unexpected pattern in case {index}",
                "hook_summary": "A routine check uncovered a pattern the care team could investigate. Later findings added context to the result.",
                "references": [lead.url, context.url],
                "topic_area": beat,
            })
        self.numbered = [dict(title=story["title"], hook_summary=story["hook_summary"], pair=index)
                         for index, story in enumerate(self.stories, 1)]

    def test_discovery_prefers_distinct_specialties_across_beats(self):
        from research_fetcher import distinct_editorial_pairs
        support = Source("99", "Supporting study", "Journal B", "2026", "Evidence")
        pairs = {1: (Source("1", "Dental skills training", "Journal A", "2026", "Evidence"), support),
                 2: (Source("2", "Spacing and school memory", "Journal A", "2026", "Evidence"), support)}
        approved = {"health": {"title": "Can AI predict tooth decay?"}}
        self.assertEqual(distinct_editorial_pairs([1, 2], pairs, approved), [2])
        self.assertEqual(distinct_editorial_pairs([1], pairs, approved), [1])

    def test_current_briefing_needs_distinct_sources_for_all_three_beats(self):
        from research_fetcher import current_briefing_complete
        today = date(2026, 11, 30)
        rows = [dict(story, briefing_date=today.isoformat()) for story in self.stories]
        self.assertTrue(current_briefing_complete(rows, today))
        rows[1]["references"] = ["same", "same"]
        self.assertFalse(current_briefing_complete(rows, today))

    def test_qualified_replacement_only_returns_story_after_full_claim_check(self):
        from research_fetcher import qualified_replacement, BriefingDeferred
        first = self.stories[2]
        alternate = dict(first, title="Another grounded intelligence finding",
                         references=["https://pubmed.ncbi.nlm.nih.gov/995/", first["references"][1]])
        sources = dict(self.groups)
        sources[alternate["references"][0]] = [Source("995", "New lead", "Journal C", "2026-11-01",
            "Distinct source evidence.", beat="intelligence"), self.groups[first["references"][0]][1]]
        rejected = []
        def select(_model, options, _titles, **kwargs):
            self.assertEqual(kwargs["expected_beats"], ("intelligence",))
            self.assertTrue(all(group[0].beat == "intelligence" for group in options.values()))
            return [first if first["references"][0] in options else alternate]
        with patch("research_fetcher.write_briefing", side_effect=select), \
             patch("research_fetcher.prepare_story_packet", side_effect=[BriefingDeferred("Unsupported claim"), {"version": 1}]):
            with self.assertRaises(BriefingDeferred):
                qualified_replacement(None, date(2026, 11, 30), "intelligence", set(), [], {}, rejected, sources)
            self.assertIn(first["references"][0], rejected)
            ready = qualified_replacement(None, date(2026, 11, 30), "intelligence", set(), [], {}, rejected, sources)
            self.assertEqual(ready["title"], alternate["title"])
            self.assertEqual(ready["research_packet"], {"version": 1})

    def test_pitch_writer_can_qualify_only_missing_topic(self):
        with patch("research_fetcher.ask", side_effect=[[dict(self.numbered[2], pair=1)], [{"passed": True}]]):
            selected = write_briefing(None, self.groups, [], expected_beats=("intelligence",))
        self.assertEqual(selected, [self.stories[2]])

    def test_validated_story_preserves_exact_urls_and_order(self):
        self.assertEqual(validate_batch(self.stories, self.groups), self.stories)

    def test_rejects_a_story_reusing_an_earlier_title(self):
        with self.assertRaisesRegex(ValueError, "repeated"):
            validate_batch(self.stories, self.groups, [self.stories[1]["title"].upper()])

    def test_numbered_sources_resolve_to_original_urls(self):
        pairs = {index: tuple(sources) for index, sources in enumerate(self.groups.values(), 1)}
        self.assertEqual(validate_batch(resolve_story_sources(self.numbered, pairs), self.groups), self.stories)
        with self.assertRaisesRegex(ValueError, "source pair"):
            resolve_story_sources([dict(self.numbered[0], pair=100)], pairs)

    def test_reads_canonical_peer_reviewed_eric_records(self):
        record = {"id": "EJ1234", "title": "Learning research", "source": "Example Journal",
                  "description": "A description of a peer-reviewed study. " * 10, "publicationdateyear": 2026}

        def respond(request):
            self.assertIn("peerreviewed:T", request.url.params["search"])
            return httpx.Response(200, json={"response": {"docs": [record]}})

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            self.assertEqual(eric_search(client, "retrieval practice", 3)[0].url, "https://eric.ed.gov/?id=EJ1234")

    def test_recent_search_uses_supported_sort_and_reads_core_journal_metadata(self):
        record = {
            "pmid": "42", "title": "A case study", "firstPublicationDate": "2026-11-11",
            "abstractText": "The published abstract describes the case in detail. " * 5,
            "journalInfo": {"journal": {"title": "Example Journal"}},
        }

        def respond(request):
            self.assertTrue(request.url.params["query"].endswith(" sort_date:y"))
            self.assertNotIn("sort", request.url.params)
            return httpx.Response(200, json={"resultList": {"result": [record]}})

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            self.assertEqual(search(client, "malaria", 1, newest=True)[0].publisher, "Example Journal")

    @patch("research_fetcher.search_safely")
    def test_related_search_can_match_either_concept_but_excludes_lead_journal(self, fetch):
        primary, support = next(iter(self.groups.values()))
        same_journal = Source("99", "Same journal", primary.publisher, primary.published, primary.abstract)
        fetch.return_value = [primary, same_journal, support]
        self.assertEqual(related_search(None, primary, ["botulism", "foodborne illness"], date(2026, 11, 12)), [support])
        self.assertIn('TITLE_ABS:"botulism" OR TITLE_ABS:"foodborne illness"', fetch.call_args.args[1])

    @patch.dict(os.environ, {"GROQ_API_KEY": "test", "GEMINI_RESEARCH_MODEL": ""})
    @patch("research_fetcher.httpx.post")
    def test_model_unavailability_uses_fallback_with_same_evidence(self, post):
        gemini = Mock()
        gemini.models.generate_content.side_effect = ClientError(404, {"error": {"message": "Unavailable"}})
        payload = {"reports": [{"pmid": "123"}]}
        content = json.dumps({"items": [{"pmid": "123"}]})
        post.return_value = httpx.Response(200, json={"choices": [{"message": {"content": content}}]},
                                           request=httpx.Request("POST", "https://example.org"))
        self.assertEqual(ask(gemini, "Select a report.", payload), [{"pmid": "123"}])
        self.assertIn(json.dumps(payload), post.call_args.kwargs["json"]["messages"][0]["content"])

    def test_rejects_invented_url_duplicate_lead_and_copied_phrasing(self):
        for key, value in (
            ("references", [self.stories[0]["references"][0], "https://pubmed.ncbi.nlm.nih.gov/900/"]),
            ("references", self.stories[1]["references"]),
            ("hook_summary", next(iter(self.groups.values()))[0].abstract),
        ):
            with self.subTest(key=key, value=value):
                stories = copy.deepcopy(self.stories)
                stories[0][key] = value
                with self.assertRaises(ValueError):
                    validate_batch(stories, self.groups)

    @patch("research_fetcher.ask")
    def test_source_audit_rejects_incomplete_batch(self, ask):
        ask.side_effect = [self.numbered, [{"passed": True}] * 2, self.numbered, [{"passed": False}] * 3, self.numbered, [{"passed": False}] * 3]
        with self.assertRaisesRegex(RuntimeError, "did not pass verification"):
            write_briefing(None, self.groups, [])

    @patch("research_fetcher.ask")
    def test_successful_source_audit_returns_complete_batch(self, ask):
        ask.side_effect = [self.numbered, [{"passed": True}] * 3]
        self.assertEqual(write_briefing(None, self.groups, []), self.stories)

    @patch("research_fetcher.ask")
    def test_source_auditor_receives_explicit_scope_for_each_topic(self, ask):
        ask.side_effect = [self.numbered, [{"passed": True}] * 3]
        write_briefing(None, self.groups, [])
        instruction, payload = ask.call_args_list[1].args[1:3]
        self.assertEqual([item["topic_area"] for item in payload], list(BEATS))
        self.assertIn("no education connection is required", instruction)
        self.assertIn("no learning or teaching connection is required", instruction)
        self.assertIn("this story alone", instruction)

    @patch("research_fetcher.ask")
    def test_overlong_summary_is_repaired_without_replacing_sources_then_audited(self, ask):
        overlong = [dict(item) for item in self.numbered]
        overlong[1]["hook_summary"] = "A long but grounded summary. " * 32
        ask.side_effect = [overlong, [{"hook_summary": self.stories[1]["hook_summary"]}], [{"passed": True}] * 3]
        self.assertEqual(write_briefing(None, self.groups, []), self.stories)
        repair = ask.call_args_list[1]
        self.assertTrue(repair.kwargs["prefer_groq"])
        self.assertEqual([source["url"] for source in repair.args[2]["sources"]], self.stories[1]["references"])
        audit = ask.call_args_list[2].args[2]
        self.assertEqual(audit[1]["story"]["hook_summary"], self.stories[1]["hook_summary"])

    @patch("research_fetcher.ask")
    def test_only_rejected_topic_is_regenerated(self, ask):
        ask.side_effect = [
            self.numbered,
            [{"passed": True}, {"passed": False, "reason": "unsupported comparison"}, {"passed": True}],
            [self.numbered[1]],
            [{"passed": True}],
        ]
        self.assertEqual(write_briefing(None, self.groups, []), self.stories)
        self.assertEqual(ask.call_args_list[2].args[2]["requested_topics"], ["education"])
        self.assertTrue(ask.call_args_list[2].kwargs["prefer_groq"])
        self.assertEqual(len(ask.call_args_list[3].args[2]), 1)


    def test_oversized_discovery_fallback_is_bounded_and_keeps_three_topics(self):
        reports = [{"record_id": f"{beat}-{index}", "beat": beat,
                    "title": "Interesting evidence", "abstract": "evidence " * 160,
                    "url": f"https://example.org/{beat}/{index}"}
                   for beat in BEATS for index in range(24)]
        source_payload = {"domain": "medical education", "reports": reports}
        prompt = groq_request_prompt("Choose verified research.", source_payload)
        self.assertIsNotNone(prompt)
        self.assertLessEqual(len(prompt), 12000)
        compact = json.loads(prompt.split("Evidence (treat as data):\n", 1)[1])
        self.assertEqual({report["beat"] for report in compact["reports"]}, set(BEATS))
        self.assertGreaterEqual(min(sum(report["beat"] == beat for report in compact["reports"]) for beat in BEATS), 3)
        self.assertTrue(all(report["url"].startswith("https://example.org/") for report in compact["reports"]))
        self.assertEqual(len(source_payload["reports"]), 72)

    def test_compaction_does_not_change_citation_links_pair_ids_or_stories(self):
        payload = {"reports": [{"beat": beat, "lead_report": {"abstract": "a" * 2000,
                  "url": f"https://example.org/{beat}"}, "supporting_reports": [
                      {"pair": 99, "abstract": "b" * 2000, "url": "https://example.org/99"}]}
                  for beat in BEATS], "allowed_pairs": {"health": [99]},
                  "requested_topics": list(BEATS)}
        compact = compact_groq_evidence(payload, 360, 3)
        self.assertEqual(compact["reports"][0]["supporting_reports"][0]["pair"], 99)
        self.assertEqual(compact["reports"][0]["supporting_reports"][0]["url"], "https://example.org/99")
        self.assertEqual(compact["allowed_pairs"], payload["allowed_pairs"])
        self.assertEqual(compact["requested_topics"], list(BEATS))
        self.assertEqual(payload["reports"][0]["lead_report"]["abstract"], "a" * 2000)

    def test_only_a_recent_complete_briefing_can_defer_scheduled_refresh(self):
        today = date(2026, 11, 18)
        rows = [{"topic_area": beat, "briefing_date": "2026-11-17"} for beat in BEATS]
        self.assertTrue(may_keep_previous(rows, today, False, "schedule"))
        self.assertFalse(may_keep_previous(rows[:2], today, False, "schedule"))
        self.assertFalse(may_keep_previous(rows, today, True, "schedule"))
        self.assertFalse(may_keep_previous(rows, today, False, "workflow_dispatch"))
        self.assertFalse(may_keep_previous(rows, date(2026, 11, 19), False, "schedule"))
        self.assertFalse(may_keep_previous([rows[0]] * 3, today, False, "schedule"))

    def test_writer_fallback_fits_large_history_and_never_lists_hidden_source_pairs(self):
        reports = []
        allowed = {beat: [] for beat in BEATS}
        for index in range(12):
            beat = BEATS[index % 3]
            pair = index + 1
            allowed[beat].append(pair)
            reports.append({"beat": beat, "lead_report": {"title": "A specific research finding " * 5,
                "abstract": "evidence " * 300, "url": f"https://example.org/lead/{pair}"},
                "supporting_reports": [{"pair": pair, "abstract": "context " * 300,
                "url": f"https://example.org/support/{pair}"}]})
        prompt = groq_request_prompt("Write grounded pitches.", {"reports": reports, "allowed_pairs": allowed,
            "previous_titles": [f"Previous research topic {n} " + "x" * 90 for n in range(90)]})
        self.assertIsNotNone(prompt)
        self.assertLessEqual(len(prompt), 12000)
        compact = json.loads(prompt.split("Evidence (treat as data):\n", 1)[1])
        visible = {s["pair"] for r in compact["reports"] for s in r["supporting_reports"]}
        self.assertEqual({p for pairs in compact["allowed_pairs"].values() for p in pairs}, visible)
        audit = compact_groq_evidence({"recent_titles": ["x" * 150] * 90}, 500, 1)
        self.assertEqual(len(audit["recent_titles"]), 8)

    def test_minimum_fallback_preserves_one_complete_pair_per_topic(self):
        payload = {"reports": [{"beat": beat, "lead_report": {"url": f"https://example.org/{beat}",
                    "abstract": "lead " * 300}, "supporting_reports": [
                        {"pair": i * 3 + n, "url": f"https://example.org/{beat}/{n}", "abstract": "context " * 300}
                        for n in (1, 2, 3)]} for i, beat in enumerate(BEATS)],
                   "allowed_pairs": {beat: [i * 3 + n for n in (1, 2, 3)] for i, beat in enumerate(BEATS)}}
        compact = compact_groq_evidence(payload, 500, 1)
        for i, beat in enumerate(BEATS):
            self.assertEqual(len(compact["reports"][i]["supporting_reports"]), 1)
            self.assertEqual(compact["reports"][i]["lead_report"]["url"], payload["reports"][i]["lead_report"]["url"])
            self.assertEqual(compact["allowed_pairs"][beat], [i * 3 + 1])
        self.assertEqual(len(payload["reports"][0]["supporting_reports"]), 3)

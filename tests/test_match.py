import unittest

from app.core.lyrics.base import Candidate, TrackQuery
from app.core.lyrics import match as M
from tests.fixtures import load_fixture


def cand(title, artist="Kurousa-P", dur=242, synced=False, provider="lrclib", id="x"):
    return Candidate(provider=provider, id=id, title=title, artist=artist, duration=dur, synced=synced)


Q = TrackQuery.simple("Kurousa-P", "Senbonzakura", 242)


class BilingualTitleTest(unittest.TestCase):

    def test_romaji_in_brackets_matches_a_romaji_query(self):
        from app.core.lyrics.match import title_score
        self.assertEqual(title_score(["Senbonzakura"], "千本桜 (Senbonzakura)"), 1.0)
        self.assertEqual(title_score(["千本桜"], "千本桜 (Senbonzakura)"), 1.0)

    def test_bracketed_query_matches_plain_candidate(self):
        from app.core.lyrics.match import title_score
        self.assertEqual(title_score(["千本桜 (Senbonzakura)"], "Senbonzakura"), 1.0)

    def test_real_capture_entry_is_accepted_and_junk_is_not(self):
        q = TrackQuery.simple("Kurousa-P", "Senbonzakura", 252)
        real = Candidate("lrclib", "26453352", "千本桜 (Senbonzakura)", "Neuro - Kurousa-P", duration=244.088, synced=True)
        self.assertTrue(M.score_candidate(q, real).accepted)
        other = Candidate("lrclib", "1", "Another Song (Senbon)", "Someone", duration=252)
        self.assertFalse(M.score_candidate(q, other).accepted)


class AlternativeNamesTest(unittest.TestCase):
    def test_extra_names_are_compared_too(self):
        c = Candidate("vocadb", "1", "千本桜", "Kurousa-P", duration=242, extra={"names": ["千本桜", "Senbonzakura"]})
        self.assertEqual(M.score_candidate(Q, c).title, 1.0)
        plain = Candidate("vocadb", "1", "千本桜", "Kurousa-P", duration=242)
        self.assertFalse(M.score_candidate(Q, plain).accepted)

    def test_various_artists_is_not_a_mismatch(self):
        self.assertIsNone(M.artist_score(["Coldplay"], "Various artists"))
        c = Candidate("vocadb", "1", "Viva La Vida (Long Live Life)", "Various artists", duration=243, extra={"names": ["Viva La Vida"]})
        m = M.score_candidate(TrackQuery.simple("Coldplay", "Viva la Vida", 243), c)
        self.assertTrue(m.accepted)

    def test_bracketed_artist_alias_counts(self):
        self.assertEqual(M.artist_score(["WhiteFlame"], "Kurousa-P feat. Hatsune Miku (WhiteFlame)"), 1.0)


class SimilarityTest(unittest.TestCase):
    def test_identical_after_normalization(self):
        self.assertEqual(M.text_similarity("【初音ミク】Senbonzakura", "senbonzakura"), 1.0)

    def test_cjk_exact(self):
        self.assertEqual(M.text_similarity("千本桜", "千本桜"), 1.0)

    def test_different_words_are_low(self):
        self.assertLess(M.text_similarity("Senbonzakura", "Rolling Girl"), 0.4)

    def test_word_containment(self):
        self.assertGreaterEqual(M.text_similarity("Senbonzakura", "Senbonzakura full version"), 0.9)

    def test_word_order_tolerated(self):
        self.assertGreater(M.text_similarity("Hatsune Miku", "Miku Hatsune"), 0.9)

    def test_empty_is_zero(self):
        self.assertEqual(M.text_similarity("", "x"), 0.0)


class ComponentsTest(unittest.TestCase):
    def test_artist_credit_is_split(self):
        self.assertEqual(M.artist_score(["Kurousa-P"], "Kurousa-P feat. Hatsune Miku"), 1.0)
        self.assertEqual(M.artist_score(["wowaka"], "wowaka × Hatsune Miku"), 1.0)

    def test_artist_unknown_is_none(self):
        self.assertIsNone(M.artist_score([], "x"))
        self.assertIsNone(M.artist_score(["x"], ""))

    def test_duration_score_steps(self):
        self.assertEqual(M.duration_score(1), 1.0)
        self.assertEqual(M.duration_score(4), 0.7)
        self.assertEqual(M.duration_score(9), 0.35)
        self.assertEqual(M.duration_score(30), 0.0)
        self.assertIsNone(M.duration_score(None))
        self.assertIsNone(M.duration_diff(None, 10))

    def test_version_penalty_sees_bracketed_markers(self):
        self.assertGreater(M.version_penalty(["Senbonzakura"], "Senbonzakura (Instrumental)"), 0)
        self.assertGreater(M.version_penalty(["千本桜"], "千本桜 (オフボーカル)"), 0)
        self.assertEqual(M.version_penalty(["Senbonzakura"], "Senbonzakura"), 0)

    def test_version_penalty_skipped_when_query_asks_for_it(self):
        self.assertEqual(M.version_penalty(["Senbonzakura (Instrumental)"], "Senbonzakura (Instrumental)"), 0)

    def test_alive_is_not_live(self):
        self.assertEqual(M.version_penalty(["x"], "Stay Alive"), 0)


class RankTest(unittest.TestCase):
    def test_exact_match_scores_one(self):
        m = M.score_candidate(Q, cand("Senbonzakura"))
        self.assertEqual((m.accepted, round(m.score, 2)), (True, 1.0))

    def test_wrong_title_rejected_even_with_right_artist(self):
        m = M.score_candidate(Q, cand("Another Song"))
        self.assertFalse(m.accepted)
        self.assertIn("title", m.reason)

    def test_far_duration_rejected(self):
        m = M.score_candidate(Q, cand("Senbonzakura", dur=300))
        self.assertFalse(m.accepted)
        self.assertIn("duration", m.reason)

    def test_missing_duration_is_not_a_penalty(self):
        m = M.score_candidate(TrackQuery.simple("Kurousa-P", "Senbonzakura"), cand("Senbonzakura", dur=None))
        self.assertAlmostEqual(m.score, 1.0)

    def test_missing_artist_is_not_a_penalty(self):
        m = M.score_candidate(TrackQuery(titles=["Senbonzakura"], duration=242), cand("Senbonzakura", artist=""))
        self.assertAlmostEqual(m.score, 1.0)

    def test_aliases_let_a_japanese_title_match(self):
        k = cand("千本桜", artist="黒うさP", provider="vocadb")
        plain = TrackQuery.simple("Kurousa-P", "Senbonzakura", 242)
        aliased = TrackQuery(titles=["Senbonzakura", "千本桜"], artists=["Kurousa-P", "黒うさP"], duration=242)
        self.assertFalse(M.score_candidate(plain, k).accepted)
        self.assertTrue(M.score_candidate(aliased, k).accepted)

    def test_synced_wins_ties(self):
        a, b = cand("Senbonzakura", id="plain"), cand("Senbonzakura", synced=True, id="synced")
        self.assertEqual(M.rank(Q, [a, b])[0].candidate.id, "synced")

    def test_prefer_synced_can_be_turned_off(self):
        a, b = cand("Senbonzakura", id="plain"), cand("Senbonzakura", synced=True, id="synced")
        self.assertEqual(M.rank(Q, [a, b], prefer_synced=False)[0].candidate.id, "plain")

    def test_provider_priority_breaks_ties(self):
        a, b = cand("Senbonzakura", provider="lrclib", id="a"), cand("Senbonzakura", provider="vocadb", id="b")
        ranked = M.rank(Q, [a, b], priorities={"vocadb": 1, "lrclib": 3})
        self.assertEqual([m.candidate.id for m in ranked], ["b", "a"])

    def test_input_order_is_last_tiebreak(self):
        a, b = cand("Senbonzakura", id="first"), cand("Senbonzakura", id="second")
        self.assertEqual([m.candidate.id for m in M.rank(Q, [a, b])], ["first", "second"])

    def test_rejected_hidden_unless_requested(self):
        cs = [cand("Senbonzakura", id="ok"), cand("Other", id="bad")]
        self.assertEqual(len(M.rank(Q, cs)), 1)
        self.assertEqual(len(M.rank(Q, cs, include_rejected=True)), 2)

    def test_min_score_is_adjustable(self):
        c = cand("Senbonzakura (Live)", dur=250)
        self.assertTrue(M.score_candidate(Q, c, min_score=0.5).accepted)
        self.assertFalse(M.score_candidate(Q, c, min_score=0.95).accepted)


class FixtureRankingTest(unittest.TestCase):
    def setUp(self):
        data = load_fixture("candidates_senbonzakura.json")
        self.q = TrackQuery(**data["query"])
        self.cs = [Candidate.from_dict(c) for c in data["candidates"]]

    def test_best_are_the_real_song_in_either_language(self):
        ids = [m.candidate.id for m in M.rank(self.q, self.cs)]
        self.assertEqual(ids[:2], ["1", "3"])

    def test_junk_is_rejected(self):
        rejected = {m.candidate.id for m in M.rank(self.q, self.cs, include_rejected=True) if not m.accepted}
        self.assertEqual(rejected, {"4", "5", "6"})

    def test_karaoke_and_instrumental_rank_below_real_versions(self):
        ids = [m.candidate.id for m in M.rank(self.q, self.cs)]
        for junk in ("2", "7"):
            self.assertGreater(ids.index(junk), ids.index("3"))


if __name__ == "__main__":
    unittest.main()

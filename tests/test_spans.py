import unittest

from app.core.lyrics import resolver as R
from app.core.models import LyricLine as L, LyricsDoc


def doc(*lines, synced=False):
    return LyricsDoc(list(lines), synced=synced)


class SpanTest(unittest.TestCase):

    def test_one_base_line_covers_two_rows(self):
        base = doc(L(1.0, "あいうえお かきくけこ"), L(5.0, "さしすせそ"), synced=True)
        other = doc(L(None, "あいうえお", "aiueo", "Row one"), L(None, "かきくけこ", "kakikukeko", "Row two"),
                    L(None, "さしすせそ", "sashisuseso", "Row three"))
        spans, cov = R.align_spans(base, other)
        self.assertEqual(spans, {0: [0, 1], 1: [2]})
        self.assertEqual(cov, 1.0)
        merged, n_rom, n_tr, _ = R.merge_layers(base, other)
        self.assertEqual(merged.lines[0].romaji, "aiueo kakikukeko")
        self.assertEqual(merged.lines[0].translation, "Row one / Row two")
        self.assertEqual((n_rom, n_tr), (2, 2))
        self.assertEqual(merged.lines[0].t, 1.0)

    def test_katakana_and_hiragana_compare_equal(self):
        base = doc(L(1.0, "ミクミクミー"))
        other = doc(L(None, "みくみくみー", "mikumikumii"))
        self.assertEqual(R.align_spans(base, other)[0], {0: [0]})

    def test_a_row_longer_than_the_line_is_not_taken_whole(self):
        base = doc(L(0.5, "ぬねのはひふへ"), L(1.0, "あいうえおかき"), L(2.0, "くけこさしす"), L(3.0, "たちつてと"), L(4.0, "まみむめもや"))
        other = doc(L(None, "ぬねのはひふへ", "r0"), L(None, "あいうえおかきくけこさしす", "long romaji"), L(None, "たちつてと", "tachitsuteto"),
                    L(None, "まみむめもや", "r4"))
        merged, n_rom, _, cov = R.merge_layers(base, other)
        self.assertEqual(cov, 0.6)
        self.assertIsNone(merged.lines[1].romaji)
        self.assertIsNone(merged.lines[2].romaji)
        self.assertEqual([merged.lines[i].romaji for i in (0, 3, 4)], ["r0", "tachitsuteto", "r4"])

    def test_run_with_a_missing_piece_gives_nothing_not_half(self):
        base = doc(L(1.0, "あいうえおかきくけこ"), L(2.0, "さしすせそ"))
        other = doc(L(None, "あいうえお", "aiueo"), L(None, "かきくけこ"), L(None, "さしすせそ", "sashisuseso"))
        merged, n_rom, _, _ = R.merge_layers(base, other)
        self.assertIsNone(merged.lines[0].romaji)
        self.assertEqual(merged.lines[1].romaji, "sashisuseso")

    def test_latin_rows_are_their_own_romaji_and_translation(self):
        base = doc(L(1.0, "Look at me, 求めて"), L(2.0, "あいうえお"))
        other = doc(L(None, "Look at me"), L(None, "求めて", "motomete", "crave"), L(None, "あいうえお", "aiueo", "x"))
        merged, *_ = R.merge_layers(base, other)
        self.assertEqual(merged.lines[0].romaji, "Look at me motomete")
        self.assertEqual(merged.lines[0].translation, "Look at me / crave")

    def test_a_lone_line_between_matches_takes_the_rows_between_them(self):
        base = doc(L(1.0, "あいうえおかき"), L(2.0, "甘い甘い嘘で"), L(3.0, "たちつてとなに"))
        other = doc(L(None, "あいうえおかき", "r1", "t1"), L(None, "あまいあまい嘘で", "amai amai uso de", "sweet"),
                    L(None, "たちつてとなに", "r3", "t3"))
        merged, *_ = R.merge_layers(base, other)
        self.assertEqual(merged.lines[1].romaji, "amai amai uso de")
        self.assertEqual(merged.lines[1].translation, "sweet")

    def test_gap_rule_does_not_fire_for_two_lines_in_the_gap(self):
        base = doc(L(1.0, "あいうえおかき"), L(2.0, "ぬねのはひふ"), L(3.0, "へほまみむめ"), L(4.0, "たちつてとなに"))
        other = doc(L(None, "あいうえおかき", "r1"), L(None, "ざじずぜぞ", "zz"), L(None, "たちつてとなに", "r4"))
        merged, *_ = R.merge_layers(base, other)
        self.assertEqual((merged.lines[1].romaji, merged.lines[2].romaji), (None, None))

    def test_repeated_chorus_pairs_up_in_order(self):
        chorus = ("あいうえお", "かきくけこ")
        base = doc(L(1.0, chorus[0]), L(2.0, chorus[1]), L(3.0, "さしすせそ"), L(4.0, chorus[0]), L(5.0, chorus[1]))
        other = doc(L(None, chorus[0], "a1"), L(None, chorus[1], "k1"), L(None, "さしすせそ", "s"), L(None, chorus[0], "a2"),
                    L(None, chorus[1], "k2"))
        merged, *_ = R.merge_layers(base, other)
        self.assertEqual([l.romaji for l in merged.lines], ["a1", "k1", "s", "a2", "k2"])

    def test_extra_rows_in_the_other_source_are_skipped(self):
        base = doc(L(1.0, "あいうえお"), L(2.0, "さしすせそ"))
        other = doc(L(None, "(ㅇㅇ)", "eung"), L(None, "あいうえお", "aiueo"), L(None, "ざじずぜぞぞぞ", "zz"), L(None, "さしすせそ", "sashisuseso"))
        merged, *_ = R.merge_layers(base, other)
        self.assertEqual([l.romaji for l in merged.lines], ["aiueo", "sashisuseso"])

    def test_different_song_is_not_merged(self):
        base = doc(L(1.0, "あいうえお"), L(2.0, "かきくけこ"))
        other = doc(L(None, "ざじずぜぞ", "x"), L(None, "だぢづでど", "y"))
        merged, n_rom, n_tr, cov = R.merge_layers(base, other)
        self.assertEqual((n_rom, n_tr), (0, 0))
        self.assertLess(cov, R.MIN_COVERAGE)

    def test_blank_lines_are_ignored_and_kept(self):
        base = doc(L(1.0, "あいうえお"), L(2.0, ""), L(3.0, "かきくけこ"))
        other = doc(L(None, "あいうえお", "a"), L(None, ""), L(None, "かきくけこ", "k"))
        merged, *_ = R.merge_layers(base, other)
        self.assertEqual([l.romaji for l in merged.lines], ["a", None, "k"])

    def test_existing_layers_are_not_overwritten(self):
        base = doc(L(1.0, "あいうえお", "mine", "my text"))
        other = doc(L(None, "あいうえお", "theirs", "their text"))
        merged, n_rom, n_tr, _ = R.merge_layers(base, other)
        self.assertEqual((merged.lines[0].romaji, merged.lines[0].translation, n_rom, n_tr), ("mine", "my text", 0, 0))

    def test_empty_inputs(self):
        self.assertEqual(R.align_spans(doc(), doc(L(None, "a")))[1], 0.0)
        self.assertEqual(R.align_spans(doc(L(None, "a")), doc())[1], 0.0)

    def test_cache_key_changed_with_the_new_merge(self):
        self.assertGreaterEqual(R.CACHE_VERSION, 2)
        self.assertEqual(R.SOURCE_ORDER[0], "vocawiki")


if __name__ == "__main__":
    unittest.main()

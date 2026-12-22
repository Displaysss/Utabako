import unittest

from app.core.lyrics import romaji as R
from app.core.models import LyricLine, LyricsDoc


class FakeKakasi:

    WORDS = {
        "千本桜": "senbonzakura", "きみ": "kimi", "わたし": "watashi", "夜": "yoru", "に": "ni", "紛れ": "magire", "君": "kimi", "の": "no", "声": "koe",
        "は": "ha", "私": "watashi", "を": "wo", "見": "mi", "て": "te", "らいらいらくらく": "rairairakuraku",
        "反戦国家": "hansenkokka",
    }

    def __init__(self):
        self.seen = []

    def convert(self, text):
        self.seen.append(text)
        out, i = [], 0
        keys = sorted(self.WORDS, key=len, reverse=True)
        while i < len(text):
            for k in keys:
                if text.startswith(k, i):
                    out.append({"orig": k, "hepburn": self.WORDS[k]})
                    i += len(k)
                    break
            else:
                ch = text[i]
                if ch == " ":
                    i += 1
                    continue
                out.append({"orig": ch, "hepburn": ch})
                i += 1
        return out


def reader():
    return R.KakasiReader(FakeKakasi())


class JoinTest(unittest.TestCase):
    def test_lone_pronoun_kanji_get_their_everyday_reading(self):
        items = [{"orig": "君", "hepburn": "kun"}, {"orig": "の", "hepburn": "no"}, {"orig": "僕", "hepburn": "boku"},
                 {"orig": "君主", "hepburn": "kunshu"}]
        self.assertEqual(R.join_items(items), "kimi no boku kunshu")

    def test_words_are_spaced_and_punctuation_attaches(self):
        self.assertEqual(R.join_items([{"orig": "夜", "hepburn": "yoru"}, {"orig": "に", "hepburn": "ni"},
                                       {"orig": "、", "hepburn": "、"}, {"orig": "君", "hepburn": "kimi"}]),
                         "yoru ni, kimi")

    def test_brackets_attach_inward(self):
        self.assertEqual(R.join_items([{"orig": "（", "hepburn": "（"}, {"orig": "夜", "hepburn": "yoru"},
                                       {"orig": "）", "hepburn": "）"}]), "(yoru)")

    def test_particles_are_read_as_spoken(self):
        got = R.join_items([{"orig": "私", "hepburn": "watashi"}, {"orig": "は", "hepburn": "ha"},
                            {"orig": "を", "hepburn": "wo"}])
        self.assertEqual(got, "watashi wa o")

    def test_empty(self):
        self.assertEqual(R.join_items([]), "")


class PrepareTest(unittest.TestCase):
    def test_reading_in_brackets_replaces_the_kanji(self):
        self.assertEqual(R.prepare("磊々落々（らいらいらくらく）反戦国家"), "らいらいらくらく反戦国家")
        self.assertEqual(R.prepare("常世之闇(とこよのやみ)"), "とこよのやみ")

    def test_katakana_okurigana_after_kanji_becomes_hiragana(self):
        self.assertEqual(R.prepare("夜ニ紛レ"), "夜に紛れ")
        self.assertEqual(R.prepare("君ノ声モ届カナイヨ"), "君の声も届かないよ")

    def test_katakana_words_are_left_alone(self):
        for text in ("ミクミクミー", "フィルターを強くかけて", "私はミク", "メタデータはかならず消して"):
            self.assertEqual(R.prepare(text), text if text != "私はミク" else "私はミク")

    def test_other_brackets_untouched(self):
        self.assertEqual(R.prepare("（パシャパシャ）"), "（パシャパシャ）")
        self.assertEqual(R.prepare("hello (world)"), "hello (world)")


class ReaderTest(unittest.TestCase):
    def test_convert_uses_the_reading_from_brackets(self):
        fake = FakeKakasi()
        out = R.KakasiReader(fake).convert("磊々落々（らいらいらくらく）反戦国家")
        self.assertEqual(fake.seen, ["らいらいらくらく反戦国家"])
        self.assertEqual(out, "rairairakuraku hansenkokka")

    def test_missing_library_is_reported(self):
        import sys
        saved = sys.modules.get("pykakasi")
        sys.modules["pykakasi"] = None
        try:
            with self.assertRaises(R.RomajiUnavailable):
                R.KakasiReader()
            self.assertFalse(R.available())
        finally:
            if saved is None:
                sys.modules.pop("pykakasi", None)
            else:
                sys.modules["pykakasi"] = saved


class FillTest(unittest.TestCase):
    def doc(self):
        return LyricsDoc(lines=[
            LyricLine(1.0, "千本桜 夜に紛レ"),
            LyricLine(2.0, "Hello world"),
            LyricLine(3.0, ""),
            LyricLine(4.0, "君の声", romaji="kimi no koe (from the wiki)"),
        ], synced=True, source="lrclib")

    def test_only_japanese_lines_without_romaji_are_filled(self):
        new, n = R.fill_romaji(self.doc(), reader())
        self.assertEqual(n, 1)
        self.assertEqual(new.lines[0].romaji, "senbonzakura yoru ni magire")
        self.assertIsNone(new.lines[1].romaji)
        self.assertIsNone(new.lines[2].romaji)
        self.assertEqual(new.lines[3].romaji, "kimi no koe (from the wiki)")

    def test_overwrite(self):
        new, n = R.fill_romaji(self.doc(), reader(), overwrite=True)
        self.assertEqual((n, new.lines[3].romaji), (2, "kimi no koe"))

    def test_original_doc_is_not_modified_and_times_are_kept(self):
        doc = self.doc()
        new, _ = R.fill_romaji(doc, reader())
        self.assertIsNone(doc.lines[0].romaji)
        self.assertEqual([l.t for l in new.lines], [1.0, 2.0, 3.0, 4.0])
        self.assertTrue(new.synced)

    def test_a_failing_line_does_not_lose_the_song(self):
        class Bad:
            def convert(self, text):
                raise ValueError("boom")

        new, n = R.fill_romaji(self.doc(), Bad())
        self.assertEqual(n, 0)
        self.assertEqual(len(new.lines), 4)

    def test_modes_become_available(self):
        from app.core.lyrics import lrc
        new, _ = R.fill_romaji(self.doc(), reader())
        self.assertIn("romaji", lrc.available_modes(new))


if __name__ == "__main__":
    unittest.main()

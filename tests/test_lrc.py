import unittest
from pathlib import Path

from app.core.lyrics import lrc
from app.core.models import LyricLine, LyricsDoc
from tests.fixtures import DIR, load_fixture


def doc(**kw):
    lines = [
        LyricLine(12.4, "orig 1", "rom 1", "en 1"),
        LyricLine(16.85, "orig 2", "rom 2", "en 2"),
        LyricLine(21.0, "", None, None),
        LyricLine(25.5, "orig 3", "rom 3", None),
    ]
    return LyricsDoc(lines=lines, synced=True, tags={"ti": "T", "ar": "A"}, **kw)


class TimestampTest(unittest.TestCase):
    def test_format(self):
        self.assertEqual(lrc.format_timestamp(12.4), "00:12.40")
        self.assertEqual(lrc.format_timestamp(0), "00:00.00")
        self.assertEqual(lrc.format_timestamp(754.321), "12:34.32")

    def test_rounding_carries_into_next_second_and_minute(self):
        self.assertEqual(lrc.format_timestamp(59.999), "01:00.00")

    def test_over_100_minutes_and_negative(self):
        self.assertEqual(lrc.format_timestamp(6005), "100:05.00")
        self.assertEqual(lrc.format_timestamp(-3), "00:00.00")


class ParseTest(unittest.TestCase):
    def setUp(self):
        self.d = lrc.parse_lrc((DIR / "sample.lrc").read_text(encoding="utf-8"), source="fixture")

    def test_synced_and_tags(self):
        self.assertTrue(self.d.synced)
        self.assertEqual(self.d.tags, {"ar": "Test Artist", "ti": "Test Song", "al": "Test Album"})
        self.assertEqual(self.d.source, "fixture")

    def test_times_and_sorting(self):
        ts = [l.t for l in self.d.lines]
        self.assertEqual(ts, sorted(ts))
        self.assertAlmostEqual(ts[0], 12.4)

    def test_multiple_timestamps_repeat_the_line(self):
        chorus = [l.t for l in self.d.lines if l.text == "Repeated chorus line"]
        self.assertEqual(chorus, [20.0, 65.5])

    def test_blank_timed_line_is_kept(self):
        self.assertIn((30.1, ""), [(l.t, l.text) for l in self.d.lines])

    def test_fraction_lengths(self):
        d = lrc.parse_lrc("[0:05]a\n[00:06.5]b\n[00:07.25]c\n[00:08.125]d\n[00:09:50]e")
        self.assertEqual([l.t for l in d.lines], [5.0, 6.5, 7.25, 8.125, 9.5])

    def test_word_timestamps_are_stripped(self):
        self.assertEqual([l.text for l in self.d.lines if l.t == 40.0], ["Enhanced word tags"])

    def test_offset_shifts_and_is_consumed(self):
        d = lrc.parse_lrc("[offset:500]\n[00:10.00]a")
        self.assertAlmostEqual(d.lines[0].t, 9.5)
        self.assertNotIn("offset", d.tags)
        d = lrc.parse_lrc("[offset:-250]\n[00:10.00]a")
        self.assertAlmostEqual(d.lines[0].t, 10.25)

    def test_offset_never_goes_below_zero(self):
        self.assertEqual(lrc.parse_lrc("[offset:5000]\n[00:01.00]a").lines[0].t, 0.0)

    def test_bad_offset_is_ignored(self):
        self.assertAlmostEqual(lrc.parse_lrc("[offset:abc]\n[00:01.00]a").lines[0].t, 1.0)

    def test_plain_text_is_unsynced_and_keeps_stanza_breaks(self):
        d = lrc.parse_lrc("\n\nline a\nline b\n\n\n\nline c\n\n")
        self.assertFalse(d.synced)
        self.assertEqual([l.text for l in d.lines], ["line a", "line b", "", "line c"])
        self.assertTrue(all(l.t is None for l in d.lines))

    def test_section_markers_in_plain_text_are_text_not_tags(self):
        d = lrc.parse_lrc("[Chorus]\nsing\n[Verse 2]\nmore")
        self.assertEqual([l.text for l in d.lines], ["[Chorus]", "sing", "[Verse 2]", "more"])

    def test_bom_and_windows_newlines(self):
        d = lrc.parse_lrc("\ufeff[00:01.00]a\r\n[00:02.00]b\r\n")
        self.assertEqual([l.text for l in d.lines], ["a", "b"])

    def test_empty_input(self):
        d = lrc.parse_lrc("")
        self.assertEqual((d.lines, d.synced), ([], False))

    def test_japanese_text_survives(self):
        d = lrc.parse_lrc("[00:01.00]千本桜 夜ニ紛レ")
        self.assertEqual(d.lines[0].text, "千本桜 夜ニ紛レ")


class RenderTest(unittest.TestCase):
    def texts(self, mode, d=None):
        return [(l.t, l.text, l.kind) for l in lrc.render(d or doc(), mode).lines]

    def test_jp(self):
        self.assertEqual([x[1] for x in self.texts("jp")], ["orig 1", "orig 2", "", "orig 3"])

    def test_romaji_only_falls_back_per_line(self):
        self.assertEqual([x[1] for x in self.texts("romaji")], ["rom 1", "rom 2", "", "rom 3"])

    def test_jp_romaji_shares_the_timestamp(self):
        out = self.texts("jp_romaji")
        self.assertEqual(out[:2], [(12.4, "orig 1", "original"), (12.4, "rom 1", "romaji")])

    def test_blank_lines_stay_single(self):
        self.assertEqual([x for x in self.texts("both") if x[1] == ""], [(21.0, "", "original")])

    def test_en_falls_back_to_original_when_a_line_has_no_translation(self):
        self.assertEqual([x[1] for x in self.texts("en")], ["en 1", "en 2", "", "orig 3"])

    def test_both_emits_everything_available(self):
        self.assertEqual([x[1] for x in self.texts("both")][:3], ["orig 1", "rom 1", "en 1"])

    def test_duplicate_romaji_is_skipped(self):
        d = LyricsDoc(lines=[LyricLine(1.0, "Hello", "hello", "Hello")], synced=True)
        self.assertEqual(len(lrc.render(d, "both").lines), 1)

    def test_fallback_when_data_missing(self):
        d = LyricsDoc(lines=[LyricLine(1.0, "x")], synced=True)
        for mode in ("romaji", "jp_romaji", "en", "both"):
            r = lrc.render(d, mode)
            self.assertEqual(r.effective_mode, "jp")
            self.assertTrue(r.note)
            self.assertEqual([l.text for l in r.lines], ["x"])

    def test_no_note_when_mode_is_possible(self):
        r = lrc.render(doc(), "jp_romaji")
        self.assertEqual((r.effective_mode, r.note), ("jp_romaji", ""))

    def test_available_modes(self):
        self.assertEqual(lrc.available_modes(doc()), ["jp", "romaji", "jp_romaji", "en", "both"])
        self.assertEqual(lrc.available_modes(LyricsDoc(lines=[LyricLine(1, "x")])), ["jp"])

    def test_unknown_mode_raises(self):
        with self.assertRaises(ValueError):
            lrc.render(doc(), "klingon")


class SerializeTest(unittest.TestCase):
    def test_synced_output_with_header(self):
        text = lrc.doc_to_lrc(doc(), "jp")
        self.assertEqual(text.splitlines()[:3], ["[ti:T]", "[ar:A]", "[00:12.40]orig 1"])
        self.assertIn("[00:21.00]", text.splitlines())

    def test_header_can_be_left_out(self):
        self.assertTrue(lrc.doc_to_lrc(doc(), "jp", with_tags=False).startswith("[00:12.40]"))

    def test_unsynced_output_has_no_timestamps(self):
        d = LyricsDoc(lines=[LyricLine(None, "a"), LyricLine(None, ""), LyricLine(None, "b")])
        self.assertEqual(lrc.doc_to_lrc(d, "jp"), "a\n\nb\n")

    def test_plain_output(self):
        self.assertEqual(lrc.to_plain(lrc.render(doc(), "jp")), "orig 1\norig 2\n\norig 3\n")

    def test_roundtrip_original_only(self):
        d = doc()
        again = lrc.parse_lrc(lrc.doc_to_lrc(d, "jp"))
        self.assertEqual([(l.t, l.text) for l in again.lines], [(l.t, l.text) for l in d.lines])
        self.assertEqual(again.tags, d.tags)

    def test_roundtrip_through_cache_dict_keeps_tags(self):
        d = doc()
        self.assertEqual(LyricsDoc.from_dict(d.to_dict()), d)


class ShiftTest(unittest.TestCase):
    def test_shift_all(self):
        s = lrc.shifted(doc(), 1.0)
        self.assertAlmostEqual(s.lines[0].t, 13.4)

    def test_shift_range_and_clamp(self):
        d = LyricsDoc(lines=[LyricLine(0.5, "a"), LyricLine(5.0, "b"), LyricLine(None, "c")], synced=True)
        s = lrc.shifted(d, -1.0, start=0, end=2)
        self.assertEqual([l.t for l in s.lines], [0.0, 4.0, None])

    def test_original_is_not_modified(self):
        d = doc()
        lrc.shifted(d, 5)
        self.assertAlmostEqual(d.lines[0].t, 12.4)


class FixtureDocTest(unittest.TestCase):
    def test_fixture_doc_renders(self):
        d = LyricsDoc.from_dict(load_fixture("doc_sample.json"))
        self.assertEqual(lrc.render(d, "both").lines[0].text, "Original line one")


class SectionLabelTest(unittest.TestCase):
    def test_labels_are_recognised(self):
        for text in ["[Verse 1]", "[Refrain]", "[Pre-Chorus]", "[Chorus]", "[Bridge]", "[Outro]", "[Intro]", "(Chorus x2)",
                     "[Verse 2: Miku]", "Chorus:", "[サビ]", "【Aメロ】", "[Final Chorus]", "[Instrumental]", "[verse]"]:
            self.assertTrue(lrc.is_section_marker(text), text)

    def test_real_lyrics_are_not_labels(self):
        for text in ["Verse of the night", "(ㅇㅇ)", "(Pasha pasha)", "Look at me", "(Ooh-ooh)", "Chorus line forever", "(Miku!)", ""]:
            self.assertFalse(lrc.is_section_marker(text), text)

    def test_strip_keeps_timing_of_the_other_lines_and_collapses_gaps(self):
        doc = lrc.parse_lrc("[00:00.00][Verse 1]\n[00:01.00]one\n[00:05.00]\n[00:05.10][Refrain]\n[00:06.00]two\n[00:09.00]\n[00:09.10][Outro]")
        out = lrc.strip_sections(doc)
        self.assertEqual([(l.t, l.text) for l in out.lines], [(1.0, "one"), (5.0, ""), (6.0, "two")])
        self.assertEqual(len(doc.lines), 7)

    def test_render_never_emits_labels_in_any_mode(self):
        doc = lrc.parse_lrc("[00:01.00][Chorus]\n[00:02.00]line")
        for mode in lrc.MODES:
            self.assertEqual([l.text for l in lrc.render(doc, mode).lines], ["line"])


if __name__ == "__main__":
    unittest.main()

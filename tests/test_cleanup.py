import unittest

from app.core.download_options import DEFAULT_FORMAT, download_options, output_extension
from app.core.meta.cleanup import clean_artist, clean_artists, clean_title, is_noise, parse_title, split_roles


class CleanupTest(unittest.TestCase):
    def test_noise_brackets_removed(self):
        self.assertEqual(clean_title("TAK - MTMTM [Official MV]", "TAK"), "MTMTM")
        self.assertEqual(clean_title("Senbonzakura (Official Video)", "Kurousa-P"), "Senbonzakura")
        self.assertEqual(clean_title("【MV】Title【オリジナル】", "Neru"), "Title")
        self.assertEqual(parse_title("Song (Official Lyric Video)").removed, ["Official Lyric Video"])

    def test_noise_detection(self):
        for t in ("Official MV", "MV Full ver.", "4K", "オリジナル曲", "Official Audio"):
            self.assertTrue(is_noise(t), t)
        for t in ("Remix", "Senbonzakura", "Live at Budokan", "Instrumental"):
            self.assertFalse(is_noise(t), t)

    def test_bilingual_title_and_versions_kept(self):
        self.assertEqual(clean_title("千本桜 (Senbonzakura)", "黒うさP - Topic"), "千本桜 (Senbonzakura)")
        self.assertEqual(clean_title("Title (Remix) [Official Video]", "Neru"), "Title (Remix)")
        self.assertEqual(clean_title("Title (Instrumental)", "Neru"), "Title (Instrumental)")

    def test_vocalist_bracket_goes_to_vocalists(self):
        p = parse_title("【初音ミク】千本桜【オリジナル】", "黒うさP")
        self.assertEqual((p.title, p.artists, p.producers, p.vocalists), ("千本桜", ["黒うさP"], ["黒うさP"], ["初音ミク"]))
        self.assertEqual(parse_title("【MV】Title【Kagamine Rin】", "Neru P").vocalists, ["Kagamine Rin"])

    def test_feat_in_title(self):
        p = parse_title("Song feat. Miku (Remix)", "Neru")
        self.assertEqual(p.title, "Song (Remix)")
        self.assertEqual(p.artists, ["Neru", "Miku"])
        self.assertEqual(parse_title("Song (feat. TAK)", "Neru").artists, ["Neru", "TAK"])

    def test_vocaloid_layouts(self):
        p = parse_title("MTMTM / TAK feat. 初音ミク")
        self.assertEqual((p.title, p.artists, p.vocalists), ("MTMTM", ["TAK", "初音ミク"], ["初音ミク"]))
        p = parse_title("Kurousa-P - Senbonzakura")
        self.assertEqual((p.title, p.artists, p.producers), ("Senbonzakura", ["Kurousa-P"], ["Kurousa-P"]))
        self.assertEqual(parse_title("Senbonzakura / Kurousa-P").title, "Senbonzakura")

    def test_channel_decides_the_separator(self):
        self.assertEqual(parse_title("TAK - MTMTM", "TAK").title, "MTMTM")
        self.assertEqual(parse_title("MTMTM - TAK", "TAK").title, "MTMTM")
        self.assertEqual(parse_title("A - B", None).title, "A - B")

    def test_artist_cleanup(self):
        self.assertEqual(clean_artist("Kurousa-P - Topic"), "Kurousa-P")
        self.assertEqual(clean_artist("TAKVEVO"), "TAKVEVO")
        self.assertEqual(clean_artist("Adele VEVO"), "Adele")
        self.assertEqual(clean_artists(["TAK, DORIDORI", "tak", "Kurousa-P - Topic"]), ["TAK", "DORIDORI", "Kurousa-P"])
        self.assertEqual(clean_artists(None), [])

    def test_roles(self):
        prod, voc, other = split_roles(["Kurousa-P", "Hatsune Miku", "TAK", "KEEP"])
        self.assertEqual((prod, voc, other), (["Kurousa-P"], ["Hatsune Miku"], ["TAK", "KEEP"]))

    def test_empty_title_falls_back_to_raw(self):
        self.assertEqual(clean_title("【MV】", "TAK"), "【MV】")


class DownloadOptionsTest(unittest.TestCase):
    def post(self, fmt):
        return download_options(fmt)["postprocessors"][0]

    def test_mp3_is_the_default(self):
        self.assertEqual(DEFAULT_FORMAT, "mp3")
        for fmt in (None, "", "mp3", "MP3", "wav", "flac"):
            self.assertEqual(self.post(fmt)["preferredcodec"], "mp3", fmt)
            self.assertEqual(output_extension(fmt), "mp3")

    def test_m4a_keeps_the_stream(self):
        o = download_options("m4a")
        self.assertEqual(o["postprocessors"][0]["preferredcodec"], "m4a")
        self.assertIn("ext=m4a", o["format"])
        self.assertNotIn("preferredquality", o["postprocessors"][0])
        self.assertEqual(output_extension("mp4"), "m4a")

    def test_settings_default_matches(self):
        from app.core.settings import Settings

        self.assertEqual(Settings().audio_format, DEFAULT_FORMAT)

    def test_single_item_only(self):
        self.assertTrue(download_options()["noplaylist"])


class CleanCommandTest(unittest.TestCase):
    def test_clean_command(self):
        import contextlib, io
        from app.cli.main import main

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["clean", "【初音ミク】千本桜【オリジナル】", "--channel", "黒うさP - Topic"])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("title:     千本桜", out)
        self.assertIn("vocalists: 初音ミク", out)

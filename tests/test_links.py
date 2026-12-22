import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from app.core.meta import links, ytm
from app.core.meta.links import parse_link, parse_many, parse_start

VID = "dQw4w9WgXcQ"
LIST = "PLabcdefghijklmnopqrstuvwx"


class VideoLinksTest(unittest.TestCase):
    def check(self, text, *, source, music=False, start=None):
        link = parse_link(text)
        self.assertEqual((link.kind, link.video_id, link.source, link.music, link.start), ("video", VID, source, music, start), text)
        return link

    def test_every_video_layout(self):
        self.check(f"https://www.youtube.com/watch?v={VID}", source="watch")
        self.check(f"https://youtube.com/watch?v={VID}&feature=share", source="watch")
        self.check(f"https://m.youtube.com/watch?v={VID}", source="watch")
        self.check(f"https://music.youtube.com/watch?v={VID}", source="watch", music=True)
        self.check(f"https://youtu.be/{VID}", source="youtu.be")
        self.check(f"https://youtu.be/{VID}?si=abcDEF123", source="youtu.be")
        self.check(f"https://www.youtube.com/shorts/{VID}", source="short")
        self.check(f"https://www.youtube.com/embed/{VID}", source="embed")
        self.check(f"https://www.youtube-nocookie.com/embed/{VID}", source="embed")
        self.check(f"https://www.youtube.com/live/{VID}?feature=share", source="live")
        self.check(f"https://www.youtube.com/v/{VID}", source="embed")

    def test_scheme_and_www_are_optional(self):
        self.check(f"youtu.be/{VID}", source="youtu.be")
        self.check(f"www.youtube.com/watch?v={VID}", source="watch")
        self.check(f"music.youtube.com/watch?v={VID}", source="watch", music=True)
        self.check(f"  HTTPS://WWW.YOUTUBE.COM/watch?v={VID}  ", source="watch")

    def test_start_time(self):
        self.check(f"https://youtu.be/{VID}?t=90", source="youtu.be", start=90)
        self.check(f"https://www.youtube.com/watch?v={VID}&t=1m30s", source="watch", start=90)
        self.check(f"https://www.youtube.com/watch?v={VID}&start=12", source="watch", start=12)
        self.check(f"https://youtu.be/{VID}#t=45", source="youtu.be", start=45)
        self.assertEqual([parse_start(x) for x in ("90", "90s", "1m30s", "1h2m3s", "", None, "abc")],
                         [90, 90, 90, 3723, None, None, None])

    def test_tracking_parameters_are_ignored(self):
        link = self.check(f"https://www.youtube.com/watch?v={VID}&utm_source=x&si=abc&pp=zzz", source="watch")
        self.assertEqual(link.watch_url, f"https://www.youtube.com/watch?v={VID}")
        self.assertEqual(parse_link(f"https://music.youtube.com/watch?v={VID}").watch_url, f"https://music.youtube.com/watch?v={VID}")

    def test_video_inside_a_playlist(self):
        link = parse_link(f"https://www.youtube.com/watch?v={VID}&list={LIST}&index=3")
        self.assertEqual((link.kind, link.video_id, link.playlist_id), ("video", VID, LIST))
        self.assertTrue(link.has_playlist)
        self.assertEqual(link.playlist_url, f"https://www.youtube.com/playlist?list={LIST}")

    def test_mix_and_private_lists_are_not_offered(self):
        mix = parse_link(f"https://www.youtube.com/watch?v={VID}&list=RD{VID}&start_radio=1")
        self.assertEqual((mix.kind, mix.video_id, mix.is_mix, mix.has_playlist), ("video", VID, True, False))
        liked = parse_link(f"https://www.youtube.com/watch?v={VID}&list=LL")
        self.assertEqual((liked.needs_login, liked.has_playlist), (True, False))
        self.assertTrue(parse_link(f"https://www.youtube.com/watch?v={VID}&list=RDAMVM{VID}").is_mix)

    def test_a_bad_video_id_is_unsupported(self):
        for text in ("https://www.youtube.com/watch?v=short", f"https://youtu.be/{VID}x" + "y" * 0 + "/", "https://www.youtube.com/shorts/abc"):
            link = parse_link(text)
            if link.kind == "video":
                self.assertEqual(len(link.video_id), 11)
            else:
                self.assertEqual(link.kind, "unsupported", text)
        self.assertIn("not a video id", parse_link("https://www.youtube.com/watch?v=short").reason)


class OtherLinksTest(unittest.TestCase):
    def test_playlist_pages(self):
        link = parse_link(f"https://www.youtube.com/playlist?list={LIST}")
        self.assertEqual((link.kind, link.playlist_id, link.music, link.is_album, link.is_mix), ("playlist", LIST, False, False, False))
        album = parse_link("https://music.youtube.com/playlist?list=OLAK5uy_nAbCdEfGhIj")
        self.assertEqual((album.kind, album.is_album, album.music), ("playlist", True, True))
        self.assertTrue(parse_link("https://www.youtube.com/playlist?list=RDCLAK5uy_abcdefghijkl").is_mix is False)
        self.assertTrue(parse_link("https://www.youtube.com/playlist?list=RDEMabcdefghijklmn").is_mix)
        self.assertTrue(parse_link("https://www.youtube.com/playlist?list=WL").needs_login)

    def test_watch_with_only_a_list_is_a_playlist(self):
        link = parse_link(f"https://music.youtube.com/watch?list={LIST}")
        self.assertEqual((link.kind, link.playlist_id), ("playlist", LIST))

    def test_album_and_channel_pages(self):
        album = parse_link("https://music.youtube.com/browse/MPREb_AbCdEf12345")
        self.assertEqual((album.kind, album.browse_id, album.music), ("album", "MPREb_AbCdEf12345", True))
        for text, ref in (("https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv", "UCabcdefghijklmnopqrstuv"),
                          ("https://www.youtube.com/@kurousa", "@kurousa"), ("https://www.youtube.com/c/KurousaP", "KurousaP"),
                          ("https://music.youtube.com/channel/UCabcdefghijklmnopqrstuv", "UCabcdefghijklmnopqrstuv"),
                          ("https://music.youtube.com/browse/UCabcdefghijklmnopqrstuv", "UCabcdefghijklmnopqrstuv")):
            link = parse_link(text)
            self.assertEqual((link.kind, link.channel), ("channel", ref), text)
        page = parse_link("https://music.youtube.com/browse/VLPLabcdefghijklmnop")
        self.assertEqual((page.kind, page.playlist_id), ("playlist", "PLabcdefghijklmnop"))

    def test_unusable_links(self):
        for text, why in (("https://example.com/watch?v=dQw4w9WgXcQ", "not a YouTube link"),
                          ("https://www.youtube.com/", "no video or playlist"),
                          ("https://www.youtube.com/feed/subscriptions", "not a video, playlist, album or channel"),
                          ("https://www.youtube.com/playlist", "without a list id"),
                          ("https://music.youtube.com/explore", "not a video, playlist, album or channel")):
            link = parse_link(text)
            self.assertEqual(link.kind, "unsupported", text)
            self.assertIn(why, link.reason, text)
            self.assertTrue(link.is_link)


class TextAndIdsTest(unittest.TestCase):
    def test_bare_ids(self):
        link = parse_link(VID)
        self.assertEqual((link.kind, link.video_id, link.source), ("video", VID, "id"))
        self.assertEqual(parse_link("-abc_DEF123").kind, "video")
        pl = parse_link(LIST)
        self.assertEqual((pl.kind, pl.playlist_id), ("playlist", LIST))
        self.assertTrue(parse_link("OLAK5uy_nAbCdEfGhIj").is_album)

    def test_words_are_not_ids(self):
        for text in ("Senbonzakur", "Hatsunemiku", "YOASOBIIDOL", "senbonzakura", "千本桜", "Kurousa-P - Senbonzakura", "idol", ""):
            link = parse_link(text)
            self.assertEqual(link.kind, "text", text)
            self.assertFalse(link.is_link)
        self.assertEqual(parse_link("  千本桜 黒うさP ").text, "千本桜 黒うさP")

    def test_never_raises(self):
        for text in (None, "http://", "https://[::1", "ftp://x", "https://youtu.be/", "://", "https://www.youtube.com/watch?v="):
            self.assertIsNotNone(parse_link(text))

    def test_video_id_from_uses_the_parser(self):
        for text in (f"https://music.youtube.com/watch?v={VID}&list=PLx", f"https://youtu.be/{VID}?t=3", f"https://www.youtube.com/live/{VID}",
                     VID, f" {VID} "):
            self.assertEqual(ytm.video_id_from(text), VID, text)
        self.assertEqual(ytm.video_id_from(" something "), "something")


class ManyTest(unittest.TestCase):
    def test_pasted_block(self):
        block = f"""
        https://youtu.be/{VID}
        https://www.youtube.com/playlist?list={LIST}

        千本桜 黒うさP
        check these: https://music.youtube.com/watch?v={VID}, and https://youtu.be/{VID}!
        """
        items = parse_many(block)
        self.assertEqual([i.kind for i in items], ["video", "playlist", "text"])
        self.assertEqual(items[0].video_id, VID)
        self.assertEqual(items[1].playlist_id, LIST)
        self.assertEqual(items[2].text, "千本桜 黒うさP")

    def test_punctuation_after_a_link_is_not_part_of_it(self):
        for tail in ("!", ".", ",", ")", "?"):
            items = parse_many(f"look at https://youtu.be/{VID}{tail}")
            self.assertEqual([(i.kind, i.video_id) for i in items], [("video", VID)], tail)

    def test_empty_and_windows_line_ends(self):
        self.assertEqual(parse_many(""), [])
        self.assertEqual(parse_many(None), [])
        self.assertEqual(len(parse_many(f"https://youtu.be/{VID}\r\nhttps://youtu.be/dQw4w9WgXcR\r\n")), 2)

    def test_two_links_on_one_line(self):
        items = parse_many(f"https://youtu.be/{VID} https://www.youtube.com/playlist?list={LIST}")
        self.assertEqual([i.kind for i in items], ["video", "playlist"])

    def test_to_dict_is_json(self):
        d = parse_link(f"https://music.youtube.com/watch?v={VID}&list={LIST}&t=5").to_dict()
        json.dumps(d)
        self.assertEqual((d["watch_url"], d["playlist_url"], d["start"]),
                         (f"https://music.youtube.com/watch?v={VID}", f"https://music.youtube.com/playlist?list={LIST}", 5))


class CliTest(unittest.TestCase):
    def run_cli(self, *argv):
        from app.cli.main import main

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_link_command(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "links.json"
            code, out, err = self.run_cli("link", f"https://music.youtube.com/watch?v={VID}&list={LIST}&t=1m30s", "千本桜 黒うさP",
                                          "https://example.com/x", "--json", str(target))
            self.assertEqual(code, 0, err)
            self.assertIn(f"1. [video] video {VID}, music.youtube.com, via watch, starts at 90s, also in playlist {LIST}", out)
            self.assertIn("2. [text] search text: 千本桜 黒うさP", out)
            self.assertIn("3. [unsupported] not usable: example.com is not a YouTube link", out)
            self.assertEqual([i["kind"] for i in json.loads(target.read_text(encoding="utf-8"))], ["video", "text", "unsupported"])

    def test_link_command_exit_codes(self):
        code, _, _ = self.run_cli("link", "https://example.com/x")
        self.assertEqual(code, 2)
        code, out, _ = self.run_cli("link", f"https://www.youtube.com/watch?v={VID}&list=RD{VID}")
        self.assertEqual(code, 0)
        self.assertIn("mix (ignored)", out)

    def test_search_refuses_a_link_and_says_what_to_do(self):
        code, out, err = self.run_cli("search", f"https://youtu.be/{VID}")
        self.assertEqual(code, 1)
        self.assertIn("that is a link", err)
        self.assertIn("ytm info", err)
        self.assertEqual(out, "")


if __name__ == "__main__":
    unittest.main()

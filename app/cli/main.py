from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
import sys

from app import APP_NAME, __version__
from app.core import cache as cache_mod
import time

from app.core import doctor, paths, settings as settings_mod
from app.core.events import EventBus
from app.core.http import HttpClient, HttpError
from app.core.logging_setup import setup_logging

TAGS = {"OK": "[ OK ]", "WARN": "[WARN]", "FAIL": "[FAIL]"}


def cmd_doctor(args) -> int:
    results = doctor.run_checks()
    for status, text in results:
        print(f"{TAGS[status]} {text}")
    return 1 if doctor.has_failure(results) else 0


def cmd_info(args) -> int:
    print(f"{APP_NAME} {__version__}")
    print(f"portable mode : {'yes' if paths.is_portable() else 'no'}")
    print(f"data folder   : {paths.data_dir()}")
    print(f"settings file : {paths.settings_path()}")
    print(f"cache file    : {paths.cache_path()}")
    print(f"log folder    : {paths.log_dir()}")
    print(f"output folder : {settings_mod.load().resolved_output_dir()}")
    return 0


def cmd_settings(args) -> int:
    if args.action == "show":
        print(json.dumps(settings_mod.load().to_dict(), indent=2, ensure_ascii=False))
        return 0
    if args.action == "path":
        print(paths.settings_path())
        return 0
    if args.action == "reset":
        settings_mod.save(settings_mod.Settings())
        print("settings reset to defaults")
        return 0
    if args.action == "set":
        if not args.key or args.value is None:
            print("usage: settings set <name> <value>", file=sys.stderr)
            return 2
        try:
            current = settings_mod.load()
            setattr(current, args.key, settings_mod.Settings.coerce(args.key, args.value))
        except settings_mod.SettingsError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        settings_mod.save(current)
        print(f"{args.key} = {getattr(current, args.key)}")
        return 0
    return 2


def cmd_cache(args) -> int:
    from app.core.meta.art import ArtStore

    store = ArtStore(paths.art_dir())
    with cache_mod.Cache(paths.cache_path()) as c:
        if args.action == "clear":
            c.clear()
            n = store.clear()
            print("cache cleared" + (f" ({n} picture file(s) deleted)" if n else ""))
        else:
            for name, count in c.stats().items():
                print(f"{name:13}: {count}")
            files = list(store.folder.glob("*.img"))
            print(f"{'pictures':13}: {len(files)} ({store.size() / 1048576:.1f} MB)")
    return 0


def cmd_http(args) -> int:
    settings = settings_mod.load()
    with cache_mod.Cache(paths.cache_path()) as cache, HttpClient.from_settings(settings, cache) as client:
        ttl = None if args.no_cache or settings.http_cache_hours == 0 else settings.http_cache_hours * 3600
        start = time.perf_counter()
        try:
            resp = client.get(args.url, ttl=ttl)
        except HttpError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        ms = (time.perf_counter() - start) * 1000
        print(f"status      : {resp.status}")
        print(f"from cache  : {'yes' if resp.from_cache else 'no'}")
        print(f"time        : {ms:.0f} ms")
        print(f"length      : {len(resp.text)} characters")
        print("preview     : " + resp.text[:300].replace("\n", " "))
    return 0


def cmd_match(args) -> int:
    from app.core.lyrics.base import Candidate, TrackQuery
    from app.core.lyrics.match import rank

    try:
        with open(args.file, encoding="utf-8") as fh:
            data = json.load(fh)
        candidates = [Candidate.from_dict(c) for c in data["candidates"]]
    except (OSError, ValueError, KeyError) as exc:
        print(f"error: cannot read candidates from {args.file}: {exc}", file=sys.stderr)
        return 1
    if args.artist is None and args.title is None and "query" in data:
        query = TrackQuery(**data["query"])
    else:
        query = TrackQuery.simple(args.artist or "", args.title or "", args.duration)
    print(f"query: {query.titles} / {query.artists} / {query.duration}s")
    for i, m in enumerate(rank(query, candidates, include_rejected=True), 1):
        c = m.candidate
        status = "ok  " if m.accepted else "SKIP"
        art = "-" if m.artist is None else f"{m.artist:.2f}"
        print(f"{i}. {status} {m.score:.2f} [{c.provider}] {c.title} / {c.artist}"
              f"{' (synced)' if c.synced else ''}  title={m.title:.2f} artist={art}"
              f"{'  ' + m.reason if m.reason else ''}")
    return 0


def cmd_lrc(args) -> int:
    from app.core.lyrics import lrc
    from app.core.models import LyricsDoc

    try:
        with open(args.file, encoding="utf-8") as fh:
            raw = fh.read()
        doc = LyricsDoc.from_dict(json.loads(raw)) if args.file.lower().endswith(".json") else lrc.parse_lrc(raw)
    except (OSError, ValueError) as exc:
        print(f"error: cannot read {args.file}: {exc}", file=sys.stderr)
        return 1
    rendered = lrc.render(doc, args.mode)
    kind = "synced" if doc.synced else "plain (no timestamps)"
    print(f"; {len(doc.lines)} lines, {kind}, modes available: {', '.join(lrc.available_modes(doc))}", file=sys.stderr)
    if rendered.note:
        print(f"; note: {rendered.note}", file=sys.stderr)
    sys.stdout.write(lrc.to_plain(rendered) if args.plain else lrc.to_lrc(rendered, doc.tags))
    return 0


def _provider_command(args, make_provider) -> int:
    from app.core.http import HttpxTransport, RecordingTransport, ReplayTransport
    from app.core.lyrics import lrc
    from app.core.lyrics.base import ProviderError, TrackQuery
    from app.core.lyrics.match import rank

    settings = settings_mod.load()
    query = TrackQuery(titles=[args.title, *(args.alias or [])], artists=list(args.artist or []), duration=args.duration)
    ttl = None if args.no_cache or settings.http_cache_hours == 0 else settings.http_cache_hours * 3600
    transport = None
    with cache_mod.Cache(paths.cache_path()) as cache:
        if args.replay:
            transport = ReplayTransport(args.replay)
            if not len(transport):
                print(f"error: no recorded responses in {args.replay}", file=sys.stderr)
                return 1
            client = HttpClient(transport=transport, intervals={}, retries=0)
        elif args.save:
            client = HttpClient.from_settings(settings, None, transport=RecordingTransport(HttpxTransport(), args.save))
        else:
            client = HttpClient.from_settings(settings, cache)
        provider = make_provider(client, None if (args.save or args.replay) else ttl)
        try:
            with client:
                candidates = provider.search(query)
                ranked = rank(query, candidates, include_rejected=True)
                print(f"query: {query.titles} / {query.artists}" + (f" / {query.duration:g}s" if query.duration else ""))
                if not ranked:
                    print("no lyrics found")
                    if getattr(provider, "last_note", ""):
                        print(f"; {provider.last_note}")
                for i, m in enumerate(ranked, 1):
                    c = m.candidate
                    art = "-" if m.artist is None else f"{m.artist:.2f}"
                    dur = f" {c.duration:g}s" if c.duration else ""
                    info = f"[{c.id}{dur}{', synced' if c.synced else ''}"
                    if c.extra.get("lines") is not None:
                        info += f", {c.extra['lines']} lines"
                    if c.extra.get("language"):
                        info += f", {c.extra['language']}"
                    print(f"{i}. {'ok  ' if m.accepted else 'SKIP'} {m.score:.2f} {c.title} / {c.artist or '?'}  {info}]"
                          f"  title={m.title:.2f} artist={art}{'  ' + m.reason if m.reason else ''}")
                    if c.extra.get("summary"):
                        print(f"     {c.extra['summary']}")
                if args.action == "show":
                    good = [m for m in ranked if m.accepted]
                    if not good:
                        print("error: nothing accepted to show", file=sys.stderr)
                        return 1
                    if not 1 <= args.pick <= len(good):
                        print(f"error: --pick must be 1..{len(good)} (accepted results)", file=sys.stderr)
                        return 2
                    doc = provider.fetch(good[args.pick - 1].candidate)
                    rendered = lrc.render(doc, args.mode)
                    kind = "synced" if doc.synced else "plain (no timestamps)"
                    print(f"; {len(doc.lines)} lines, {kind}, modes available: {', '.join(lrc.available_modes(doc))}",
                          file=sys.stderr)
                    if rendered.note:
                        print(f"; note: {rendered.note}", file=sys.stderr)
                    print()
                    sys.stdout.write(lrc.to_plain(rendered) if args.plain else lrc.to_lrc(rendered))
        except ProviderError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if args.save:
            print(f"; saved responses to {args.save}", file=sys.stderr)
        if transport is not None and transport.misses:
            print(f"; {len(transport.misses)} request(s) were not in the recorded folder", file=sys.stderr)
    return 0


def cmd_wiki(args) -> int:
    from app.core.lyrics.providers.vocawiki import VocaWikiProvider

    return _provider_command(args, lambda client, ttl: VocaWikiProvider(client, ttl=ttl))


def cmd_lrclib(args) -> int:
    from app.core.lyrics.providers.lrclib import LrclibProvider

    return _provider_command(args, lambda client, ttl: LrclibProvider(client, ttl=ttl))


def cmd_vocadb(args) -> int:
    from app.core.lyrics.providers.vocadb import VocaDbProvider

    return _provider_command(args, lambda client, ttl: VocaDbProvider(client, ttl=ttl))


def cmd_romaji(args) -> int:
    from app.core.lyrics import lrc, romaji
    from app.core.models import LyricsDoc

    try:
        reader = romaji.KakasiReader()
    except romaji.RomajiUnavailable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.file:
        try:
            with open(args.file, encoding="utf-8") as fh:
                raw = fh.read()
            doc = LyricsDoc.from_dict(json.loads(raw)) if args.file.lower().endswith(".json") else lrc.parse_lrc(raw)
        except (OSError, ValueError) as exc:
            print(f"error: cannot read {args.file}: {exc}", file=sys.stderr)
            return 1
        doc, n = romaji.fill_romaji(doc, reader, overwrite=args.overwrite)
        rendered = lrc.render(doc, args.mode)
        print(f"; romaji added to {n} line(s); modes available: {', '.join(lrc.available_modes(doc))}", file=sys.stderr)
        if rendered.note:
            print(f"; note: {rendered.note}", file=sys.stderr)
        sys.stdout.write(lrc.to_plain(rendered) if args.plain else lrc.to_lrc(rendered, doc.tags))
        return 0
    if not args.text:
        print("error: give some text, or --file", file=sys.stderr)
        return 2
    for line in args.text.splitlines():
        print(reader.convert(line))
    return 0


def cmd_lyrics(args) -> int:
    from app.core.http import HttpxTransport, RecordingTransport, ReplayTransport
    from app.core.lyrics import lrc, resolver
    from app.core.lyrics.base import TrackQuery

    title, artist = args.title, args.artist
    if args.query:
        left, sep, right = args.query.partition(" - ")
        artist, title = (left.strip(), right.strip()) if sep else (artist, args.query.strip())
    if not title:
        print('error: give "artist - title" or --title', file=sys.stderr)
        return 2
    query = TrackQuery(titles=[title, *(args.alias or [])], artists=[artist] if artist else [], duration=args.duration)
    settings = settings_mod.load()
    ttl = None if args.no_cache or settings.http_cache_hours == 0 else settings.http_cache_hours * 3600
    offline = bool(args.save or args.replay)
    with cache_mod.Cache(paths.cache_path()) as cache:
        transport = None
        if args.replay:
            transport = ReplayTransport(args.replay)
            if not len(transport):
                print(f"error: no recorded responses in {args.replay}", file=sys.stderr)
                return 1
            client = HttpClient(transport=transport, intervals={}, retries=0)
        elif args.save:
            client = HttpClient.from_settings(settings, None, transport=RecordingTransport(HttpxTransport(), args.save))
        else:
            client = HttpClient.from_settings(settings, cache)
        reader = None if args.no_romaji else resolver.default_reader()
        res_cache = None if (args.no_cache or offline) else cache
        rs = resolver.Resolver(resolver.default_providers(client, None if offline else ttl), reader=reader, cache=res_cache)
        with client:
            result = rs.resolve(query, use_cache=res_cache is not None)
        print(f"query: {query.titles} / {query.artists}" + (f" / {query.duration:g}s" if query.duration else ""), file=sys.stderr)
        for step in result.steps:
            print(f"; {step}", file=sys.stderr)
        if args.save:
            print(f"; saved responses to {args.save}", file=sys.stderr)
        if transport is not None and transport.misses:
            print(f"; {len(transport.misses)} request(s) were not in the recorded folder", file=sys.stderr)
        if not result.found:
            print("no lyrics found", file=sys.stderr)
            return 1
        doc = result.doc
        rendered = lrc.render(doc, args.mode)
        kind = "synced" if doc.synced else "plain (no timestamps)"
        print(f"; result: {len(doc.lines)} lines, {kind}, source {doc.source}; modes available: "
              f"{', '.join(lrc.available_modes(doc))}", file=sys.stderr)
        if rendered.note:
            print(f"; note: {rendered.note}", file=sys.stderr)
        print()
        sys.stdout.write(lrc.to_plain(rendered) if args.plain else lrc.to_lrc(rendered, doc.tags))
        if args.json:
            with open(args.json, "w", encoding="utf-8") as fh:
                json.dump(doc.to_dict(), fh, ensure_ascii=False, indent=1)
            print(f"; document saved to {args.json}", file=sys.stderr)
    return 0


def cmd_tags(args) -> int:
    from app.core.models import LyricsDoc
    from app.core.tagger import embed
    from app.core.tagger.common import Picture, TagBundle, TagError
    from app.core.tagger.files import handler_for

    try:
        h = handler_for(args.file)
        if args.action == "show":
            b = h.read(args.file)
            print(f"file:         {args.file}")
            print(f"container:    {b.container or '(no tag)'}" + (f", {b.duration:.1f}s" if b.duration else ""))
            print(f"title:        {b.title or '-'}")
            print(f"artist:       {b.artist or '-'}")
            print(f"album artist: {b.album_artist or '-'}")
            print(f"album:        {b.album or '-'}")
            trk = "-" if b.track_no is None else f"{b.track_no}" + (f"/{b.track_total}" if b.track_total else "")
            print(f"track / year: {trk} / {b.year or '-'}")
            for label, pic, ok in (("cover", b.cover, True), ("artist pic", b.artist_picture, h.artist_picture)):
                print(f"{label + ':':<13} " + (f"{pic.mime}, {len(pic.data)} bytes" if pic else "-" if ok else f"- (not available in {h.name})"))
            n = len((b.lyrics or "").splitlines())
            print(f"lyrics:       {b.lyrics_state}" + (f" ({n} lines, language {b.lyrics_lang})" if b.lyrics else ""))
            print(f"synced (SYLT): " + (f"{len(b.synced)} lines" if b.synced else "-" if h.synced_lyrics else f"- (not available in {h.name})"))
            if args.lyrics_text and b.lyrics:
                print()
                print(b.lyrics)
            return 0
        bundle = TagBundle(title=args.title, artist=args.artist, album_artist=args.album_artist, album=args.album,
                           track_no=args.track, track_total=args.track_total, year=args.year)
        if bundle.album_artist is None and args.artist and settings_mod.load().album_artist_from_credit:
            from app.core.tagger.common import primary_artist

            bundle.album_artist = primary_artist(args.artist)
        if args.artist_picture and not h.artist_picture:
            print(f"; note: {h.name} has no artist-picture slot: --artist-picture skipped", file=sys.stderr)
            args.artist_picture = None
        for attr, path in (("cover", args.cover), ("artist_picture", args.artist_picture)):
            if path:
                try:
                    with open(path, "rb") as fh:
                        setattr(bundle, attr, Picture.from_bytes(fh.read()))
                except OSError as exc:
                    print(f"error: cannot read {path}: {exc}", file=sys.stderr)
                    return 1
        if args.doc:
            try:
                with open(args.doc, encoding="utf-8") as fh:
                    doc = LyricsDoc.from_dict(json.load(fh))
            except (OSError, ValueError) as exc:
                print(f"error: cannot read {args.doc}: {exc}", file=sys.stderr)
                return 1
            fmt = args.format or settings_mod.load().embed_format
            payload = embed.build_payload(doc, args.mode, fmt)
            bundle.lyrics, bundle.lyrics_lang, bundle.synced = payload.text, payload.lang, payload.synced
            if not h.synced_lyrics:
                if payload.synced:
                    print(f"; note: {h.name} has no synced-lyrics tag: SYLT skipped, lyrics text only", file=sys.stderr)
                bundle.synced = None
                payload.synced = None
            elif bundle.synced is None:
                bundle.synced = []
            print(f"; lyrics: {fmt} format, mode {args.mode}, {len(payload.text.splitlines())} lines"
                  + (f", SYLT {len(payload.synced)} lines" if payload.synced else ", no SYLT"), file=sys.stderr)
            if payload.note:
                print(f"; note: {payload.note}", file=sys.stderr)
        h.write(args.file, bundle)
        print(f"; tags written to {args.file}", file=sys.stderr)
        if args.txt or args.txt_dir:
            if not args.doc:
                print("error: --txt needs --doc", file=sys.stderr)
                return 1
            from app.core.tagger import txt

            now = h.read(args.file)
            path, res = txt.write_txt(settings_mod.load().resolved_output_dir(), doc, args.mode, title=now.title,
                                      artist=now.artist, album=now.album, folder=args.txt_dir)
            print(f"; .txt written to {path}" + (f" ({res.note})" if res.note else ""), file=sys.stderr)
        return 0
    except TagError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def cmd_clean(args) -> int:
    from app.core.meta.cleanup import parse_title

    p = parse_title(args.title, args.channel)
    print(f"title:     {p.title}")
    print(f"artists:   {', '.join(p.artists) or '-'}")
    print(f"producers: {', '.join(p.producers) or '-'}")
    print(f"vocalists: {', '.join(p.vocalists) or '-'}")
    print(f"removed:   {' | '.join(p.removed) or '-'}")
    return 0


def _ytm_backend(args):
    from app.core.meta import ytm

    if args.replay:
        backend = ytm.ReplayBackend(args.replay)
        if not len(backend):
            print(f"error: no recorded responses in {args.replay}", file=sys.stderr)
            return None
        return backend
    backend = ytm.RealBackend()
    return ytm.RecordingBackend(backend, args.save) if args.save else backend


def _print_track(m) -> None:
    print(f"  {m.video_id}  [{m.source_kind}]  {m.title}  -  {', '.join(m.artists) or '-'}")
    extra = [("album", m.album), ("album artist", m.album_artist), ("type", m.album_type), ("year", m.year),
             ("track", None if m.track_no is None else f"{m.track_no}/{m.track_total or '?'}"),
             ("duration", None if m.duration is None else f"{m.duration:.0f}s"), ("album id", m.album_id)]
    for label, value in extra:
        if value not in (None, ""):
            print(f"      {label}: {value}")


def cmd_ytm(args) -> int:
    from app.core.meta import ytm

    backend = _ytm_backend(args)
    if backend is None:
        return 1
    try:
        if args.action == "search":
            rows = ytm.search_songs(backend, args.text, limit=args.limit, kind="videos" if args.videos else "songs")
            if not rows:
                print("no results")
            for m in rows:
                _print_track(m)
            return 0
        vid = ytm.video_id_from(args.text)
        meta, notes = ytm.track_details(backend, vid)
        if meta is None:
            print("error: nothing found for " + vid, file=sys.stderr)
        else:
            _print_track(meta)
            if args.json:
                Path(args.json).write_text(json.dumps(meta.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
        for note in notes:
            print(f"; {note}", file=sys.stderr)
        return 0 if meta else 1
    except ytm.YtmError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _fmt_seconds(value) -> str:
    if value is None:
        return "-"
    value = int(round(value))
    return f"{value // 60}:{value % 60:02d}"


def _describe_link(link) -> str:
    if link.kind == "video":
        bits = [f"video {link.video_id}", "music.youtube.com" if link.music else "youtube.com", f"via {link.source}"]
        if link.start:
            bits.append(f"starts at {link.start}s")
        if link.playlist_id:
            note = "mix (ignored)" if link.is_mix else "login needed" if link.needs_login else "album list" if link.is_album else "playlist"
            bits.append(f"also in {note} {link.playlist_id}")
        return ", ".join(bits)
    if link.kind == "playlist":
        what = "album as a playlist" if link.is_album else "mix: an endless radio, not a list of songs" if link.is_mix \
            else "needs a login, cannot be read" if link.needs_login else "playlist"
        return f"{what} {link.playlist_id}"
    if link.kind == "album":
        return f"album page {link.browse_id}"
    if link.kind == "channel":
        return f"channel {link.channel}"
    if link.kind == "unsupported":
        return f"not usable: {link.reason}"
    return f"search text: {link.text}"


def cmd_link(args) -> int:
    from app.core.meta import links

    items = links.parse_many("\n".join(args.text))
    if not items:
        print("error: nothing to parse", file=sys.stderr)
        return 1
    for i, link in enumerate(items, 1):
        print(f"{i}. [{link.kind}] {_describe_link(link)}")
    if args.json:
        Path(args.json).write_text(json.dumps([l.to_dict() for l in items], ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if any(l.kind != "unsupported" for l in items) else 2


def cmd_resolve(args) -> int:
    from app.core.meta import resolve as rs, ytm

    backend = _ytm_backend(args)
    if backend is None:
        return 1
    prefer = settings_mod.load().prefer_topic
    if args.keep_video:
        prefer = False
    elif args.prefer_topic:
        prefer = True
    try:
        res = rs.resolve_video(backend, args.link, prefer_topic=prefer, limit=args.limit)
        if args.pick:
            if args.pick.lower() == "video":
                rs.keep_original(res)
            else:
                rs.use_candidate(backend, res, args.pick)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyError as exc:
        print(f"error: {exc.args[0]}", file=sys.stderr)
        return 1
    except ytm.YtmError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"asked:  {res.video_id}  [{res.original.source_kind}]  {res.original.title}  -  {res.original.artist_line or '-'}"
          f"  ({_fmt_seconds(res.original.duration)})")
    print(f"prefer Topic: {'on' if prefer else 'off'}")
    print(f"result: {res.video_id if not res.switched else res.final.video_id}  [{res.badge}]  {res.reason}")
    if res.switched or res.original is not res.final:
        _print_track(res.final)
    if res.needs_confirmation:
        print("ask the user: use the Topic candidate or keep the video (--pick 1 or --pick video)")
    pool = [h for h in [res.topic, *res.alternatives] if h is not None]
    for i, h in enumerate(pool, 1):
        art = "-" if h.match.artist is None else f"{h.match.artist:.2f}"
        delta = "" if h.duration_diff is None else f"  d={h.duration_diff:.0f}s"
        print(f"  candidate {i}: {h.score:.2f} {h.meta.video_id}  {h.meta.title}  -  {h.meta.artist_line or '-'}"
              f"  ({_fmt_seconds(h.meta.duration)})  artist={art}{delta}")
    for note in res.notes:
        print(f"; {note}", file=sys.stderr)
    if args.json:
        Path(args.json).write_text(json.dumps(res.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


def _download_tools(settings, ffmpeg_arg: str | None = None) -> tuple[str | None, dict | None]:
    from app.core.download import tools

    return tools.download_tools(settings, ffmpeg_arg)


def cmd_download(args) -> int:
    import signal
    import threading

    from app.core.download import ytdlp

    settings = settings_mod.load()
    fmt = args.format or settings.audio_format
    out = Path(args.out) if args.out else settings.resolved_output_dir()
    ffmpeg_location, js_runtimes = _download_tools(settings, args.ffmpeg)
    cancel = threading.Event()
    interactive = sys.stderr.isatty()
    state = {"stage": "", "step": -1}

    def show(p) -> None:
        if interactive:
            end = "\n" if p.stage == "done" else ""
            print("\r" + ytdlp.format_progress(p).ljust(78), end=end, file=sys.stderr, flush=True)
        else:
            step = int((p.percent or 0) // 10)
            if p.stage != state["stage"] or (p.stage == "downloading" and step != state["step"]):
                print(ytdlp.format_progress(p), file=sys.stderr, flush=True)
            state["stage"], state["step"] = p.stage, step

    previous = None
    try:
        def on_sigint(signum, frame):
            if cancel.is_set():
                raise KeyboardInterrupt
            print("\ncancelling (press Ctrl+C again to force)...", file=sys.stderr)
            cancel.set()
        previous = signal.signal(signal.SIGINT, on_sigint)
    except ValueError:
        previous = None
    if args.cancel_after:
        threading.Timer(args.cancel_after, cancel.set).start()
    try:
        res = ytdlp.download_audio(
            args.source, out, stem=args.name, audio_format=fmt, on_progress=show, cancel=cancel,
            ffmpeg_location=ffmpeg_location, on_exists=args.exists, retries=settings.http_retries, timeout=settings.http_timeout,
            js_runtimes=js_runtimes)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ytdlp.DownloadCancelled:
        print("cancelled: no file was kept", file=sys.stderr)
        return 3
    except ytdlp.DownloadError as exc:
        print(f"error [{exc.kind}]: {exc.message}" + ("  (can be retried)" if exc.retryable else ""), file=sys.stderr)
        if exc.detail and exc.detail != exc.message:
            print(f"; {exc.detail.splitlines()[0]}", file=sys.stderr)
        return 1
    finally:
        if previous is not None:
            signal.signal(signal.SIGINT, previous)
    print(f"{'skipped (file exists)' if res.skipped else 'saved'}: {res.path}")
    print(f"  {res.audio_format}, {res.size / 1024 / 1024:.2f} MB" + (f", {_fmt_seconds(res.duration)}" if res.duration else "")
          + (f", source {res.source_codec} {res.source_bitrate:.0f} kbps" if res.source_codec and res.source_bitrate else
             f", source {res.source_codec}" if res.source_codec else "")
          + f", {res.elapsed:.1f} s, yt-dlp {res.ytdlp_version or '?'}")
    if args.json:
        Path(args.json).write_text(json.dumps(res.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


def _short(text: str, n: int = 44) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _job_line(job, queue=None) -> str:
    when = ""
    if queue is not None and queue.is_waiting_retry(job):
        when = f"  retry in {max(0, job.not_before - time.time()):.0f} s"
    extra = ""
    if job.state.value == "done" and job.result.get("path"):
        extra = f"  -> {job.result['path']}"
    elif job.state.value in ("failed", "cancelled") or (job.error and job.state.value == "queued"):
        extra = f"  [{job.error_kind or '?'}] {job.error or ''}"
    return f"{job.id:>4}  {job.state.value:<11} try {job.attempts}  {_short(job.input)}{when}{extra}"


_PERCENT_STAGES = ("starting", "downloading", "converting", "done")


def _drive_queue(q, bus, *, watch: bool = False) -> tuple[dict, bool]:
    import signal
    import threading

    from app.core.download import queue as qmod
    from app.core.events import JobProgress, JobStateChanged

    state = {}
    outcome = {"failed": 0, "done": 0, "cancelled": 0}
    say = threading.Lock()

    def on_event(ev) -> None:
        with say:
            _on_event(ev)

    def _on_event(ev) -> None:
        if isinstance(ev, JobStateChanged):
            if ev.new in outcome:
                outcome[ev.new] += 1
            job = q.get(ev.job_id)
            print(f"[{ev.job_id}] {ev.new:<11} {_short(job.input) if job else ''}"
                  + (f"  -> {job.result.get('path')}" if job and ev.new == "done" and job.result.get("path") else "")
                  + (f"  {job.error}" if job and ev.new == "failed" else ""), file=sys.stderr, flush=True)
        elif isinstance(ev, JobProgress):
            key = (ev.stage, int(ev.percent // 10))
            if state.get(ev.job_id) != key:
                state[ev.job_id] = key
                shown = f"{ev.percent:.0f}%  " if ev.stage in _PERCENT_STAGES else ""
                print(f"[{ev.job_id}] {ev.stage}  {shown}{ev.message}".rstrip(), file=sys.stderr, flush=True)

    unsubscribe = [bus.subscribe(on_event, JobStateChanged), bus.subscribe(on_event, JobProgress)]
    interrupted = threading.Event()
    previous = None
    try:
        try:
            def on_sigint(signum, frame):
                if interrupted.is_set():
                    raise KeyboardInterrupt
                print("\nstopping: running jobs go back to the queue (press Ctrl+C again to force)...", file=sys.stderr)
                interrupted.set()
            previous = signal.signal(signal.SIGINT, on_sigint)
        except ValueError:
            previous = None
        q.start()
        waiting = len(q.list(qmod.UNFINISHED_STATES))
        print(f"queue: {waiting} job(s), up to {q.max_concurrent} at a time", file=sys.stderr, flush=True)
        while not interrupted.is_set():
            if q.wait_idle(0.3):
                if not watch:
                    break
                time.sleep(0.3)
        q.stop(timeout=15)
    finally:
        if previous is not None:
            signal.signal(signal.SIGINT, previous)
        for off in unsubscribe:
            off()
    return outcome, interrupted.is_set()


def cmd_queue(args) -> int:
    import signal
    import threading

    from app.core.download import queue as qmod, ytdlp
    from app.core.events import ErrorEvent, EventBus, JobProgress, JobStateChanged
    from app.core.models import JobState

    settings = settings_mod.load()
    action = args.action
    with cache_mod.Cache(paths.cache_path()) as db:
        bus = EventBus()
        if action == "run":
            from app.core import pipeline

            ffmpeg_location, js_runtimes = _download_tools(settings, args.ffmpeg)
            runner = pipeline.make_pipeline_runner(settings, cache=db, ffmpeg_location=ffmpeg_location, js_runtimes=js_runtimes)
        else:
            runner = lambda job, ctx: {}
        q = qmod.JobQueue(
            db, runner, bus=bus,
            max_concurrent=args.jobs or settings.max_concurrent_downloads,
            max_attempts=getattr(args, "attempts", None) or settings.queue_max_attempts,
            retry_base=getattr(args, "retry_delay", None) or settings.queue_retry_delay,
            lock_path=paths.data_dir() / "queue.lock")

        if action == "add":
            bad = 0
            if args.name and len(args.sources) > 1:
                print("error: --name works with one source only", file=sys.stderr)
                return 2
            options = {k: v for k, v in (("format", args.format), ("out", str(Path(args.out)) if args.out else None),
                                         ("name", args.name), ("exists", args.exists)) if v}
            options.setdefault("out", str(settings.resolved_output_dir()))
            options.setdefault("format", settings.audio_format)
            if args.download_only:
                options["mode"] = "download"
            if args.no_lyrics:
                options["no_lyrics"] = True
            if args.no_sync:
                options["no_sync"] = True
            for source in args.sources:
                try:
                    if args.download_only:
                        ytdlp.source_url(source)
                    else:
                        from app.core import pipeline

                        pipeline.check_input(source)
                except ValueError as exc:
                    print(f"skipped: {exc}", file=sys.stderr)
                    bad += 1
                    continue
                job, created = q.add(source, options, dedupe=not args.no_dedupe)
                print(("added" if created else "already in the queue") + f": {_job_line(job, q)}")
            return 1 if bad else 0

        if action in ("list", "status"):
            states = [JobState(args.state)] if getattr(args, "state", None) else None
            jobs = q.list(states, limit=args.limit, newest_first=True)[::-1] if args.limit else q.list(states)
            if action == "status" or not jobs:
                counts = q.counts()
                print("  ".join(f"{name} {n}" for name, n in counts.items() if n) or "the queue is empty")
            if action == "list":
                for job in jobs:
                    print(_job_line(job, q))
            if args.json:
                Path(args.json).write_text(json.dumps(
                    [{"id": j.id, "state": j.state.value, "input": j.input, "attempts": j.attempts, "error": j.error,
                      "error_kind": j.error_kind, "options": j.options, "result": j.result} for j in jobs],
                    ensure_ascii=False, indent=1), encoding="utf-8")
            return 0

        if action == "cancel":
            if args.target == "all":
                print(f"cancelled {q.cancel_all()} job(s)")
                return 0
            outcome = q.cancel(int(args.target))
            print(f"job {args.target}: {outcome}")
            return 0 if outcome in ("cancelled", "cancelling") else 1

        if action == "retry":
            if args.target == "failed":
                print(f"queued again: {q.retry_failed()} job(s)")
                return 0
            ok = q.retry(int(args.target))
            print(f"job {args.target}: " + ("queued again" if ok else "only a failed or cancelled job can be retried"))
            return 0 if ok else 1

        if action == "remove":
            ok = q.remove(int(args.target))
            print(f"job {args.target}: " + ("removed" if ok else "not found, or not finished (cancel it first)"))
            return 0 if ok else 1

        if action == "clear":
            states = [JobState.DONE]
            if args.failed:
                states.append(JobState.FAILED)
            if args.cancelled:
                states.append(JobState.CANCELLED)
            print(f"removed {q.clear_finished(states)} job(s) from the list")
            return 0

        try:
            try:
                outcome, interrupted = _drive_queue(q, bus, watch=args.watch)
            except qmod.QueueBusy as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
        finally:
            close = getattr(runner, "close", None)
            if close:
                close()
        counts = f"done {outcome['done']}, failed {outcome['failed']}, cancelled {outcome['cancelled']}"
        if interrupted:
            left = len(q.list(qmod.UNFINISHED_STATES))
            print(f"stopped. {counts}. {left} job(s) will continue the next time you run the queue.", file=sys.stderr)
            return 3
        print(f"queue finished. {counts}.", file=sys.stderr)
        return 1 if outcome["failed"] else 0


def _pipeline_services(args, settings, cache, ffmpeg_location, js_runtimes):
    from app.core import pipeline
    from app.core.http import HttpxTransport, RecordingTransport, ReplayTransport
    from app.core.meta import ytm

    common = {"ffmpeg_location": ffmpeg_location, "js_runtimes": js_runtimes}
    if args.replay:
        base = Path(args.replay)
        backend, transport = ytm.ReplayBackend(base / "ytm"), ReplayTransport(base / "http")
        if not len(backend) and not len(transport):
            print(f"error: no recorded responses in {args.replay}", file=sys.stderr)
            return None
        http = HttpClient(transport=transport, intervals={}, retries=0)
        return pipeline.build_services(settings, backend=backend, http=http, offline=True, own_http=True, **common)
    if args.save:
        base = Path(args.save)
        backend = ytm.RecordingBackend(ytm.RealBackend(), base / "ytm")
        http = HttpClient.from_settings(settings, None, transport=RecordingTransport(HttpxTransport(), base / "http"))
        return pipeline.build_services(settings, backend=backend, http=http, offline=True, own_http=True, **common)
    return pipeline.build_services(settings, cache=cache, **common)


def _candidate_line(i: int, row: dict) -> str:
    album = f"  album: {row['album']}" if row.get("album") else ""
    return (f"  {i}. [{row['badge']}] {row['title']}  -  {', '.join(row['artists']) or '?'}  ({_fmt_seconds(row.get('duration'))})"
            f"  score {row['score']:.2f}  {row['video_id']}{album}")


def _print_candidates(rows: list[dict], hint_input: str | None = None) -> None:
    for i, row in enumerate(rows, 1):
        print(_candidate_line(i, row))
    if rows and hint_input is not None:
        print(f'  use one: python run.py get "{hint_input}" --pick {rows[0]["video_id"]}   (a video id from the list)')


def _get_dry_run(args, settings, inputs: list[str], options: dict) -> int:
    from app.core import pipeline
    from app.core.download import ytdlp

    code = 0
    with cache_mod.Cache(paths.cache_path()) as db:
        services = _pipeline_services(args, settings, db, None, None)
        if services is None:
            return 1
        try:
            for text in inputs:
                print(f"input:  {text}")
                try:
                    ident = pipeline.identify(services, text, options)
                except ValueError as exc:
                    print(f"error: {exc}", file=sys.stderr)
                    code = 1
                    continue
                except ytdlp.DownloadError as exc:
                    print(f"error [{exc.kind}]: {exc.message}", file=sys.stderr)
                    _print_candidates(getattr(exc, "extra", {}).get("candidates") or [], text)
                    code = 1
                    continue
                m = ident.meta
                print(f"found:  [{ident.badge}] {m.title}  -  {m.artist_line or '-'}  ({_fmt_seconds(m.duration)})  {m.video_id}")
                print(f"        {ident.reason}")
                if m.album or m.year:
                    trk = "" if m.track_no is None else f", track {m.track_no}/{m.track_total or '?'}"
                    print(f"album:  {m.album or '-'}" + (f" [{m.album_type}]" if m.album_type else "") + (f" ({m.year})" if m.year else "") + trk
                          + "   (as YouTube Music has it; the full run also asks VocaDB, MusicBrainz and iTunes)")
                if m.producers or m.vocalists:
                    print(f"credits: producers {', '.join(m.producers) or '-'}; vocalists {', '.join(m.vocalists) or '-'}")
                fmt = options.get("format") or settings.audio_format
                out = Path(options.get("out") or settings.resolved_output_dir())
                target = ytdlp.target_path(out, options.get("name") or ytdlp.build_stem(m.artists, m.title), fmt, m.video_id)
                state = "exists" if target.exists() else "new"
                print(f"file:   {target}  ({state}" + (f"; --exists {options.get('exists') or 'skip'}" if state == "exists" else "") + ")")
                others = [c for c in ident.candidates if c["video_id"] != m.video_id]
                if others:
                    print("other results:")
                    _print_candidates(others)
                for note in ident.notes:
                    print(f"; {note}", file=sys.stderr)
        finally:
            services.close()
        if args.save:
            print(f"; saved responses to {args.save}", file=sys.stderr)
    return code


def _print_job_result(job) -> None:
    r = job.result or {}
    if job.state.value == "done":
        if r.get("skipped"):
            print(f"[SKIP] already there: {r.get('path')}   ({r.get('title')} - {', '.join(r.get('artists') or []) or '?'})")
            return
        print(f"[ OK ] {r.get('title')}  -  {', '.join(r.get('artists') or []) or '-'}   [{r.get('badge')}]")
        print(f"       {r.get('path')}   ({(r.get('size') or 0) / 1024 / 1024:.1f} MB, {r.get('audio_format')}, {r.get('elapsed', 0):.0f} s)")
        trk = "" if r.get("track_no") is None else f", track {r['track_no']}/{r.get('track_total') or '?'}"
        print(f"       album: {r.get('album') or '-'}" + (f" ({r['year']})" if r.get("year") else "") + trk
              + (f"   album artist: {r['album_artist']}" if r.get("album_artist") else ""))
        c = r.get("cover")
        print("       cover: " + (f"{c['width']}x{c['height']} from {c['source']}" if c else "none")
              + ("   artist picture: yes" if r.get("artist_picture") else ""))
        ly = r.get("lyrics") or {}
        if ly.get("found"):
            used = ", ".join(f"{k} {v}" for k, v in (ly.get("used") or {}).items())
            print(f"       lyrics: {'synced' if ly.get('synced') else 'plain'}, {ly.get('lines')} lines ({ly.get('source')}"
                  + (f"; {used}" if used else "") + f"), {ly.get('embed_format')} / {ly.get('mode')}"
                  + (f"   .txt: {r['txt_path']}" if r.get("txt_path") else ""))
        else:
            print("       lyrics: none")
        sy = r.get("sync") or {}
        if sy.get("used"):
            print(f"       sync: {sy.get('engine')}/{sy.get('model')}, confidence {sy.get('confidence'):.2f}"
                  + (" - NEEDS REVIEW" if sy.get("needs_review") else "") + f", {sy.get('placed')} lines placed, {sy.get('interpolated')} interpolated, {sy.get('elapsed', 0):.0f} s")
        elif sy.get("skipped"):
            print(f"       sync: skipped ({sy['skipped']})")
        for w in r.get("warnings") or []:
            print(f"       ! {w}")
    elif job.state.value == "failed":
        print(f"[FAIL] {_short(job.input, 60)}  [{job.error_kind or '?'}] {job.error}")
    elif job.state.value == "cancelled":
        print(f"[STOP] {_short(job.input, 60)}  cancelled")
    else:
        print(f"[....] {_short(job.input, 60)}  {job.state.value}")


def _ask_pick(job) -> str | None:
    rows = (job.result or {}).get("extra", {}).get("candidates") or []
    if not rows:
        return None
    print(f"\n{job.error}")
    _print_candidates(rows)
    try:
        answer = input("use which one? number, or Enter to skip: ").strip()
    except EOFError:
        return None
    if answer.isdigit() and 1 <= int(answer) <= len(rows):
        return rows[int(answer) - 1]["video_id"]
    return None


def cmd_get(args) -> int:
    from app.core import pipeline
    from app.core.download import queue as qmod

    settings = settings_mod.load()
    if args.pick and len(args.inputs) != 1:
        print("error: --pick works with one input only", file=sys.stderr)
        return 2
    if args.name and len(args.inputs) != 1:
        print("error: --name works with one input only", file=sys.stderr)
        return 2
    inputs, bad = [], 0
    for text in args.inputs:
        try:
            pipeline.check_input(text)
        except ValueError as exc:
            print(f"skipped: {exc}", file=sys.stderr)
            bad += 1
            continue
        inputs.append(text)
    if not inputs:
        return 2
    options = {k: v for k, v in (("format", args.format), ("out", str(Path(args.out)) if args.out else None), ("name", args.name),
                                 ("exists", args.exists), ("pick", args.pick)) if v}
    options.setdefault("out", str(settings.resolved_output_dir()))
    options.setdefault("format", settings.audio_format)
    for flag, key in ((args.yes, "accept_weak"), (args.no_lyrics, "no_lyrics"), (args.no_sync, "no_sync"), (args.artist_picture, "artist_picture")):
        if flag:
            options[key] = True
    if args.dry_run:
        return _get_dry_run(args, settings, inputs, options) or (1 if bad else 0)

    ffmpeg_location, js_runtimes = _download_tools(settings, args.ffmpeg)
    jobs = 1 if (args.save or args.replay) else (args.jobs or settings.max_concurrent_downloads)
    interactive = sys.stdin.isatty() and not args.yes
    with cache_mod.Cache(paths.cache_path()) as db:
        services = _pipeline_services(args, settings, db, ffmpeg_location, js_runtimes)
        if services is None:
            return 1
        runner = pipeline.make_pipeline_runner(settings, services=services)
        bus = EventBus()
        q = qmod.JobQueue(db, runner, bus=bus, max_concurrent=jobs, max_attempts=args.attempts or settings.queue_max_attempts,
                          retry_base=args.retry_delay or settings.queue_retry_delay, lock_path=paths.data_dir() / "queue.lock")
        ids: list[int] = []
        try:
            for text in inputs:
                job, created = q.add(text, options)
                ids.append(job.id)
                if not created:
                    print(f"already in the queue: {_job_line(job, q)}", file=sys.stderr)
            interrupted = False
            while True:
                try:
                    outcome, interrupted = _drive_queue(q, bus)
                except qmod.QueueBusy:
                    print(f"another Utabako is running the queue: job(s) {', '.join(map(str, ids))} added, it will process them "
                          f"(see: python run.py queue list)", file=sys.stderr)
                    return 0 if not bad else 1
                again = False
                for i, jid in enumerate(ids):
                    job = q.get(jid)
                    if job is None:
                        continue
                    _print_job_result(job)
                    extra = (job.result or {}).get("extra") or {}
                    if job.state.value != "failed" or not extra.get("candidates") or interrupted:
                        continue
                    if interactive:
                        pick = _ask_pick(job)
                        if pick:
                            q.remove(jid)
                            ids[i] = q.add(job.input, {**job.options, "pick": pick})[0].id
                            again = True
                    else:
                        _print_candidates(extra["candidates"], job.input)
                if not again or interrupted:
                    break
            jobs_done = [q.get(j) for j in ids]
            if args.json:
                Path(args.json).write_text(json.dumps(
                    [{"id": j.id, "input": j.input, "state": j.state.value, "error": j.error, "error_kind": j.error_kind, "result": j.result}
                     for j in jobs_done if j], ensure_ascii=False, indent=1), encoding="utf-8")
            if args.save:
                print(f"; saved responses to {args.save}", file=sys.stderr)
            if interrupted:
                return 3
            failed = any(j is not None and j.state.value in ("failed", "cancelled") for j in jobs_done)
            return 1 if (failed or bad) else 0
        finally:
            runner.close()


_TIME_TAG = re.compile(r"^\s*[\[(]?\d{1,3}:\d{2}(?:[.:]\d{1,3})?[\])]?\s*")
_LRC_HEADER = re.compile(r"^\s*\[[A-Za-z#]+:[^\]]*\]\s*$")


def _lyric_lines(text: str) -> list[str]:
    lines = [_TIME_TAG.sub("", ln.rstrip("\r")) for ln in text.lstrip("\ufeff").split("\n") if not _LRC_HEADER.match(ln)]
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def cmd_sync(args) -> int:
    import signal
    import threading

    from app.core.download.ytdlp import DownloadCancelled, DownloadError
    from app.core.sync import client, selftest
    from app.core.sync.protocol import AlignRequest

    if args.action == "selftest":
        checks = selftest.run_selftest()
        for c in checks:
            print(f"{TAGS['OK'] if c.ok else TAGS['FAIL']} {c.name:<36} {c.detail}  ({c.seconds:.1f} s)")
        bad = [c for c in checks if not c.ok]
        print(f"{len(checks) - len(bad)} of {len(checks)} checks passed" + ("" if not bad else ": the sync worker will not work on this computer"))
        if args.json:
            Path(args.json).write_text(json.dumps([c.__dict__ for c in checks], ensure_ascii=False, indent=1), encoding="utf-8")
        return 1 if bad else 0

    settings = settings_mod.load()
    ffmpeg_location, _ = _download_tools(settings, getattr(args, "ffmpeg", None))
    if args.action == "models":
        return _sync_models(args, settings, ffmpeg_location)
    if args.action == "file":
        return _sync_file(args, settings, ffmpeg_location)
    if args.action == "probe":
        try:
            with client.SyncWorker(ffmpeg_location=ffmpeg_location) as worker:
                info = worker.probe(args.engine)
        except DownloadError as exc:
            print(f"error [{exc.kind}]: {exc.message}", file=sys.stderr)
            return 1
        print(f"engine: {info.get('engine', args.engine)}   available: {'yes' if info.get('available') else 'NO'}")
        if info.get("reason"):
            print(f"  {info['reason']}")
        for key in ("stable_ts", "torch", "whisper", "cuda", "gpu"):
            if info.get(key) is not None:
                print(f"  {key.replace('_', '-'):<10} {info[key]}")
        print(f"  models folder   {paths.models_dir()}")
        print(f"  ffmpeg          {ffmpeg_location or 'found on PATH (or not found: see python run.py tools status)'}")
        print(f"  model (setting) {settings.whisper_model}")
        if args.json:
            Path(args.json).write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
        return 0 if info.get("available") else 1

    try:
        text = Path(args.lyrics).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"error: cannot read {args.lyrics}: {exc}", file=sys.stderr)
        return 1
    lines = _lyric_lines(text)
    options = {}
    for item in args.option or []:
        key, sep, value = item.partition("=")
        if not sep:
            print(f"error: --option wants KEY=VALUE, got {item!r}", file=sys.stderr)
            return 2
        try:
            options[key] = json.loads(value)
        except ValueError:
            options[key] = value
    audio = args.audio or ("selftest.mp3" if args.engine == "selftest" else "")
    if not audio:
        print("error: give the audio file (only the selftest engine needs none)", file=sys.stderr)
        return 2
    options.setdefault("model_dir", str(paths.models_dir()))
    if args.device:
        options.setdefault("device", args.device)
    if args.no_fallback:
        options.setdefault("no_fallback", True)
    from app.core.sync import models as sync_models

    request = AlignRequest(audio, lines, language=args.language, model=sync_models.resolve_model(args.model or settings.whisper_model), options=options)
    cancel = threading.Event()
    shown = {"key": None}

    def progress(stage, percent, message) -> None:
        key = (stage, None if percent is None else int(percent // 10))
        if key != shown["key"]:
            shown["key"] = key
            print(f"  {stage}" + (f"  {percent:.0f}%" if percent is not None else "") + (f"  {message}" if message else ""), file=sys.stderr, flush=True)

    previous = None
    try:
        def on_sigint(signum, frame):
            if cancel.is_set():
                raise KeyboardInterrupt
            print("\ncancelling (press Ctrl+C again to force)...", file=sys.stderr)
            cancel.set()
        previous = signal.signal(signal.SIGINT, on_sigint)
    except ValueError:
        previous = None
    try:
        result = client.run_alignment(request, engine=args.engine, on_progress=progress, cancel=cancel, timeout=args.timeout,
                                      ffmpeg_location=ffmpeg_location)
    except DownloadCancelled:
        print("cancelled", file=sys.stderr)
        return 3
    except DownloadError as exc:
        print(f"error [{exc.kind}]: {exc.message}", file=sys.stderr)
        if exc.detail:
            print("; " + exc.detail.strip().splitlines()[-1], file=sys.stderr)
        return 1
    finally:
        if previous is not None:
            signal.signal(signal.SIGINT, previous)
    for placed in result.lines:
        label = "  --:--.--" if placed.start is None else f"  {int(placed.start // 60):02d}:{placed.start % 60:05.2f}"
        print(f"{label}  {lines[placed.index]}" if lines[placed.index].strip() else "")
    print(f"; {result.placed} of {len([x for x in lines if x.strip()])} lines placed, engine {result.engine}/{result.model}, "
          f"{result.elapsed:.1f} s" + (f", worker peak {result.peak_rss_mb:.0f} MB" if result.peak_rss_mb else "")
          + (f", confidence {result.confidence:.2f}" if result.confidence is not None else ""), file=sys.stderr)
    for note in result.notes:
        print(f"; {note}", file=sys.stderr)
    if args.json:
        Path(args.json).write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


class _SigintCancel:

    def __init__(self, message: str = "cancelling (press Ctrl+C again to force)...") -> None:
        import threading

        self.event, self._message, self._previous = threading.Event(), message, None

    def __enter__(self):
        import signal

        def handler(signum, frame):
            if self.event.is_set():
                raise KeyboardInterrupt
            print(f"\n{self._message}", file=sys.stderr)
            self.event.set()

        try:
            self._previous = signal.signal(signal.SIGINT, handler)
        except ValueError:
            self._previous = None
        return self.event

    def __exit__(self, *exc):
        import signal

        if self._previous is not None:
            signal.signal(signal.SIGINT, self._previous)
        return False


def _sync_models(args, settings, ffmpeg_location) -> int:
    from app.core.download.ytdlp import DownloadCancelled, DownloadError
    from app.core.sync import client, models

    folder = paths.models_dir()
    if args.models_action in ("list", "recommend"):
        ram = models.total_ram_gb()
        chosen = models.resolve_model(settings.whisper_model, ram)
        have = {m.name: m for m in models.installed(folder)}
        print(f"models folder: {folder}")
        print(f"memory: {ram if ram is not None else '?'} GB   setting whisper_model = {settings.whisper_model}   -> in use: {chosen}")
        print(f"{'':2}{'model':<8}{'size':>9}{'needs RAM':>11}  {'on disk':<9} note")
        for spec in models.SPECS.values():
            mark = "*" if spec.name == chosen else " "
            disk = f"{have[spec.name].size / 1048576:.0f} MB" if spec.name in have else "-"
            print(f"{mark} {spec.name:<8}{spec.size_mb:>6} MB{spec.ram_gb:>8} GB  {disk:<9} {spec.note}")
        return 0
    try:
        name = models.canonical(args.name)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.models_action == "delete":
        freed = models.delete(folder, name)
        print(f"deleted {name}: {freed / 1048576:.0f} MB freed" if freed else f"{name} is not on disk")
        return 0
    shown = {"key": None}

    def progress(stage, percent, message) -> None:
        key = (stage, None if percent is None else int(percent // 5))
        if key != shown["key"]:
            shown["key"] = key
            print(f"  {stage}" + (f"  {percent:.0f}%" if percent is not None else "") + (f"  {message}" if message else ""), file=sys.stderr, flush=True)

    with _SigintCancel() as cancel:
        try:
            with client.SyncWorker(ffmpeg_location=ffmpeg_location) as worker:
                info = worker.download_model(name, str(folder), engine=args.engine, on_progress=progress, cancel=cancel)
        except DownloadCancelled:
            print("cancelled (the half-finished file was removed)", file=sys.stderr)
            return 3
        except DownloadError as exc:
            print(f"error [{exc.kind}]: {exc.message}", file=sys.stderr)
            return 1
    print(f"{'already on disk' if info.get('already') else 'downloaded'}: {info['path']}  ({info['size'] / 1048576:.0f} MB)")
    return 0


def _sync_file(args, settings, ffmpeg_location) -> int:
    from app.core import pipeline
    from app.core.download.ytdlp import DownloadCancelled, DownloadError
    from app.core.models import LyricLine, LyricsDoc
    from app.core.sync import apply, client, models, scoring
    from app.core.sync.protocol import AlignRequest
    from app.core.tagger import txt
    from app.core.tagger.files import handler_for

    song = Path(args.song)
    if not song.is_file():
        print(f"error: {song} does not exist", file=sys.stderr)
        return 1
    handler = handler_for(str(song))
    tags = handler.read(str(song))
    if args.lyrics:
        try:
            raw = Path(args.lyrics).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"error: cannot read {args.lyrics}: {exc}", file=sys.stderr)
            return 1
    elif tags.lyrics_state == "plain" and tags.lyrics:
        raw = tags.lyrics
    else:
        print("error: give the lyrics with --lyrics FILE (the file has "
              + ("none" if tags.lyrics_state == "none" else "lyrics with timestamps or romaji lines mixed in") + " in its tags)", file=sys.stderr)
        return 2
    texts = _lyric_lines(raw)
    doc = LyricsDoc([LyricLine(None, t) for t in texts], synced=False, source="file", language=args.language)
    model = models.resolve_model(args.model or settings.whisper_model)
    options = {"model_dir": str(paths.models_dir())}
    if args.device:
        options["device"] = args.device
    request = AlignRequest(str(song), texts, language=args.language, model=model, options=options)
    shown = {"key": None}

    def progress(stage, percent, message) -> None:
        key = (stage, None if percent is None else int(percent // 10))
        if key != shown["key"]:
            shown["key"] = key
            print(f"  {stage}" + (f"  {percent:.0f}%" if percent is not None else "") + (f"  {message}" if message else ""), file=sys.stderr, flush=True)

    with _SigintCancel() as cancel:
        try:
            result = client.run_alignment(request, engine=args.engine, on_progress=progress, cancel=cancel,
                                          timeout=args.timeout or pipeline.sync_timeout(tags.duration), ffmpeg_location=ffmpeg_location)
        except DownloadCancelled:
            print("cancelled: nothing was changed", file=sys.stderr)
            return 3
        except DownloadError as exc:
            print(f"error [{exc.kind}]: {exc.message}", file=sys.stderr)
            return 1
    score = scoring.score_alignment(texts, result)
    synced, stats = apply.apply_alignment(doc, result, confidence=score.confidence, label="autosync")
    print(f"confidence {score.confidence:.2f}" + (" - NEEDS REVIEW" if score.needs_review else "")
          + f"; {stats.placed} lines placed, {stats.interpolated} interpolated; engine {result.engine}/{result.model}, {result.elapsed:.0f} s", file=sys.stderr)
    for reason in score.reasons:
        print(f"; {reason}", file=sys.stderr)
    for note in result.notes:
        print(f"; {note}", file=sys.stderr)
    for line in synced.lines:
        print(f"  {int(line.t // 60):02d}:{line.t % 60:05.2f}  {line.text}" if line.text.strip() else "")
    if args.dry_run:
        print("dry run: nothing was written", file=sys.stderr)
        return 0
    if score.confidence < settings.sync_min_confidence and not args.force:
        print(f"not written: confidence {score.confidence:.2f} is under sync_min_confidence {settings.sync_min_confidence:.2f} (--force writes it anyway)", file=sys.stderr)
        return 1
    notes: list[str] = []
    bundle = pipeline.lyrics_bundle(synced, handler, settings, args.mode or ("jp" if not synced.has_romaji else settings.lyrics_mode), settings.embed_format, notes)
    if bundle is None:
        print(f"error: {notes[-1]}", file=sys.stderr)
        return 1
    handler.write(str(song), bundle)
    written = None
    if not args.no_txt:
        written, _ = txt.write_txt(Path(args.out) if args.out else song.parent, synced, args.mode or "jp", title=tags.title or song.stem,
                                   artist=tags.artist, album=tags.album)
    print(f"tags rewritten: {song}" + (f"\n.txt: {written}" if written else ""))
    return 0


def _tool_line(label: str, info) -> str:
    if not info.found:
        return f"[WARN] {label}: not found. {info.note}"
    where = f"{info.path} ({info.source})"
    line = f"[ OK ] {label}: {info.version or 'version unknown'}  {where}"
    return line + (f"\n       {info.note}" if info.note else "")


def cmd_gui(args) -> int:
    from app.gui import app as gui_app

    return gui_app.run_gui(smoke=args.smoke, page=args.page, start_queue=not args.no_queue)


def cmd_theme(args) -> int:
    from app.gui.theme import appearance, engine, lint, tokens

    if args.action == "palette":
        from app.gui.theme import albumcolor

        if not args.image:
            print("palette needs a picture: theme palette --image FILE", file=sys.stderr)
            return 2
        try:
            raw, accents = albumcolor.dominant_colors(args.image, 6), albumcolor.accent_candidates(args.image, 6)
        except (OSError, ValueError) as exc:
            print(f"[FAIL] cannot read {args.image}: {exc}", file=sys.stderr)
            return 1
        print("colours in the picture (most present first): " + (", ".join(raw) or "none (only greys, black or white)"))
        print("as accent colours:                           " + (", ".join(accents) or "none"))
        return 0

    glows = None
    if getattr(args, "preset", None):
        chosen = appearance.preset(args.preset)
        args.mode, args.accent, glows = chosen.mode, chosen.accent, chosen.glows
    if getattr(args, "glows", None):
        try:
            glows = tuple(settings_mod.normalize_hex(g) for g in args.glows)
        except settings_mod.SettingsError as exc:
            print(f"--glows: {exc}", file=sys.stderr)
            return 2
        if len(glows) != 3:
            print("--glows needs exactly three colours", file=sys.stderr)
            return 2

    if args.action == "background":
        from app.gui.theme import background as bg

        try:
            w, h = (int(x) for x in args.size.lower().split("x"))
        except ValueError:
            print("--size must look like 1200x760", file=sys.stderr)
            return 2
        spec = bg.BackgroundSpec(args.mode, args.image or "", args.blur, args.dim, tuple(glows or ())).normalized()
        size = bg.bucket(w, h)
        try:
            img = bg.render_image(spec.image, spec.mode, size, spec.blur, spec.dim) if spec.image else bg.render_gradient(spec.mode, size, spec.glows)
        except (OSError, ValueError) as exc:
            print(f"[FAIL] cannot use {spec.image}: {exc}", file=sys.stderr)
            return 1
        out = Path(args.out or "background_preview.png")
        img.save(out)
        print(f"background ({spec.mode}, {'picture' if spec.image else 'gradient'}) {size[0]}x{size[1]} written to {out}")
        return 0

    if args.action == "render":
        body, heading = appearance.font_stacks(args.font)
        spec = tokens.ThemeSpec(mode=args.mode, accent=args.accent, panel_opacity=args.opacity, radius=args.radius, density=args.density,
                                font_px=args.font_size, font_body=body, font_heading=heading)
        theme = tokens.build_theme(spec, installed_fonts=args.fonts)
        sheet = engine.stylesheet(theme)
        problems = lint.lint(sheet)
        if args.out:
            Path(args.out).write_text(sheet, encoding="utf-8")
            print(f"style sheet for {theme.mode} / {theme.spec.accent} written to {args.out} ({len(sheet)} characters)")
        else:
            print(sheet)
        for p in problems:
            print(f"[FAIL] {p}", file=sys.stderr)
        return 1 if problems else 0

    template = engine.load_template()
    asked, given = engine.placeholders(template), set(tokens.build_theme().variables)
    failures = 0
    print(f"template: {len(asked)} placeholders; values nobody asks for: {sorted(given - asked) or 'none'}; unknown placeholders: {sorted(asked - given) or 'none'}")
    failures += bool(asked - given) + bool(given - asked)
    for mode in tokens.MODES:
        for name, accent in tokens.ACCENTS.items():
            theme = tokens.build_theme(tokens.ThemeSpec(mode=mode, accent=accent))
            rows = tokens.contrast_table(theme)
            bad = [(what, ratio, need) for what, ratio, need in rows if ratio < need]
            low = min(rows, key=lambda r: r[1] / r[2])
            mark = "FAIL" if bad else " OK "
            print(f"[{mark}] {mode:5} {name:7} accent {theme.colors['accent'].hex} (text on it {theme.colors['accent_text'].hex})   "
                  f"tightest: {low[0]} {low[1]:.1f}:1 (needs {low[2]:g})")
            for what, ratio, need in bad:
                print(f"         {what}: {ratio:.2f}:1, needs {need:g}")
            failures += bool(bad)
        for density in tokens.DENSITIES:
            problems = lint.lint(engine.stylesheet(tokens.build_theme(tokens.ThemeSpec(mode=mode, density=density))))
            print(f"[{'FAIL' if problems else ' OK '}] {mode:5} {density} style sheet: {'passes the checks' if not problems else str(len(problems)) + ' problem(s)'}")
            for p in problems:
                print(f"         {p}")
            failures += bool(problems)
    for p in appearance.PRESETS:
        theme = tokens.build_theme(tokens.ThemeSpec(mode=p.mode, accent=p.accent))
        rows = tokens.contrast_table(theme)
        bad = [(what, ratio, need) for what, ratio, need in rows if ratio < need]
        problems = lint.lint(engine.stylesheet(theme))
        print(f"[{'FAIL' if bad or problems else ' OK '}] preset {p.label:8} {p.mode:5} accent {theme.colors['accent'].hex}   "
              f"{'contrast and style sheet pass' if not (bad or problems) else str(len(bad) + len(problems)) + ' problem(s)'}")
        for what, ratio, need in bad:
            print(f"         {what}: {ratio:.2f}:1, needs {need:g}")
        for problem in problems:
            print(f"         {problem}")
        failures += bool(bad or problems)
    for key, (label, body, heading_stack) in tokens.FONT_CHOICES.items():
        spec = tokens.ThemeSpec(font_body=body, font_heading=heading_stack)
        problems = lint.lint(engine.stylesheet(tokens.build_theme(spec, installed_fonts=list(body) + list(heading_stack))))
        print(f"[{'FAIL' if problems else ' OK '}] font   {label:14} style sheet: {'passes the checks' if not problems else str(len(problems)) + ' problem(s)'}")
        for problem in problems:
            print(f"         {problem}")
        failures += bool(problems)
    print("theme check: all good" if not failures else f"theme check: {failures} thing(s) to fix")
    return 1 if failures else 0


def cmd_tools(args) -> int:
    import importlib.util

    from app.core.download import tools, ytdlp

    settings = settings_mod.load()
    ffmpeg = tools.find_ffmpeg(settings.ffmpeg_path)
    js = tools.find_js_runtime()
    if args.action == "status":
        have_ejs = importlib.util.find_spec("yt_dlp_ejs") is not None
        version = ytdlp.ytdlp_version()
        print(_tool_line("ffmpeg", ffmpeg))
        print(_tool_line("JavaScript runtime", js))
        print(f"[{' OK ' if version else 'WARN'}] yt-dlp: {version or 'not installed (pip install \"yt-dlp[default]\")'}"
              + ("" if have_ejs or not version else '   (yt-dlp-ejs missing: pip install -U "yt-dlp[default]")'))
        if args.json:
            Path(args.json).write_text(json.dumps({"ffmpeg": ffmpeg.to_dict(), "js_runtime": js.to_dict(), "yt_dlp": version, "yt_dlp_ejs": have_ejs},
                                                  ensure_ascii=False, indent=1), encoding="utf-8")
        return 0 if ffmpeg.found and version else 1
    if args.action == "probe":
        print(f"probe: downloading {tools.PROBE_VIDEO_ID} (19 s) through a fresh process ...", file=sys.stderr)
        res = tools.probe_ytdlp(ffmpeg=ffmpeg.location)
        print(f"probe ok: {res.size / 1024:.0f} KB in {res.seconds:.1f} s" if res.ok else f"probe failed [{res.kind or '?'}]: {res.message}")
        if args.json:
            Path(args.json).write_text(json.dumps(res.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
        return 0 if res.ok else 1
    print("checking yt-dlp ...", file=sys.stderr)
    rep = tools.update_ytdlp(check_only=args.check, force=args.force, run_probe=not args.no_probe)
    print(f"installed: {rep.before or '-'}   newest: {rep.latest or 'unknown'}")
    texts = {"none": "yt-dlp is up to date", "available": "an update is available (run without --check to install it)",
             "updated": f"updated to {rep.after}", "rolled_back": f"the new version failed its probe; back on {rep.after}",
             "failed": "the update failed"}
    print("could not check for a newer yt-dlp (offline?)" if rep.action == "none" and rep.latest is None else texts[rep.action])
    if rep.probe is not None and rep.probe.ok:
        print(f"probe ok: {rep.probe.size / 1024:.0f} KB in {rep.probe.seconds:.1f} s")
    for note in rep.notes:
        print(f"; {note}", file=sys.stderr)
    if args.json:
        Path(args.json).write_text(json.dumps(rep.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
    return {"rolled_back": 2, "failed": 1}.get(rep.action, 0)


def cmd_search(args) -> int:
    from app.core.meta import search as sr, ytm

    from app.core.meta import links

    pasted = links.parse_link(args.text or "")
    if pasted.is_link:
        print(f"error: that is a link ({_describe_link(pasted)}), not a song name. "
              "Use: python run.py ytm info LINK (resolving a video link to its Topic track is step 5.4)", file=sys.stderr)
        return 1
    try:
        query = sr.build_query(args.text or "", title=args.title, artists=args.artist or [], aliases=args.alias or [],
                               duration=args.duration)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    backend = _ytm_backend(args)
    if backend is None:
        return 1
    try:
        found = sr.find_track(backend, query, limit=args.limit, max_queries=args.max_queries, use_videos=not args.topic_only)
    except ytm.YtmError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.pick:
        try:
            found.pick(args.pick)
        except KeyError as exc:
            print(f"error: {exc.args[0]}", file=sys.stderr)
            return 1
    print(f"query: titles={query.titles} artists={query.artists or '-'} duration={_fmt_seconds(query.duration)}")
    print(f"sent:  Topic: {' | '.join(found.topic.queries_used) or '-'}")
    if found.video:
        print(f"       video: {' | '.join(found.video.queries_used)}")
    elif not args.topic_only:
        print("       video: not searched (a confident Topic track was found)")
    hits = found.hits
    for i, h in enumerate(hits, 1):
        if not (args.all or h.accepted):
            continue
        m, meta = h.match, h.meta
        art = "-" if m.artist is None else f"{m.artist:.2f}"
        delta = "" if h.duration_diff is None else f"  d={h.duration_diff:.0f}s"
        status = "" if h.accepted else "  SKIP"
        mark = "*" if h is found.chosen else " "
        print(f"{mark}{i}. {h.score:.2f} [{h.badge}]{status} {meta.video_id}  {meta.title}  -  {meta.artist_line or '-'}"
              f"  ({_fmt_seconds(meta.duration)})  title={m.title:.2f} artist={art}{delta}"
              f"{'  ' + m.reason if m.reason else ''}")
        if meta.album:
            print(f"      album: {meta.album}")
    for note in [*found.notes, *found.topic.notes, *(found.video.notes if found.video else [])]:
        print(f"; {note}", file=sys.stderr)
    best = found.chosen
    if best is None:
        hidden = len(hits) - len([h for h in hits if h.accepted])
        print("no result passed the threshold" + (f" ({hidden} rejected; --all shows them)" if hidden and not args.all else ""))
    else:
        if found.overridden:
            how = "your pick"
        elif best.confident:
            how = "confident"
        else:
            how = "weak: ask the user"
        print(f"best: {best.meta.video_id}  [{best.badge}]  {best.meta.title}  score {best.score:.2f} ({how})")
    if args.json:
        Path(args.json).write_text(json.dumps({
            "query": {"titles": query.titles, "artists": query.artists, "duration": query.duration,
                      "sent_topic": found.topic.queries_used, "sent_video": found.video.queries_used if found.video else []},
            "chosen": None if best is None else best.meta.video_id, "overridden": found.overridden,
            "needs_confirmation": found.needs_confirmation, "hits": [h.to_dict() for h in hits]},
            ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if best else 2


def cmd_enrich(args) -> int:
    from app.core.http import HttpxTransport, RecordingTransport, ReplayTransport
    from app.core.meta import enrich as en
    from app.core.models import TrackMeta

    if args.meta:
        try:
            meta = TrackMeta.from_dict(json.loads(Path(args.meta).read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            print(f"error: cannot read {args.meta}: {exc}", file=sys.stderr)
            return 1
    else:
        meta = TrackMeta(title=args.title or "", artists=[args.artist] if args.artist else [], album=args.album, year=args.year,
                         duration=args.duration)
    if not meta.title:
        print("error: give --meta FILE or --title", file=sys.stderr)
        return 2
    settings = settings_mod.load()
    sources = tuple(x for x in ("vocadb", "musicbrainz", "itunes") if x not in (args.skip or []))
    with cache_mod.Cache(paths.cache_path()) as cache:
        if args.replay:
            transport = ReplayTransport(args.replay)
            if not len(transport):
                print(f"error: no recorded responses in {args.replay}", file=sys.stderr)
                return 1
            client = HttpClient(transport=transport, intervals={}, retries=0)
        elif args.save:
            client = HttpClient.from_settings(settings, None, transport=RecordingTransport(HttpxTransport(), args.save))
        else:
            client = HttpClient.from_settings(settings, cache)
        ttl = None if args.no_cache or args.save or args.replay or settings.http_cache_hours == 0 else settings.http_cache_hours * 3600
        with client:
            rep = en.enrich(meta, client, sources=sources, single_album_suffix=settings.single_album_suffix, ttl=ttl)
    print(f"title:      {meta.title}  -  {', '.join(meta.artists) or '-'}")
    print(f"album:      {meta.album or '-'}" + (f"  [{meta.album_type}]" if meta.album_type else ""))
    print(f"            {rep.choice.reason}")
    print(f"track/year: {'-' if meta.track_no is None else f'{meta.track_no}/{meta.track_total or chr(63)}'} / {meta.year or '-'}")
    print(f"album artist: {meta.album_artist or '-'}")
    print(f"vocadb id:  {meta.vocadb_id or '-'}   musicbrainz: {meta.mbid or '-'}")
    print(f"producers:  {', '.join(meta.producers) or '-'}   vocalists: {', '.join(meta.vocalists) or '-'}")
    print(f"sources:    {', '.join(rep.sources_used) or 'none answered'}")
    if args.all:
        print("candidates:")
        for c in rep.candidates:
            print(f"  [{c.source:<11}] {c.kind:<11} {c.year or '----'}  track {c.track_no or '?'}/{c.track_total or '?'}  {c.name}")
    for note in rep.notes:
        print(f"; {note}", file=sys.stderr)
    if args.json:
        Path(args.json).write_text(json.dumps(meta.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


def cmd_art(args) -> int:
    from app.core.http import HttpxTransport, RecordingTransport, ReplayTransport
    from app.core.meta import art, enrich as en
    from app.core.models import TrackMeta

    try:
        meta = TrackMeta.from_dict(json.loads(Path(args.meta).read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        print(f"error: cannot read {args.meta}: {exc}", file=sys.stderr)
        return 1
    if not meta.title:
        print(f"error: {args.meta} has no title", file=sys.stderr)
        return 2
    settings = settings_mod.load()
    offline = bool(args.save or args.replay)
    with cache_mod.Cache(paths.cache_path()) as cache:
        if args.replay:
            transport = ReplayTransport(args.replay)
            if not len(transport):
                print(f"error: no recorded responses in {args.replay}", file=sys.stderr)
                return 1
            client = HttpClient(transport=transport, intervals={}, retries=0)
        elif args.save:
            client = HttpClient.from_settings(settings, None, transport=RecordingTransport(HttpxTransport(), args.save))
        else:
            client = HttpClient.from_settings(settings, cache)
        ttl = None if args.no_cache or offline or settings.http_cache_hours == 0 else settings.http_cache_hours * 3600
        store = None if (args.no_cache or offline) else art.ArtStore(paths.art_dir())
        with client:
            rep = None if args.no_enrich else en.enrich(meta, client, single_album_suffix=settings.single_album_suffix, ttl=ttl)
            want_artist = args.artist or settings.embed_artist_picture
            if args.list:
                cands = art.cover_candidates(meta, rep.candidates if rep else None, rep.choice if rep else None)
                if want_artist:
                    cands += art.artist_candidates(meta, rep.artist_pictures if rep else None)
                res = art.ArtResult(candidates=cands)
            else:
                res = art.fetch_art(meta, client, rep, store, want_artist=want_artist, cover_px=settings.cover_max_px,
                                    artist_px=settings.artist_picture_max_px, quality=settings.cover_jpeg_quality,
                                    square_crop=settings.cover_square_crop)
    print(f"title:   {meta.title}  -  {', '.join(meta.artists) or '-'}")
    print(f"album:   {meta.album or '-'}" + (f"   ({rep.choice.reason})" if rep and rep.choice else ""))
    for kind in ("cover", "artist"):
        rows = [c for c in res.candidates if c.kind == kind]
        if rows:
            print(f"{kind} candidates:")
            for i, c in enumerate(rows, 1):
                print(f"  {i}. [{art.SOURCE_LABELS.get(c.source, c.source)}] {c.label or '-'}  {c.url}")
    out = Path(args.out)
    for kind, image in (("cover", res.cover), ("artist", res.artist)):
        if image is None:
            continue
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"{kind}.jpg"
        path.write_bytes(image.data)
        print(f"{kind}:  {image.width}x{image.height}, {len(image.data) / 1024:.0f} KB, from {art.SOURCE_LABELS.get(image.source, image.source)}"
              f" (downloaded {image.original[0]}x{image.original[1]}) -> {path}")
    if not args.list and res.cover is None:
        print("cover:   none found")
    for note in res.notes:
        print(f"; {note}", file=sys.stderr)
    if args.save:
        print(f"; saved responses to {args.save}", file=sys.stderr)
    if args.json:
        Path(args.json).write_text(json.dumps(meta.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if (args.list or res.cover) else 1


def cmd_tuneo_pack(args) -> int:
    from app.core.models import LyricsDoc
    from app.core.tagger import testpack
    from app.core.tagger.common import TagError

    try:
        with open(args.doc, encoding="utf-8") as fh:
            doc = LyricsDoc.from_dict(json.load(fh))
    except (OSError, ValueError) as exc:
        print(f"error: cannot read {args.doc}: {exc}", file=sys.stderr)
        return 1
    import shutil

    if not shutil.which("ffmpeg"):
        print("error: ffmpeg was not found (python run.py doctor shows how it is detected)", file=sys.stderr)
        return 1
    try:
        made = testpack.build_pack(args.out, doc, mode=args.mode, source=args.source, seconds=args.seconds, cover=args.cover,
                                   artist_picture=args.artist_picture)
    except TagError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for f in made:
        print(f"{'[ OK ]' if f.ok else '[FAIL]'} {f.path.name}  {f.variant.purpose}" + (f"  -> {f.problem}" if f.problem else ""))
    print(f"\nPack in {args.out}: copy the audio files to the iPhone and fill in CHECKLIST.md")
    return 0 if all(f.ok for f in made) else 1


def _add_provider_args(parser, default_mode: str) -> None:
    parser.add_argument("action", choices=["search", "show"])
    parser.add_argument("--title", required=True)
    parser.add_argument("--artist", action="append", help="repeat for several (producer first)")
    parser.add_argument("--alias", action="append", help="another title spelling (Japanese, romaji); repeatable")
    parser.add_argument("--duration", type=float, help="song length in seconds (LRCLIB's exact lookup needs it)")
    parser.add_argument("--mode", default=default_mode, choices=["jp", "romaji", "jp_romaji", "en", "both"])
    parser.add_argument("--plain", action="store_true", help="show: no timestamps")
    parser.add_argument("--pick", type=int, default=1, help="which accepted result to show (default 1)")
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--save", metavar="FOLDER", help="record the raw responses here (for test fixtures)")
    parser.add_argument("--replay", metavar="FOLDER", help="use responses recorded with --save, no internet")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="run.py", description=f"{APP_NAME} {__version__}")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="check Python, ffmpeg and libraries").set_defaults(fn=cmd_doctor)
    sub.add_parser("info", help="show where files are stored").set_defaults(fn=cmd_info)
    s = sub.add_parser("settings", help="show or change settings")
    s.add_argument("action", choices=["show", "set", "reset", "path"])
    s.add_argument("key", nargs="?")
    s.add_argument("value", nargs="?")
    s.set_defaults(fn=cmd_settings)
    c = sub.add_parser("cache", help="cache statistics or clear")
    c.add_argument("action", choices=["stats", "clear"])
    c.set_defaults(fn=cmd_cache)
    h = sub.add_parser("http", help="fetch a URL through the shared HTTP client (network check)")
    h.add_argument("action", choices=["get"])
    h.add_argument("url")
    h.add_argument("--no-cache", action="store_true", help="skip the cache for this request")
    h.set_defaults(fn=cmd_http)
    m = sub.add_parser("match", help="rank candidates from a JSON file against a query (offline demo)")
    m.add_argument("file")
    m.add_argument("--artist")
    m.add_argument("--title")
    m.add_argument("--duration", type=float)
    m.set_defaults(fn=cmd_match)
    l = sub.add_parser("lrc", help="parse an .lrc or .json lyrics file and print it in a lyrics mode")
    l.add_argument("file")
    l.add_argument("--mode", default="jp_romaji", choices=["jp", "romaji", "jp_romaji", "en", "both"])
    l.add_argument("--plain", action="store_true", help="no timestamps")
    l.set_defaults(fn=cmd_lrc)
    w = sub.add_parser("wiki", help="search the Vocaloid Lyrics Wiki, or show a page's lyrics")
    _add_provider_args(w, "both")
    w.set_defaults(fn=cmd_wiki)
    r = sub.add_parser("lrclib", help="search LRCLIB, or show a result's lyrics")
    _add_provider_args(r, "jp")
    r.set_defaults(fn=cmd_lrclib)
    ro = sub.add_parser("romaji", help="romaji (pykakasi) for a text, or for the Japanese lines of a lyrics file")
    ro.add_argument("text", nargs="?")
    ro.add_argument("--file", help=".lrc or .json lyrics file")
    ro.add_argument("--mode", default="jp_romaji", choices=["jp", "romaji", "jp_romaji", "en", "both"])
    ro.add_argument("--plain", action="store_true", help="no timestamps")
    ro.add_argument("--overwrite", action="store_true", help="replace romaji that is already there")
    ro.set_defaults(fn=cmd_romaji)
    ly = sub.add_parser("lyrics", help='find lyrics for "artist - title": wiki + VocaDB + LRCLIB merged, romaji filled in')
    ly.add_argument("query", nargs="?", help='"artist - title" (or just the title)')
    ly.add_argument("--title")
    ly.add_argument("--artist")
    ly.add_argument("--alias", action="append", help="another title spelling; repeatable")
    ly.add_argument("--duration", type=float, help="song length in seconds")
    ly.add_argument("--mode", default="jp_romaji", choices=["jp", "romaji", "jp_romaji", "en", "both"])
    ly.add_argument("--plain", action="store_true", help="no timestamps")
    ly.add_argument("--no-cache", action="store_true")
    ly.add_argument("--no-romaji", action="store_true", help="do not use pykakasi for lines without romaji")
    ly.add_argument("--json", metavar="FILE", help="also save the full document (all layers) as JSON")
    ly.add_argument("--save", metavar="FOLDER", help="record the raw responses here (for test fixtures)")
    ly.add_argument("--replay", metavar="FOLDER", help="use responses recorded with --save, no internet")
    ly.set_defaults(fn=cmd_lyrics)

    tg = sub.add_parser("tags", help="show or write the tags of an audio file (MP3, M4A, FLAC)")
    tg.add_argument("action", choices=["show", "write"])
    tg.add_argument("file")
    tg.add_argument("--title")
    tg.add_argument("--artist")
    tg.add_argument("--album-artist")
    tg.add_argument("--album")
    tg.add_argument("--track", type=int)
    tg.add_argument("--track-total", type=int)
    tg.add_argument("--year", type=int)
    tg.add_argument("--cover", metavar="IMAGE")
    tg.add_argument("--artist-picture", metavar="IMAGE")
    tg.add_argument("--doc", metavar="JSON", help="lyrics document saved with: lyrics ... --json FILE")
    tg.add_argument("--mode", default="jp_romaji", choices=["jp", "romaji", "jp_romaji", "en", "both"])
    tg.add_argument("--format", choices=["compatible", "standard", "plain"], help="embed format (default: the setting)")
    tg.add_argument("--txt", action="store_true", help="write: also write the timestamped .txt to <output folder>/lyrics")
    tg.add_argument("--txt-dir", metavar="FOLDER", help="write: write the .txt here instead (implies --txt)")
    tg.add_argument("--lyrics-text", action="store_true", help="show: also print the embedded lyrics")
    tg.set_defaults(fn=cmd_tags)

    tp = sub.add_parser("tuneo-pack", help="make the Tuneo test files and checklist (step 3.4)")
    tp.add_argument("--doc", required=True, metavar="JSON", help="synced lyrics saved with: lyrics ... --json FILE")
    tp.add_argument("--out", default="tuneo_pack", metavar="FOLDER")
    tp.add_argument("--source", metavar="AUDIO", help="the song itself (best: you can follow the sync); default is a tone")
    tp.add_argument("--seconds", type=float, help="use only the first N seconds of --source")
    tp.add_argument("--cover", metavar="IMAGE", help="default: a blue square")
    tp.add_argument("--artist-picture", metavar="IMAGE", help="default: a red square")
    tp.add_argument("--mode", default="jp_romaji", choices=["jp", "romaji", "jp_romaji", "en", "both"])
    tp.set_defaults(fn=cmd_tuneo_pack)

    yt = sub.add_parser("ytm", help="YouTube Music: search songs, or show the details of a video id (step 4.2)")
    yt.add_argument("action", choices=["search", "info"])
    yt.add_argument("text", help="search text, or a video id / link for info")
    yt.add_argument("--limit", type=int, default=8)
    yt.add_argument("--videos", action="store_true", help="search: music videos and uploads instead of Topic songs")
    yt.add_argument("--json", metavar="FILE", help="info: also save the details as JSON")
    yt.add_argument("--save", metavar="FOLDER", help="record the raw answers here (for test fixtures)")
    yt.add_argument("--replay", metavar="FOLDER", help="use answers recorded with --save, no internet")
    yt.set_defaults(fn=cmd_ytm)

    lk = sub.add_parser("link", help="what a pasted YouTube / YouTube Music link points at (step 5.3)")
    lk.add_argument("text", nargs="+", help="one or more links, ids or texts; a pasted block with several links works too")
    lk.add_argument("--json", metavar="FILE", help="save the parsed items as JSON")
    lk.set_defaults(fn=cmd_link)

    rv = sub.add_parser("resolve", help="a pasted video link -> the Topic track instead of the music video, when certain (step 5.4)")
    rv.add_argument("link", help="video link or id (watch, music.youtube.com, youtu.be, shorts)")
    rv.add_argument("--keep-video", action="store_true", help="do not look for a Topic track (as with prefer_topic off)")
    rv.add_argument("--prefer-topic", action="store_true", help="look for a Topic track even if the prefer_topic setting is off")
    rv.add_argument("--pick", metavar="N_OR_ID", help="override: a Topic candidate number or video id, or the word video to keep the pasted video")
    rv.add_argument("--limit", type=int, default=10)
    rv.add_argument("--json", metavar="FILE", help="save the result as JSON")
    rv.add_argument("--save", metavar="FOLDER", help="record the raw answers here (for test fixtures)")
    rv.add_argument("--replay", metavar="FOLDER", help="use answers recorded with --save, no internet")
    rv.set_defaults(fn=cmd_resolve)

    dl = sub.add_parser("download", help="download the audio of one video as MP3 or M4A (step 6.1)")
    dl.add_argument("source", help="video id or link (watch, music.youtube.com, youtu.be, shorts); playlist parts are ignored")
    dl.add_argument("--format", choices=["mp3", "m4a"], help="default: the audio_format setting")
    dl.add_argument("--out", metavar="FOLDER", help="default: the output_dir setting (~/Music/Utabako)")
    dl.add_argument("--name", metavar="STEM", help='file name without extension, e.g. "Kurousa-P - Senbonzakura" (default: the video id)')
    dl.add_argument("--exists", choices=["rename", "overwrite", "skip"], default="rename", help="when the file exists (default: rename, adds (2))")
    dl.add_argument("--ffmpeg", metavar="PATH", help="ffmpeg folder or file (default: the ffmpeg_path setting, PATH, winget and the usual places)")
    dl.add_argument("--cancel-after", type=float, metavar="SECONDS", help="test the cancel: stop after this many seconds")
    dl.add_argument("--json", metavar="FILE", help="save the result as JSON")
    dl.set_defaults(fn=cmd_download)

    sy = sub.add_parser("sync", help="auto-sync: worker self-test (7.1), engine probe and manual alignment (7.2)")
    sysub = sy.add_subparsers(dest="action", required=True)
    sst = sysub.add_parser("selftest", help="check on this computer: worker process, protocol, cancel, timeout, crash (about 6 s, no audio or network)")
    sst.add_argument("--json", metavar="FILE", help="save the checks as JSON")
    smo = sysub.add_parser("models", help="Whisper models: list, download (progress, Ctrl+C), delete, recommend (step 7.3)")
    smsub = smo.add_subparsers(dest="models_action", required=True)
    smsub.add_parser("list", help="the models, their size, what is on disk, which one is in use")
    smsub.add_parser("recommend", help="same as list: the one marked * is what whisper_model=auto picks for this computer")
    smd = smsub.add_parser("download", help="download a model into the models folder")
    smd.add_argument("name")
    smd.add_argument("--engine", default="stable-ts", help=argparse.SUPPRESS)
    smd.add_argument("--ffmpeg", metavar="PATH")
    smx = smsub.add_parser("delete", help="delete a model from disk")
    smx.add_argument("name")
    sfi = sysub.add_parser("file", help="auto-sync a finished song and rewrite its tags and .txt (step 7.5)")
    sfi.add_argument("song", metavar="SONG", help="the MP3/M4A file")
    sfi.add_argument("--lyrics", metavar="FILE", help="UTF-8 lyrics, one line per line (default: plain lyrics already in the file)")
    sfi.add_argument("--engine", default="stable-ts")
    sfi.add_argument("--model", help="default: the whisper_model setting")
    sfi.add_argument("--language", help="ja, en ... (default: guess)")
    sfi.add_argument("--device", choices=["auto", "cpu", "cuda"])
    sfi.add_argument("--mode", choices=["jp", "romaji", "jp_romaji", "en", "both"], help="what to write (default: jp; the lyrics_mode setting when there is romaji)")
    sfi.add_argument("--timeout", type=float, metavar="SECONDS")
    sfi.add_argument("--out", metavar="FOLDER", help="folder that gets a lyrics/ subfolder for the .txt (default: the song's folder)")
    sfi.add_argument("--no-txt", action="store_true", help="do not write the .txt")
    sfi.add_argument("--dry-run", action="store_true", help="show the times, write nothing")
    sfi.add_argument("--force", action="store_true", help="write even when the confidence is under sync_min_confidence")
    sfi.add_argument("--ffmpeg", metavar="PATH")
    spr = sysub.add_parser("probe", help="can this computer run the real engine? (stable-ts, torch, GPU, models folder, ffmpeg); loads torch, takes a few seconds")
    spr.add_argument("--engine", default="stable-ts")
    spr.add_argument("--ffmpeg", metavar="PATH", help="ffmpeg folder or file (default: the ffmpeg_path setting, PATH, winget and the usual places)")
    spr.add_argument("--json", metavar="FILE", help="save the answer as JSON")
    sal = sysub.add_parser("align", help="align a lyrics text file (one line per lyric line) against an audio file")
    sal.add_argument("audio", nargs="?", default="", help="the audio file (the selftest engine needs none)")
    sal.add_argument("--lyrics", required=True, metavar="FILE", help="UTF-8 text, one lyric line per line")
    sal.add_argument("--engine", default="stable-ts", help="stable-ts or selftest (default: stable-ts)")
    sal.add_argument("--model", help="Whisper model (default: the whisper_model setting)")
    sal.add_argument("--language", help="ja, en ... (default: detect)")
    sal.add_argument("--timeout", type=float, default=600.0, metavar="SECONDS")
    sal.add_argument("--option", action="append", metavar="KEY=VALUE", help="engine option, e.g. min_quality=0.8 or align_options={...} (stable-ts); mode=slow (selftest)")
    sal.add_argument("--device", choices=["auto", "cpu", "cuda"], help="default: the GPU when there is one")
    sal.add_argument("--no-fallback", action="store_true", help="do not try transcribe-and-match when the alignment is poor")
    sal.add_argument("--ffmpeg", metavar="PATH", help="ffmpeg folder or file (default: the ffmpeg_path setting, PATH, winget and the usual places)")
    sal.add_argument("--json", metavar="FILE", help="save the result as JSON")
    sy.set_defaults(fn=cmd_sync)

    gt = sub.add_parser("get", help='a song name or link -> a finished, tagged MP3 with cover and lyrics (step 6.4)')
    gt.add_argument("inputs", nargs="+", metavar="INPUT", help='a song name ("Kurousa-P - Senbonzakura"), a video link or a video id; several are fine')
    gt.add_argument("--dry-run", action="store_true", help="only identify: show what would be downloaded and the file name; nothing is written")
    gt.add_argument("--pick", metavar="N|ID|video", help="a result number or video id when the search is not sure (one input); for a link: a Topic candidate id, or video")
    gt.add_argument("--yes", action="store_true", help="take the best result even when it is not a confident match, and never ask")
    gt.add_argument("--format", choices=["mp3", "m4a"], help="default: the audio_format setting")
    gt.add_argument("--out", metavar="FOLDER", help="default: the output_dir setting (~/Music/Utabako)")
    gt.add_argument("--name", metavar="STEM", help='file name without extension (default: "Artist - Title"; one input only)')
    gt.add_argument("--exists", choices=["rename", "overwrite", "skip"], help="when the file exists (default: skip)")
    gt.add_argument("--no-lyrics", action="store_true", help="do not look for lyrics")
    gt.add_argument("--no-sync", action="store_true", help="do not auto-sync lyrics that have no timestamps (needs stable-ts, step 7)")
    gt.add_argument("--artist-picture", action="store_true", help="also embed the artist picture (the embed_artist_picture setting does it always)")
    gt.add_argument("--jobs", type=int, metavar="N", help="songs at the same time (1-4; default: the max_concurrent_downloads setting)")
    gt.add_argument("--attempts", type=int, metavar="N", help="tries per job for errors that can pass (default: the queue_max_attempts setting)")
    gt.add_argument("--retry-delay", type=float, metavar="SECONDS", help="wait before the 2nd try, x4 after (default: the queue_retry_delay setting)")
    gt.add_argument("--ffmpeg", metavar="PATH", help="ffmpeg folder or file (default: the ffmpeg_path setting, PATH, winget and the usual places)")
    gt.add_argument("--json", metavar="FILE", help="save the results as JSON")
    gt.add_argument("--save", metavar="FOLDER", help="record the YouTube Music and web answers here (for test fixtures; runs one song at a time)")
    gt.add_argument("--replay", metavar="FOLDER", help="use answers recorded with --save, no internet (with --dry-run)")
    gt.set_defaults(fn=cmd_get)


    from app.core.models import JobState

    qu = sub.add_parser("queue", help="the persistent queue: add, list, run, cancel, retry (step 6.3); runs the full pipeline (6.4)")
    qsub = qu.add_subparsers(dest="action", required=True)
    qa = qsub.add_parser("add", help="queue song names, video links or ids (the full pipeline, step 6.4)")
    qa.add_argument("sources", nargs="+", metavar="SOURCE", help='a song name ("Kurousa-P - Senbonzakura"), a video link or a video id')
    qa.add_argument("--download-only", action="store_true", help="only download the audio, no search, tags or lyrics (video links and ids only)")
    qa.add_argument("--no-lyrics", action="store_true", help="do not look for lyrics")
    qa.add_argument("--no-sync", action="store_true", help="do not auto-sync lyrics that have no timestamps")
    qa.add_argument("--format", choices=["mp3", "m4a"], help="default: the audio_format setting")
    qa.add_argument("--out", metavar="FOLDER", help="default: the output_dir setting")
    qa.add_argument("--name", metavar="STEM", help="file name without extension (one source only)")
    qa.add_argument("--exists", choices=["rename", "overwrite", "skip"], help="when the file exists (default: skip; with --download-only: rename)")
    qa.add_argument("--no-dedupe", action="store_true", help="add even when the same video is already waiting")
    ql = qsub.add_parser("list", help="show the jobs")
    ql.add_argument("--state", choices=[s.value for s in JobState])
    ql.add_argument("--limit", type=int, metavar="N", help="only the newest N")
    ql.add_argument("--json", metavar="FILE")
    qs = qsub.add_parser("status", help="how many jobs are in each state")
    qs.add_argument("--json", metavar="FILE")
    qs.set_defaults(state=None, limit=None)
    qr = qsub.add_parser("run", help="process the queue until it is empty (Ctrl+C stops cleanly)")
    qr.add_argument("--jobs", type=int, metavar="N", help="downloads at the same time (1-4; default: the max_concurrent_downloads setting)")
    qr.add_argument("--attempts", type=int, metavar="N", help="tries per job for errors that can pass (default: the queue_max_attempts setting)")
    qr.add_argument("--retry-delay", type=float, metavar="SECONDS", help="wait before the 2nd try, x4 after (default: the queue_retry_delay setting)")
    qr.add_argument("--ffmpeg", metavar="PATH")
    qr.add_argument("--watch", action="store_true", help="keep running when the queue is empty and take jobs added later")
    qc = qsub.add_parser("cancel", help="cancel a job by number, or all")
    qc.add_argument("target", metavar="ID|all")
    qt = qsub.add_parser("retry", help="queue a failed or cancelled job again, by number, or all failed ones")
    qt.add_argument("target", metavar="ID|failed")
    qm = qsub.add_parser("remove", help="remove a finished job from the list")
    qm.add_argument("target", metavar="ID")
    qx = qsub.add_parser("clear", help="remove finished jobs from the list (done by default)")
    qx.add_argument("--failed", action="store_true")
    qx.add_argument("--cancelled", action="store_true")
    for sp in (qa, ql, qs, qc, qt, qm, qx):
        sp.set_defaults(jobs=None)
    qr.set_defaults(state=None, limit=None, json=None)
    qu.set_defaults(fn=cmd_queue)

    tl = sub.add_parser("tools", help="ffmpeg and JavaScript runtime detection, yt-dlp update with a probe download (step 6.2)")
    tl.add_argument("action", nargs="?", choices=["status", "update", "probe"], default="status")
    tl.add_argument("--check", action="store_true", help="update: only say whether a newer yt-dlp exists")
    tl.add_argument("--force", action="store_true", help="update: reinstall even when up to date")
    tl.add_argument("--no-probe", action="store_true", help="update: skip the probe download")
    tl.add_argument("--json", metavar="FILE", help="save the result as JSON")
    tl.set_defaults(fn=cmd_tools)

    se = sub.add_parser("search", help="find the Topic track (or music video) for a name, scored (steps 5.1-5.2)")
    se.add_argument("text", nargs="?", help='"artist - title", a title, or a pasted YouTube title')
    se.add_argument("--title", help="title (instead of the text)")
    se.add_argument("--artist", action="append", help="artist; repeatable")
    se.add_argument("--alias", action="append", help="another title spelling (Japanese, romaji, English); repeatable")
    se.add_argument("--duration", type=float, help="wanted length in seconds")
    se.add_argument("--limit", type=int, default=10, help="results asked from YouTube Music per request (default 10)")
    se.add_argument("--max-queries", type=int, default=3, help="most requests per search (default 3)")
    se.add_argument("--topic-only", action="store_true", help="do not fall back to music videos and uploads")
    se.add_argument("--pick", metavar="N_OR_ID", help="override the automatic choice: result number from the list, or a video id")
    se.add_argument("--all", action="store_true", help="also list the rejected results with the reason")
    se.add_argument("--json", metavar="FILE", help="save every result with its scores as JSON")
    se.add_argument("--save", metavar="FOLDER", help="record the raw answers here (for test fixtures)")
    se.add_argument("--replay", metavar="FOLDER", help="use answers recorded with --save, no internet")
    se.set_defaults(fn=cmd_search)

    en_ = sub.add_parser("enrich", help="credits, ids and album choice from VocaDB, MusicBrainz and iTunes (step 4.3)")
    en_.add_argument("--meta", metavar="FILE", help="track details saved with: ytm info ... --json FILE")
    en_.add_argument("--title")
    en_.add_argument("--artist")
    en_.add_argument("--album")
    en_.add_argument("--year", type=int)
    en_.add_argument("--duration", type=float)
    en_.add_argument("--skip", action="append", choices=["vocadb", "musicbrainz", "itunes"], help="leave one source out (repeatable)")
    en_.add_argument("--all", action="store_true", help="also list every album candidate found")
    en_.add_argument("--json", metavar="FILE", help="save the enriched details as JSON")
    en_.add_argument("--no-cache", action="store_true")
    en_.add_argument("--save", metavar="FOLDER", help="record the raw responses here (for test fixtures)")
    en_.add_argument("--replay", metavar="FOLDER", help="use responses recorded with --save, no internet")
    en_.set_defaults(fn=cmd_enrich)

    ar = sub.add_parser("art", help="cover and artist picture: candidates, fallback chain, resize (step 4.4)")
    ar.add_argument("--meta", required=True, metavar="FILE", help="track details saved with: ytm info ... --json FILE")
    ar.add_argument("--out", default="art_out", metavar="FOLDER", help="where cover.jpg and artist.jpg are written (default art_out)")
    ar.add_argument("--artist", action="store_true", help="also fetch the artist picture (off by default, see embed_artist_picture)")
    ar.add_argument("--list", action="store_true", help="only list the candidates in order, download nothing")
    ar.add_argument("--no-enrich", action="store_true", help="the file is already enriched: do not look up VocaDB, MusicBrainz and iTunes again")
    ar.add_argument("--json", metavar="FILE", help="save the details with the picture urls that were used")
    ar.add_argument("--no-cache", action="store_true")
    ar.add_argument("--save", metavar="FOLDER", help="record the raw responses (images included) here")
    ar.add_argument("--replay", metavar="FOLDER", help="use responses recorded with --save, no internet")
    ar.set_defaults(fn=cmd_art)

    cl = sub.add_parser("clean", help="show how a YouTube title and channel are cleaned (step 4.1)")
    cl.add_argument("title")
    cl.add_argument("--channel", help="the uploader / artist name")
    cl.set_defaults(fn=cmd_clean)

    gu = sub.add_parser("gui", help="open the window (step 8.1; needs: pip install PySide6-Essentials)")
    gu.add_argument("--page", choices=["search", "discover", "queue", "library", "settings"], help="open on this page (default: the page you left)")
    gu.add_argument("--no-queue", action="store_true", help="do not run the queue (look at the window without starting any download)")
    gu.add_argument("--smoke", action="store_true", help="build the window, open every page, print the result and exit (installation check)")
    gu.set_defaults(fn=cmd_gui)

    th = sub.add_parser("theme", help="the theme engine without a window: check contrast and the style sheet, or print a rendered style sheet (step 8.2)")
    th.add_argument("action", choices=["check", "render", "background", "palette"],
                    help="check = every mode, accent, preset and font; render = print one style sheet; background = make a background picture file "
                         "to look at; palette = the dominant colours of a picture (--image FILE), as the accent suggestions of the Appearance screen")
    th.add_argument("--mode", choices=["dark", "light"], default="dark")
    th.add_argument("--accent", default="#34d9c8", metavar="HEX", help="accent colour, like #ff78aa (default the teal of the design)")
    th.add_argument("--opacity", type=float, default=None, metavar="0.25-1", help="panel opacity (default: the mode's own)")
    th.add_argument("--radius", type=int, default=18, metavar="0-28", help="corner radius of panels in px (default 18)")
    th.add_argument("--density", choices=["comfortable", "compact"], default="comfortable")
    th.add_argument("--preset", choices=["miku", "sakura", "midnight", "paper"], default=None,
                    help="render / background: use a preset's mode, accent and background colours (overrides --mode and --accent)")
    th.add_argument("--font", choices=["inter", "space_grotesk", "noto_sans_jp", "rounded"], default="inter", help="render: the font choice (default inter)")
    th.add_argument("--font-size", type=int, default=14, metavar="11-20", help="render: the base text size in px (default 14)")
    th.add_argument("--glows", nargs=3, default=None, metavar="HEX", help="background: three colours for the gradient instead of the design's teal, pink and violet")
    th.add_argument("--fonts", nargs="*", default=None, metavar="FAMILY", help="pretend these fonts are installed (shows the font rule)")
    th.add_argument("--out", metavar="FILE", help="write the style sheet (or the background picture) here instead of printing it")
    th.add_argument("--image", metavar="FILE", help="background: a picture to use (default: the design's gradient)")
    th.add_argument("--blur", type=int, default=18, metavar="0-40", help="background: blur radius for a 1200 px window (default 18)")
    th.add_argument("--dim", type=float, default=0.25, metavar="0-0.8", help="background: how much of the window colour covers the picture (default 0.25)")
    th.add_argument("--size", default="1200x760", metavar="WxH", help="background: window size to prepare it for (default 1200x760)")
    th.set_defaults(fn=cmd_theme)

    v = sub.add_parser("vocadb", help="search VocaDB (ids, producers, aliases), or show a song's lyrics")
    _add_provider_args(v, "both")
    v.set_defaults(fn=cmd_vocadb)
    return p


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    setup_logging(settings_mod.load().log_level)
    return args.fn(args)

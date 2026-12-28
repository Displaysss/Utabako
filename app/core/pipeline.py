from __future__ import annotations

import logging
import os
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from app.core import picture_edits, tag_edits
from app.core.download import ytdlp
from app.core.events import LyricsFound
from app.core.models import Job, JobState, TrackMeta

log = logging.getLogger(__name__)

STAGE_PREFIX = "stage-"
MAX_CANDIDATES = 5
WEAK_LENGTH_DIFF = 5.0
_AUTO = object()


class PipelineError(ytdlp.DownloadError):

    def __init__(self, kind: str, message: str, detail: str = "", extra: dict | None = None) -> None:
        super().__init__(kind, message, detail)
        self.extra = extra or {}


def check_input(text: str):
    from app.core.meta import links

    link = links.parse_link(text)
    if link.kind in ("video", "text"):
        if link.kind == "text" and not (link.text or "").strip():
            raise ValueError("nothing to look for: the input is empty")
        return link
    if link.kind == "playlist":
        if link.needs_login:
            raise ValueError("that list needs a login (liked videos, watch later) and cannot be read")
        if link.is_mix:
            raise ValueError("that is an endless radio/mix, not a list of songs")
        raise ValueError("playlist links are not expanded yet: add the songs one by one")
    if link.kind == "album":
        raise ValueError("album pages are not expanded yet: add the songs one by one")
    if link.kind == "channel":
        raise ValueError("a channel is not a song: paste a video link or a song name")
    raise ValueError(link.reason or "that is not a video link or a song name")


class _LockedBackend:

    def __init__(self, inner) -> None:
        self._inner, self._lock = inner, threading.Lock()

    def search(self, query, filter=None, limit=10):
        with self._lock:
            return self._inner.search(query, filter, limit)

    def get_song(self, video_id):
        with self._lock:
            return self._inner.get_song(video_id)

    def get_watch_playlist(self, video_id, limit=1):
        with self._lock:
            return self._inner.get_watch_playlist(video_id, limit)

    def get_album(self, browse_id):
        with self._lock:
            return self._inner.get_album(browse_id)


class _LockedReader:
    def __init__(self, inner) -> None:
        self._inner, self._lock = inner, threading.Lock()

    def convert(self, text: str) -> str:
        with self._lock:
            return self._inner.convert(text)

    def close(self) -> None:
        with self._lock:
            getattr(self._inner, "close", lambda: None)()


@dataclass
class Services:

    settings: Any
    http: Any
    backend: Any
    resolver: Any = None
    enricher: Any = None
    art_store: Any = None
    ttl: float | None = None
    ffmpeg_location: str | None = None
    js_runtimes: dict | None = None
    ydl_factory: Callable | None = None
    min_interval: float = 0.2
    sync_runner: Callable | None = None
    models_dir: str | None = None
    sync_lock: Any = field(default_factory=threading.Lock)
    sync_disabled: str | None = None
    _owns_http: bool = False

    def close(self) -> None:
        if self._owns_http and self.http is not None:
            try:
                self.http.close()
            except Exception:
                pass


def build_services(settings, *, cache=None, backend=None, http=None, resolver=_AUTO, enricher=_AUTO, art_store=_AUTO,
                   ffmpeg_location: str | None = None, js_runtimes: dict | None = None, ydl_factory=None,
                   min_interval: float = 0.2, offline: bool = False, own_http: bool = False, sync_runner=None,
                   models_dir: str | None = None) -> Services:
    from app.core import paths
    from app.core.http import HttpClient
    from app.core.lyrics import resolver as lyr
    from app.core.meta import art, ytm

    owns = http is None or own_http
    ttl = None if (settings.http_cache_hours == 0 or offline) else settings.http_cache_hours * 3600
    http = http if http is not None else HttpClient.from_settings(settings, cache)
    if resolver is _AUTO:
        reader = lyr.default_reader()
        resolver = lyr.Resolver(lyr.default_providers(http, ttl), reader=_LockedReader(reader) if reader else None, cache=cache)
    if enricher is _AUTO:
        enricher = next((p for p in getattr(resolver, "providers", []) if hasattr(p, "find_songs")), None)
    if art_store is _AUTO:
        art_store = None if offline else art.ArtStore(paths.art_dir())
    return Services(settings=settings, http=http, backend=_LockedBackend(backend if backend is not None else ytm.RealBackend()),
                    resolver=resolver, enricher=enricher, art_store=art_store, ttl=ttl, ffmpeg_location=ffmpeg_location,
                    js_runtimes=js_runtimes, ydl_factory=ydl_factory, min_interval=min_interval, sync_runner=sync_runner,
                    models_dir=models_dir, _owns_http=owns)


@dataclass
class Identified:

    meta: TrackMeta
    badge: str
    how: str
    reason: str
    switched: bool = False
    topic_candidate: str | None = None
    candidates: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"meta": self.meta.to_dict(), "badge": self.badge, "how": self.how, "reason": self.reason, "switched": self.switched,
                "topic_candidate": self.topic_candidate, "candidates": list(self.candidates), "notes": list(self.notes)}


def _badge(meta: TrackMeta) -> str:
    return {"topic": "Topic", "mv": "MV"}.get(meta.source_kind, "Other")


def candidate_rows(found, limit: int = MAX_CANDIDATES) -> list[dict]:
    rows = []
    for hit in found.hits:
        if not hit.accepted or len(rows) >= limit:
            continue
        m = hit.meta
        rows.append({"video_id": m.video_id, "title": m.title, "artists": list(m.artists), "badge": hit.badge, "score": round(hit.score, 2),
                     "album": m.album, "duration": m.duration, "confident": hit.confident})
    return rows


def _rank(hit) -> tuple:
    if hit is None:
        return (False, False, -1.0)
    return (bool(hit.confident), hit.meta.source_kind == "topic", hit.score)


def _dedupe(items) -> list[str]:
    seen, out = set(), []
    for x in items:
        x = (x or "").strip()
        if x and x.casefold() not in seen:
            seen.add(x.casefold())
            out.append(x)
    return out


def widen_query(svc: Services, query):
    from app.core.lyrics.base import ProviderError
    from app.core.lyrics.match import rank
    from app.core.lyrics.providers.vocadb import enrich_query

    if svc.enricher is None:
        return None
    tq = query.track_query()
    try:
        songs = svc.enricher.find_songs(tq)
        ranked = rank(tq, songs)
    except ProviderError as exc:
        log.info("VocaDB lookup for the search failed: %s", exc)
        return None
    if not ranked:
        return None
    wide = enrich_query(tq, ranked[0].candidate)
    known = {t.casefold() for t in query.titles}
    new_titles = [t for t in wide.titles if t.casefold() not in known]
    new_artists = [a for a in wide.artists if a.casefold() not in {x.casefold() for x in query.artists}]
    if not new_titles and not new_artists:
        return None
    lead = (wide.artists or [""])[0]
    texts = [f"{t} {lead}".strip() for t in new_titles[:2]]
    if lead and not texts:
        texts = [f"{lead} {query.titles[0]}".strip()]
    return replace(query, text=texts[0], titles=_dedupe([*query.titles, *new_titles]), artists=_dedupe([*query.artists, *new_artists]),
                   extra_texts=[*texts[1:], query.text, *query.extra_texts])


def finalize_meta(meta: TrackMeta, notes: list[str]) -> TrackMeta:
    from app.core.meta.cleanup import clean_artist, parse_title

    if meta.source_kind == "topic":
        return meta
    channel = meta.artists[0] if meta.artists else None
    parsed = parse_title(meta.title, channel if meta.source_kind == "mv" else None)
    if meta.source_kind == "mv":
        artists = parsed.artists or list(meta.artists)
    else:
        artists = parsed.artists
        if not artists and channel:
            artists = [clean_artist(channel)] if clean_artist(channel) else []
            if artists:
                notes.append(f"no artist in the title: the channel name ({artists[0]}) is used")
    if parsed.title and parsed.title != meta.title:
        notes.append(f"title cleaned: {meta.title!r} -> {parsed.title!r}")
    meta.title = parsed.title or meta.title
    meta.artists = artists
    meta.producers = list(dict.fromkeys([*meta.producers, *parsed.producers]))
    meta.vocalists = list(dict.fromkeys([*meta.vocalists, *parsed.vocalists]))
    return meta


_DOWN_WORDS = ("connection", "max retries", "name or service", "getaddrinfo", "timed out", "timeout", "resolve", "ssl")


def _short_reason(text: str) -> str:
    low = text.lower()
    if any(w in low for w in _DOWN_WORDS):
        return "no connection to music.youtube.com (offline, or blocked)"
    one = " ".join(text.split())
    return one if len(one) <= 160 else one[:159] + "…"


def _ytm_error(exc, what: str, *, searching: bool = False) -> PipelineError:
    text = str(exc)
    down = any(w in text.lower() for w in _DOWN_WORDS)
    kind = "not_found" if (not searching and text.startswith("nothing found for") and not down) else "network"
    return PipelineError(kind, f"YouTube Music ({what}): {_short_reason(text)}", text)


def _identify_video(svc: Services, video_id: str, pick: str, prefer: bool, notes: list[str], *, how: str, fallback: TrackMeta | None = None,
                    candidates: list[dict] | None = None) -> Identified:
    from app.core.meta import resolve as rs, ytm

    try:
        res = rs.resolve_video(svc.backend, video_id, prefer_topic=prefer)
        if pick:
            if pick.lower() == "video":
                rs.keep_original(res)
            else:
                rs.use_candidate(svc.backend, res, pick)
    except KeyError as exc:
        raise ValueError(exc.args[0]) from exc
    except ytm.YtmError as exc:
        if fallback is None:
            raise _ytm_error(exc, "video details") from exc
        notes.append(f"details of {video_id} could not be read ({exc}): the search result is used")
        return Identified(fallback, _badge(fallback), how, "details unavailable: search result used", notes=notes, candidates=candidates or [])
    notes.extend(res.notes)
    topic_candidate = res.topic.meta.video_id if (res.needs_confirmation and res.topic is not None) else None
    if topic_candidate:
        notes.append(f"a Topic track exists ({topic_candidate}) but was not certain: the video is kept (--pick {topic_candidate} uses the Topic track)")
    return Identified(res.final, res.badge, how, res.reason, switched=res.switched, topic_candidate=topic_candidate, notes=notes,
                      candidates=candidates or [])


def _find(svc: Services, query, notes: list[str]):
    from app.core.meta import search as sr, ytm

    try:
        found = sr.find_track(svc.backend, query)
    except ytm.YtmError as exc:
        raise _ytm_error(exc, "search", searching=True) from exc
    notes.extend([*found.notes, *found.topic.notes, *(found.video.notes if found.video else [])])
    return found


def identify(svc: Services, text: str, options: dict | None = None, *, check: Callable[[], None] = lambda: None) -> Identified:
    from app.core.meta import links, search as sr

    o = options or {}
    link = check_input(text)
    pick = str(o.get("pick") or "").strip()
    prefer = bool(svc.settings.prefer_topic)
    notes: list[str] = []
    if link.kind == "video":
        ident = _identify_video(svc, link.video_id, pick, prefer, notes, how="link")
    else:
        picked = links.parse_link(pick) if pick else None
        if picked is not None and picked.kind == "video":
            ident = _identify_video(svc, picked.video_id, "", prefer, notes, how="picked")
        else:
            ident = _identify_text(svc, link.text or text, pick, bool(o.get("accept_weak")), prefer, notes, check, sr)
    check()
    ident.meta = finalize_meta(ident.meta, ident.notes)
    return ident


def _identify_text(svc: Services, text: str, pick: str, accept_weak: bool, prefer: bool, notes: list[str], check, sr) -> Identified:
    query = sr.build_query(text)
    found = _find(svc, query, notes)
    check()
    chosen = found.chosen
    if not (chosen is not None and chosen.confident and chosen.meta.source_kind == "topic"):
        wide = widen_query(svc, query)
        check()
        if wide is not None:
            again = _find(svc, wide, notes)
            if _rank(again.chosen) > _rank(found.chosen):
                notes.append("the search was widened with the names VocaDB knows for this song")
                found = again
    if pick:
        if not (pick.isdigit() and len(pick) < 4):
            raise ValueError(f"--pick {pick!r}: give a result number, or a video id")
        try:
            found.pick(int(pick))
        except KeyError as exc:
            raise ValueError(exc.args[0]) from exc
    chosen = found.chosen
    rows = candidate_rows(found)
    if chosen is None:
        raise PipelineError("not_found", f"no result matches {text!r}: try \"artist - title\", or paste a link",
                            extra={"candidates": rows})
    if found.needs_confirmation and not accept_weak:
        raise PipelineError("uncertain", f"not sure which song {text!r} is (best: {chosen.meta.title} - {chosen.meta.artist_line or '?'}, "
                                         f"score {chosen.score:.2f})", extra={"candidates": rows})
    if found.overridden:
        notes.append(f"result chosen by the user: {chosen.meta.video_id}")
    elif not chosen.confident:
        notes.append(f"weak match accepted (score {chosen.score:.2f})")
    return _identify_video(svc, chosen.meta.video_id, "", prefer, notes, how="searched", fallback=chosen.meta, candidates=rows)


def _stage_dir(out: Path, job_id: int | None) -> Path:
    return out / ytdlp.WORK_DIR_NAME / f"{STAGE_PREFIX}{job_id or 0}-{uuid.uuid4().hex[:8]}"


def _place(staged: Path, out: Path, policy: str) -> Path:
    final = out / staged.name
    with ytdlp.FINALIZE_LOCK:
        if final.exists():
            if policy == "overwrite":
                try:
                    final.unlink()
                except OSError as exc:
                    raise PipelineError("disk", f"could not replace {final.name}: {exc}", str(exc)) from exc
            else:
                final = ytdlp.unique_path(final)
        try:
            os.replace(staged, final)
        except OSError as exc:
            raise PipelineError("disk", f"could not save {final.name}: {exc}", str(exc)) from exc
    return final


def _tag_bundle(meta: TrackMeta, art_res, doc, handler, settings, o: dict, warnings: list[str], notes: list[str]):
    from app.core.tagger.common import TagBundle, primary_artist

    album_artist = meta.album_artist or (primary_artist(meta.artist_line) if settings.album_artist_from_credit else None)
    bundle = TagBundle(title=meta.title, artist=meta.artist_line or None, album_artist=album_artist, album=meta.album,
                       track_no=meta.track_no, track_total=meta.track_total, year=meta.year)
    if art_res is not None and art_res.cover is not None:
        bundle.cover = art_res.cover.to_picture()
    if art_res is not None and art_res.artist is not None:
        if handler.artist_picture:
            bundle.artist_picture = art_res.artist.to_picture()
        else:
            notes.append(f"{handler.name} has no artist-picture slot: the artist picture was skipped")
    mode = o.get("mode") or settings.lyrics_mode
    fmt = o.get("embed_format") or settings.embed_format
    if doc is not None:
        problems: list[str] = []
        part = lyrics_bundle(doc, handler, settings, mode, fmt, problems)
        if part is None:
            warnings.append(problems[-1] + ": none embedded")
            return bundle, None, mode
        bundle.lyrics, bundle.lyrics_lang, bundle.synced = part.lyrics, part.lyrics_lang, part.synced
        notes += problems
    return bundle, doc, mode


def lyrics_bundle(doc, handler, settings, mode: str, fmt: str, notes: list[str]):
    from app.core.tagger import embed
    from app.core.tagger.common import TagBundle

    try:
        payload = embed.build_payload(doc, mode, fmt)
    except ValueError as exc:
        notes.append(f"lyrics could not be prepared ({exc})")
        return None
    bundle = TagBundle(lyrics=payload.text, lyrics_lang=payload.lang, synced=payload.synced)
    if payload.note:
        notes.append(f"lyrics: {payload.note}")
    if not handler.synced_lyrics:
        if payload.synced:
            notes.append(f"{handler.name} has no synced-lyrics tag: SYLT skipped, lyrics text only")
        bundle.synced = None
    elif bundle.synced is None:
        bundle.synced = []
    return bundle


def sync_timeout(duration: float | None) -> float:
    return min(1800.0, 180.0 + 4.0 * (duration or 240.0))


def auto_sync(svc: Services, doc, audio_path: str, duration: float | None, ctx, o: dict, warnings: list[str], notes: list[str]):
    from app.core.download.ytdlp import DownloadCancelled
    from app.core.sync import apply, client, models, scoring
    from app.core.sync.protocol import AlignRequest

    settings = svc.settings
    info: dict = {"used": False}
    if svc.sync_disabled:
        info["skipped"] = svc.sync_disabled
        warnings.append(f"auto-sync skipped: {svc.sync_disabled}")
        return doc, info
    texts = [l.text for l in doc.lines]
    if sum(1 for t in texts if t.strip()) < 2:
        info["skipped"] = "too few lines"
        return doc, info
    from app.core import paths

    model = models.resolve_model(settings.whisper_model)
    request = AlignRequest(audio_path, texts, language=doc.language, model=model, options={"model_dir": svc.models_dir or str(paths.models_dir())})
    runner = svc.sync_runner or client.run_alignment
    ctx.set_state(JobState.SYNCING)
    ctx.report("syncing", None, f"stable-ts {model}")
    with svc.sync_lock:
        if svc.sync_disabled:
            info["skipped"] = svc.sync_disabled
            warnings.append(f"auto-sync skipped: {svc.sync_disabled}")
            return doc, info
        try:
            result = runner(request, engine="stable-ts", on_progress=lambda stage, pct, msg: ctx.report(f"sync: {stage}", pct, msg),
                            cancel=ctx.cancel, timeout=sync_timeout(duration), ffmpeg_location=svc.ffmpeg_location)
        except DownloadCancelled:
            raise
        except ytdlp.DownloadError as exc:
            if exc.kind in ("unavailable", "worker_start"):
                svc.sync_disabled = exc.message
            info["skipped"] = f"{exc.kind}: {exc.message}"
            warnings.append(f"auto-sync failed ({exc.kind}): {exc.message}")
            return doc, info
        except Exception as exc:
            log.exception("auto-sync failed")
            info["skipped"] = f"{type(exc).__name__}: {exc}"
            warnings.append(f"auto-sync failed: {exc}")
            return doc, info
    score = scoring.score_alignment(texts, result)
    info.update({"engine": result.engine, "model": result.model, "elapsed": result.elapsed, "peak_rss_mb": result.peak_rss_mb,
                 "confidence": score.confidence, "needs_review": score.needs_review, "reasons": score.reasons, "coverage": round(score.coverage, 3)})
    notes += [f"sync: {n}" for n in result.notes]
    if score.confidence < settings.sync_min_confidence:
        info["skipped"] = f"confidence {score.confidence:.2f} is under {settings.sync_min_confidence:.2f}"
        warnings.append(f"auto-sync result rejected (confidence {score.confidence:.2f}): the lyrics stay without timestamps"
                        + (f" - {score.reasons[0]}" if score.reasons else ""))
        return doc, info
    synced, stats = apply.apply_alignment(doc, result, confidence=score.confidence, label="autosync")
    info.update({"used": True, "placed": stats.placed, "interpolated": stats.interpolated})
    if score.needs_review:
        warnings.append(f"auto-sync needs review (confidence {score.confidence:.2f}): " + "; ".join(score.reasons or ["low confidence"]))
    return synced, info


def _optional(stage: str, warnings: list[str], work: Callable[[], Any]):
    try:
        return work()
    except ytdlp.DownloadError:
        raise
    except Exception as exc:
        log.exception("pipeline: %s failed", stage)
        warnings.append(f"{stage} failed: {exc}")
        return None


def run_job(svc: Services, job: Job, ctx) -> dict:
    from app.core.lyrics.base import TrackQuery
    from app.core.meta import art, enrich as en
    from app.core.tagger import txt
    from app.core.tagger.common import TagError
    from app.core.tagger.files import handler_for

    settings, o = svc.settings, job.options or {}
    started = time.monotonic()
    warnings: list[str] = []
    notes: list[str] = []

    def check() -> None:
        if ctx.cancel.is_set():
            raise ytdlp.DownloadCancelled()

    out = Path(o.get("out") or settings.resolved_output_dir())
    fmt = o.get("format") or settings.audio_format
    policy = o.get("exists") or "skip"
    if policy not in ytdlp.EXISTS_POLICIES:
        raise ValueError(f"exists must be one of {', '.join(ytdlp.EXISTS_POLICIES)}, got {policy!r}")

    ctx.report("searching", None, job.input)
    ident = identify(svc, job.input, o, check=check)
    meta = ident.meta
    tag_edits.apply(meta, o.get("tags"))
    notes += ident.notes
    if not meta.video_id:
        raise PipelineError("input", "the track has no video id to download")
    ctx.set_meta(meta)
    ctx.report("found", None, f"{ident.badge}: {meta.title} - {meta.artist_line or '?'}")
    stem = o.get("name") or ytdlp.build_stem(meta.artists, meta.title)
    wanted = ytdlp.target_path(out, stem, fmt, meta.video_id)
    base = {"video_id": meta.video_id, "title": meta.title, "artists": list(meta.artists), "album": meta.album, "badge": ident.badge,
            "source_kind": meta.source_kind, "identify": ident.reason, "audio_format": fmt}
    if policy == "skip" and wanted.exists():
        return {**base, "path": str(wanted), "skipped": True, "warnings": [], "notes": notes + ["the file already exists: nothing was done"],
                "elapsed": round(time.monotonic() - started, 2)}

    stage = _stage_dir(out, job.id)

    def on_progress(p) -> None:
        ctx.report(p.stage, p.percent, p.message, speed=p.speed, eta=p.eta, downloaded=p.downloaded, total=p.total)

    try:
        res = ytdlp.download_audio(
            meta.video_id, stage, stem=stem, audio_format=fmt, quality=o.get("quality"), on_progress=on_progress, cancel=ctx.cancel,
            ffmpeg_location=svc.ffmpeg_location, on_exists="rename", retries=settings.http_retries, timeout=settings.http_timeout,
            js_runtimes=svc.js_runtimes, ydl_factory=svc.ydl_factory, min_interval=svc.min_interval,
            allow_any_url=bool(o.get("allow_any_url")))
        staged = Path(res.path)
        if meta.duration and res.duration and abs(meta.duration - res.duration) > WEAK_LENGTH_DIFF:
            warnings.append(f"the audio is {res.duration:.0f} s but the track is {meta.duration:.0f} s: check that it is the right recording")
        check()

        ctx.set_state(JobState.TAGGING)
        ctx.report("album", None, "credits and album")
        rep = _optional("enrichment", warnings, lambda: en.enrich(meta, svc.http, single_album_suffix=settings.single_album_suffix, ttl=svc.ttl))
        if rep is not None:
            notes += [f"enrich: {n}" for n in rep.notes]
        tag_edits.apply(meta, o.get("tags"))
        ctx.set_meta(meta)
        check()
        ctx.report("cover", None, "cover")
        want_artist = bool(o.get("artist_picture")) or settings.embed_artist_picture
        art_res = _optional("cover", warnings, lambda: art.fetch_art(
            meta, svc.http, rep, svc.art_store, want_artist=want_artist, cover_px=settings.cover_max_px,
            artist_px=settings.artist_picture_max_px, quality=settings.cover_jpeg_quality, square_crop=settings.cover_square_crop))
        art_res = picture_edits.apply(art_res, o, svc.http, settings, warnings)
        if art_res is not None:
            notes += [f"cover: {n}" for n in art_res.notes]
            if art_res.cover is None:
                warnings.append("no cover found")
            elif art_res.cover.low_resolution:
                warnings.append(f"the cover is small ({art_res.cover.width}x{art_res.cover.height})")
        check()

        ctx.set_state(JobState.LYRICS)
        doc = None
        lyric_sources: dict = {}
        if not o.get("no_lyrics") and svc.resolver is not None:
            ctx.report("lyrics", None, "looking for lyrics")
            query = TrackQuery.from_meta(meta)
            query.duration = query.duration or res.duration

            def find_lyrics():
                r = svc.resolver.resolve(query)
                notes.extend(f"lyrics: {s}" for s in r.steps)
                lyric_sources.update(r.used or {})
                return r.doc if r.found else None

            doc = _optional("lyrics", warnings, find_lyrics)
            if doc is None:
                warnings.append("no lyrics found")
            else:
                ctx.publish(LyricsFound(job.id or 0, doc.source, bool(doc.synced)))
        check()

        sync_info = None
        if doc is not None and not doc.synced and settings.auto_sync and not o.get("no_sync"):
            doc, sync_info = auto_sync(svc, doc, str(staged), res.duration or meta.duration, ctx, o, warnings, notes)
            check()
        if doc is not None and not doc.synced:
            warnings.append("the lyrics have no timestamps (plain text)")

        ctx.set_state(JobState.EMBEDDING)
        ctx.report("tags", None, "writing tags")
        try:
            handler = handler_for(str(staged))
            bundle, doc, mode = _tag_bundle(meta, art_res, doc, handler, settings, o, warnings, notes)
            handler.write(str(staged), bundle)
        except TagError as exc:
            raise PipelineError("tags", f"could not write the tags: {exc}", str(exc)) from exc
        except Exception as exc:
            log.exception("pipeline: writing tags failed")
            raise PipelineError("tags", f"could not write the tags: {exc}", repr(exc)) from exc
        check()
        final = _place(staged, out, policy)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        try:
            (out / ytdlp.WORK_DIR_NAME).rmdir()
        except OSError:
            pass

    txt_path = None
    if doc is not None:
        def write_text():
            path, r = txt.write_txt(out, doc, mode, title=meta.title, artist=meta.artist_line or None, album=meta.album)
            if r.note:
                notes.append(f"txt: {r.note}")
            return str(path)

        txt_path = _optional("lyrics .txt", warnings, write_text)

    state = None
    try:
        state = handler.read(str(final))
    except Exception as exc:
        warnings.append(f"the finished file could not be read back: {exc}")
    return {
        **base, "path": str(final), "skipped": False, "renamed": final.name != staged.name, "txt_path": txt_path,
        "album_artist": bundle.album_artist, "track_no": meta.track_no, "track_total": meta.track_total, "year": meta.year,
        "producers": list(meta.producers), "vocalists": list(meta.vocalists), "size": final.stat().st_size, "duration": res.duration,
        "cover": None if art_res is None or art_res.cover is None else
        {"source": art_res.cover.source, "width": art_res.cover.width, "height": art_res.cover.height},
        "artist_picture": bool(art_res is not None and art_res.artist is not None and handler.artist_picture),
        "lyrics": {"found": doc is not None, "source": doc.source if doc else None, "synced": bool(doc and doc.synced),
                   "lines": len(doc.lines) if doc else 0, "mode": mode, "embed_format": o.get("embed_format") or settings.embed_format,
                   "state": state.lyrics_state if state else None, "used": lyric_sources},
        "tags_ok": bool(state and state.title == meta.title), "sync": sync_info,
        "source_codec": res.source_codec, "source_bitrate": res.source_bitrate, "ytdlp_version": res.ytdlp_version,
        "warnings": warnings, "notes": notes, "elapsed": round(time.monotonic() - started, 2),
    }


def make_pipeline_runner(settings, *, cache=None, services: Services | None = None, **kw):
    svc = services or build_services(settings, cache=cache, **kw)
    download_only = {}

    def run(job: Job, ctx) -> dict:
        if (job.options or {}).get("mode") == "download":
            if "runner" not in download_only:
                from app.core.download import queue as qmod

                download_only["runner"] = qmod.make_download_runner(
                    settings, ffmpeg_location=svc.ffmpeg_location, js_runtimes=svc.js_runtimes, ydl_factory=svc.ydl_factory,
                    min_interval=svc.min_interval)
            return download_only["runner"](job, ctx)
        return run_job(svc, job, ctx)

    run.services = svc
    run.close = svc.close
    return run

from __future__ import annotations

import gc
import hashlib
import importlib
import os
import re
import time
import urllib.request
import warnings
from typing import Any

from app.core.sync import matching, models
from app.core.sync.engines import Cancelled, EngineContext, EngineError
from app.core.sync.protocol import AlignRequest, AlignResult

SAMPLE_RATE = 16000
MIN_QUALITY = 0.6
MIN_AUDIO_SECONDS = 1.0
DEFAULT_ALIGN_OPTIONS = {"original_split": True, "failure_threshold": 0.6}
INSTALL_HINT = "install it with: pip install stable-ts   (it brings torch and whisper; about 1-2 GB)"


def _import(name: str):
    return importlib.import_module(name)


class StableTsEngine:
    name = "stable-ts"

    def __init__(self, stable_whisper: Any = None) -> None:
        self._sw = stable_whisper
        self._model: Any = None
        self._model_key: tuple | None = None

    def _stable(self):
        if self._sw is None:
            try:
                self._sw = _import("stable_whisper")
            except ImportError as exc:
                raise EngineError("unavailable", f"stable-ts is not installed ({exc}); {INSTALL_HINT}") from exc
            except Exception as exc:
                raise EngineError("unavailable", f"stable-ts could not be loaded: {type(exc).__name__}: {exc}", repr(exc)) from exc
        return self._sw

    def probe(self) -> dict:
        info: dict = {"engine": self.name, "available": False}
        try:
            sw = self._stable()
        except EngineError as exc:
            return {**info, "reason": exc.message}
        info["stable_ts"] = getattr(sw, "__version__", "?")
        try:
            torch = _import("torch")
            info["torch"] = getattr(torch, "__version__", "?")
            info["cuda"] = bool(torch.cuda.is_available())
            if info["cuda"]:
                info["gpu"] = torch.cuda.get_device_name(0)
        except Exception as exc:
            return {**info, "reason": f"torch could not be loaded: {type(exc).__name__}: {exc}"}
        try:
            info["whisper"] = getattr(_import("whisper"), "__version__", "?")
        except Exception:
            info["whisper"] = None
        info["available"] = True
        return info

    @staticmethod
    def _device(option: str | None) -> str:
        choice = (option or "auto").lower()
        if choice in ("cpu", "cuda"):
            return choice
        try:
            return "cuda" if _import("torch").cuda.is_available() else "cpu"
        except Exception:
            return "cpu"

    def _load_model(self, sw, name: str, device: str, model_dir: str | None, ctx: EngineContext):
        key = (name, device, model_dir)
        if self._model is not None and self._model_key == key:
            return self._model
        self._release()
        ctx.progress("loading model", None, f"{name} on {device} (the first use downloads it)")
        try:
            kwargs = {"device": device}
            if model_dir:
                os.makedirs(model_dir, exist_ok=True)
                kwargs["download_root"] = model_dir
            self._model = sw.load_model(name, **kwargs)
        except MemoryError:
            raise
        except Exception as exc:
            text = f"{type(exc).__name__}: {exc}"
            if "out of memory" in text.lower():
                raise EngineError("memory", f"not enough memory for the {name!r} model (try a smaller one)", text) from exc
            raise EngineError("model_unavailable", f"the {name!r} model could not be loaded: {exc} "
                                                   f"(the first use downloads it: check the internet connection and the free disk space)", text) from exc
        self._model_key = key
        return self._model

    def _release(self) -> None:
        self._model, self._model_key = None, None
        gc.collect()
        try:
            _import("torch").cuda.empty_cache()
        except Exception:
            pass

    def _load_audio(self, sw, path: str):
        if not os.path.isfile(path):
            raise EngineError("bad_input", f"the audio file does not exist: {path}")
        try:
            audio = sw.audio.load_audio(path, sr=SAMPLE_RATE, verbose=None)
        except Exception as exc:
            hint = " (ffmpeg must be installed and findable)" if "ffmpeg" in str(exc).lower() else ""
            raise EngineError("bad_audio", f"the audio could not be read: {exc}{hint}", repr(exc)) from exc
        seconds = float(audio.shape[-1]) / SAMPLE_RATE
        if seconds < MIN_AUDIO_SECONDS:
            raise EngineError("bad_audio", f"the audio is only {seconds:.1f} s long")
        return audio, seconds

    def _detect_language(self, model, audio) -> str | None:
        try:
            whisper = _import("whisper")
            total = audio.shape[-1]
            window = SAMPLE_RATE * 30
            start = max(0, total // 2 - window // 2)
            clip = whisper.pad_or_trim(audio[start:start + window])
            mel = whisper.log_mel_spectrogram(clip, n_mels=getattr(model.dims, "n_mels", 80)).to(model.device)
            _, probs = model.detect_language(mel)
            return max(probs, key=probs.get)
        except Exception:
            return None

    def align(self, req: AlignRequest, ctx: EngineContext) -> AlignResult:
        started = time.monotonic()
        o = req.options or {}
        notes: list[str] = []
        indexes = [i for i, t in enumerate(req.lines) if t.strip()]
        text = "\n".join(re.sub(r"\s+", " ", req.lines[i]).strip() for i in indexes)
        if not os.path.isfile(req.audio):
            raise EngineError("bad_input", f"the audio file does not exist: {req.audio}")
        sw = self._stable()
        ctx.progress("loading audio", None, os.path.basename(req.audio))
        audio, seconds = self._load_audio(sw, req.audio)
        ctx.check_cancel()
        device = self._device(o.get("device"))
        model = self._load_model(sw, req.model or "base", device, o.get("model_dir"), ctx)
        ctx.check_cancel()

        language = req.language
        if language:
            notes.append(f"language {language} (given)")
        else:
            language, why = matching.guess_language(req.lines)
            if language:
                notes.append(f"language {language} ({why})")
            else:
                language = self._detect_language(model, audio)
                notes.append(f"language {language} (detected from the audio)" if language else "language could not be detected: English assumed")
                language = language or "en"

        def progress(stage: str):
            def callback(done: float, total: float) -> None:
                ctx.check_cancel()
                ctx.progress(stage, 100.0 * min(done, total) / total if total else None, "")
            return callback

        primary = None
        primary_error = None
        ctx.progress("aligning", 0.0, f"{len(indexes)} lines, {seconds:.0f} s of audio")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            try:
                result = model.align(audio, text, language=language, verbose=None, progress_callback=progress("aligning"),
                                     **{**DEFAULT_ALIGN_OPTIONS, **(o.get("align_options") or {})})
                primary = matching.segments_to_lines(result.segments, indexes, len(req.lines)) if result is not None else None
                if primary is None:
                    primary_error = "the result did not have one segment per line" if result is not None else "the alignment returned nothing"
            except (Cancelled, MemoryError):
                raise
            except Exception as exc:
                primary_error = f"{type(exc).__name__}: {exc}"
        notes += [f"stable-ts: {w.message}" for w in caught if re.search(r"align|failed|abort", str(w.message), re.I)][:3]
        ctx.check_cancel()

        quality = matching.placed_ratio(primary, len(indexes)) if primary else 0.0
        best, used = primary, "align"
        if primary_error:
            notes.append(f"alignment failed: {primary_error}")
        else:
            notes.append(f"alignment placed {quality:.0%} of the lines")
        if quality < float(o.get("min_quality", MIN_QUALITY)) and not o.get("no_fallback"):
            notes.append("poor alignment: trying transcribe-and-match")
            fallback = self._fallback(model, audio, language, req.lines, o, progress("transcribing"), notes)
            fq = matching.placed_ratio(fallback, len(indexes)) if fallback else 0.0
            if fallback and fq > quality:
                best, used, quality = fallback, "transcribe-and-match", fq
                notes.append(f"transcribe-and-match placed {fq:.0%}: used instead")
            elif fallback:
                notes.append(f"transcribe-and-match placed {fq:.0%}: not better")
        placed = sum(1 for l in best or [] if l.start is not None)
        if best is None or not placed:
            raise EngineError("alignment_failed", "no line could be placed: is this the right song and the right lyrics?", "\n".join(notes))
        ctx.progress("aligning", 100.0, f"{placed} of {len(indexes)} lines placed ({used})")
        result = AlignResult(lines=best, confidence=None, engine=self.name + ("" if used == "align" else "+fallback"), model=req.model or "base",
                             duration=round(seconds, 2), elapsed=round(time.monotonic() - started, 2), notes=notes)
        if not result.monotonic:
            notes.append("the line times are not in order")
        return result

    def download(self, name: str, ctx: EngineContext, model_dir: str, options: dict | None = None) -> dict:
        try:
            key = models.canonical(name)
        except ValueError as exc:
            raise EngineError("bad_input", str(exc)) from exc
        try:
            table = _import("whisper")._MODELS
        except Exception as exc:
            raise EngineError("unavailable", f"whisper is not installed ({exc}); {INSTALL_HINT}") from exc
        url = table.get(key) or table.get(models.SPECS[key].file.removesuffix(".pt"))
        if not url:
            raise EngineError("bad_input", f"this whisper version has no model called {key!r}")
        expected = url.split("/")[-2]
        os.makedirs(model_dir, exist_ok=True)
        target = os.path.join(model_dir, os.path.basename(url))
        if os.path.isfile(target) and self._sha256(target, ctx) == expected:
            return {"model": key, "path": target, "size": os.path.getsize(target), "already": True}
        part = target + ".part"
        digest, done = hashlib.sha256(), 0
        ctx.progress("downloading model", 0.0, f"{key}: {models.SPECS[key].size_mb} MB")
        try:
            with urllib.request.urlopen(url, timeout=30) as src, open(part, "wb") as out:
                total = int(src.headers.get("Content-Length") or 0)
                last = 0.0
                while True:
                    ctx.check_cancel()
                    chunk = src.read(1 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
                    digest.update(chunk)
                    done += len(chunk)
                    if time.monotonic() - last > 0.25:
                        last = time.monotonic()
                        ctx.progress("downloading model", 100.0 * done / total if total else None, f"{done / 1048576:.0f} of {total / 1048576:.0f} MB" if total else f"{done / 1048576:.0f} MB")
        except Cancelled:
            self._remove(part)
            raise
        except Exception as exc:
            self._remove(part)
            raise EngineError("model_unavailable", f"the {key!r} model could not be downloaded: {exc}", repr(exc)) from exc
        if digest.hexdigest() != expected:
            self._remove(part)
            raise EngineError("model_unavailable", f"the downloaded {key!r} model is damaged (checksum mismatch): try again")
        os.replace(part, target)
        ctx.progress("downloading model", 100.0, "done")
        return {"model": key, "path": target, "size": done, "already": False}

    @staticmethod
    def _remove(path: str) -> None:
        try:
            os.unlink(path)
        except OSError:
            pass

    @staticmethod
    def _sha256(path: str, ctx: EngineContext) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            while chunk := fh.read(1 << 22):
                ctx.check_cancel()
                digest.update(chunk)
        return digest.hexdigest()

    def _fallback(self, model, audio, language: str, lines: list[str], o: dict, callback, notes: list[str]):
        try:
            result = model.transcribe(audio, language=language, word_timestamps=True, verbose=None, progress_callback=callback,
                                      **(o.get("transcribe_options") or {}))
        except (Cancelled, MemoryError):
            raise
        except Exception as exc:
            notes.append(f"transcription failed: {type(exc).__name__}: {exc}")
            return None
        words = [(w.word, w.start, w.end) for seg in result.segments for w in (getattr(seg, "words", None) or [])]
        if not words:
            notes.append("the transcription has no words")
            return None
        return matching.match_lines(lines, words, float(o.get("fallback_min_ratio", matching.MIN_LINE_RATIO)))

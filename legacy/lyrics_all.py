try:
    import pykakasi
    KKS = pykakasi.kakasi()
except Exception:
    KKS = None
import csv, glob, json, os, re, shutil, subprocess, sys, time, unicodedata, urllib.parse, urllib.request
try: sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception: pass
args = [a for a in sys.argv[1:]]
REDO = [args[i + 1].lower() for i, a in enumerate(args) if a == "--redo" and i + 1 < len(args)]
NO_WIKI = "--no-wiki" in args
REDO_ALL = "--all" in args
SYNC = "--sync" in args
MODEL_NAME = next((args[i + 1] for i, a in enumerate(args) if a == "--model" and i + 1 < len(args)), "small")
_MODEL = None
NO_EMBED = "--no-embed" in args
MODE = next((a for a in args if a in ("jp", "rom", "en", "both", "latin", "free")), "jp")
WIKI = os.environ.get("WIKI", "https://vocaloidlyrics.miraheze.org")
LRC = os.environ.get("LRCLIB", "https://lrclib.net")
UA = {"User-Agent": "personal-music-lyrics-script/1.0"}
def http(url):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25) as r:
            return json.load(r)
    except Exception: return None
def wapi(**q):
    q["format"] = "json"; return http(WIKI + "/w/api.php?" + urllib.parse.urlencode(q))
def lrc(path, **q): return http(LRC + path + "?" + urllib.parse.urlencode(q))
def search_title(t):
    m = re.match(r'^["“](.+?)["”]', t)
    if m: t = m.group(1)
    t = re.sub(r"\s*[\(\[][^)\]]*(feat|ft|w/|remix|remaster|ver|live)[^)\]]*[\)\]]", "", t, flags=re.I)
    t = re.sub(r"[-–]\s*[^-–]*Live\s*[-–]?", "", t, flags=re.I)
    t = re.sub(r"[「」]", "", t)
    return re.sub(r"\s+(ft\.|feat\.).*$", "", t, flags=re.I).strip()
def norm(s): return re.sub(r"[\s\W_]+", "", s).lower()
def wikitext(page):
    d = wapi(action="parse", page=page, prop="wikitext", redirects=1)
    try: return d["parse"]["wikitext"]["*"]
    except Exception: return None
def find_page(title, artist):
    q = search_title(title)
    d = wapi(action="query", list="prefixsearch", pssearch=q, pslimit=10)
    hits = [h["title"] for h in (d or {}).get("query", {}).get("prefixsearch", [])]
    if not hits:
        d = wapi(action="query", list="search", srsearch=q, srlimit=10, srwhat="title")
        hits = [h["title"] for h in (d or {}).get("query", {}).get("search", [])]
    def ok(h):
        if norm(q) not in norm(h): return False
        if "/" in h:
            suf = norm(h.rsplit("/", 1)[1]); a = norm(artist)
            return bool(suf) and (suf in a or a in suf)
        return True
    hits = [h for h in hits if ok(h)]
    texts = [(h, wikitext(h)) for h in hits]
    texts = [(h, t) for h, t in texts if t and "lyrics table" in t]
    for h, t in texts:
        if norm(artist.split("/")[0]) in norm(t): return h, t
    return texts[0] if texts else (None, None)
CJKRE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
def clean(s):
    s = re.sub(r"\{\{\s*shared\s*\}\}", "", s, flags=re.I)
    s = re.sub(r"\{\{[^{}]*\}\}", "", s)
    s = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", s)
    s = re.sub(r"<br\s*/?>", " ", s, flags=re.I)
    return re.sub(r"<[^>]+>", "", s).replace("'''", "").replace("''", "").strip()
def parse_lyrics(txt):
    m = re.search(r"\{\|[^\n]*lyrics table[^\n]*\n(.*?)\n\|\}", txt, flags=re.S)
    if not m: return None
    out = []
    for row in re.split(r"\n\|-[^\n]*", "\n" + m.group(1)):
        lines = [l for l in row.strip("\n").split("\n") if l.startswith("|") and not l.startswith("|+")]
        if not lines: continue
        cells = [c for l in lines for c in l[1:].split("||")]
        if len(cells) == 1 and re.fullmatch(r"\s*<br\s*/?>\s*", cells[0]):
            out.append(("", "", "")); continue
        shared = bool(re.search(r"\{\{\s*shared\s*\}\}", cells[0], flags=re.I))
        cl = [clean(c) for c in cells]
        jp = cl[0]; rom = cl[1] if len(cl) > 1 else jp; en = cl[2] if len(cl) > 2 else ""
        if shared: rom = en = jp
        out.append((jp, rom, en))
    while out and out[-1] == ("", "", ""): out.pop()
    return out
TS = re.compile(r"^\[(\d+:\d+(?:\.\d+)?)\]\s?(.*)$")
def make_lrc(synced, rows=None):
    items = []
    for l in synced.split("\n"):
        m = TS.match(l.strip())
        if m: items.append((m.group(1), m.group(2).strip()))
    texts = [t for _, t in items if t]
    pairs = None
    rr = [r for r in (rows or []) if r[0]]
    if rr and len(rr) == len(texts):
        same = sum(norm(a) == norm(r[0]) for a, r in zip(texts, rr))
        if same >= 0.8 * len(rr): pairs = iter(rr)
    out = []
    for ts, t in items:
        if not t: out.append(f"[{ts}]"); continue
        out.append(f"[{ts}]{t}")
        rom = ""
        if pairs is not None:
            r = next(pairs); rom = r[1] if r[1] and r[1] != r[0] else ""
        elif CJKRE.search(t) and KKS:
            rom = " ".join(i["hepburn"] for i in KKS.convert(t) if i.get("hepburn"))
        if rom and norm(rom) != norm(t): out.append(f"[{ts}]{rom}")
    return "\n".join(out)
def pick_mode(wt, rows):
    m = re.search(r"\|\s*language\s*=\s*([^\n|}]*)", wt or "", flags=re.I)
    lang = (m.group(1).lower() if m else "")
    if "japan" in lang: return "both"
    if "english" in lang: return "latin"
    cj = sum(bool(CJKRE.search(r[0])) for r in rows if r[0])
    return "both" if rows and cj >= 0.4 * max(1, sum(1 for r in rows if r[0])) else "latin"
def add_romaji(text):
    if not KKS: return text, False
    out = []; used = False
    for line in text.split("\n"):
        out.append(line)
        if CJKRE.search(line):
            r = " ".join(i["hepburn"] for i in KKS.convert(line) if i.get("hepburn"))
            if r.strip() and r.strip() != line.strip(): out.append(r); used = True
    return "\n".join(out), used
def render(rows, MODE=MODE):
    if MODE == "latin":
        out = []
        for r in rows:
            if not r[0]: out.append(""); continue
            c = [x for x in r if x and not CJKRE.search(x)]
            out.append(c[0] if c else r[0])
        return "\n".join(out)
    if MODE == "both":
        L = []
        for r in rows:
            if not r[0]: L.append("")
            else:
                L.append(r[0])
                if r[1] and r[1] != r[0]: L.append(r[1])
        return "\n".join(L)
    i = {"jp": 0, "rom": 1, "en": 2}[MODE]
    return "\n".join(((r[i] or r[0]) if r[0] else "") for r in rows)
def noaccent(s): return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")
def lrclib(title, artist, dur):
    st = search_title(title)
    arts = [artist, artist.split("/")[0].strip()]
    for a in arts:
        for t in dict.fromkeys([title, st, noaccent(st)]):
            hit = lrc("/api/get", track_name=t, artist_name=a, duration=dur)
            if hit and (hit.get("plainLyrics") or hit.get("syncedLyrics")): return hit
    a0 = arts[1]
    for q in dict.fromkeys([f"{st} {a0}", f"{noaccent(st)} {a0}", st, noaccent(st)]):
        best = None
        for r in lrc("/api/search", q=q) or []:
            if not (r.get("plainLyrics") or r.get("syncedLyrics")): continue
            diff = abs((r.get("duration") or 0) - dur)
            if diff <= 4 and (best is None or diff < best[0]): best = (diff, r)
        if best: return best[1]
        time.sleep(0.3)
    return None
def fix_name(name):
    if name.isascii(): return name
    try: return name.encode("cp437").decode("utf-8")
    except UnicodeEncodeError: return name
    except UnicodeDecodeError:
        t = name.encode("cp437", errors="ignore").decode("utf-8", errors="ignore")
        return t if CJKRE.search(t) and not CJKRE.search(name) else name
def fix_all_names():
    n = 0
    for d in (".", "lyrics", "with_lyrics"):
        if not os.path.isdir(d): continue
        for f in sorted(os.listdir(d)):
            if not f.lower().endswith((".m4a", ".txt", ".lrc")): continue
            new = fix_name(f)
            if new == f or os.path.exists(os.path.join(d, new)): continue
            os.rename(os.path.join(d, f), os.path.join(d, new)); n += 1
    if n: print(f"Repaired {n} scrambled filenames.")
def fmt_ts(t): return "[%02d:%05.2f]" % (int(t // 60), t - 60 * int(t // 60))
def align_lines(path, lines, lang):
    global _MODEL
    import stable_whisper
    if _MODEL is None: _MODEL = stable_whisper.load_model(MODEL_NAME)
    res = _MODEL.align(path, "\n".join(lines), language=lang)
    words = [w for seg in res.segments for w in seg.words]
    if not words: return None
    pos, starts = 0, []
    for w in words:
        starts.append((pos, w.start)); pos += len(re.sub(r"\s+", "", w.word))
    total = sum(len(re.sub(r"\s+", "", l)) for l in lines)
    if total == 0 or abs(pos - total) > 0.15 * total: return None
    out, off, last = [], 0, 0.0
    for ln in lines:
        t = next((st for p, st in starts if p >= off), words[-1].start)
        last = max(last, t); out.append(last); off += len(re.sub(r"\s+", "", ln))
    return out
def try_sync(f, title, artist, rows, md, h):
    global SYNC
    try: import stable_whisper
    except Exception:
        SYNC = False
        return "sync skipped (run once: pip install stable-ts)"
    if rows is None and not NO_WIKI:
        page, wt2 = find_page(title, artist)
        rows = parse_lyrics(wt2) if wt2 else None
        md = pick_mode(wt2, rows) if rows else None
    pr = None
    if rows:
        pr = [r for r in rows if r[0]]
        lines = [next((x for x in r if x and not CJKRE.search(x)), r[0]) for r in pr] if md == "latin" else [r[0] for r in pr]
    elif h and h.get("plainLyrics"):
        lines = [l.strip() for l in h["plainLyrics"].split("\n") if l.strip()]
    else: return "no text to sync"
    letters = re.sub(r"\W", "", "".join(lines))
    lang = "ja" if len(re.findall(r"[\u3040-\u30ff]", letters)) > 0.05 * max(1, len(letters)) else "en"
    try: times = align_lines(f, lines, lang)
    except Exception as e: return "sync failed: " + str(e)[:60]
    if not times: return "sync failed (text did not line up)"
    out = []
    for i, (ln, t) in enumerate(zip(lines, times)):
        out.append(fmt_ts(t) + ln); rom = ""
        if pr is not None and md == "both": r = pr[i]; rom = r[1] if r[1] and r[1] != r[0] else ""
        elif CJKRE.search(ln) and KKS: rom = " ".join(x["hepburn"] for x in KKS.convert(ln) if x.get("hepburn"))
        if rom and norm(rom) != norm(ln): out.append(fmt_ts(t) + rom)
    open(os.path.splitext(os.path.join("lyrics", f))[0] + ".lrc", "w", encoding="utf-8").write("\n".join(out))
    return "aligned .lrc (ESTIMATED timing, check it)"
def tags(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:format_tags=title,artist",
                            "-of", "json", path], capture_output=True, text=True, encoding="utf-8")
        f = json.loads(r.stdout)["format"]; t = {k.lower(): v for k, v in f.get("tags", {}).items()}
        return t.get("title", ""), t.get("artist", ""), int(float(f.get("duration", 0)))
    except Exception: return "", "", 0

if not shutil.which("ffprobe"):
    sys.exit("ffprobe/ffmpeg not found. Install ffmpeg first (winget install ffmpeg), then reopen PowerShell.")
fix_all_names()
files = sorted(glob.glob("*.m4a"))
if not files: sys.exit("No .m4a files in this folder. cd into your music folder first.")
os.makedirs("lyrics", exist_ok=True)
if not NO_EMBED: os.makedirs("with_lyrics", exist_ok=True)
report = []
for n, f in enumerate(files, 1):
    title, artist, dur = tags(f)
    txt_path = os.path.join("lyrics", f + ".txt")
    src = ""; parsed = None; hit = None; md = None
    redo = REDO_ALL or any((r[1:] == title.lower()) if r.startswith("=") else (r in title.lower()) for r in REDO)
    if os.path.exists(txt_path) and not redo: src = "already had lyrics"
    else:
        page, wt = find_page(title, artist) if (title and not NO_WIKI) else (None, None)
        parsed = parse_lyrics(wt) if wt else None
        if parsed:
            md = pick_mode(wt, parsed) if MODE == "free" else MODE
            open(txt_path, "w", encoding="utf-8").write(render(parsed, md)); src = "wiki: " + page + (" [" + md + "]" if MODE == "free" else "")
        else:
            hit = lrclib(title, artist, dur) if title else None
            if hit:
                plain = hit.get("plainLyrics") or re.sub(r"^\[[^\]]*\]\s?", "", hit["syncedLyrics"], flags=re.M)
                if MODE == "free" and CJKRE.search(plain):
                    plain, did = add_romaji(plain)
                else: did = False
                open(txt_path, "w", encoding="utf-8").write(plain)
                if hit.get("syncedLyrics") and MODE != "free": open(os.path.splitext(os.path.join("lyrics", f))[0] + ".lrc", "w", encoding="utf-8").write(hit["syncedLyrics"])
                src = "LRCLIB" + (" + auto-romaji" if did else (" (Japanese only: pip install pykakasi for romaji)" if MODE == "free" and CJKRE.search(plain) else ""))
    status = src or "NOT FOUND"
    if MODE == "free" and src and title:
        lrc_path = os.path.splitext(os.path.join("lyrics", f))[0] + ".lrc"
        if redo or not os.path.exists(lrc_path):
            h = hit if (hit and hit.get("syncedLyrics")) else lrclib(title, artist, dur)
            if h and h.get("syncedLyrics"):
                open(lrc_path, "w", encoding="utf-8").write(make_lrc(h["syncedLyrics"], parsed)); status += " | synced .lrc"
            else:
                status += " | no synced version"
                if SYNC: status += " | " + try_sync(f, title, artist, parsed, md, h)
    if src and not NO_EMBED:
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", f, "-map", "0", "-c", "copy", "-map_metadata", "0",
                            "-metadata", "lyrics=" + open(txt_path, encoding="utf-8").read(), "-f", "ipod",
                            os.path.join("with_lyrics", f)], capture_output=True, text=True, encoding="utf-8", errors="replace")
        status += " | embedded" if r.returncode == 0 else " | EMBED FAILED"
    print(f"{n:02d}/{len(files)} {status}: {title or f}")
    report.append([f, title, artist, status]); time.sleep(0.4)
with open("lyrics_report.csv", "w", newline="", encoding="utf-8-sig") as fh:
    csv.writer(fh).writerows([["file", "title", "artist", "status"]] + report)
print("\nDone. Report: lyrics_report.csv" + ("" if NO_EMBED else "   Songs with lyrics: with_lyrics\\"))

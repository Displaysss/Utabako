import sys
import types


class ID3NoHeaderError(Exception):
    pass


STORE: dict = {}


class Frame:
    FrameID = ""

    def __init__(self, **kw):
        self.__dict__.update(kw)

    @property
    def HashKey(self):
        return self.FrameID


def _frame(name, hashattrs=()):
    def hk(self):
        return ":".join([name] + [str(getattr(self, a)) for a in hashattrs])

    return type(name, (Frame,), {"FrameID": name, "HashKey": property(hk)})


TIT2, TPE1, TPE2, TALB, TRCK, TDRC, TYER = (_frame(n) for n in ("TIT2", "TPE1", "TPE2", "TALB", "TRCK", "TDRC", "TYER"))
TSSE = _frame("TSSE")
APIC = _frame("APIC", ("desc",))
USLT = _frame("USLT", ("desc", "lang"))
SYLT = _frame("SYLT", ("desc", "lang"))


class ID3:
    def __init__(self, path=None):
        self.frames = []
        self.version = (2, 3, 0)
        if path is not None:
            if str(path) not in STORE:
                raise ID3NoHeaderError("no tag")
            self.frames = list(STORE[str(path)]["frames"])
            self.version = STORE[str(path)]["version"]

    def getall(self, key):
        return [f for f in self.frames if f.FrameID == key or f.HashKey == key]

    def delall(self, key):
        self.frames = [f for f in self.frames if not (f.FrameID == key or f.HashKey == key)]

    def add(self, frame):
        self.frames = [f for f in self.frames if f.HashKey != frame.HashKey] + [frame]

    def save(self, path, v1=1, v2_version=4):
        frames = []
        for f in self.frames:
            if v2_version == 3 and f.FrameID == "TDRC":
                f = TYER(encoding=f.encoding, text=[str(f.text[0])[:4]])
            frames.append(f)
        STORE[str(path)] = {"frames": frames, "version": (2, v2_version, 0)}


class _Info:
    length = 213.5


class MP3:
    def __init__(self, path):
        self.info = _Info()


class _MP4Info:
    length = 190.25
    codec = "mp4a.40.2"


class MP4Cover(bytes):
    FORMAT_JPEG, FORMAT_PNG = 13, 14

    def __new__(cls, data, imageformat=13):
        obj = super().__new__(cls, data)
        obj.imageformat = imageformat
        return obj


class MP4:

    def __init__(self, path):
        if str(path) not in STORE_TAGS:
            raise ValueError("not a MP4 file")
        self.path = str(path)
        self.tags = STORE_TAGS[self.path]["tags"]
        self.info = _MP4Info()

    def add_tags(self):
        self.tags = {}

    def save(self):
        STORE_TAGS[self.path]["tags"] = self.tags


class _FlacInfo:
    length = 201.5


class _FlacPicture:
    def __init__(self):
        self.type = self.width = self.height = self.depth = 0
        self.mime = self.desc = ""
        self.data = b""


class _VComment(dict):

    def _k(self, key):
        return next((k for k in self if k.lower() == key.lower()), key)

    def __contains__(self, key):
        return super().__contains__(self._k(key))

    def __getitem__(self, key):
        return super().__getitem__(self._k(key))

    def __setitem__(self, key, value):
        super().__setitem__(self._k(key), value)

    def __delitem__(self, key):
        super().__delitem__(self._k(key))

    def get(self, key, default=None):
        return super().get(self._k(key), default)


class FLAC:
    def __init__(self, path):
        if str(path) not in STORE_TAGS:
            raise ValueError("not a FLAC file")
        self.path = str(path)
        entry = STORE_TAGS[self.path]
        self.tags = entry["tags"]
        self.pictures = list(entry["pictures"])
        self.info = _FlacInfo()

    def add_tags(self):
        self.tags = _VComment()

    def clear_pictures(self):
        self.pictures = []

    def add_picture(self, p):
        self.pictures.append(p)

    def save(self):
        STORE_TAGS[self.path].update(tags=self.tags, pictures=list(self.pictures))


STORE_TAGS: dict = {}


def install():
    STORE.clear()
    STORE_TAGS.clear()
    mutagen = types.ModuleType("mutagen")
    id3 = types.ModuleType("mutagen.id3")
    mp3 = types.ModuleType("mutagen.mp3")
    for name in ("ID3", "ID3NoHeaderError", "TIT2", "TPE1", "TPE2", "TALB", "TRCK", "TDRC", "TYER", "APIC", "USLT", "SYLT"):
        setattr(id3, name, globals()[name])
    mp3.MP3 = MP3
    mp4 = types.ModuleType("mutagen.mp4")
    mp4.MP4, mp4.MP4Cover = MP4, MP4Cover
    flac = types.ModuleType("mutagen.flac")
    flac.FLAC, flac.Picture = FLAC, _FlacPicture
    mutagen.id3, mutagen.mp3, mutagen.mp4, mutagen.flac = id3, mp3, mp4, flac
    names = ("mutagen", "mutagen.id3", "mutagen.mp3", "mutagen.mp4", "mutagen.flac")
    saved = {k: sys.modules.get(k) for k in names}
    sys.modules.update({"mutagen": mutagen, "mutagen.id3": id3, "mutagen.mp3": mp3, "mutagen.mp4": mp4, "mutagen.flac": flac})
    return saved


def uninstall(saved):
    for k, v in saved.items():
        if v is None:
            sys.modules.pop(k, None)
        else:
            sys.modules[k] = v

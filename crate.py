#!/usr/bin/env python3
# crate is free software: GPL-3.0-or-later. See the LICENSE file.
"""crate - audit and tidy a DJ music library (works alongside Serato / Rekordbox).

Setup:   pip install mutagen av numpy   (av reads the audio for loudness and the other checks)
Usage:   python crate.py scan ~/Music/DJ
         python crate.py report --min-kbps 256 --csv library.csv
         python crate.py loudness
         python crate.py dupes                 # preview only
         python crate.py dupes --apply         # moves extras to ./_dupes (never deletes)
         python crate.py tag song.mp3 --set genre="House" --set bpm=124
"""
import argparse
import csv
import difflib
import functools
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import statistics
import struct
import subprocess
import sys
import time
import types
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath, PureWindowsPath

import mutagen
from mutagen.easyid3 import EasyID3

EXTS = {".mp3", ".flac", ".wav", ".aiff", ".aif", ".m4a", ".aac", ".ogg"}
LOSSLESS = {".flac", ".wav", ".aiff", ".aif"}
APP_NAME = "crate"
PREVIOUS_APP_NAME = "crate"          # the data folder's name in the last builds
LEGACY_APP_NAME = "DJ Library Organizer"      # what the packaged app's data folder was called before the rename
VERSION = "1.2.1"
BUILD = "2026-11-30 c"                      # changes with every update, so you can tell which files you are running
USER_AGENT = f"crate/{VERSION} (personal DJ library tool)"      # how the app introduces itself to online services


def is_frozen():
    """True when running as a packaged program (.exe / .app) rather than as a script."""
    return bool(getattr(sys, "frozen", False))


def app_dir():
    """Folder of the running program: the .exe, or this script."""
    return Path(sys.executable).resolve().parent if is_frozen() else Path(__file__).resolve().parent


def resource_path(name):
    """A file shipped inside the program (works from source and from a packaged app)."""
    return Path(getattr(sys, "_MEIPASS", app_dir())) / name


def data_dir():
    """Where your library database, settings, word list and error log live.

    A per-user folder, for the packaged app and for running from source, so it works
    wherever the program is started from. The environment variable CRATE_HOME overrides both.
    """
    env = os.environ.get("CRATE_HOME")
    if env:
        d = Path(env)
    else:
        if sys.platform.startswith("win"):
            base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
        elif sys.platform == "darwin":
            base = Path.home() / "Library" / "Application Support"
        else:
            base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
        d = base / APP_NAME                            # the same place for the packaged app and for running from source,
        if not d.exists():                             # so a new version unpacked somewhere else still finds your library
            for old in (base / PREVIOUS_APP_NAME, base / LEGACY_APP_NAME):
                if old.exists():                       # the app was renamed: carry your library over, never lose it
                    try:
                        old.rename(d)
                    except OSError:
                        d = old                        # could not move it (in use?): keep using it where it is
                    break
        if d == base / APP_NAME:
            _adopt_old_library(d)
    d.mkdir(parents=True, exist_ok=True)
    return d


MY_FILES = ("djlib.db", "djlib_settings.json", "genres.txt", "explicit_words.txt")
_ADOPT_DONE = []


def _track_count(db_file):
    """How many tracks a library file holds (0 if it is empty or not a library)."""
    try:
        con = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
        try:
            return int(con.execute("SELECT COUNT(*) FROM tracks").fetchone()[0])
        finally:
            con.close()
    except Exception:
        return 0


def _adopt_old_library(d):
    """A library kept next to an earlier copy of the program (how running from source used to work): copy it, with its
    settings and word lists, into the data folder, when the data folder has no library yet or only an empty one. Looks
    beside the program, in the folders around it and in Desktop, Documents and Downloads; the biggest library wins.
    Done once per start, and never again once it has happened (a .adopted note is left in the data folder)."""
    if _ADOPT_DONE or (d / ".adopted").exists():
        return
    _ADOPT_DONE.append(1)
    try:
        mine = d / "djlib.db"
        if mine.exists() and _track_count(mine) > 0:
            return
        here = Path(__file__).resolve().parent
        spots = [here, Path.cwd(), here.parent]
        roots = [here.parent, here] + [Path.home() / n for n in ("Desktop", "Documents", "Downloads")]
        for base in roots:
            try:
                kids = [p for p in base.iterdir() if p.is_dir()]
            except OSError:
                continue
            spots += kids
            if base.parent == Path.home():                  # Desktop and the like: one level further down as well
                for k in kids[:60]:
                    try:
                        spots += [p for p in k.iterdir() if p.is_dir()]
                    except OSError:
                        pass
        best, best_n = None, 0
        for p in spots:
            f = p / "djlib.db"
            if f.is_file() and f.resolve() != mine.resolve():
                n = _track_count(f)
                if n > best_n:
                    best, best_n = p, n
        if best is None:
            return
        d.mkdir(parents=True, exist_ok=True)
        for name in MY_FILES:
            src, dst = best / name, d / name
            if not src.is_file():
                continue
            if dst.exists():
                if name not in ("djlib.db", "djlib_settings.json"):
                    continue
                try:
                    shutil.copy2(dst, str(dst) + ".before-adopt")      # never throw anything away
                except OSError:
                    pass
            shutil.copy2(src, dst)
        (d / ".adopted").write_text(f"Library copied from {best}\n")
    except Exception:
        pass


def db_path():
    """The library database. A database made earlier (next to the program or in the folder it was started
    from) is adopted the first time, so switching to the packaged app keeps your loudness data."""
    p = data_dir() / "djlib.db"
    if not p.exists() and not os.environ.get("CRATE_HOME"):
        for old in (app_dir() / "djlib.db", Path.cwd() / "djlib.db"):
            if old != p and old.exists():
                try:
                    shutil.copy2(old, p)
                except OSError:
                    pass
                break
    return p


def log_path():
    return data_dir() / "djlib_error.log"


def find_tool(name):
    """Path to ffmpeg / ffplay / fpcalc, or None. Looks on the PATH, next to the program, in a 'tools'
    folder beside it, and (for Mac apps, which do not inherit your shell PATH) in the usual Homebrew folders."""
    exe = name + (".exe" if sys.platform.startswith("win") else "")
    found = shutil.which(name)
    if found:
        return found
    folders = [app_dir(), app_dir() / "tools", Path(getattr(sys, "_MEIPASS", app_dir()))]
    if not sys.platform.startswith("win"):
        folders += [Path("/opt/homebrew/bin"), Path("/usr/local/bin"), Path("/usr/bin")]
    for d in folders:
        cand = d / exe
        if cand.is_file():
            return str(cand)
    return None


# ---- reading audio
# PyAV (the ffmpeg libraries, built into the app) decodes every file inside the program, so nothing has to be installed.
# The separate ffmpeg program is only a fallback, used when PyAV is missing or cannot read a particular file.
def pyav():
    """The av module, or None when it is not installed."""
    try:
        import av
        return av
    except ImportError:
        return None


def pyav_version():
    av = pyav()
    return getattr(av, "__version__", "?") if av else None


def can_decode():
    """Can the app read audio at all (PyAV, or the ffmpeg program as a fallback)?"""
    return pyav() is not None or find_tool("ffmpeg") is not None


def iter_pcm(path, rate, channels=1, start=0.0, stop=None):
    """Decode a file with PyAV and yield float32 numpy blocks, shape (frames, channels), resampled to `rate`, starting
    `start` seconds in. stop() returning True ends it early. Raises if the file cannot be read."""
    av = pyav()
    if av is None:
        raise RuntimeError("PyAV is not installed")
    with av.open(str(path)) as c:
        if not c.streams.audio:
            raise RuntimeError("the file has no audio")
        s = c.streams.audio[0]
        if start > 0 and s.time_base:
            try:
                c.seek(int(start / s.time_base), stream=s)     # lands on the packet at or before `start`
            except Exception:
                pass                                           # not seekable: decode from the top and skip ahead
        rs = av.AudioResampler(format="flt", layout="mono" if channels == 1 else "stereo", rate=rate)
        skip = None

        def blocks(frames):
            nonlocal skip
            for out in frames:
                a = out.to_ndarray().reshape(-1, channels)
                if skip:
                    cut = min(skip, len(a))
                    a, skip = a[cut:], skip - cut
                if len(a):
                    yield a

        for frame in c.decode(s):
            if stop is not None and stop():
                return
            if skip is None:                                   # how much of the first frames lies before `start`
                t = frame.time if frame.time is not None else 0.0
                skip = max(0, int(round((start - t) * rate)))
            yield from blocks(rs.resample(frame))
        yield from blocks(rs.resample(None))                   # what the resampler still holds


def decode_pcm(path, rate, channels=1, start=0.0, seconds=None):
    """The audio as one float32 numpy array: shape (n,) for mono, (n, channels) otherwise. seconds limits the length."""
    import numpy as np
    want = int(seconds * rate) if seconds else None
    chunks, got = [], 0
    for a in iter_pcm(path, rate, channels, start, stop=lambda: want is not None and got >= want):
        if want is not None:
            a = a[: want - got]
        chunks.append(a)
        got += len(a)
    a = np.concatenate(chunks) if chunks else np.zeros((0, channels), np.float32)
    return a[:, 0] if channels == 1 else a


def loudness_pyav(path):
    """(integrated LUFS, true peak dBFS), measured by ffmpeg's own EBU R128 filter running inside PyAV, so the numbers
    are the same as the ffmpeg program gives. Raises if the file cannot be read."""
    av = pyav()
    if av is None:
        raise RuntimeError("PyAV is not installed")
    found = {"I": None, "tp": 0.0}
    with av.open(str(path)) as c:
        s = c.streams.audio[0]
        g = av.filter.Graph()
        src = g.add_abuffer(template=s)
        eb = g.add("ebur128", "peak=true:metadata=1")
        sink = g.add("abuffersink")
        src.link_to(eb)
        eb.link_to(sink)
        g.configure()

        def drain():
            while True:
                try:
                    f = g.pull()
                except (av.BlockingIOError, av.EOFError):
                    return
                md = f.metadata
                if "lavfi.r128.I" in md:
                    found["I"] = float(md["lavfi.r128.I"])
                for k, v in md.items():
                    if k.startswith("lavfi.r128.true_peaks_ch"):
                        found["tp"] = max(found["tp"], float(v))

        for frame in c.decode(s):
            g.push(frame)
            drain()
        g.push(None)
        drain()
    if found["I"] is None:
        raise RuntimeError("no loudness was measured")
    tp = round(20 * math.log10(found["tp"]), 1) if found["tp"] > 0 else None
    return round(found["I"], 1), tp


COLS ="path ext size bitrate sample_rate duration artist title album genre bpm song_key grouping comment".split()

EasyID3.RegisterTextKey("grouping", "TIT1")  # lets you tag with --set grouping=...
EasyID3.RegisterTextKey("initialkey", "TKEY")  # the musical key Serato / Mixed In Key store in MP3s


def _comment_frames(id3):
    """The ordinary comment frames of an MP3's tags (COMM with no description). Others, like iTunes' gapless and volume
    notes (COMM frames with a description), are left alone."""
    return [k for k, f in id3.items() if k.startswith("COMM") and not getattr(f, "desc", "")]


def _comment_get(id3, key):
    for k in _comment_frames(id3):
        text = [str(t) for t in id3[k].text]
        if text:
            return text
    return []


def _comment_set(id3, key, value):
    from mutagen.id3 import COMM
    for k in _comment_frames(id3):
        del id3[k]
    text = [v for v in value if v] if isinstance(value, (list, tuple)) else ([value] if value else [])
    if text:
        id3.add(COMM(encoding=3, lang="eng", desc="", text=text))


def _comment_delete(id3, key):
    for k in _comment_frames(id3):
        del id3[k]


EasyID3.RegisterKey("comment", _comment_get, _comment_set, _comment_delete)    # the Comment box in Serato and Rekordbox
try:  # the same key in M4A files (a freeform "initialkey" atom)
    from mutagen.easymp4 import EasyMP4Tags
    EasyMP4Tags.RegisterFreeformKey("initialkey", "initialkey")
except Exception:
    pass


def db():
    con = sqlite3.connect(str(db_path()))
    con.row_factory = sqlite3.Row
    con.execute(
        """CREATE TABLE IF NOT EXISTS tracks(
        path TEXT PRIMARY KEY, ext TEXT, size INTEGER, bitrate INTEGER,
        sample_rate INTEGER, duration REAL, artist TEXT, title TEXT,
        album TEXT, genre TEXT, bpm TEXT, lufs REAL, true_peak REAL)"""
    )
    have = {r[1] for r in con.execute("PRAGMA table_info(tracks)")}
    for name, kind in (("song_key", "TEXT"), ("content", "TEXT"), ("content_src", "TEXT"),
                       ("explicit_hits", "INTEGER"), ("explicit_words", "TEXT"),
                       ("grouping", "TEXT"), ("comment", "TEXT"), ("favorite", "INTEGER DEFAULT 0"),
                       ("freq_low", "INTEGER"), ("freq_high", "INTEGER"), ("reviewed", "INTEGER DEFAULT 0")):
        if name not in have:
            con.execute(f"ALTER TABLE tracks ADD COLUMN {name} {kind}")
    ensure_playlist_tables(con)
    ensure_fingerprint_table(con)
    ensure_kv_table(con)
    # An earlier version wrote "Unknown (audio failed)" over a track's Content whenever listening failed, whatever the
    # reason. That says nothing true about the track, so it goes back to "not checked".
    con.execute("UPDATE tracks SET content=NULL, content_src=NULL, explicit_hits=NULL, explicit_words=NULL "
                "WHERE content_src='audio failed'")
    # Frequency ranges worked out by an older method of analysis are thrown away so they get measured again.
    try:
        if con.execute("PRAGMA user_version").fetchone()[0] < SPEC_VERSION:
            con.execute("UPDATE tracks SET freq_low=NULL, freq_high=NULL")
            con.execute(f"PRAGMA user_version={SPEC_VERSION}")
    except sqlite3.Error:
        pass
    con.commit()
    return con


# ---------------------------------------------------------------- scan
ID3_FRAMES = {"artist": "TPE1", "title": "TIT2", "album": "TALB",
              "genre": "TCON", "bpm": "TBPM", "grouping": "TIT1", "initialkey": "TKEY", "comment": "COMM"}
RAW_ID3 = {".wav", ".aiff", ".aif"}  # mutagen has no "easy" tag interface for these


def _raw_comment(tags):
    """The comment of a WAV / AIFF file's ID3 tags (the frame with no description)."""
    for fr in tags.getall("COMM"):
        if not getattr(fr, "desc", "") and fr.text:
            return str(fr.text[0])
    return ""


def read_one(p):
    raw = p.suffix.lower() in RAW_ID3
    try:
        f = mutagen.File(p, easy=not raw)
    except Exception:
        f = None
    tags = getattr(f, "tags", None) or {}

    def g(k):
        try:
            if raw:
                if k == "comment":
                    return _raw_comment(tags)
                fr = tags.get(ID3_FRAMES[k])
                return str(fr.text[0]) if fr is not None and fr.text else ""
            v = tags.get(k)
        except Exception:
            return ""
        return v[0] if v else ""

    info = getattr(f, "info", None)
    return (
        str(p), p.suffix.lower(), p.stat().st_size,
        (getattr(info, "bitrate", 0) or 0) // 1000,
        getattr(info, "sample_rate", 0) or 0,
        getattr(info, "length", 0) or 0,
        g("artist"), g("title"), g("album"), g("genre"), g("bpm"), g("initialkey") or g("key"), g("grouping"), g("comment"),
    )


def read_extra(path):
    """Just the Grouping and Comment tags of one file: {'grouping': text, 'comment': text} ('' when it has none)."""
    p = Path(path)
    raw = p.suffix.lower() in RAW_ID3
    out = {"grouping": "", "comment": ""}
    try:
        f = mutagen.File(p, easy=not raw)
        tags = getattr(f, "tags", None) or {}
        if raw:
            fr = tags.get(ID3_FRAMES["grouping"])
            out["grouping"] = str(fr.text[0]) if fr is not None and fr.text else ""
            out["comment"] = _raw_comment(tags)
        else:
            for k in out:
                try:
                    v = tags.get(k)
                except Exception:
                    v = None
                out[k] = v[0] if v else ""
    except Exception:
        pass
    return out


def read_grouping(path):
    return read_extra(path)["grouping"]


def write_tags(path, changes):
    """Write {field: value} to a file. Fields: artist, title, album, genre, bpm, grouping."""
    if Path(path).suffix.lower() in RAW_ID3:
        from mutagen import id3
        f = mutagen.File(path)
        if f is None:
            raise ValueError("unreadable file")
        if f.tags is None:
            f.add_tags()
        for k, v in changes.items():
            if k not in ID3_FRAMES:
                raise ValueError(f"unsupported field: {k}")
            if k == "comment":
                for fr in f.tags.getall("COMM"):
                    if not getattr(fr, "desc", ""):
                        f.tags.delall(fr.HashKey)
                if v:
                    f.tags.add(id3.COMM(encoding=3, lang="eng", desc="", text=[v]))
                continue
            if v == "":                                  # an emptied box clears the tag
                f.tags.delall(ID3_FRAMES[k])
                continue
            f.tags.add(getattr(id3, ID3_FRAMES[k])(encoding=3, text=[v]))
        f.save()
    else:
        f = mutagen.File(path, easy=True)
        if f is None:
            raise ValueError("unreadable file")
        if f.tags is None:
            f.add_tags()
        for k, v in changes.items():
            if v == "":                                  # an emptied box clears the tag
                try:
                    del f[k]
                except (KeyError, ValueError):
                    pass
            else:
                f[k] = v
        f.save()


# ---- loudness stored in the file's own tags, so a rescan (or a new database) gets it back
LOUD_ID3 = {".mp3", ".wav", ".aiff", ".aif"}
LOUD_MP4 = {".m4a", ".mp4"}
LOUD_VORBIS = {".flac", ".ogg", ".opus"}
RG_REFERENCE = -18.0          # ReplayGain 2.0 reference level, in LUFS


def can_tag_loudness(path):
    return Path(path).suffix.lower() in (LOUD_ID3 | LOUD_MP4 | LOUD_VORBIS)


def write_loudness_tags(path, lufs, true_peak=None):
    """Save the measured loudness inside the file: exact values in 'LUFS' and 'TRUE_PEAK_DBFS' tags (which this app reads
    back when you rescan), plus the standard ReplayGain track gain and peak (which other players understand). The audio
    itself is not changed."""
    ext = Path(path).suffix.lower()
    vals = {"LUFS": f"{lufs:.2f}", "REPLAYGAIN_TRACK_GAIN": f"{RG_REFERENCE - lufs:+.2f} dB"}
    if true_peak is not None:
        vals["TRUE_PEAK_DBFS"] = f"{true_peak:.2f}"
        vals["REPLAYGAIN_TRACK_PEAK"] = f"{10 ** (true_peak / 20):.6f}"
    f = mutagen.File(path)
    if f is None:
        raise ValueError("unreadable file")
    if ext in LOUD_ID3:
        from mutagen.id3 import TXXX
        if f.tags is None:
            f.add_tags()
        for k, v in vals.items():
            f.tags.delall("TXXX:" + k)
            f.tags.add(TXXX(encoding=3, desc=k, text=[v]))
    elif ext in LOUD_MP4:
        from mutagen.mp4 import MP4FreeForm
        if f.tags is None:
            f.add_tags()
        for k, v in vals.items():
            f.tags["----:com.apple.iTunes:" + k] = [MP4FreeForm(v.encode("utf-8"))]
    elif ext in LOUD_VORBIS:
        if f.tags is None:
            f.add_tags()
        for k, v in vals.items():
            f.tags[k] = [v]
    else:
        raise ValueError("this file type cannot hold loudness tags")
    f.save()


def read_loudness_tags(path):
    """(lufs, true_peak) from the tags written by write_loudness_tags, else (None, None)."""
    ext = Path(path).suffix.lower()
    try:
        f = mutagen.File(path)
        tags = getattr(f, "tags", None)
        if not tags:
            return None, None

        def get(key):
            try:
                if ext in LOUD_ID3:
                    fr = tags.getall("TXXX:" + key)
                    return str(fr[0].text[0]) if fr and fr[0].text else None
                if ext in LOUD_MP4:
                    v = tags.get("----:com.apple.iTunes:" + key)
                    return bytes(v[0]).decode("utf-8", "replace") if v else None
                v = tags.get(key)
                return str(v[0]) if v else None
            except Exception:
                return None

        def num(x):
            m = re.match(r"\s*(-?\d+(?:\.\d+)?)", x or "")
            return float(m.group(1)) if m else None

        return num(get("LUFS")), num(get("TRUE_PEAK_DBFS"))
    except Exception:
        return None, None


# Leading junk on file names and title tags: track numbers ("19 - ", "01. ", "05-"), disc and track
# numbers ("1-1 - ", "CD2-05 "), BPM ("128 - ") and Camelot keys ("8A - ", "12B - "). A number with no
# separator after it ("4 Raw", "50 Cent", "99 Problems", "1-800-273-8255") is part of the name and is left alone.
PREFIX = re.compile(
    r"^\s*(?:\d{1,3}|(?:1[0-2]|0?[1-9])[AB])"
    r"(?:\s+[-–—]\s+|\s*[.)]\s+|(?<=\d\d)-(?=\S))", re.I)
_PREFIX_SEP = r"(?:\s+[-–—]\s+|\s*[.)]\s+|-(?=\S))"
PREFIXES = [
    re.compile(r"^\s*(?:cd|disc|disk|d)\s*\d{1,2}\s*[-–.]\s*\d{1,2}(?:" + _PREFIX_SEP + r"|\s+(?=\S))", re.I),  # 'CD1-05 - ', 'D2.03 '
    re.compile(r"^\s*\d{1,2}\s*-\s*\d{1,2}" + _PREFIX_SEP),                                  # '1-1 - ', '2-14. ', '1-05-'
    PREFIX,
    re.compile(r"^\s*0\d(?!\d)\s+(?=\S)"),                                                  # '05 Song' (zero-padded: a track number)
]


def _strip_prefixes(s):
    """(text without leading numbers, whether any were removed)."""
    removed = False
    while True:
        for rx in PREFIXES:
            t = rx.sub("", s, count=1)
            if t != s:
                s, removed = t, True
                break
        else:
            return s.strip(), removed


def strip_prefixes(s):
    return _strip_prefixes(s)[0]


def _hyphen_positions(s):
    """Positions of hyphens with no space on either side and outside brackets: 'Madonna-Like A Virgin' -> [7]."""
    out, depth = [], 0
    for i, ch in enumerate(s):
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(0, depth - 1)
        elif ch in "-–—" and depth == 0 and 0 < i < len(s) - 1 and not s[i - 1].isspace() and not s[i + 1].isspace():
            out.append(i)
    return out


def _word_len(s, i, step):
    """Length of the word touching position i on its left (step -1) or right (step +1)."""
    n, j = 0, i + step
    while 0 <= j < len(s) and (s[j].isalnum() or s[j] in "'’."):
        n += 1
        j += step
    return n


def split_artist_title(s, known_artists=None, numbered=False):
    """(artist, title) from a name whose number prefix is already removed; artist is '' if there is none.

    'Artist - Title' (a dash with spaces) is always split. A hyphen with NO spaces ('Madonna-Like A Virgin') is
    only treated as the separator when it is safe to: the name started with a track number (the usual ripped-album
    style '05-Artist-Title', pass numbered=True), or the text before it is an artist already in your library
    (known_artists, normalized). Hyphens inside words stay put: Jay-Z, AC-DC, T-Pain."""
    s = s.strip()
    parts = [x.strip() for x in re.split(r"\s+[-–—]\s+", s) if x.strip()]
    if len(parts) >= 2:
        return parts[0], " - ".join(parts[1:])
    cands = _hyphen_positions(s)
    if not cands:
        return "", s
    known = known_artists or set()
    for i in reversed(cands):                                  # longest artist first: 'Jay-Z-Empire State' -> 'Jay-Z'
        left, right = s[:i].strip(), s[i + 1:].strip()
        if left and right and norm(left) in known:
            return left, right
    if numbered:
        good = [i for i in cands if _word_len(s, i, -1) >= 3 and _word_len(s, i, 1) >= 3]
        i = good[0] if good else (cands[-1] if len(cands) >= 2 and _word_len(s, cands[-1], 1) >= 3 else None)
        if i is not None:
            return s[:i].strip(), s[i + 1:].strip()
    return "", s


_CONTRACTION = re.compile(r"(?<![A-Za-z])([A-Za-z]+)_(ll|ve|re|s|t|m|d)(?![A-Za-z])", re.I)
_SPECIAL_ELISION = re.compile(r"(?<![A-Za-z])(y_all|o_clock|ma_am)(?![A-Za-z])", re.I)
_SUBJECTS = {"i", "you", "he", "she", "we", "they", "it", "who", "that", "there", "what", "here", "let"}


def _contract(m):
    left, suf = m.group(1), m.group(2).lower()
    low = left.lower()
    if suf in ("ll", "ve") or suf == "s":
        ok = True                                              # you_ll, we_ve, it_s, Marvin_s
    elif suf == "t":
        ok = low.endswith("n")                                 # don_t, can_t, ain_t
    elif suf == "m":
        ok = low == "i"                                        # i_m
    elif suf == "re":
        ok = low in _SUBJECTS - {"i", "he", "she", "it", "let"}      # you_re, they_re (not 'Song_Re_Edit')
    else:                                                      # d: i_d, you_d (not 'Vitamin_D')
        ok = low in _SUBJECTS
    return f"{left}'{m.group(2)}" if ok else m.group(0)


def unscore(text):
    """A file name with its underscores turned back into what they stood for. An underscore inside a word's ending is an
    apostrophe (you_ll_be_mine -> you'll be mine, Don_t -> Don't, Marvin_s Room -> Marvin's Room); any other underscore is a
    space (good_day -> good day). Tells them apart by the contractions English really has, so 'Vitamin_D' or 'Part_Two' are
    left as words."""
    text = _SPECIAL_ELISION.sub(lambda m: m.group(1).replace("_", "'"), text or "")
    return _CONTRACTION.sub(_contract, text).replace("_", " ")


def guess_from_filename(path, known_artists=None):
    """Best-effort {'artist','title'} from names like '03 - Artist - Title.mp3', '05-Artist-Title.mp3' or
    '1-1 - Artist - Title.mp3'.

    Splits on ' - ' (also en/em dash), or on a hyphen without spaces when that is safe (see split_artist_title).
    With no separator, the whole name is used as the title and the artist is left out. 'Song - Radio Edit' is a
    title, not an artist and a title.
    """
    raw = Path(path).stem
    m = re.search(r"__((?:[^_]+_)*[^_]+)_$", raw)  # downloader style: 'Title__Intro_Edit_' = 'Title (Intro Edit)'
    if m:
        raw = raw[:m.start()] + " (" + m.group(1) + ")"
    s, numbered = _strip_prefixes(re.sub(r"\s+", " ", unscore(raw)).strip())
    artist, title = split_artist_title(s, known_artists, numbered)
    if artist and VERSION_ONLY.match(title) and not re.fullmatch(r"\s*\(?\d{4}\)?\s*", title):
        artist = ""                                       # (a bare year can be a real title: 'Anne-Marie - 2002')
    if artist:
        return {"artist": artist, "title": clean_title(title)}
    return {"title": clean_title(s)} if s else {}


def _file_has_number(path):
    return _strip_prefixes(re.sub(r"\s+", " ", unscore(Path(path).stem)).strip())[1]


JUNK = re.compile(
    r"\s*[\(\[]\s*(?:official\s+)?(?:(?:music|lyric|lyrics|audio|visuali[sz]er)\s+)*"
    r"(?:video|audio|lyrics?|visuali[sz]er)\s*[\)\]]"
    r"|\s*[\(\[]\s*(?:hd|hq|4k|with lyrics|free download|out now)\s*[\)\]]", re.I)
VERSION_ONLY = re.compile(
    r"^[\s\(\)\[\]]*(?:(?:extended|radio|club|original|dub|instrumental|vip|acoustic|live|"
    r"remix|edit|mix|version|bootleg|rework|flip|remaster(?:ed)?|\d{4})\b[\s\(\)\[\]]*)+$", re.I)


def clean_title(s):
    """Strip download-site junk like (Lyrics) or [Official Video]; keeps (Extended Mix) etc."""
    return re.sub(r"\s+", " ", JUNK.sub("", s)).strip()


def suggest_tags(row, known_artists=None, force=False):
    """Suggest {'artist':..., 'title':...} for a track.

    Normal mode (track missing an artist or title):
      1. No artist, but the title tag looks like 'Artist - Title' (typical of YouTube
         rips): drop any leading track number, then split it, unless the part after
         the dash is only a mix/version name.
      2. Otherwise fall back to the file name. Existing values are only changed in case 1.
    force=True ignores the current tags and guesses from the file name alone.

    known_artists is a set of normalized artist names already in your library. If the
    first part is unknown but the second is a known artist, the order is flipped
    (file names like 'Love Me Like You Do - Ellie Goulding').
    """
    artist, title = row["artist"] or "", row["title"] or ""
    guess = guess_from_filename(row["path"], known_artists)
    out = {}
    if force:
        out = {k: guess[k] for k in ("artist", "title") if guess.get(k)}
    else:
        if not artist:
            stripped, had_number = _strip_prefixes(title)
            a2, t2 = split_artist_title(stripped, known_artists, had_number or _file_has_number(row["path"]))
            if a2 and t2 and not VERSION_ONLY.match(t2):
                out["artist"], out["title"] = a2, clean_title(t2)
            elif guess.get("artist"):
                out["artist"] = guess["artist"]
        if "title" not in out:
            cleaned = strip_prefixes(title)
            if title and cleaned and cleaned != title:
                out["title"] = cleaned          # '19 - Song' -> 'Song'
            elif not title and guess.get("title"):
                out["title"] = guess["title"]
    a, t = out.get("artist"), out.get("title")
    if a and t and known_artists and norm(t) in known_artists and norm(a) not in known_artists:
        out["artist"], out["title"] = t, a
    return {k: v for k, v in out.items() if v and v != (row[k] or "")}


# ------------------------------------------------- clean / explicit content
# Built-in word lists (regex). They are only used when explicit_words.txt, next to this
# file, is missing or has no words. That file replaces them: one word per line,
# "~word" = mild, "!word" = ignore, "*" = any letters (fuck* matches fucking), "#" = comment.
STRONG = [r"\w*f+u+c+k\w*", r"\w*shit\w*", r"bitch\w*", r"cunt\w*", r"dick(?:s|head\w*)?",
          r"cock(?:s|sucker\w*)?", r"pussy|pussies", r"asshole\w*", r"whore\w*", r"slut\w*",
          r"nigg\w*", r"fag(?:s|got\w*)?", r"tits?", r"twat\w*", r"bastard\w*", r"hoes?"]
MILD = [r"damn\w*", r"goddamn\w*", r"hell", r"ass(?:es)?", r"crap\w*", r"piss\w*"]


def words_file():
    """The editable word list: your copy in the data folder, else the one shipped with the program.
    The packaged app copies it into your data folder on first use so you can edit it."""
    mine = data_dir() / "explicit_words.txt"
    if mine.exists():
        return mine
    bundled = resource_path("explicit_words.txt")
    if bundled.exists():
        if is_frozen():
            try:
                shutil.copy2(bundled, mine)
                return mine
            except OSError:
                pass
        return bundled
    return mine


_RES = None

CLEAN_LABEL = r"clean|radio edit|radio version|radio mix|radio cut|censored|edited"
DIRTY_LABEL = r"explicit|dirty|uncensored"


def _pattern(word):
    return re.escape(word).replace(r"\*", r"\w*")


def _word_res():
    global _RES
    if _RES is None:
        strong, mild, ignore = [], [], set()
        wf = words_file()
        if wf.exists():
            for line in wf.read_text(encoding="utf-8").splitlines():
                w = line.split("#", 1)[0].strip().lower()
                if not w:
                    continue
                if w.startswith("!"):
                    ignore.add(w[1:].strip())
                elif w.startswith("~"):
                    mild.append(_pattern(w[1:].strip()))
                else:
                    strong.append(_pattern(w))
        if not strong:  # no usable file: fall back to the built-in lists
            strong, mild = list(STRONG), list(MILD)

        def build(ps):
            if not ps:
                return re.compile(r"(?!)")  # matches nothing
            return re.compile(r"\b(?:" + "|".join(ps) + r")\b", re.I)

        _RES = (build(strong), build(mild), ignore)
    return _RES


def scan_text(text):
    """Return (strong_counts, mild_counts) of flagged words found in text."""
    strong_re, mild_re, ignore = _word_res()
    out = []
    for rx in (strong_re, mild_re):
        c = Counter(m.group(0).lower() for m in rx.finditer(text or ""))
        for w in ignore:
            c.pop(w, None)
        out.append(c)
    return out[0], out[1]


def words_summary(strong, mild):
    parts = []
    if strong:
        parts.append("strong: " + ", ".join(f"{w}×{n}" for w, n in strong.most_common()))
    if mild:
        parts.append("mild: " + ", ".join(f"{w}×{n}" for w, n in mild.most_common()))
    return " | ".join(parts)


def detect_label(*texts):
    """'Clean' or 'Explicit' if a title/file name says so, e.g. '(Clean)', '- Radio Edit'."""
    for t in texts:
        s = unscore(t or "").lower()
        for kind, words in (("Clean", CLEAN_LABEL), ("Explicit", DIRTY_LABEL)):
            if (re.search(rf"[\(\[][^\)\]]*\b(?:{words})\b[^\)\]]*[\)\]]", s)
                    or re.search(rf"(?:\s-\s|\s)(?:{words})(?:\s+(?:version|edit|mix))?\s*$", s)):
                return kind
    return None


def content_class(r):
    """'clean', 'explicit' or '' for a track row (used to keep versions apart)."""
    keys = r.keys()
    c = r["content"] if "content" in keys else None
    if c in ("Clean", "Explicit") and "content_src" in keys and r["content_src"] in ("audio", "manual"):
        return c  # verified by listening (or set by you): beats any label
    lab = detect_label(r["title"], Path(r["path"]).stem)
    if lab:
        return lab
    return c if c in ("Clean", "Explicit") else ""


def advisory_flag(path):
    """iTunes-style advisory: MP4 'rtng' atom or ID3 ITUNESADVISORY frame."""
    try:
        f = mutagen.File(path)
        tags = getattr(f, "tags", None)
        if not tags:
            return None
        names = {"1": "Explicit", "4": "Explicit", "2": "Clean"}
        if hasattr(tags, "getall"):
            for fr in tags.getall("TXXX:ITUNESADVISORY"):
                return names.get(str(fr.text[0]))
        else:
            v = tags.get("rtng")
            if v:
                return names.get(str(v[0]))
    except Exception:
        pass
    return None


def embedded_lyrics(path):
    """Lyrics stored inside the file (ID3 USLT, MP4 ©lyr, Vorbis LYRICS), or ''."""
    try:
        f = mutagen.File(path)
        tags = getattr(f, "tags", None)
        if not tags:
            return ""
        if hasattr(tags, "getall"):
            return "\n".join(str(fr.text) for fr in tags.getall("USLT"))
        for key in ("\xa9lyr", "lyrics", "unsyncedlyrics"):
            v = tags.get(key)
            if v:
                return "\n".join(str(x) for x in v)
    except Exception:
        pass
    return ""


def lyric_title(title):
    t = re.sub(r"[\(\[].*?[\)\]]", "", clean_title(title or ""))
    t = re.split(r"\s+(?:ft\.?|feat\.?|featuring)\s+", t, flags=re.I)[0]
    return re.sub(r"\s+", " ", t).strip()


def lyric_artist(artist):
    first = re.split(r"\s*(?:,|;|&|\band\b|\bfeat\.?|\bft\.?)\s*", artist or "", flags=re.I)[0].strip()
    return first or (artist or "")


def fetch_lyrics(artist, title, album="", duration=None):
    """Plain-text lyrics from lrclib.net ('' if none found). Raises on network errors."""
    import json
    import urllib.error
    import urllib.parse
    import urllib.request

    headers = {"User-Agent": USER_AGENT}

    def call(endpoint, params):
        url = "https://lrclib.net/api/" + endpoint + "?" + urllib.parse.urlencode(params)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise
        finally:
            time.sleep(0.3)  # be polite to the free service

    t, a = lyric_title(title), lyric_artist(artist)
    if album and duration:
        hit = call("get", {"track_name": t, "artist_name": a, "album_name": album,
                           "duration": int(duration)})
        if hit and hit.get("plainLyrics"):
            return hit["plainLyrics"]
    want = norm(a)
    for it in call("search", {"track_name": t, "artist_name": a}) or []:
        got = norm(it.get("artistName") or "")
        if it.get("plainLyrics") and (not want or want in got or got in want):
            return it["plainLyrics"]
    return ""


def analyze_content(path, artist, title, album="", duration=None, online=True):
    """Return (content, source, hits, words); content is 'Explicit', 'Clean' or 'Unknown'.

    Order: advisory tag, then a (Clean)/(Explicit)/(Radio Edit) label in the title or
    file name, then lyrics (embedded, else lrclib.net) scanned for flagged words.
    Lyrics describe the song, not your particular file, so a clean edit that is not
    labeled will still look explicit.
    """
    flag = advisory_flag(path)
    if flag:
        return flag, "tag", None, ""
    label = detect_label(title, Path(path).stem)
    if label:
        return label, "label", None, ""
    text, src = embedded_lyrics(path), "embedded lyrics"
    if not text:
        if not (artist and title):
            return "Unknown", "needs artist/title", None, ""
        if not online:
            return "Unknown", "no lyrics found", None, ""
        src = "online lyrics"
        try:
            text = fetch_lyrics(artist, title, album, duration)
        except Exception:
            return "Unknown", "lookup failed", None, ""
    if not text:
        return "Unknown", "no lyrics found", None, ""
    strong, mild = scan_text(text)
    words = words_summary(strong, mild)
    if strong:
        return "Explicit", src, sum(strong.values()), words
    return "Clean", src, 0, words


# ------------------------------------------------- verify by listening (Whisper)
WHISPER_MODEL = "base"     # "tiny" = faster, "small" = more accurate but slower
WHISPER_DEVICE = "cpu"     # "cuda" if you have an NVIDIA GPU with CUDA set up
WHISPER_COMPUTE = "int8"   # use "float16" with cuda
_WHISPER = None
_WHISPER_NAME = None
WHISPER_SIZES = ("tiny", "base", "small", "medium", "large-v3-turbo")      # bigger hears more of the words in music, and is slower
STARRED = re.compile(r"[a-z]\*{2,}\w*", re.I)  # Whisper sometimes writes censored words like f***


def whisper_model_name():
    """The speech model size in use: your choice in Setup > Speech model size, else the default."""
    name = str(load_settings().get("whisper_model") or "")
    return name if name in WHISPER_SIZES else WHISPER_MODEL


class AudioCheckError(Exception):
    """Listening to a track failed. .stage says where it went wrong; the message names the real error and, when it
    is a known problem, says how to fix it."""

    def __init__(self, stage, exc):
        self.stage, self.original = stage, exc
        hint = whisper_hint(exc)
        super().__init__(f"{stage}: {type(exc).__name__}: {exc}" + (f"\n{hint}" if hint else ""))


def whisper_hint(exc):
    """Plain advice for the failures people actually hit with the speech model ('' when it is not a known one)."""
    text = f"{type(exc).__name__} {exc}".lower()
    if "dll load failed" in text or "vcruntime" in text or "msvcp" in text or "onnxruntime" in text:
        return ("A required component could not start. On Windows this is usually fixed by installing the Microsoft "
                "Visual C++ Redistributable (https://aka.ms/vs/17/release/vc_redist.x64.exe), then restarting the app.")
    if "ffmpeg" in text and ("not found" in text or "no such file" in text or "winerror 2" in text or "cannot find" in text):
        return "ffmpeg was not found. Install it (for example: winget install Gyan.FFmpeg) and restart the app."
    if any(w in text for w in ("connection", "huggingface", "offline", "timed out", "localentrynotfound", "max retries",
                               "getaddrinfo", "name resolution", "ssl")):
        return ("The speech model could not be downloaded. The default size is built into the app; other sizes need the internet the first time. "
                "Check your connection, then try again.")
    if "memory" in text or "bad allocation" in text:
        return "The computer ran out of memory. Close other programs, or choose a smaller speech model in Setup > Speech model size."
    if "no module named" in text and "faster_whisper" in text:
        return "faster-whisper is not installed. Install it with:  python3 -m pip install faster-whisper  (on Windows: py -m pip install faster-whisper)  then restart the app. The first use also downloads the speech model, so you need to be online."
    if "no module named" in text:
        return "Part of faster-whisper is missing. Reinstall it with: pip install --upgrade --force-reinstall faster-whisper"
    if "invalid data" in text or "invaliddata" in text or "could not find codec" in text or "moov atom" in text:
        return "The audio file could not be decoded. It may be damaged or in an unusual format."
    return ""


def bundled_whisper(name):
    """The folder of a speech model shipped inside the app (models/whisper-<size>), or None. The downloaded app carries
    the default size, so it works offline from the start; other sizes are downloaded the first time they are used."""
    d = resource_path(f"models/whisper-{name}")
    return d if (d / "model.bin").is_file() else None


def load_whisper():
    """Load the speech model once (built into the app, or downloaded on first use). Needs: pip install faster-whisper"""
    global _WHISPER, _WHISPER_NAME
    name = whisper_model_name()
    if _WHISPER is None or _WHISPER_NAME != name:
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        for stream in ("stdout", "stderr"):        # a windowed app has no console, and download progress bars write to one
            if getattr(sys, stream, None) is None:
                setattr(sys, stream, open(os.devnull, "w"))
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            raise AudioCheckError("loading faster-whisper", e)
        try:
            local = bundled_whisper(name)
            _WHISPER = WhisperModel(str(local) if local else name, device=WHISPER_DEVICE, compute_type=WHISPER_COMPUTE)
            _WHISPER_NAME = name
        except Exception as e:
            raise AudioCheckError("loading the speech model", e)
    return _WHISPER


def decode_audio(path):
    """The track as 16 kHz mono samples (what the speech model wants), decoded with PyAV (or the ffmpeg program as a
    fallback). None when neither, or numpy, is available. Raises RuntimeError if the file cannot be read."""
    try:
        import numpy as np
    except ImportError:
        return None
    first = None
    if pyav() is not None:
        try:
            return decode_pcm(path, 16000)
        except Exception as e:
            first = e
    ff = find_tool("ffmpeg")
    if not ff:
        if first is not None:
            raise RuntimeError(f"could not read the audio: {first}")
        return None
    p = subprocess.run([ff, "-nostdin", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                       capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if p.returncode != 0 or not p.stdout:
        raise RuntimeError("ffmpeg could not read the audio: " + (p.stderr.decode(errors="replace").strip()[-300:] or "no output"))
    return np.frombuffer(p.stdout, np.int16).astype(np.float32) / 32768.0


# The model's voice-activity filter is built for plain speech and tends to throw away sung or rapped vocals over loud
# music, and its "no speech" check drops quiet passages as silence. So: a gentle filter first, no "no speech" skipping,
# and if that hears few words a second pass with no filter at all; whichever heard more is used.
LISTEN_PASSES = ({"vad": True, "vad_parameters": {"threshold": 0.25}}, {"vad": False})
ENOUGH_WORDS = 40                                # a pass that hears this many does not need a second opinion


def _listen_ex(model, source, vad, vad_parameters=None, stop=None, prompt=None):
    """(segments, info, stopped). The model listens lazily, one stretch at a time; with stop(segment) it quits as soon as
    that returns True (so a song with a clear explicit word is not listened to all the way through)."""
    kw = dict(word_timestamps=True, vad_filter=vad, condition_on_previous_text=False, no_speech_threshold=None)
    if vad and vad_parameters:
        kw["vad_parameters"] = vad_parameters
    if prompt:
        kw["initial_prompt"] = prompt
    segments, info = model.transcribe(source, **kw)
    out, stopped = [], False
    for seg in segments:                         # (errors only show once the words are read)
        out.append(seg)
        if stop and stop(seg):
            stopped = True
            break
    return out, info, stopped


def _listen(model, source, vad, vad_parameters=None):
    segments, info, _ = _listen_ex(model, source, vad, vad_parameters)
    return segments, info


EARLY_PROB = 0.8          # a strong word heard this clearly settles it: no need to listen to the rest


def _early_stopper():
    """A function that says True for a stretch of audio containing a clearly heard strong word (not one of the words the
    model often invents, and not one on your ignore list)."""
    strong_re, _mild, ignore = _word_res()

    def stop(seg):
        for w in seg.words or []:
            tok = w.word.strip().strip(".,!?;:\"'()[]").lower()
            if not tok or tok in ignore or tok in AMBIGUOUS:
                continue
            p = getattr(w, "probability", None)
            if (strong_re.fullmatch(tok) or STARRED.fullmatch(tok)) and (1.0 if p is None else p) >= EARLY_PROB:
                return True
        return False
    return stop


def _count_words(segments):
    return sum(1 for seg in segments for w in (seg.words or []) if w.word.strip())


def transcribe_words(path, model=None):
    """(segments, info) for a track. Decodes the audio itself (more dependable than the model's own reader). If the
    first pass hears few words, or its voice-activity filter fails to run, it tries again without the filter and keeps
    whichever pass heard more. Raises AudioCheckError, naming the real cause."""
    model = model or load_whisper()
    decode_error = None
    try:
        audio = decode_audio(path)
    except Exception as e:
        audio, decode_error = None, e
    source = audio if audio is not None else str(path)
    errors, best = [], None
    for p in LISTEN_PASSES:
        try:
            segments, info = _listen(model, source, p["vad"], p.get("vad_parameters"))
        except Exception as e:
            errors.append(e)
            continue
        heard = _count_words(segments)
        if best is None or heard > best[0]:
            best = (heard, segments, info)
        if heard >= ENOUGH_WORDS:
            break
    if best is not None:
        return best[1], best[2]
    if decode_error is not None:
        raise AudioCheckError("reading the audio", decode_error)
    raise AudioCheckError("listening to the track", errors[0])


def diagnose_whisper(say=None):
    """Try each step of listening to a track on a short test sound. Returns [(step, ok, detail)], stopping at the
    first step that fails, so the real problem is named instead of every track just failing."""
    import tempfile
    import wave
    steps = []

    def step(name, fn):
        if say:
            say(name + "…")
        try:
            steps.append((name, True, fn() or "ok"))
            return True
        except Exception as e:
            hint = e.args[0].split("\n", 1)[1] if isinstance(e, AudioCheckError) and "\n" in str(e) else whisper_hint(e)
            steps.append((name, False, (str(e).split("\n")[0] if isinstance(e, AudioCheckError) else f"{type(e).__name__}: {e}")
                          + (f"\n{hint}" if hint else "")))
            return False

    def installed():
        try:
            import faster_whisper  # noqa: F401
        except ImportError as e:
            raise AudioCheckError("loading faster-whisper", e)
        try:
            import importlib.metadata
            return "version " + importlib.metadata.version("faster-whisper")
        except Exception:
            return "ok"

    def reader():
        if pyav() is not None:
            return "PyAV " + pyav_version()
        ff = find_tool("ffmpeg")
        return ff or "not found: the speech model will read files itself (usually fine, but less dependable)"

    holder = {}

    def make_sound():
        d = Path(tempfile.mkdtemp())
        holder["path"] = d / "test.wav"
        with wave.open(str(holder["path"]), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"".join(int(3000 * math.sin(2 * math.pi * 440 * i / 16000)).to_bytes(2, "little", signed=True)
                                   for i in range(32000)))
        audio = decode_audio(holder["path"])
        holder["source"] = audio if audio is not None else str(holder["path"])
        return "read by the app" if audio is not None else "will be read by the speech model itself"

    def listen():
        model = load_whisper()
        try:
            _listen(model, holder["source"], True)
            return "ok"
        except Exception as first:
            _listen(model, holder["source"], False)          # raises if this fails too
            return ("works, but only without the voice-activity filter (the filter failed: "
                    f"{type(first).__name__}: {first}); the app now skips the filter automatically")

    if step("faster-whisper is installed", installed) and step("The audio reader", reader) \
            and step("The speech model loads", lambda: f"{whisper_model_name()} model on {WHISPER_DEVICE}" + (" (built in)" if bundled_whisper(whisper_model_name()) else "") if load_whisper() else "") \
            and step("A test sound can be read", make_sound):
        step("The model can listen to it", listen)
    return steps


def _mmss(t):
    t = int(t)
    return f"{t // 60}:{t % 60:02d}"


# Words the model most often "hears" in singing or rap that is not there (ho/hoe, dick, fag ...). One of these alone
# is not trusted: it must be heard clearly, or heard again by the second pass or later in the song.
AMBIGUOUS = {"hoe", "hoes", "dick", "dicks", "cock", "cocks", "fag", "fags", "tits", "twat", "twats"}
MIN_PROB = 0.5            # a strong word the model itself is less sure of than this is only "possible"
AMBIGUOUS_PROB = 0.7
MIN_WORDS_PER_MIN = 25    # a song heard at less than this is not "Clean", the model just missed the vocals


def transcribe_passes(path, model=None, early_stop=True):
    """Like transcribe_words, but runs every pass and returns [(segments, info)] for all that worked, so a word
    heard by one pass and missed by the other is not lost. With early_stop, listening ends the moment a strong word is
    heard clearly (the song is Explicit whatever else it says)."""
    model = model or load_whisper()
    decode_error = None
    try:
        audio = decode_audio(path)
    except Exception as e:
        audio, decode_error = None, e
    source = audio if audio is not None else str(path)
    stop = _early_stopper() if early_stop else None
    errors, got = [], []
    for p in LISTEN_PASSES:
        try:
            segments, info, stopped = _listen_ex(model, source, p["vad"], p.get("vad_parameters"), stop)
        except Exception as e:
            errors.append(e)
            continue
        got.append((segments, info))
        if stopped:
            break
    if got:
        return got
    if decode_error is not None:
        raise AudioCheckError("reading the audio", decode_error)
    raise AudioCheckError("listening to the track", errors[0])


def judge_passes(passes, windowed=False):
    """Decide from one or more (segments, info) passes. Returns (content, source, hits, words).

    Explicit needs a believable strong word. Clean needs enough words heard for the song's length. Anything in
    between is Unknown, with the reason and the word's time so it can be checked by ear."""
    info0 = passes[0][1]
    if not windowed and info0.language != "en" and info0.language_probability > 0.6:
        return "Unknown", "audio (non-English)", None, ""  # the word list is English only
    strong_re, mild_re, ignore = _word_res()
    hits = []                                  # (token, start, probability, pass number)
    mild, heard_by_pass = Counter(), []
    for n, (segments, _info) in enumerate(passes):
        heard = 0
        for seg in segments:
            for w in seg.words or []:
                tok = w.word.strip().strip(".,!?;:\"'()[]").lower()
                if not tok:
                    continue
                heard += 1
                if tok in ignore:
                    continue
                p = getattr(w, "probability", None)
                p = 1.0 if p is None else p
                if strong_re.fullmatch(tok) or STARRED.fullmatch(tok):
                    hits.append((tok, float(w.start or 0), p, n))
                elif n == 0 and mild_re.fullmatch(tok):
                    mild[tok] += 1
        heard_by_pass.append(heard)
    heard = max(heard_by_pass)

    def agrees(h):            # the same word heard by another pass within a couple of seconds
        return any(o[3] != h[3] and o[0] == h[0] and abs(o[1] - h[1]) < 2.5 for o in hits)

    sure, unsure = [], []
    for h in hits:
        tok, _t, p, _n = h
        if tok in AMBIGUOUS:
            ok = agrees(h) and p >= MIN_PROB or p >= AMBIGUOUS_PROB and sum(1 for o in hits if o[0] == tok) >= 2
        else:
            ok = p >= MIN_PROB or agrees(h)
        (sure if ok else unsure).append(h)
    # one moment heard by both passes counts once
    seen, uniq = set(), []
    for h in sorted(sure, key=lambda x: x[1]):
        key = (h[0], round(h[1] / 2.5))
        if key not in seen:
            seen.add(key)
            uniq.append(h)
    sure = uniq
    strong = Counter(h[0] for h in sure)
    words = words_summary(strong, mild)
    if sure:                                   # a believable strong word settles it, however few words were heard
        times = sorted(h[1] for h in sure)
        words += " | heard at " + ", ".join(_mmss(t) for t in times[:12]) + (" …" if len(times) > 12 else "")
        return "Explicit", "audio (flagged lines)" if windowed else "audio", sum(strong.values()), words
    if heard < 15 and not windowed:
        return "Unknown", "audio (few words heard)", None, f"only {heard} word{'s' if heard != 1 else ''} heard"
    if unsure:
        u = sorted(unsure, key=lambda x: x[1])[:4]
        return ("Unknown", "audio (unsure)", None,
                "possibly " + ", ".join(f"“{h[0]}” at {_mmss(h[1])}" for h in u)
                + " but not clear enough to trust. Listen there, or try a larger speech model")
    dur = 0 if windowed else (getattr(info0, "duration", None) or 0)
    if dur > 60 and heard / (dur / 60) < MIN_WORDS_PER_MIN:
        return ("Unknown", "audio (vocals not heard)", None,
                f"only {heard} words heard in {_mmss(dur)}: the vocals were probably missed, so it cannot be called clean. "
                "Try a larger speech model (Setup)")
    return "Clean", "audio", 0, words or f"{heard} words heard, none explicit"


PRIME_TEXT = "Uncensored lyrics: bitch, fuck, shit, nigga, pussy, hoe, ass."
PRIME_PASS = {"vad": False, "vad_parameters": None}   # no voice filter: it threw away every word in processed vocals


def _primed_pass(path):
    """A last listen for a song that sounded Clean: the model is told the lyrics may be uncensored, which makes it spell a
    swear word it would otherwise hear as an innocent one (sung 'bitch' often comes out as 'blip' or 'beach'). Its hits count
    like any other pass: clear ones make the song Explicit, doubtful ones make it Unknown (to check by ear). Returns
    (segments, info) or None if it could not run."""
    try:
        audio = decode_audio(path)
        model = load_whisper()
        segments, info, _ = _listen_ex(model, audio if audio is not None else str(path), PRIME_PASS["vad"],
                                       PRIME_PASS["vad_parameters"], None, PRIME_TEXT)
        return segments, info
    except Exception:
        return None


PASSES = {}       # path -> the listening passes of the last audio check (words with times), for comparing with lyrics
HEARD = {}        # path -> what the speech model heard in the last audio check (kept for this session only, to review)


def transcript_text(passes):
    """What each listening pass heard, one line per stretch with its start time: '1:05  we sing along'."""
    out = []
    for n, (segments, _info) in enumerate(passes, 1):
        out.append(f"--- listening pass {n} ---")
        for seg in segments:
            ws = [w for w in (seg.words or []) if w.word.strip()]
            if ws:
                out.append(f"{_mmss(ws[0].start or 0)}  " + " ".join(w.word.strip() for w in ws))
    return "\n".join(out)


def verify_audio(path):
    """Transcribe the audio (every pass) and scan what was actually heard.

    Returns (content, source, hits, words) like analyze_content. Unlike lyrics, this
    reflects your particular file, so it can confirm a clean edit really is clean.
    Not perfect: loud music can hide words and the model can mishear.
    """
    passes = transcribe_passes(path)
    res = judge_passes(passes)
    if res[0] == "Clean" and res[1] == "audio" and load_settings().get("verify_primed", True):
        extra = _primed_pass(path)
        if extra is not None:
            passes = passes + [extra]
            res = judge_passes(passes)
    HEARD[str(path)] = transcript_text(passes)
    PASSES[str(path)] = passes
    return res


# ---- a faster check: read the lyrics first, listen only where they say a flagged word is
_LANG_WORDS = {
    "en": "the and you your love with that this for are not but all just like what when baby girl boy know want need cant dont im its my we they got get can".split(),
    "es": "de la el que no te mi tu amor con por para una los las del mas pero como yo se lo si quiero corazon vida noche".split(),
    "pt": "de que não nao eu você voce com uma para os as do da em um meu minha amor coração saudade pra vai".split(),
    "fr": "le la les des est une pas que qui je tu il nous vous mon ma dans pour avec sur mais amour".split(),
    "de": "der die das und ich nicht du ist ein eine mit für auf wir sie es den dem von".split(),
    "it": "il lo la gli che non per una con sono mio mia amore cuore di del della".split(),
}
_LANG_SETS = {k: set(v) for k, v in _LANG_WORDS.items()}
_SCRIPTS = (("ko", "가-힯ᄀ-ᇿ"), ("ru", "Ѐ-ӿ"), ("zh", "一-鿿"), ("ja", "぀-ヿ"),
            ("ar", "؀-ۿ"), ("hi", "ऀ-ॿ"), ("th", "฀-๿"), ("he", "֐-׿"))


def guess_language(text):
    """A rough guess at the language of a title or lyrics: 'en', 'es', 'pt', 'fr', 'de', 'it', a script code ('ko', 'ru',
    'zh' ...), or None when there is too little to tell (a short title like 'Mule' says nothing)."""
    t = (text or "").lower()
    for code, rng in _SCRIPTS:
        if len(re.findall(f"[{rng}]", t)) >= 2:
            return code
    toks = re.findall(r"[a-zà-ÿ]+", t.replace("'", "").replace("’", ""))
    score = sorted(((sum(1 for w in toks if w in ws), k) for k, ws in _LANG_SETS.items()), reverse=True)
    (best, lang), (second, _) = score[0], score[1]
    if best >= 2 and best > second:
        return lang
    return None


def is_rap(genre):
    """Is a genre tag rap or hip hop (including trap and drill)?"""
    g = tag_key(re.split(r"[;/,|]", genre or "")[0])
    if not g:
        return False
    try:
        c = genre_table().canon.get(g)
        if c and genre_table().top(c) == "Hip Hop":
            return True
    except GenreError:
        pass
    return bool(re.search(r"\b(rap|hip hop|hiphop|trap|drill|grime|crunk|boom bap)\b", g))


def fetch_synced_lyrics(artist, title, album="", duration=None):
    """{'plain', 'lines': [(seconds, text)], 'duration'} from lrclib.net for this very recording, or None. A result is
    only used when its length is within 4 seconds of your file's (so it is the same version, not a remix or a radio edit)."""
    import urllib.error
    import urllib.parse
    import urllib.request

    def call(endpoint, params):
        url = "https://lrclib.net/api/" + endpoint + "?" + urllib.parse.urlencode(params)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=20) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise
        finally:
            time.sleep(0.3)

    t, a = lyric_title(title), lyric_artist(artist)
    cands = []
    if album and duration:
        hit = call("get", {"track_name": t, "artist_name": a, "album_name": album, "duration": int(duration)})
        if hit:
            cands.append(hit)
    want = norm(a)
    for it in call("search", {"track_name": t, "artist_name": a}) or []:
        got = norm(it.get("artistName") or "")
        if not want or want in got or got in want:
            cands.append(it)
    best = None
    for it in cands:
        plain = it.get("plainLyrics") or ""
        if not plain or it.get("instrumental"):
            continue
        d = it.get("duration")
        if duration and d and abs(float(d) - float(duration)) > 4:
            continue
        gap = abs(float(d) - float(duration)) if (duration and d) else 99
        if best is None or gap < best[0]:
            best = (gap, it)
    if not best:
        return None
    it = best[1]
    lines = []
    for raw in (it.get("syncedLyrics") or "").splitlines():
        m = re.match(r"\s*\[(\d+):(\d+(?:\.\d+)?)\]\s*(.*)", raw)
        if m and m.group(3).strip():
            lines.append((int(m.group(1)) * 60 + float(m.group(2)), m.group(3).strip()))
    return {"plain": it["plainLyrics"], "lines": lines, "duration": it.get("duration")}


LYRIC_PAD = 4.0              # seconds listened to either side of a line the lyrics flag
MIN_LYRIC_WORDS = 40         # fewer words than this is not a lyric sheet worth trusting
MIN_LYRIC_DENSITY = 0.5      # lyric words per second of song; sparser than this and the sheet probably misses vocals (ad-libs, hooks)
CENSORED = re.compile(r"\b[a-z]+[*@#]+[a-z]*", re.I)   # b*tch, f@ck: a lyrics site hiding the very word we look for
WINDOW_SHARE = 0.6           # if the flagged lines cover more than this much of the song, just listen to all of it


def _flagged_windows(lines, duration):
    """[(start, end)] seconds around each lyric line that holds a flagged word, overlapping ones merged."""
    spans = []
    for i, (t, text) in enumerate(lines):
        strong, _mild = scan_text(text)
        if strong or STARRED.search(text.lower()):
            end = lines[i + 1][0] if i + 1 < len(lines) else t + 8
            spans.append([max(0.0, t - LYRIC_PAD), min(duration, end + LYRIC_PAD)])
    spans.sort()
    merged = []
    for a, b in spans:
        if merged and a <= merged[-1][1] + 2:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(a, b) for a, b in merged]


def _tokens(text):
    return [w for w in re.findall(r"[a-z0-9']+", (text or "").lower().replace("’", "'")) if w]



def _lyrics_vs_audio(ly, passes):
    """The online lyrics of this very recording list a flagged word, yet listening heard none. Lyrics are the stronger
    evidence, so the song is not called Clean: compare, line by line, what was heard with what the lyrics say.
    - the line was heard with a word in the flagged word's place: the model misheard it (sung or rapped swear words often
      come out as 'vision' or 'blue pill'): Explicit ('lyrics + audio').
    - the line was heard with a gap where the word is, or not heard at all (bleeped, silenced, vocals missed) or the lines
      could not be lined up: Unknown, with the time to check by ear.
    Returns a (content, source, hits, words) result."""
    strong_all, _m = scan_text(ly["plain"])
    summary = words_summary(strong_all, Counter()) or "flagged words (starred in the lyrics)"
    lines = ly.get("lines") or []
    best = max(passes, key=lambda p: _count_words(p[0]), default=None)
    heard = [(float(w.start or 0), tok) for seg in (best[0] if best else []) for w in (seg.words or []) for tok in _tokens(w.word)]
    strong_re, _mre, _ign = _word_res()
    filled, cut, missing = [], [], []
    for i, (t, text) in enumerate(lines):
        strong, _mild = scan_text(text)
        if not (strong or STARRED.search(text.lower())):
            continue
        end = lines[i + 1][0] if i + 1 < len(lines) else t + 8
        expected = _tokens(text)
        got = [tok for st, tok in heard if t - 0.7 <= st <= end - 0.3]
        flagged = {tok for tok in expected if strong_re.fullmatch(tok) or STARRED.fullmatch(tok)}
        others = [tok for tok in expected if tok not in flagged]
        gset = set(got)
        rest = (sum(1 for tok in others if tok in gset) / len(others)) if others else 0
        if rest < 0.7 or len(got) < 2:
            missing.append(t)                       # the rest of the line was not heard either: vocals missed, or another edit
        elif len(got) >= len(expected):
            filled.append(t)                        # a word stands where the flagged one is: misheard
        else:
            cut.append(t)                           # the line is there with the flagged word taken out: a clean edit
    if filled:
        return ("Explicit", "lyrics + audio", len(filled),
                f"{summary} | in the online lyrics; the audio has a different word there (misheard) at "
                + ", ".join(_mmss(t) for t in filled[:12]))
    if cut and not missing:
        return ("Clean", "audio (word cut out)", 0,
                f"the online lyrics list {summary}, but the word is not in this file: the rest of the line is heard and the word "
                "is cut out or silenced (a clean edit)")
    at = (" around " + ", ".join(_mmss(t) for t in (missing or cut)[:6]))
    return ("Unknown", "audio (unsure)", None,
            f"the online lyrics list {summary}{at}, but listening did not hear it clearly (it may be bleeped, silenced or "
            "missed). Listen there")


def _check_windows(path, lines, windows, say=None, ly=None):
    """Listen only to the given stretches. Returns a verify_audio style result, or None when that cannot give a trustworthy
    answer (the audio is not where the lyrics say it is, or too little was heard), so the caller listens to the whole song."""
    audio = decode_audio(path)
    if audio is None:
        return None
    model = load_whisper()
    stop = _early_stopper()
    segs0, segs1, heard_words, info = [], [], [], None
    for n, (a, b) in enumerate(windows, 1):
        if say:
            say(f"Listening to flagged part {n} of {len(windows)}…")
        clip = audio[int(a * 16000):int(b * 16000)]
        if len(clip) < 16000:
            continue
        got = []
        for p, bucket in zip(LISTEN_PASSES, (segs0, segs1)):
            segments, info, stopped = _listen_ex(model, clip, p["vad"], p.get("vad_parameters"), stop)
            shifted = [types.SimpleNamespace(words=[types.SimpleNamespace(word=w.word, start=(w.start or 0) + a,
                                                                         probability=getattr(w, "probability", None))
                                                    for w in (seg.words or [])]) for seg in segments]
            bucket.extend(shifted)
            got.append(shifted)
            if stopped:                          # a clearly heard strong word: the song is Explicit
                HEARD[str(path)] = "Lyrics step: lyrics list flagged words; listened to the flagged parts only\n" + transcript_text([(bucket, info)])
                return judge_passes([(bucket, info)], windowed=True)
            if p is LISTEN_PASSES[0] and sum(len(s.words) for s in shifted) >= 12:
                break                            # the first pass heard plenty; the second opinion is only for quiet passages
        heard_words += [w.word for sh in got for s in sh for w in s.words]
    if info is None:
        return None
    passes = [(segs0, info)] + ([(segs1, info)] if segs1 else [])
    expected = [w for t, text in lines if any(a <= t <= b for a, b in windows) for w in _tokens(text)]
    heard = [x for w in heard_words for x in _tokens(w)]
    if len(heard) < max(5, 0.35 * len(expected)) or not expected:
        return None                              # too little heard where lyrics say there is singing
    ex = set(expected)
    if sum(1 for w in heard if w in ex) / len(heard) < 0.4:
        return None                              # it does not sing these lyrics here: a different edit, or the timing is off
    res = judge_passes(passes, windowed=True)
    if res[0] == "Unknown":
        return None
    HEARD[str(path)] = "Lyrics step: lyrics list flagged words; listened to the flagged parts only\n" + transcript_text(passes)
    if ly is not None:
        return _lyrics_vs_audio(ly, passes)
    return ("Clean", "audio (flagged lines)", 0,
            f"lyrics list flagged words, but none were heard in the {len(windows)} flagged part{'s' if len(windows) != 1 else ''}")


def verify_fast(path, artist, title, album="", duration=None, genre="", use_lyrics=True, say=None):
    """verify_audio, but quicker when the lyrics can help:

    1. No flagged word in the lyrics of this very recording, in a song that is not rap: Clean, without listening
       ('lyrics (not listened)'). Rap and songs with no genre always get listened to, because lyrics sites often leave
       out ad-libs and some are censored. So are songs whose lyrics look censored (b*tch) or sparse (under half a word
       per second: a sheet that probably misses vocals, as in much electronic music).
    2. Flagged words in synced lyrics: listen only around those lines (and stop at the first clearly heard word).
    3. Anything unclear (no lyrics, a different length, not English, a different edit): listen to the whole song.
    Returns (content, source, hits, words) like verify_audio."""
    def listen(reason):
        res = verify_audio(path)
        HEARD[str(path)] = f"Lyrics step: {reason}\n" + HEARD.get(str(path), "")
        return res

    if not use_lyrics:
        return listen("skipped (the faster check is turned off)")
    if not (artist and title):
        return listen("skipped (the file has no artist or title tag)")
    try:
        ly = fetch_synced_lyrics(artist, title, album, duration)
    except Exception as e:
        ly, err = None, f"{type(e).__name__}: {e}"
    else:
        err = ""
    if not ly:
        return listen("no usable lyrics online" + (f" ({err})" if err else
                      " (not on lrclib.net, or only for a version of a different length than your file)"))
    words = _tokens(ly["plain"])
    lang = guess_language(ly["plain"])
    if len(words) < MIN_LYRIC_WORDS or (lang and lang != "en"):
        return listen(f"lyrics found but not used ({len(words)} words, language {lang or 'unknown'})")
    strong, _mild = scan_text(ly["plain"])
    flagged = bool(strong) or bool(STARRED.search(ly["plain"].lower()))
    if not flagged:
        dur0 = float(duration or ly.get("duration") or 0)
        if (is_rap(genre) or not (genre or "").strip() or CENSORED.search(ly["plain"])
                or (dur0 and len(words) < MIN_LYRIC_DENSITY * dur0)):
            return listen("lyrics found with no flagged words, but not trusted (rap or no genre, censored-looking, or too sparse)")
        return "Clean", "lyrics (not listened)", 0, f"no flagged words in {len(words)} lyric words"
    dur = float(duration or ly.get("duration") or 0)
    if ly["lines"] and dur:
        windows = _flagged_windows(ly["lines"], dur)
        if windows and sum(b - a for a, b in windows) <= WINDOW_SHARE * dur:
            try:
                res = _check_windows(path, ly["lines"], windows, say, ly)
            except AudioCheckError:
                raise
            except Exception:
                res = None
            if res:
                return res
    res = listen("lyrics list flagged words but the flagged parts could not be checked alone; listened to the whole song")
    if res[0] == "Clean":                        # the lyrics say otherwise: never a plain Clean
        return _lyrics_vs_audio(ly, PASSES.get(str(path), []))
    return res


# ------------------------------------------------------------ renaming files
def safe_filename(name):
    """Make text safe as a file name on Windows and Mac (no / \\ : * ? " < > |)."""
    name = re.sub(r"\s*[/\\]\s*", "-", name)
    name = re.sub(r"\s*:\s*", " - ", name)
    name = re.sub(r'[<>"|?*\x00-\x1f]', "", name)
    return re.sub(r"\s+", " ", name).strip().rstrip(". ")[:180]


def name_from_tags(artist, title):
    """'Artist - Title' (just the title if there is no artist) as a file name; '' if no title."""
    artist, title = (artist or "").strip(), (title or "").strip()
    if not title:
        return ""
    return safe_filename(f"{artist} - {title}" if artist else title)


def rename_file(path, new_stem):
    """Rename a file, keeping its folder and extension. Never overwrites; returns the new path."""
    src = Path(path)
    stem = safe_filename(new_stem)
    if not stem:
        raise ValueError("the new name is empty")
    dest = src.with_name(stem + src.suffix)
    n = 1
    while dest.exists() and not dest.samefile(src):
        dest = src.with_name(f"{stem} ({n}){src.suffix}")
        n += 1
    if str(dest) != str(src):   # str compare so a case-only change (a.mp3 -> A.mp3) still happens on Windows
        src.rename(dest)
    return dest


# ------------------------------------------------------------ guess the artist
GENERIC_ARTISTS = {"", "various artists", "various", "unknown artist", "unknown"}
COVER_WORDS = re.compile(r"karaoke|tribute|originally performed|made famous|in the style of|lullaby|"
                         r"backing track|8[- ]bit|\bcovers?\b|\bcover version", re.I)


def _get_json(url, timeout=20):
    import json
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def _deezer_query(q):
    """One Deezer track search (free public API, no key). Raises on network errors."""
    import urllib.error
    import urllib.parse
    url = "https://api.deezer.com/search?" + urllib.parse.urlencode({"q": q, "limit": 50})
    for attempt in range(3):
        try:
            data = _get_json(url)
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:      # too many requests: wait and retry
                time.sleep(3 + 3 * attempt)
                continue
            raise
        err = data.get("error") if isinstance(data, dict) else None
        if err:
            if attempt < 2 and "quota" in str(err).lower():
                time.sleep(3 + 3 * attempt)
                continue
            raise RuntimeError(str(err))
        break
    time.sleep(0.2)
    return [{"artist": (it.get("artist") or {}).get("name", ""), "title": it.get("title", ""),
             "album": (it.get("album") or {}).get("title", ""), "duration": it.get("duration"),
             "rank": it.get("rank") or 0}
            for it in (data.get("data") or [])]


def deezer_tracks(title, duration=None):
    """Deezer tracks matching a title. With your file's length, a second search asks Deezer for
    versions within 20 seconds of it (dur_min / dur_max), so the version you actually own is found
    even for very common titles."""
    t = title.replace('"', " ")
    out = _deezer_query(f'track:"{t}"')
    if duration:
        lo, hi = max(1, int(duration) - 20), int(duration) + 20
        try:
            out += _deezer_query(f'track:"{t}" dur_min:{lo} dur_max:{hi}')
        except Exception:
            pass                                    # the broad search above already worked
    seen, unique = set(), []
    for c in out:
        key = (norm(c["artist"]), norm(c["title"]), c["duration"])
        if key not in seen:
            seen.add(key)
            unique.append(c)
    return unique


def lrclib_tracks(title):
    """Lyrics-database entries for a title (used only as a second opinion)."""
    import urllib.parse
    data = _get_json("https://lrclib.net/api/search?" + urllib.parse.urlencode({"track_name": title}))
    time.sleep(0.3)
    return [{"artist": it.get("artistName", ""), "title": it.get("trackName", ""),
             "album": it.get("albumName", ""), "duration": it.get("duration"), "rank": 0}
            for it in (data or [])]


def _similar(a, b):
    import difflib
    return difflib.SequenceMatcher(None, a, b).ratio()


def _base_title(t):
    """A catalog title without (mix) info, 'feat.' credits or ' - Remastered' tails, normalized."""
    t = re.sub(r"[\(\[].*?[\)\]]", " ", t or "")
    t = re.split(r"\s+(?:ft\.?|feat\.?|featuring)\s+", t, flags=re.I)[0]
    t = re.split(r"\s+[-–—]\s+", t)[0]
    return norm(t)


def length_fit(file_dur, cat_dur):
    """How plausible it is that a catalog recording is the same song as a file of this length.

    Returns (fit 0-1 or None if a length is unknown, cap on the final confidence). A few seconds'
    difference is normal, a radio or extended edit can differ by a minute or two (up to roughly 1.6x),
    and a 2-minute catalog track can never be your 5-minute file.
    """
    if not file_dur or not cat_dur:
        return None, 0.9
    d = abs(float(file_dur) - float(cat_dur))
    ratio = max(file_dur, cat_dur) / max(min(file_dur, cat_dur), 1)
    if d <= 4:
        return 1.0, 1.0
    if d <= 10:
        return 0.85, 0.95
    if d <= 25:
        return 0.6, 0.8
    if ratio <= 1.6:
        return 0.35, 0.55
    if ratio <= 2.0:
        return 0.15, 0.35
    if ratio <= 2.2:
        return 0.05, 0.25
    return 0.0, 0.15


def rank_artists(cands, lrc, title, duration=None, album="", path="", known_artists=None, fp=None):
    """Score catalog matches for a song. Returns (top 3 artists best first, confidence 0-1).

    Clues: the track LENGTH compared with each catalog version, how closely the title matches, an
    audio-fingerprint match (fp), the album tag, artist names in the folder path, artists already in
    your library, a second source agreeing, and the popularity of the recording (log scale, used
    only to rank, never to raise confidence); karaoke/tribute/cover versions are penalized.
    Confidence comes from real evidence (title + length, or the fingerprint score), is capped by how
    well the length fits (a fingerprint match is allowed a looser fit, since it can be the same audio
    in a different edit), and drops when a second artist scores almost as well, e.g. several different
    songs called 'Hello'.
    """
    fp = [dict(c) for c in (fp or [])]
    want = norm(lyric_title(strip_prefixes(title or "")))
    if len(want) < 2 and not fp:
        return [], 0.0
    pool = [dict(c, fp=0.0) for c in cands]
    if not pool and not fp:             # nothing from the main source: fall back to the lyrics database
        pool, lrc = [dict(c, fp=0.0) for c in lrc], []
    pool += fp
    folders = {norm(p) for p in (Path(path).parent.name, Path(path).parent.parent.name)} - {""}
    alb = norm(album)
    agree = {norm(c["artist"]) for c in lrc if want and _similar(want, _base_title(c.get("title"))) >= 0.85}
    fp_keys = {norm(c["artist"]) for c in fp}
    title_keys = {norm(c["artist"]) for c in cands}
    best = {}
    for c in pool:
        name = (c.get("artist") or "").strip()
        key = norm(name)
        if key in GENERIC_ARTISTS:
            continue
        fps = float(c.get("fp") or 0.0)
        if not want and fps < 0.7:
            continue                    # no title to check against, so the fingerprint must be strong
        ts = _similar(want, _base_title(c.get("title"))) if want else fps
        if ts < 0.8 and fps < 0.85:
            continue                    # a different song (unless the audio fingerprint says otherwise)
        fit, cap = length_fit(duration, c.get("duration"))
        base = ts if fit is None else 0.5 * ts + 0.5 * fit
        bonus = 0.0
        ca = norm(c.get("album") or "")
        if alb and ca and (alb == ca or alb in ca or ca in alb):
            bonus += 0.10
        if key in folders:
            bonus += 0.10
        if known_artists and key in known_artists:
            bonus += 0.04
        if key in agree:
            bonus += 0.08
        if key in fp_keys and key in title_keys:
            bonus += 0.10               # the title search and the audio fingerprint agree
        score = base + bonus + 0.5 * fps + 0.12 * min(math.log10(1 + (c.get("rank") or 0)) / 6, 1.0)
        strength = min(1.0, base + 0.5 * bonus)
        if fps:
            strength = max(strength, fps * (0.8 + 0.2 * (1.0 if fit is None else fit)))
            if fps >= 0.8:
                cap = max(cap, 0.85)
        cover = bool(COVER_WORDS.search(name + " " + (c.get("album") or "")))
        if cover:
            score -= 0.40               # karaoke, tribute and cover versions rarely are what you have
        if key not in best or score > best[key]["score"]:
            best[key] = {**c, "artist": name, "score": round(score, 3), "strength": strength,
                         "cap": cap, "fit": fit, "cover": cover}
    ranked = sorted(best.values(), key=lambda c: -c["score"])[:3]
    if not ranked:
        return [], 0.0
    top = ranked[0]["score"]
    second = ranked[1]["score"] if len(ranked) > 1 else 0.0
    margin = (top - second) / top if top else 0.0
    conf = ranked[0]["strength"] * (0.55 + 0.45 * min(1.0, 3 * margin)) * ranked[0]["cap"]
    if ranked[0].get("cover"):
        conf = min(conf, 0.40)          # only karaoke/cover versions found: do not trust it
    return ranked, round(min(conf, 0.99), 3)


# --------------------------------------------- audio fingerprints (AcoustID)
def settings_file():
    return data_dir() / "djlib_settings.json"


class FingerprintError(Exception):
    """fpcalc is missing, or could not read this file."""


def load_settings():
    try:
        return json.loads(settings_file().read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_setting(key, value):
    data = load_settings()
    data[key] = value
    settings_file().write_text(json.dumps(data, indent=2), encoding="utf-8")


def acoustid_key():
    """Your AcoustID application API key (environment variable ACOUSTID_API_KEY, or the settings file)."""
    return (os.environ.get("ACOUSTID_API_KEY") or load_settings().get("acoustid_key") or "").strip()


def find_fpcalc():
    """Path to Chromaprint's fpcalc program (see find_tool), or None."""
    return find_tool("fpcalc")


def fingerprint_file(path):
    """(duration in seconds, fingerprint) from fpcalc. Raises FingerprintError."""
    exe = find_fpcalc()
    if not exe:
        raise FingerprintError("fpcalc was not found")
    r = None
    try:
        r = subprocess.run([exe, "-json", str(path)], stdin=subprocess.DEVNULL, capture_output=True,
                           encoding="utf-8", errors="replace", timeout=120,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        data = json.loads(r.stdout)
    except Exception:
        raise FingerprintError((((r.stderr or r.stdout) if r else "") or "fpcalc could not read the file").strip()[:200])
    fp, dur = data.get("fingerprint"), data.get("duration")
    if not fp or dur is None:
        raise FingerprintError("no fingerprint produced")
    return int(round(float(dur))), fp       # some fpcalc versions report fractional seconds


# ---- is it the same RECORDING? (Chromaprint fingerprints, compared on your own computer)
# Two files with the same title, artist and length can still be different recordings: a re-recording
# ("Taylor's Version") or two remixes by different people. A fingerprint describes the actual sound, so it tells
# them apart; it is used to CONFIRM what the names suggest rather than to find candidates (fingerprinting a whole
# library takes hours, but a few hundred suspected duplicates take minutes).
AUDIO_SAME, AUDIO_SIMILAR = 0.82, 0.65          # at least SAME: the same recording; below SIMILAR: a different one


def fingerprint_raw(path, seconds=120):
    """The raw Chromaprint fingerprint (a list of 32-bit numbers, about 8 per second) of the first `seconds`."""
    exe = find_fpcalc()
    if not exe:
        raise FingerprintError("fpcalc was not found")
    r = None
    try:
        r = subprocess.run([exe, "-raw", "-length", str(seconds), str(path)], stdin=subprocess.DEVNULL, capture_output=True,
                           encoding="utf-8", errors="replace", timeout=180,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        m = re.search(r"FINGERPRINT=([-\d,]+)", r.stdout or "")
        nums = [int(x) & 0xFFFFFFFF for x in m.group(1).split(",") if x] if m else []
    except Exception:
        raise FingerprintError((((r.stderr or r.stdout) if r else "") or "fpcalc could not read the file").strip()[:200])
    if not m:
        raise FingerprintError(((r.stderr or r.stdout) or "fpcalc could not read the file").strip()[:200])
    if len(nums) < 20:
        raise FingerprintError("the audio is too short or could not be read")
    return nums


def fp_similarity(a, b, max_shift=160):
    """How alike two fingerprints are, from 0 to 1 (1 = the same recording). One copy may start a moment before the
    other, so one is slid against the other and the best fit counts. Unrelated sound scores about 0.5."""
    import operator
    if len(a) < 20 or len(b) < 20:
        return 0.0
    need = max(20, int(0.5 * min(len(a), len(b))))

    def at(shift):
        x, y = (a[shift:], b) if shift >= 0 else (a, b[-shift:])
        m = min(len(x), len(y))
        if m < need:
            return 0.0
        return 1.0 - sum(map(int.bit_count, map(operator.xor, x[:m], y[:m]))) / (32.0 * m)

    return max(at(sh) for sh in range(-max_shift, max_shift + 1))       # every offset: one frame off looks like noise


def audio_verdict(sim):
    return "same" if sim >= AUDIO_SAME else "similar" if sim >= AUDIO_SIMILAR else "different"


def ensure_fingerprint_table(con):
    con.execute("CREATE TABLE IF NOT EXISTS fingerprints(path TEXT PRIMARY KEY, size INTEGER, mtime REAL, seconds INTEGER, fp TEXT)")


def cached_fingerprints(con, paths, seconds=120):
    """Fingerprints already worked out for these files (only if the file has not changed since)."""
    out = {}
    for p in paths:
        row = con.execute("SELECT size, mtime, seconds, fp FROM fingerprints WHERE path=?", (str(p),)).fetchone()
        if not row or row[2] != seconds:
            continue
        try:
            st = os.stat(p)
        except OSError:
            continue
        if row[0] == st.st_size and abs(row[1] - st.st_mtime) < 1:
            out[str(p)] = [int(x) for x in row[3].split(",") if x]
    return out


def store_fingerprints(con, fps, seconds=120):
    for p, nums in fps.items():
        try:
            st = os.stat(p)
        except OSError:
            continue
        con.execute("INSERT OR REPLACE INTO fingerprints(path,size,mtime,seconds,fp) VALUES(?,?,?,?,?)",
                    (str(p), st.st_size, st.st_mtime, seconds, ",".join(map(str, nums))))
    con.commit()


def audio_fingerprints(paths, have=None, progress=None, stop=None, seconds=120):
    """Fingerprint the files that are not in `have`. Returns (new fingerprints, {path: why it failed}). Pure work
    with no database use, so it can run in a background thread."""
    todo = [str(p) for p in paths if str(p) not in (have or {})]
    new, errors = {}, {}
    for n, p in enumerate(todo, 1):
        if stop is not None and stop.is_set():
            break
        try:
            new[p] = fingerprint_raw(p, seconds)
        except FingerprintError as e:
            errors[p] = str(e)
        if progress:
            progress(n, len(todo))
    return new, errors


def acoustid_lookup(fingerprint, duration, key):
    """Ask AcoustID which recordings match a fingerprint. Raises RuntimeError on service errors."""
    import urllib.error
    import urllib.parse
    import urllib.request
    body = urllib.parse.urlencode({"client": key, "meta": "recordings releasegroups", "duration": int(duration),
                                   "fingerprint": fingerprint, "format": "json"}).encode()
    req = urllib.request.Request("https://api.acoustid.org/v2/lookup", data=body,
                                 headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            out = json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            msg = (json.load(e).get("error") or {}).get("message")
        except Exception:
            msg = None
        raise RuntimeError(msg or f"AcoustID answered HTTP {e.code}")
    except (urllib.error.URLError, OSError) as e:
        raise NetworkError(f"Could not connect ({getattr(e, 'reason', e)}). Check your internet connection.")
    time.sleep(0.35)                            # the service allows 3 requests per second
    if out.get("status") != "ok":
        raise RuntimeError((out.get("error") or {}).get("message", "AcoustID returned an error"))
    return out


def parse_acoustid(resp, min_score=0.5):
    """AcoustID lookup response -> candidate dicts (c['fp'] is the fingerprint match score)."""
    out = []
    for res in resp.get("results") or []:
        score = float(res.get("score") or 0)
        if score < min_score:
            continue
        for rec in res.get("recordings") or []:
            artists = rec.get("artists") or []
            name = ((artists[0].get("name") if artists else "") or "").strip()
            if not name:
                continue
            groups = rec.get("releasegroups") or []
            out.append({"artist": name, "title": rec.get("title") or "",
                        "album": ((groups[0].get("title") if groups else "") or ""),
                        "duration": rec.get("duration"), "rank": 0, "fp": score})
    return out


ACOUSTID_SAMPLE_TRACK = "9ff43b6a-4f16-427c-93c2-92307ca505e0"


def acoustid_check_key(key):
    """Is this a valid AcoustID APPLICATION key? Returns ('ok' | 'invalid' | 'unknown', message). It asks about a known
    track, so no audio or fpcalc is needed. 'unknown' means AcoustID could not be reached or had a problem."""
    import urllib.parse
    key = (key or "").strip()
    if not key:
        return "invalid", "No key entered."
    url = "https://api.acoustid.org/v2/lookup?" + urllib.parse.urlencode(
        {"client": key, "trackid": ACOUSTID_SAMPLE_TRACK, "meta": "recordingids", "format": "json"})
    try:
        status, data, _ = _request_json(url)
    except PlaylistError as e:
        return "unknown", str(e)
    err = (data or {}).get("error") or {}
    msg = err.get("message", "")
    if (data or {}).get("status") == "ok":
        return "ok", ""
    if err.get("code") == 4 or "api key" in msg.lower():
        return "invalid", msg or "invalid API key"
    return "unknown", msg or f"AcoustID answered with HTTP {status}."


def acoustid_candidates(path):
    """Identify a file from its audio. [] if fpcalc cannot read it; raises RuntimeError on service errors."""
    key = acoustid_key()
    if not key:
        raise RuntimeError("no AcoustID key set")
    try:
        dur, fp = fingerprint_file(path)
    except FingerprintError:
        return []
    return parse_acoustid(acoustid_lookup(fp, dur, key))


def guess_artists(path, title, album="", duration=None, known_artists=None, use_fp=False, fp_below=0.85):
    """Rank likely artists for a track. Raises on network errors.

    Step 1 searches the title (and your file's length) in the catalogs. If use_fp is on and that step
    is unsure (confidence under fp_below) or there is no usable title, step 2 identifies the track
    from its audio fingerprint and combines both. Returns
    {'candidates': [...], 'confidence': 0-1, 'method': 'title' | 'title+audio' | 'audio'}.
    """
    q = lyric_title(strip_prefixes(title or ""))
    has_title = len(norm(q)) >= 2
    cands, lrc, ranked, conf = [], [], [], 0.0
    if has_title:
        cands = deezer_tracks(q, duration)
        try:
            lrc = lrclib_tracks(q)
        except Exception:
            lrc = []                    # the second opinion is optional
        ranked, conf = rank_artists(cands, lrc, title, duration, album, path, known_artists)
    method = "title"
    if use_fp and (not has_title or conf < fp_below):
        fp = acoustid_candidates(path)
        if fp:
            ranked, conf = rank_artists(cands, lrc, title, duration, album, path, known_artists, fp=fp)
            method = "title+audio" if has_title else "audio"
    return {"candidates": ranked, "confidence": conf, "method": method}


def cmd_scan(a):
    root = Path(a.folder).expanduser()
    files = [p for p in root.rglob("*")
             if p.suffix.lower() in EXTS and not p.name.startswith("._")]
    print(f"Reading {len(files)} files...")
    with ThreadPoolExecutor(8) as ex:
        rows = list(ex.map(read_one, files))
    con = db()
    sql = (f"INSERT INTO tracks({','.join(COLS)}) VALUES({','.join('?' * len(COLS))}) "
           "ON CONFLICT(path) DO UPDATE SET "
           + ",".join(f"{c}=excluded.{c}" for c in COLS[1:]))
    con.executemany(sql, rows)
    con.commit()
    print("Done. Next: `report`, `loudness`, or `dupes`.")


# -------------------------------------------------------------- report
def cmd_report(a):
    con = db()
    print("By file type:")
    for r in con.execute("SELECT ext, COUNT(*) n, AVG(bitrate) b FROM tracks GROUP BY ext ORDER BY n DESC"):
        print(f"  {r['ext']:6} {r['n']:5} tracks   avg {r['b'] or 0:.0f} kbps")

    print(f"\nLossy files under {a.min_kbps} kbps:")
    lossless = ",".join(f"'{e}'" for e in LOSSLESS)
    low = con.execute(
        f"SELECT path, bitrate FROM tracks WHERE ext NOT IN ({lossless}) "
        "AND bitrate > 0 AND bitrate < ? ORDER BY bitrate", (a.min_kbps,)).fetchall()
    for r in low:
        print(f"  {r['bitrate']:4} kbps  {r['path']}")
    print(f"  ({len(low)} files)")

    missing = con.execute(
        "SELECT COUNT(*) FROM tracks WHERE artist='' OR title=''").fetchone()[0]
    print(f"\nTracks missing artist or title tags: {missing}")

    if a.csv:
        rows = con.execute("SELECT * FROM tracks").fetchall()
        with open(a.csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(rows[0].keys() if rows else COLS)
            w.writerows([tuple(r) for r in rows])
        print(f"\nWrote {a.csv}")


# ------------------------------------------------------------ loudness
def measure(path):
    """Return (path, integrated LUFS, true peak dBFS); (path, None, None) if it fails."""
    if pyav() is not None:
        try:
            return (path,) + loudness_pyav(path)
        except Exception:
            pass                                               # try the ffmpeg program, if there is one
    if not find_tool("ffmpeg"):
        return path, None, None
    try:
        r = subprocess.run(
            [find_tool("ffmpeg") or "ffmpeg", "-hide_banner", "-nostats", "-i", path, "-vn",
             "-af", "ebur128=peak=true", "-f", "null", "-"],
            stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = r.stderr or ""
        start = out.rfind("Summary:")
        if start == -1:
            return path, None, None
        out = out[start:]
        i = re.search(r"I:\s+(-?[\d.]+) LUFS", out)
        tp = re.search(r"Peak:\s+(-?[\d.]+) dBFS", out)
        return path, float(i.group(1)) if i else None, float(tp.group(1)) if tp else None
    except Exception:
        return path, None, None


# ---- frequency range: where a track's sound really starts and stops
# PyAV decodes a stretch of the song, numpy works out its average spectrum, and the range is where that spectrum rises
# clear of the noise floor. (numpy is needed for this one feature: pip install numpy.)
SPEC_VERSION = 3             # raise whenever the analysis changes: older stored ranges are then measured again
SPEC_SECONDS = 45            # how much of the song is analysed (from about a third of the way in)
SPEC_FFT = 8192
SPEC_HIGH_FLOOR = -90.0      # dB: a band quieter than this is silence or encoder noise, not music
SPEC_LOW_MARGIN = 35.0       # dB below the bass level at which the low end is said to begin
LOSSY_LOOK = 19000           # a lossless file that stops below this was probably made from a lossy one
LOSSLESS_EXTS = {"flac", "wav", "aiff", "aif", "alac"}


class SpectrumUnavailable(Exception):
    pass


def numpy_available():
    try:
        import numpy  # noqa: F401
        return True
    except ImportError:
        return False


def _decode_mono(path, start, seconds, rate):
    """float32 little-endian bytes of a mono stretch of the song."""
    if pyav() is not None:
        try:
            return decode_pcm(path, rate, start=start, seconds=seconds).astype("<f4").tobytes()
        except Exception:
            pass
    if not find_tool("ffmpeg"):
        return b""
    r = subprocess.run([find_tool("ffmpeg") or "ffmpeg", "-hide_banner", "-nostats", "-loglevel", "error",
                        "-ss", f"{start:.1f}", "-t", str(seconds), "-i", path, "-vn", "-ac", "1", "-ar", str(rate),
                        "-f", "f32le", "-acodec", "pcm_f32le", "-"],
                       stdin=subprocess.DEVNULL, capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.stdout


def spectrum_levels(samples, rate):
    """(frequencies, level in dB) of the average spectrum of a mono signal (numpy array of floats)."""
    import numpy as np
    n = SPEC_FFT
    if len(samples) < n * 2:
        return None, None
    win = np.hanning(n)
    scale = win.sum() / 2.0
    hop = n // 2
    total, count = np.zeros(n // 2 + 1), 0
    starts = np.arange(0, len(samples) - n, hop)
    for i in range(0, len(starts), 128):                      # in batches, to keep memory small
        idx = starts[i:i + 128][:, None] + np.arange(n)[None, :]
        spec = np.abs(np.fft.rfft(samples[idx] * win, axis=1)) / scale
        total += (spec ** 2).sum(axis=0)
        count += len(idx)
    power = total / max(count, 1)
    return np.fft.rfftfreq(n, 1.0 / rate), 10 * np.log10(power + 1e-20)


def spectrum_edges(freqs, db):
    """(low Hz, high Hz, full) from an average spectrum. high: where the sound stops, to the nearest 500 Hz (full=True
    when it goes all the way up to the top of what the file can hold). low: where it begins, to the nearest 5 Hz."""
    import numpy as np
    nyq = float(freqs[-1])
    # ---- the top: bands of 500 Hz from 8 kHz up, compared with the quietest of the top bands
    edges = np.arange(8000, nyq, 500.0)
    if len(edges) < 6:
        return None, None, False
    levels = []
    for e in edges:
        m = (freqs >= e) & (freqs < e + 500)
        levels.append(10 * np.log10(np.mean(10 ** (db[m] / 10.0)) + 1e-20) if m.any() else -200.0)
    levels = np.array(levels)
    live = np.where(levels > SPEC_HIGH_FLOOR)[0]               # real music slopes down gently; what ends it is the noise floor
    if len(live) == 0 or live[-1] >= len(levels) - 3:
        high, full = float(nyq), True
    else:
        high, full = float(edges[live[-1]] + 500), False
    # ---- the bottom: the first frequency near the bass level
    m = (freqs >= 40) & (freqs <= 150)
    ref = 10 * np.log10(np.max(10 ** (db[m] / 10.0)) + 1e-20) if m.any() else None
    low = None
    if ref is not None:
        k = np.ones(3) / 3.0
        smooth = 10 * np.log10(np.convolve(10 ** (db / 10.0), k, mode="same") + 1e-20)
        for f, v in zip(freqs, smooth):
            if f >= 10 and v > ref - SPEC_LOW_MARGIN:
                low = int(round(f / 5.0) * 5)
                break
    return low, int(round(high)), full


def format_range(low, high, ext="", full=False):
    """'25 Hz – 16 kHz', with '+' when the sound goes all the way up, and a note when a lossless file stops early."""
    if high is None:
        return ""
    lo = f"{low} Hz" if low else "? Hz"
    hi = f"{high / 1000:g} kHz" + ("+" if full else "")
    flag = "  (lossy source?)" if (ext or "").lower().lstrip(".") in LOSSLESS_EXTS and high <= LOSSY_LOOK and not full else ""
    return f"{lo} – {hi}{flag}"


def analyze_spectrum(path, duration=None, sample_rate=None):
    """(path, low Hz, high Hz, full) for one track; (path, None, None, False) if it cannot be analysed. Raises
    SpectrumUnavailable when numpy is missing. Three stretches of the song are listened to (a quiet intro or a breakdown
    must not decide the answer): the highest top and the lowest bottom found win."""
    try:
        import numpy as np
    except ImportError:
        raise SpectrumUnavailable("numpy is not installed")
    try:
        rate = int(min(sample_rate or 44100, 96000)) or 44100
        if duration and duration >= 90:
            spots = [(duration * f, 20) for f in (0.2, 0.5, 0.8)]
        elif duration and duration >= SPEC_SECONDS + 5:
            spots = [(duration / 3.0, SPEC_SECONDS)]
        else:
            spots = [(0.0, SPEC_SECONDS)]
        found = []
        for start, secs in spots:
            raw = _decode_mono(path, start, secs, rate)
            samples = np.frombuffer(raw[: len(raw) // 4 * 4], dtype="<f4").astype("float64")
            if len(samples) < SPEC_FFT * 2 or float(np.sqrt(np.mean(samples ** 2))) < 1e-4:
                continue                                       # too short, or silent: says nothing
            freqs, db = spectrum_levels(samples, rate)
            if freqs is None:
                continue
            low, high, full = spectrum_edges(freqs, db)
            if high is not None:
                found.append((low, high, full))
        if not found:
            return path, None, None, False
        high = max(f[1] for f in found)
        full = any(f[2] for f in found)
        lows = [f[0] for f in found if f[0] is not None]
        return path, (min(lows) if lows else None), high, full
    except Exception:
        return path, None, None, False


# ---- Review mode: go through tracks one at a time (listen, judge, tag, file)
def artist_genres(con, artist, limit=4):
    """The genres you have already given this artist's other tracks, most used first."""
    key = tag_key(artist or "")
    if not key:
        return []
    count = {}
    for r in con.execute("SELECT artist, genre FROM tracks WHERE genre IS NOT NULL AND genre != ''"):
        if tag_key(r["artist"] or "") == key:
            count[r["genre"]] = count.get(r["genre"], 0) + 1
    return [g for g, _ in sorted(count.items(), key=lambda kv: (-kv[1], kv[0].lower()))][:limit]


def usual_genres(con, limit=8):
    """The genres you use most across the library."""
    count = {}
    for (g,) in con.execute("SELECT genre FROM tracks WHERE genre IS NOT NULL AND genre != ''"):
        count[g] = count.get(g, 0) + 1
    return [g for g, _ in sorted(count.items(), key=lambda kv: (-kv[1], kv[0].lower()))][:limit]


def genre_choices(con):
    """Everything the genre box offers: your own most-used genres first, then the genre list."""
    mine = usual_genres(con, 400)
    seen = {tag_key(g) for g in mine}
    rest = []
    try:
        for line in genres_file().read_text(encoding="utf-8").splitlines():
            name = line.strip().split("|")[0].strip().lstrip("-> ").strip() if line.strip() and not line.strip().startswith("#") else ""
            if name and tag_key(name) not in seen:
                seen.add(tag_key(name))
                rest.append(name)
    except OSError:
        pass
    return mine + rest


def genre_folder_rules():
    r = load_settings().get("genre_folders")
    return r if isinstance(r, dict) else {}


def remember_genre_folder(genre, folder):
    """From now on, this genre suggests this folder (the last one you filed such a track into)."""
    if not genre or not folder:
        return
    rules = dict(genre_folder_rules())
    rules[tag_key(genre)] = str(folder)
    save_setting("genre_folders", rules)


def suggest_folder(con, genre, skip=()):
    """(folder, reason) to file a track of this genre into, or (None, '') . A folder you filed this genre into before comes
    first; otherwise the folder that already holds most of your tracks of this genre."""
    key = tag_key(genre or "")
    if not key:
        return None, ""
    skip = {str(x) for x in skip}
    rule = genre_folder_rules().get(key)
    if rule and rule not in skip:
        return rule, "where you filed this genre last time"
    count = {}
    for r in con.execute("SELECT path, genre FROM tracks WHERE genre IS NOT NULL AND genre != ''"):
        if tag_key(r["genre"]) == key:
            d = str(_pure(r["path"]).parent)
            if d not in skip:
                count[d] = count.get(d, 0) + 1
    if count:
        d, n = max(count.items(), key=lambda kv: (kv[1], kv[0]))
        if n >= 2:
            return d, f"{n} of your {genre} tracks are already there"
    return None, ""


def recent_dirs(limit=8):
    r = load_settings().get("review_recent_dirs")
    return [x for x in r if isinstance(x, str)][:limit] if isinstance(r, list) else []


def add_recent_dir(folder):
    if folder:
        save_setting("review_recent_dirs", ([str(folder)] + [x for x in recent_dirs(20) if x != str(folder)])[:12])


def default_reject_dir():
    mine = load_settings().get("review_reject_dir")
    if isinstance(mine, str) and mine:
        return mine
    roots = scan_roots()
    base = _pure(roots[0]).parent if roots else Path.home()
    return str(base / "_Rejected")


def waveform_peaks(path, n=700):
    """n loudness peaks (0..1) across the track for drawing a waveform; None if it cannot be decoded."""
    if pyav() is not None:
        try:
            import numpy as np
            a = np.abs(decode_pcm(path, 2000))
            if len(a) < n:
                return None
            edges = (np.arange(n + 1) * (len(a) / n)).astype(int)
            peaks = np.maximum.reduceat(a, edges[:-1])
            top = float(peaks.max()) or 1.0
            return [float(p) / top for p in peaks]
        except Exception:
            pass
    if not find_tool("ffmpeg"):
        return None
    try:
        import array
        r = subprocess.run([find_tool("ffmpeg") or "ffmpeg", "-hide_banner", "-nostats", "-loglevel", "error", "-i", str(path),
                            "-vn", "-ac", "1", "-ar", "2000", "-f", "s16le", "-"],
                           stdin=subprocess.DEVNULL, capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        a = array.array("h")
        a.frombytes(r.stdout[: len(r.stdout) // 2 * 2])
        if len(a) < n:
            return None
        step = len(a) / n
        peaks = [max((abs(x) for x in a[int(i * step):max(int((i + 1) * step), int(i * step) + 1)]), default=0) for i in range(n)]
        top = max(peaks) or 1
        return [p / top for p in peaks]
    except Exception:
        return None


class ReviewSession:
    """The queue behind Review mode. No windows in here: keep(), skip(), back(), reject() and undo() act on the library and
    the files, so they can be tested without a screen. A track keeps its place in the queue even after it is moved."""
    TAG_FIELDS = ("artist", "title", "album", "genre", "bpm", "grouping", "comment")

    def __init__(self, con, paths):
        self.con = con
        self.queue = list(paths)
        self.i = 0
        self.history = []

    def __len__(self):
        return len(self.queue)

    @property
    def done(self):
        return self.i >= len(self.queue)

    @property
    def path(self):
        return None if self.done else self.queue[self.i]

    def row(self):
        return None if self.done else self.con.execute("SELECT * FROM tracks WHERE path=?", (self.path,)).fetchone()

    def skip(self):
        if not self.done:
            self.i += 1

    def back(self):
        if self.i > 0:
            self.i -= 1

    def _upsert(self, rows):
        sql = (f"INSERT INTO tracks({','.join(COLS)}) VALUES({','.join('?' * len(COLS))}) "
               "ON CONFLICT(path) DO UPDATE SET " + ",".join(f"{k}=excluded.{k}" for k in COLS[1:]))
        self.con.executemany(sql, rows)

    def keep(self, changes=None, dest=None, content=None):
        """Write the changed tags, move the file into dest (a folder), mark it reviewed, go to the next track. Returns
        the file's new path. Raises on failure with the file left as it was."""
        old = self.path
        if old is None:
            return None
        row = self.row()
        changes = {k: v for k, v in (changes or {}).items() if k in self.TAG_FIELDS}
        entry = {"kind": "keep", "i": self.i, "old": old, "new": old, "old_tags": {}, "reviewed": row["reviewed"] if row else 0,
                 "content": None}
        if content is not None:                                # Clean / Explicit / Unknown, or "Not checked" to clear (kept in the library only)
            entry["content"] = (row["content"], row["content_src"], row["explicit_hits"], row["explicit_words"]) if row is not None else (None,) * 4
        if changes:
            keys = set(row.keys()) if row is not None else set()
            entry["old_tags"] = {k: ("" if row is None or k not in keys or row[k] is None else str(row[k])) for k in changes}
            if "grouping" in changes or "comment" in changes:
                entry["old_tags"].update({k: v for k, v in read_extra(old).items() if k in changes})
            write_tags(old, changes)
            self._upsert([read_one(Path(old))])
        new = old
        if dest and not same_folder(old, dest):
            try:
                new = str(move_file(old, dest))
            except Exception:
                if changes:                                    # do not leave the tags half-done
                    try:
                        write_tags(old, entry["old_tags"])
                        self._upsert([read_one(Path(old))])
                    except Exception:
                        pass
                raise
            self.con.execute("UPDATE tracks SET path=? WHERE path=?", (new, old))
            update_playlist_paths(self.con, old, new)
        self.con.execute("UPDATE tracks SET reviewed=1 WHERE path=?", (new,))
        if content is not None:
            value = None if content in ("", "Not checked") else content
            self.con.execute("UPDATE tracks SET content=?, content_src=?, explicit_hits=NULL, explicit_words=NULL WHERE path=?",
                             (value, "manual" if value else None, new))
        self.con.commit()
        hook = getattr(self, "manual_hook", None)
        if hook is not None and row is not None and (changes or content is not None):
            try:
                hook(row, changes, content)
            except Exception:
                pass
        entry["new"] = new
        self.history.append(entry)
        self.queue[self.i] = new
        self.i += 1
        return new

    def reject(self, to_trash=False, reject_dir=None):
        """Take the track out of the library: into the reject folder (undoable) or the Recycle Bin."""
        old = self.path
        if old is None:
            return None
        row = self.row()
        snapshot = dict(zip(row.keys(), tuple(row))) if row is not None else None
        entry = {"kind": "reject", "i": self.i, "old": old, "new": None, "row": snapshot, "trash": to_trash}
        if to_trash:
            from send2trash import send2trash
            send2trash(old)
        else:
            Path(reject_dir).mkdir(parents=True, exist_ok=True)
            entry["new"] = str(move_file(old, reject_dir))
        self.con.execute("DELETE FROM tracks WHERE path=?", (old,))
        forget_playlist_paths(self.con, [old])
        self.con.commit()
        self.history.append(entry)
        self.i += 1
        return entry["new"]

    def undo(self):
        """Reverse the last keep or reject. Returns a message, or None when nothing can be undone."""
        if not self.history:
            return None
        e = self.history[-1]
        if e["kind"] == "reject":
            if e["trash"]:
                return None
            dest = str(_pure(e["old"]).parent)
            back = move_file(e["new"], dest)
            snap = dict(e["row"] or {})
            snap["path"] = str(back)
            cols = list(snap)
            self.con.execute(f"INSERT OR REPLACE INTO tracks({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                             [snap[c] for c in cols])
            self.queue[e["i"]] = str(back)
        else:
            cur = e["new"]
            if cur != e["old"]:
                back = move_file(cur, str(_pure(e["old"]).parent))
                self.con.execute("UPDATE tracks SET path=? WHERE path=?", (str(back), cur))
                update_playlist_paths(self.con, cur, back)
                cur = str(back)
            if e["old_tags"]:
                write_tags(cur, e["old_tags"])
                self._upsert([read_one(Path(cur))])
            self.con.execute("UPDATE tracks SET reviewed=? WHERE path=?", (e["reviewed"] or 0, cur))
            if e.get("content") is not None:
                self.con.execute("UPDATE tracks SET content=?, content_src=?, explicit_hits=?, explicit_words=? WHERE path=?", (*e["content"], cur))
            self.queue[e["i"]] = cur
        self.con.commit()
        self.history.pop()
        self.i = e["i"]
        return "Undid " + ("the reject" if e["kind"] == "reject" else "the last keep") + f" of {Path(self.queue[self.i]).name}"


def mark_reviewed(con, path, flag=1):
    con.execute("UPDATE tracks SET reviewed=? WHERE path=?", (flag, path))
    con.commit()


def cmd_loudness(a):
    con = db()
    where = "" if a.force else "WHERE lufs IS NULL"
    paths = [r["path"] for r in con.execute(f"SELECT path FROM tracks {where}")]
    print(f"Measuring {len(paths)} tracks (this takes a while)...")
    with ThreadPoolExecutor(a.jobs) as ex:
        for n, (p, lufs, tp) in enumerate(ex.map(measure, paths), 1):
            con.execute("UPDATE tracks SET lufs=?, true_peak=? WHERE path=?", (lufs, tp, p))
            if n % 100 == 0:
                con.commit()
                print(f"  {n}/{len(paths)}")
    con.commit()

    rows = con.execute("SELECT path, lufs, true_peak FROM tracks WHERE lufs IS NOT NULL").fetchall()
    if not rows:
        print("No loudness data (is PyAV installed? pip install av)")
        return
    med = statistics.median(r["lufs"] for r in rows)
    print(f"\nMedian loudness: {med:.1f} LUFS")
    srt = sorted(rows, key=lambda r: r["lufs"])
    print("Quietest:")
    for r in srt[:10]:
        print(f"  {r['lufs']:6.1f} LUFS  {r['path']}")
    print("Loudest:")
    for r in srt[-10:]:
        print(f"  {r['lufs']:6.1f} LUFS  {r['path']}")
    clip = [r for r in rows if r["true_peak"] is not None and r["true_peak"] > 0]
    print(f"\nTracks with true peak above 0 dBFS (likely clipping): {len(clip)}")


# ---------------------------------------------------------- duplicates
def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def md5(path):
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def rank(r):  # best copy sorts first: lossless, then higher bitrate, then bigger file
    return (r["ext"] in LOSSLESS, r["bitrate"], r["size"])


# Words that describe a version, not the song. Clean/explicit are dropped from the name because the clean/explicit
# class (below) keeps those versions in separate groups instead.
NAME_NOISE = {"clean", "explicit", "dirty", "version", "edited", "censored", "uncensored", "official",
              "video", "audio", "lyrics", "lyric", "hd", "hq", "feat", "ft", "featuring"}
# A title with one of these words is a different version, so it is never matched with a copy that lacks it
# ("Song (Remix)" is not "Song"). Two copies that both carry it are still matched with each other. Whole words
# only, so "Instant Crush" is not "inst". Spelling variants map to one name. Add your own here.
VERSION_WORDS = {"inst": "instrumental", "instr": "instrumental", "instrumental": "instrumental",
                 "acapella": "acapella", "acappella": "acapella", "cappella": "acapella", "acca": "acapella",
                 "remix": "remix", "rmx": "remix", "extended": "extended", "intro": "intro",
                 "edit": "edit", "mix": "mix",
                 "piano": "piano", "karaoke": "karaoke", "lullaby": "lullaby",
                 "cover": "cover", "covers": "cover", "tribute": "cover"}
STRONG_VERSIONS = {"instrumental", "acapella", "remix", "extended", "intro", "piano", "karaoke", "lullaby"}
DUPE_SECONDS = 5          # copies of one song are within this many seconds of each other


# ---- artists: forgive spelling differences, but keep different artists apart
GENERIC_KEYS = None       # filled in below, once artist_key exists
ARTIST_SPLIT = re.compile(r"\s+(?:and|feat\.?|ft\.?|featuring|with|vs\.?|x)\s+|\s*[,;&+]\s*", re.I)
FEAT_CREDIT = re.compile(r"\b(?:feat\.?|ft\.?|featuring)\s+([^()\[\]]+)", re.I)


def _fold(s):
    """Remove accents: 'Beyonc\u00e9' -> 'Beyonce'."""
    return "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c))


def artist_key(name):
    """An artist name boiled down for comparing: no accents, capitals, punctuation or leading 'The'
    ('The Bee Gees' -> 'beegees', 'Jay-Z' -> 'jayz', "Guns N' Roses" -> 'gunsnroses')."""
    s = _fold(name).lower().replace("'", "").replace("\u2019", "")
    s = re.sub(r"^\s*the\s+", "", s)
    return re.sub(r"[^a-z0-9]", "", s)


GENERIC_KEYS = {artist_key(x) for x in GENERIC_ARTISTS} - {""}


def artist_set(r):
    """The artists a track names, as comparable keys: its artist tag split into single artists
    ('Calvin Harris & Rihanna' -> two), plus anyone credited with feat./ft./featuring in the title or file name."""
    texts = [r["artist"] or ""]
    for src in (r["title"] or "", unscore(Path(r["path"]).stem)):
        texts += [m.group(1) for m in FEAT_CREDIT.finditer(src)]
    keys = set()
    for t in texts:
        for part in ARTIST_SPLIT.split(t):
            k = artist_key(part)
            if len(k) >= 2 and k not in GENERIC_KEYS:
                keys.add(k)
    return frozenset(keys)


def artist_eq(a, b):
    """The same artist, allowing a small spelling difference."""
    if a == b:
        return True
    if min(len(a), len(b)) < 5 or abs(len(a) - len(b)) > 3:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.88


@functools.lru_cache(maxsize=20000)
def artists_compatible(a, b):
    """Could two tracks be by the same artist? Yes if either names no artist (unknown), or they share one."""
    if not a or not b:
        return True
    return any(artist_eq(x, y) for x in a for y in b)


def _credit_keys(texts):
    out = []
    for t in texts:
        for part in ARTIST_SPLIT.split(t or ""):
            k = artist_key(part)
            if len(k) >= 2 and k not in GENERIC_KEYS and k not in out:
                out.append(k)
    return tuple(out)


def artist_credits(r):
    """Everyone a track credits, in order: its artist tag split into single artists, then anyone credited with
    feat. / ft. in the title or file name."""
    base = r["artist"] or ""
    if not base.strip():
        base = guess_from_filename(r["path"]).get("artist", "")           # no artist tag: 'Artist - Title' in the file name
    texts = [base]
    for src in (r["title"] or "", unscore(Path(r["path"]).stem)):
        texts += [m.group(1) for m in FEAT_CREDIT.finditer(src)]
    return _credit_keys(texts)


@functools.lru_cache(maxsize=20000)
def credits_same(a, b):
    """Do two tracks credit the same artists? (a, b are artist_credits tuples.) 'Dua Lipa' and 'Dua Lipa, DaBaby' do
    not: one has a guest the other lacks, which is a different version of the song. How the credit is written does
    not matter: spelling, 'The', or 'Calvin Harris & Rihanna' versus 'Calvin Harris (feat. Rihanna)'. A track with
    no artist at all is unknown and matches anything."""
    if not a or not b:
        return True
    if all(any(artist_eq(x, y) for y in b) for x in a) and all(any(artist_eq(y, x) for x in a) for y in b):
        return True
    return artist_eq("".join(a), "".join(b))                   # the same names split differently: 'Earth, Wind & Fire'


# ---- song names
# What follows a dash can be a version ('Victory Lap - Klo Remix', 'Love Story - Taylor's Version') rather than part
# of the name; it is when its last word is one of these (and it is short), so 'Artist - Live And Let Die' is safe.
SUFFIX_ENDS = {"remix", "rmx", "mix", "edit", "version", "remaster", "remastered", "dub", "vip", "bootleg", "mashup", "rework",
               "flip", "refix", "remake", "reprise", "instrumental", "inst", "acapella", "acappella", "live", "acoustic", "demo"}
# Words in a bracket or version suffix that say nothing about WHICH version it is (a year, a bitrate, 'remastered').
QUAL_NOISE = NAME_NOISE | {"remaster", "remastered", "remastering", "deluxe", "edition", "expanded", "anniversary",
                           "album", "bonus", "track", "mp3", "www", "com", "net", "org", "free", "download", "kbps", "the"}
_QUAL_PATTERN = re.compile(r"^(?:(?:19|20)\d\d|\d{2,3}(?:kbps)?|(?:1[0-2]|0?[1-9])[ab])$")
_BRACKET = re.compile(r"[\(\[]([^()\[\]]*)[\)\]]")
_DASH = re.compile(r"\s+[-–—]\s+")
_CREDIT = {"feat", "ft", "featuring"}


def _qual_noise(tok):
    return tok in QUAL_NOISE or bool(_QUAL_PATTERN.match(tok))


def name_parts(text):
    """Split a title or file name into (words that identify the song, version words).

    '01 - 24K Magic (Clean Version)'     -> ({'24k', 'magic'}, set())
    'Song_Name (Extended Mix)'           -> ({'song', 'name'}, {'extended', 'mix'})
    'Love Story (Taylor's Version)'      -> ({'love', 'story'}, {'~taylors'})
    'Victory Lap - Klo Remix'            -> ({'victory', 'lap'}, {'remix', '~klo'})
    Lower case, no punctuation, no leading track number, no clean/explicit/official labels. Words that describe
    which version it is (a remixer's name, 'Taylor's Version', 'Live') are returned with a '~' in front of them
    among the version words, so two files only match if they are the same version, not just the same kind."""
    s = strip_prefixes(unscore(text or "").replace("'", "").replace("\u2019", ""))
    s = re.sub(r"\ba\s+cappella\b", "acapella", s, flags=re.I)
    quals = set()

    def describe(inner):
        """Words from a bracket or suffix: remember the version-describing ones, return the version words to keep."""
        toks = norm(_fold(inner)).split()
        quals.update(t for t in toks if t not in VERSION_WORDS and not _qual_noise(t))
        return " " + " ".join(t for t in toks if t in VERSION_WORDS) + " "

    def bracket(m):
        inner = m.group(1)
        toks = norm(_fold(inner)).split()
        if not toks or toks[0] in _CREDIT or re.search(r"www|\.com|\.net|\.org|https?:", inner, re.I):
            return " "                                # credits belong to the artists; web-site tags mean nothing
        return describe(inner)

    s = _BRACKET.sub(bracket, s)
    segs = _DASH.split(s)
    if len(segs) > 1:
        kept = [segs[0]]
        for seg in segs[1:]:
            toks = norm(_fold(seg)).split()
            while toks and _QUAL_PATTERN.match(toks[-1]):          # 'Remastered 2011': look past the year
                toks = toks[:-1]
            if toks and toks[-1] in SUFFIX_ENDS and len(toks) <= 5:
                kept.append(describe(seg))
            else:
                kept.append(seg)
        s = " - ".join(kept)
    toks = [t for t in norm(_fold(s)).split() if t not in NAME_NOISE]
    versions = {VERSION_WORDS[t] for t in toks if t in VERSION_WORDS} | {"~" + q for q in quals}
    base = [t for t in toks if t not in VERSION_WORDS]
    while len(base) > 1 and base[0].isdigit() and len(base[0]) <= 3:      # a leading track number like '01'
        base.pop(0)
    return frozenset(base), versions


def version_signature(words):
    """Which kind of version a set of version words describes. 'edit', 'mix' and 'cover' on their own count, but
    next to a stronger word ('extended mix', 'piano cover') they only describe it."""
    words = set(words)
    quals = {w for w in words if w.startswith("~")}        # which version exactly (a remixer, 'Taylor's Version')
    rest = words - quals
    strong = rest & STRONG_VERSIONS
    return frozenset((strong or rest) | quals)


def row_parts(r):
    """(word sets, version signature) for a track. The word sets come from its title tag and from its file name
    (either can match); the artist tag is handled separately. The version signature combines the artist, title
    and file name, so a 'Remix' or 'Piano' anywhere counts."""
    bases, versions = [], set()
    for text in (r["title"], Path(r["path"]).stem):
        if text:
            base, vers = name_parts(text)
            versions |= vers
            if base:
                bases.append(base)
    if r["artist"]:
        versions |= {v for v in name_parts(r["artist"])[1] if not v.startswith("~")}      # (an artist's brackets are not a version)
    return list(dict.fromkeys(bases)), version_signature(versions)


def artist_words(*texts):
    """The words of artist names (and feat. credits), as they appear in a title: 'Taylor Swift' -> {'taylor', 'swift'}."""
    return frozenset(t for x in texts for t in norm(_fold((x or "").replace("'", "").replace("\u2019", ""))).split())


def row_artist_words(r):
    texts = [r["artist"] or ""]
    for src in (r["title"] or "", unscore(Path(r["path"]).stem)):
        texts += [m.group(1) for m in FEAT_CREDIT.finditer(src)]
    return artist_words(*texts)


def _one_word_typo(a, b):
    """True if two word sets differ only in ONE word that is spelled slightly differently ('stayin' / 'staying').
    A different short word ('klo' / 'klean') is a different word, not a typo."""
    only_a, only_b = a - b, b - a
    if len(only_a) != 1 or len(only_b) != 1:
        return False
    x, y = next(iter(only_a)), next(iter(only_b))
    return (len(x) >= 5 and len(y) >= 5 and abs(len(x) - len(y)) <= 2 and x[:2] == y[:2]
            and difflib.SequenceMatcher(None, x, y).ratio() >= 0.85)


def names_match(a, b, art_a=frozenset(), art_b=frozenset(), words_a=None, words_b=None):
    """Same song? a and b are word sets (art_a / art_b: the artists of the tracks they came from; words_a / words_b:
    the words of those artists' names).

    Equal sets match. So does a set that is another plus a few extra words, as when an artist name is added to
    a file name, but only if the extras are accounted for: if the shorter name belongs to a track with a known
    artist, each extra word must be a word of an artist credited by one of the two tracks ('24K Magic' by Bruno
    Mars matches '24K Magic Bruno Mars', but not '24K Magic Vitamin String Quartet', and 'Love Story' by Taylor
    Swift does not match 'Love Story Taylors'). Finally, one word spelled slightly differently is forgiven."""
    if a == b:
        return True
    small, big, small_art = (a, b, art_a) if len(a) <= len(b) else (b, a, art_b)
    if len(small) >= 2 and small <= big and len(big) - len(small) <= 5:
        extras = big - small
        if words_a is None and words_b is None:               # (older callers pass only the collapsed artist names)
            credited = art_a | art_b
            explained = lambda t: any(t in k for k in credited)
        else:
            cw = (words_a or frozenset()) | (words_b or frozenset())
            explained = lambda t: t in cw
        return not small_art or all(explained(t) for t in extras)
    return _one_word_typo(a, b)


def find_dupe_groups(rows):
    """Return [(reason, [rows...])]; each group is sorted best copy first.

    Two tracks are linked when they are byte-for-byte identical, or when they are the same song (matching words
    in the title or file name, ignoring track numbers) with lengths within DUPE_SECONDS, the same clean/explicit
    class, the same kind of version (remix, instrumental, piano, ...) and compatible artists (the same artist,
    allowing spelling differences, 'The', feat. credits and collaborations). Links chain, so three copies form
    one group, but a link is refused if it would put clearly different artists in the same group.
    """
    rows = list(rows)
    parent = list(range(len(rows)))
    members = {i: [i] for i in range(len(rows))}
    arts, words, creds = {}, {}, {}

    def cred(i):
        if i not in creds:
            creds[i] = artist_credits(rows[i])
        return creds[i]

    def art(i):
        if i not in arts:
            arts[i] = artist_set(rows[i])
        return arts[i]

    def wrd(i):
        if i not in words:
            words[i] = row_artist_words(rows[i])
        return words[i]

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri
            members[ri] += members.pop(rj)

    def blocked(i, j):
        """Joining these two groups would put together tracks that credit different artists."""
        return any(not credits_same(cred(a), cred(b)) for a in members[find(i)] for b in members[find(j)])

    # 1. byte-identical files: same size, then same hash
    hashes = {}
    by_size = {}
    for i, r in enumerate(rows):
        by_size.setdefault(r["size"], []).append(i)
    for idxs in by_size.values():
        if len(idxs) < 2:
            continue
        by_hash = {}
        for i in idxs:
            try:
                hashes[i] = md5(rows[i]["path"])
            except OSError:
                continue                    # moved or deleted since the scan: cannot compare it
            by_hash.setdefault(hashes[i], []).append(i)
        for grp in by_hash.values():
            for i in grp[1:]:
                union(grp[0], i)

    # 2. same song: similar name + length + class + version, and compatible artists (sliding length window)
    cand = sorted((float(r["duration"]), i) for i, r in enumerate(rows) if r["duration"])
    parts = {i: row_parts(rows[i]) for _, i in cand}
    klass = {i: content_class(rows[i]) for _, i in cand}
    for a, (da, i) in enumerate(cand):
        if not parts[i][0]:
            continue
        for db, j in cand[a + 1:]:
            if db - da > DUPE_SECONDS:
                break
            if find(i) == find(j) or klass[i] != klass[j] or parts[i][1] != parts[j][1]:
                continue
            if not any(names_match(x, y, art(i), art(j), wrd(i), wrd(j)) for x in parts[i][0] for y in parts[j][0]):
                continue
            if not blocked(i, j):
                union(i, j)

    comps = {}
    for i in range(len(rows)):
        comps.setdefault(find(i), []).append(i)
    exact, same_song = [], []
    for idxs in comps.values():
        if len(idxs) < 2:
            continue
        g = sorted((rows[i] for i in idxs), key=rank, reverse=True)
        hs = {hashes.get(i) for i in idxs}
        if len(hs) == 1 and None not in hs:
            exact.append(("identical file", g))
            continue
        first = idxs[0]
        kind = klass.get(first, content_class(rows[first]))
        sig = parts[first][1] if first in parts else frozenset()
        bits = [{"Clean": "clean", "Explicit": "explicit"}.get(kind)] + sorted(w.lstrip("~") for w in sig)
        bits = [b for b in bits if b]
        label = f", {' / '.join(bits)} version" if bits else ""
        same_song.append((f"same song{label} (name and length match)", g))
    return exact + same_song


# ------------------------------------------------------------------ folders
# The "Folder" column shows the first folder below the folder you scanned. Windows-style paths (C:\music\...)
# are understood on any computer, and compared without regard to capital letters, as Windows does.
TOP_LEVEL = "(top level)"


def _pure(path):
    s = str(path)
    windows = bool(re.match(r"^[A-Za-z]:[\\/]", s)) or s.startswith("\\\\") or "\\" in s
    return PureWindowsPath(s) if windows else PurePosixPath(s)


def norm_path(path):
    """One spelling for a folder path, so the same place is never described two ways: 'C:/Music/' and
    'C:\\Music' both become 'C:\\Music'. (Windows' folder picker hands back forward slashes.)"""
    return str(_pure(path)) if path else path


def _within(child, parent):
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _key(pure):
    return str(pure).lower() if isinstance(pure, PureWindowsPath) else str(pure)


def path_key(path):
    """A form of a path that can be compared (and used as a dictionary key) regardless of capitals on Windows."""
    return _key(_pure(path))


def is_inside(path, folder):
    """True if path is the folder itself or anywhere below it."""
    return _within(_pure(path), _pure(folder))


def same_folder(path, folder):
    """True if the file is directly inside the folder."""
    return _pure(path).parent == _pure(folder)


def scan_roots():
    roots = load_settings().get("scan_roots")
    return [norm_path(r) for r in roots if isinstance(r, str) and r] if isinstance(roots, list) else []


def add_scan_root(folder):
    """Remember a folder you scanned. One inside a folder already remembered is ignored (the main folder stays the
    reference); one that contains remembered folders replaces them. Returns the list of scanned folders."""
    folder = norm_path(str(folder))
    new, roots = _pure(folder), scan_roots()
    if any(_within(new, _pure(r)) for r in roots):
        return roots
    roots = [r for r in roots if not _within(_pure(r), new)] + [folder]
    save_setting("scan_roots", roots)
    return roots


def guess_roots(paths):
    """For a library scanned before folders were remembered: the folder that contains every track (or [])."""
    parents = [_pure(p).parent for p in paths]
    if not parents:
        return []
    common = parents[0]
    for q in parents[1:]:
        while not _within(q, common):
            if common.parent == common:
                return []
            common = common.parent
    return [str(common)] if len(common.parts) >= 2 else []


def first_folder(path, roots):
    """The folder immediately below the scanned folder that holds this file ('clean music' for
    C:\\music\\clean music\\deep\\x.mp3 when C:\\music was scanned), TOP_LEVEL for a file directly in the scanned
    folder, or the file's own folder name if it is not under any scanned folder."""
    p = _pure(path)
    for root in sorted(roots, key=lambda r: -len(_pure(r).parts)):
        try:
            rel = p.relative_to(_pure(root))
        except ValueError:
            continue
        return rel.parts[0] if len(rel.parts) > 1 else TOP_LEVEL
    return p.parent.name or str(p.parent)


def folder_counts(paths):
    """{path_key(folder): number of tracks in it or below it} for every folder that holds tracks."""
    counts = {}
    for p in paths:
        for parent in _pure(p).parents:
            k = _key(parent)
            counts[k] = counts.get(k, 0) + 1
    return counts


def list_subfolders(path):
    """Names of the folders directly inside a folder (hidden and system folders left out), sorted."""
    try:
        with os.scandir(path) as it:
            return sorted((e.name for e in it if e.is_dir(follow_symlinks=False) and not e.name.startswith((".", "$"))),
                          key=str.lower)
    except OSError:
        return []


def inside_predicate(folder):
    """A fast test ('is this path_key inside the folder?') for filtering thousands of tracks at once. Use it on
    values from path_key()."""
    pure = _pure(folder)
    fk = _key(pure)
    sep = "\\" if isinstance(pure, PureWindowsPath) else "/"
    prefix = fk if fk.endswith(sep) else fk + sep
    return lambda key: key == fk or key.startswith(prefix)


def rebase_path(path, old, new):
    """Where a path inside folder `old` is after that folder became `new`."""
    return str(_pure(new).joinpath(*_pure(path).relative_to(_pure(old)).parts))


def tracks_inside(con, folder):
    """Paths of the library's tracks that are in the folder or below it."""
    inside = inside_predicate(folder)
    return [p for (p,) in con.execute("SELECT path FROM tracks").fetchall() if inside(path_key(p))]


def rename_folder_paths(con, old, new):
    """After a folder was renamed on disk: point every track and playlist entry inside it at its new location.
    Returns {old path: new path} for the tracks."""
    inside = inside_predicate(old)
    moves = {p: rebase_path(p, old, new) for (p,) in con.execute("SELECT path FROM tracks").fetchall() if inside(path_key(p))}
    con.executemany("UPDATE tracks SET path=? WHERE path=?", [(n, o) for o, n in moves.items()])
    entries = {p: rebase_path(p, old, new) for (p,) in con.execute(
        "SELECT DISTINCT path FROM playlist_items WHERE path IS NOT NULL").fetchall() if inside(path_key(p))}
    con.executemany("UPDATE playlist_items SET path=? WHERE path=?", [(n, o) for o, n in entries.items()])
    con.commit()
    return moves


def replace_scan_root(old, new):
    """A scanned folder was renamed: remember it under its new name."""
    roots = scan_roots()
    k = path_key(old)
    out = [norm_path(str(new)) if path_key(r) == k else r for r in roots]
    if out != roots:
        save_setting("scan_roots", out)


def remove_scan_root(folder):
    k = path_key(folder)
    save_setting("scan_roots", [r for r in scan_roots() if path_key(r) != k])


def folder_stats(path):
    """(music files, other files, subfolders) inside a folder, at any depth."""
    music = other = folders = 0
    for _root, dirs, files in os.walk(path):
        folders += len(dirs)
        for f in files:
            if Path(f).suffix.lower() in EXTS:
                music += 1
            else:
                other += 1
    return music, other, folders


def remove_empty_tree(path):
    """Delete a folder that holds no files at all (only empty folders). Raises OSError if it finds a file."""
    for root, _dirs, files in os.walk(path, topdown=False):
        if files:
            raise OSError("the folder is not empty")
        os.rmdir(root)


def find_empty_folders(roots):
    """Folders inside the scanned folders that hold no files at all, however deep (only empty folders, if anything).
    Only the outermost one of a nested pile is listed, since deleting it removes the rest. The scanned folders
    themselves are never listed. Returns [(path, empty folders inside it)], sorted by path."""
    found = []
    for root in roots:
        if not os.path.isdir(root):
            continue

        def walk(path, top=False):               # (is this folder empty of files?, number of folders in it)
            empty, count, kids = True, 0, []
            try:
                with os.scandir(path) as it:
                    for e in it:
                        if e.is_dir(follow_symlinks=False):
                            kids.append(e.path)
                        else:
                            empty = False
            except OSError:
                return False, 0                  # unreadable: never call it empty
            results = [walk(k) for k in kids]
            for k, (ok, n) in zip(kids, results):
                if ok:
                    count += n + 1
                else:
                    empty = False
            if not empty or top:                 # this one holds something, so list the empty folders directly inside it
                for k, (ok, n) in zip(kids, results):
                    if ok:
                        found.append((k, n))
                return False, 0
            return True, count

        walk(root, True)
    found = [(norm_path(p), n) for p, n in found if not any(path_key(p) == path_key(r) for r in roots)]
    return sorted(found, key=lambda t: path_key(t[0]))


def disk_tracks(roots, cancelled=lambda: False):
    """Every music file under the scanned folders as {path_key: (path, size)}, read from the folder listings only
    (quick, the files themselves are not opened). Folders that cannot be read are returned in the second value."""
    out, bad = {}, []
    for root in roots:
        if not os.path.isdir(root):
            bad.append(root)
            continue
        for dirpath, _dirs, files in os.walk(root, onerror=lambda e: bad.append(getattr(e, "filename", "")),):
            if cancelled():
                return out, bad
            for f in files:
                if f.startswith("._") or Path(f).suffix.lower() not in EXTS:
                    continue
                p = os.path.join(dirpath, f)
                try:
                    out[path_key(p)] = (norm_path(p), os.stat(p).st_size)
                except OSError:
                    pass
    return out, bad


def sync_plan(db_rows, disk, roots, unreadable=()):
    """Compare the library with the disk. db_rows: [(path, size)]. Returns a dict:
    new [path], gone [path], moved {old path: new path}, changed [path] (same place, different size).
    A file that vanished from one place and appeared in another with the same name and size (or, failing that, a
    size no other missing file has) is a move, so its loudness and explicit-content results are kept.
    Folders in `unreadable`, and everything inside them, are left alone."""
    skip = [inside_predicate(r) for r in unreadable if r]
    inside = [inside_predicate(r) for r in roots]
    db = {}
    for p, size in db_rows:
        k = path_key(p)
        if any(f(k) for f in inside) and not any(f(k) for f in skip):
            db[k] = (p, size)
    gone_k = [k for k in db if k not in disk]
    new_k = [k for k in disk if k not in db]
    changed = [db[k][0] for k in db if k in disk and db[k][1] is not None and db[k][1] != disk[k][1]]
    moved, used_g, used_n = {}, set(), set()
    for keyf in (lambda p, s: (Path(str(p)).name.lower(), s), lambda p, s: s):
        gmap, nmap = {}, {}
        for k in gone_k:
            if k not in used_g:
                gmap.setdefault(keyf(*db[k]), []).append(k)
        for k in new_k:
            if k not in used_n:
                nmap.setdefault(keyf(*disk[k]), []).append(k)
        for key, gs in gmap.items():
            ns = nmap.get(key, [])
            if len(gs) == 1 and len(ns) == 1:
                moved[db[gs[0]][0]] = disk[ns[0]][0]
                used_g.add(gs[0]); used_n.add(ns[0])
    return {"new": [disk[k][0] for k in new_k if k not in used_n],
            "gone": [db[k][0] for k in gone_k if k not in used_g],
            "moved": moved, "changed": changed}


def apply_moves(con, moved):
    """Point the library and the playlists at the files' new places."""
    con.executemany("UPDATE playlist_items SET path=? WHERE path=?", [(n, o) for o, n in moved.items()])
    for o, n in moved.items():
        con.execute("DELETE FROM tracks WHERE path=?", (n,))          # (never left over, but keeps the rename safe)
    con.executemany("UPDATE tracks SET path=? WHERE path=?", [(n, o) for o, n in moved.items()])
    con.commit()


def forget_playlist_paths(con, paths):
    """Files were deleted: their playlist entries become songs you do not have."""
    con.executemany("UPDATE playlist_items SET status='missing', path=NULL, note='file was deleted', locked=0 WHERE path=?",
                    [(p,) for p in paths])


def has_subfolder(path):
    """True if a folder has at least one folder inside it. Stops at the first one it finds, so it is quick for
    folders that have subfolders; a folder holding only files has to be read through (run it in the background)."""
    try:
        with os.scandir(path) as it:
            return any(e.is_dir(follow_symlinks=False) and not e.name.startswith((".", "$")) for e in it)
    except OSError:
        return False


def folders_with_subfolders(counts):
    """From folder_counts(): the folders (as path_key) that are known to have a folder with tracks directly below
    them, which needs no reading from disk."""
    return {_key(_pure(k).parent) for k in counts}


# ------------------------------------------------------------------ genres from audio
# A fingerprint identifies the RECORDING (through AcoustID); MusicBrainz, a free community database, knows that
# recording's genres and tags. Those tags are of every kind ("seen live", "female vocalists", "2010s"), so only the ones
# that match the genre list in genres.txt are used, and the most specific well-supported sub-genre is chosen.
# DJ edits and unreleased tracks are often not in the database; then the artist's genres are used instead.
class NetworkError(RuntimeError):
    """The internet could not be reached (as opposed to a service that answered with a refusal)."""


class GenreError(Exception):
    """The genre lookup could not run (the message says why)."""


def genres_file():
    """The editable genre list: your copy in the data folder, else the one shipped with the program (copied into
    your data folder on first use by the packaged app, so you can edit it)."""
    mine = data_dir() / "genres.txt"
    if mine.exists():
        return mine
    bundled = resource_path("genres.txt")
    if bundled.exists():
        if is_frozen():
            try:
                shutil.copy2(bundled, mine)
                return mine
            except OSError:
                pass
        return bundled
    return mine


def tag_key(s):
    """A tag boiled down for matching: no accents or capitals, hyphens and punctuation become spaces ('Hip-Hop' ->
    'hip hop'), but & is kept ('R&B')."""
    return re.sub(r"[^a-z0-9&]+", " ", _fold(s or "").lower()).strip()


class GenreTable:
    """The genres from genres.txt: their parents, and every spelling that means the same genre."""

    def __init__(self, text):
        self.parent, self.canon, self.children = {}, {}, {}
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.split("|")]
            name = parts[0]
            if not name:
                continue
            self.parent[name] = parts[1] if len(parts) > 1 else ""
            for alias in [name] + (parts[2].split(",") if len(parts) > 2 else []):
                key = tag_key(alias)
                if key:
                    self.canon.setdefault(key, name)
        for name, par in list(self.parent.items()):
            if par:
                self.parent.setdefault(par, "")                  # a parent that is not listed is a broad genre
                self.children.setdefault(par, set()).add(name)
        self._fam = {}

    def top(self, name):
        seen = set()
        while self.parent.get(name) and name not in seen:
            seen.add(name)
            name = self.parent[name]
        return name

    def ancestors(self, name):
        out, seen = [], set()
        while self.parent.get(name) and name not in seen:
            seen.add(name)
            name = self.parent[name]
            out.append(name)
        return out

    def descendants(self, name):
        out, todo = set(), list(self.children.get(name, ()))
        while todo:
            g = todo.pop()
            if g not in out:
                out.add(g)
                todo += list(self.children.get(g, ()))
        return out


_GENRES = {"stamp": None, "table": None}


def genre_table():
    path = genres_file()
    try:
        stamp = (str(path), path.stat().st_mtime)
    except OSError:
        raise GenreError("The genre list (genres.txt) was not found.")
    if _GENRES["stamp"] != stamp:
        _GENRES["table"], _GENRES["stamp"] = GenreTable(path.read_text(encoding="utf-8")), stamp
    return _GENRES["table"]


def canon_genre(tag):
    """The genre from genres.txt that a tag means, or None for tags that are not genres."""
    return genre_table().canon.get(tag_key(tag))


def genre_scores(sources):
    """{genre: score} from [(weight, [(tag, votes), ...]), ...]. Only tags that are genres count; many votes help,
    but with diminishing returns so one popular tag cannot drown out the rest."""
    t, scores = genre_table(), {}
    for weight, tags in sources:
        for name, votes in tags:
            g = t.canon.get(tag_key(name))
            v = 1 if votes is None else votes
            if g and v > 0:
                scores[g] = scores.get(g, 0.0) + weight * (v ** 0.5)
    return scores


def choose_genre(scores, level="semi"):
    """(genre, confidence 0-1, other genres [(name, score)]) from {genre: score}.

    level 'broad' gives the broad genre (Electronic, Hip Hop); 'semi' (the default) goes down to a sub-genre (Deep
    House, Trap) when one clearly leads its siblings and has real support; 'specific' goes down on weaker evidence."""
    if not scores:
        return "", 0.0, []
    t = genre_table()
    total = sum(scores.values())
    fam = {}

    def family(g):
        if g not in fam:
            fam[g] = scores.get(g, 0.0) + sum(family(k) for k in t.children.get(g, ()))
        return fam[g]

    roots = {t.top(g) for g in scores}
    current = max(roots, key=lambda g: (family(g), g))
    if level != "broad":
        dominate, support = (0.55, 0.4) if level == "semi" else (0.34, 0.2)
        while True:
            kids = [(k, family(k)) for k in t.children.get(current, ()) if family(k) > 0]
            if not kids:
                break
            kid, kscore = max(kids, key=lambda kv: (kv[1], kv[0]))
            share = kscore / sum(s for _, s in kids)
            reference = max(scores.get(current, 0.0), family(current) * 0.5)
            if share >= dominate and kscore >= support * reference:
                current = kid
            else:
                break
    related = {current, *t.ancestors(current), *t.descendants(current)}
    conf = sum(s for g, s in scores.items() if g in related) / total
    if total < 3:
        conf *= 0.6                                              # very little evidence either way
    alts = sorted(((g, s) for g, s in scores.items() if g not in related), key=lambda gs: (-gs[1], gs[0]))[:5]
    return current, min(1.0, conf), alts


class KVCache:
    """Answers already fetched from the lookup services, so a repeated scan only asks about what is new."""

    def __init__(self, data=None):
        self.data, self.new = dict(data or {}), {}

    def get(self, key):
        return self.data.get(key)

    def put(self, key, value):
        self.data[key] = self.new[key] = value


def ensure_kv_table(con):
    con.execute("CREATE TABLE IF NOT EXISTS kv_cache(key TEXT PRIMARY KEY, value TEXT, fetched REAL)")


def load_kv(con, max_age_days=180):
    cutoff = time.time() - max_age_days * 86400
    return KVCache({k: json.loads(v) for k, v, f in con.execute("SELECT key, value, fetched FROM kv_cache") if f and f > cutoff})


def store_kv(con, cache):
    now = time.time()
    con.executemany("INSERT OR REPLACE INTO kv_cache(key, value, fetched) VALUES(?,?,?)",
                    [(k, json.dumps(v), now) for k, v in cache.new.items()])
    con.commit()
    cache.new.clear()


MB_API = "https://musicbrainz.org/ws/2"
_MB_LAST = [0.0]


def musicbrainz_agent():
    """MusicBrainz asks every program to identify itself, ideally with a way to contact the person using it."""
    contact = os.environ.get("MUSICBRAINZ_CONTACT") or str(load_settings().get("musicbrainz_contact") or "") or "personal DJ library tool"
    return f"crate/{VERSION} ( {contact} )"


def _mb_get(path, params):
    """JSON from MusicBrainz, keeping to its limit of one request a second (it answers 503 if you go faster)."""
    import urllib.parse
    url = f"{MB_API}/{path}?" + urllib.parse.urlencode({**params, "fmt": "json"})
    for attempt in range(4):
        wait = _MB_LAST[0] + 1.1 - time.time()
        if wait > 0:
            time.sleep(wait)
        try:
            status, data, _ = _request_json(url, {"User-Agent": musicbrainz_agent(), "Accept": "application/json"})
        except PlaylistError as e:
            raise GenreError(str(e))
        _MB_LAST[0] = time.time()
        if status == 200:
            return data
        if status == 404:
            return {}
        if status in (429, 503):
            time.sleep(5 * (attempt + 1))
            continue
        raise GenreError(f"MusicBrainz answered with error {status}.")
    raise GenreError("MusicBrainz is busy (it limits how fast programs may ask). Try again in a few minutes.")


def mb_lookup(kind, mbid, cache):
    """{'genres': [[name, votes]], 'tags': [[name, votes]]} for a recording or an artist."""
    key = f"mb{kind}:{mbid}"
    hit = cache.get(key)
    if hit is not None:
        return hit
    data = _mb_get(f"{kind}/{mbid}", {"inc": "genres+tags"})
    out = {"genres": [[g.get("name", ""), g.get("count", 1)] for g in data.get("genres") or []],
           "tags": [[g.get("name", ""), g.get("count", 1)] for g in data.get("tags") or []]}
    cache.put(key, out)
    return out


def mb_artist_by_name(name, cache):
    """The MusicBrainz id of an artist found by name (only if the match is exact), else ''."""
    key = f"mbname:{tag_key(name)}"
    hit = cache.get(key)
    if hit is not None:
        return hit["id"]
    q = name.replace("\\\\", " ").replace('"', " ")
    data = _mb_get("artist", {"query": f'artist:"{q}"', "limit": 3})
    found = next((a["id"] for a in data.get("artists") or [] if int(a.get("score", 0)) >= 90 and tag_key(a.get("name")) == tag_key(name)), "")
    cache.put(key, {"id": found})
    return found


def parse_acoustid_recordings(resp, min_score=0.6, groups=False):
    """[(score, recording id, [artist ids])] for the recordings AcoustID thinks this is, best first. Only those
    close to the best score are kept. With groups=True each also has the albums (release groups) it is on, as a
    fourth item: [{'id', 'title', 'type', 'secondary'}]."""
    out = []
    for res in resp.get("results") or []:
        score = float(res.get("score") or 0)
        if score < min_score:
            continue
        for rec in res.get("recordings") or []:
            if rec.get("id"):
                albums = [{"id": g["id"], "title": g.get("title", ""), "type": g.get("type", ""),
                           "secondary": g.get("secondarytypes") or []} for g in rec.get("releasegroups") or [] if g.get("id")]
                out.append((score, rec["id"], [a["id"] for a in rec.get("artists") or [] if a.get("id")], albums))
    out.sort(key=lambda r: -r[0])
    keep = [r for r in out if out and r[0] >= out[0][0] - 0.15][:3]
    return keep if groups else [r[:3] for r in keep]


def identify_recordings(path, key, cache, groups=False):
    """The recordings a file is, from its audio (with groups=True, also the albums each is on). None if the audio
    could not be read."""
    st = os.stat(path)
    ck = f"acoustid:{path}|{st.st_size}|{int(st.st_mtime)}"
    hit = cache.get(ck)
    if hit is not None and (not groups or all(len(h) >= 4 for h in hit)):
        return [tuple(h) if groups else tuple(h[:3]) for h in hit]
    try:
        dur, fp = fingerprint_file(path)
    except FingerprintError:
        return None
    full = parse_acoustid_recordings(acoustid_lookup(fp, dur, key), groups=True)
    cache.put(ck, [list(r) for r in full])
    return full if groups else [r[:3] for r in full]


def genre_for_track(row, key, cache, level="semi"):
    """Find a genre for one track from its audio. Returns {'genre', 'conf', 'alts', 'source', 'evidence', 'note'};
    genre is '' when nothing usable was found."""
    recs = identify_recordings(row["path"], key, cache)
    if recs is None:
        return {"genre": "", "conf": 0.0, "alts": [], "source": "", "evidence": "", "note": "the audio could not be read"}
    sources, used = [], []
    for score, rid, _ in recs[:2]:
        info = mb_lookup("recording", rid, cache)
        names = {tag_key(g[0]) for g in info["genres"]}
        sources += [(3.0, info["genres"]), (1.0, [t for t in info["tags"] if tag_key(t[0]) not in names])]
    scores = genre_scores(sources)
    if scores:
        used.append("recording")
    if sum(scores.values()) < 4:                                  # thin evidence (one lone vote): add the artist's genres
        artist_ids = list(dict.fromkeys(a for _, _, ids in recs[:2] for a in ids))[:1]
        if not artist_ids and row["artist"]:
            found = mb_artist_by_name(row["artist"], cache)
            artist_ids = [found] if found else []
        for aid in artist_ids:
            info = mb_lookup("artist", aid, cache)
            names = {tag_key(g[0]) for g in info["genres"]}
            sources += [(1.5, info["genres"]), (0.5, [t for t in info["tags"] if tag_key(t[0]) not in names])]
        scores = genre_scores(sources)
        if artist_ids and scores:
            used.append("artist")
    if not scores:
        why = "this recording was not found in the database" if not recs else "no usable genre information"
        return {"genre": "", "conf": 0.0, "alts": [], "source": "", "evidence": "", "note": why}
    genre, conf, alts = choose_genre(scores, level)
    top = sorted(scores.items(), key=lambda gs: -gs[1])[:3]
    return {"genre": genre, "conf": conf, "alts": alts, "source": " + ".join(used), "evidence": ", ".join(g for g, _ in top),
            "note": "from " + (" and ".join(f"the {u}'s" if u == "artist" else "the recording's" for u in used)) + " tags"}


def scan_genres(rows, key, level="semi", cache=None, progress=None, stop=None):
    """Find a genre for each track. Returns (results aligned with rows (None where it was not reached), errors).
    Pure work with no database use, so it can run in a background thread; the cache holds what was fetched."""
    cache = cache if cache is not None else KVCache()
    results, errors, failures = [], [], 0

    def abort(message, bad_key=False):
        err = GenreError(message)
        err.results, err.errors = results + [None] * (len(rows) - len(results)), errors      # keep what was found so far
        err.bad_key = bad_key
        raise err

    for n, row in enumerate(rows, 1):
        if stop is not None and stop.is_set():
            results += [None] * (len(rows) - len(results))
            break
        if progress:
            progress(n, len(rows), row)
        try:
            results.append(genre_for_track(row, key, cache, level))
            failures = 0
        except NetworkError as e:                                 # no internet for this one: a failed lookup, not a crash
            failures += 1
            results.append(None)
            errors.append(f"{Path(row['path']).name}: {e}")
        except RuntimeError as e:                                 # the AcoustID service refused (e.g. a wrong key)
            msg = str(e)
            if "invalid" in msg.lower() or "key" in msg.lower():
                abort(f"AcoustID refused the request ({msg}). The key has to be an application key (not the user key shown "
                      "on your AcoustID profile page). Open Setup > AcoustID key… to fix it.", bad_key=True)
            failures += 1
            results.append(None)
            errors.append(f"{Path(row['path']).name}: {msg}")
        except GenreError as e:
            failures += 1
            results.append(None)
            errors.append(f"{Path(row['path']).name}: {e}")
        if failures >= 5:
            abort("Five lookups in a row failed, so the scan was stopped. Check your internet connection. "
                  "What was found so far is kept.")
    return results, errors


# ------------------------------------------------------------------ Discogs
# Discogs is a huge community database of releases. Its "genre" and "style" labels (style = Deep House, Tech House,
# Funky House ...) suit DJ music well, and it also knows the release year. A free personal access token (Discogs account
# > Settings > Developers > Generate new token) lets a program ask about 60 questions a minute.
DISCOGS_API = "https://api.discogs.com"
_DC_LAST = [0.0]


def discogs_token():
    return (os.environ.get("DISCOGS_TOKEN") or load_settings().get("discogs_token") or "").strip()


def _discogs_get(path, params, token):
    """JSON from Discogs, keeping to its limit (about one request a second with a token)."""
    import urllib.parse
    url = f"{DISCOGS_API}/{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
    for attempt in range(4):
        wait = _DC_LAST[0] + 1.1 - time.time()
        if wait > 0:
            time.sleep(wait)
        try:
            status, data, _ = _request_json(url, {"User-Agent": musicbrainz_agent(), "Authorization": f"Discogs token={token}"})
        except PlaylistError as e:
            raise NetworkError(str(e))
        _DC_LAST[0] = time.time()
        if status == 200:
            return data
        if status == 404:
            return {}
        if status == 401:
            err = GenreError("Discogs did not accept the token. Open Setup > Discogs token… and paste a personal access token.")
            err.bad_key = True
            raise err
        if status == 429:
            time.sleep(20 * (attempt + 1))
            continue
        raise GenreError(f"Discogs answered with error {status}.")
    raise GenreError("Discogs is limiting how fast programs may ask. Wait a minute and try again.")


def discogs_check_token(token):
    """('ok', username) | ('invalid', why) | ('offline', why)."""
    try:
        data = _discogs_get("oauth/identity", {}, token)
    except NetworkError as e:
        return "offline", str(e)
    except GenreError as e:
        return ("invalid", str(e)) if getattr(e, "bad_key", False) else ("offline", str(e))
    return ("ok", data.get("username", "")) if data else ("invalid", "no answer")


def discogs_lookup(artist, title, token, cache):
    """What Discogs says about this song: {'styles': [[name, n]], 'genres': [[name, n]], 'year': '2019' or '', 'label': '',
    'n': releases matched}. Only releases credited to this artist count (not compilations of various artists)."""
    a, t = lyric_artist(artist), lyric_title(strip_prefixes(title or ""))
    key = f"dc:{tag_key(a)}|{tag_key(t)}"
    hit = cache.get(key)
    if hit is not None:
        return hit
    out = {"styles": [], "genres": [], "year": "", "label": "", "n": 0}
    if len(norm(a)) >= 2 and len(norm(t)) >= 2:
        data = _discogs_get("database/search", {"type": "release", "artist": a, "track": t, "per_page": 25}, token)
        want = norm(a)
        styles, genres, years = Counter(), Counter(), []
        label_of = {}
        for r in data.get("results") or []:
            head = norm((r.get("title") or "").split(" - ", 1)[0])
            if not head or not (want == head or want in head.split() or f" {want} " in f" {head} "):
                continue
            out["n"] += 1
            styles.update(r.get("style") or [])
            genres.update(r.get("genre") or [])
            y = str(r.get("year") or "")
            if re.fullmatch(r"(19|20)\d\d", y):
                years.append(int(y))
                label_of.setdefault(int(y), (r.get("label") or [""])[0])
        out["styles"], out["genres"] = [list(x) for x in styles.most_common()], [list(x) for x in genres.most_common()]
        if years:
            out["year"] = str(min(years))
            out["label"] = label_of.get(min(years), "")
    cache.put(key, out)
    return out


def discogs_for_track(row, token, cache, level="semi"):
    """Like genre_for_track, from Discogs. Also 'year' (a year tag to offer) and 'have_year' (the file has one already)."""
    base = {"genre": "", "conf": 0.0, "alts": [], "source": "Discogs", "evidence": "", "year": "", "label": "", "have_year": ""}
    artist, title = row["artist"] or "", row["title"] or ""
    if not (artist and title):
        guess = guess_from_filename(row["path"])
        artist, title = artist or guess.get("artist", ""), title or guess.get("title", "")
    if not (artist and title):
        return {**base, "note": "needs an artist and a title"}
    info = discogs_lookup(artist, title, token, cache)
    if not info["n"]:
        return {**base, "note": "not found on Discogs"}
    scores = genre_scores([(2.0, info["styles"]), (1.0, info["genres"])])
    have_year = ""
    if Path(row["path"]).suffix.lower() not in RAW_ID3:
        try:
            f = mutagen.File(row["path"], easy=True)
            have_year = str((getattr(f, "tags", None) or {}).get("date", [""])[0])[:4]
        except Exception:
            have_year = ""
    res = {**base, "year": info["year"] if Path(row["path"]).suffix.lower() not in RAW_ID3 else "", "label": info["label"],
           "have_year": have_year}
    if not scores:
        return {**res, "note": f"found on Discogs ({info['n']} releases) but with no genre from your list"}
    genre, conf, alts = choose_genre(scores, level)
    if info["n"] == 1:
        conf *= 0.75
    top = sorted(scores.items(), key=lambda gs: -gs[1])[:3]
    return {**res, "genre": genre, "conf": conf, "alts": alts, "evidence": ", ".join(g for g, _ in top),
            "note": f"from {info['n']} Discogs release{'s' if info['n'] != 1 else ''}"
                    + (f", first released {info['year']}" if info["year"] else "") + (f" on {info['label']}" if info["label"] else "")}


def scan_discogs(rows, token, level="semi", cache=None, progress=None, stop=None):
    """Find a genre (and year) on Discogs for each track. Returns (results aligned with rows, errors)."""
    cache = cache if cache is not None else KVCache()
    results, errors, failures = [], [], 0
    for n, row in enumerate(rows, 1):
        if stop is not None and stop.is_set():
            results += [None] * (len(rows) - len(results))
            break
        if progress:
            progress(n, len(rows), row)
        try:
            results.append(discogs_for_track(row, token, cache, level))
            failures = 0
        except NetworkError as e:
            failures += 1
            results.append(None)
            errors.append(f"{Path(row['path']).name}: {e}")
        except GenreError as e:
            if getattr(e, "bad_key", False):
                err = GenreError(str(e))
                err.results, err.errors, err.bad_key = results + [None] * (len(rows) - len(results)), errors, True
                raise err
            failures += 1
            results.append(None)
            errors.append(f"{Path(row['path']).name}: {e}")
        if failures >= 5:
            err = GenreError("Five lookups in a row failed, so the scan was stopped. Check your internet connection. "
                             "What was found so far is kept.")
            err.results, err.errors, err.bad_key = results + [None] * (len(rows) - len(results)), errors, False
            raise err
    return results, errors


# ------------------------------------------------------------------ artwork
# AcoustID identifies the recording from its sound and says which albums it is on (MusicBrainz "release groups"); the
# Cover Art Archive, a free service, has the front covers of those albums. For songs it cannot place, Deezer is asked
# by artist and title, but only an answer that is clearly the same song and version is trusted.
class ArtworkError(GenreError):
    """The artwork lookup could not run (the message says why)."""


CAA_API = "https://coverartarchive.org"
IMAGE_MAGIC = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"))
ARTWORK_EXTS = {".mp3", ".flac", ".wav", ".aiff", ".aif", ".m4a", ".mp4"}      # what a picture can be embedded in
ART_SIZES = {"medium": 500, "large": 1200}                 # the Cover Art Archive offers 250, 500 and 1200 pixels


def image_type(data):
    """'image/jpeg' or 'image/png' by looking at the first bytes, else None (so a web page is never saved as a cover)."""
    for magic, mime in IMAGE_MAGIC:
        if data[:len(magic)] == magic:
            return mime
    return None


def image_size(data):
    """(width, height) of a JPEG or PNG, or (0, 0) if it cannot be told."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", data[16:24])
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    except (struct.error, IndexError):
        pass
    return 0, 0


def _http_bytes(url, limit=10_000_000, timeout=25):
    """(status, bytes) for a web address; the bytes are cut off just past `limit`. Raises PlaylistError if offline."""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(limit + 1)
    except urllib.error.HTTPError as e:
        return e.code, b""
    except (urllib.error.URLError, OSError) as e:
        raise PlaylistError(f"Could not connect ({getattr(e, 'reason', e)}). Check your internet connection.")


def fetch_image(url, limit=10_000_000):
    """The bytes of a JPEG or PNG on the web, or None if there is none (or it is not a picture or is too large)."""
    status, data = _http_bytes(url, limit)
    if status != 200 or len(data) > limit or not image_type(data):
        return None
    return data


def release_groups_ranked(groups, album=""):
    """[(release group id, title)] for a recording, best first: the album you have tagged comes first, then original
    albums and singles, and compilations, live albums, remixes and the like last."""
    want = tag_key(album)
    scored = []
    for order, g in enumerate(groups):
        title = tag_key(g.get("title", ""))
        s = 0
        if want and title:
            if title == want:
                s += 100
            elif min(len(title), len(want)) >= 5 and (want in title or title in want):
                s += 60
        s += {"album": 20, "single": 15, "ep": 10}.get((g.get("type") or "").lower(), 0)
        if any(str(x).lower() in ("compilation", "live", "remix", "dj-mix", "mixtape/street", "soundtrack", "demo",
                                  "spokenword", "interview", "audiobook") for x in g.get("secondary") or []):
            s -= 30
        scored.append((-s, order, g["id"], g.get("title", "")))
    scored.sort()
    seen, out = set(), []
    for _, _, gid, title in scored:
        if gid not in seen:
            seen.add(gid)
            out.append((gid, title))
    return out


def caa_front(group_id, pixels, cache):
    """The front cover of a MusicBrainz release group, as bytes, or None if the archive has none. Misses are remembered."""
    key = f"caa:{group_id}"
    if cache.get(key) == {"none": True}:
        return None
    status, data = _http_bytes(f"{CAA_API}/release-group/{group_id}/front-{pixels}")
    if status == 200 and image_type(data):
        return data
    if status in (200, 404):
        cache.put(key, {"none": True})
        return None
    raise ArtworkError(f"The Cover Art Archive answered with error {status}.")


def deezer_cover(artist, title, duration, large=False):
    """(picture address, album title) of the cover Deezer has for this song, only when Deezer's answer is clearly the
    same song, version and artists (decided by the same rules as matching a playlist). Otherwise None."""
    import urllib.error
    import urllib.parse
    if not (artist and title):
        return None
    q = f'artist:"{artist.replace(chr(34), " ")}" track:"{title.replace(chr(34), " ")}"'
    try:
        data = _get_json("https://api.deezer.com/search?" + urllib.parse.urlencode({"q": q, "limit": 10}))
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ArtworkError(f"Could not reach Deezer ({getattr(e, 'reason', e)}).")
    time.sleep(0.2)
    items = [it for it in (data.get("data") or []) if isinstance(it, dict)] if isinstance(data, dict) else []
    rows = [{"path": f"deezer/{i}", "ext": ".mp3", "size": 0, "bitrate": 0, "content": None, "content_src": None,
             "artist": (it.get("artist") or {}).get("name", ""), "title": it.get("title", ""),
             "album": (it.get("album") or {}).get("title", ""), "duration": it.get("duration") or 0}
            for i, it in enumerate(items)]
    if not rows:
        return None
    found = match_item({"title": title, "artist": artist, "duration": duration or 0}, LibraryIndex(rows))
    if found["status"] != "have":
        return None
    album = items[int(found["path"].split("/")[1])].get("album") or {}
    url = (album.get("cover_xl") if large else None) or album.get("cover_big") or album.get("cover_medium")
    return (url, album.get("title", "")) if url else None


class ArtStore:
    """Pictures found during a scan, kept in a temporary folder (not in memory) and shared by every track of an album."""

    def __init__(self, folder=None):
        import tempfile
        self.folder = Path(folder) if folder else Path(tempfile.mkdtemp(prefix="cratecube_art_"))
        self.files = {}

    def get(self, key):
        return self.files.get(key)

    def save(self, key, data):
        if key not in self.files:
            ext = ".png" if image_type(data) == "image/png" else ".jpg"
            p = self.folder / (hashlib.md5(key.encode("utf-8")).hexdigest() + ext)
            p.write_bytes(data)
            self.files[key] = p
        return self.files[key]

    def close(self):
        shutil.rmtree(self.folder, ignore_errors=True)


def _thumbnail_pyav(src, dst, size):
    """Decode a picture with PyAV, shrink it to fit size x size, and save it as a PNG."""
    av = pyav()
    with av.open(str(src)) as c:
        frame = next(c.decode(video=0))
    scale = min(size / frame.width, size / frame.height, 1.0)
    w, h = max(1, round(frame.width * scale)), max(1, round(frame.height * scale))
    small = frame.reformat(width=w, height=h, format="rgba")
    with av.open(str(dst), "w", format="image2") as out:
        st = out.add_stream("png")
        st.width, st.height, st.pix_fmt = w, h, "rgba"
        for pkt in st.encode(small):
            out.mux(pkt)
        for pkt in st.encode(None):
            out.mux(pkt)


def make_thumbnail(src, folder, size=180):
    """A small PNG of a picture, for showing on screen (the screen toolkit cannot show JPEGs). Uses Pillow if it is
    installed, else PyAV, else ffmpeg. Returns the PNG's path, or None if none can do it."""
    dst = Path(folder) / (hashlib.md5(str(src).encode("utf-8")).hexdigest() + f".{size}.png")
    if dst.exists():
        return dst
    try:
        from PIL import Image
        with Image.open(src) as im:
            im.thumbnail((size, size))
            im.convert("RGBA").save(dst, "PNG")
        return dst
    except ImportError:
        pass
    except Exception:
        return None
    if pyav() is not None:
        try:
            _thumbnail_pyav(src, dst, size)
            return dst
        except Exception:
            pass
    ff = find_tool("ffmpeg")
    if not ff:
        return None
    p = subprocess.run([ff, "-y", "-v", "error", "-i", str(src), "-vf",
                        f"scale={size}:{size}:force_original_aspect_ratio=decrease", str(dst)],
                       capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return dst if p.returncode == 0 and dst.exists() else None


def has_artwork(path):
    """Does the file carry a picture? Reads only the tags."""
    try:
        f = mutagen.File(path)
    except Exception:
        return False
    if f is None:
        return False
    if getattr(f, "pictures", None):                                  # FLAC
        return True
    tags = getattr(f, "tags", None)
    if tags is None:
        return False
    try:
        if hasattr(tags, "getall"):                                   # ID3: MP3, WAV, AIFF
            return bool(tags.getall("APIC"))
        if "covr" in tags:                                            # MP4, M4A
            return bool(tags["covr"])
        return "metadata_block_picture" in tags                       # Ogg
    except Exception:
        return False


def _put_apic(tags, data, mime, replace):
    from mutagen import id3
    if replace:
        tags.delall("APIC")
    tags.add(id3.APIC(encoding=3, mime=mime, type=3, desc="Cover", data=data))       # type 3 = front cover


def write_artwork(path, data, replace=True):
    """Embed a JPEG or PNG as the file's front cover (replacing any picture it has, unless replace is false).
    Works for MP3, WAV, AIFF, FLAC and M4A; raises ValueError for anything else."""
    mime = image_type(data)
    if not mime:
        raise ValueError("that is not a JPEG or PNG picture")
    ext = Path(path).suffix.lower()
    if ext == ".mp3":
        from mutagen import id3
        try:
            tags = id3.ID3(path)
        except id3.ID3NoHeaderError:
            tags = id3.ID3()
        _put_apic(tags, data, mime, replace)
        tags.save(path)
    elif ext in RAW_ID3:
        f = mutagen.File(path)
        if f is None:
            raise ValueError("unreadable file")
        if f.tags is None:
            f.add_tags()
        _put_apic(f.tags, data, mime, replace)
        f.save()
    elif ext == ".flac":
        from mutagen.flac import FLAC, Picture
        f = FLAC(path)
        pic = Picture()
        pic.type, pic.mime, pic.desc, pic.data, pic.depth = 3, mime, "Cover", data, 24
        pic.width, pic.height = image_size(data)
        if replace:
            f.clear_pictures()
        f.add_picture(pic)
        f.save()
    elif ext in (".m4a", ".mp4"):
        from mutagen.mp4 import MP4, MP4Cover
        f = MP4(path)
        if f.tags is None:
            f.add_tags()
        cover = MP4Cover(data, imageformat=MP4Cover.FORMAT_PNG if mime == "image/png" else MP4Cover.FORMAT_JPEG)
        f.tags["covr"] = [cover] if replace else list(f.tags.get("covr") or []) + [cover]
        f.save()
    else:
        raise ValueError(f"Artwork cannot be added to {ext or 'this kind of'} files yet.")


def artwork_for_track(row, key, cache, store, size="medium", use_acoustid=True):
    """Find a front cover for one track. Returns {'file', 'mime', 'source', 'album', 'dims'} when found, or {'note': why}."""
    pixels = ART_SIZES.get(size, 500)
    if use_acoustid and key:
        recs = identify_recordings(row["path"], key, cache, groups=True)
        if recs:
            groups = [g for r in recs[:2] for g in r[3]]
            for gid, title in release_groups_ranked(groups, row["album"] if "album" in row.keys() else ""):
                skey = f"caa:{gid}:{pixels}"
                path = store.get(skey)
                if path is None:
                    data = caa_front(gid, pixels, cache)
                    if data is None:
                        continue
                    path = store.save(skey, data)
                data = path.read_bytes()
                return {"file": path, "mime": image_type(data), "source": "Cover Art Archive", "album": title, "dims": image_size(data)}
    hit = deezer_cover(row["artist"], row["title"], row["duration"], large=(size == "large"))
    if hit:
        url, album = hit
        skey = f"deezer:{url}"
        path = store.get(skey)
        if path is None:
            data = fetch_image(url)
            path = store.save(skey, data) if data else None
        if path is not None:
            data = path.read_bytes()
            return {"file": path, "mime": image_type(data), "source": "Deezer", "album": album, "dims": image_size(data)}
    if not (row["artist"] and row["title"]) and not (use_acoustid and key):
        return {"note": "needs an artist and title (or AcoustID) to look up"}
    return {"note": "no cover art found"}


def scan_artwork(rows, key, size="medium", replace=False, cache=None, store=None, progress=None, stop=None, use_acoustid=True):
    """Find a cover for each track. Returns (results aligned with rows, errors); a result is None where it was not
    reached or failed, else a dict with 'status': 'has' (already has a picture), 'found' or 'none'."""
    cache = cache if cache is not None else KVCache()
    store = store if store is not None else ArtStore()
    results, errors, failures = [], [], 0

    def abort(message, bad_key=False):
        err = ArtworkError(message)
        err.results, err.errors, err.bad_key = results + [None] * (len(rows) - len(results)), errors, bad_key
        raise err

    for n, row in enumerate(rows, 1):
        if stop is not None and stop.is_set():
            results += [None] * (len(rows) - len(results))
            break
        if progress:
            progress(n, len(rows), row)
        try:
            if Path(row["path"]).suffix.lower() not in ARTWORK_EXTS:
                results.append({"status": "unsupported"})
                continue
            if not replace and has_artwork(row["path"]):
                results.append({"status": "has"})
                continue
            res = artwork_for_track(row, key, cache, store, size, use_acoustid)
            res["status"] = "found" if res.get("file") else "none"
            results.append(res)
            failures = 0
        except NetworkError as e:
            failures += 1
            results.append(None)
            errors.append(f"{Path(row['path']).name}: {e}")
        except RuntimeError as e:                                       # AcoustID refused (for instance a wrong key)
            if "invalid" in str(e).lower() or "key" in str(e).lower():
                abort(f"AcoustID refused the request ({e}). The key has to be an application key (not the user key shown "
                      "on your AcoustID profile page). Open Setup > AcoustID key… to fix it.", bad_key=True)
            failures += 1
            results.append(None)
            errors.append(f"{Path(row['path']).name}: {e}")
        except (GenreError, PlaylistError, OSError) as e:
            failures += 1
            results.append(None)
            errors.append(f"{Path(row['path']).name}: {e}")
        if failures >= 5:
            abort("Five lookups in a row failed, so the search was stopped. Check your internet connection. "
                  "What was found so far is kept.")
    return results, errors


# ---- clean / explicit in the song title (Serato and Rekordbox cannot show this app's Content column, but they do show titles)
_CONTENT_WORDS = r"(?:clean|explicit|dirty)(?:\s+(?:version|edit|ver\.?))?"
_CONTENT_MARK = re.compile(r"[\(\[]\s*" + _CONTENT_WORDS + r"\s*[\)\]]|\s[-–]\s*" + _CONTENT_WORDS + r"\s*$", re.I)


def has_content_label(title):
    return bool(_CONTENT_MARK.search(title or ""))


def add_content_label(title, content, style="paren", explicit_word="Explicit"):
    """The title with its clean / explicit label added: 'Song' -> 'Song (Clean)'. Unchanged if it already has such a
    label, the content is not Clean or Explicit, or explicit tracks are not to be labelled (explicit_word empty).
    style: 'paren' (Clean), 'bracket' [Clean] or 'dash' - Clean."""
    t = (title or "").strip()
    if not t or content not in ("Clean", "Explicit") or has_content_label(t):
        return t
    word = "Clean" if content == "Clean" else (explicit_word or "")
    if not word:
        return t
    return t + {"paren": f" ({word})", "bracket": f" [{word}]", "dash": f" - {word}"}[style]


def remove_content_label(title):
    """The title without a '(Clean)', '[Explicit]', '(Dirty Version)' or '- Clean' label."""
    t = re.sub(r"\s*[\(\[]\s*" + _CONTENT_WORDS + r"\s*[\)\]]", "", title or "", flags=re.I)
    t = re.sub(r"\s+[-–]\s*" + _CONTENT_WORDS + r"\s*$", "", t, flags=re.I)
    return t.strip()


# ---- the order folders are shown in
# Folders are listed alphabetically unless you arranged them: the scanned folders in the order of the scanned-folder
# list, and the folders inside any folder in the order saved here (by parent folder). Folders you never placed
# follow, alphabetically.
def folder_order():
    v = load_settings().get("folder_order")
    return v if isinstance(v, dict) else {}


def order_children(parent, names):
    """The names of the folders inside `parent`, in the order they should be shown."""
    saved = folder_order().get(path_key(parent))
    if not isinstance(saved, list) or not saved:
        return list(names)
    rank = {k: i for i, k in enumerate(saved)}
    return sorted(names, key=lambda n: (rank.get(path_key(str(_pure(parent).joinpath(n))), len(rank)), n.lower()))


def save_folder_order(parent, child_paths):
    order = folder_order()
    order[path_key(parent)] = [path_key(c) for c in child_paths]
    save_setting("folder_order", order)


def clear_folder_order(parent):
    order = folder_order()
    if order.pop(path_key(parent), None) is not None:
        save_setting("folder_order", order)


def moved_in_list(items, moving, target, after):
    """items with `moving` taken out and put just before (or, with after=True, just after) `target`."""
    mk, tk = path_key(moving), path_key(target)
    if mk == tk:
        return list(items)                                       # placed relative to itself: nothing changes
    rest = [x for x in items if path_key(x) != mk]
    i = next((n for n, x in enumerate(rest) if path_key(x) == tk), len(rest))
    rest.insert(i + (1 if after else 0), moving)
    return rest


def rebase_folder_order(old, new):
    """A folder was renamed or moved: carry its place (and its subfolders' arrangement) over to the new name."""
    order, out = folder_order(), {}
    for pk, lst in order.items():
        npk = path_key(rebase_path(pk, old, new)) if is_inside(pk, old) else pk
        out[npk] = [path_key(rebase_path(k, old, new)) if is_inside(k, old) else k for k in lst]
    if out != order:
        save_setting("folder_order", out)


def sort_roots():
    """Put the scanned folders back in alphabetical order."""
    save_setting("scan_roots", sorted(scan_roots(), key=lambda r: (_pure(r).name or r).lower()))


# ---- naming files from tags
RENAME_PRESETS = [("Artist - Title", "{artist} - {title}"), ("Title - Artist", "{title} - {artist}"), ("Title only", "{title}"),
                  ("BPM - Artist - Title", "{bpm} - {artist} - {title}"), ("Key - BPM - Artist - Title", "{key} - {bpm} - {artist} - {title}")]
RENAME_TOKENS = ("artist", "title", "album", "genre", "bpm", "key")


def _field(r, name):
    return r[name] if name in r.keys() and r[name] is not None else ""


def rename_values(r):
    try:
        bpm = str(round(float(_field(r, "bpm"))))
    except (TypeError, ValueError):
        bpm = ""
    return {"artist": str(_field(r, "artist")).strip(), "title": str(_field(r, "title")).strip(),
            "album": str(_field(r, "album")).strip(), "genre": str(_field(r, "genre")).strip(), "bpm": bpm,
            "key": str(_field(r, "song_key")).strip()}


def render_name(pattern, r):
    """A file name (without the ending) made from a pattern such as '{artist} - {title}' and a track's tags.
    Returns '' if the pattern has no tags in it, or any tag it uses is empty for this track (so a track with no
    artist is left alone instead of getting half a name)."""
    vals = rename_values(r)
    used = re.findall(r"\{(\w+)\}", pattern or "")
    if not used or any(not vals.get(t) for t in used):
        return ""
    return safe_filename(re.sub(r"\{(\w+)\}", lambda m: vals[m.group(1)], pattern))


def update_playlist_paths(con, old, new):
    """Keep playlists pointing at a file that was renamed or moved."""
    con.execute("UPDATE playlist_items SET path=? WHERE path=?", (str(new), str(old)))


# ------------------------------------------------------------------ playlists
# Import a playlist (CSV, pasted list, or a Deezer link), match every song against your library, and keep
# the list of songs you still need.
class PlaylistError(Exception):
    """A playlist could not be read. The message says what to do about it. For links, .service names the
    streaming service and .export_url is a page that can export that playlist to a file."""

    def __init__(self, message, service=None, export_url=None):
        super().__init__(message)
        self.service, self.export_url = service, export_url


def _decode_text(data):
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeError:
        return data.decode("cp1252", errors="replace")


def read_table(path):
    """Read a CSV / TSV / semicolon-separated file. Returns (headers, rows); every cell is text."""
    import io
    text = _decode_text(Path(path).read_bytes())
    try:
        dialect = csv.Sniffer().sniff(text[:20000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in r)]
    if not rows:
        raise PlaylistError("That file is empty.")
    return rows[0], rows[1:]


# Column names used by Spotify exporters (Exportify), TuneMyMusic, Soundiiz and hand-made lists.
COLUMN_NAMES = {
    "title": ["track name", "track title", "track", "title", "song name", "song title", "song", "name"],
    "artist": ["artist name(s)", "artist name", "artist names", "artist(s)", "artists", "artist", "performer",
               "album artist name(s)", "album artist"],
    "album": ["album name", "album title", "album", "release"],
    "duration": ["track duration (ms)", "duration (ms)", "duration_ms", "duration ms", "track duration",
                 "duration (seconds)", "duration (sec)", "duration (s)", "duration", "length", "time"],
    "isrc": ["isrc"],
    "playlist": ["playlist name", "playlist"],
}


def auto_map(headers):
    """Guess which column holds what. Returns {field: column index or None}."""
    names = [h.strip().lower() for h in headers]
    return {field: next((names.index(n) for n in options if n in names), None) for field, options in COLUMN_NAMES.items()}


def has_header(headers):
    """True if the first row looks like column names rather than a song."""
    m = auto_map(headers)
    return m["title"] is not None or (m["artist"] is not None and m["album"] is not None)


def duration_unit(header):
    h = (header or "").lower()
    if "(ms)" in h or "_ms" in h or " ms" in h:
        return "ms"
    if "(s)" in h or "(sec" in h or "second" in h:
        return "s"
    return None


def parse_duration(value, unit=None):
    """Seconds from '245000' (milliseconds), '245', '4:05' or '1:02:03'. None if it cannot be read."""
    s = str(value or "").strip()
    if not s:
        return None
    if ":" in s:
        try:
            secs = 0.0
            for part in s.split(":"):
                secs = secs * 60 + float(part)
            return secs
        except ValueError:
            return None
    if re.fullmatch(r"\d{1,3}(,\d{3})+", s):
        s = s.replace(",", "")
    try:
        x = float(s.replace(",", "."))
    except ValueError:
        return None
    if unit == "ms":
        return x / 1000
    if unit == "s":
        return x
    return x / 1000 if x > 3600 else x           # Spotify-style exports are in milliseconds


def table_to_items(headers, rows, mapping, unit=None):
    """Turn table rows into {playlist name or None: [items]}. An item has title, artist, album, duration, isrc."""
    def cell(row, field):
        i = mapping.get(field)
        return row[i].strip() if i is not None and i < len(row) else ""

    out = {}
    for row in rows:
        title = cell(row, "title")
        if not title:
            continue
        out.setdefault(cell(row, "playlist") or None, []).append(
            {"title": title, "artist": cell(row, "artist"), "album": cell(row, "album"),
             "duration": parse_duration(cell(row, "duration"), unit), "isrc": cell(row, "isrc")})
    return out


def parse_text_list(text, order="artist-title"):
    """Items from pasted lines. order: 'artist-title' ('Daft Punk - One More Time'), 'title-artist' or 'title'."""
    items = []
    for line in (text or "").splitlines():
        s = strip_prefixes(line.strip())
        if not s or s.startswith("#"):
            continue
        parts = re.split(r"\s+[-–—]\s+", s, maxsplit=1)
        if order == "title" or len(parts) == 1:
            artist, title = "", s
        elif order == "artist-title":
            artist, title = parts
        else:
            title, artist = parts
        items.append({"title": title.strip(), "artist": artist.strip(), "album": "", "duration": None, "isrc": ""})
    return items


# ---- playlist links
EXPORT_HELP = {
    "spotify": ("Spotify does not let other programs read a playlist from a link without logging in, and I did not want to "
                "build on scraping that breaks and cuts long playlists short.\n\nThe reliable way: open Exportify "
                "(exportify.app), log in to Spotify there, export the playlist to a CSV file, then use “Import CSV…” here.",
                "https://exportify.app/"),
    "apple": ("Apple Music only shares playlist contents with a paid developer key, so a link cannot be read directly.\n\n"
              "Use a playlist converter such as TuneMyMusic or Soundiiz to export the playlist to a CSV file (check their "
              "export options), then use “Import CSV…” here.", "https://www.tunemymusic.com/"),
    "youtube": ("YouTube playlists need a developer key to read, so a link cannot be read directly.\n\nUse a playlist converter "
                "such as TuneMyMusic or Soundiiz to export the playlist to a CSV file (check their export options), then "
                "use “Import CSV…” here.", "https://www.tunemymusic.com/"),
    "tidal": ("Tidal does not offer a public way to read a playlist from a link.\n\nUse a playlist converter such as "
              "TuneMyMusic or Soundiiz to export it to a CSV file, then use “Import CSV…” here.", "https://www.tunemymusic.com/"),
    "amazon": ("Amazon Music does not offer a public way to read a playlist from a link.\n\nUse a playlist converter such as "
               "TuneMyMusic or Soundiiz to export it to a CSV file, then use “Import CSV…” here.", "https://www.tunemymusic.com/"),
    "soundcloud": ("SoundCloud needs a developer key to read a playlist from a link.\n\nUse a playlist converter such as "
                   "TuneMyMusic or Soundiiz to export it to a CSV file, then use “Import CSV…” here.", "https://www.tunemymusic.com/"),
    "other": ("That link is not from a service this app can read directly. It reads Deezer playlist links.\n\nFor other "
              "services, export the playlist to a CSV file (Exportify for Spotify, or a converter such as TuneMyMusic or "
              "Soundiiz) and use “Import CSV…”.", "https://www.tunemymusic.com/"),
}
DEEZER_PLAYLIST = re.compile(r"deezer\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?playlist/(\d+)", re.I)


def identify_service(url):
    u = (url or "").lower()
    for service, hosts in (("deezer", ("deezer.com", "deezer.page.link", "dzr.page.link")),
                           ("spotify", ("spotify.com", "spotify.link", "spotify:")),
                           ("apple", ("music.apple.com", "itunes.apple.com")),
                           ("youtube", ("youtube.com", "youtu.be", "music.youtube.com")),
                           ("tidal", ("tidal.com",)), ("amazon", ("music.amazon", "amazon.com/music")),
                           ("soundcloud", ("soundcloud.com",))):
        if any(h in u for h in hosts):
            return service
    return "other"


def _final_url(url):
    """Follow a short share link (deezer.page.link, spotify.link) to the address it leads to."""
    import urllib.error
    import urllib.request
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.geturl()
    except (urllib.error.URLError, OSError) as e:
        raise PlaylistError(f"Could not open that link ({e}).")


def fetch_deezer_playlist(url):
    """(name, items) for a public Deezer playlist link. Deezer's public API needs no key."""
    import urllib.error
    import urllib.request
    if re.search(r"page\.link", url, re.I):                       # short share link: follow it to the real address
        url = _final_url(url)
    m = DEEZER_PLAYLIST.search(url)
    if not m:
        raise PlaylistError("That does not look like a Deezer playlist link (it should contain /playlist/ and a number).")
    pid = m.group(1)

    def get(endpoint):
        try:
            data = _get_json(f"https://api.deezer.com/{endpoint}")
        except (urllib.error.URLError, OSError) as e:
            raise PlaylistError(f"Could not reach Deezer ({e}). Check your internet connection.")
        if isinstance(data, dict) and data.get("error"):
            msg = data["error"].get("message") if isinstance(data["error"], dict) else data["error"]
            raise PlaylistError(f"Deezer would not show that playlist. It may be private or deleted ({msg}).")
        return data

    info = get(f"playlist/{pid}")
    name = info.get("title") or f"Deezer playlist {pid}"
    items, index = [], 0
    while True:
        page = get(f"playlist/{pid}/tracks?index={index}&limit=100")
        data = page.get("data") or []
        for t in data:
            items.append({"title": t.get("title") or "", "artist": (t.get("artist") or {}).get("name", ""),
                          "album": (t.get("album") or {}).get("title", ""), "duration": t.get("duration"),
                          "isrc": t.get("isrc") or ""})
        if not data or not page.get("next"):
            break
        index += len(data)
        time.sleep(0.2)                                            # the free API allows a few requests per second
    if not items:
        raise PlaylistError("That Deezer playlist has no tracks (or none are public).")
    return name, items


def playlist_from_link(url):
    """(name, items) from a playlist link, or a PlaylistError explaining what to do instead."""
    service = identify_service(url)
    if service == "deezer":
        return fetch_deezer_playlist(url.strip())
    if service == "spotify":
        if not spotify_connected():
            raise SpotifyLoginNeeded("Connect your Spotify account first. Spotify only lets this app read playlists you own "
                                     "or collaborate on.", service="spotify", export_url=SPOTIFY_DASHBOARD)
        return fetch_spotify_playlist(url.strip())
    text, export = EXPORT_HELP.get(service, EXPORT_HELP["other"])
    raise PlaylistError(text.replace("\n", "\n"), service=service, export_url=export)


# ---- Spotify: your own playlists, through Spotify's official login
# Since February 2026 Spotify only lets an app read the songs of playlists the logged-in person owns or
# collaborates on (not other people's public playlists, and not Spotify's own). So there is no "paste any link"
# like Deezer; instead you connect your own account once, using your own free developer app (its owner needs
# Spotify Premium, Spotify's rule), and this reads your playlists. No secret is needed (PKCE login), only the
# app's Client ID.
SPOTIFY_PORT = 8888
SPOTIFY_REDIRECT = f"http://127.0.0.1:{SPOTIFY_PORT}/callback"      # add this exact address to your Spotify app
SPOTIFY_SCOPES = "playlist-read-private playlist-read-collaborative"
SPOTIFY_DASHBOARD = "https://developer.spotify.com/dashboard"
_SPOTIFY = {}                                                       # the current access token and when it ends
_SPOTIFY_PLAYLIST = re.compile(r"playlist[/:]([A-Za-z0-9]{22})")


class SpotifyLoginNeeded(PlaylistError):
    """Spotify is not connected (or the login ran out): the person needs to connect their account."""
    needs_login = True


def spotify_client_id():
    return (os.environ.get("SPOTIFY_CLIENT_ID") or str(load_settings().get("spotify_client_id") or "")).strip()


def spotify_connected():
    return bool(spotify_client_id() and load_settings().get("spotify_refresh_token"))


def spotify_disconnect():
    _SPOTIFY.clear()
    save_setting("spotify_refresh_token", "")


def spotify_playlist_id(text):
    """The 22-character playlist id from an open.spotify.com link, a spotify:playlist: address, or the bare id."""
    m = _SPOTIFY_PLAYLIST.search(text or "")
    if m:
        return m.group(1)
    t = (text or "").strip()
    return t if re.fullmatch(r"[A-Za-z0-9]{22}", t) else None


def _request_json(url, headers=None, data=None, timeout=25):
    """(status, parsed JSON, response headers). A GET, or a form POST when data is given. HTTP errors are returned
    rather than raised, so the caller can explain them; only a missing connection raises PlaylistError."""
    import urllib.error
    import urllib.parse
    import urllib.request
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw, status, hdrs = resp.read(), resp.status, dict(resp.headers)
    except urllib.error.HTTPError as e:
        raw, status, hdrs = e.read(), e.code, dict(e.headers or {})
    except (urllib.error.URLError, OSError) as e:
        raise PlaylistError(f"Could not connect ({e}). Check your internet connection.")
    try:
        parsed = json.loads(raw or b"{}")
    except ValueError:
        parsed = {}
    return status, parsed, hdrs


def spotify_pkce():
    """(verifier, challenge) for the login. The verifier stays here; Spotify is sent only the challenge."""
    import base64
    verifier = base64.urlsafe_b64encode(os.urandom(48)).decode().rstrip("=")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def spotify_authorize_url(client_id, challenge, state):
    import urllib.parse
    return "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode({
        "response_type": "code", "client_id": client_id, "scope": SPOTIFY_SCOPES, "redirect_uri": SPOTIFY_REDIRECT,
        "state": state, "code_challenge_method": "S256", "code_challenge": challenge})


def spotify_wait_for_code(state, port=SPOTIFY_PORT, timeout=240, stop=None):
    """Wait for the browser to come back to http://127.0.0.1:8888/callback after you approve the login; returns the code."""
    import http.server
    import urllib.parse
    got = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            if url.path != "/callback":                          # e.g. the browser asking for a tab icon
                self.send_response(404)
                self.end_headers()
                return
            q = urllib.parse.parse_qs(url.query)
            got.update(code=(q.get("code") or [""])[0], state=(q.get("state") or [""])[0], error=(q.get("error") or [""])[0])
            page = ("<html><body style='font-family:sans-serif;padding:2em'><h2>All set</h2>"
                    "<p>You can close this tab and go back to crate.</p></body></html>" if got["code"] else
                    "<html><body style='font-family:sans-serif;padding:2em'><h2>Not connected</h2><p>Go back to the app.</p></body></html>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(page.encode())

        def log_message(self, *args):
            pass

    try:
        server = http.server.HTTPServer(("127.0.0.1", port), Handler)
    except OSError as e:
        raise PlaylistError(f"Could not listen on port {port} for Spotify's reply ({e}). Close whatever is using that port "
                            "and try again.")
    server.timeout = 0.5
    deadline = time.time() + timeout
    try:
        while not got.get("code") and not got.get("error") and time.time() < deadline and not (stop and stop.is_set()):
            server.handle_request()
    finally:
        server.server_close()
    if got.get("error"):
        raise PlaylistError(f"Spotify did not connect: {got['error'].replace('_', ' ')}.")
    if not got.get("code"):
        raise PlaylistError("Spotify did not answer in time. Click Connect and approve the login in your browser.")
    if got.get("state") != state:
        raise PlaylistError("Spotify's reply did not match this request, so it was ignored for safety. Try again.")
    return got["code"]


def _spotify_store(data):
    """Keep the tokens Spotify sent."""
    _SPOTIFY["access"] = data["access_token"]
    _SPOTIFY["expires"] = time.time() + int(data.get("expires_in", 3600)) - 60
    if data.get("refresh_token"):
        save_setting("spotify_refresh_token", data["refresh_token"])


def spotify_login(client_id, stop=None, open_browser=None):
    """Connect: open Spotify's login in the browser, wait for approval, and keep the login. Returns the account's name."""
    client_id = (client_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9]{20,64}", client_id):
        raise PlaylistError("That does not look like a Client ID. It is a string of letters and numbers on your app's "
                            "Settings page in the Spotify developer dashboard.")
    save_setting("spotify_client_id", client_id)
    verifier, challenge = spotify_pkce()
    state = hashlib.sha256(os.urandom(16)).hexdigest()[:24]
    (open_browser or __import__("webbrowser").open)(spotify_authorize_url(client_id, challenge, state))
    code = spotify_wait_for_code(state, stop=stop)
    status, data, _ = _request_json("https://accounts.spotify.com/api/token", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": SPOTIFY_REDIRECT, "client_id": client_id,
        "code_verifier": verifier})
    if status != 200 or "access_token" not in data:
        raise PlaylistError("Spotify would not finish the login: " + str(data.get("error_description") or data.get("error") or status)
                            + ". Check that the Client ID is right and that " + SPOTIFY_REDIRECT + " is in the app's Redirect URIs.")
    _spotify_store(data)
    me = _spotify_get("me")
    return me.get("display_name") or me.get("id") or "your account"


def spotify_access_token():
    if _SPOTIFY.get("access") and time.time() < _SPOTIFY.get("expires", 0):
        return _SPOTIFY["access"]
    refresh, client = load_settings().get("spotify_refresh_token"), spotify_client_id()
    if not (refresh and client):
        raise SpotifyLoginNeeded("Connect your Spotify account first.", service="spotify")
    status, data, _ = _request_json("https://accounts.spotify.com/api/token", data={
        "grant_type": "refresh_token", "refresh_token": refresh, "client_id": client})
    if status != 200 or "access_token" not in data:
        _SPOTIFY.clear()
        if status in (400, 401):                                 # the login was revoked or has expired
            save_setting("spotify_refresh_token", "")
            raise SpotifyLoginNeeded("Your Spotify login has expired. Connect your account again.", service="spotify")
        raise PlaylistError(f"Spotify would not renew the login (error {status}). Try again in a minute.")
    _spotify_store(data)
    return _SPOTIFY["access"]


def _spotify_get(path):
    """GET from the Spotify Web API (a path like 'me' or a full 'next' address); handles the login and rate limits."""
    url = path if path.startswith("http") else "https://api.spotify.com/v1/" + path
    for attempt in range(4):
        status, data, hdrs = _request_json(url, {"Authorization": "Bearer " + spotify_access_token()})
        if status == 200:
            return data
        if status == 429:                                        # rate limited: wait as long as Spotify asks
            time.sleep(min(int({k.lower(): v for k, v in hdrs.items()}.get("retry-after", 2)), 30))
            continue
        if status == 401 and attempt == 0:
            _SPOTIFY.clear()                                     # the token may have just ended: renew and retry once
            continue
        msg = (data.get("error") or {}).get("message", "") if isinstance(data.get("error"), dict) else str(data.get("error") or "")
        if status in (401, 403) and "premium" in msg.lower():
            raise PlaylistError("Spotify says the account that owns your developer app needs Premium (Spotify's rule for "
                                "developer apps since February 2026).")
        if status == 401:
            raise SpotifyLoginNeeded("Your Spotify login has expired. Connect your account again.", service="spotify")
        if status in (403, 404):
            raise PlaylistError("Spotify would not show that playlist. Since February 2026 Spotify only lets an app read "
                                "playlists you own or collaborate on, not other people's public playlists or Spotify's own "
                                "(and your developer app must be in your own account)." + (f" ({msg})" if msg else ""))
        raise PlaylistError(f"Spotify said: {msg or status}.")
    raise PlaylistError("Spotify is asking apps to slow down. Try again in a minute.")


def _spotify_track(entry):
    """One song from a playlist entry (Spotify has called the field 'track' and 'item'); None for removed songs and podcasts."""
    t = entry.get("item") or entry.get("track") if isinstance(entry, dict) else None
    if not t or (t.get("type") or "track") != "track":
        return None
    secs = (t.get("duration_ms") or 0) / 1000
    return {"title": t.get("name") or "", "artist": ", ".join(a["name"] for a in t.get("artists") or [] if a.get("name")),
            "album": (t.get("album") or {}).get("name", ""), "duration": secs or None,
            "isrc": (t.get("external_ids") or {}).get("isrc", "")}


def fetch_spotify_playlist(link):
    """(name, items) for a Spotify playlist you own or collaborate on. link: a playlist link, spotify: address or id."""
    if re.search(r"spotify\.link", link or "", re.I):
        link = _final_url(link)
    pid = spotify_playlist_id(link)
    if not pid:
        raise PlaylistError("That does not look like a Spotify playlist link (it should contain /playlist/ and a long id).")
    name = _spotify_get(f"playlists/{pid}?fields=name").get("name") or f"Spotify playlist {pid}"
    items, nxt = [], f"playlists/{pid}/items?limit=50&additional_types=track"
    while nxt:
        page = _spotify_get(nxt)
        items += [t for t in (_spotify_track(e) for e in page.get("items") or []) if t and t["title"]]
        nxt = page.get("next")
    if not items:
        raise PlaylistError("That Spotify playlist has no songs this app can read.")
    return name, items


def spotify_my_playlists():
    """Your playlists as [{'id', 'name', 'total', 'owner', 'readable'}]. readable means you own it or collaborate on it,
    which is the only kind Spotify lets an app read."""
    me = _spotify_get("me").get("id")
    out, nxt = [], "me/playlists?limit=50"
    while nxt:
        page = _spotify_get(nxt)
        for p in page.get("items") or []:
            if not p or not p.get("id"):
                continue
            owner = p.get("owner") or {}
            counts = p.get("items") if isinstance(p.get("items"), dict) else (p.get("tracks") or {})
            out.append({"id": p["id"], "name": p.get("name") or "(untitled)", "total": counts.get("total"),
                        "owner": owner.get("display_name") or owner.get("id") or "",
                        "readable": owner.get("id") == me or bool(p.get("collaborative"))})
        nxt = page.get("next")
    return out


# ---- matching playlist songs to your library
def artist_keys(*texts):
    """Comparable artist keys from one or more strings ('Calvin Harris, Rihanna' -> two keys)."""
    keys = set()
    for t in texts:
        for part in ARTIST_SPLIT.split(t or ""):
            k = artist_key(part)
            if len(k) >= 2 and k not in GENERIC_KEYS:
                keys.add(k)
    return frozenset(keys)


def playlist_title_match(t, s, art_e, art_r, words_e=None, words_r=None):
    """Does the playlist's title word set t match a library name's word set s? Equal sets match; so does a set
    that is the other plus words that are just words of a credited artist (a file named '24K Magic Bruno Mars');
    and one word spelled slightly differently."""
    if t == s:
        return True
    small, big = (t, s) if len(t) <= len(s) else (s, t)
    extras = big - small
    if words_e is None and words_r is None:
        credited = art_e | art_r
        explained = lambda tok: any(tok in k for k in credited)
    else:
        cw = (words_e or frozenset()) | (words_r or frozenset())
        explained = lambda tok: tok in cw
    if small < big and len(extras) <= 6 and all(explained(tok) for tok in extras):
        return True
    return _one_word_typo(t, s)


class LibraryIndex:
    """A searchable view of the library, built once and used to match many playlist songs."""

    def __init__(self, rows):
        self.rows = list(rows)
        self.parts, self.art, self.klass, self.stem, self.post, self.words = [], [], [], [], {}, []
        for i, r in enumerate(self.rows):
            bases, sig = row_parts(r)
            self.parts.append((bases, sig))
            self.art.append(artist_set(r))
            self.words.append(row_artist_words(r))
            self.klass.append(content_class(r))
            self.stem.append(artist_key(Path(r["path"]).stem + " " + (r["title"] or "")))
            for tok in set().union(*bases) if bases else ():
                self.post.setdefault(tok, set()).add(i)


def _candidates(item, index, prefer="quality"):
    """Find the best copy of a playlist song in the library.

    Returns {'status', 'path', 'alts', 'note'}. status is
      have     the song, the right artist and version, and a similar length
      maybe    the song and version, but the artist or length could not be confirmed
      other    you only have a different version (a remix, an instrumental, ...)
      missing  not in the library
    prefer: 'quality' (lossless, then bitrate), 'clean' or 'explicit' decides between several copies.
    """
    t, versions = name_parts(item.get("title"))
    if not t:
        return []
    want_sig = version_signature(versions)
    credits = [m.group(1) for m in FEAT_CREDIT.finditer(item.get("title") or "")]
    art_e = artist_keys(item.get("artist"), *credits)
    item_credits = _credit_keys([item.get("artist") or "", *credits])
    words_e = artist_words(item.get("artist"), *credits)
    core = [tok for tok in t if not any(tok in k for k in art_e)] or list(t)
    cand = None
    for tok in sorted(core, key=lambda x: len(index.post.get(x, ()))):          # start with the rarest word
        ps = index.post.get(tok)
        if not ps and len(tok) >= 5:                                              # a word spelled slightly differently
            near = difflib.get_close_matches(tok, index.post, n=3, cutoff=0.84)
            ps = set().union(*(index.post[w] for w in near)) if near else None
        cand = set() if not ps else (set(ps) if cand is None else cand & ps)
        if not cand:
            break
    found = []
    for i in cand or ():
        r, (bases, sig), art_r = index.rows[i], index.parts[i], index.art[i]
        if not any(playlist_title_match(t, s, art_e, art_r, words_e, index.words[i]) for s in bases):
            continue
        if art_e and art_r and not artists_compatible(art_e, art_r):
            continue                                                             # same title, a different artist
        same_credits = credits_same(item_credits, artist_credits(r))
        verified = bool(art_e and art_r) or any(a in index.stem[i] for a in art_e if len(a) >= 3)
        fit = None
        if item.get("duration") and r["duration"]:
            fit, _ = length_fit(item["duration"], r["duration"])
        length_ok = fit is None or fit >= 0.6
        if sig != want_sig or not same_credits:
            status = "other"
        elif verified and length_ok:
            status = "have"
        else:
            status = "maybe"
        why = []
        if status == "other" and sig == want_sig:
            why.append("different artists credited")
        if status == "maybe":
            if not verified:
                why.append("artist not confirmed")
            if not length_ok:
                why.append("length differs")
        found.append((i, status, ", ".join(why)))
    def key(f):
        i, status, _ = f
        klass = index.klass[i]
        pref = {"clean": 0 if klass == "Clean" else 1, "explicit": 0 if klass != "Clean" else 1}.get(prefer, 0)
        return ({"have": 0, "maybe": 1, "other": 2}[status], pref, tuple(-x for x in rank(index.rows[i])))

    found.sort(key=key)
    return found


def match_candidates(item, index, prefer="quality"):
    """Every library file that could be this playlist song, best first: [{'row', 'status', 'note'}]. The same
    statuses as match_item; use it to compare the song with each file and choose."""
    return [{"row": index.rows[i], "status": status, "note": why} for i, status, why in _candidates(item, index, prefer)]


def match_item(item, index, prefer="quality"):
    """Find the best copy of a playlist song in the library.

    Returns {'status', 'path', 'alts', 'note'}. status is
      have     the song, the right artist and version, and a similar length
      maybe    the song and version, but the artist or length could not be confirmed
      other    you only have a different version (a remix, an instrumental, ...)
      missing  not in the library
    prefer: 'quality' (lossless, then bitrate), 'clean' or 'explicit' decides between several copies.
    """
    found = _candidates(item, index, prefer)
    if not found:
        return {"status": "missing", "path": None, "alts": [], "note": ""}
    i, status, why = found[0]
    best = index.rows[i]
    alts = [index.rows[j]["path"] for j, s, _ in found[1:] if s == status]
    note = why if status == "maybe" else (f"you have: {Path(best['path']).name}" + (f" ({why})" if why else "")
                                           if status == "other" else "")
    return {"status": status, "path": best["path"], "alts": alts, "note": note}


def match_playlist(items, rows, prefer="quality", progress=None):
    """Match every item against the library rows. Returns a result dict per item, in order."""
    index = LibraryIndex(rows)
    out = []
    for n, item in enumerate(items, 1):
        out.append(match_item(item, index, prefer))
        if progress and n % 25 == 0:
            progress(n, len(items))
    return out


# ---- storing playlists
def ensure_playlist_tables(con):
    con.execute("""CREATE TABLE IF NOT EXISTS playlists(
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, source TEXT, created TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS playlist_items(
        id INTEGER PRIMARY KEY AUTOINCREMENT, playlist_id INTEGER, pos INTEGER, title TEXT, artist TEXT, album TEXT,
        duration REAL, isrc TEXT, status TEXT, path TEXT, note TEXT, locked INTEGER DEFAULT 0)""")
    con.execute("CREATE INDEX IF NOT EXISTS playlist_items_by_playlist ON playlist_items(playlist_id, pos)")


def create_playlist(con, name, source, items):
    """Store a playlist. Each item may carry status / path / note / locked from matching."""
    cur = con.execute("INSERT INTO playlists(name, source, created) VALUES(?,?,?)",
                      (name, source, time.strftime("%Y-%m-%d %H:%M")))
    pid = cur.lastrowid
    con.executemany(
        "INSERT INTO playlist_items(playlist_id,pos,title,artist,album,duration,isrc,status,path,note,locked) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        [(pid, n, it.get("title"), it.get("artist"), it.get("album"), it.get("duration"), it.get("isrc"),
          it.get("status") or "missing", it.get("path"), it.get("note") or "", int(bool(it.get("locked"))))
         for n, it in enumerate(items, 1)])
    con.commit()
    return pid


def list_playlists(con):
    """Playlists with counts: id, name, source, created, total, have (have + maybe), need (missing + other)."""
    return con.execute("""SELECT p.id, p.name, p.source, p.created, COUNT(i.id) AS total,
        COALESCE(SUM(i.status IN ('have','maybe')), 0) AS have,
        COALESCE(SUM(i.status IN ('missing','other')), 0) AS need
        FROM playlists p LEFT JOIN playlist_items i ON i.playlist_id = p.id GROUP BY p.id ORDER BY p.id""").fetchall()


def playlist_entries(con, pid):
    return con.execute("SELECT * FROM playlist_items WHERE playlist_id=? ORDER BY pos", (pid,)).fetchall()


def delete_playlist(con, pid):
    con.execute("DELETE FROM playlist_items WHERE playlist_id=?", (pid,))
    con.execute("DELETE FROM playlists WHERE id=?", (pid,))
    con.commit()


def rename_playlist(con, pid, name):
    con.execute("UPDATE playlists SET name=? WHERE id=?", (name, pid))
    con.commit()


def _renumber(con, pid):
    for n, (iid,) in enumerate(con.execute("SELECT id FROM playlist_items WHERE playlist_id=? ORDER BY pos, id", (pid,)).fetchall(), 1):
        con.execute("UPDATE playlist_items SET pos=? WHERE id=?", (n, iid))


def move_playlist_item(con, pid, item_id, delta):
    """Move a song up (delta -1) or down (+1) within its playlist."""
    _renumber(con, pid)
    row = con.execute("SELECT pos FROM playlist_items WHERE id=?", (item_id,)).fetchone()
    if row is None:
        return
    other = con.execute("SELECT id FROM playlist_items WHERE playlist_id=? AND pos=?", (pid, row[0] + delta)).fetchone()
    if other is not None:
        con.execute("UPDATE playlist_items SET pos=? WHERE id=?", (row[0] + delta, item_id))
        con.execute("UPDATE playlist_items SET pos=? WHERE id=?", (row[0], other[0]))
    con.commit()


def remove_playlist_items(con, pid, item_ids):
    con.executemany("DELETE FROM playlist_items WHERE id=?", [(i,) for i in item_ids])
    _renumber(con, pid)
    con.commit()


def add_library_tracks(con, pid, rows):
    """Append library tracks to a playlist as songs you have."""
    n = con.execute("SELECT COALESCE(MAX(pos), 0) FROM playlist_items WHERE playlist_id=?", (pid,)).fetchone()[0]
    for r in rows:
        n += 1
        title = r["title"] or Path(r["path"]).stem
        con.execute("INSERT INTO playlist_items(playlist_id,pos,title,artist,album,duration,isrc,status,path,note,locked) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,1)",
                    (pid, n, title, r["artist"] or "", r["album"] or "", r["duration"], "", "have", r["path"], "from your library"))
    con.commit()


def set_item_match(con, item_id, status, path=None, note="", locked=True):
    con.execute("UPDATE playlist_items SET status=?, path=?, note=?, locked=? WHERE id=?",
                (status, path, note, int(bool(locked)), item_id))
    con.commit()


def apply_matches(con, entries, results):
    """Store match results for stored songs (kept apart from matching, which can run in a background thread
    while the database connection may only be used by the main thread). Returns how many changed status."""
    changed = 0
    for e, res in zip(entries, results):
        if res["status"] != e["status"] or res["path"] != e["path"]:
            changed += res["status"] != e["status"]
            con.execute("UPDATE playlist_items SET status=?, path=?, note=? WHERE id=?", (res["status"], res["path"], res["note"], e["id"]))
    con.commit()
    return changed


def rematch_playlist(con, pid, rows, prefer="quality"):
    """Match the unlocked songs again against the current library. Returns how many changed status."""
    entries = [dict(e) for e in playlist_entries(con, pid) if not e["locked"]]
    return apply_matches(con, entries, match_playlist(entries, rows, prefer))


def songs_needed(con):
    """Every song you do not fully have, across all playlists, each listed once with the playlists it is on."""
    rows = con.execute("""SELECT i.*, p.name AS playlist FROM playlist_items i JOIN playlists p ON p.id = i.playlist_id
                          WHERE i.status IN ('missing','other') ORDER BY p.id, i.pos""").fetchall()
    merged = {}
    for r in rows:
        base, _ = name_parts(r["title"])
        first = sorted(artist_keys(r["artist"]))[:1]
        key = (tuple(sorted(base)), tuple(first))
        if key not in merged:
            merged[key] = {**dict(r), "playlists": [r["playlist"]]}
        elif r["playlist"] not in merged[key]["playlists"]:
            merged[key]["playlists"].append(r["playlist"])
    return list(merged.values())


# ---- exports
def export_needed_csv(path, items):
    """Write the songs you need to a CSV that opens in Excel. items: dicts with title, artist, album, duration, ..."""
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["Title", "Artist", "Album", "Length", "ISRC", "Playlist", "Status"])
        for it in items:
            d = it.get("duration")
            length = f"{int(d) // 60}:{int(d) % 60:02d}" if d else ""
            plist = ", ".join(it["playlists"]) if it.get("playlists") else (it.get("playlist") or "")
            status = "Only another version" if it.get("status") == "other" else "Not in library"
            if it.get("status") == "other" and it.get("note"):
                status += f" ({it['note']})"
            w.writerow([it.get("title") or "", it.get("artist") or "", it.get("album") or "", length, it.get("isrc") or "", plist, status])
    return len(items)


def export_m3u8(path, entries):
    """Write an .m3u8 playlist (Rekordbox can import it). entries: dicts with title, artist, duration, path."""
    lines = ["#EXTM3U"]
    for e in entries:
        label = f"{e['artist']} - {e['title']}" if e.get("artist") else (e.get("title") or Path(e["path"]).stem)
        lines.append(f"#EXTINF:{int(e['duration']) if e.get('duration') else -1},{label}")
        lines.append(str(e["path"]))
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(entries)


# ---- making playlists: from one song, and on their own
# Sources. Deezer's public API needs no key and gives, for any song, its artist's popular songs, a radio mix, similar
# artists, and the public playlists that contain it, which is what makes this work. Spotify no longer allows an app to
# read other people's playlists or ask for recommendations (since early 2026), and YouTube needs a Google key and only
# knows video titles, so neither is used for discovery. Your own library supplies tempo, key and genre.
_CAMELOT_MAJOR = {0: 8, 7: 9, 2: 10, 9: 11, 4: 12, 11: 1, 6: 2, 1: 3, 8: 4, 3: 5, 10: 6, 5: 7}
_CAMELOT_MINOR = {9: 8, 4: 9, 11: 10, 6: 11, 1: 12, 8: 1, 3: 2, 10: 3, 5: 4, 0: 5, 7: 6, 2: 7}
_PITCH = {"c": 0, "d": 2, "e": 4, "f": 5, "g": 7, "a": 9, "b": 11}
BAD_VERSION = re.compile(r"karaoke|tribute|made famous|originally performed|instrumental version|cover version|8[- ]?bit", re.I)


def parse_key(text):
    """A musical key as a Camelot (number, letter): '8A', 'Am', 'C#m', 'F# minor', 'Db major' -> ..., or None."""
    t = (text or "").strip()
    m = re.fullmatch(r"(\d{1,2})\s*([ABab])", t)
    if m and 1 <= int(m.group(1)) <= 12:
        return int(m.group(1)), m.group(2).upper()
    m = re.fullmatch(r"([A-Ga-g])\s*([#b♯♭]?)\s*(m|min|minor|maj|major)?", t)
    if not m:
        return None
    pc = _PITCH[m.group(1).lower()] + {"#": 1, "♯": 1, "b": -1, "♭": -1}.get(m.group(2), 0)
    minor = (m.group(3) or "").lower() in ("m", "min", "minor")
    pc %= 12
    return (_CAMELOT_MINOR[pc], "A") if minor else (_CAMELOT_MAJOR[pc], "B")


def key_distance(a, b):
    """0 for the same key, small for keys that mix well (next to each other on the Camelot wheel, or relative major or
    minor), larger the further apart. None counts as a medium distance."""
    if not a or not b:
        return 2.0
    d = abs(a[0] - b[0])
    d = min(d, 12 - d)
    if d == 0:
        return 0.0 if a[1] == b[1] else 0.5
    return d * 0.8 + (1.5 if a[1] != b[1] else 0.0)


def parse_bpm(v):
    try:
        x = float(str(v).strip().split()[0].replace(",", "."))
    except (ValueError, IndexError):
        return None
    return x if 40 <= x <= 250 else None


def bpm_distance(a, b):
    """Percent apart, counting half and double time as the same tempo. None is a medium distance."""
    if not a or not b:
        return 6.0
    return min(abs(a - b), abs(a - 2 * b), abs(2 * a - b)) / ((a + b) / 2) * 100


def flow_order(items, start=0):
    """items: dicts with optional 'bpm' (number) and 'key' (Camelot). A listening order that moves smoothly from one song
    to the next in tempo and key, beginning with items[start]. Songs with no tempo keep their place by being treated
    as close to the song before them."""
    if len(items) < 3:
        return list(items)
    left = list(range(len(items)))
    cur = left.pop(start)
    out = [cur]
    while left:
        a = items[cur]

        def cost(j):
            b = items[j]
            if not a.get("bpm") or not b.get("bpm"):
                return key_distance(a.get("key"), b.get("key")) + 1.0 + j * 1e-4
            return bpm_distance(a["bpm"], b["bpm"]) + key_distance(a.get("key"), b.get("key")) + j * 1e-4
        cur = min(left, key=cost)
        left.remove(cur)
        out.append(cur)
    return [items[i] for i in out]


def _dz(endpoint, tries=3):
    """One Deezer API answer (a dict). Waits and tries again when Deezer says slow down."""
    import urllib.error
    last = None
    for n in range(tries):
        try:
            data = _get_json("https://api.deezer.com/" + endpoint)
        except (urllib.error.URLError, OSError, ValueError) as e:
            last = e
            time.sleep(0.6 * (n + 1))
            continue
        if isinstance(data, dict) and isinstance(data.get("error"), dict):
            if data["error"].get("code") == 4:                       # quota: too many requests in a few seconds
                time.sleep(1.2)
                last = RuntimeError("Deezer asked for a pause")
                continue
            return {}
        time.sleep(0.12)                                              # the free API allows about 50 requests per 5 seconds
        return data if isinstance(data, dict) else {}
    raise PlaylistError(f"Could not reach Deezer ({last}). Check your internet connection.")


def _dz_item(t, source="", weight=0.0):
    a = t.get("artist") or {}
    return {"id": t.get("id"), "title": t.get("title") or "", "artist": a.get("name") or "", "artist_id": a.get("id"),
            "album": (t.get("album") or {}).get("title", ""), "album_id": (t.get("album") or {}).get("id"),
            "duration": t.get("duration"), "isrc": t.get("isrc") or "",
            "explicit": bool(t.get("explicit_lyrics")), "rank": t.get("rank") or 0, "score": weight,
            "sources": {source} if source else set()}


def deezer_find_track(artist, title):
    """The Deezer song that best matches an artist and title (a dict from _dz_item), or None."""
    want_t, want_a = norm(title), artist_key(artist or "")
    best = None
    import urllib.parse
    for q in ((f'artist:"{artist}" track:"{title}"' if artist else f'track:"{title}"'), f"{artist} {title}".strip()):
        data = _dz("search?" + urllib.parse.urlencode({"q": q, "limit": 10}))
        for t in data.get("data") or []:
            it = _dz_item(t)
            s = 0
            if norm(it["title"]) == want_t:
                s += 2
            elif want_t and (want_t in norm(it["title"]) or norm(it["title"]) in want_t):
                s += 1
            if want_a and artist_key(it["artist"]) and (want_a in artist_key(it["artist"]) or artist_key(it["artist"]) in want_a):
                s += 2
            if not artist:
                s += 1
            if s >= 3 and (best is None or s > best[0] or (s == best[0] and it["rank"] > best[1]["rank"])):
                best = (s, it)
        if best:
            break
    return best[1] if best else None


DZ_GROUPS = ({"Rap/Hip Hop", "R&B"}, {"Dance", "Electro"}, {"Pop", "Films/Games"}, {"Rock", "Alternative", "Metal"})
DZ_FAMILY = {"Rap/Hip Hop": "Hip Hop", "Pop": "Pop", "Dance": "Dance", "Electro": "Electronic", "R&B": "R&B", "Rock": "Rock",
             "Alternative": "Rock", "Latin Music": "Latin", "Reggae": "Reggae", "Country": "Country", "Jazz": "Jazz",
             "Soul & Funk": "Soul", "Metal": "Metal", "Classical": "Classical", "Folk": "Folk", "Blues": "Blues"}
FAMILY_PAIRS = ({"Hip Hop", "R&B"}, {"Pop", "Dance"}, {"Electronic", "Dance"}, {"Soul", "R&B"}, {"Funk", "Soul"}, {"Rock", "Metal"})


def _dz_genres(album_id, cache):
    """The genre names Deezer gives an album (a set), or None when unknown. Cached by album."""
    if not album_id:
        return None
    if album_id not in cache:
        try:
            data = _dz(f"album/{album_id}")
        except PlaylistError:
            data = {}
        names = {g.get("name") for g in ((data.get("genres") or {}).get("data") or []) if g.get("name")}
        cache[album_id] = names or None
    return cache[album_id]


def _dz_expand(names):
    out = set(names or ())
    for grp in DZ_GROUPS:
        if out & grp:
            out |= grp
    return out


def families_compatible(a, b):
    return a == b or any(a in p and b in p for p in FAMILY_PAIRS)


def genre_family(genre):
    """The broad family (Hip Hop, Pop, ...) of a genre tag from your genre list, or '' when it is not a known genre."""
    g = _primary_genre(genre)
    try:
        t = genre_table()
        return t.top(g) if g in t.parent else ""
    except GenreError:
        return ""


def deezer_candidates(seed, say=None, max_playlists=10, limit=120):
    """Songs that go with a seed song (from deezer_find_track), found from its artist's popular songs, the artist's radio,
    similar artists, and public playlists that contain the seed. Returns {'items': [..., best first], 'related': [names],
    'playlists': how many playlists contained it}. Each item has a score and the sources that suggested it."""
    import urllib.parse
    say = say or (lambda m: None)
    pool, neighbours, log = {}, {seed.get("artist_id")}, []

    def add(t, source, weight):
        it = _dz_item(t, source, weight)
        if not it["id"] or it["id"] == seed["id"] or not it["title"] or BAD_VERSION.search(it["title"] + " " + it["artist"]):
            return
        have = pool.get(it["id"])
        if have:
            have["score"] += weight
            have["sources"].add(source)
        else:
            pool[it["id"]] = it

    aid = seed.get("artist_id")
    if aid:
        say("Asking Deezer for this artist's popular songs…")
        top = _dz(f"artist/{aid}/top?limit=30").get("data") or []
        for pos, t in enumerate(top):
            add(t, "artist", 1.2 - pos * 0.02)
        radio = _dz(f"artist/{aid}/radio").get("data") or []
        for pos, t in enumerate(radio):
            add(t, "radio", 1.6)
            neighbours.add((t.get("artist") or {}).get("id"))
        log.append(f"Deezer artist {seed.get('artist')} (id {aid}): {len(top)} popular songs, {len(radio)} radio songs")
    else:
        log.append("Deezer gave no artist id for the seed song")
    related = []
    if aid:
        say("Finding similar artists…")
        related = (_dz(f"artist/{aid}/related?limit=20").get("data") or [])[:20]
        neighbours |= {ra.get("id") for ra in related}
        log.append(f"similar artists: {len(related)} ({', '.join(ra.get('name', '') for ra in related[:8])}{' …' if len(related) > 8 else ''})")
        for n, ra in enumerate(related, 1):
            say(f"Similar artists: {ra.get('name', '')} ({n} of {len(related)})…")
            for pos, t in enumerate((_dz(f"artist/{ra['id']}/top?limit=12").get("data") or [])):
                add(t, "similar", 1.0 - pos * 0.05)
    # public playlists that contain the seed: what appears next to it is a good sign
    say("Looking at public playlists that include this song…")
    seen, found, read_log = set(), [], []
    for q in (f"{seed['artist']} {seed['title']}", seed["artist"]):
        for p in (_dz("search/playlist?" + urllib.parse.urlencode({"q": q, "limit": 25})).get("data") or []):
            if p.get("id") in seen or not (10 <= (p.get("nb_tracks") or 0) <= 500):
                continue
            seen.add(p["id"])
            found.append(p)
    hits = 0
    for p in found[:25]:
        if hits >= max_playlists:
            break
        data = (_dz(f"playlist/{p['id']}/tracks?limit=300").get("data") or [])
        if not any(t.get("id") == seed["id"] for t in data):
            read_log.append(f"  “{p.get('title', '')}”: does not contain the song")
            continue
        # a playlist only counts if it is about this kind of music: enough of its songs are by the seed's artist, similar
        # artists, or the artist's radio. (A party mix of every decade that happens to include the song says nothing.)
        coherence = sum(1 for t in data if (t.get("artist") or {}).get("id") in neighbours) / len(data)
        if coherence < 0.12:
            read_log.append(f"  “{p.get('title', '')}”: {len(data)} songs, only {coherence:.0%} by similar artists, ignored")
            continue
        read_log.append(f"  “{p.get('title', '')}”: {len(data)} songs, {coherence:.0%} by similar artists, used")
        hits += 1
        say(f"Reading playlist “{p.get('title', '')}” ({hits} of up to {max_playlists})…")
        w = 3.0 / math.sqrt(len(data)) * (0.4 + coherence)             # a short, focused, on-topic playlist says more
        for t in data:
            near = (t.get("artist") or {}).get("id") in neighbours
            add(t, "playlist", w * (4 if near else 1.2))
    log.append(f"public playlists found: {len(found)}; read until {hits} were used")
    log += read_log[:12]
    items = list(pool.values())
    log.append(f"songs suggested so far: {len(items)}")
    top_rank = max([i["rank"] for i in items] or [1]) or 1
    for it in items:
        it["score"] += 0.4 * (it["rank"] / top_rank) + 0.5 * (len(it["sources"]) - 1)    # known by several routes, and popular
        if aid and it["artist_id"] == aid:
            it["score"] += 0.5
    items.sort(key=lambda i: -i["score"])
    # genre check: keep only songs whose album is in the seed's genre (or a close one). Songs whose genre cannot be
    # found are kept; so is everything when the seed's own genre is unknown.
    cache, dropped = {}, 0
    seed_genres = _dz_genres(seed.get("album_id"), cache)
    if seed_genres:
        say("Checking the genres of the suggestions…")
        want, kept, albums = _dz_expand(seed_genres), [], 0
        for it in items[:limit]:
            if it["album_id"] not in cache:
                if albums >= 70:
                    kept.append(it)
                    continue
                albums += 1
            g = _dz_genres(it["album_id"], cache)
            if g is None or (g & want):
                kept.append(it)
            else:
                dropped += 1
        items = kept
        log.append(f"seed genre on Deezer: {', '.join(sorted(seed_genres))}; {dropped} suggestions dropped for a different genre; {len(items)} left")
    else:
        log.append("seed genre on Deezer: unknown, so suggestions were not checked for genre")
    return {"items": items, "related": [r.get("name", "") for r in related], "playlists": hits,
            "seed_genres": seed_genres or set(), "off_genre": dropped, "log": log}


def _primary_genre(text):
    t = re.split(r"[;/,|]", text or "")[0].strip()
    if not t:
        return ""
    try:
        return genre_table().canon.get(tag_key(t)) or t
    except GenreError:
        return t


def _genre_affinity(a, b):
    """0 to 1: the same genre, a shared parent, or nothing."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    try:
        t = genre_table()
        if t.top(a) == t.top(b) and t.top(a) in t.parent:
            return 0.5 if t.parent.get(a) and t.parent.get(b) else 0.6
    except GenreError:
        pass
    return 0.0


def _row_features(r):
    return {"bpm": parse_bpm(r["bpm"]) if "bpm" in r.keys() else None,
            "key": parse_key(r["song_key"]) if "song_key" in r.keys() else None,
            "genre": _primary_genre(r["genre"] if "genre" in r.keys() else "")}


COVER_WORDS = re.compile(r"\b(karaoke|tribute|instrumental|lullaby|lullabies|string quartet|orchestra|orchestral|piano version|"
                         r"cello version|8[- ]?bit|cover version|made famous|originally performed)\b", re.I)
KNOWN_COVER_ACTS = {"the piano guys", "piano guys", "brooklyn duo", "vitamin string quartet", "postmodern jukebox", "scary pockets",
                    "lindsey stirling", "2cellos", "rockabye baby", "twinkle twinkle little rock star", "the piano guys steven sharp nelson",
                    "kurt hugo schneider", "boyce avenue", "walk off the earth", "the cover girls"}
CALM_GENRES = {"Classical", "Soundtrack", "Easy Listening", "Ambient", "Jazz", "Smooth Jazz", "Children's", "Musical", "Opera", "Chillout", "Lo-Fi"}


def is_cover_act(artist, title=""):
    """Karaoke, tribute, instrumental and string or piano cover acts: songs that sound like the real thing but are not it."""
    a = norm(artist or "")
    return bool(COVER_WORDS.search(f"{artist or ''} {title or ''}")) or a in KNOWN_COVER_ACTS


def _primary_artist(name):
    """The first artist named ('Calvin Harris & Rihanna' -> 'calvin harris'), as a comparable key."""
    first = ARTIST_SPLIT.split(name or "")[0]
    return artist_key(first) or artist_key(name or "")


def row_language(r):
    """A guess at the language of a library song from its title and album (None when it cannot tell)."""
    text = f"{r['title'] or ''} {r['album'] or ''}".strip() or Path(r["path"]).stem
    return guess_language(text)


def rank_library(seed_row, seed_info, rows, online=None, clean=False, exclude_paths=(), seed_family=""):
    """Library tracks that go with a seed, best first: [{'score', 'row', 'tier'}].

    Tier 'A' songs have a real link to the seed: the same artist, a similar artist (Deezer), or a song that Deezer's
    playlists, radio or artist pages put with it. Tier 'B' songs only share the feel: the same genre family AND a close
    tempo (and a mixable key when both are known). Songs in another language than the seed (default English), karaoke or
    cover acts, and (with clean) Explicit songs are left out. A song whose genre family differs from the seed's (Pop for a
    rap seed) is left out unless it is by the seed's artist; a song with no genre needs a real link. seed_info:
    {'artist','title','bpm','key','genre'}; seed_family: its broad genre family ('' if unknown)."""
    related = set()
    if online:
        for name in online.get("related", []):
            related |= artist_keys(name)
    seed_artists = artist_keys(seed_info.get("artist"))
    seed_lang = guess_language(f"{seed_info.get('artist') or ''} {seed_info.get('title') or ''}") or "en"
    seed_is_cover = is_cover_act(seed_info.get("artist"), seed_info.get("title"))
    matched = {}
    if online and online["items"]:
        idx = LibraryIndex(rows)
        for it in online["items"][:200]:
            res = match_item(it, idx)
            if res["status"] in ("have", "maybe") and res["path"]:
                matched[res["path"]] = max(matched.get(res["path"], 0), it["score"])
        top = max(matched.values() or [1]) or 1
        matched = {p: s / top for p, s in matched.items()}
    skip = set(exclude_paths)
    out = []
    for r in rows:
        if r["path"] in skip or (clean and r["content"] == "Explicit"):
            continue
        if seed_row is not None and r["path"] == seed_row["path"]:
            continue
        lang = row_language(r)
        if lang and lang != seed_lang:
            continue
        if not seed_is_cover and is_cover_act(r["artist"], r["title"]):
            continue
        f = _row_features(r)
        art = artist_set(r)
        m = matched.get(r["path"], 0.0)
        same_artist = bool(art & seed_artists)
        linked = same_artist or bool(art & related) or m > 0
        row_family = genre_family(r["genre"] if "genre" in r.keys() else "")
        if seed_family and not same_artist:
            if row_family and not families_compatible(row_family, seed_family):
                continue                                              # a different kind of music
            if not row_family and not linked:
                continue
        score = 0.0
        if art & seed_artists:
            score += 2.5
        elif art & related:
            score += 2.0
        score += 4.0 * m
        g = _genre_affinity(f["genre"], seed_info.get("genre"))
        d = bpm_distance(f["bpm"], seed_info["bpm"]) if (f["bpm"] and seed_info.get("bpm")) else None
        score += 2.5 * g
        if d is not None:
            score += 2.0 if d <= 4 else 1.0 if d <= 9 else -0.5 if d > 20 else 0.0
        if f["key"] and seed_info.get("key"):
            score += max(0.0, 1.5 - key_distance(f["key"], seed_info["key"]) * 0.6)
        if linked:
            why = "same artist" if same_artist else "similar artist" if art & related else "Deezer"
            out.append({"score": score, "row": r, "tier": "A", "why": why})
        elif (g >= 0.5 or (row_family and seed_family and families_compatible(row_family, seed_family))) and d is not None and d <= 12 and (not (f["key"] and seed_info.get("key"))
                                                          or key_distance(f["key"], seed_info["key"]) <= 2.5):
            out.append({"score": score, "row": r, "tier": "B", "why": "same genre and tempo"})
    out.sort(key=lambda x: -x["score"])
    return out


def _cap_per_artist(scored, limit, per_artist, keyfn):
    """Take the best `limit` of an ordered list, at most `per_artist` songs from any one artist."""
    count, out = Counter(), []
    for entry in scored:
        k = keyfn(entry)
        if count[k] >= per_artist:
            continue
        count[k] += 1
        out.append(entry)
        if len(out) >= limit:
            break
    return out


def _cap_credits(entries, limit, per_artist, credits, taken=None):
    """Take the best `limit` of an ordered list, at most `per_artist` songs for any one artist, counting every artist a
    song credits (a song 'Snoop Dogg feat. Wiz Khalifa' counts for both). `taken` is a Counter that carries over."""
    taken = Counter() if taken is None else taken
    out = []
    for e in entries:
        keys = credits(e) or {id(e)}
        if any(taken[k] >= per_artist for k in keys):
            continue
        for k in keys:
            taken[k] += 1
        out.append(e)
        if len(out) >= limit:
            break
    return out


def _pick_library(ranked, count, taken=None, fill_all=False, loose=False):
    """The songs to use from rank_library's list: the linked ones first (three per artist at most, every credited artist
    counting), then a few that only share the feel (one per artist, and no more than a third of the playlist)."""
    taken = Counter() if taken is None else taken
    cred = lambda x: set(artist_set(x["row"]))
    a = _cap_credits([x for x in ranked if x["tier"] == "A"], count, MAX_PER_ARTIST, cred, taken)
    if not loose:
        return a                                   # only songs with a real link to the seed
    room = (count - len(a)) if fill_all else min(count - len(a), max(2, count // 3))
    known = set(taken)
    b = _cap_credits([x for x in ranked if x["tier"] == "B" and not (cred(x) & known)], max(0, room), 1,
                     cred, Counter())
    return a + b


MAX_PER_ARTIST = 3
OWN_NOTE = "from your library"
MISSING_NOTE = "not in your library"


def _lib_item(row, note=OWN_NOTE, score=None):
    return {"title": row["title"] or Path(row["path"]).stem, "artist": row["artist"] or "", "album": row["album"] or "",
            "duration": row["duration"], "isrc": "", "status": "have", "path": row["path"], "note": note, "locked": True,
            **{k: v for k, v in _row_features(row).items() if k in ("bpm", "key")}}


def find_seed_row(rows, artist, title):
    """The library row that is this artist and title, or None."""
    res = match_item({"title": title, "artist": artist}, LibraryIndex(rows))
    if res["status"] == "have" and res["path"]:
        return next((r for r in rows if r["path"] == res["path"]), None)
    return None


def _item_credits(item):
    """Every artist an online or library song credits: its artist field plus any feat. in the title."""
    return set(artist_keys(item.get("artist"), *[m.group(1) for m in FEAT_CREDIT.finditer(item.get("title") or "")]))


def playlist_from_song(rows, artist, title, mode="library", count=40, clean=False, order=True, seed_row=None, say=None,
                       loose=False):
    """A playlist that goes with one song. mode 'library': only songs you have. mode 'best': the best matches from
    Deezer's playlists and similar artists whether or not you own them (songs you do not own are listed as Missing),
    using your own files wherever you have the song. At most three songs from any one artist, and only songs in the
    seed's language. Returns {'name', 'items', 'online': bool, 'note'} (items ready for create_playlist)."""
    say = say or (lambda m: None)
    if seed_row is None and rows:
        seed_row = find_seed_row(rows, artist, title)                # a song you typed may still be one you own
    seed_info = {"artist": artist, "title": title, "bpm": None, "key": None, "genre": ""}
    if seed_row is not None:
        seed_info.update(_row_features(seed_row))
    online, note, found = None, "", None
    try:
        say("Looking the song up on Deezer…")
        found = deezer_find_track(artist, title)
        if found:
            online = deezer_candidates(found, say)
            note = f"{online['playlists']} public playlist{'s' if online['playlists'] != 1 else ''} and {len(online['related'])} similar artists"
        else:
            note = "Deezer did not know this song, so it was matched from your own files only"
    except PlaylistError as e:
        if mode == "best":
            raise
        note = f"no internet help ({e}); matched from your own files only"
    if mode == "best" and not online:
        raise PlaylistError("Deezer did not recognise that song, so a best playlist cannot be made. Check the spelling of the "
                            "artist and title, or make a playlist from your own library instead.")
    say("Choosing songs from your library…")
    seed_paths = [seed_row["path"]] if seed_row is not None else []
    family = genre_family(seed_info.get("genre"))
    if not family and online:
        fams = [DZ_FAMILY[g] for g in sorted(online.get("seed_genres") or ()) if g in DZ_FAMILY]
        family = fams[0] if fams else ""
    ranked = rank_library(seed_row, seed_info, rows, online, clean, seed_paths, family)
    items = []
    if seed_row is not None:
        items.append({**_lib_item(seed_row), "seed": True})
    elif mode == "best" and found:
        items.append({"title": found["title"], "artist": found["artist"], "album": found["album"], "duration": found["duration"],
                      "isrc": found["isrc"], "status": "missing", "path": None, "locked": False, "seed": True,
                      "note": MISSING_NOTE})
    seed_lang = guess_language(f"{artist or ''} {title or ''}") or "en"
    seed_cover = is_cover_act(artist, title)
    if mode == "library":
        seed_taken = Counter()
        for i in items:
            seed_taken.update(artist_set(seed_row) if seed_row is not None else _item_credits(i))
        for x in _pick_library(ranked, count, seed_taken, fill_all=True, loose=loose):
            items.append({**_lib_item(x["row"]), "why": x["why"]})
        name = f"Like {title}"
    else:
        have_idx = LibraryIndex(rows)
        online_items = [i for i in online["items"]
                        if (seed_cover or not is_cover_act(i["artist"], i["title"]))
                        and (guess_language(i["title"]) in (None, seed_lang))]
        n_filtered = len(online_items)
        online_items = _cap_credits(online_items, count * 3, MAX_PER_ARTIST, _item_credits)
        picked, used_paths = [], set(seed_paths)
        for it in online_items:
            res = match_item(it, have_idx)
            if res["status"] in ("have", "maybe") and res["path"]:
                if res["path"] in used_paths:
                    continue
                used_paths.add(res["path"])
                row = next((r for r in rows if r["path"] == res["path"]), None)
                if row is None or (clean and row["content"] == "Explicit"):
                    continue
                picked.append((it["score"] + 0.8, {**_lib_item(row), "owned": True, "why": "Deezer"}))
            else:
                picked.append((it["score"], {"title": it["title"], "artist": it["artist"], "album": it["album"],
                                             "duration": it["duration"], "isrc": it["isrc"], "status": "missing", "why": "Deezer",
                                             "path": None, "locked": False,
                                             "note": MISSING_NOTE + (" (explicit: look for the clean version)" if clean and it["explicit"] else "")}))
        for x in _pick_library([x for x in ranked if x["row"]["path"] not in used_paths], count, loose=loose):
            if sum(1 for _, p in picked if p.get("owned")) >= count // 2:
                break                                                 # keep room for songs you do not have
            used_paths.add(x["row"]["path"])
            picked.append((x["score"] * (0.45 if x["tier"] == "A" else 0.3), {**_lib_item(x["row"]), "owned": True, "why": x["why"]}))
        picked.sort(key=lambda x: -x[0])
        items += [p for _, p in picked]
        name = f"Best of {title}"
    # the limits apply to the whole playlist, seed included: at most three songs for any one artist, every artist a song
    # credits counting (a song by someone else that features the seed's artist counts against that artist)
    seeds, rest = [i for i in items if i.get("seed")], [i for i in items if not i.get("seed")]
    taken = Counter()
    for i in seeds:
        taken.update(_item_credits(i))
    credit_of = {}
    for i in rest:
        credit_of[id(i)] = _item_credits(i) | (set(artist_set({"artist": i["artist"], "title": i["title"], "path": i["path"] or ""}))
                                               if i.get("path") else set())
    final = _cap_credits(rest, max(0, count - len(seeds)), MAX_PER_ARTIST, lambda i: credit_of[id(i)], taken)
    items = seeds + final
    if mode == "best":
        have_n = sum(1 for i in final if i["status"] == "have")
        note += (f"; Deezer suggested {len(online['items'])} songs, {n_filtered} passed the filters, "
                 f"{len(final) - have_n} are not in your library")
    report = [f"Build {BUILD}", f"Seed: {artist} - {title}   mode: {mode}   songs asked for: {count}   keep clean: {clean}   "
              f"fill with genre-and-tempo matches: {loose}",
              f"Seed in your library: {'yes' if seed_row is not None else 'no'}   genre: {seed_info.get('genre') or '(none)'}   "
              f"BPM: {seed_info.get('bpm') or '(none)'}   key: {seed_info.get('key') or '(none)'}   genre family used: {family or '(unknown)'}"]
    if found:
        report.append(f"Deezer matched the seed to: {found['artist']} - {found['title']} (album id {found.get('album_id')})")
    else:
        report.append("Deezer did not find the seed song, or could not be reached")
    report += (online or {}).get("log", [])
    report.append(f"your library songs with a real link to the seed: {sum(1 for x in ranked if x['tier'] == 'A')}; "
                  f"that only share genre and tempo: {sum(1 for x in ranked if x['tier'] == 'B')} "
                  f"({'used' if loose else 'not used'})")
    why = Counter(i.pop("why", "") for i in items if not i.get("seed"))
    why.pop("", None)
    if why:
        note += "; chosen for: " + ", ".join(f"{n} {k}" for k, n in why.most_common())
    if online and online.get("off_genre"):
        note += f"; {online['off_genre']} suggestions left out for being a different genre"
    if family:
        note += f"; genre family: {family}"
    if len(items) < count:
        note += f"; only {len(items)} of the {count} songs asked for were found"
    if order and len(items) > 2:
        items = flow_order(items, 0)
    for i in items:
        for k in ("bpm", "key", "owned", "seed", "why"):
            i.pop(k, None)
    report.append(f"result: {len(items)} songs ({sum(1 for i in items if i['status'] == 'have')} from your library, "
                  f"{sum(1 for i in items if i['status'] == 'missing')} not in your library)")
    return {"name": f"{name} ({artist})" if artist else name, "items": items, "online": online is not None, "note": note,
            "report": "\n".join(report)}


def auto_playlists(rows, min_size=12, max_size=120, clean=False, per_artist=4):
    """Playlists a library can make by itself: one for each genre with at least min_size songs, and tempo groups for the
    songs that have a tempo. Each is tidied before it is kept: karaoke, tribute and instrumental cover acts are left out
    (except in calm genres), songs in another language than most of the list are left out, tempo outliers are trimmed, and
    no artist has more than per_artist songs. Each is in a smooth tempo and key order. Returns [(name, [rows])], biggest first."""
    groups = {}
    for r in rows:
        if clean and r["content"] == "Explicit":
            continue
        g = _primary_genre(r["genre"] if "genre" in r.keys() else "")
        if g:
            groups.setdefault(g, []).append(r)
    out = [(g, rs, g) for g, rs in groups.items() if len(rs) >= min_size]
    bands = (("Warm-up (under 105 BPM)", 0, 105), ("Groove (105 to 118 BPM)", 105, 118),
             ("Dance floor (118 to 130 BPM)", 118, 130), ("Peak (130 BPM and up)", 130, 999))
    for name, lo, hi in bands:
        rs = [r for r in rows if not (clean and r["content"] == "Explicit") and (b := parse_bpm(r["bpm"])) and lo <= b < hi]
        if len(rs) >= min_size:
            out.append((name, rs, ""))
    result = []
    for name, rs, genre in out:
        if genre not in CALM_GENRES:
            rs = [r for r in rs if not is_cover_act(r["artist"], r["title"])]
        langs = Counter(l for l in (row_language(r) for r in rs) if l)
        main = "en"
        if langs and langs.most_common(1)[0][1] > 0.5 * len(rs) and langs.most_common(1)[0][0] != "en":
            main = langs.most_common(1)[0][0]
        rs = [r for r in rs if row_language(r) in (None, main)]
        bpms = sorted(b for b in (parse_bpm(r["bpm"]) for r in rs) if b)
        if len(bpms) >= 16:                                          # drop the odd ones out in tempo
            q1, q3 = bpms[len(bpms) // 4], bpms[(3 * len(bpms)) // 4]
            lo, hi = q1 - (q3 - q1), q3 + (q3 - q1)
            rs = [r for r in rs if not (parse_bpm(r["bpm"]) and not lo <= parse_bpm(r["bpm"]) <= hi)]
        med = bpms[len(bpms) // 2] if bpms else None
        feats = [{**_row_features(r), "row": r} for r in rs]
        feats.sort(key=lambda f: (f["bpm"] is None, abs((f["bpm"] or 0) - med) if med else 0, f["key"] is None))
        feats = _cap_per_artist(feats, max_size, per_artist, lambda f: _primary_artist(f["row"]["artist"]) or f["row"]["path"])
        if len(feats) < min_size:
            continue
        feats.sort(key=lambda f: (f["bpm"] or 999))
        result.append((name, [f["row"] for f in flow_order(feats, 0)]))
    result.sort(key=lambda x: -len(x[1]))
    return result


def copy_playlist_files(entries, dest, progress=None):
    """Copy the playlist's files into a folder, numbered in playlist order ('01 - Song.mp3'). Returns (copied, errors)."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    width = max(2, len(str(len(entries))))
    copied, errors = 0, []
    for n, e in enumerate(entries, 1):
        src = Path(e["path"])
        try:
            shutil.copy2(str(src), str(dest / f"{n:0{width}d} - {safe_filename(src.name)}"))
            copied += 1
        except OSError as ex:
            errors.append(f"{src.name}: {ex}")
        if progress:
            progress(n, len(entries))
    return copied, errors


def _free_name(src, qdir):
    qdir, src = Path(qdir), Path(src)
    qdir.mkdir(parents=True, exist_ok=True)
    dest = qdir / src.name
    n = 1
    while dest.exists():
        dest = qdir / f"{src.stem}_{n}{src.suffix}"
        n += 1
    return dest


def move_to_quarantine(path, qdir):
    """Move a file into qdir (never deletes), avoiding name collisions."""
    dest = _free_name(path, qdir)
    shutil.move(str(path), str(dest))
    return dest


move_file = move_to_quarantine


def copy_file(path, qdir):
    """Copy a file into qdir, avoiding name collisions."""
    dest = _free_name(path, qdir)
    shutil.copy2(str(path), str(dest))
    return dest


def cmd_dupes(a):
    con = db()
    out = find_dupe_groups(con.execute("SELECT * FROM tracks").fetchall())
    qdir = Path(a.quarantine)
    moved = 0
    for kind, g in out:
        print(f"\n[{kind}]")
        print(f"  KEEP  {g[0]['ext']:5} {g[0]['bitrate']:4}k  {g[0]['path']}")
        for r in g[1:]:
            print(f"  extra {r['ext']:5} {r['bitrate']:4}k  {r['path']}")
            if a.apply:
                move_to_quarantine(r["path"], qdir)
                con.execute("DELETE FROM tracks WHERE path=?", (r["path"],))
                moved += 1
    con.commit()
    print(f"\n{len(out)} duplicate groups found."
          + (f" Moved {moved} files to {qdir}/" if a.apply else " Preview only; re-run with --apply to move extras."))


# ----------------------------------------------------------------- tag
def cmd_tag(a):
    changes = dict(kv.split("=", 1) for kv in a.set)
    for p in a.files:
        try:
            write_tags(p, changes)
            print(f"updated {p}")
        except Exception as e:
            print(f"skip {p}: {e}")
    print("Re-run `scan` to refresh the database.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan"); s.add_argument("folder"); s.set_defaults(fn=cmd_scan)
    s = sub.add_parser("report")
    s.add_argument("--min-kbps", type=int, default=256)
    s.add_argument("--csv"); s.set_defaults(fn=cmd_report)
    s = sub.add_parser("loudness")
    s.add_argument("--jobs", type=int, default=4)
    s.add_argument("--force", action="store_true"); s.set_defaults(fn=cmd_loudness)
    s = sub.add_parser("dupes")
    s.add_argument("--apply", action="store_true")
    s.add_argument("--quarantine", default="_dupes"); s.set_defaults(fn=cmd_dupes)
    s = sub.add_parser("tag")
    s.add_argument("files", nargs="+")
    s.add_argument("--set", action="append", required=True, metavar="FIELD=VALUE")
    s.set_defaults(fn=cmd_tag)

    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()

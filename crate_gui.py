#!/usr/bin/env python3
# crate is free software: GPL-3.0-or-later. See the LICENSE file.
"""crate: desktop app for tidying a DJ music library (works alongside Serato / Rekordbox).

Run from source:   python crate_gui.py        (keep crate.py in the same folder)
Needs:             pip install -r requirements.txt   (mutagen, send2trash, av, sounddevice, numpy)
                   See README.md to build the .exe / .dmg.
Your data (library database, settings, word list) lives in the folder shown under "About".
"""
import os
import queue
import shutil
import statistics
import subprocess
import sys
import threading
import weakref
import urllib.parse
import webbrowser
import math
import random
import time
import tkinter as tk
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

import copy

import cratepet
import crate
import pixfont
import pethouse

LOSSLESS = crate.LOSSLESS
NUMERIC = {"favorite", "bitrate", "sample_rate", "lufs", "true_peak", "duration", "size", "freq_high"}
COLS = [("favorite", "★", 34), ("artist", "Artist", 160), ("title", "Title", 210), ("album", "Album", 150), ("genre", "Genre", 90),
        ("bpm", "BPM", 50), ("song_key", "Key", 50), ("duration", "Length", 60), ("ext", "Type", 50), ("bitrate", "kbps", 50),
        ("sample_rate", "Sample rate", 80), ("lufs", "LUFS", 55), ("true_peak", "Peak dB", 60), ("freq_high", "Frequency range", 150), ("content", "Content", 150), ("comment", "Comment", 200),
        ("folder", "Folder", 150), ("filename", "File name", 260), ("size", "Size", 70), ("path", "Path", 300)]
COL_KEYS = [c[0] for c in COLS]
DEFAULT_HIDDEN = ("album", "filename", "size")        # extra columns you can switch on by right-clicking a column heading
EDIT_FIELDS = ["artist", "title", "album", "genre", "bpm", "grouping", "comment", "content"]
CONTENT_CHOICES = ["", "Clean", "Explicit", "Unknown", "Not checked"]        # blank = leave unchanged
ROOTS = []                                             # the folders you scanned (the Folder column is measured from these)
# the playlist table: (key, heading, starting width)
PL_COLS = [("pos", "#", 45), ("status", "Status", 105), ("title", "Title", 250), ("artist", "Artist", 180),
           ("album", "Album", 160), ("duration", "Length", 60), ("note", "Note", 230), ("match", "File I have", 250),
           ("song_key", "Key", 50), ("bpm", "BPM", 60), ("playlist", "Playlist", 170)]
LOW_CONFIDENCE = 0.6                                 # genre suggestions below this are offered for skipping
GENRE_LEVELS = {"Broad (Electronic, Hip Hop, Pop)": "broad",
                "Semi-specific (Deep House, Trap, Dance-Pop): recommended": "semi",
                "Very specific (rarer sub-genres too)": "specific"}
WHISPER_CHOICES = (("tiny", "Tiny: the fastest, about 75 MB. Hears the least."),
                   ("base", "Base (the default): about 145 MB. A good start."),
                   ("small", "Small: about 480 MB. Hears noticeably more in music; about 3 times slower than Base."),
                   ("medium", "Medium: about 1.5 GB. Much better with sung and rapped words; about 3 times slower again."),
                   ("large-v3-turbo", "Large Turbo: about 1.6 GB. The most accurate here, and faster than Medium. Needs a recent faster-whisper (pip install -U faster-whisper)."))
ART_LEVELS = {"Medium (500 pixels): recommended": "medium", "Large (about 1000 pixels, bigger files)": "large"}
CONTENT_STYLES = {"Song (Clean)": "paren", "Song [Clean]": "bracket", "Song - Clean": "dash"}
CONTENT_WORDS = {"Label them Explicit": "Explicit", "Label them Dirty": "Dirty", "Do not label them": ""}
PREFER_LABELS = {"quality": "Best quality", "clean": "Clean version", "explicit": "Explicit version"}
PREFER_KEYS = {v: k for k, v in PREFER_LABELS.items()}
TEXT_ORDERS = {"Artist - Title": "artist-title", "Title - Artist": "title-artist", "Title only": "title"}
SEARCH_SITES = {"YouTube": ("https://www.youtube.com/results?search_query={q}", urllib.parse.quote_plus),
                "Beatport": ("https://www.beatport.com/search?q={q}", urllib.parse.quote_plus),
                "Bandcamp": ("https://bandcamp.com/search?q={q}", urllib.parse.quote_plus),
                "Spotify": ("https://open.spotify.com/search/{q}", urllib.parse.quote)}
SRC_SHORT = {"tag": "tag", "label": "label", "embedded lyrics": "lyrics", "online lyrics": "lyrics",
             "manual": "manual", "lookup failed": "lookup failed", "no lyrics found": "no lyrics",
             "needs artist/title": "needs artist/title", "audio": "audio",
             "audio (non-English)": "audio, non-English", "audio (few words heard)": "audio, few words", "audio (unsure)": "audio, unsure", "lyrics (not listened)": "lyrics, not listened", "audio (flagged lines)": "audio, flagged lines", "lyrics + audio": "lyrics + audio", "audio (word cut out)": "word cut out",
             "audio (vocals not heard)": "audio, vocals missed",
             "audio failed": "audio failed"}


def fmt_time(s):
    s = int(s or 0)
    return f"{s // 60}:{s % 60:02d}"


def fmt_bpm_edit(v):
    """BPM for the edit box rounded to two decimals ('115.290000' -> '115.29', '95.000000' -> '95.00')."""
    try:
        return f"{float(v):.2f}"
    except (TypeError, ValueError):
        return v or ""


def fmt_len(r):
    """Track length as m:ss ('' if unknown)."""
    return fmt_time(round(r["duration"])) if r["duration"] else ""


def fmt_secs(d):
    """Seconds as m:ss ('' if unknown)."""
    return fmt_time(round(d)) if d else ""


def freq_text(r):
    """'25 Hz – 16 kHz' from the stored range; a top within 600 Hz of the file's limit shows as 'N kHz+'."""
    if r["freq_high"] is None:
        return ""
    sr = r["sample_rate"] or 44100
    return crate.format_range(r["freq_low"], r["freq_high"], r["ext"] or "", r["freq_high"] >= sr / 2 - 600)


def content_text(r):
    c = r["content"]
    if not c:
        return ""
    bits = [SRC_SHORT.get(r["content_src"], r["content_src"] or "")]
    if r["explicit_hits"]:
        bits.append(str(r["explicit_hits"]))
    return f"{c} ({', '.join(b for b in bits if b)})"


# ------------------------------------------------------------------ look and feel
# One palette drives everything: ttk widgets (via Tk's built-in "clam" theme, so there is nothing extra to
# install or bundle) and the custom-drawn parts (playback bar, charts). Switching light/dark rewrites P.
PALETTES = {
    # dark: built from the five swatches #522377 #36195B #080B38 #133155 #254D70 (purple -> navy -> steel blue)
    "dark": {
        "bg": "#080b38", "surface": "#0b143f", "surface2": "#133155", "hover": "#1b3d62", "press": "#254d70",
        "border": "#1f3a6b", "divider": "#4a78ad", "text": "#eef1ff", "muted": "#9fb2d8", "disabled_fg": "#566a92",
        "accent": "#522377", "accent_hover": "#6a2f98", "accent_press": "#36195b", "accent2": "#6fb6ff",
        "accent_text": "#ffffff", "sel": "#522377", "sel_fg": "#ffffff", "trough": "#254d70",
        "keep_bg": "#0f3b3a", "keep_fg": "#b4fcec", "extra_bg": "#4a2a14", "extra_fg": "#ffd9b3",
        "chart1": "#a97cf0", "chart2": "#5fb4ef", "chart3": "#45c4b0"},
    # sapphire: built from the swatches #020405 #131425 #4450CE #A96DF6 #8D6FFC (near-black -> sapphire -> violet)
    "sapphire": {
        "bg": "#020405", "surface": "#131425", "surface2": "#1d2045", "hover": "#272c5c", "press": "#323876",
        "border": "#242850", "divider": "#4450ce", "text": "#eceeff", "muted": "#a3a9de", "disabled_fg": "#575c8c",
        "accent": "#4450ce", "accent_hover": "#5663e0", "accent_press": "#3640a8", "accent2": "#a96df6",
        "accent_text": "#ffffff", "sel": "#4450ce", "sel_fg": "#ffffff", "trough": "#2a2f66",
        "keep_bg": "#0f3a3a", "keep_fg": "#b4fcec", "extra_bg": "#4a2a14", "extra_fg": "#ffd9b3",
        "chart1": "#a96df6", "chart2": "#8d6ffc", "chart3": "#52c7f0"},
    # more themes, each checked for readable text, buttons, highlights and charts
    "forest": {
        "bg": "#09130d", "surface": "#101f16", "surface2": "#18301f", "hover": "#20402a", "press": "#2a5237",
        "border": "#1f3a28", "divider": "#3f9a62", "text": "#e8f5ec", "muted": "#a5c4af", "disabled_fg": "#5f7d69",
        "accent": "#1d7a4a", "accent_hover": "#228550", "accent_press": "#16633b", "accent2": "#7be0a4",
        "accent_text": "#ffffff", "sel": "#1d7a4a", "sel_fg": "#ffffff", "trough": "#24412e", "keep_bg": "#0f3a3a",
        "keep_fg": "#b4fcec", "extra_bg": "#4a2a14", "extra_fg": "#ffd9b3", "chart1": "#7be0a4", "chart2": "#4fc3a1",
        "chart3": "#e6c75a"},
    "ember": {
        "bg": "#120c08", "surface": "#1e1510", "surface2": "#2d2018", "hover": "#3b2a1f", "press": "#4a362a",
        "border": "#33261c", "divider": "#c0561a", "text": "#f6ece4", "muted": "#c4aa98", "disabled_fg": "#7d6858",
        "accent": "#b84e12", "accent_hover": "#c0541a", "accent_press": "#9a410e", "accent2": "#ffb347",
        "accent_text": "#ffffff", "sel": "#b84e12", "sel_fg": "#ffffff", "trough": "#3a291d", "keep_bg": "#143a2a",
        "keep_fg": "#b8f5d2", "extra_bg": "#4d1d17", "extra_fg": "#ffc7bd", "chart1": "#ffb347", "chart2": "#e8743b",
        "chart3": "#7ec8c8"},
    "slate": {
        "bg": "#0d1014", "surface": "#161a20", "surface2": "#212731", "hover": "#2c3441", "press": "#374151",
        "border": "#262d38", "divider": "#4a90c8", "text": "#e9eef5", "muted": "#a0abba", "disabled_fg": "#5d6878",
        "accent": "#2f6fb0", "accent_hover": "#3573b5", "accent_press": "#255a91", "accent2": "#5fd0e0",
        "accent_text": "#ffffff", "sel": "#2f6fb0", "sel_fg": "#ffffff", "trough": "#2a3240", "keep_bg": "#0f3a3a",
        "keep_fg": "#b4fcec", "extra_bg": "#4a2a14", "extra_fg": "#ffd9b3", "chart1": "#5fd0e0", "chart2": "#6fa8e8",
        "chart3": "#e2c15b"},
    "paper": {
        "bg": "#f3eee4", "surface": "#fbf8f1", "surface2": "#e9e1d1", "hover": "#ddd2bd", "press": "#cfc1a5",
        "border": "#d6cbb5", "divider": "#9a8a6a", "text": "#2a2520", "muted": "#5f564a", "disabled_fg": "#a39880",
        "accent": "#8a4b1f", "accent_hover": "#a05a28", "accent_press": "#6f3b17", "accent2": "#2f7f78",
        "accent_text": "#ffffff", "sel": "#8a4b1f", "sel_fg": "#ffffff", "trough": "#d9cfba", "keep_bg": "#d6ebd8",
        "keep_fg": "#1d4d2b", "extra_bg": "#f7dcc0", "extra_fg": "#6a3410", "chart1": "#8a4b1f", "chart2": "#2f7f78",
        "chart3": "#a06f10"},
    "contrast": {
        "bg": "#000000", "surface": "#0a0a0a", "surface2": "#1c1c1c", "hover": "#2e2e2e", "press": "#3d3d3d",
        "border": "#ffffff", "divider": "#ffd400", "text": "#ffffff", "muted": "#d4d4d4", "disabled_fg": "#8a8a8a",
        "accent": "#ffd400", "accent_hover": "#ffe34d", "accent_press": "#d9b400", "accent2": "#00e5ff",
        "accent_text": "#000000", "sel": "#ffd400", "sel_fg": "#000000", "trough": "#3a3a3a", "keep_bg": "#003d1f",
        "keep_fg": "#7dffb3", "extra_bg": "#552200", "extra_fg": "#ffd08a", "chart1": "#ffd400", "chart2": "#00e5ff",
        "chart3": "#7dffb3"},
    "light": {
        "bg": "#f8efff", "surface": "#ffffff", "surface2": "#f2e3ff", "hover": "#ead1ff", "press": "#e0baff",
        "border": "#e1cdf2", "divider": "#b88bdc", "text": "#391b52", "muted": "#785496", "disabled_fg": "#b79fcb",
        "accent": "#6a2fb0", "accent_hover": "#7d44c4", "accent_press": "#522377", "accent2": "#007fa8",
        "accent_text": "#ffffff", "sel": "#e4c9ff", "sel_fg": "#391b52", "trough": "#d7c0ea",
        "keep_bg": "#d9f7ee", "keep_fg": "#0c4a3c", "extra_bg": "#ffe9d2", "extra_fg": "#7a3b0c",
        "chart1": "#7c3aed", "chart2": "#0d8eb5", "chart3": "#2a9d8f"},
}
THEME_INFO = {"dark": {"label": "Midnight", "hint": "navy & purple", "dark": True},
              "sapphire": {"label": "Sapphire", "hint": "blue & violet", "dark": True},
              "forest": {"label": "Forest", "hint": "deep green", "dark": True},
              "ember": {"label": "Ember", "hint": "warm charcoal & orange", "dark": True},
              "slate": {"label": "Slate", "hint": "cool grey & blue", "dark": True},
              "contrast": {"label": "High contrast", "hint": "black, white & yellow", "dark": True},
              "light": {"label": "Light", "hint": "lavender", "dark": False},
              "paper": {"label": "Paper", "hint": "warm cream", "dark": False}}
P = dict(PALETTES["sapphire"], mode="sapphire")     # the active palette
UI_SCALE = 1.0                              # >1 on high-resolution screens (fixed pixel sizes are multiplied by it)


def init_scale(root):
    global UI_SCALE
    try:
        UI_SCALE = max(1.0, float(root.winfo_fpixels("1i")) / 96.0)
    except Exception:
        UI_SCALE = 1.0


WORDMARK_GLYPHS = {                           # the letters of the logo, so the name matches it
    "c": ["     ", "     ", " ### ", "#   #", "#    ", "#   #", " ### "],
    "r": ["     ", "     ", "# ## ", "##  #", "#    ", "#    ", "#    "],
    "a": ["     ", "     ", " ### ", "    #", " ####", "#   #", " ####"],
    "t": [" #   ", " #   ", "#### ", " #   ", " #   ", " #  #", "  ## "],
    "e": ["     ", "     ", " ### ", "#   #", "#####", "#    ", " ####"],
    ".": ["  ", "  ", "  ", "  ", "  ", "  ", "##"],
}
WORDMARK_TEXT = crate.APP_NAME + "."          # the name as it is written in the logo


def wordmark_image(text, color, scale):
    """The app's name in the logo's pixel letters, as a picture (transparent background)."""
    widths = [len(WORDMARK_GLYPHS.get(ch, ["     "])[0]) for ch in text]
    img = tk.PhotoImage(width=(sum(w + 1 for w in widths) - 1) * scale, height=7 * scale)
    x0 = 0
    for ch, w in zip(text, widths):
        for y, row in enumerate(WORDMARK_GLYPHS.get(ch, [])):
            for x, c in enumerate(row):
                if c == "#":
                    px = (x0 + x) * scale
                    img.put(color, to=(px, y * scale, px + scale, (y + 1) * scale))
        x0 += w + 1
    return img


def gear_image(color, scale):
    """The settings gear: a round body with a hole and eight even teeth, drawn on a (12 x scale) pixel square so it is
    crisp at any size and does not depend on the font having a gear symbol."""
    n = 12 * scale
    k = n / 24.0                                           # the shape is designed on a 24 x 24 grid
    body, hole, tip, half = 7.6 * k, 3.4 * k, 11.4 * k, 1.9 * k
    c = (n - 1) / 2
    axes = [(math.cos(math.pi * i / 4), math.sin(math.pi * i / 4)) for i in range(8)]
    img = tk.PhotoImage(width=n, height=n)
    for y in range(n):
        run = None
        for x in range(n + 1):
            on = False
            if x < n:
                dx, dy = x - c, y - c
                d = math.hypot(dx, dy)
                on = hole < d <= body or (body < d <= tip and any(
                    dx * ax + dy * ay > 0 and abs(dy * ax - dx * ay) <= half for ax, ay in axes))
            if on and run is None:
                run = x
            elif not on and run is not None:
                img.put(color, to=(run, y, x, y + 1))
                run = None
    return img


FONT_NAMES = ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkCaptionFont", "TkFixedFont")
FONT_ORIGINAL = {}                           # what Tk chose for each font before we touched it
FONT_FILES = {"Silkscreen": ("Silkscreen-Regular.ttf", "Silkscreen-Bold.ttf")}
FONT_CHOICES = ("Default", "Silkscreen")
FONT_BY_LABEL = {}
SYSTEM_FONT_NAME = ("Segoe UI" if sys.platform.startswith("win") else "San Francisco" if sys.platform == "darwin" else "System font")
FONT_LABELS = {"Default": SYSTEM_FONT_NAME, "Silkscreen": "Silkscreen"}          # what the drop-down shows
FONT_BY_LABEL.update({v: k for k, v in FONT_LABELS.items()})
FONT_STATE = {"choice": "Default"}


def register_font_file(path):
    """Make a font file usable by this program only (nothing is installed). Returns True if the system took it. Tk cannot
    load a font file itself, so each system is asked in its own way; any failure just means the font is not available."""
    path = str(path)
    try:
        if sys.platform.startswith("win"):
            import ctypes
            return bool(ctypes.windll.gdi32.AddFontResourceExW(ctypes.c_wchar_p(path), 0x10, 0))      # FR_PRIVATE
        if sys.platform == "darwin":
            import ctypes
            import ctypes.util
            cf = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreFoundation"))
            ct = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreText"))
            cf.CFURLCreateFromFileSystemRepresentation.restype = ctypes.c_void_p
            cf.CFURLCreateFromFileSystemRepresentation.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_bool]
            ct.CTFontManagerRegisterFontsForURL.restype = ctypes.c_bool
            ct.CTFontManagerRegisterFontsForURL.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
            raw = path.encode("utf-8")
            url = cf.CFURLCreateFromFileSystemRepresentation(None, raw, len(raw), False)
            return bool(ct.CTFontManagerRegisterFontsForURL(url, 1, None))                           # 1 = this process only
        import ctypes
        import ctypes.util
        fc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("fontconfig") or "libfontconfig.so.1")
        fc.FcConfigAppFontAddFile.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        return bool(fc.FcConfigAppFontAddFile(None, path.encode("utf-8")))
    except Exception:
        return False


def font_available(root, family):
    try:
        return family in tkfont.families(root)
    except Exception:
        return False


def load_font(root, family):
    """Register the program's own copy of a font (the fonts folder), and say whether the family can now be used."""
    if font_available(root, family):
        return True
    for name in FONT_FILES.get(family, ()):
        p = crate.resource_path("fonts") / name
        if p.exists():
            register_font_file(p)
    return font_available(root, family)


UI_FONTS = {}                                  # headings and the like: named fonts that follow the chosen font
FONT_STATE["why"] = ""                         # why Silkscreen could not be used, if it could not


def _fit_ui_font(f, size, weight):
    base = tkfont.nametofont("TkDefaultFont")
    cur = base.cget("size")
    orig = (FONT_ORIGINAL.get("TkDefaultFont") or {}).get("size") or cur
    px = max(5, int(round(size * abs(cur) / abs(orig)))) if orig else size
    f.configure(family=base.cget("family"), size=(-px if cur < 0 else px), weight=weight)


def ui_font(size, weight="normal"):
    """A font of about this size (as if the normal font were 10) in whatever font is chosen. It changes when the choice does."""
    key = (int(size), weight)
    f = UI_FONTS.get(key)
    if f is None:
        f = UI_FONTS[key] = tkfont.Font(name=f"CrateUI{key[0]}{weight}", family="TkDefaultFont", exists=False)
        _fit_ui_font(f, *key)
    return f


PET_FONTS = {}


def pet_font(root, size, weight="normal"):
    """The creatures' names and words are always Silkscreen (if the computer will load it), whatever font the rest uses."""
    key = (int(size), weight)
    f = PET_FONTS.get(key)
    if f is None:
        if load_font(root, "Silkscreen"):
            f = tkfont.Font(name=f"CratePet{key[0]}{weight}", family="Silkscreen", size=key[0], weight=weight, exists=False)
        else:
            f = ui_font(size, weight)
        PET_FONTS[key] = f
    return f


FONT_SAMPLE = "Check explicit content   Measure loudness   Frequency range   0123456789"
FONT_PAD = {"dx": 0, "dy": 0}                 # button padding changes that keep buttons the size they were with the normal font
FONT_WIDER = 1.3                              # Silkscreen text may be this much wider than the normal text...


def apply_font():
    """Give every standard Tk font the chosen family (or put back the original one). Needs a Tk root to exist.
    Silkscreen is drawn about as tall as the normal font but it is wider, and it may be: its size is the biggest one whose
    text is at most FONT_WIDER times as wide, and the buttons' padding is reduced by what the text gained (and adjusted
    for height), so every button keeps about the size it had."""
    for name in FONT_NAMES:
        try:
            f = tkfont.nametofont(name)
        except Exception:
            continue
        if name not in FONT_ORIGINAL:
            FONT_ORIGINAL[name] = dict(family=f.cget("family"), size=f.cget("size"))
            if sys.platform.startswith("win") and name != "TkFixedFont":
                FONT_ORIGINAL[name] = dict(family="Segoe UI", size=10)
            if name == "TkDefaultFont":
                try:
                    f.configure(**FONT_ORIGINAL[name])
                    FONT_ORIGINAL["ref"] = (f.measure(FONT_SAMPLE), f.metrics("linespace"))
                except Exception:
                    FONT_ORIGINAL["ref"] = None
    ref = FONT_ORIGINAL.get("ref")
    silk = FONT_STATE["choice"] == "Silkscreen"
    size, line, wide = None, None, None
    if silk:
        try:
            base = FONT_ORIGINAL["TkDefaultFont"]["size"]
            sign = -1 if base < 0 else 1
            for mag in range(abs(base) + 8, 4, -1):
                test = tkfont.Font(family="Silkscreen", size=sign * mag)
                if ref is None or test.measure(FONT_SAMPLE) <= ref[0] * FONT_WIDER:
                    size, line, wide = sign * mag, test.metrics("linespace"), test.measure(FONT_SAMPLE)
                    break
            if size is None:
                size = sign * 5
        except Exception as e:
            size = None
            FONT_STATE["why"] = f"sizing failed: {e}"
    FONT_PAD["dy"] = (ref[1] - line) // 2 if (silk and ref and line) else 0
    # a typical button label is about 16 characters; each side gives back half of what those characters gained
    FONT_PAD["dx"] = -int(((wide - ref[0]) / len(FONT_SAMPLE)) * 16 / 2) if (silk and ref and wide) else 0
    for name in FONT_NAMES:
        try:
            f = tkfont.nametofont(name)
            orig = FONT_ORIGINAL[name]
            if silk and size is not None:
                f.configure(family="Silkscreen", size=size)
            else:
                f.configure(**orig)
        except Exception:
            pass
    for (fs, fw), uf in list(UI_FONTS.items()):
        try:
            _fit_ui_font(uf, fs, fw)
        except Exception:
            pass
    global _COMPACT_FONT, _LINK_FONT
    _COMPACT_FONT = _LINK_FONT = None


def set_font_choice(root, choice):
    """Switch fonts. Returns False (and keeps the normal font) if the system would not load the chosen one."""
    if choice == "Silkscreen" and not load_font(root, "Silkscreen"):
        files = [str(crate.resource_path("fonts") / n) for n in FONT_FILES["Silkscreen"]]
        FONT_STATE["why"] = ("the font files were not found: " if not all(os.path.exists(x) for x in files) else
                             "the system did not accept the font files: ") + ", ".join(files)
        FONT_STATE["choice"] = "Default"
        apply_font()
        return False
    FONT_STATE["choice"] = choice if choice in FONT_CHOICES else "Default"
    apply_font()
    return True


def apply_theme(root, mode):
    """Style every ttk widget from the palette. Safe to call again to switch between light and dark."""
    P.clear()
    P.update(PALETTES[mode])
    P["mode"] = mode
    style = ttk.Style(root)
    style.theme_use("clam")
    apply_font()
    base = tkfont.nametofont("TkDefaultFont")
    try:
        bold = (base.actual("family"), abs(int(base.actual("size"))) or 10, "bold")
    except Exception:
        bold = ("TkDefaultFont", 10, "bold")
    bg, surf, surf2, bord, txt, mut = (P[k] for k in ("bg", "surface", "surface2", "border", "text", "muted"))
    root.configure(bg=bg)
    for opt, val in (("background", surf2), ("foreground", txt), ("selectBackground", P["sel"]),
                     ("selectForeground", P["sel_fg"])):
        root.option_add(f"*TCombobox*Listbox.{opt}", val)      # the drop-down list of a combobox

    style.configure(".", background=bg, foreground=txt, fieldbackground=surf2, bordercolor=bord, lightcolor=bord,
                    darkcolor=bord, troughcolor=surf2, focuscolor=P["accent"], selectbackground=P["sel"],
                    selectforeground=P["sel_fg"], insertcolor=txt)
    style.map(".", foreground=[("disabled", P["disabled_fg"])])
    style.configure("TFrame", background=bg)
    style.configure("Bar.TFrame", background=surf)
    style.configure("TLabel", background=bg, foreground=txt)
    style.configure("Bar.TLabel", background=surf, foreground=txt)
    style.configure("Muted.TLabel", background=bg, foreground=mut)
    style.configure("TLabelframe", background=bg, bordercolor=bord, lightcolor=bord, darkcolor=bord, relief="solid")
    style.configure("TLabelframe.Label", background=bg, foreground=mut)
    style.configure("TSeparator", background=bord)

    pad = (max(3, int(14 * UI_SCALE) + FONT_PAD["dx"]), max(1, int(6 * UI_SCALE) + FONT_PAD["dy"]))
    style.configure("TButton", background=surf2, foreground=txt, bordercolor=bord, lightcolor=surf2, darkcolor=surf2,
                    relief="flat", padding=pad, anchor="center")
    cf = compact_font()                                  # smaller buttons, for when the window is narrow
    style.configure("Compact.TButton", padding=(max(2, int(8 * UI_SCALE) + FONT_PAD["dx"]), max(1, int(3 * UI_SCALE) + FONT_PAD["dy"])), font=cf)
    style.configure("Compact.TCheckbutton", font=cf)
    style.configure("Icon.TButton", padding=0)                       # the square gear button
    lf = link_font()
    style.configure("Link.TLabel", background=surf, foreground=mut, font=lf)
    style.map("Link.TLabel", foreground=[("active", P["accent"])], background=[("active", surf)])   # only the text lights up
    style.map("TButton", background=[("disabled", surf), ("pressed", P["press"]), ("active", P["hover"])],
              lightcolor=[("pressed", P["press"]), ("active", P["hover"])],
              darkcolor=[("pressed", P["press"]), ("active", P["hover"])],
              bordercolor=[("focus", P["accent"])])
    style.configure("Accent.TButton", background=P["accent"], foreground=P["accent_text"], bordercolor=P["accent"],
                    lightcolor=P["accent"], darkcolor=P["accent"], relief="flat", padding=pad)
    style.map("Accent.TButton", background=[("disabled", surf2), ("pressed", P["accent_press"]), ("active", P["accent_hover"])],
              lightcolor=[("pressed", P["accent_press"]), ("active", P["accent_hover"])],
              darkcolor=[("pressed", P["accent_press"]), ("active", P["accent_hover"])],
              bordercolor=[("pressed", P["accent_press"]), ("active", P["accent_hover"])],
              foreground=[("disabled", P["disabled_fg"])])

    style.configure("TEntry", fieldbackground=surf2, foreground=txt, insertcolor=txt, bordercolor=bord,
                    lightcolor=bord, darkcolor=bord, padding=6)
    style.map("TEntry", bordercolor=[("focus", P["accent"])], lightcolor=[("focus", P["accent"])],
              darkcolor=[("focus", P["accent"])], fieldbackground=[("disabled", surf)])
    style.configure("TCombobox", fieldbackground=surf2, background=surf2, foreground=txt, arrowcolor=mut,
                    bordercolor=bord, lightcolor=bord, darkcolor=bord, padding=6)
    style.map("TCombobox", fieldbackground=[("readonly", surf2), ("disabled", surf)],
              foreground=[("readonly", txt)], selectbackground=[("readonly", surf2)],
              selectforeground=[("readonly", txt)], bordercolor=[("focus", P["accent"])],
              arrowcolor=[("disabled", P["disabled_fg"])])
    for name in ("TCheckbutton", "TRadiobutton"):
        style.configure(name, background=bg, foreground=txt, indicatorbackground=surf2,
                        indicatorforeground=P["accent"], bordercolor=bord, focuscolor=bg)
        style.map(name, background=[("active", bg)],
                  indicatorbackground=[("selected", P["accent"]), ("active", P["hover"])],
                  indicatorforeground=[("selected", P["accent_text"])])
    for orient in ("Vertical", "Horizontal"):
        style.configure(f"{orient}.TScrollbar", background=surf2, troughcolor=bg, bordercolor=bg, lightcolor=surf2,
                        darkcolor=surf2, arrowcolor=mut, relief="flat", gripcount=0, arrowsize=int(14 * UI_SCALE))
        style.map(f"{orient}.TScrollbar", background=[("pressed", P["press"]), ("active", P["hover"])])

    style.configure("TNotebook", background=bg, borderwidth=0, tabmargins=(10, 6, 0, 0))
    style.configure("TNotebook.Tab", background=bg, foreground=mut, borderwidth=0, lightcolor=bg, darkcolor=bg,
                    bordercolor=bg, padding=(int(18 * UI_SCALE), max(1, int(8 * UI_SCALE) + FONT_PAD["dy"])))
    style.map("TNotebook.Tab", background=[("selected", surf)], lightcolor=[("selected", surf)],
              darkcolor=[("selected", surf)], bordercolor=[("selected", bord)],
              foreground=[("selected", txt), ("active", txt)])

    style.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])      # no outer border
    style.configure("Treeview", background=surf, fieldbackground=surf, foreground=txt, borderwidth=0,
                    relief="flat", rowheight=int(28 * UI_SCALE))
    style.map("Treeview", background=[("selected", P["sel"])], foreground=[("selected", P["sel_fg"])])
    # a visible line between column headings, so the edges you drag to resize are easy to see
    style.configure("Treeview.Heading", background=surf2, foreground=txt, relief="raised", borderwidth=1,
                    bordercolor=P["divider"], lightcolor=P["divider"], darkcolor=P["divider"],
                    padding=(8, 6), font=bold)
    style.map("Treeview.Heading", background=[("active", P["hover"])])


def dark_titlebar(win):
    """Best effort: a dark (or light) title bar on Windows 10/11 to match the theme. Harmless elsewhere."""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        flag = ctypes.c_int(1 if THEME_INFO.get(P["mode"], {}).get("dark") else 0)
        for attr in (20, 19):            # the attribute number differs between Windows 10 builds and 11
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(flag), ctypes.sizeof(flag))
    except Exception:
        pass


def open_path(path):
    """Show a folder or file with the system's file manager / default program."""
    path = str(path)
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception:
        pass


def menu_colors():
    """Colours for right-click menus (Windows may draw its own native popup menus and ignore some of these)."""
    # disabledforeground matters: without it Windows draws a disabled entry embossed (a pale shadow behind the text),
    # which looks like a colour offset
    return dict(bg=P["surface"], fg=P["text"], activebackground=P["accent"], activeforeground=P["accent_text"], bd=0,
                disabledforeground=P["disabled_fg"], relief="flat", activeborderwidth=0)


# ---- hover tips: rest the pointer on a button or menu option for a moment and a small note says what it does
TIP_DELAY_MS = 800
TIPS = {
    "scan folder": "Read the music files in a folder and add them to the library. Rescanning is safe: loudness and explicit-check results are kept.",
    "review": "Go through tracks one at a time: listen, see quality and loudness, fix the tags, and file the track in one window. Works on the selected tracks, or on the ones in the table you have not reviewed.",
    "review these tracks": "Open Review mode on the selected tracks.",
    "find duplicates": "Look for the same song more than once (same tags, or the same audio) and help you keep the best copy.",
    "fill tags": "Fill blank artist and title tags from the file names, or guess missing artists online.",
    "check explicit content": "Look up each song's lyrics online and flag explicit words. Works on the selected tracks, or all of them.",
    "measure loudness": "Measure how loud each track is (LUFS and true peak) so you can match volumes. The audio is not changed.",
    "frequency range": "Find the lowest and highest frequency each track really contains (like 20 Hz – 16 kHz). Handy for spotting low-quality files. Works on the selected tracks, or all unmeasured ones.",
    "analyze frequency range": "Find the lowest and highest frequency in the selected tracks (like 20 Hz – 16 kHz).",
    "cancel": "Stop the job that is running. What was finished so far is kept.",
    "setup": "Settings and one-time set-ups: theme, accounts and keys, listening options, loudness tags and files.",
    "about": "Version, where your data is stored and which helper programs were found.",
    "more": "More buttons that did not fit at this window size.",
    "add playlist": "Bring in a playlist (CSV file, link, your Spotify playlists or a pasted list) or start an empty one.",
    "export": "Save this playlist for Serato or Rekordbox (M3U8), copy its files to a folder, or save the songs you still need.",
    "tools": "Every job crate can do on your library: review, duplicates, tags, genres, artwork, explicit check, loudness and more.",
    "filter": "Narrow the table: by content, favorites, missing tags or low bitrate. The number shows how many filters are on.",
    "house": "Each creature has a room of its own and sometimes visits the others. Click one to say hi, or a bowl, or the floor of a room.",
    "pet info": "How tidy your library is, what would help most, recent meals and how it all works.",
    "columns": "Choose which columns the table shows and in what order.",
    "fit columns": "Resize the columns to fit what they contain.",
    "find genres": "Suggest genres from the audio (AcoustID and MusicBrainz) or from Discogs. You review every suggestion before anything is written.",
    "find artwork": "Look up cover art for your tracks and embed it. You choose the size and whether to replace existing pictures.",
    "find missing info": "Look for what your tracks are missing: title and artist, genre, year or artwork. You choose which.",
    "content to titles": "Add (Clean) or (Explicit) to the track titles, based on the Content column.",
    "add clean / explicit": "Add (Clean) or (Explicit) to the track titles, based on the Content column.",
    "sync with disk": "Bring the library up to date with your folders: new files are added, deleted ones dropped, moved ones followed.",
    "empty folders": "List folders that contain no files at all and delete the ones you pick.",
    "folders": "Show or hide the folder tree beside the table.",
    "low bitrate": "Show only lossy tracks under 256 kbps.",
    "missing artist": "Show only tracks with no artist or no title.",
    "favorites only": "Show only the tracks you marked as favorites (★).",
    "favorite": "Mark the selected tracks as favorites (★), or remove the mark. Shortcut: F while the table is selected.",
    "apply to selected": "Write the boxes you filled in to the selected files' tags.",
    "rename file": "Rename the selected file.",
    "rename from": "Rename files as 'Artist - Title' using their tags.",
    "play / pause": "Play the selected track, or pause it.",
    "show in folder": "Open the folder holding the selected file.",
    "move to folder": "Move the selected files to another folder.",
    "copy to folder": "Copy the selected files to another folder.",
    "add to playlist": "Add the selected tracks to a playlist.",
    "verify with audio": "Listen to the song itself to confirm whether it is clean or explicit.",
    "show explicit words": "Show the words that were flagged in the selected track.",
    "mark content as": "Set Clean or Explicit by hand, or clear it to check again later.",
    "delete (send": "Send the selected files to the Recycle Bin.",
    "delete permanently": "Delete the selected files for good. This cannot be undone.",
    "move the selected tracks here": "Move the tracks selected in the table into this folder.",
    "new folder": "Create a new folder inside this one.",
    "rename folder": "Rename this folder on disk. The library follows.",
    "move folder to": "Move this folder inside another one.",
    "move up": "Move this one up in the list.",
    "move down": "Move this one down in the list.",
    "sort the folders": "Sort the folders inside this one A to Z.",
    "delete folder": "Delete this folder. Empty ones go at once; others go to the Recycle Bin after you confirm.",
    "remove from library": "Stop using this scanned folder. Your files are not touched.",
    "show in file explorer": "Open this folder in your file manager.",
    "refresh folders": "Re-read the folder list and check the folders for changes.",
    # Duplicates tab
    "toggle keep": "Switch the selected copies between keep and extra.",
    "keep only the selected": "Keep the selected copy of each song and mark the others as extras.",
    "move extras": "Move every copy marked as an extra into a folder you choose. Nothing is deleted.",
    "check audio": "Compare the audio of the selected copies (quality and loudness) to help you choose which to keep.",
    # Playlists tab
    "import csv": "Bring in a playlist from a CSV file (for example an export from Exportify) and compare it with your library.",
    "import link": "Bring in a playlist from a link (Spotify or a text list on the web).",
    "my spotify playlists": "Pick one of your own Spotify playlists to import.",
    "paste a list": "Type or paste a list of songs, one per line, as a playlist.",
    "new empty playlist": "Start a playlist with nothing in it, to fill from your library.",
    "match again": "Compare the playlist with your library again, for example after adding files.",
    "save songs i need": "Save the songs you do not have yet as a CSV list.",
    "export playlist": "Save the playlist as an M3U8 file other players and DJ software can open.",
    "copy files to": "Copy the files of the matched songs into a folder, for example for a USB stick.",
    "compare selected": "Compare the selected song with the file in your library: quality, length and loudness.",
    "play the file": "Play the file your library has for this song.",
    "compare with my file": "Compare this song with the file in your library.",
    "pick the file": "Choose by hand which file in your library is this song.",
    "use the track selected": "Use the track selected in the Library tab as this song's file.",
    "mark as missing": "Say you do not have this song, so it is not matched again.",
    "match this song": "Let the app try to match this song again.",
    "remove from this playlist": "Take this song out of the playlist (your files are not touched).",
    "copy “artist": "Copy the song's 'Artist - Title' to the clipboard.",
}
_TIP_KEYS = sorted(TIPS, key=len, reverse=True)
_tip = {"win": None, "job": None, "owner": None}


def tip_for(label):
    k = str(label).split("   (")[0].replace("…", "").replace("▾", "").strip().lower()
    for key in _TIP_KEYS:
        if k.startswith(key):
            return TIPS[key]
    return None


def tip_hide():
    try:
        if _tip["job"] is not None and _tip["owner"] is not None:
            _tip["owner"].after_cancel(_tip["job"])
    except Exception:
        pass
    _tip["job"] = None
    try:
        if _tip["win"] is not None:
            _tip["win"].destroy()
    except Exception:
        pass
    _tip["win"] = None


def tip_show(owner, text):
    tip_hide()
    if not text:
        return
    try:
        w = tk.Toplevel(owner)
        w.withdraw()
        w.overrideredirect(True)
        try:
            w.attributes("-topmost", True)
        except tk.TclError:
            pass
        tk.Label(w, text=text, justify="left", wraplength=int(320 * UI_SCALE), bg=P["surface2"], fg=P["text"],
                 padx=10, pady=6, bd=1, relief="solid", highlightthickness=0).pack()
        w.update_idletasks()
        x, y = owner.winfo_pointerx() + 14, owner.winfo_pointery() + 20
        x = max(0, min(x, owner.winfo_screenwidth() - w.winfo_reqwidth() - 8))
        y = max(0, min(y, owner.winfo_screenheight() - w.winfo_reqheight() - 8))
        w.geometry(f"+{x}+{y}")
        w.deiconify()
        _tip["win"] = w
    except Exception:
        _tip["win"] = None


def tip_bind(widget, text):
    """Show `text` (a string, or a function that returns one) after the pointer rests on the widget for a moment."""
    def enter(_e=None):
        tip_hide()
        _tip["owner"] = widget

        def fire():
            _tip["job"] = None
            t = text() if callable(text) else text
            if t:
                tip_show(widget, t)
        try:
            _tip["job"] = widget.after(TIP_DELAY_MS, fire)
        except Exception:
            pass

    widget.bind("<Enter>", enter, add="+")
    widget.bind("<Leave>", lambda e: tip_hide(), add="+")
    widget.bind("<ButtonPress>", lambda e: tip_hide(), add="+")
    widget.bind("<Destroy>", lambda e: tip_hide(), add="+")


def tip_menu(m):
    """Give a menu hover tips for its options."""
    def select(_e=None):
        tip_hide()
        try:
            idx = m.index("active")
            if idx is None or idx == "none":
                return
            text = tip_for(m.entrycget(idx, "label"))
        except Exception:
            return
        if text:
            _tip["owner"] = m
            _tip["job"] = m.after(TIP_DELAY_MS, lambda: (_tip.update(job=None), tip_show(m, text)))

    try:
        m.bind("<<MenuSelect>>", select, add="+")
        m.bind("<Unmap>", lambda e: tip_hide(), add="+")
    except Exception:
        pass
    return m


# What opens a right-click menu. Windows and Linux: the right mouse button. macOS: a two-finger click or Control+click.
# Control+click must NOT open a menu on Windows or Linux: there it adds a track to the selection.
CONTEXT_SEQS = ("<Button-2>", "<Control-Button-1>", "<Button-3>") if sys.platform == "darwin" else ("<Button-3>",)
# The modifier keys that mean "I am selecting, not dragging": Shift and Ctrl (and Command on a Mac).
SELECT_KEYS = 0x0001 | 0x0004 | (0x0008 if sys.platform == "darwin" else 0)


DRAG_PIXELS = 6          # a press that moves less than this is a click, not a drag


def _setting_dict(key):
    value = crate.load_settings().get(key)
    return value if isinstance(value, dict) else {}


def saved_column_order(name, columns):
    """The column order last chosen for the table called `name`, tolerating columns added or removed since."""
    columns = list(columns)
    saved = _setting_dict("column_order").get(name) if name else None
    if not isinstance(saved, list):
        return columns
    kept = [c for c in saved if c in columns]
    fresh = [c for c in columns if c not in saved]
    front = [c for c in fresh if c == "favorite"]              # the new ★ column belongs at the left, not after Path
    return front + kept + [c for c in fresh if c not in front]


def saved_widths(name):
    """The column widths you last set by hand for the table called `name` ({column: pixels}); {} if you never have.
    Rescaled if the screen scaling has changed since."""
    saved = _setting_dict("column_widths").get(name) if name else None
    if not isinstance(saved, dict) or not isinstance(saved.get("w"), dict):
        return {}
    k = UI_SCALE / (saved.get("scale") or UI_SCALE)
    return {c: max(int(30 * UI_SCALE), int(w * k)) for c, w in saved["w"].items() if isinstance(w, (int, float))}


def save_widths(name, widths):
    if name:
        allw = _setting_dict("column_widths")
        if widths:
            allw[name] = {"scale": UI_SCALE, "w": widths}
        else:
            allw.pop(name, None)
        crate.save_setting("column_widths", allw)


def saved_hidden(name, columns, default=()):
    """The columns switched off for the table called `name` (or the table's defaults if never changed)."""
    saved = _setting_dict("column_hidden").get(name) if name else None
    if isinstance(saved, list):
        return {c for c in saved if c in columns}
    return {c for c in default if c in columns}


def save_column_layout(name, order, hidden):
    if name:
        orders, hid = _setting_dict("column_order"), _setting_dict("column_hidden")
        orders[name], hid[name] = list(order), sorted(hidden)
        crate.save_setting("column_order", orders)
        crate.save_setting("column_hidden", hid)


def enable_column_reorder(tree, columns, name=None, on_click=None, default_hidden=(), choose=None):
    """Column controls for a table:
      * drag a column heading left or right to reorder the columns (the first, tree column stays put);
      * a click without dragging is passed to on_click(column) (used for sorting);
      * right-click a heading for 'Choose columns…' (calls choose(tree), if given) and 'Reset columns';
      * columns can be switched off and on with tree.set_column_visible(key, shown).
    Order and visibility are remembered under `name`. Adds tree.get_column_order() (all columns, in order),
    tree.get_hidden(), tree.set_column_visible(), tree.reset_columns()."""
    columns = list(columns)
    state = {"order": saved_column_order(name, columns), "hidden": saved_hidden(name, columns, default_hidden),
             "drag": None, "ghost": None, "resize": False}
    memory = {"w": saved_widths(name)}      # the widths you set by hand; while there are none, widths are automatic
    tree.width_memory = memory

    def remember_widths():
        memory["w"] = {c: int(tree.column(c, "width")) for c in [*columns, "#0"]}
        save_widths(name, memory["w"])

    def forget_widths():
        memory["w"] = {}
        save_widths(name, {})

    def visible():
        return [c for c in state["order"] if c not in state["hidden"]]

    def apply():
        tree.configure(displaycolumns=visible())

    def persist():
        save_column_layout(name, state["order"], state["hidden"])

    def column_at(x):
        """The shown data column under x, or None (the tree column, or past the last column)."""
        try:
            n = int(str(tree.identify_column(x)).lstrip("#"))
        except ValueError:
            return None
        shown = visible()
        return shown[n - 1] if 1 <= n <= len(shown) else None

    def end_drag():
        if state["ghost"] is not None:
            state["ghost"].destroy()
            state["ghost"] = None
        tree.configure(cursor="")

    def press(e):
        state["drag"] = None
        if tree.identify_region(e.x, e.y) == "separator" and edge_column(e) == "favorite":
            return "break"                                  # the ★ column's edge cannot be dragged
        state["resize"] = tree.identify_region(e.x, e.y) == "separator"          # dragging a column's edge
        if tree.identify_region(e.x, e.y) == "heading":
            state["drag"] = {"key": column_at(e.x), "x0": e.x, "moved": False}

    def motion(e):
        d = state["drag"]
        if not d or d["key"] is None or (not d["moved"] and abs(e.x - d["x0"]) < DRAG_PIXELS):
            return
        d["moved"] = True
        if state["ghost"] is None:
            state["ghost"] = tk.Label(tree, text=str(tree.heading(d["key"], "text") or d["key"]), bg=P["accent"],
                                      fg=P["accent_text"], padx=8, pady=2)
        state["ghost"].place(x=e.x + 12, y=max(e.y, 0) + 8)
        tree.configure(cursor="fleur")

    def release(e):
        if state["resize"]:
            state["resize"] = False
            remember_widths()                       # you sized a column: from now on the app leaves the widths alone
        d, state["drag"] = state["drag"], None
        end_drag()
        if not d or d["key"] is None:
            return
        if not d["moved"]:
            if on_click and tree.identify_region(e.x, e.y) == "heading":
                on_click(d["key"])
            return
        old = state["order"]
        rest = [k for k in old if k != d["key"]]
        target = column_at(e.x)
        if target is not None:
            dest = old.index(target)                      # take the target column's place; the others shift over
        else:
            dest = 0 if str(tree.identify_column(e.x)) == "#0" else len(rest)
        new = rest[:dest] + [d["key"]] + rest[dest:]
        if new != old:
            state["order"] = new
            apply()
            persist()

    def set_visible(key, shown):
        if shown:
            state["hidden"].discard(key)
        elif key in visible() and len(visible()) > 1:      # there must always be a column left to see
            state["hidden"].add(key)
        apply()
        persist()

    def reset():
        state["order"], state["hidden"] = list(columns), {c for c in default_hidden if c in columns}
        apply()
        persist()
        forget_widths()                             # …and the widths go back to fitting themselves
        refit = getattr(tree, "on_refit", None)
        if refit:
            refit()

    def fit_column(key):
        """Make one column as wide as its longest text (heading included)."""
        if key == "favorite":
            return                                           # the ★ column never changes width
        try:
            f = tkfont.Font(font=str(ttk.Style().lookup("Treeview", "font") or "TkDefaultFont"))
        except Exception:
            f = tkfont.nametofont("TkDefaultFont")
        vals = [str(tree.set(i, key)) for i in tree.get_children()]
        longest = sorted(vals, key=len)[-40:]
        wanted = max([f.measure(str(tree.heading(key, "text") or "")) + int(40 * UI_SCALE)]
                     + [f.measure(t) + int(24 * UI_SCALE) for t in longest])
        tree.column(key, width=int(min(wanted, 1100 * UI_SCALE)), stretch=False)
        remember_widths()

    def fit_all():
        for c in visible():
            fit_column(c)

    def edge_column(e):
        """The column whose right edge is under the pointer (a double-click on the line between two headings)."""
        shown = visible()
        try:
            show = str(tree.cget("show"))
            cols = (["#0"] if "tree" in show else []) + shown
            widths = [int(tree.column(c, "width")) for c in cols]
            left = -tree.xview()[0] * sum(widths)                    # how far the table is scrolled sideways
            best, edge = None, left
            for c, w in zip(cols, widths):
                edge += w
                d = abs(edge - e.x)
                if c in shown and (best is None or d < best[0]):
                    best = (d, c)
            if best and best[0] <= 10 * UI_SCALE:
                return best[1]
        except (tk.TclError, ValueError, TypeError):
            pass
        return None

    def double(e):
        if tree.identify_region(e.x, e.y) in ("separator", "heading"):
            col = edge_column(e)
            if col == "favorite":
                return "break"
            if col:
                fit_column(col)
                return "break"

    def heading_menu(e):
        if tree.identify_region(e.x, e.y) != "heading":
            return
        m = tip_menu(tk.Menu(tree, tearoff=0, **menu_colors()))
        if choose:
            m.add_command(label="Choose columns…", command=lambda: choose(tree))
        m.add_command(label="Reset columns", command=reset)
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    if state["order"] != columns or state["hidden"]:
        apply()
    tree.bind("<ButtonPress-1>", press, add="+")
    tree.bind("<B1-Motion>", motion, add="+")
    tree.bind("<ButtonRelease-1>", release, add="+")
    tree.bind("<Double-Button-1>", double, add="+")
    for seq in CONTEXT_SEQS:
        tree.bind(seq, heading_menu, add="+")
    tree.get_column_order = lambda: list(state["order"])
    tree.get_hidden = lambda: set(state["hidden"])
    tree.set_column_visible = set_visible
    tree.reset_columns = reset
    tree.remember_widths = remember_widths
    tree.forget_widths = forget_widths
    tree.fit_column, tree.fit_all = fit_column, fit_all


def scrolled_tree(parent, columns, name=None, on_click=None, default_hidden=(), choose=None, **opts):
    """A Treeview with vertical AND horizontal scrollbars. Returns (frame, tree). Its column headings can be
    dragged to reorder the columns, and columns can be hidden (see enable_column_reorder); the choices are
    remembered under `name`. on_click(column) is called for a plain click on a heading."""
    frame = ttk.Frame(parent)
    tree = ttk.Treeview(frame, columns=columns, **opts)
    vsb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    hsb = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
    tree.grid(row=0, column=0, sticky="nsew")
    vsb.grid(row=0, column=1, sticky="ns")
    hsb.grid(row=1, column=0, sticky="ew")
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)
    tree.bind("<Shift-MouseWheel>", lambda e: tree.xview_scroll(-3 if e.delta > 0 else 3, "units"))
    enable_column_reorder(tree, list(columns), name, on_click, default_hidden, choose)
    return frame, tree


HOUSE_TICK_MS = 120                               # one tick of the creatures' house
PET_TICK_MS = 380                                 # one beat of the creature's animation
def local_hour():
    """The time of day on this computer's clock, in hours (13.5 = half past one)."""
    t = time.localtime()
    return t.tm_hour + t.tm_min / 60


SKIES = {                                      # the sky's colours from the top down, for each time of day
    "dawn": ("#3b4a86", "#8a6aa0", "#d6879a", "#f2a26e", "#f8c98a"),
    "day": ("#3a86dc", "#5fa6ea", "#86c1f2", "#b0d9f8", "#d4ecfd"),
    "dusk": ("#2b2466", "#5a3a84", "#a1487e", "#e0704f", "#f4a255"),
    "night": ("#050918", "#091030", "#0e1740", "#142050", "#1a2a5c"),
}


def sky_for(hour):
    """Which part of the day it is (dawn, day, dusk or night) and how far through its sun or moon trip it is (0 to 1)."""
    if 5 <= hour < 8:
        phase = "dawn"
    elif 8 <= hour < 17:
        phase = "day"
    elif 17 <= hour < 20:
        phase = "dusk"
    else:
        phase = "night"
    if phase == "night":
        t = ((hour - 20) % 24) / 9                      # 8 pm to 5 am: the moon's trip
    else:
        t = (hour - 5) / 15                             # 5 am to 8 pm: the sun's trip
    return phase, max(0.0, min(1.0, t))


def pet_scale(level):
    """How big it is drawn on its tab: an egg is small, and it grows a little as its level rises."""
    return 4 if level == 0 else min(6, 4 + level // 6)



PET_MINI_SCALE = 2                                              # and in the toolbar


blend = cratepet.blend


def pet_palette(species, shiny=False):
    """A colour for every colour key of the creature's sprites, matched to the theme that is selected now."""
    return cratepet.palette_for(P, species or "egg", shiny)


CONTENT_FILTERS = ("All content", "Explicit", "Clean", "Unknown", "Not checked")


def char_px(chars):
    """About how wide a text box of this many characters is, in pixels (for planning a bar's layout)."""
    return int(chars * tkfont.nametofont("TkDefaultFont").measure("0") * 1.05) + int(18 * UI_SCALE)


def fit_window(win, width, height, min_width=720, min_height=540):
    """Size a window to what it needs, but never larger than the screen: a window wider or taller than the screen has
    parts you cannot reach (the buttons, the scroll bars). It is centred, and given a minimum size so the table inside
    always keeps room."""
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    w, h = min(int(width * UI_SCALE), sw - 60), min(int(height * UI_SCALE), sh - 120)
    win.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}")
    win.minsize(min(int(min_width * UI_SCALE), w), min(int(min_height * UI_SCALE), h))
    win._want_width = w


def wrap_to_window(win, *labels, margin=40):
    """Make text re-wrap to the window's real width as it is resized, instead of a fixed width that may be wider than
    the window (which cuts the text off at the edge)."""
    def fit():
        width = win.winfo_width()
        width = width if isinstance(width, int) and width > 100 else getattr(win, "_want_width", 800)
        for lab in labels:
            lab.configure(wraplength=max(300, width - margin))

    win.bind("<Configure>", lambda e: fit() if e.widget is win else None, add="+")
    fit()


_COMPACT_FONT = None


_LINK_FONT = None


def link_font():
    """The small font, underlined (for text that works like a link)."""
    global _LINK_FONT
    if _LINK_FONT is None:
        try:
            _LINK_FONT = compact_font().copy()
            _LINK_FONT.configure(underline=True)
        except Exception:
            _LINK_FONT = compact_font()
    return _LINK_FONT


def compact_font():
    """The normal font, a size smaller (for the small buttons)."""
    global _COMPACT_FONT
    if _COMPACT_FONT is None:
        base = tkfont.nametofont("TkDefaultFont")
        try:
            f = base.copy()
            size = int(base.cget("size"))
            f.configure(size=size + 1 if size < 0 else max(7, size - 1))        # a negative size is in pixels: nearer zero is smaller
            _COMPACT_FONT = f
        except Exception:
            _COMPACT_FONT = base
    return _COMPACT_FONT


# ------------------------------------------------------------------ bars that fit the width they are given
def plan_bar(items, avail, gap, more_w):
    """How a row of controls should look in `avail` pixels. items: [{'w': (normal, small), 'rank': n or None}] where w is the
    width at each size, and rank says what folds away first (lower first; None = never). more_w: the width of the
    "More" button at each size. Returns (level, hidden): level 0 = normal size, 1 = small size; hidden = indexes of the
    controls that go into the More menu.

    Order of preference: everything at normal size; everything at small size; then small size with controls folded away one at a
    time, lowest rank first, until it fits (or only the ones that never fold are left)."""
    n = len(items)

    def need(level, hidden):
        shown = [i for i in range(n) if i not in hidden]
        width = sum(items[i]["w"][level] for i in shown) + gap * max(0, len(shown) - 1)
        return width + (gap + more_w[level] if hidden else 0)

    for level in (0, 1):
        if need(level, set()) <= avail:
            return level, set()
    hidden = set()
    for i in sorted((i for i in range(n) if items[i]["rank"] is not None), key=lambda i: (items[i]["rank"], i)):
        hidden.add(i)
        if need(1, hidden) <= avail:
            break
    return 1, hidden


def padding_width(padding):
    """The horizontal space a ttk padding takes: a number, (x, y), or (left, top, right, bottom)."""
    p = list(padding) if isinstance(padding, (tuple, list)) else [padding]
    return int(p[0] + (p[2] if len(p) >= 3 else p[0]))


class ResponsiveBar:
    """A row of controls that fits whatever width it is given. Wide: normal buttons. Narrower: smaller buttons with shorter
    labels. Narrower still: the least important controls fold into a "More ▾" menu, one at a time. The ones that matter most
    (no rank) never fold away. Controls on the right are added from the right edge inwards."""

    all = weakref.WeakSet()                              # every bar, so they can all be refitted when the font changes

    def __init__(self, parent, style=None, padding=(0, 0), gap=6, menus=None, sticky=None):
        self.frame = ttk.Frame(parent, padding=padding, **({"style": style} if style else {}))
        ResponsiveBar.all.add(self)
        self.items, self.flex, self.gap, self.menus = [], [], gap, menus
        self.pad_x = padding_width(padding)
        self.level, self.hidden, self.width, self.cache = 0, set(), None, {}
        self.more = self.menu = None
        self.flex_min = int(110 * UI_SCALE)                # the room kept for the status text, if there is some
        self.frame.bind("<Configure>", self.on_configure)

    # ---- adding controls
    def _add(self, widget, kind, text, short, rank, side, **extra):
        self.items.append(dict(widget=widget, kind=kind, text=text, short=short, rank=rank, side=side, **extra))
        self.cache.clear()
        widget.pack(side=side, padx=(0, self.gap) if side == "left" else (self.gap, 0))
        if kind in ("button", "check", "popup") and text:
            tip_bind(widget, lambda t=text: tip_for(t))
        return widget

    def add_button(self, text, command, short=None, rank=None, side="left", **kw):
        return self._add(ttk.Button(self.frame, text=text, command=command, **kw), "button", text, short, rank, side, command=command)

    def add_check(self, text, variable, command=None, short=None, rank=None, side="left"):
        return self._add(ttk.Checkbutton(self.frame, text=text, variable=variable, command=command), "check", text, short, rank,
                         side, variable=variable, command=command)

    def add_popup(self, text, post, build, short=None, rank=None, side="right"):
        """A button that opens a menu: post() opens it from the button; build(menu) fills a menu with its entries (used when
        the button has folded into More, where it becomes a submenu)."""
        return self._add(ttk.Button(self.frame, text=text, command=post), "popup", text, short, rank, side, build=build)

    def add_widget(self, widget, widths, rank=None, side="left", configure=None, menu=None):
        """Any other control. widths = (normal, small) in pixels; configure(level) resizes it; menu(m) adds its entries to a menu
        when it folds into More (a control without one is simply hidden)."""
        return self._add(widget, "widget", "", None, rank, side, widths=widths, configure=configure, menu=menu)

    def add_flex(self, widget, side="left", expand=False, padx=0):
        """Text that takes whatever room is left (a status line): never part of the plan, and cropped first."""
        self.flex.append((widget, side, expand, padx))
        widget.pack(side=side, fill="x" if expand else "none", expand=expand, padx=padx)
        return widget

    def set_text(self, widget, text, short=None):
        """Change a button's label (the current theme's name, say) and fit the bar again."""
        for it in self.items:
            if it["widget"] is widget:
                it["text"], it["short"] = text, short
        self.cache.clear()
        for it in self.items:
            if it["widget"] is widget:
                self._apply_level(it, self.level)
        self.relayout(self.width, force=True)

    # ---- measuring
    def _apply_level(self, it, level):
        w = it["widget"]
        if it["kind"] in ("button", "popup"):
            w.configure(style="Compact.TButton" if level else "TButton", text=(it["short"] or it["text"]) if level else it["text"])
        elif it["kind"] == "check":
            w.configure(style="Compact.TCheckbutton" if level else "TCheckbutton", text=(it["short"] or it["text"]) if level else it["text"])
        elif it.get("configure"):
            it["configure"](level)

    def _estimate(self, it, level):
        """What Tk would ask for, worked out from the font (used when the real size is not available yet)."""
        text = (it["short"] or it["text"]) if level else it["text"]
        font = compact_font() if level else tkfont.nametofont("TkDefaultFont")
        pad = (8 if level else 14) * 2 * UI_SCALE
        return font.measure(text) + pad + (24 * UI_SCALE if it["kind"] == "check" else 0)

    def width_of(self, it, level):
        key = (id(it["widget"]), level, it["text"], it["short"])
        if key not in self.cache:
            if it["kind"] == "widget":
                self.cache[key] = int(it["widths"][level])
            else:
                self._apply_level(it, level)
                self.frame.update_idletasks()
                real = it["widget"].winfo_reqwidth()
                self._apply_level(it, self.level)
                self.cache[key] = int(real) if isinstance(real, int) and real > 1 else int(self._estimate(it, level))
        return self.cache[key]

    def more_width(self, level):
        fake = {"widget": self._more_button(), "kind": "button", "text": "More ▾", "short": "More ▾"}
        return self.width_of(fake, level)

    def _more_button(self):
        if self.more is None:
            self.more = ttk.Button(self.frame, text="More ▾", command=self.open_menu)
            tip_bind(self.more, TIPS["more"])
            self.menu = tip_menu(tk.Menu(self.frame, tearoff=0, **menu_colors()))
            if self.menus is not None:
                self.menus.append(self.menu)
        return self.more

    # ---- fitting
    def on_configure(self, event):
        if event.widget is self.frame and event.width > 1:         # Tk first reports a width of 1 before the real size is known
            self.relayout(event.width)

    def relayout(self, width=None, force=False):
        width = self.width if width is None else width
        if width is None:
            return
        self.width = width
        avail = width - self.pad_x - (self.flex_min if self.flex else 0)
        plan = [{"w": (self.width_of(it, 0), self.width_of(it, 1)), "rank": it["rank"]} for it in self.items]
        level, hidden = plan_bar(plan, avail, self.gap, (self.more_width(0), self.more_width(1)))
        if not force and level == self.level and hidden == self.hidden:
            return
        self.level, self.hidden = level, set(hidden)
        for it in self.items:
            it["widget"].pack_forget()
        for widget, *_ in self.flex:
            widget.pack_forget()
        if self.more is not None:
            self.more.pack_forget()
        for it in self.items:
            self._apply_level(it, level)
        shown = [it for i, it in enumerate(self.items) if i not in hidden]
        for it in [it for it in shown if it["side"] == "right"]:
            it["widget"].pack(side="right", padx=(self.gap, 0))
        for it in [it for it in shown if it["side"] == "left"]:
            it["widget"].pack(side="left", padx=(0, self.gap))
        if hidden:
            self._more_button().configure(style="Compact.TButton" if level else "TButton")
            self.more.pack(side="left", padx=(0, self.gap))
        for widget, side, expand, padx in self.flex:
            widget.pack(side=side, fill="x" if expand else "none", expand=expand, padx=padx)

    # ---- the More menu
    def open_menu(self):
        self.fill_menu(self.menu)
        b = self.more
        try:
            self.menu.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height())
        finally:
            self.menu.grab_release()

    def fill_menu(self, m):
        m.delete(0, "end")
        last_side = None
        for i, it in enumerate(self.items):
            if i not in self.hidden:
                continue
            if last_side is not None and it["side"] != last_side:
                m.add_separator()
            last_side = it["side"]
            state = "disabled" if it["widget"].instate(["disabled"]) else "normal"
            if it["kind"] == "button":
                m.add_command(label=it["text"], command=it["command"], state=state)
            elif it["kind"] == "check":
                m.add_checkbutton(label=it["text"], variable=it["variable"], command=it["command"], state=state)
            elif it["kind"] == "popup":
                sub = tip_menu(tk.Menu(m, tearoff=0, **menu_colors()))
                it["build"](sub)
                m.add_cascade(label=it["text"], menu=sub, state=state)
            elif it.get("menu"):
                it["menu"](m)

class ChoiceBox(ttk.Combobox):
    """A drop-down list that can be used in an edit panel like a text box (get / insert / delete)."""

    def __init__(self, parent, values, **kw):
        self.var = tk.StringVar()
        super().__init__(parent, textvariable=self.var, values=list(values), state="readonly", width=kw.pop("width", 18), **kw)

    def get(self):
        return self.var.get()

    def delete(self, first, last=None):
        self.var.set("")

    def insert(self, index, text):
        self.var.set(text)


def make_edit_widget(parent, key):
    """The box for one field of the edit panels: a drop-down for Content, a text box for the rest."""
    return ChoiceBox(parent, CONTENT_CHOICES, width=8) if key == "content" else ttk.Entry(parent, width=6)


EDIT_WEIGHTS = {"artist": 4, "title": 4, "album": 3, "genre": 2, "bpm": 1, "grouping": 2, "comment": 3, "content": 2}


EDIT_SHORT = {"Apply to selected": "Apply", "Rename file…": "Rename…", "Rename from tags…": "From tags…", "Content to titles…": "Titles…"}


def edit_changes(fields, initial):
    """What to write from an edit panel: every box that differs from what it showed when the selection was made. A box
    emptied on a single track clears that tag (with several tracks selected the boxes start empty, so empty means
    'leave it'). Content cannot be cleared this way: pick Not checked."""
    changes = {}
    for k, e in fields.items():
        v, was = e.get().strip(), initial.get(k, "")
        if v != was and (v or was) and not (k == "content" and not v):
            changes[k] = v
    return changes


def layout_edit_panel(edit, store, buttons, path_var, menus=None):
    """Lay out an edit panel so it always fits: the boxes share the panel's width (they grow and shrink with the
    window instead of running off the edge), and the buttons sit on a row of their own.
    buttons = [(text, command)]; store gets {field: widget}."""
    for i, key in enumerate(EDIT_FIELDS):
        ttk.Label(edit, text=key.title()).grid(row=0, column=i, sticky="w", padx=4)
        w = make_edit_widget(edit, key)
        w.grid(row=1, column=i, padx=4, sticky="we")
        store[key] = w
        edit.columnconfigure(i, weight=EDIT_WEIGHTS[key], minsize=int((48 if key == "bpm" else 64) * UI_SCALE))
    row = ResponsiveBar(edit, padding=(4, 0), menus=menus)             # the buttons shrink, then fold into a menu, as the panel narrows
    row.frame.grid(row=2, column=0, columnspan=len(EDIT_FIELDS), sticky="we", pady=(8, 0))
    for i, (text, cmd) in enumerate(buttons):
        row.add_button(text, cmd, short=EDIT_SHORT.get(text), rank=None if i == 0 else len(buttons) - i)
    apply_cmd = buttons[0][1]
    for w in store.values():                                               # Enter in any box does what the first button does
        w.bind("<Return>", lambda e, c=apply_cmd: (c(), "break")[1])
        w.bind("<KP_Enter>", lambda e, c=apply_cmd: (c(), "break")[1])
    ttk.Label(edit, textvariable=path_var, style="Muted.TLabel").grid(
        row=3, column=0, columnspan=len(EDIT_FIELDS), sticky="w", pady=(4, 0))


def fix_width(tree, col, width, stretch=False, scaled=False):
    """Set a column's starting width. Columns keep only a small minimum, so you can drag them narrower,
    and never stretch by themselves, so a wide table scrolls sideways instead of squeezing its columns.
    (stretch is accepted for compatibility but ignored.) Widths are multiplied by UI_SCALE unless scaled=True."""
    if col == "favorite":                                    # the ★ column: always the same width, ★ in the middle
        px = int(38 * UI_SCALE)
        tree.column(col, width=px, minwidth=px, stretch=False, anchor="center")
        tree.heading(col, anchor="center")
        return
    px = int(width if scaled else width * UI_SCALE)
    mine = (getattr(tree, "width_memory", None) or {}).get("w") or {}
    if mine.get(col):
        px = int(mine[col])                                  # a width you set yourself beats any default
    tree.column(col, width=px, minwidth=int(40 * UI_SCALE), stretch=False, anchor="w")
    tree.heading(col, anchor="w")                      # heading text lines up with the cells below it


def autosize(tree, columns, rows, caps=None, base=None):
    """Widen each column to fit its longest text (up to a cap) so full names can be read without
    dragging column edges. rows = tuples of cell text in column order; base = minimum widths.
    Does nothing once you have set a column's width by hand (tree.forget_widths() makes it fit again)."""
    if (getattr(tree, "width_memory", None) or {}).get("w"):
        return
    f = tkfont.nametofont("TkDefaultFont")
    caps, base = caps or {}, base or {}
    for i, col in enumerate(columns):
        head = str(tree.heading(col, "text") or "")
        longest = sorted((str(r[i]) if r[i] is not None else "" for r in rows), key=len, reverse=True)[:30]
        wanted = max([f.measure(head) + 40] + [f.measure(t) + 24 for t in longest])        # real pixels
        lo, hi = base.get(col, 50) * UI_SCALE, caps.get(col, 450) * UI_SCALE
        fix_width(tree, col, max(lo, min(wanted, hi)), scaled=True)


class SeekBar(tk.Canvas):
    """Playback bar: click anywhere to jump there, or drag. Calls on_seek(fraction) on release."""
    PAD = 8

    def __init__(self, parent, on_seek, on_drag=None, width=300, bg_key="bg"):
        super().__init__(parent, width=int(width * UI_SCALE), height=int(24 * UI_SCALE), highlightthickness=0,
                         bg=P[bg_key], cursor="hand2")
        self.bg_key = bg_key
        self.on_seek, self.on_drag = on_seek, on_drag
        self.frac, self.dragging = 0.0, False
        self.peaks = None                                      # loudness peaks (0..1) to draw as a waveform behind the playhead
        self.bind("<Configure>", lambda e: self.redraw())
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._move)
        self.bind("<ButtonRelease-1>", self._release)

    def restyle(self):
        """Pick up the current palette (after switching light/dark)."""
        self.configure(bg=P[self.bg_key])
        self.redraw()

    def _at(self, x):
        w = max(self.winfo_width() - 2 * self.PAD, 1)
        return min(max((x - self.PAD) / w, 0.0), 1.0)

    def set_fraction(self, frac):
        if not self.dragging:
            self.frac = min(max(frac, 0.0), 1.0)
            self.redraw()

    def _press(self, e):
        self.dragging = True
        self._move(e)

    def _move(self, e):
        if self.dragging:
            self.frac = self._at(e.x)
            self.redraw()
            if self.on_drag:
                self.on_drag(self.frac)

    def _release(self, e):
        if not self.dragging:
            return
        self.frac = self._at(e.x)
        self.dragging = False
        self.redraw()
        self.on_seek(self.frac)

    def redraw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        x0, x1, y = self.PAD, w - self.PAD, h // 2
        if x1 <= x0:
            return
        t, r = max(2, int(3 * UI_SCALE)), max(6, int(7 * UI_SCALE))
        x = x0 + (x1 - x0) * self.frac
        if self.peaks:                                         # a waveform: played part in the accent colour
            step = max(3, int(3 * UI_SCALE))
            bins = max((x1 - x0) // step, 1)
            n, half = len(self.peaks), max(h // 2 - 3, 2)
            for k in range(bins):
                seg = self.peaks[k * n // bins:max((k + 1) * n // bins, k * n // bins + 1)]
                top = max(seg) if seg else 0
                bx = x0 + k * step
                ph = max(1, int(top * half))
                self.create_line(bx, y - ph, bx, y + ph, width=max(2, step - 1),
                                 fill=P["accent2"] if bx <= x else P["trough"])
            self.create_line(x, 2, x, h - 2, fill=P["text"], width=2)
            return
        self.create_rectangle(x0, y - t, x1, y + t, fill=P["trough"], outline="")
        self.create_rectangle(x0, y - t, x, y + t, fill=P["accent2"], outline="")
        self.create_oval(x - r, y - r, x + r, y + r, fill=P["text"], outline=P[self.bg_key], width=2)


class InsidePlayer:
    """Plays audio inside the app: PyAV decodes the file and sounddevice sends it to the speakers, on a thread of its own.
    Pause and seek start the decoder again at the new spot (quick: there is no other program to start)."""
    BLOCK = 2048                       # frames handed to the sound card at a time: small, so stopping is immediate
    _ok = None

    def __init__(self):
        self.path = None
        self.duration = 0.0
        self.offset = 0.0              # where (seconds) the current run started
        self.paused = False
        self.paused_at = 0.0
        self.error = None              # why the last run stopped, when it failed
        self.thread = self.halt = None
        self.frames, self.rate, self.latency, self.finished = 0, 44100, 0.0, False

    @classmethod
    def available(cls):
        if cls._ok is None:
            try:
                import av  # noqa: F401
                import numpy  # noqa: F401
                import sounddevice as sd
                sd.query_devices(kind="output")
                cls._ok = True
            except Exception:
                cls._ok = False
        return cls._ok

    def _run(self, path, start, halt):
        import numpy as np
        import sounddevice as sd
        out = None
        try:
            rate = int(sd.query_devices(kind="output")["default_samplerate"] or 44100)
            out = sd.OutputStream(samplerate=rate, channels=2, dtype="float32")
            out.start()
            self.rate, self.latency = rate, float(out.latency or 0.0)
            for a in crate.iter_pcm(path, rate, channels=2, start=start, stop=halt.is_set):
                for i in range(0, len(a), self.BLOCK):
                    if halt.is_set():
                        return
                    chunk = np.ascontiguousarray(a[i:i + self.BLOCK])
                    out.write(chunk)
                    self.frames += len(chunk)
            if not halt.is_set():
                out.stop()                                     # lets the last bit of sound play out
                self.finished = True
        except Exception as e:
            if not halt.is_set():
                self.error = f"{type(e).__name__}: {e}"
        finally:
            if out is not None:
                try:
                    if halt.is_set():
                        out.abort()
                    out.close()
                except Exception:
                    pass

    def _halt(self):
        if self.halt is not None:
            self.halt.set()
        if self.thread is not None:
            self.thread.join(timeout=1.0)
        self.thread = self.halt = None

    def _spawn(self, start):
        self._halt()
        self.offset, self.frames, self.finished, self.error, self.paused = start, 0, False, None, False
        self.halt = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(self.path, start, self.halt), daemon=True)
        self.thread.start()

    def play(self, path, duration, start=0.0):
        self.path, self.duration = path, float(duration or 0)
        self._spawn(start)

    def is_playing(self):
        return self.thread is not None and self.thread.is_alive() and not self.paused

    def ended(self):
        return self.finished and not self.paused

    def position(self):
        if self.paused:
            return self.paused_at
        if self.thread is None:
            return 0.0
        pos = self.offset + max(0.0, self.frames / self.rate - self.latency)
        return min(pos, self.duration) if self.duration else pos

    def pause(self):
        if self.is_playing():
            self.paused_at = self.position()
            self._halt()
            self.paused = True

    def resume(self):
        if self.paused:
            self._spawn(self.paused_at)

    def seek(self, pos):
        if not self.path:
            return
        if self.paused:
            self.paused_at = pos
        else:
            self._spawn(pos)

    def stop(self):
        self._halt()
        self.paused = False
        self.path = None


class FfplayPlayer:
    """The fallback when PyAV or sounddevice is missing: plays audio through the ffplay program (installed with ffmpeg).
    Pause and seek restart ffplay at an offset."""
    error = None

    def __init__(self):
        self.proc = None
        self.path = None
        self.duration = 0.0
        self.offset = 0.0      # position (seconds) where the current ffplay run started
        self.t0 = 0.0
        self.paused = False
        self.paused_at = 0.0

    @staticmethod
    def available():
        return crate.find_tool("ffplay") is not None

    def _kill(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            try:
                self.proc.wait(timeout=2)
            except Exception:
                pass
        self.proc = None

    def _spawn(self, start):
        self._kill()
        self.proc = subprocess.Popen(
            [crate.find_tool("ffplay") or "ffplay", "-nodisp", "-vn", "-autoexit", "-loglevel", "quiet",
             "-ss", f"{start:.2f}", self.path],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.offset, self.t0, self.paused = start, time.monotonic(), False

    def play(self, path, duration, start=0.0):
        self.path, self.duration = path, float(duration or 0)
        self._spawn(start)

    def is_playing(self):
        return self.proc is not None and self.proc.poll() is None

    def ended(self):
        return self.proc is not None and self.proc.poll() is not None and not self.paused

    def position(self):
        if self.paused:
            return self.paused_at
        if self.proc is None:
            return 0.0
        pos = self.offset + time.monotonic() - self.t0
        return min(pos, self.duration) if self.duration else pos

    def pause(self):
        if self.is_playing():
            self.paused_at = self.position()
            self._kill()
            self.paused = True

    def resume(self):
        if self.paused:
            self._spawn(self.paused_at)

    def seek(self, pos):
        if not self.path:
            return
        if self.paused:
            self.paused_at = pos
        else:
            self._spawn(pos)

    def stop(self):
        self._kill()
        self.paused = False
        self.path = None


AUDIO_MISSING = ("This needs the audio parts that come built into the downloaded app. Running from Python? Install them with:\n\n"
                 "    pip install av sounddevice numpy\n\n"
                 "then restart the app. about (bottom right) shows what was found.")


def sound_output():
    """The speakers the app plays through, for the About window."""
    if not InsidePlayer.available():
        return f"ffplay {crate.find_tool('ffplay')}" if FfplayPlayer.available() else "not available"
    try:
        import sounddevice as sd
        return sd.query_devices(kind="output")["name"]
    except Exception as e:
        return f"not available ({e})"


def Player():
    """The player to use: the one inside the app, or ffplay when that cannot run here."""
    return InsidePlayer() if InsidePlayer.available() else FfplayPlayer()


Player.available = lambda: InsidePlayer.available() or FfplayPlayer.available()


class ReviewWindow:
    """Review mode: one track at a time. Listen, see what you are judging (quality, loudness, frequency range), edit the
    tags, and file the track, all in one window and mostly from the keyboard. The queue and the file work are in
    crate.ReviewSession; this class is only the screen."""
    FIELDS = (("artist", "Artist"), ("title", "Title"), ("genre", "Genre"), ("grouping", "Grouping"), ("comment", "Comment"),
              ("content", "Content"))
    STARTS = (("Start at 25%", 0.25), ("Start at the beginning", 0.0), ("Start at 50%", 0.5), ("Start at 75%", 0.75))

    def __init__(self, app, paths):
        self.app, self.con = app, app.con
        self.S = crate.ReviewSession(self.con, paths)
        self.S.manual_hook = lambda row, tags, content: app.note_manual_edit([row], tags, content)     # fixes made here feed the creatures
        self.counts = {"kept": 0, "rejected": 0, "skipped": 0}
        self.dirty, self.token, self.closed = False, 0, False
        self.dest_touched = False
        self.suggested_for = ""
        self.initial = {}
        meds = [r["lufs"] for r in app.rows if r["lufs"] is not None]
        self.median_lufs = statistics.median(meds) if meds else None
        self.genre_pool = crate.genre_choices(self.con)
        self.job = None
        self.build()
        self.load()
        if not self.closed:
            self.fit_to_contents()

    def fit_to_contents(self):
        """Open tall enough to show every control (the buttons at the bottom included), as far as the screen allows."""
        try:
            self.win.update_idletasks()
            need = int(self.win.winfo_reqheight() / UI_SCALE) + 40
            fit_window(self.win, 980, need, min_width=760, min_height=need)
        except Exception:
            pass
        for ms in (50, 250, 800):                                 # text wraps and buttons appear after the first draw: check again
            self.win.after(ms, self.grow)

    def grow(self):
        """Make the window taller if what it holds no longer fits (never shorter, never off the bottom of the screen)."""
        if self.closed:
            return
        try:
            self.win.update_idletasks()
            req, cur = self.win.winfo_reqheight(), self.win.winfo_height()
            limit = self.win.winfo_screenheight() - int(90 * UI_SCALE)
            if req + 12 > cur:
                self.win.geometry(f"{self.win.winfo_width()}x{min(req + 12, limit)}")
            self.win.minsize(min(int(760 * UI_SCALE), self.win.winfo_width()), min(req, limit))
        except Exception:
            pass

    # ------------------------------------------------------------ layout
    def build(self):
        app = self.app
        win = self.win = app.new_toplevel()
        win.title("Review")
        win.transient(app)                                          # stays in front of the main window
        fit_window(win, 980, 800, min_width=760, min_height=640)
        win.protocol("WM_DELETE_WINDOW", self.close)
        body = ttk.Frame(win, padding=int(14 * UI_SCALE))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)

        head = ttk.Frame(body)
        head.grid(row=0, column=0, sticky="we")
        head.columnconfigure(1, weight=1)
        self.pos_var = tk.StringVar()
        ttk.Label(head, textvariable=self.pos_var, font=ui_font(int(12 * UI_SCALE), "bold")).grid(row=0, column=0, sticky="w")
        self.progress = ttk.Progressbar(head, mode="determinate", maximum=max(len(self.S), 1))
        self.progress.grid(row=0, column=1, sticky="we", padx=14)
        self.tally_var = tk.StringVar()
        ttk.Label(head, textvariable=self.tally_var, style="Muted.TLabel").grid(row=0, column=2, sticky="e")
        self.name_var, self.where_var = tk.StringVar(), tk.StringVar()
        ttk.Label(body, textvariable=self.name_var, font=ui_font(int(14 * UI_SCALE), "bold")).grid(row=1, column=0, sticky="w", pady=(10, 0))
        ttk.Label(body, textvariable=self.where_var, style="Muted.TLabel").grid(row=2, column=0, sticky="w")

        judge = ttk.LabelFrame(body, text="What you are judging", padding=10)
        judge.grid(row=3, column=0, sticky="we", pady=(10, 0))
        judge.columnconfigure(1, weight=1)
        self.fmt_var, self.loud_var, self.freq_var, self.note_var = (tk.StringVar() for _ in range(4))
        for i, (label, var) in enumerate((("Format", self.fmt_var), ("Loudness", self.loud_var), ("Frequency range", self.freq_var), ("Notes", self.note_var))):
            ttk.Label(judge, text=label, style="Muted.TLabel").grid(row=i, column=0, sticky="w", padx=(0, 14))
            ttk.Label(judge, textvariable=var).grid(row=i, column=1, sticky="w")
        self.note_label = judge.grid_slaves(row=3, column=1)[0]

        play = ttk.LabelFrame(body, text="Listen", padding=10)
        play.grid(row=4, column=0, sticky="we", pady=(10, 0))
        play.columnconfigure(0, weight=1)
        bar = app.audition_bar(play, lambda: self.S.row())
        bar.grid(row=0, column=0, sticky="we")
        self.strip = app.strips[-1]
        self.strip["bar"].configure(height=int(70 * UI_SCALE))
        jump = ttk.Frame(play)
        jump.grid(row=1, column=0, sticky="we", pady=(6, 0))
        for text, frac in (("25%", 0.25), ("50%", 0.5), ("75%", 0.75)):
            b = ttk.Button(jump, text=text, width=5, style="Compact.TButton", command=lambda f=frac: self.jump(f))
            b.pack(side="left", padx=(0, 4))
        self.auto_var = tk.BooleanVar(value=bool(crate.load_settings().get("review_autoplay", True)))
        ttk.Checkbutton(jump, text="Play each track automatically", variable=self.auto_var,
                        command=lambda: crate.save_setting("review_autoplay", bool(self.auto_var.get()))).pack(side="left", padx=(14, 6))
        saved = crate.load_settings().get("review_start", 0.25)
        self.start_var = tk.StringVar(value=next((n for n, f in self.STARTS if f == saved), self.STARTS[0][0]))
        box = ttk.Combobox(jump, textvariable=self.start_var, values=[n for n, _ in self.STARTS], state="readonly", width=22)
        box.pack(side="left")
        box.bind("<<ComboboxSelected>>", lambda e: crate.save_setting("review_start", dict(self.STARTS)[self.start_var.get()]))

        tags = ttk.LabelFrame(body, text="Tags", padding=10)
        tags.grid(row=5, column=0, sticky="we", pady=(10, 0))
        tags.columnconfigure(1, weight=1)
        tags.columnconfigure(3, weight=1)
        self.vars, self.entries = {}, {}
        for i, (key, label) in enumerate(self.FIELDS):
            r, c = divmod(i, 2)
            ttk.Label(tags, text=label).grid(row=r, column=c * 2, sticky="w", padx=(0 if c == 0 else 14, 8), pady=3)
            v = self.vars[key] = tk.StringVar()
            if key == "genre":
                w = ttk.Combobox(tags, textvariable=v, values=self.genre_pool[:60])
                w.bind("<KeyRelease>", self.filter_genres, add="+")
                w.bind("<<ComboboxSelected>>", lambda e: self.after_genre(), add="+")
                w.bind("<FocusOut>", lambda e: self.after_genre(), add="+")
            elif key == "content":
                w = ttk.Combobox(tags, textvariable=v, values=CONTENT_CHOICES, state="readonly")
            else:
                w = ttk.Entry(tags, textvariable=v)
            w.grid(row=r, column=c * 2 + 1, sticky="we", pady=3)
            w.bind("<Return>", lambda e: (self.to_folder(), "break")[1])
            self.entries[key] = w
        chips = ttk.Frame(tags)
        chips.grid(row=4, column=0, columnspan=4, sticky="we", pady=(6, 0))
        self.chips = chips

        filing = ttk.LabelFrame(body, text="File it", padding=10)
        filing.grid(row=6, column=0, sticky="we", pady=(10, 0))
        filing.columnconfigure(1, weight=1)
        ttk.Label(filing, text="Move to").grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.dest_var = tk.StringVar()
        self.dest_box = ttk.Combobox(filing, textvariable=self.dest_var)
        self.dest_box.grid(row=0, column=1, sticky="we")
        self.dest_box.bind("<Key>", lambda e: setattr(self, "dest_touched", True) if e.keysym not in ("Return", "Tab") else None, add="+")
        self.dest_box.bind("<<ComboboxSelected>>", lambda e: setattr(self, "dest_touched", True), add="+")
        self.dest_box.bind("<Return>", lambda e: (self.keep(), "break")[1])
        ttk.Button(filing, text="Browse…", command=self.browse).grid(row=0, column=2, padx=(8, 0))
        self.why_var = tk.StringVar()
        ttk.Label(filing, textvariable=self.why_var, style="Muted.TLabel").grid(row=1, column=1, sticky="w", pady=(3, 0))
        self.remember_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(filing, text="Remember this folder for this genre", variable=self.remember_var).grid(row=2, column=1, sticky="w", pady=(3, 0))
        self.nomove_var = tk.BooleanVar(value=bool(crate.load_settings().get("review_no_move", False)))
        ttk.Checkbutton(filing, text="Don't move files (only change tags)", variable=self.nomove_var,
                        command=self.set_nomove).grid(row=3, column=1, sticky="w", pady=(3, 0))

        act = ttk.Frame(body)
        act.grid(row=7, column=0, sticky="we", pady=(14, 0))
        act.columnconfigure(3, weight=1)
        self.btn_back = ttk.Button(act, text="← Back", command=self.back)
        self.btn_skip = ttk.Button(act, text="Skip →", command=self.skip)
        self.btn_undo = ttk.Button(act, text="Undo last", command=self.undo)
        self.btn_reject = ttk.Button(act, text="Reject", command=self.reject)
        self.btn_keep = ttk.Button(act, text="Keep & file   ⏎", style="Accent.TButton", command=self.keep)
        self.btn_back.grid(row=0, column=0, padx=(0, 6))
        self.btn_skip.grid(row=0, column=1, padx=(0, 6))
        self.btn_undo.grid(row=0, column=2, padx=(0, 6))
        self.btn_reject.grid(row=0, column=4, padx=(0, 10))
        self.btn_keep.grid(row=0, column=5)
        for w, tip in ((self.btn_keep, "Write the tags you changed, move the file to the folder above, and go to the next track. Enter does the same from any box."),
                       (self.btn_skip, "Leave this track as it is and go to the next one."),
                       (self.btn_back, "Go back to the previous track."),
                       (self.btn_undo, "Reverse the last Keep or Reject: the tags and the file's folder go back."),
                       (self.btn_reject, "Take the track out of your library: it is moved to the Rejected folder (or the Recycle Bin). You can undo a move.")):
            tip_bind(w, tip)
        self.hint_var = tk.StringVar(value="Keys:  Enter in a tag box: on to the folder (or keep, if files are not being moved)   •   Enter in the folder box (or Ctrl/⌘ + Enter): keep & file   •   Ctrl/⌘ + →  skip   •   Ctrl/⌘ + ←  back   •   Ctrl/⌘ + ⌫  reject   •   Ctrl/⌘ + P  play / pause   •   Ctrl/⌘ + 1 2 3  jump to 25 50 75%")
        hint = ttk.Label(body, textvariable=self.hint_var, style="Muted.TLabel", wraplength=int(900 * UI_SCALE), justify="left")
        hint.grid(row=8, column=0, sticky="w", pady=(10, 0))
        wrap_to_window(win, hint, margin=60)

        rej = ttk.Frame(body)
        rej.grid(row=9, column=0, sticky="we", pady=(8, 0))
        self.rej_var = tk.StringVar()
        ttk.Label(rej, textvariable=self.rej_var, style="Muted.TLabel").pack(side="left")
        ttk.Button(rej, text="Open", style="Compact.TButton", command=self.open_reject_dir).pack(side="left", padx=(8, 0))
        ttk.Button(rej, text="Change…", style="Compact.TButton", command=self.pick_reject_dir).pack(side="left", padx=8)
        self.trash_var = tk.BooleanVar(value=bool(crate.load_settings().get("review_reject_trash", False)))
        ttk.Checkbutton(rej, text="Send rejects to the Recycle Bin instead", variable=self.trash_var, command=self.set_trash).pack(side="left", padx=8)
        self.show_reject_dir()

        mods = ["Control"] + (["Command"] if sys.platform == "darwin" else [])
        for mod in mods:
            for key, fn in (("Return", self.keep), ("Right", self.skip), ("Left", self.back), ("BackSpace", self.reject),
                            ("Delete", self.reject), ("p", self.toggle), ("1", lambda: self.jump(0.25)),
                            ("2", lambda: self.jump(0.5)), ("3", lambda: self.jump(0.75))):
                try:
                    win.bind(f"<{mod}-{key}>", lambda e, f=fn: (f(), "break")[1])
                except tk.TclError:
                    pass
        win.focus_force()

    # ------------------------------------------------------------ helpers
    def set_nomove(self):
        crate.save_setting("review_no_move", bool(self.nomove_var.get()))
        self.dest_touched = False
        self.suggest_dest()

    def open_reject_dir(self):
        d = crate.default_reject_dir()
        try:
            Path(d).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        open_path(d)

    def show_reject_dir(self):
        self.rej_var.set("Rejects go to: " + crate.default_reject_dir())

    def pick_reject_dir(self):
        d = filedialog.askdirectory(parent=self.win, title="Where should rejected tracks go?")
        if d:
            crate.save_setting("review_reject_dir", d)
            self.show_reject_dir()

    def set_trash(self):
        crate.save_setting("review_reject_trash", bool(self.trash_var.get()))

    def filter_genres(self, e):
        if e.keysym in ("Return", "Up", "Down", "Tab", "Escape", "Left", "Right", "Shift_L", "Shift_R"):
            return
        text = self.vars["genre"].get().strip().lower()
        pool = [g for g in self.genre_pool if text in g.lower()] if text else self.genre_pool
        self.entries["genre"].configure(values=pool[:60])

    def browse(self):
        d = filedialog.askdirectory(parent=self.win, title="Move this track to…")
        if d:
            self.dest_touched = True
            self.dest_var.set(d)

    def jump(self, frac):
        r = self.S.row()
        if r is not None:
            self.app.play_row(r, (r["duration"] or 0) * frac)

    def toggle(self):
        r = self.S.row()
        if r is None:
            return
        p = self.app.player
        if p.path == r["path"] and (p.is_playing() or p.paused):
            self.app.toggle_play()
        else:
            self.app.play_row(r)

    def status(self, text):
        self.app.status.set(text)

    def current_genre(self):
        return self.vars["genre"].get().strip()

    def to_folder(self):
        """Enter in a tag box: settle the folder suggestion for the genre as typed, then move on to the folder box (or,
        when files are not being moved, keep the track straight away)."""
        if self.nomove_var.get():
            self.keep()
            return
        self.after_genre()
        self.dest_box.focus_set()
        self.dest_box.selection_range(0, "end")

    def after_genre(self):
        if not self.closed and not self.dest_touched:
            self.suggest_dest()

    def suggest_dest(self):
        genre = self.suggested_for = self.current_genre()
        if self.nomove_var.get():
            self.dest_box.configure(state="disabled")
            self.dest_var.set("")
            self.why_var.set("Files stay where they are (turn off “Don't move files” to file them).")
            return
        self.dest_box.configure(state="normal")
        row = self.S.row()
        here = str(crate._pure(row["path"]).parent) if row is not None else None
        folder, why = crate.suggest_folder(self.con, genre, skip=[crate.default_reject_dir()])
        options = []
        if folder:
            options.append(folder)
        options += [d for d in crate.recent_dirs() if d not in options]
        self.dest_box.configure(values=options)
        if folder and folder != here:
            self.dest_var.set(folder)
            self.why_var.set(f"Suggested: {why}.")
        elif folder and folder == here:
            self.dest_var.set("")
            self.why_var.set("It is already in the folder this genre usually goes to.")
        else:
            self.dest_var.set("")
            self.why_var.set("No folder suggested yet, so the file stays where it is unless you choose one. The app learns: pick a folder once and it suggests it next time for the same genre.")

    def fill_chips(self, row):
        for w in self.chips.winfo_children():
            w.destroy()
        mine = crate.artist_genres(self.con, row["artist"] or "")
        usual = [g for g in crate.usual_genres(self.con, 8) if g not in mine]

        def make(label, genres):
            if not genres:
                return
            ttk.Label(self.chips, text=label, style="Muted.TLabel").pack(side="left", padx=(0, 6))
            for g in genres:
                ttk.Button(self.chips, text=g, style="Compact.TButton", command=lambda g=g: self.set_genre(g)).pack(side="left", padx=(0, 4))

        make("This artist:", mine)
        if mine and usual:
            ttk.Label(self.chips, text="   ").pack(side="left")
        make("Your usual:", usual[:6])

    def set_genre(self, g):
        self.vars["genre"].set(g)
        self.after_genre()

    def bg(self, fn, done):
        """Run fn in a thread; done(result) runs on the screen's thread, only if you are still on the same track."""
        token, out = self.token, []
        threading.Thread(target=lambda: out.append(fn()), daemon=True).start()

        def poll():
            if self.closed:
                return
            if out:
                if token == self.token:
                    done(out[0])
            else:
                self.win.after(150, poll)

        self.win.after(150, poll)

    # ------------------------------------------------------------ showing a track
    def show_stats(self, r):
        ext = (r["ext"] or "").lstrip(".").upper()
        bits = [ext, f"{r['bitrate']} kbps" if r["bitrate"] else "", f"{r['sample_rate'] / 1000:g} kHz" if r["sample_rate"] else "", fmt_len(r)]
        self.fmt_var.set("   ·   ".join(b for b in bits if b))
        if r["lufs"] is not None:
            txt = f"{r['lufs']:.1f} LUFS"
            if r["true_peak"] is not None:
                txt += f", peak {r['true_peak']:.1f} dB"
            if self.median_lufs is not None:
                d = r["lufs"] - self.median_lufs
                txt += f"   ({abs(d):.1f} {'louder' if d > 0 else 'quieter'} than your usual {self.median_lufs:.1f})" if abs(d) >= 0.5 else "   (about your usual level)"
            self.loud_var.set(txt)
        else:
            self.loud_var.set("measuring…")
        self.freq_var.set(freq_text(r) or ("measuring…" if crate.numpy_available() else "needs numpy (pip3 install numpy)"))
        notes = []
        lossless = (r["ext"] or "").lower().lstrip(".") in crate.LOSSLESS_EXTS
        if (r["ext"] or "").lower().lstrip(".") == "mp3" and r["bitrate"] and r["bitrate"] < 256:
            notes.append(f"low bitrate ({r['bitrate']} kbps)")
        if r["freq_high"] is not None and lossless and r["freq_high"] <= crate.LOSSY_LOOK and freq_text(r) and "+" not in freq_text(r):
            notes.append("lossless file that stops at " + f"{r['freq_high'] / 1000:g} kHz: probably converted from a lossy file")
        elif r["freq_high"] is not None and not lossless and r["freq_high"] <= 16500:
            notes.append(f"highs stop at {r['freq_high'] / 1000:g} kHz: sounds dull / heavily compressed")
        if r["lufs"] is not None and self.median_lufs is not None and abs(r["lufs"] - self.median_lufs) >= 4:
            notes.append("much " + ("louder" if r["lufs"] > self.median_lufs else "quieter") + " than your other tracks")
        if r["true_peak"] is not None and r["true_peak"] > -0.1:
            notes.append("peaks at or above 0 dB (may clip)")
        pending = r["lufs"] is None or (r["freq_high"] is None and crate.numpy_available())
        self.note_var.set("; ".join(notes).capitalize() if notes else ("checking…" if pending else "Nothing worrying found."))

    def load(self):
        if self.closed:
            return
        self.token += 1
        S = self.S
        total = len(S)
        self.progress["value"] = min(S.i, total)
        self.tally_var.set(f"Kept {self.counts['kept']}  ·  Rejected {self.counts['rejected']}  ·  Skipped {self.counts['skipped']}")
        self.btn_undo.state(["!disabled"] if S.history else ["disabled"])
        self.btn_back.state(["!disabled"] if S.i > 0 else ["disabled"])
        if S.done:
            self.finish()
            return
        r = S.row()
        if r is None or not Path(r["path"]).exists():                 # gone from the library or from the disk: nothing to review
            S.skip()
            self.load()
            return
        self.pos_var.set(f"Track {S.i + 1} of {total}")
        self.name_var.set(f"{r['artist'] or '?'}  –  {r['title'] or Path(r['path']).stem}")
        self.where_var.set(r["path"])
        self.initial = {}
        for key, _ in self.FIELDS:
            v = r[key] if key in r.keys() and r[key] is not None else ""
            if key == "content" and v not in CONTENT_CHOICES:
                v = ""
            self.vars[key].set(str(v))
            self.initial[key] = str(v).strip()
        self.dest_touched = False
        self.fill_chips(r)
        self.suggest_dest()
        self.show_stats(r)
        self.strip["bar"].peaks = None
        self.strip["bar"].redraw()
        path = r["path"]
        self.bg(lambda: crate.waveform_peaks(path), self.got_peaks)
        if r["lufs"] is None:
            self.bg(lambda: crate.measure(path), self.got_loudness)
        if r["freq_high"] is None and crate.numpy_available():
            self.bg(lambda: crate.analyze_spectrum(path, r["duration"], r["sample_rate"]), self.got_spectrum)
        if self.auto_var.get() and Player.available():
            self.app.play_row(r, (r["duration"] or 0) * dict(self.STARTS)[self.start_var.get()])
        self.entries["genre"].focus_set()
        self.win.after(60, self.grow)                             # the genre buttons and notes change how tall the window must be

    def got_peaks(self, peaks):
        self.strip["bar"].peaks = peaks
        self.strip["bar"].redraw()

    def got_loudness(self, res):
        p, lufs, tp = res
        if lufs is not None:
            self.con.execute("UPDATE tracks SET lufs=?, true_peak=? WHERE path=?", (lufs, tp, p))
            self.con.commit()
            self.dirty = True
        self.refresh_stats()

    def got_spectrum(self, res):
        p, lo, hi, _ = res
        if hi is not None:
            self.con.execute("UPDATE tracks SET freq_low=?, freq_high=? WHERE path=?", (lo, hi, p))
            self.con.commit()
            self.dirty = True
        self.refresh_stats(failed=hi is None)

    def refresh_stats(self, failed=False):
        r = self.S.row()
        if r is None:
            return
        self.show_stats(r)
        if r["lufs"] is None and "measuring" in self.loud_var.get():
            self.loud_var.set("could not be measured")
        if failed and "measuring" in self.freq_var.get():
            self.freq_var.set("could not be analyzed")

    # ------------------------------------------------------------ actions
    def stop_if_here(self):
        r = self.S.row()
        if r is not None:
            self.app.stop_if_playing({r["path"]})

    def keep(self):
        r = self.S.row()
        if r is None:
            return
        changes = edit_changes(self.vars, self.initial)
        content = changes.pop("content", None)                 # kept in the library, not in the file's tags
        if not self.dest_touched and self.current_genre() != self.suggested_for:
            before = self.dest_var.get()
            self.suggest_dest()                                  # the genre was changed since the folder was suggested
            if self.dest_var.get() != before:
                self.status("The suggested folder changed with the genre. Check it, then press Keep & file again.")
                return
        dest = "" if self.nomove_var.get() else self.dest_var.get().strip()
        if dest and not Path(dest).is_dir():
            if not messagebox.askyesno("Review", f"That folder does not exist yet:\n\n{dest}\n\nCreate it?", parent=self.win):
                return
            try:
                Path(dest).mkdir(parents=True)
            except OSError as e:
                messagebox.showerror("Review", f"Could not create the folder: {e}", parent=self.win)
                return
        old = r["path"]
        genre = self.current_genre()
        self.stop_if_here()
        try:
            new = self.S.keep(changes, dest or None, content)
        except Exception as e:
            messagebox.showerror("Review", f"This track could not be filed, so it was left as it was:\n\n{type(e).__name__}: {e}", parent=self.win)
            return
        if new != old:
            self.app.path_moves[old] = new
        if dest:
            crate.add_recent_dir(dest)
            if self.remember_var.get() and genre:
                crate.remember_genre_folder(genre, dest)
        self.counts["kept"] += 1
        self.dirty = True
        self.load()

    def skip(self):
        if self.S.done:
            return
        self.counts["skipped"] += 1
        self.S.skip()
        self.load()

    def back(self):
        if self.S.i > 0:
            self.S.back()
            self.load()

    def reject(self):
        r = self.S.row()
        if r is None:
            return
        trash = bool(self.trash_var.get())
        if trash and not messagebox.askyesno("Review", f"Send this track to the Recycle Bin?\n\n{Path(r['path']).name}\n\nThis cannot be undone from here.",
                                             icon="warning", parent=self.win):
            return
        self.stop_if_here()
        try:
            self.S.reject(trash, crate.default_reject_dir())
        except Exception as e:
            messagebox.showerror("Review", f"Could not reject this track:\n\n{type(e).__name__}: {e}", parent=self.win)
            return
        self.counts["rejected"] += 1
        self.dirty = True
        self.status("Rejected: " + (Path(r["path"]).name + (" (Recycle Bin)" if trash else f" → {crate.default_reject_dir()}")))
        self.load()

    def undo(self):
        if not self.S.history:
            return
        kind = self.S.history[-1]["kind"]
        self.stop_if_here()
        try:
            msg = self.S.undo()
        except Exception as e:
            messagebox.showerror("Review", f"Could not undo:\n\n{type(e).__name__}: {e}", parent=self.win)
            return
        if msg is None:
            messagebox.showinfo("Review", "A track sent to the Recycle Bin cannot be brought back from here. Look for it in the Recycle Bin.", parent=self.win)
            return
        key = "rejected" if kind == "reject" else "kept"
        self.counts[key] = max(0, self.counts[key] - 1)
        self.dirty = True
        self.load()
        self.status(msg)

    def finish(self):
        c = self.counts
        msg = f"Review finished: kept {c['kept']}, rejected {c['rejected']}, skipped {c['skipped']}."
        self.pos_var.set("All done")
        self.close(msg)

    def close(self, note=None):
        if self.closed:
            return
        self.closed = True
        try:
            self.app.player.stop()
            self.app.play_btn.config(text="Play")
        except Exception:
            pass
        try:
            self.win.destroy()
        except tk.TclError:
            pass
        self.app.review_win = None
        if self.dirty:
            self.app.reload()
        c = self.counts
        self.app.flash_status(note or f"Review closed: kept {c['kept']}, rejected {c['rejected']}, skipped {c['skipped']}.")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        init_scale(self)
        self.title(crate.APP_NAME)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{min(int(1360 * UI_SCALE), sw - 80)}x{min(int(800 * UI_SCALE), sh - 120)}")
        self.minsize(int(760 * UI_SCALE), int(520 * UI_SCALE))
        self.set_icon()
        mode = crate.load_settings().get("theme")
        wanted_font = crate.load_settings().get("ui_font", "Silkscreen")        # Silkscreen and Sapphire are the defaults
        self.wanted_font = wanted_font
        if wanted_font == "Silkscreen":
            set_font_choice(self, "Silkscreen")
        apply_theme(self, mode if mode in PALETTES else "sapphire")
        self.con = crate.db()          # only ever used from the main thread
        self.rows, self.view = [], []
        self.sort_col, self.sort_rev = "artist", False
        self.q = queue.Queue()
        self.dupe_status = {}
        self.player = Player()
        self.dragging = False
        self.cancel_evt = threading.Event()
        self.bg_busy, self.sync_running, self.sync_last, self.sync_warned = False, False, 0.0, False
        self.auto_sync_var = tk.BooleanVar(value=bool(crate.load_settings().get("auto_sync", True)))
        self.loud_tags_var = tk.BooleanVar(value=bool(crate.load_settings().get("loudness_to_tags", False)))
        self.verify_primed_var = tk.BooleanVar(value=bool(crate.load_settings().get("verify_primed", True)))
        self.verify_lyrics_var = tk.BooleanVar(value=bool(crate.load_settings().get("verify_use_lyrics", True)))
        self.strips = []                    # playback bars living inside preview windows
        self.review_win = None
        self.menus = []               # right-click menus (recoloured when the theme changes)
        self.dupe_kinds = []          # the description of each group in the duplicates table
        self.initial_fields = {}      # what the edit boxes showed when the selection last changed
        self.fill_choice = "names"    # the method last picked in the Fill tags dialog
        self.path_moves = {}          # old path -> new path for files renamed or moved since the last reload
        self.dinitial = {}            # what the Duplicates edit boxes showed when the selection last changed
        self.pl_current, self.pl_items = None, {}     # the open playlist ('need' or 'p<id>') and its rows
        self.dupe_notes, self.library_index = {}, None   # audio-check notes; the searchable library (built when needed)
        self.roots, self.folder_filter, self.folder_counts = [], None, {}   # scanned folders; the folder being viewed
        self.setting_folder, self.menu_folder = False, None
        self.sub_cache, self.probe_queue, self.fdrag = {}, [], None   # which folders have folders in them; dragging a folder
        self.drop_line = None                                # the line showing where a dragged folder will be placed
        self.meta, self.fill_gen, self.pick_job, self.folder_rename = {}, 0, None, None   # per-track table cache, etc.
        self.io_pool = ThreadPoolExecutor(max_workers=2)    # reads folders from disk without freezing the window
        self.drag, self.drag_ghost, self.drop_target = None, None, None     # dragging tracks onto a folder
        self.build_ui()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.reload()
        self.after(60, lambda: dark_titlebar(self))
        self.after(250, self.tick)
        self.after(PET_TICK_MS, self.pet_tick)
        self.bind("<FocusIn>", self.on_focus_in)
        self.after(4000, self.sync_timer)
        self.after(3000, self.fill_new_tags)

    def set_icon(self):
        try:
            if sys.platform.startswith("win"):
                ico = crate.resource_path("app.ico")
                if ico.exists():
                    self.iconbitmap(str(ico))
                    return
            png = crate.resource_path("app.png")
            if png.exists():
                self._icon = tk.PhotoImage(file=str(png))
                self.iconphoto(True, self._icon)
        except Exception:
            pass

    def new_toplevel(self):
        """A dialog window that matches the current theme (plain Tk windows ignore ttk styles)."""
        w = tk.Toplevel(self)
        w.configure(bg=P["bg"])
        dark_titlebar(w)
        return w

    def style_tags(self):
        if "dtree" in self.__dict__:                             # each table is styled once it exists
            self.dtree.tag_configure("keep", background=P["keep_bg"], foreground=P["keep_fg"])
            self.dtree.tag_configure("extra", background=P["extra_bg"], foreground=P["extra_fg"])
        if "folder_tree" in self.__dict__:
            self.folder_tree.tag_configure("drop", background=P["accent"], foreground=P["accent_text"])
        if "pl_tree" in self.__dict__:
            self.pl_tree.tag_configure("have", background=P["keep_bg"], foreground=P["keep_fg"])
            self.pl_tree.tag_configure("missing", background=P["extra_bg"], foreground=P["extra_fg"])
            self.pl_tree.tag_configure("maybe", background=P["hover"], foreground=P["text"])
            self.pl_tree.tag_configure("other", background=P["surface2"], foreground=P["muted"])

    def restyle_menus(self):
        for m in self.menus:
            try:
                m.configure(**menu_colors())
            except Exception:
                pass

    def set_theme(self, mode, save=False):
        apply_theme(self, mode)
        self.canvas.configure(bg=P["surface"])
        self.scale.restyle()
        for st in self.strips:
            st["bar"].restyle()
        self.style_tags()
        self.restyle_menus()
        if "wordmark" in self.__dict__:
            self.wordmark_img = wordmark_image(WORDMARK_TEXT, P["muted"], max(2, int(round(2 * UI_SCALE))))
            self.wordmark.configure(image=self.wordmark_img)
            self.gear_img = gear_image(P["text"], self.gear_scale)
            self.setup_btn.configure(image=self.gear_img)
        self.draw_charts()
        if "pet" in self.__dict__:                       # the creature is drawn in this theme's colours
            self.pet_images, self.pet_shown = {}, None
            self.pet_draw()
        dark_titlebar(self)
        if save:
            crate.save_setting("theme", mode)

    def choose_theme(self, mode):
        self.set_theme(mode, save=True)

    def choose_font(self, choice):
        """Change the font of the whole app now. Returns False if the system could not load it."""
        ok = set_font_choice(self, choice)
        self.set_theme(P["mode"])                          # restyles everything with the new font
        for bar in list(ResponsiveBar.all):
            try:
                bar.cache.clear()
                bar.relayout(force=True)
            except Exception:
                pass
        self.house_sig = None
        if ok:
            crate.save_setting("ui_font", FONT_STATE["choice"])
        return ok

    def on_verify_lyrics_toggle(self):
        crate.save_setting("verify_use_lyrics", bool(self.verify_lyrics_var.get()))

    def on_setup(self):
        """Settings and one-time set-ups in a window of their own (it stays open, so a new theme can be tried at once)."""
        old = getattr(self, "setup_win", None)
        try:
            if old is not None and old.winfo_exists():
                old.deiconify()
                old.lift()
                old.focus_force()
                return
        except tk.TclError:
            pass
        win = self.setup_win = self.new_toplevel()
        win.title("Setup")
        win.transient(self)
        win.bind("<Escape>", lambda e: win.destroy())
        body = ttk.Frame(win, padding=12)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1, uniform="c")
        body.columnconfigure(1, weight=1, uniform="c")
        cols = (ttk.Frame(body), ttk.Frame(body))
        cols[0].grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        cols[1].grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        def section(col, title):
            fr = ttk.LabelFrame(cols[col], text=title, padding=8)
            fr.pack(fill="x", pady=(0, 10))
            return fr

        def button(fr, text, cmd, desc):
            b = ttk.Button(fr, text=text, command=cmd)
            b.pack(fill="x", pady=2)                          # as wide as the box: no empty space round it
            tip_bind(b, desc)                                 # what it does shows when you hover

        def check(fr, text, var, cmd, desc):
            c = ttk.Checkbutton(fr, text=text, variable=var, command=cmd)
            c.pack(fill="x", pady=2)
            tip_bind(c, desc)

        def dropdown(fr, label, values, current, cmd, desc):
            r = ttk.Frame(fr)
            r.pack(fill="x", pady=2)
            r.columnconfigure(1, weight=1)
            ttk.Label(r, text=label).grid(row=0, column=0, sticky="w", padx=(0, 10))
            var = tk.StringVar(value=current)
            cb = ttk.Combobox(r, textvariable=var, values=values, state="readonly", width=max(len(v) for v in values))
            cb.grid(row=0, column=1, sticky="ew")
            cb.bind("<<ComboboxSelected>>", lambda e: (cmd(var), cb.selection_clear()))
            tip_bind(cb, desc)
            return var

        def refit():
            """Size the window to exactly what is in it (so no text is ever cut off, whatever the font), keeping its place."""
            win.update_idletasks()
            sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
            w, h = min(win.winfo_reqwidth(), sw - 40), min(win.winfo_reqheight(), sh - 80)
            win.minsize(w, h)
            if win.winfo_viewable():
                win.geometry(f"{w}x{h}")
            else:
                win.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}")

        fr = section(0, "Appearance")
        labels = {k: info["label"] for k, info in THEME_INFO.items()}
        by_label = {v: k for k, v in labels.items()}

        def pick(var):
            self.choose_theme(by_label[var.get()])
            try:
                win.configure(bg=P["bg"])
                dark_titlebar(win)
            except tk.TclError:
                pass

        dropdown(fr, "Colours", list(labels.values()), labels.get(P["mode"], "Midnight"), pick,
                 "Pick the colours of the app. It changes at once and is remembered.")

        def pick_font(var):
            ok = self.choose_font(FONT_BY_LABEL.get(var.get(), "Default"))
            refit()
            if not ok:
                var.set(FONT_LABELS["Default"])
                messagebox.showinfo("Font", "This computer would not load the Silkscreen font, so the normal font is kept.\n\n" + FONT_STATE["why"] + "\n\n"
                                    "You can install it yourself: open the fonts folder next to the program and install "
                                    "Silkscreen-Regular.ttf, then choose it again.", parent=win)

        dropdown(fr, "Font", [FONT_LABELS[c] for c in FONT_CHOICES], FONT_LABELS[FONT_STATE["choice"]], pick_font,
                 "Silkscreen is a pixel font to match the creatures' house. It is capital letters only.")

        fr = section(0, "Accounts and keys")
        button(fr, "AcoustID key…", self.on_acoustid_setup, "Identifies songs from their audio. Needed for finding genres and artists.")
        button(fr, "Discogs token…", self.on_discogs_setup, "Lets the app look up genres and years on Discogs.")
        button(fr, "Spotify connection…", lambda: self.on_spotify_connect(None), "Connects your Spotify account for importing playlists.")

        fr = section(0, "Files")
        button(fr, "Genre list", lambda: open_path(crate.genres_file()), "genres.txt: the genres the app may suggest.")
        button(fr, "Explicit-word list", lambda: open_path(crate.words_file()), "The words that count as explicit.")
        button(fr, "Data folder", lambda: open_path(crate.data_dir()), "Where the library, settings and lists are stored.")

        fr = section(1, "Explicit-content listening")
        check(fr, "Read the lyrics first", self.verify_lyrics_var, self.on_verify_lyrics_toggle,
              "Faster: looks the lyrics up online first and only listens to the parts that matter.")
        check(fr, "Extra swear-word listen", self.verify_primed_var,
              lambda: crate.save_setting("verify_primed", bool(self.verify_primed_var.get())),
              "An extra, slower listen for songs that sound clean, to catch words the speech model misheard.")
        button(fr, "Speech model size…", self.on_whisper_model, "A larger model hears more words in music but takes longer.")
        button(fr, "Test transcription…", self.on_whisper_test, "Checks every step of listening on a short test sound.")

        fr = section(1, "Library and loudness")
        check(fr, "Keep in step with folders", self.auto_sync_var,
              lambda: crate.save_setting("auto_sync", bool(self.auto_sync_var.get())),
              "Checks your scanned folders for added, removed and moved files when you come back to the app.")
        check(fr, "Save loudness in tags", self.loud_tags_var,
              lambda: crate.save_setting("loudness_to_tags", bool(self.loud_tags_var.get())),
              "When measuring, also write the loudness into the file tags. The values survive rescans. The audio is not changed.")
        button(fr, "Write measured loudness…", self.on_loudness_to_tags, "Writes the loudness already measured into the files' tags.")

        btns = ttk.Frame(win, padding=(12, 0, 12, 12))
        btns.pack(fill="x", side="bottom")
        ttk.Button(btns, text="Close", command=win.destroy, style="Accent.TButton").pack(side="right")
        refit()

    def report_callback_exception(self, exc, val, tb):
        """Windowed apps have no console, so errors are written to a log file and shown in a dialog."""
        import traceback
        if self.__dict__.get("closing") and isinstance(val, tk.TclError):
            return                                   # a timer or variable touching a widget while the window shuts: harmless
        if isinstance(val, tk.TclError) and "invalid command name" in str(val) and "!" in str(val):
            return                                   # same thing, if it happens just as the window is going away
        text = "".join(traceback.format_exception(exc, val, tb))
        try:
            with open(crate.log_path(), "a", encoding="utf-8") as fh:
                fh.write(time.strftime("%Y-%m-%d %H:%M:%S") + "\n" + text + "\n")
        except OSError:
            pass
        messagebox.showerror("Something went wrong",
                             f"{val}\n\nThe details were saved to:\n{crate.log_path()}")

    def on_about(self):
        win = self.new_toplevel()
        win.title(f"About {crate.APP_NAME}")
        win.transient(self)
        win.grab_set()
        try:
            import faster_whisper  # noqa: F401
            whisper = "installed"
        except ImportError:
            whisper = ("not included in this download" if crate.is_frozen()
                       else "not installed (pip install faster-whisper)")

        def found(p):
            return p or "NOT FOUND"

        text = (f"{crate.APP_NAME}      version {crate.VERSION}, build {crate.BUILD}\n"
                "Free software under the GNU GPL, version 3 or later (LICENSE, THIRD_PARTY_NOTICES.md).\n\n"
                f"Your data folder (library database, settings, word list, genre list):\n{crate.data_dir()}\n\n"
                "Built-in parts and helpers:\n"
                f"    Audio reader (PyAV):   {('version ' + crate.pyav_version()) if crate.pyav() else 'missing (running from Python? pip install -r requirements.txt)'}\n"
                f"    Sound output:   {sound_output()}\n"
                f"    fpcalc  (AcoustID):   {found(crate.find_fpcalc())}\n"
                f"    Audio transcription add-on:   {whisper}\n\n"
                "Everything above is built into the downloaded app.")
        try:                                                  # the logo, as a name plate (a PNG, which Tk shows natively)
            plate = crate.resource_path("logo.png")
            if plate.exists():
                win._logo = tk.PhotoImage(file=str(plate))
                ttk.Label(win, image=win._logo, padding=(18, 18, 18, 0)).pack(anchor="w")
        except Exception:
            pass
        ttk.Label(win, text=text, justify="left", padding=18).pack(anchor="w")
        btns = ttk.Frame(win, padding=(18, 0, 18, 18))
        btns.pack(fill="x")
        log = crate.log_path()
        ttk.Button(btns, text="Open data folder", command=lambda: open_path(crate.data_dir())).pack(side="left")
        ttk.Button(btns, text="Open error log",
                   command=lambda: open_path(log if log.exists() else crate.data_dir())).pack(side="left", padx=6)
        ttk.Button(btns, text="Close", command=win.destroy, style="Accent.TButton").pack(side="right")
        win.bind("<Escape>", lambda e: win.destroy())

    def on_close(self):
        self.closing = True
        for job in (self.__dict__.get("notice_job"), self.__dict__.get("pet_toast_job"), self.__dict__.get("pick_job")):
            if job is not None:
                try:
                    self.after_cancel(job)
                except Exception:
                    pass
        try:
            self.player.stop()
        except Exception:
            pass
        self.destroy()

    # ------------------------------------------------------------- layout
    def build_ui(self):
        bar = ResponsiveBar(self, style="Bar.TFrame", padding=(int(14 * UI_SCALE), int(10 * UI_SCALE)), menus=self.menus)
        bar.frame.pack(fill="x")
        self.topbar = bar
        ttk.Separator(self, orient="horizontal").pack(fill="x")
        # Just two buttons: Scan, and a Tools menu that holds every job. Settings and About sit behind the gear on the right.
        self.buttons = [bar.add_button("Scan folder…", self.on_scan, short="Scan…")]
        self.tools_btn = bar.add_popup("Tools ▾", lambda: self.post_menu(self.tools_btn, self.fill_tools_menu),
                                       self.fill_tools_menu, side="left")
        self.buttons.append(self.tools_btn)
        self.status = tk.StringVar(value="Ready")
        # Setup: a square button with a pixel gear, as tall as the other buttons
        probe = ttk.Button(bar.frame, text="Scan folder…")
        side = probe.winfo_reqheight()
        probe.destroy()
        holder = ttk.Frame(bar.frame, style="Bar.TFrame", width=side, height=side)
        holder.pack_propagate(False)
        self.gear_scale = max(2, int(round(2 * UI_SCALE)))
        self.gear_img = gear_image(P["text"], self.gear_scale)
        self.setup_btn = ttk.Button(holder, image=self.gear_img, style="Icon.TButton", command=self.on_setup)
        self.setup_btn.pack(fill="both", expand=True)
        tip_bind(self.setup_btn, TIPS["setup"])
        bar.add_widget(holder, widths=(side, side), side="right")
        if sys.platform == "darwin":                       # the Mac menu bar: crate ▸ About, and ⌘, opens Setup
            try:
                mb = tk.Menu(self)
                apple = tk.Menu(mb, name="apple", tearoff=0)
                apple.add_command(label=f"About {crate.APP_NAME}", command=self.on_about)
                mb.add_cascade(menu=apple)
                self.configure(menu=mb)
                self.createcommand("tk::mac::ShowPreferences", self.on_setup)
            except tk.TclError:
                pass
        self.pet_ready()
        self.pet_toast_var = tk.StringVar()
        self.pet_mini = ttk.Label(bar.frame, style="Bar.TLabel", cursor="hand2")
        bar.add_widget(self.pet_mini, widths=(int(40 * UI_SCALE), int(40 * UI_SCALE)), side="right")
        self.pet_mini.bind("<Button-1>", lambda e: self.show_pet())
        bar.add_flex(ttk.Label(bar.frame, textvariable=self.pet_toast_var, style="Bar.TLabel"), side="right")

        self.build_player()
        strip = ttk.Frame(self, style="Bar.TFrame", padding=(int(14 * UI_SCALE), int(3 * UI_SCALE)))
        strip.pack(side="bottom", fill="x")                  # the status line has a row of its own, so it is never cut off
        self.wordmark_img = wordmark_image(WORDMARK_TEXT, P["muted"], max(2, int(round(2 * UI_SCALE))))
        mark = ttk.Label(strip, image=self.wordmark_img, style="Bar.TLabel")
        mark.pack(side="right", padx=(12, 0))                # the name of the app, in the logo's letters, at the right
        about = ttk.Label(strip, text="about", style="Link.TLabel", cursor="hand2")
        about.pack(side="right", padx=(12, 0))
        about.bind("<Button-1>", lambda e: self.on_about())
        about.bind("<Enter>", lambda e: about.state(["active"]))
        about.bind("<Leave>", lambda e: about.state(["!active"]))
        tip_bind(about, TIPS["about"])
        self.wordmark = mark
        tip_bind(mark, f"{crate.APP_NAME}, version {crate.VERSION}")
        self.status_lbl = ttk.Label(strip, textvariable=self.status, style="Bar.TLabel", anchor="w")
        self.status_lbl.pack(side="left", fill="x", expand=True)
        self.cancel_btn = ttk.Button(strip, text="Cancel", style="Compact.TButton", command=self.on_cancel)   # shown only while a job can be stopped
        tip_bind(self.cancel_btn, TIPS["cancel"])
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True)
        self.build_library()
        self.build_playlists()
        self.build_dupes()
        self.build_charts()
        self.build_pet()
        self.build_menu()
        self.build_dupe_menu()
        self.build_playlist_menus()
        self.build_folder_menu()

    def build_player(self):
        pad = (int(14 * UI_SCALE), int(8 * UI_SCALE))
        bar = ttk.Frame(self, style="Bar.TFrame", padding=pad)
        bar.pack(side="bottom", fill="x")
        self.play_btn = ttk.Button(bar, text="Play", width=8, command=self.toggle_play)
        self.play_btn.pack(side="left", padx=(0, 4))
        self.time_lbl = tk.StringVar(value="0:00 / 0:00")
        ttk.Label(bar, textvariable=self.time_lbl, width=12, style="Bar.TLabel").pack(side="right")      # packed before the rest: it keeps its place
        self.now = tk.StringVar(value="Nothing playing. Double-click a track to play it.")
        self.now_lbl = ttk.Label(bar, textvariable=self.now, width=50, anchor="w", style="Bar.TLabel")
        self.now_lbl.pack(side="left", padx=8)
        self.scale = SeekBar(bar, on_seek=self.on_seek_to, on_drag=self.on_seek_drag, bg_key="surface")
        self.scale.pack(side="left", fill="x", expand=True, padx=6)
        self.player_bar, self.player_pad, self.now_shown = bar, padding_width(pad), True
        bar.bind("<Configure>", lambda e: self.fit_player(e.width) if e.widget is bar else None)

    def fit_player(self, width):
        """Give the seek bar the room it needs: the 'now playing' text gets shorter as the window narrows, and goes away when
        there is no room for it (the seek bar and the time always stay)."""
        font = tkfont.nametofont("TkDefaultFont")
        char = max(1, font.measure("0"))
        taken = (font.measure("Play") + int(40 * UI_SCALE)) + 12 * char + int(150 * UI_SCALE) + self.player_pad + int(40 * UI_SCALE)
        chars = min(50, max(0, (width - taken) // char))
        if chars < 12:
            if self.now_shown:
                self.now_lbl.pack_forget()
                self.now_shown = False
            return
        self.now_lbl.configure(width=chars)
        if not self.now_shown:
            self.now_lbl.pack(side="left", padx=8, before=self.scale)
            self.now_shown = True

    def build_library(self):
        f = ttk.Frame(self.nb)
        self.nb.add(f, text="Library")
        # One quiet row: the search box and a Filter menu. The jobs live in Tools (top bar) and the right-click menu;
        # columns are chosen by right-clicking a column heading.
        top = ResponsiveBar(f, padding=(12, 10, 12, 8), menus=self.menus)
        top.frame.pack(fill="x")
        self.search = tk.StringVar()
        self.low_only = tk.BooleanVar()
        self.untagged_only = tk.BooleanVar()
        self.fav_only = tk.BooleanVar()
        self.content_filter = tk.StringVar(value="All content")
        self.show_folders = tk.BooleanVar(value=bool(crate.load_settings().get("show_folders", True)))
        font = tkfont.nametofont("TkDefaultFont")
        top.add_widget(ttk.Label(top.frame, text="Search:"), widths=(font.measure("Search:") + 8,) * 2)
        entry = ttk.Entry(top.frame, textvariable=self.search, width=36)
        top.add_widget(entry, widths=(char_px(36), char_px(16)), configure=lambda lv: entry.configure(width=16 if lv else 36))
        self.filter_btn = top.add_popup("Filter ▾", lambda: self.post_menu(self.filter_btn, self.fill_filter_menu),
                                        self.fill_filter_menu, side="left")
        self.filter_bar = top
        for var in (self.content_filter, self.fav_only, self.untagged_only, self.low_only):
            var.trace_add("write", lambda *_: self.update_filter_label())
        self.count = tk.StringVar()
        self.search.trace_add("write", lambda *_: self.refresh())
        ttk.Label(f, textvariable=self.count, style="Muted.TLabel", padding=(14, 3, 14, 4), anchor="w").pack(side="bottom", fill="x")

        self.pane = ttk.PanedWindow(f, orient="horizontal")
        self.pane.pack(fill="both", expand=True)
        self.build_folder_box()
        right = ttk.Frame(self.pane)
        mid, self.tree = scrolled_tree(right, [c[0] for c in COLS], name="library", on_click=self.sort_by,
                                       default_hidden=DEFAULT_HIDDEN, choose=self.column_dialog,
                                       show="headings", selectmode="extended", height=6)
        mid.pack(fill="both", expand=True)
        self.tree.on_refit = self.fit_columns
        if self.show_folders.get():
            self.pane.add(self.folder_box, weight=0)
        self.pane.add(right, weight=1)
        for i, (key, label, width) in enumerate(COLS):
            self.tree.heading(key, text=label)
            fix_width(self.tree, key, width, stretch=(i == len(COLS) - 1))
        self.tree.bind("<<TreeviewSelect>>", self.on_select)
        for seq in ("<f>", "<F>"):
            self.tree.bind(seq, lambda e: (self.on_favorite(), "break")[1])
        self.tree.bind("<Double-1>", self.on_double, add="+")
        for seq in CONTEXT_SEQS:   # right-click (Windows/Linux, Mac)
            self.tree.bind(seq, self.popup)
        for seq in ("<Control-a>", "<Command-a>"):
            self.tree.bind(seq, self.select_all)
        self.tree.bind("<ButtonPress-1>", self.tree_press, add="+")      # drag tracks onto a folder to move them
        self.tree.bind("<B1-Motion>", self.tree_motion, add="+")
        self.tree.bind("<ButtonRelease-1>", self.tree_release, add="+")
        self.tree.bind("<ButtonRelease-1>", self.star_click, add="+")

        # The tag editor folds away under a one-line header until you want it (it remembers whether it was open).
        holder = ttk.Frame(f, padding=(10, 2, 10, 4))
        holder.pack(side="bottom", fill="x", before=self.pane)       # packed before the table, so a short window shrinks the TABLE, never this
        self.edit_open = bool(crate.load_settings().get("edit_panel_open", False))
        self.edit_toggle = ttk.Label(holder, cursor="hand2")
        self.edit_toggle.pack(anchor="w")
        self.edit_toggle.bind("<Button-1>", lambda e: self.toggle_edit_panel())
        tip_bind(self.edit_toggle, "Show or hide the boxes for editing the tags of the selected tracks.")
        edit = ttk.LabelFrame(holder, padding=10, text="Blank boxes are left unchanged")
        self.edit_panel = edit
        if self.edit_open:
            edit.pack(fill="x", pady=(4, 0))
        self.fields = {}
        self.sel_path = tk.StringVar()
        layout_edit_panel(edit, self.fields, [("Apply to selected", self.on_apply_tags)], self.sel_path, self.menus)
        self.update_edit_toggle(0)

    # ---- the menus behind the top bar's Tools button and the Library's Filter button
    def post_menu(self, button, fill):
        """Open a drop-down menu under a button, filled fresh each time by fill(menu)."""
        m = getattr(button, "drop_menu", None)
        if m is None:
            m = button.drop_menu = tip_menu(tk.Menu(self, tearoff=0, **menu_colors()))
            self.menus.append(m)
        fill(m)
        try:
            m.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())
        finally:
            m.grab_release()

    def fill_tools_menu(self, m):
        m.delete(0, "end")
        groups = ((("Review…", self.on_review), ("Find duplicates", self.on_dupes)),
                  (("Fill tags…", self.on_fill_tags), ("Find missing info…", self.on_missing_info),
                   ("Find genres…", self.on_genre_scan), ("Find artwork…", self.on_artwork_scan)),
                  (("Check explicit content", self.on_content), ("Content to titles…", self.on_content_titles)),
                  (("Measure loudness", self.on_loudness), ("Frequency range", self.on_spectrum)),
                  (("Sync with disk", lambda: self.sync_check(auto=False)), ("Empty folders…", self.on_empty_folders)))
        state = "disabled" if self.bg_busy else "normal"
        for i, group in enumerate(groups):
            if i:
                m.add_separator()
            for label, cmd in group:
                m.add_command(label=label, command=cmd, state=state)

    def fill_filter_menu(self, m):
        m.delete(0, "end")
        m.add_command(label="Content", state="disabled")
        for v in CONTENT_FILTERS:
            m.add_radiobutton(label="   " + v, variable=self.content_filter, value=v, command=self.refresh)
        m.add_separator()
        m.add_checkbutton(label="Favorites only", variable=self.fav_only, command=self.refresh)
        m.add_checkbutton(label="Missing artist/title", variable=self.untagged_only, command=self.refresh)
        m.add_checkbutton(label="Low bitrate", variable=self.low_only, command=self.refresh)
        m.add_separator()
        m.add_command(label="Clear filters", command=self.clear_filters,
                      state="normal" if self.active_filters() else "disabled")
        m.add_separator()
        m.add_checkbutton(label="Show the folder list", variable=self.show_folders, command=self.toggle_folders)

    def active_filters(self):
        return (self.content_filter.get() != CONTENT_FILTERS[0]) + self.fav_only.get() + self.untagged_only.get() + self.low_only.get()

    def clear_filters(self):
        self.content_filter.set(CONTENT_FILTERS[0])
        for var in (self.fav_only, self.untagged_only, self.low_only):
            var.set(False)
        self.refresh()

    def update_filter_label(self):
        n = self.active_filters()
        self.filter_bar.set_text(self.filter_btn, f"Filter ({n}) ▾" if n else "Filter ▾")

    def toggle_edit_panel(self):
        self.edit_open = not self.edit_open
        if self.edit_open:
            self.edit_panel.pack(fill="x", pady=(4, 0))
        else:
            self.edit_panel.pack_forget()
        crate.save_setting("edit_panel_open", self.edit_open)
        self.update_edit_toggle()

    def update_edit_toggle(self, selected=None):
        if selected is None:
            selected = len(self.tree.selection())
        arrow = "▾" if self.edit_open else "▸"
        extra = f"  ({selected} selected)" if selected else ""
        self.edit_toggle.configure(text=f"{arrow} Edit tags{extra}")

    def build_menu(self):
        m = tip_menu(tk.Menu(self, tearoff=0, **menu_colors()))
        m.add_command(label="Play / pause", command=self.play_selected)
        m.add_command(label="Review these tracks…", command=lambda: self.on_review(True))
        m.add_command(label="Show in folder", command=self.show_in_folder)
        m.add_command(label="Favorite / unfavorite  (F)", command=self.on_favorite)
        m.add_separator()
        m.add_command(label="Move to folder…", command=self.on_move_tracks)
        m.add_command(label="Copy to folder…", command=self.on_copy_tracks)
        m.add_command(label="Add to playlist…", command=self.on_add_to_playlist)
        m.add_command(label="Rename file…", command=self.on_rename)
        m.add_command(label="Rename from artist & title…", command=self.on_rename_pattern)
        m.add_separator()
        m.add_command(label="Find genres…", command=self.on_genre_scan)
        m.add_command(label="Find artwork…", command=self.on_artwork_scan)
        m.add_command(label="Add Clean / Explicit to the title…", command=self.on_content_titles)
        m.add_command(label="Fill tags…", command=self.on_fill_tags)
        m.add_command(label="Check explicit content", command=lambda: self.on_content(True))
        m.add_command(label="Verify with audio transcription…", command=self.on_verify)
        m.add_command(label="Show explicit words found…", command=self.on_show_words)
        sub = tip_menu(tk.Menu(m, tearoff=0, **menu_colors()))
        sub.add_command(label="Clean", command=lambda: self.mark_content("Clean"))
        sub.add_command(label="Explicit", command=lambda: self.mark_content("Explicit"))
        sub.add_command(label="Clear (check again later)", command=lambda: self.mark_content(None))
        m.add_cascade(label="Mark content as", menu=sub)
        m.add_command(label="Measure loudness", command=lambda: self.on_loudness(True))
        m.add_command(label="Analyze frequency range", command=lambda: self.on_spectrum(True))
        m.add_separator()
        m.add_command(label="Delete (send to Recycle Bin)…", command=lambda: self.on_delete(False))
        m.add_command(label="Delete permanently…", command=lambda: self.on_delete(True))
        self.menu = m
        self.menus += [m, sub]

    def build_charts(self):
        f = ttk.Frame(self.nb)
        self.nb.add(f, text="Charts")
        self.summary = tk.StringVar()
        ttk.Label(f, textvariable=self.summary, padding=(14, 12), justify="left").pack(anchor="w")
        self.canvas = tk.Canvas(f, bg=P["surface"], highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda e: self.draw_charts())

    def build_dupes(self):
        f = ttk.Frame(self.nb)
        self.dupe_tab = f
        self.nb.add(f, text="Duplicates")
        top = ResponsiveBar(f, padding=(12, 10), menus=self.menus)
        top.frame.pack(fill="x")
        for text, short, cmd, rank in (("Toggle keep / extra", "Keep/extra", self.on_toggle_extra, 4),
                                       ("Keep only the selected", "Keep selected", self.on_keep_only, 5),
                                       ("Move extras to folder…", "Move extras…", self.on_move_extras, None),
                                       ("Check audio…", "Audio…", self.on_audio_check, 3)):
            top.add_button(text, cmd, short=short, rank=rank)
        self.dcount = tk.StringVar(value="")
        top.add_flex(ttk.Label(top.frame, textvariable=self.dcount), side="right")
        self.dinfo = tk.StringVar(value="Choose Tools → Find duplicates to check your library.")
        info = ttk.Label(f, textvariable=self.dinfo, style="Muted.TLabel", padding=(14, 0, 14, 8), justify="left")
        info.pack(fill="x")
        wrap_to_window(f, info)                                 # re-wraps to the window instead of running off its edge

        edit = ttk.LabelFrame(f, padding=10, text="Edit the selected tracks (blank = leave unchanged)")
        edit.pack(side="bottom", fill="x", padx=4, pady=4)
        self.dfields = {}
        self.dpath = tk.StringVar()
        layout_edit_panel(edit, self.dfields, [("Apply to selected", self.on_dupe_apply_tags), ("Rename file…", self.on_dupe_rename),
                                               ("Rename from tags…", self.on_dupe_rename_pattern),
                                               ("Content to titles…", self.on_dupe_content_titles)], self.dpath, self.menus)
        cols = tuple(c[0] for c in COLS)                  # the very same columns as the Library
        mid, self.dtree = scrolled_tree(f, cols, name="duplicates", default_hidden=DEFAULT_HIDDEN, choose=self.column_dialog,
                                        show="tree headings", selectmode="extended", height=6)
        mid.pack(fill="both", expand=True)
        self.dtree.on_refit = self.fit_dupe_columns
        self.dtree.heading("#0", text="Keep / extra")
        fix_width(self.dtree, "#0", 260)
        for key, label, width in COLS:
            self.dtree.heading(key, text=label)
            fix_width(self.dtree, key, width)
        self.style_tags()
        self.dtree.bind("<Double-1>", self.on_dupe_double, add="+")
        self.dtree.bind("<<TreeviewSelect>>", self.on_dupe_select)
        self.dtree.bind("<space>", self.on_toggle_extra)
        for seq in CONTEXT_SEQS:      # right-click (Windows/Linux, Mac)
            self.dtree.bind(seq, self.dupe_popup)

    def build_dupe_menu(self):
        m = tip_menu(tk.Menu(self, tearoff=0, **menu_colors()))
        m.add_command(label="Play", command=self.on_dupe_play)
        m.add_command(label="Show in folder", command=self.on_dupe_show)
        m.add_command(label="Rename file…", command=self.on_dupe_rename)
        m.add_command(label="Rename from artist & title…", command=self.on_dupe_rename_pattern)
        m.add_command(label="Add Clean / Explicit to the title…", command=self.on_dupe_content_titles)
        m.add_command(label="Edit tags…", command=self.on_dupe_edit_tags)
        m.add_separator()
        m.add_command(label="Keep (don't move)", command=lambda: self.on_mark("keep"))
        m.add_command(label="Mark as extra (will be moved)", command=lambda: self.on_mark("extra"))
        m.add_command(label="Toggle keep / extra   (Space)", command=self.on_toggle_extra)
        m.add_separator()
        m.add_command(label="Keep only the selected in its group", command=self.on_keep_only)
        m.add_command(label="Keep every track in this group", command=self.on_keep_group)
        m.add_command(label="Reset this group to the suggestion", command=self.on_reset_group)
        m.add_command(label="Check audio of the selected groups…", command=self.on_audio_check)
        m.add_separator()
        m.add_command(label="Select all extras", command=self.on_select_extras)
        m.add_command(label="Move marked extras to folder…", command=self.on_move_extras)
        m.add_command(label="Move only the selected to folder…", command=self.on_move_selected)
        m.add_separator()
        m.add_command(label="Delete selected (send to Recycle Bin)…", command=lambda: self.on_dupe_delete(False))
        m.add_command(label="Delete selected permanently…", command=lambda: self.on_dupe_delete(True))
        self.dmenu = m
        self.menus.append(m)

    # ------------------------------------------------------- data + table
    def reload(self):
        self.rows = self.con.execute("SELECT * FROM tracks").fetchall()
        self.meta = {}                                        # the table cache is rebuilt from the fresh rows
        self.library_index = None
        self.roots = [crate.norm_path(r) for r in (crate.scan_roots() or crate.guess_roots(r["path"] for r in self.rows))]
        ROOTS[:] = self.roots
        self.refresh()
        self.fit_columns()
        self.draw_charts()
        self.refresh_folders()
        self.sync_dupes()
        self.refresh_playlists()
        self.pet_refresh()

    def fit_columns(self, force=False):
        """Fit the columns to their contents. By default only while you have not set any width yourself (so that
        scanning or editing never undoes your sizing); force=True (the Fit columns button) fits them regardless."""
        if not self.rows:
            return
        if force:
            self.tree.forget_widths()
        autosize(self.tree, [c[0] for c in COLS], [self.meta_for(r)["cells"] for r in self.rows],
                 caps={"path": 1100, "title": 520, "artist": 320, "genre": 200, "content": 280},
                 base={c[0]: c[2] for c in COLS})
        if force:
            self.tree.remember_widths()

    def upsert(self, rows):
        c = crate.COLS
        sql = (f"INSERT INTO tracks({','.join(c)}) VALUES({','.join('?' * len(c))}) "
               "ON CONFLICT(path) DO UPDATE SET " + ",".join(f"{k}=excluded.{k}" for k in c[1:]))
        self.con.executemany(sql, rows)
        self.con.commit()

    def meta_for(self, r):
        """Everything the table needs about a track, worked out once per load rather than on every click: its
        cells, lowercase search text, comparable path, and sort keys for the folder and file name columns."""
        m = self.meta.get(r["path"])
        if m is None:
            cells = self.fmt(r)
            m = {"cells": cells, "key": crate.path_key(r["path"]),
                 "search": " ".join(str(r[k] or "") for k in ("artist", "title", "album", "genre", "comment", "path")).lower(),
                 "folder": cells[COL_KEYS.index("folder")].lower(), "file": cells[COL_KEYS.index("filename")].lower()}
            self.meta[r["path"]] = m
        return m

    def refresh(self):
        q = self.search.get().lower().strip()
        cf = self.content_filter.get()
        inside = crate.inside_predicate(self.folder_filter) if self.folder_filter else None
        view = []
        for r in self.rows:
            m = self.meta_for(r)
            if q and q not in m["search"]:
                continue
            if inside and not inside(m["key"]):
                continue
            if self.low_only.get() and not (r["ext"] not in LOSSLESS and 0 < r["bitrate"] < 256):
                continue
            if self.untagged_only.get() and r["artist"] and r["title"]:
                continue
            if self.fav_only.get() and not r["favorite"]:
                continue
            if cf == "Not checked" and r["content"] is not None:
                continue
            if cf in ("Explicit", "Clean", "Unknown") and r["content"] != cf:
                continue
            view.append(r)
        view.sort(key=self.sort_key, reverse=self.sort_rev)
        self.view = view
        self.tree.delete(*self.tree.get_children())
        self.fill_gen += 1
        self.fill_table(view, 0, self.fill_gen, self.FILL_FIRST)
        self.update_count()

    FILL_FIRST, FILL_CHUNK = 1000, 1000

    def fill_table(self, view, start, gen, count):
        """Put rows in the table. A big table is filled in pieces so the window stays responsive: the first screens
        appear at once and the rest follow."""
        if gen != self.fill_gen:                                 # a newer refresh has started
            return
        end = min(start + count, len(view))
        for i in range(start, end):
            self.tree.insert("", "end", iid=str(i), values=self.meta_for(view[i])["cells"])
        if end < len(view):
            self.after(1, lambda: self.fill_table(view, end, gen, self.FILL_CHUNK))

    def sort_key(self, r):
        if self.sort_col == "freq_high":
            return r["freq_high"] if r["freq_high"] is not None else -1
        if self.sort_col == "content":
            return content_text(r).lower()
        if self.sort_col == "folder":
            return self.meta_for(r)["folder"]
        if self.sort_col == "filename":
            return self.meta_for(r)["file"]
        v = r[self.sort_col]
        if self.sort_col in NUMERIC:
            return v if v is not None else -1e9
        if self.sort_col == "bpm":
            try:
                return float(v)
            except (TypeError, ValueError):
                return -1.0
        return (v or "").lower()

    def sort_by(self, col):
        self.sort_rev = (not self.sort_rev) if col == self.sort_col else False
        self.sort_col = col
        self.refresh()

    @staticmethod
    def fmt(r):
        def g(k):
            return r[k] if k in r.keys() and r[k] is not None else ""

        try:
            bpm = f"{float(r['bpm']):g}"
        except (TypeError, ValueError):
            bpm = g("bpm")
        size = g("size")
        cells = {"favorite": "★" if g("favorite") else "", "artist": g("artist"), "title": g("title"), "album": g("album"), "genre": g("genre"), "bpm": bpm,
                 "song_key": g("song_key"), "duration": fmt_len(r), "ext": str(g("ext")).lstrip("."),
                 "bitrate": g("bitrate") or "",
                 "sample_rate": f"{r['sample_rate'] / 1000:g} kHz" if g("sample_rate") else "",
                 "lufs": "" if r["lufs"] is None else f"{r['lufs']:.1f}",
                 "true_peak": "" if r["true_peak"] is None else f"{r['true_peak']:.1f}",
                 "freq_high": freq_text(r),
                 "content": content_text(r), "comment": g("comment"), "folder": crate.first_folder(r["path"], ROOTS),
                 "filename": crate._pure(r["path"]).name, "size": f"{size / 1_000_000:.1f} MB" if size else "",
                 "path": r["path"]}
        return [cells[k] for k, _, _ in COLS]


    def selected(self):
        return [self.view[int(i)] for i in self.tree.selection()]

    def select_all(self, _=None):
        self.tree.selection_set(self.tree.get_children())
        return "break"

    def update_count(self):
        n = len(self.tree.selection())
        where = f" in “{crate._pure(self.folder_filter).name}”" if self.folder_filter else ""
        self.count.set(f"{len(self.view):,} of {len(self.rows):,} tracks{where}" + (f"   ·   {n} selected" if n else ""))

    def on_favorite(self, iids=None):
        """Mark the selected tracks as favorites, or take the mark off when they all have it already. (iids: just
        those rows, as when you click a ★.)"""
        iids = list(iids) if iids is not None else list(self.tree.selection())
        sel = [self.view[int(i)] for i in iids]
        if not sel:
            return
        make = not all(r["favorite"] for r in sel)
        self.con.executemany("UPDATE tracks SET favorite=? WHERE path=?", [(1 if make else 0, r["path"]) for r in sel])
        self.con.commit()
        fresh = {r["path"]: self.con.execute("SELECT * FROM tracks WHERE path=?", (r["path"],)).fetchone() for r in sel}
        self.rows = [fresh.get(r["path"], r) for r in self.rows]
        self.library_index = None
        for i in iids:
            old = self.view[int(i)]
            self.view[int(i)] = fresh[old["path"]]
            self.meta.pop(old["path"], None)
        if self.fav_only.get() and not make:
            self.refresh()
        else:
            for i in iids:
                self.tree.item(i, values=self.meta_for(self.view[int(i)])["cells"])
        self.status.set(f"{'Added' if make else 'Removed'} {len(sel)} track(s) {'to' if make else 'from'} your favorites")

    def select_paths(self, paths, tries=8):
        """Select these tracks again after the table was rebuilt (it fills in pieces, so wait for the rows to appear)."""
        want = set(paths)
        ids = [str(i) for i, r in enumerate(self.view) if r["path"] in want]
        have = [i for i in ids if self.tree.exists(i)]
        if have:
            self.tree.selection_set(have)
        if len(have) < len(ids) and tries:
            self.after(150, lambda: self.select_paths(paths, tries - 1))

    def on_select(self, _=None):
        sel = self.selected()
        self.sel_path.set(sel[0]["path"] if sel else "")
        self.initial_fields = {}
        for k, e in self.fields.items():
            e.delete(0, "end")
            if len(sel) == 1 and k in sel[0].keys():
                v = sel[0][k]
                if k in ("grouping", "comment") and v is None:   # tracks scanned before these were kept in the library
                    extra = crate.read_extra(sel[0]["path"])
                    self.con.execute("UPDATE tracks SET grouping=?, comment=? WHERE path=?",
                                     (extra["grouping"], extra["comment"], sel[0]["path"]))
                    self.con.commit()
                    v = extra[k]
                v = v or ""
                if k == "bpm":
                    v = fmt_bpm_edit(v)
                e.insert(0, v)
                self.initial_fields[k] = str(v).strip()
        self.update_edit_toggle(len(sel))
        self.update_count()

    # ----------------------------------------------------------- playback
    def play_row(self, r, start=0.0):
        if not Player.available():
            messagebox.showerror("Can't play audio", "Playback could not start: no sound output was found, or a part "
                                 "of the app is missing.\n\n" + AUDIO_MISSING)
            return
        if not Path(r["path"]).exists():
            messagebox.showerror("File missing", f"This file no longer exists:\n{r['path']}")
            return
        self.player.play(r["path"], r["duration"], start)
        self.now.set(f"{r['artist'] or '?'} - {r['title'] or Path(r['path']).stem}")
        self.play_btn.config(text="Pause")

    def audition_bar(self, parent, get_row):
        """Play/Pause and From middle buttons plus a click-to-seek playback bar and time, for the
        preview windows (they are modal, so the main window's bar is out of reach). get_row() returns the
        track the buttons act on; the bar and time follow whatever is playing."""
        f = ttk.Frame(parent)
        st = {"frame": f, "get_row": get_row}

        def toggle():
            r, p = get_row(), self.player
            if r is None:
                return
            if p.path == r["path"] and (p.is_playing() or p.paused):
                self.toggle_play()
            else:
                self.play_row(r)

        def middle():
            r = get_row()
            if r is not None:
                self.play_row(r, (r["duration"] or 0) / 2)

        def dragging(frac):
            p = self.player
            if p.path and p.duration:
                st["time"].set(f"{fmt_time(frac * p.duration)} / {fmt_time(p.duration)}")

        st["btn"] = ttk.Button(f, text="Play", width=7, command=toggle)
        st["btn"].pack(side="left")
        ttk.Button(f, text="From middle", width=11, command=middle).pack(side="left", padx=4)
        st["bar"] = SeekBar(f, on_seek=self.on_seek_to, on_drag=dragging, width=240)
        st["bar"].pack(side="left", fill="x", expand=True, padx=8)
        st["time"] = tk.StringVar(value="0:00 / 0:00")
        ttk.Label(f, textvariable=st["time"], width=12).pack(side="left")
        self.strips.append(st)
        return f

    def play_selected(self):
        sel = self.selected()
        if sel:
            self.play_row(sel[0])

    def on_double(self, e):
        iid = self.tree.identify_row(e.y)
        if iid:
            self.play_row(self.view[int(iid)])

    def toggle_play(self):
        p = self.player
        if p.path and p.paused:
            p.resume()
            self.play_btn.config(text="Pause")
        elif p.path and p.is_playing():
            p.pause()
            self.play_btn.config(text="Play")
        else:
            self.play_selected()

    def stop_play(self):
        self.player.stop()
        self.play_btn.config(text="Play")
        self.scale.set_fraction(0)
        self.time_lbl.set("0:00 / 0:00")
        self.now.set("Nothing playing. Double-click a track to play it.")

    def stop_if_playing(self, paths):
        if self.player.path in paths:
            self.stop_play()

    def on_seek_to(self, frac):
        p = self.player
        if p.path and p.duration:
            p.seek(frac * p.duration)
            self.time_lbl.set(f"{fmt_time(frac * p.duration)} / {fmt_time(p.duration)}")
        else:
            self.scale.set_fraction(0)    # nothing playing: nothing to jump within

    def on_seek_drag(self, frac):
        p = self.player
        if p.path and p.duration:
            self.time_lbl.set(f"{fmt_time(frac * p.duration)} / {fmt_time(p.duration)}")

    def tick(self):
        p = self.player
        if p.path and p.error:
            why = p.error
            self.stop_play()
            self.status.set(f"Could not play that track: {why}")
        if p.path and p.ended():
            self.stop_play()
        frac, label = 0.0, "0:00 / 0:00"
        if p.path:
            pos = p.position()
            frac = (pos / p.duration) if p.duration else 0.0
            label = f"{fmt_time(pos)} / {fmt_time(p.duration)}"
            self.scale.set_fraction(frac)
            if not self.scale.dragging:
                self.time_lbl.set(label)
        for st in list(self.strips):                # playback bars inside preview windows
            if not st["frame"].winfo_exists():
                self.strips.remove(st)
                continue
            st["bar"].set_fraction(frac)            # ignored while that bar is being dragged
            if not st["bar"].dragging:
                st["time"].set(label)
            r = st["get_row"]()
            st["btn"].config(text="Pause" if (p.is_playing() and r is not None and p.path == r["path"]) else "Play")
        self.after(250, self.tick)

    # ---------------------------------------------------- right-click menu
    def popup(self, e):
        iid = self.tree.identify_row(e.y)
        if not iid:
            return
        if iid not in self.tree.selection():
            self.tree.selection_set(iid)
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()

    def show_in_folder(self, path=None):
        if path is None:
            sel = self.selected()
            if not sel:
                return
            path = sel[0]["path"]
        p = os.path.normpath(path)
        if sys.platform.startswith("win"):
            subprocess.Popen(f'explorer /select,"{p}"')
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", p])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(p)])

    # ------------------------------------------------------ renaming files
    def on_rename(self):
        sel = self.selected()
        if not sel:
            return
        if len(sel) == 1:
            self.rename_single(sel[0])
        else:
            self.rename_from_tags(sel)

    def rename_single(self, r):
        old = Path(r["path"])
        suggestion = crate.name_from_tags(r["artist"], r["title"])
        win = self.new_toplevel()
        win.title("Rename file")
        win.transient(self)
        win.grab_set()

        def close(_=None):
            self.stop_play()
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", close)
        ttk.Label(win, text=f"Current name:  {old.name}", padding=(10, 10, 10, 4)).pack(anchor="w")
        var = tk.StringVar(value=old.stem)
        entry = ttk.Entry(win, textvariable=var, width=90)
        entry.pack(padx=10, fill="x")
        entry.focus_set()
        entry.select_range(0, "end")
        ttk.Label(win, text=f"The {old.suffix} ending is kept automatically.", padding=(10, 2)).pack(anchor="w")

        def use_tags():
            if suggestion:
                var.set(suggestion)
                entry.icursor("end")

        def go(_=None):
            new = var.get().strip()
            close()
            if new and new != old.stem:
                self.apply_renames([(r, new)])

        btns = ttk.Frame(win, padding=10)
        btns.pack(fill="x")
        ttk.Button(btns, text="Use “Artist - Title” from tags", command=use_tags,
                   state="normal" if suggestion else "disabled").pack(side="left")
        self.audition_bar(btns, lambda: r).pack(side="left", padx=12)
        ttk.Button(btns, text="Cancel", command=close).pack(side="right")
        ttk.Button(btns, text="Rename", command=go, style="Accent.TButton").pack(side="right", padx=6)
        entry.bind("<Return>", go)
        win.bind("<Escape>", close)

    def rename_from_tags(self, sel, pattern="{artist} - {title}"):
        pairs, skipped = [], 0
        for r in sel:
            new = crate.render_name(pattern, r)
            if not new:
                skipped += 1                                  # a tag the pattern needs is empty: leave the file alone
            elif new != Path(r["path"]).stem:
                pairs.append((r, new))
        if not pairs:
            messagebox.showinfo(
                "Rename files",
                "Nothing to rename. " + (f"{skipped} track(s) are missing a tag the pattern “{pattern}” needs (try "
                                         "“Fill tags from filenames…” first). " if skipped else "")
                + "The other file names already match the pattern.")
            return
        win = self.new_toplevel()
        win.title("Rename files from tags: preview")
        fit_window(win, 1100, 660)
        win.transient(self)
        win.grab_set()
        rename_note = ttk.Label(win, padding=8, justify="left",
                  text=f"{len(pairs)} file(s) will be renamed using the pattern “{pattern}”. The file ending stays the "
                       + (f"same. {skipped} other track(s) are left alone because a tag the pattern needs is empty." if skipped else "same.")
                       + "\nClick a row to listen to it or edit its new name below. Skip any row you want to leave alone.")
        rename_note.pack(anchor="w")
        wrap_to_window(win, rename_note)

        def close():
            self.stop_play()
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", close)
        items, cur, loading = {}, {"iid": None}, [False]

        btns = ttk.Frame(win, padding=8)
        btns.pack(side="bottom", fill="x")
        edit = ttk.LabelFrame(win, padding=6,
                              text="Selected file: edit the new name, or listen to check it is the right file")
        edit.pack(side="bottom", fill="x", padx=8, pady=4)

        frame, tv = scrolled_tree(win, ["old", "new"], name="rename_preview", show="headings", selectmode="extended")
        tv.heading("old", text="Current name")
        tv.heading("new", text="New name")
        fix_width(tv, "old", 520)
        fix_width(tv, "new", 520, stretch=True)
        frame.pack(fill="both", expand=True, padx=8)

        def final_name(d):
            new = crate.safe_filename(d["new"])
            return new + Path(d["r"]["path"]).suffix if new else ""

        for i, (r, new) in enumerate(pairs):
            items[str(i)] = {"r": r, "new": new}
            tv.insert("", "end", iid=str(i), values=(Path(r["path"]).name, final_name(items[str(i)])))

        autosize(tv, ["old", "new"], [(Path(d["r"]["path"]).name, final_name(d)) for d in items.values()],
                 caps={"old": 900, "new": 900}, base={"old": 300, "new": 300})
        name_var, path_var, ext_var = tk.StringVar(), tk.StringVar(), tk.StringVar()
        sel_var = tk.StringVar()
        ttk.Label(edit, text="New name").grid(row=0, column=0, sticky="w")
        name_entry = ttk.Entry(edit, textvariable=name_var, width=70)
        name_entry.grid(row=1, column=0, padx=(0, 4), sticky="we")
        ttk.Label(edit, textvariable=ext_var).grid(row=1, column=1, padx=(0, 8))
        edit.columnconfigure(0, weight=1)
        ttk.Label(edit, textvariable=path_var, style="Muted.TLabel").grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))
        name_entry.state(["disabled"])

        def selected_items():
            return [i for i in tv.selection() if i in items]

        def current_row():
            sel = selected_items()
            return items[sel[0]]["r"] if sel else None

        def update_sel():
            sel_var.set(f"{len(selected_items())} of {len(items)} selected")

        self.audition_bar(edit, current_row).grid(row=3, column=0, columnspan=3, sticky="we", pady=(6, 0))

        def on_pick(_=None):
            sel = selected_items()
            loading[0] = True
            if len(sel) == 1:
                d = items[sel[0]]
                cur["iid"] = sel[0]
                name_entry.state(["!disabled"])
                name_var.set(d["new"])
                ext_var.set(Path(d["r"]["path"]).suffix)
            else:
                cur["iid"] = None
                name_var.set("")
                ext_var.set("")
                name_entry.state(["disabled"])
            path_var.set(items[sel[0]]["r"]["path"] if sel else "")
            loading[0] = False
            update_sel()

        def on_edit(*_):
            iid = cur["iid"]
            if loading[0] or iid is None or iid not in items:
                return
            items[iid]["new"] = name_var.get()
            tv.item(iid, values=(Path(items[iid]["r"]["path"]).name, final_name(items[iid])))

        name_var.trace_add("write", on_edit)
        tv.bind("<<TreeviewSelect>>", on_pick)
        tv.bind("<Double-1>", lambda e: (current_row() is not None) and self.play_row(current_row()), add="+")

        def skip():
            for iid in selected_items():
                items.pop(iid, None)
                tv.delete(iid)
            update_sel()

        def go():
            chosen = [(d["r"], d["new"]) for d in items.values() if crate.safe_filename(d["new"])]
            close()
            if chosen:
                self.apply_renames(chosen)

        ttk.Button(btns, text="Skip selected", command=skip).pack(side="left")
        ttk.Button(btns, text="Cancel", command=close).pack(side="right")
        ttk.Label(btns, textvariable=sel_var).pack(side="left", padx=16)
        update_sel()
        ttk.Button(btns, text="Rename files", command=go, style="Accent.TButton").pack(side="right", padx=6)

    def apply_renames(self, pairs):
        if not messagebox.askyesno(
                "Rename files",
                f"Rename {len(pairs)} file(s)?\n\n"
                "Serato and Rekordbox will show renamed tracks as missing until you relocate them there.",
                icon="warning"):
            return
        self.stop_if_playing({r["path"] for r, _ in pairs})
        errors, done = [], 0
        for r, new in pairs:
            try:
                dest = crate.rename_file(r["path"], new)
                self.con.execute("UPDATE tracks SET path=? WHERE path=?", (str(dest), r["path"]))
                crate.update_playlist_paths(self.con, r["path"], dest)
                self.path_moves[r["path"]] = str(dest)
                done += 1
            except Exception as e:
                errors.append(f"{Path(r['path']).name}: {e}")
        self.con.commit()
        self.reload()
        self.status.set(f"Renamed {done} file(s)")
        if errors:
            messagebox.showwarning("Some files failed", "\n".join(errors[:15]))

    def on_copy_tracks(self):
        sel = self.selected()
        if not sel:
            return
        dest = filedialog.askdirectory(title=f"Copy {len(sel)} track(s) to…")
        if not dest:
            return
        errors = []
        for r in sel:
            try:
                crate.copy_file(r["path"], dest)
            except Exception as e:
                errors.append(f"{Path(r['path']).name}: {e}")
        self.status.set(f"Copied {len(sel) - len(errors)} file(s) to {dest}")
        if errors:
            messagebox.showwarning("Some files failed", "\n".join(errors[:15]))

    def on_delete(self, permanent):
        self.delete_tracks(self.selected(), permanent)

    def delete_tracks(self, sel, permanent):
        """Send tracks to the Recycle Bin (or delete them for good) after asking. Returns the paths that were removed."""
        if not sel:
            return []
        trash = None
        if not permanent:
            try:
                from send2trash import send2trash as trash
            except ImportError:
                messagebox.showerror(
                    "Recycle Bin unavailable",
                    ("This download is missing the Recycle Bin helper. “Delete permanently…” still works."
                     if crate.is_frozen() else
                     "To send files to the Recycle Bin, install the helper:\n\n    pip install send2trash\n\n"
                     "then restart the app. (“Delete permanently…” works without it.)"))
                return []
        names = "\n".join(Path(r["path"]).name for r in sel[:8]) + ("\n…" if len(sel) > 8 else "")
        verb = "PERMANENTLY delete" if permanent else "Send to the Recycle Bin"
        msg = (f"{verb} {len(sel)} file(s)?\n\n{names}\n\n"
               "Serato and Rekordbox will show these tracks as missing.")
        if permanent:
            msg += "\n\nThis cannot be undone."
        if not messagebox.askyesno("Delete tracks", msg, icon="warning", default="no"):
            return []
        self.stop_if_playing({r["path"] for r in sel})
        gone, errors = [], []
        for r in sel:
            try:
                if permanent:
                    os.remove(r["path"])
                else:
                    trash(r["path"])
                gone.append((r["path"],))
            except Exception as e:
                errors.append(f"{Path(r['path']).name}: {e}")
        self.con.executemany("DELETE FROM tracks WHERE path=?", gone)
        crate.forget_playlist_paths(self.con, [p for (p,) in gone])
        self.con.commit()
        self.reload()
        self.status.set(f"Deleted {len(gone)} file(s)")
        if errors:
            messagebox.showwarning("Some files failed", "\n".join(errors[:15]))
        return [p for (p,) in gone]

    def on_show_words(self):
        sel = self.selected()
        if not sel:
            return
        r = sel[0]
        text = f"{Path(r['path']).name}\n\nContent: {content_text(r) or 'Not checked yet'}"
        if r["explicit_words"]:
            text += f"\n\nFlagged words found:\n{r['explicit_words']}"
        elif r["content_src"] == "label":
            text += "\n\nClassified from its label, so the lyrics were not scanned."
        messagebox.showinfo("Content details", text)

    # ------------------------------------------------------- tag editing
    def on_apply_tags(self):
        sel = self.selected()
        changes = edit_changes(self.fields, self.initial_fields)               # only what you actually changed
        if not sel or not changes:
            messagebox.showinfo("Nothing to do", "Select tracks and change at least one field. (With several tracks "
                                "selected an empty box means “leave it”; to clear a tag, select one track and empty its box.)")
            return
        keep = [r["path"] for r in sel]
        done = self.write_tag_changes(sel, changes)
        if done:
            self.after(60, lambda: self.select_paths(keep))          # the boxes keep showing what was written

    def note_manual_edit(self, rows, tags, content=None):
        """Tracks you fixed by hand feed the creatures much more than automatic fixes (see cratepet.MANUAL_MULT). Never
        lets a problem here get in the way of the edit itself."""
        try:
            self.pet_ready()
            pts = 0.0
            n = max(1, len(self.rows))
            for r in rows:
                before = dict(zip(r.keys(), tuple(r)))
                after = dict(before)
                after.update(tags or {})
                if content is not None:
                    after["content"] = None if content in ("", "Not checked") else content
                pts += cratepet.manual_points(before, after, n)
            if pts > 0:
                self.pet.note_manual(pts, len(rows))
        except Exception:
            pass

    def write_tag_changes(self, sel, changes):
        """Ask, write the changed tags into the files (and the Content choice into the library), and refresh.
        Returns the paths that were updated."""
        content = changes.get("content")
        tags = {k: v for k, v in changes.items() if k != "content"}
        if content is not None and content not in CONTENT_CHOICES[1:]:
            messagebox.showerror("Content", "Content must be Clean, Explicit, Unknown or Not checked.")
            return []
        if tags:
            names = ", ".join(list(tags) + (["content"] if content is not None else []))
            msg = f"Write {names} to {len(sel)} file(s)?\n\n"
            if content is not None:
                msg += "Content is saved in this app's library only, not inside the files.\n\n"
            if any(v == "" for v in tags.values()):
                msg += "Boxes you emptied will be cleared from the files.\n\n"
            msg += "Close Serato and Rekordbox first, and make sure you have a backup."
            title = "Write tags"
        else:
            msg = f"Set content to “{content}” for {len(sel)} track(s)?\n\nThis is saved in this app's library, not inside the music files."
            title = "Set content"
        if not messagebox.askyesno(title, msg):
            return []
        self.stop_if_playing({r["path"] for r in sel})
        errors, rows = [], []
        if tags:
            for r in sel:
                try:
                    crate.write_tags(r["path"], tags)
                    rows.append(crate.read_one(Path(r["path"])))
                except Exception as e:
                    errors.append(f"{Path(r['path']).name}: {e}")
            self.upsert(rows)
            done = [x[0] if isinstance(x, (tuple, list)) else x["path"] for x in rows]   # read_one gives a row tuple, path first
        else:
            done = [r["path"] for r in sel]
        self.note_manual_edit([r for r in sel if r["path"] in set(done)], tags or None, content)
        if content is not None:
            self.set_content([r for r in sel if r["path"] in set(done)], content, counted=True)
        self.reload()
        self.status.set(f"Updated {len(rows)} file(s)" if tags else f"Set content for {len(done)} track(s)")
        if errors:
            messagebox.showwarning("Some files failed", "\n".join(errors[:15]))
        return done

    # --------------------------------------------- fill tags from filenames
    def on_fill_tags(self):
        """One entry point for filling tags: choose how (file names, replace from file names, or guess online)."""
        sel = self.selected()
        win = self.new_toplevel()
        win.title("Fill tags")
        win.transient(self)
        win.grab_set()
        scope = (f"Applies to the {len(sel)} selected track(s)." if sel else
                 "Applies to every track in the library. Select tracks first to limit it.")
        ttk.Label(win, text=scope, padding=(14, 12, 14, 6)).pack(anchor="w")
        last = self.fill_choice
        choice = tk.StringVar(value="names" if (last == "replace" and not sel) else last)
        options = [
            ("names", "From file names",
             "Fills blank artist and title from the file name, drops leading track numbers (like “19 - ”), and "
             "splits titles that read “Artist - Title”. Works offline."),
            ("guess", "Guess missing artists online",
             "For tracks with a song title but no artist: searches Deezer and lrclib.net by title, checks the "
             "track length, and uses the audio fingerprint if AcoustID is set up. Needs internet."),
            ("replace", "Re-guess from file names, replacing current tags",
             "Fixes wrong artist/title tags using the file name. Select tracks first.")]
        for value, text, hint in options:
            rb = ttk.Radiobutton(win, text=text, variable=choice, value=value)
            rb.pack(anchor="w", padx=14, pady=(8, 0))
            if value == "replace" and not sel:
                rb.state(["disabled"])
            ttk.Label(win, text=hint, style="Muted.TLabel", wraplength=520, justify="left").pack(
                anchor="w", padx=38)

        def go():
            c = choice.get()
            self.fill_choice = c
            win.destroy()
            if c == "guess":
                self.on_guess_artists()
            else:
                self.on_fill_names(force=(c == "replace"))

        btns = ttk.Frame(win, padding=14)
        btns.pack(fill="x")
        ttk.Button(btns, text="AcoustID setup…", command=self.on_acoustid_setup).pack(side="left")
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="Continue", command=go, style="Accent.TButton").pack(side="right", padx=6)
        win.bind("<Escape>", lambda e: win.destroy())

    def known_artists(self):
        known = set()
        for r in self.rows:
            if r["artist"]:
                known.add(crate.norm(r["artist"]))
                known.add(crate.norm(crate.lyric_artist(r["artist"])))
        known.discard("")
        return known

    def on_fill_names(self, force=False):
        sel = self.selected()
        if force and not sel:
            messagebox.showinfo("Re-guess from file name", "Select one or more tracks first.")
            return
        targets = sel or self.rows   # selected tracks, else the whole library
        known = self.known_artists()
        props = []
        for r in targets:
            if not force and r["artist"] and r["title"]:
                continue
            changes = crate.suggest_tags(r, known, force)
            if changes:
                props.append((r, changes))
        if not props:
            messagebox.showinfo("Fill from filenames",
                                "The file names suggest no changes." if force
                                else "No tracks with a missing artist or title were found.")
            return
        if force:
            intro = (f"{len(props)} tracks. These suggestions come from the file name and will REPLACE the current "
                     "artist and title.\nClick a row to listen to it or edit its new values below. Skip any row "
                     "that looks wrong. If the order is backwards (“Title - Artist”), click “Swap artist/title”.")
        else:
            intro = (f"{len(props)} tracks will be updated. Blank fields are filled from the file name, and a leading "
                     "track number (like “19 - ”) is dropped. If a track has no artist but its title tag reads\n"
                     "“Artist - Title”, the title is split in two. Click a row to listen to it or edit its new values "
                     "below. If the order is backwards (“Title - Artist”), click “Swap artist/title”.")
        self.tag_preview(props, "Re-guess artist/title: preview" if force else "Fill tags from filenames: preview",
                         intro)

    LOW_CONF = 0.70

    def tag_preview(self, props, win_title, intro, metas=None):
        """Preview window for proposed tag changes, where every value can be edited and every file played.

        props = [(row, {'artist': ..., 'title': ...})]. metas (optional, same order) =
        [{'conf': 0-1, 'note': text, 'cands': [(artist, description)]}] adds a Match column,
        a menu of other possible artists, and a "Skip low confidence" button.
        """
        win = self.new_toplevel()
        win.title(win_title)
        fit_window(win, 1300, 740)
        win.transient(self)
        win.grab_set()
        intro_label = ttk.Label(win, text=intro, padding=8, justify="left")
        intro_label.pack(anchor="w")
        wrap_to_window(win, intro_label)

        def close():
            self.stop_play()
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", close)
        items, metamap, cur, loading = {}, {}, {"iid": None}, [False]

        # bottom widgets are packed first so they always stay visible
        btns = ttk.Frame(win, padding=8)
        btns.pack(side="bottom", fill="x")
        edit = ttk.LabelFrame(win, padding=6,
                              text="Selected track: edit the new values, or listen to check it is the right file")
        edit.pack(side="bottom", fill="x", padx=8, pady=4)

        cols = [("file", "File name", 280), ("oldartist", "Current artist", 120),
                ("artist", "New artist", 160), ("old", "Current title", 250), ("title", "New title", 250)]
        if metas:
            cols.append(("flen", "Your length", 80))
            cols.append(("match", "Match", 380))
        frame, tv = scrolled_tree(win, [c[0] for c in cols], name="guess_preview" if metas else "fill_preview",
                                 show="headings", selectmode="extended")
        for c, label, w in cols:
            tv.heading(c, text=label)
        frame.pack(fill="both", expand=True, padx=8)

        def vals(iid):
            r, ch = items[iid]
            v = (Path(r["path"]).name, r["artist"] or "", ch.get("artist", ""),
                 r["title"] or "", ch.get("title", ""))
            return v + ((fmt_len(r), metamap[iid]["note"]) if metas else ())

        for i, (r, ch) in enumerate(props):
            iid = str(i)
            items[iid] = (r, ch)
            if metas:
                metamap[iid] = metas[i]
            tv.insert("", "end", iid=iid, values=vals(iid))
        autosize(tv, [c[0] for c in cols], [vals(i) for i in items],
                 caps={"file": 520, "old": 460, "title": 620, "artist": 320, "match": 640},
                 base={c[0]: c[2] for c in cols})

        # edit panel
        a_var, t_var, path_var, cand_var = tk.StringVar(), tk.StringVar(), tk.StringVar(), tk.StringVar()
        sel_var = tk.StringVar()
        ttk.Label(edit, text="New artist").grid(row=0, column=0, sticky="w")
        ttk.Label(edit, text="New title").grid(row=0, column=1, sticky="w")
        a_entry = ttk.Entry(edit, textvariable=a_var, width=32)
        t_entry = ttk.Entry(edit, textvariable=t_var, width=48)
        a_entry.grid(row=1, column=0, padx=(0, 8), sticky="we")
        t_entry.grid(row=1, column=1, padx=(0, 8), sticky="we")
        cand_cb = ttk.Combobox(edit, textvariable=cand_var, state="readonly", width=44)
        if metas:
            ttk.Label(edit, text="Other possible artists").grid(row=0, column=2, sticky="w")
            cand_cb.grid(row=1, column=2, padx=(0, 8))
        edit.columnconfigure(1, weight=1)
        ttk.Label(edit, textvariable=path_var, style="Muted.TLabel").grid(
            row=2, column=0, columnspan=4, sticky="w", pady=(4, 0))
        for e in (a_entry, t_entry, cand_cb):
            e.state(["disabled"])

        def selected_items():
            return [i for i in tv.selection() if i in items]

        def current_row():
            sel = selected_items()
            return items[sel[0]][0] if sel else None

        def update_sel():
            sel_var.set(f"{len(selected_items())} of {len(items)} selected")

        self.audition_bar(edit, current_row).grid(row=3, column=0, columnspan=4, sticky="we", pady=(6, 0))

        def on_pick(_=None):
            sel = selected_items()
            loading[0] = True
            cand_var.set("")
            if len(sel) == 1:
                r, ch = items[sel[0]]
                cur["iid"] = sel[0]
                for e in (a_entry, t_entry):
                    e.state(["!disabled"])
                a_var.set(ch.get("artist", ""))
                t_var.set(ch.get("title", ""))
                if metas:
                    cands = metamap[sel[0]]["cands"]
                    cand_cb.configure(values=[f"{a}  —  {d}" for a, d in cands])
                    cand_cb.state(["!disabled" if cands else "disabled"])
            else:
                cur["iid"] = None
                a_var.set("")
                t_var.set("")
                for e in (a_entry, t_entry):
                    e.state(["disabled"])
                if metas:
                    cand_cb.configure(values=[])
                    cand_cb.state(["disabled"])
            path_var.set(items[sel[0]][0]["path"] if sel else "")
            loading[0] = False
            update_sel()

        def on_edit(*_):
            iid = cur["iid"]
            if loading[0] or iid is None or iid not in items:
                return
            r, ch = items[iid]
            for key, var in (("artist", a_var), ("title", t_var)):
                v = var.get().strip()
                if v:
                    ch[key] = v
                else:
                    ch.pop(key, None)       # blank = leave that tag as it is
            tv.item(iid, values=vals(iid))

        def on_cand(_=None):
            iid, i = cur["iid"], cand_cb.current()
            if iid is None or iid not in items or i is None or i < 0:
                return
            cands = metamap[iid]["cands"]
            if i < len(cands):
                a_var.set(cands[i][0])      # fires on_edit, so the table row updates

        a_var.trace_add("write", on_edit)
        t_var.trace_add("write", on_edit)
        cand_cb.bind("<<ComboboxSelected>>", on_cand)
        tv.bind("<<TreeviewSelect>>", on_pick)
        tv.bind("<Double-1>", lambda e: (current_row() is not None) and self.play_row(current_row()), add="+")

        def skip():
            for iid in selected_items():
                items.pop(iid, None)
                tv.delete(iid)
            update_sel()

        def skip_low():
            for iid in [i for i in list(items) if metamap.get(i, {}).get("conf", 1.0) < self.LOW_CONF]:
                items.pop(iid, None)
                tv.delete(iid)
            update_sel()

        def swap():
            for iid in selected_items():
                r, ch = items[iid]
                if "artist" in ch and "title" in ch:
                    ch["artist"], ch["title"] = ch["title"], ch["artist"]
                    tv.item(iid, values=vals(iid))
            on_pick()

        def go():
            pairs = [(r, ch) for r, ch in items.values() if ch]
            close()
            if pairs:
                self.write_pairs(pairs)

        ttk.Button(btns, text="Skip selected", command=skip).pack(side="left")
        if metas:
            ttk.Button(btns, text=f"Skip low confidence (under {round(self.LOW_CONF * 100)}%)",
                       command=skip_low).pack(side="left", padx=6)
        else:
            ttk.Button(btns, text="Swap artist/title", command=swap).pack(side="left", padx=6)
        ttk.Label(btns, textvariable=sel_var).pack(side="left", padx=16)
        update_sel()
        ttk.Button(btns, text="Cancel", command=close).pack(side="right")
        ttk.Button(btns, text="Write tags", command=go, style="Accent.TButton").pack(side="right", padx=6)

    # ------------------------------------------------------- guess artists
    def fingerprint_ready(self):
        return bool(crate.find_fpcalc() and crate.acoustid_key())

    def on_guess_artists(self, only_selected=False):
        sel = self.selected()
        pool = sel if (only_selected or sel) else self.rows
        use_fp = self.fingerprint_ready()
        known = self.known_artists()
        jobs, has_dash = [], 0
        for r in pool:
            if r["artist"]:
                continue
            title = r["title"]
            if title:
                title = crate.strip_prefixes(title) or title      # "08 - Gravity" is just the song "Gravity"
                if any(d in title for d in (" - ", " – ", " — ")):
                    has_dash += 1          # still 'Artist - Title' after the track number: Fill tags from file names handles these
                    continue
            else:
                g = crate.guess_from_filename(r["path"], known)
                if g.get("artist"):
                    has_dash += 1
                    continue
                title = g.get("title", "")
            if len(crate.norm(title)) >= 2 or use_fp:     # with fingerprinting, even untitled tracks can be identified
                jobs.append((r, title))
        if not jobs:
            extra = (f"\n\n{has_dash} track(s) already have “Artist - Title” in their title or file name. "
                     "Use “Fill tags from filenames…” for those." if has_dash else "")
            messagebox.showinfo("Guess artists", "No tracks with a missing artist and a usable song title were found."
                                + extra)
            return
        fp_line = ("Audio fingerprinting (AcoustID) is ON: tracks the title search is unsure about, or that have no "
                   "usable title, are also identified from their audio (a fingerprint is sent, not the file). "
                   if use_fp else
                   "Audio fingerprinting (AcoustID) is not set up, so only titles are used. Click “AcoustID setup…” "
                   "to add it. ")
        if not messagebox.askyesno(
                "Guess artists",
                f"Look up {len(jobs)} track(s) to guess the artist?\n\n"
                "Each title is searched on Deezer's public catalog and the lrclib.net lyrics database (internet "
                "needed; only the title and the track length are sent). Every guess is checked against your "
                "file's length, so a 2-minute song is not matched to a 5-minute file. " + fp_line +
                "Expect roughly a second or two per track, and Cancel keeps what was found so far.\n\n"
                "You review every guess in a preview before anything is written."):
            return

        def work(say):
            out, fails, aborted = [], 0, False
            for n, (r, qt) in enumerate(jobs, 1):
                if self.cancel_evt.is_set():
                    break
                say(f"Guessing artists {n}/{len(jobs)}: {qt or r['path']}")
                try:
                    res = crate.guess_artists(r["path"], qt, r["album"], r["duration"], known, use_fp)
                    fails = 0
                except Exception:
                    res, fails = None, fails + 1
                    if fails >= 3:
                        aborted = True     # probably offline or a rejected key: stop instead of waiting on every track
                        break
                out.append((r, qt, res))
            return out, aborted

        def describe(c):
            bits = [c.get("title") or ""]
            if c.get("album"):
                bits.append(c["album"])
            if c.get("duration"):
                bits.append(fmt_time(c["duration"]))
            return " · ".join(b for b in bits if b)

        def done(res):
            out, aborted = res
            rows, nomatch = [], 0
            for r, qt, g in out:
                cands = (g or {}).get("candidates") or []
                if not cands:
                    nomatch += 1
                    continue
                best = cands[0]
                ch = {"artist": best["artist"]}
                if not r["title"]:
                    if (best.get("fp") or 0) >= 0.8 and best.get("title"):
                        ch["title"] = best["title"]                  # identified from the audio: use the catalog title
                    elif crate.clean_title(qt):
                        ch["title"] = crate.clean_title(qt)          # no title tag: use the song name from the file name
                elif qt and qt != r["title"]:
                    ch["title"] = qt                                 # drop the leading track number ("08 - Gravity" -> "Gravity")
                conf = g["confidence"]
                flags = []
                if r["duration"] and best.get("duration"):
                    gap = abs(r["duration"] - best["duration"])
                    if gap > 25:
                        flags.append(f"LENGTH DIFFERS by {fmt_time(round(gap))}")
                if best.get("fp"):
                    flags.append(f"audio match {round(best['fp'] * 100)}%")
                if len(cands) > 1:
                    flags.append("also: " + ", ".join(c["artist"] for c in cands[1:]))
                note = f"{round(conf * 100)}%  {describe(best)}" + (f"   ({'; '.join(flags)})" if flags else "")
                rows.append((conf, r, ch, {"conf": conf, "note": note,
                                           "cands": [(c["artist"], describe(c)) for c in cands]}))
            rows.sort(key=lambda t: -t[0])
            self.status.set(f"Guessed {len(rows)} artist(s); {nomatch} without a match")
            if aborted:
                messagebox.showwarning("Lookup stopped",
                                       "The lookup services could not be reached or rejected the request, so the search "
                                       "stopped early. Check your internet connection (and your AcoustID key, if you use "
                                       "fingerprinting). Results found so far are shown next.")
            if not rows:
                messagebox.showinfo("Guess artists", f"No matches were found for these {len(out)} track(s).")
                return
            intro = (f"{len(rows)} tracks have a suggested artist, most confident first ({nomatch} had no match). "
                     "The percentage shows how sure the guess is. It uses the song title, the track length, the album, "
                     "folder names, artists you already have and, if set up, the audio itself.\nCompare “Your length” "
                     "with the length in the Match column: a big gap usually means a different song with the same name, "
                     "and lowers the percentage. Listen to check, pick another artist from “Other possible artists” "
                     "or type your own, and skip anything doubtful.")
            self.tag_preview([(r, ch) for _, r, ch, _ in rows], "Guess artists: preview", intro,
                             [m for *_, m in rows])

        self.run_bg(work, done, cancellable=True)

    def on_acoustid_setup(self):
        win = self.new_toplevel()
        win.title("AcoustID setup (identifying songs from their audio)")
        win.transient(self)
        win.grab_set()
        intro = ("AcoustID identifies a song from its audio. It is used to name tracks that have no useful title and, in "
                 "Tools → Find genres, to look up each song's genres. It needs one free thing, set up once:\n\n"
                 "An AcoustID APPLICATION key. Log in on acoustid.org, choose to register a new application (any name "
                 "will do), and copy the key shown for that application.\n"
                 "     Careful: the key on your profile's “API key” page is your USER key. It looks the same but is rejected here "
                 "with “invalid API key”.\n\n"
                 "The key is saved in a small settings file in the app's data folder. (The fingerprint tool, fpcalc, is built "
                 "into the downloaded app. Running from Python, put fpcalc from acoustid.org/chromaprint on your PATH.)")
        ttk.Label(win, text=intro, justify="left", padding=12, wraplength=int(640 * UI_SCALE)).pack(anchor="w")
        fp_var, key_var, result_var = tk.StringVar(), tk.StringVar(value=crate.acoustid_key()), tk.StringVar()

        def status():
            found = crate.find_fpcalc()
            fp_var.set(f"fpcalc: found ({found})" if found else "fpcalc: NOT found yet")

        status()
        ttk.Label(win, textvariable=fp_var, padding=(12, 0)).pack(anchor="w")
        ttk.Label(win, text="AcoustID application key:", padding=(12, 8, 12, 0)).pack(anchor="w")
        ttk.Entry(win, textvariable=key_var, width=64).pack(padx=12, fill="x")
        ttk.Label(win, textvariable=result_var, padding=12, justify="left", wraplength=int(640 * UI_SCALE)).pack(anchor="w")

        def save():
            key = key_var.get().strip().strip("\"'")
            key_var.set(key)
            crate.save_setting("acoustid_key", key)
            status()
            result_var.set("Checking the key with AcoustID…")
            win.update_idletasks()
            verdict, why = crate.acoustid_check_key(key)
            tail = ("" if self.fingerprint_ready() else
                    "\nAudio fingerprinting stays off until both fpcalc and the key are in place.")
            if verdict == "ok":
                result_var.set("✓ AcoustID accepted this key. Saved." + tail)
            elif verdict == "invalid":
                result_var.set("✗ AcoustID does not accept this key" + (f" ({why})" if why else "") + ". It has to be the key of an "
                               "application you registered (not the user key from your profile's “API key” page). The key was saved "
                               "anyway; replace it and press the button again." + tail)
            else:
                result_var.set(f"Saved, but the key could not be checked right now ({why}). Try again later." + tail)

        btns = ttk.Frame(win, padding=12)
        btns.pack(fill="x")
        ttk.Button(btns, text="Register an application (get a key)",
                   command=lambda: webbrowser.open("https://acoustid.org/new-application")).pack(side="left")
        if not crate.find_fpcalc():                                     # only when running from Python without it
            ttk.Button(btns, text="Chromaprint (fpcalc) download",
                       command=lambda: webbrowser.open("https://acoustid.org/chromaprint")).pack(side="left", padx=6)
        ttk.Button(btns, text="Close", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="Save and test the key", command=save, style="Accent.TButton").pack(side="right", padx=6)
        win.bind("<Escape>", lambda e: win.destroy())

    def write_pairs(self, pairs):
        if not messagebox.askyesno(
                "Write tags",
                f"Write tags to {len(pairs)} file(s)?\n\n"
                "Close Serato and Rekordbox first, and make sure you have a backup."):
            return
        self.stop_if_playing({r["path"] for r, _ in pairs})

        def work(say):
            rows, errors = [], []
            for n, (r, ch) in enumerate(pairs, 1):
                try:
                    crate.write_tags(r["path"], ch)
                    rows.append(crate.read_one(Path(r["path"])))
                except Exception as e:
                    errors.append(f"{Path(r['path']).name}: {e}")
                if n % 20 == 0:
                    say(f"Writing tags… {n}/{len(pairs)}")
            return rows, errors

        def done(res):
            rows, errors = res
            self.upsert(rows)
            self.reload()
            self.status.set(f"Filled tags on {len(rows)} file(s)")
            if errors:
                messagebox.showwarning("Some files failed", "\n".join(errors[:15]))

        self.run_bg(work, done)

    # ------------------------------------------------- background tasks
    def set_busy(self, busy):
        self.bg_busy = busy
        for b in self.buttons:
            b.state(["disabled"] if busy else ["!disabled"])
        if not busy:
            self.cancel_btn.pack_forget()

    def on_cancel(self):
        self.cancel_evt.set()
        self.status.set("Cancelling after the current track…")

    def run_bg(self, work, done, cancellable=False):
        self.set_busy(True)
        if cancellable:
            self.cancel_evt.clear()
            self.cancel_btn.pack(side="right", padx=(12, 0), before=self.status_lbl)

        def target():
            try:
                result = work(lambda m: self.q.put(("msg", m, None)))
                self.q.put(("done", result, done))
            except Exception as e:
                self.q.put(("err", e, None))

        threading.Thread(target=target, daemon=True).start()
        self.after(100, self.poll)

    def poll(self):
        busy = True
        try:
            while True:
                kind, a, b = self.q.get_nowait()
                if kind == "msg":
                    self.status.set(a)
                elif kind == "done":
                    busy = False
                    self.set_busy(False)
                    b(a)
                else:
                    busy = False
                    self.set_busy(False)
                    self.status.set("Error")
                    messagebox.showerror("Error", str(a))
        except queue.Empty:
            pass
        if busy:
            self.after(100, self.poll)

    def on_scan(self):
        folder = filedialog.askdirectory(title="Choose your music folder")
        if not folder:
            return

        def work(say):
            files = [p for p in Path(folder).rglob("*")
                     if p.suffix.lower() in crate.EXTS and not p.name.startswith("._")]
            rows, tagged = [], []
            with ThreadPoolExecutor(8) as ex:
                futs = [ex.submit(crate.read_one, p) for p in files]
                for n, fu in enumerate(futs, 1):
                    if self.cancel_evt.is_set():
                        for f in futs:
                            f.cancel()
                        break
                    rows.append(fu.result())
                    if n % 50 == 0:
                        say(f"Scanning… {n}/{len(files)}")
                if not self.cancel_evt.is_set():
                    tagged = [(l, tp, r[0]) for r, (l, tp) in zip(rows, ex.map(crate.read_loudness_tags, [r[0] for r in rows]))
                              if l is not None]
            return rows, tagged

        def done(res):
            rows, tagged = res
            self.upsert(rows)
            if tagged:            # loudness saved in the files' tags comes back, but never replaces a value already measured
                self.con.executemany("UPDATE tracks SET lufs=?, true_peak=? WHERE path=? AND lufs IS NULL", tagged)
                self.con.commit()
            crate.add_scan_root(folder)                       # the Folder column is measured from the folders you scan
            self.reload()
            self.status.set(f"Scanned {len(rows)} files" + (f"; loudness read from the tags of {len(tagged)}" if tagged else "")
                            + (" (cancelled: the files read so far were kept)" if self.cancel_evt.is_set() else ""))

        self.run_bg(work, done, cancellable=True)

    # ------------------------------------------------ comments and grouping for tracks scanned before they were kept
    def fill_new_tags(self):
        """Once, in the background: read the Comment and Grouping tags of the tracks scanned before the library kept them,
        so the Comment column fills in without a rescan."""
        todo = [r["path"] for r in self.rows if r["comment"] is None]
        if not todo:
            return
        if self.bg_busy or self.sync_running:
            self.after(5000, self.fill_new_tags)
            return
        box = {}
        self.status.set(f"Reading comments from {len(todo):,} files (once)…")

        def work():
            try:
                with ThreadPoolExecutor(8) as ex:
                    box["res"] = list(zip(todo, ex.map(crate.read_extra, todo)))
            except Exception as e:
                box["err"] = e
            box["done"] = True

        threading.Thread(target=work, daemon=True).start()
        self.after(500, lambda: self.fill_new_tags_wait(box))

    def fill_new_tags_wait(self, box):
        if not box.get("done"):
            self.after(500, lambda: self.fill_new_tags_wait(box))
            return
        if "err" in box:
            self.log_lines(["Reading comments failed:", repr(box["err"])])
            return
        self.con.executemany("UPDATE tracks SET grouping=?, comment=? WHERE path=?",
                             [(x["grouping"], x["comment"], p) for p, x in box["res"]])
        self.con.commit()
        self.reload()
        self.flash_status("Comments read from your files.")

    # ------------------------------------------------ keeping up with changes made outside the app
    def on_refresh_folders(self):
        self.refresh_folders(rescan=True)
        self.sync_check(auto=False)

    def on_focus_in(self, e):
        if e.widget is self and self.auto_sync_var.get() and time.time() - self.sync_last > 15:
            self.after(400, lambda: self.sync_check(auto=True))

    def sync_timer(self):
        try:
            if (self.auto_sync_var.get() and self.focus_displayof() is not None and time.time() - self.sync_last > 120
                    and self.__dict__.get("review_win") is None):
                self.sync_check(auto=True)
        finally:
            self.after(30000, self.sync_timer)

    def sync_check(self, auto=False):
        """Compare the library with the folders on disk (the folder listings only, so it takes seconds even for a big
        library) and bring it up to date: new files are read and added, files that were deleted are dropped, and files
        that were moved or renamed keep everything the app knows about them (loudness, explicit check, playlists)."""
        if auto and self.__dict__.get("review_win") is not None:
            return                                           # not while you are in Review mode: it would move windows around
        if self.sync_running or self.bg_busy:
            if not auto:
                self.flash_status("Another job is running; try again when it finishes.")
            return
        roots = crate.scan_roots()
        if not roots:
            if not auto:
                messagebox.showinfo("Sync with disk", "Scan a folder first; the app syncs the folders you have scanned.")
            return
        self.sync_running = True
        if not auto:
            self.status.set("Checking the folders for changes…")
        snapshot = [(r["path"], r["size"]) for r in self.rows]
        box = {}

        def work():
            try:
                disk, bad = crate.disk_tracks(roots)
                plan = crate.sync_plan(snapshot, disk, roots, bad)
                todo = plan["new"] + plan["changed"]
                rows, tagged = [], []
                if todo:
                    with ThreadPoolExecutor(8) as ex:
                        for p, r in zip(todo, ex.map(lambda p: self._safe_read(p), todo)):
                            if r is not None:
                                rows.append(r)
                        tagged = [(l, tp, r[0]) for r, (l, tp) in zip(rows, ex.map(crate.read_loudness_tags, [r[0] for r in rows]))
                                  if l is not None]
                box.update(plan=plan, bad=bad, rows=rows, tagged=tagged, total=len(disk))
            except Exception as e:
                box["err"] = e
            box["done"] = True

        threading.Thread(target=work, daemon=True).start()
        self.after(300, lambda: self.sync_wait(box, auto))

    @staticmethod
    def _safe_read(p):
        try:
            return crate.read_one(Path(p))
        except Exception:
            return None

    def sync_wait(self, box, auto):
        if not box.get("done"):
            self.after(300, lambda: self.sync_wait(box, auto))
            return
        if self.bg_busy:                                  # a job started meanwhile: apply the changes after it
            self.after(1500, lambda: self.sync_wait(box, auto))
            return
        self.sync_running = False
        self.sync_last = time.time()
        try:
            if "err" in box:
                self.log_lines(["Sync with disk failed:", repr(box["err"])])
                if not auto:
                    self.flash_status("Could not check the folders (see the log).")
                return
            self.sync_apply(box, auto)
        except Exception:
            import traceback
            self.log_lines(["Sync with disk failed:", traceback.format_exc()])

    def sync_apply(self, box, auto):
        plan, bad = box["plan"], box["bad"]
        gone, moved = list(plan["gone"]), dict(plan["moved"])
        in_roots = max(1, len(self.rows))
        if len(gone) > max(25, in_roots // 2):            # a drive that is unplugged looks like everything was deleted
            if auto:
                if not self.sync_warned:
                    self.sync_warned = True
                    self.notify(f"{len(gone)} tracks seem to be missing from your folders. Nothing was removed; use “Sync with "
                                "disk” if they really are gone.", title="Sync paused")
                gone = []
            elif not messagebox.askyesno("Sync with disk", f"{len(gone)} tracks in the library are no longer in your folders. "
                                         "Remove them from the library (the files are not touched)?\n\nIf a drive or cloud "
                                         "folder is not connected, choose No.", icon="warning"):
                gone = []
        rows, tagged = box["rows"], box["tagged"]
        n_new = len([r for r in rows if r[0] in set(plan["new"])])
        n_changed = len(rows) - n_new
        if not (gone or moved or rows):
            if not auto:
                self.flash_status("The library already matches your folders" + (f" (could not read: {', '.join(bad)})" if bad else ""))
            return
        if gone:
            self.stop_if_playing(set(gone))
        if moved:
            crate.apply_moves(self.con, moved)
        if gone:
            self.con.executemany("DELETE FROM tracks WHERE path=?", [(g,) for g in gone])
            crate.forget_playlist_paths(self.con, gone)
            self.con.commit()
        if rows:
            self.upsert(rows)
        if tagged:
            self.con.executemany("UPDATE tracks SET lufs=?, true_peak=? WHERE path=? AND lufs IS NULL", tagged)
            self.con.commit()
        self.sub_cache.clear()
        self.reload()
        parts = [f"{n} {w}" for n, w in ((n_new, "added"), (len(gone), "removed"), (len(moved), "moved or renamed"),
                                         (n_changed, "updated")) if n]
        self.notify("Library synced with your folders: " + ", ".join(parts) + ".", title="Changes found") if auto \
            else self.flash_status("Synced with your folders: " + ", ".join(parts) + ".")

    # ------------------------------------------------------------- empty folders
    def on_empty_folders(self):
        roots = crate.scan_roots() or list(self.roots)
        if not roots:
            messagebox.showinfo("Empty folders", "Scan a folder first; this looks inside the folders you have scanned.")
            return

        def work(say):
            say("Looking for empty folders…")
            return crate.find_empty_folders(roots)

        self.run_bg(work, self.show_empty_folders)

    def show_empty_folders(self, found):
        if not found:
            self.status.set("No empty folders found")
            messagebox.showinfo("Empty folders", "There are no empty folders inside your scanned folders.")
            return
        win = self.new_toplevel()
        win.title("Empty folders")
        fit_window(win, 900, 560)
        win.transient(self)
        win.grab_set()
        ttk.Label(win, padding=8, justify="left", text=(
            "These folders contain no files at all (only other empty folders, if anything). Folders holding any file, even "
            "a hidden one like Thumbs.db, are never listed.\nSelect the ones to delete. Deleting is permanent, but there is "
            "nothing inside them to lose.")).pack(anchor="w")
        frame, tv = scrolled_tree(win, ["folder", "inside", "where"], name="empty_folders", show="headings", selectmode="extended")
        for c, t, w in (("folder", "Folder", 220), ("inside", "Empty folders inside", 130), ("where", "Location", 520)):
            tv.heading(c, text=t)
            tv.column(c, width=w)
        frame.pack(fill="both", expand=True, padx=8)
        items = {}
        for i, (p, n) in enumerate(found):
            pure = crate._pure(p)
            tv.insert("", "end", iid=str(i), values=(pure.name or p, n or "", str(pure.parent)))
            items[str(i)] = p
        tv.selection_set(list(items))
        count = tk.StringVar()
        btns = ttk.Frame(win, padding=8)
        btns.pack(side="bottom", fill="x")
        ttk.Label(btns, textvariable=count).pack(side="left")

        def update(*_):
            count.set(f"{len(tv.selection())} of {len(items)} selected")

        tv.bind("<<TreeviewSelect>>", update)
        update()

        def show():
            sel = tv.selection()
            if sel:
                open_path(crate._pure(items[sel[0]]).parent)

        def delete():
            sel = list(tv.selection())
            if not sel:
                return
            if not messagebox.askyesno("Empty folders", f"Delete {len(sel)} empty folder(s)?", parent=win, icon="warning"):
                return
            done, failed = 0, []
            for iid in sel:
                try:
                    crate.remove_empty_tree(items[iid])
                    done += 1
                    tv.delete(iid)
                    del items[iid]
                except OSError as e:
                    failed.append(f"{items[iid]}: {e}")
            self.sub_cache.clear()
            self.refresh_folders(rescan=True)
            self.status.set(f"Deleted {done} empty folder(s)")
            update()
            if failed:
                messagebox.showwarning("Empty folders", "Some could not be deleted (a file may have appeared, or Windows "
                                       "is using the folder):\n\n" + "\n".join(failed[:8]), parent=win)
            if not items:
                win.destroy()

        ttk.Button(btns, text="Close", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="Delete selected folders", command=delete).pack(side="right", padx=6)
        ttk.Button(btns, text="Select all", command=lambda: (tv.selection_set(list(items)), update())).pack(side="right")
        ttk.Button(btns, text="Show in file explorer", command=show).pack(side="right", padx=6)

    def on_loudness(self, only_selected=False):
        if only_selected:
            paths = [r["path"] for r in self.selected()]
        else:
            paths = [r["path"] for r in self.rows if r["lufs"] is None]
        if not paths and self.rows and not only_selected:
            if messagebox.askyesno("Loudness", f"All {len(self.rows)} tracks are already measured.\n\nMeasure them all again?"):
                paths = [r["path"] for r in self.rows]
        if not paths:
            if not self.rows:
                messagebox.showinfo("Loudness", "Nothing to measure. Scan a folder first.")
            return
        if not crate.can_decode():
            messagebox.showerror("Can't read audio", "Measuring loudness needs the app's audio reader.\n\n" + AUDIO_MISSING)
            return

        save_tags = bool(crate.load_settings().get("loudness_to_tags", False))
        tag_fail = []

        def measure_and_tag(path):
            res = crate.measure(path)
            if save_tags and res[1] is not None and crate.can_tag_loudness(path):
                try:
                    crate.write_loudness_tags(path, res[1], res[2])
                except Exception as e:
                    tag_fail.append((path, f"{type(e).__name__}: {e}"))
            return res

        def work(say):
            out = []
            with ThreadPoolExecutor(4) as ex:
                futs = [ex.submit(measure_and_tag, p) for p in paths]
                for n, fu in enumerate(futs, 1):
                    if self.cancel_evt.is_set():
                        for f in futs:
                            f.cancel()                      # the few already running finish; the rest never start
                        break
                    out.append(fu.result())
                    if n % 5 == 0:
                        say(f"Measuring loudness… {n}/{len(paths)}")
            return out

        def done(res):
            good = [(l, tp, p) for p, l, tp in res if l is not None]      # a failed measurement never erases an old value
            self.con.executemany("UPDATE tracks SET lufs=?, true_peak=? WHERE path=?", good)
            self.con.commit()
            self.reload()
            self.status.set(f"Measured {len(good)} of {len(res)} tracks" + (" (cancelled)" if self.cancel_evt.is_set() else "")
                            + (f"; saved in the file tags" if save_tags and not tag_fail else "")
                            + (f"; {len(tag_fail)} files could not be tagged" if tag_fail else "")
                            + (f"; {len(res) - len(good)} could not be measured" if len(good) < len(res) else ""))
            if tag_fail:
                self.log_lines([f"Loudness tags not written for {Path(p).name}: {why}" for p, why in tag_fail])

        self.run_bg(work, done, cancellable=True)

    def on_spectrum(self, only_selected=False):
        if only_selected:
            rows = self.selected()
        else:
            rows = [r for r in self.rows if r["freq_high"] is None]
        if not rows and self.rows and not only_selected:
            if messagebox.askyesno("Frequency range", f"All {len(self.rows)} tracks are already analyzed.\n\nAnalyze them all again?"):
                rows = list(self.rows)
        if not rows:
            if not self.rows:
                messagebox.showinfo("Frequency range", "Nothing to analyze. Scan a folder first.")
            return
        if not crate.can_decode():
            messagebox.showerror("Can't read audio", "Frequency analysis needs the app's audio reader.\n\n" + AUDIO_MISSING)
            return
        if not crate.numpy_available():
            messagebox.showerror("numpy not installed", "Frequency analysis needs the numpy package.\n\nInstall it with:\n    pip3 install numpy\n\nthen restart the app.")
            return
        info = [(r["path"], r["duration"], r["sample_rate"]) for r in rows]

        def work(say):
            out = []
            with ThreadPoolExecutor(4) as ex:
                futs = [ex.submit(crate.analyze_spectrum, p, d, sr) for p, d, sr in info]
                for n, fu in enumerate(futs, 1):
                    if self.cancel_evt.is_set():
                        for f in futs:
                            f.cancel()
                        break
                    out.append(fu.result())
                    if n % 5 == 0:
                        say(f"Analyzing frequency range… {n}/{len(info)}")
            return out

        def done(res):
            good = [(lo, hi, p) for p, lo, hi, _ in res if hi is not None]     # a failed analysis never erases an old value
            self.con.executemany("UPDATE tracks SET freq_low=?, freq_high=? WHERE path=?", good)
            self.con.commit()
            self.reload()
            self.status.set(f"Analyzed {len(good)} of {len(res)} tracks" + (" (cancelled)" if self.cancel_evt.is_set() else "")
                            + (f"; {len(res) - len(good)} could not be analyzed" if len(good) < len(res) else ""))

        self.run_bg(work, done, cancellable=True)

    def on_review(self, only_selected=False):
        """Open Review mode on the selected tracks, or else on what the table shows that has not been reviewed yet."""
        if self.__dict__.get("review_win") is not None:
            try:
                self.review_win.win.lift()
                return
            except tk.TclError:
                self.review_win = None
        if not Player.available():
            messagebox.showerror("Can't play audio", "Review mode plays each track, and playback could not start: no "
                                 "sound output was found, or a part of the app is missing.\n\n" + AUDIO_MISSING)
            return
        sel = self.selected()
        if only_selected or len(sel) > 1:
            rows, label = sel, "the selected tracks"
        else:
            rows = [r for r in self.view if not (r["reviewed"] or 0)]
            label = "the tracks in the table that you have not reviewed"
            if not rows and self.view:
                if not messagebox.askyesno("Review", f"Every track in the table has been reviewed.\n\nGo through all {len(self.view)} again?"):
                    return
                rows = list(self.view)
        if not rows:
            messagebox.showinfo("Review", "There is nothing to review. Scan a folder first, or clear the search and filters.")
            return
        if not crate.load_settings().get("review_ack"):
            if not messagebox.askokcancel(
                    "Review mode",
                    "In Review mode the tags you change are written into the files, and files are moved, the moment you press Keep & file. "
                    "There is no extra question each time. “Undo last” reverses the last step, and rejected tracks go to a Rejected folder "
                    "rather than being deleted.\n\nClose Serato and Rekordbox first, and keep a backup.\n\n"
                    f"Review {len(rows)} track(s) from {label}?"):
                return
            crate.save_setting("review_ack", True)
        self.review_win = ReviewWindow(self, [r["path"] for r in rows])

    def on_loudness_to_tags(self):
        """Write the loudness already measured into the files' tags (for tracks measured before this was turned on)."""
        rows = [r for r in self.rows if r["lufs"] is not None and crate.can_tag_loudness(r["path"])]
        if not rows:
            messagebox.showinfo("Save loudness in tags", "No measured tracks to save. Use Tools → Measure loudness first.")
            return
        if not messagebox.askyesno(
                "Save loudness in tags",
                f"Write the measured loudness of {len(rows)} track(s) into their tags?\n\nIt adds LUFS, true peak and standard "
                "ReplayGain tags. The audio is not changed. Rescanning a folder then brings the loudness back by itself."):
            return

        def work(say):
            bad = []
            for n, r in enumerate(rows, 1):
                if self.cancel_evt.is_set():
                    break
                try:
                    crate.write_loudness_tags(r["path"], r["lufs"], r["true_peak"])
                except Exception as e:
                    bad.append((r["path"], f"{type(e).__name__}: {e}"))
                if n % 25 == 0:
                    say(f"Saving loudness in tags… {n}/{len(rows)}")
            return bad

        def done(bad):
            self.flash_status(f"Saved loudness in the tags of {len(rows) - len(bad)} tracks" + (f"; {len(bad)} failed (see the log)" if bad else ""))
            if bad:
                self.log_lines([f"Loudness tags not written for {Path(p).name}: {why}" for p, why in bad])

        self.run_bg(work, done, cancellable=True)

    def on_content(self, only_selected=False):
        sel = self.selected()
        if only_selected or sel:
            targets = sel
        else:
            targets = [r for r in self.rows
                       if r["content"] is None or r["content_src"] == "lookup failed"]
        if not targets:
            self.notify("Nothing to check: every track has already been checked.", "Explicit content", 6000)
            return
        if not messagebox.askyesno(
                "Check explicit content",
                f"Check {len(targets)} track(s)?\n\n"
                "Tracks labeled Clean, Explicit or Radio Edit (in the title, file name or an advisory tag) "
                "are classified from the label. For the rest, the app reads lyrics stored in the file or "
                "looks them up on lrclib.net using the artist and title (internet needed), then scans them "
                "for explicit words. Lyrics are not saved, only the word counts.\n\n"
                "Keep in mind: lyrics describe the song, not your particular file, so an unlabeled clean "
                "edit will still read as explicit."):
            return

        def work(say):
            out = []
            with ThreadPoolExecutor(3) as ex:
                futs = [ex.submit(crate.analyze_content, r["path"], r["artist"], r["title"],
                                  r["album"], r["duration"]) for r in targets]
                for n, (r, fu) in enumerate(zip(targets, futs), 1):
                    if self.cancel_evt.is_set():
                        for f in futs:
                            f.cancel()
                        break
                    out.append((*fu.result(), r["path"]))
                    if n % 5 == 0 or n == len(targets):
                        say(f"Checking content… {n}/{len(targets)}")
            return out

        def done(res):
            c = Counter(x[0] for x in res)
            self.flash_status(f"Checked {len(res)}: {c['Explicit']} explicit, {c['Clean']} clean, {c['Unknown']} unknown (review them, then save)"
                              + (" (cancelled)" if self.cancel_evt.is_set() else ""))
            self.content_preview(res, "Explicit content found: preview",
                                 "This is what the lyrics check found. Nothing is saved until you press “Confirm and save” at the bottom right. Select tracks to change "
                                 "their result, or to leave them as they were.")
            failed = sum(1 for x in res if x[1] == "lookup failed")
            if failed:
                self.notify(f"{failed} track(s) could not be looked up (no internet, or lrclib.net didn't respond). "
                            "They are marked Unknown and will be retried the next time you run Tools → Check explicit content "
                            "with nothing selected.", "Lookups failed", 15000)

        self.run_bg(work, done, cancellable=True)

    def on_verify(self):
        targets = self.selected()
        if not targets:
            return
        try:
            import faster_whisper  # noqa: F401
        except ImportError:
            messagebox.showerror(
                "Speech recognition not installed",
                ("Verifying uses a speech-recognition add-on that is not included in this download. It is "
                 "available when you run the app from Python (see README.md)."
                 if crate.is_frozen() else
                 "Verifying uses a speech-recognition model that runs on your PC.\n\n"
                 "Install it once with:\n\n    pip install faster-whisper\n\nthen restart the app."))
            return
        if not messagebox.askyesno(
                "Verify with audio transcription",
                f"Listen to {len(targets)} track(s) and check them for explicit words?\n\n"
                + ("The speech model is built in, so this works offline. " if crate.bundled_whisper(crate.whisper_model_name()) else
                   "The first run downloads a speech model, so you need internet once; after that it runs offline. ") +
                "Listening to a whole song takes very roughly 30 to 90 seconds on a typical "
                "PC, but with “Faster audio check” on (Setup menu) it first reads the song's online lyrics: a song with no "
                "flagged words (outside rap and hip hop) is marked Clean without listening, and for the rest it listens "
                "only to the parts the lyrics flag. Tracks are done one at a time, and Cancel keeps the ones already finished.\n\n"
                "This checks what is actually heard in your file, so it can confirm a “clean” edit really "
                "is clean. It is not perfect: loud music can hide words, and the model can mishear."):
            return

        use_lyrics = bool(crate.load_settings().get("verify_use_lyrics", True))

        def work(say):
            # A quick test first: if listening is broken, say so once, with the real reason, instead of failing every track.
            steps = crate.diagnose_whisper(say)
            if not all(ok for _, ok, _ in steps):
                return {"problem": steps}
            out, failed = [], []
            for n, r in enumerate(targets, 1):
                if self.cancel_evt.is_set():
                    break
                say(f"Verifying {n}/{len(targets)}: {r['artist'] or ''} - {r['title'] or Path(r['path']).name}")
                try:
                    res = crate.verify_fast(r["path"], r["artist"] or "", r["title"] or "", r["album"] or "", r["duration"],
                                            r["genre"] or "", use_lyrics, lambda m, n=n: say(f"Verifying {n}/{len(targets)}: {m}"))
                except Exception as e:
                    failed.append((r, str(e) if isinstance(e, crate.AudioCheckError) else f"{type(e).__name__}: {e}"))
                    continue
                out.append((*res, r["path"]))
            return {"results": out, "failed": failed}

        def done(res):
            if "problem" in res:
                self.status.set("The audio check could not run")
                self.show_whisper_report(res["problem"], "Listening to tracks is not working yet, so nothing was changed. "
                                         "The step that failed, and what to do about it, is below.")
                return
            out, failed = res["results"], res["failed"]
            had = {r["path"]: r["content"] for r in targets}
            was_audio = {r["path"]: str(r["content_src"] or "").startswith("audio") for r in targets}
            # "Unknown" (too few words, or not English) tells us nothing new, so it never replaces Clean or Explicit,
            # except an earlier audio result: a careful re-check that now doubts it should not leave it standing
            keep = [x for x in out if x[0] == "Unknown" and had.get(x[-1]) in ("Clean", "Explicit")
                    and not (was_audio.get(x[-1]) and x[1] in ("audio (unsure)", "audio (vocals not heard)"))]
            update = [x for x in out if x not in keep]
            try:                          # every transcript in one file, for checking a result by eye
                tpath = os.path.join(crate.data_dir(), "audio_transcripts.txt")
                with open(tpath, "w", encoding="utf-8") as f:
                    for x in out:
                        f.write(f"==== {Path(x[-1]).name}  ->  {x[0]} ({x[1]})\n{getattr(crate, 'HEARD', {}).get(x[-1], '(listened to nothing: decided from the online lyrics)')}\n\n")
            except OSError:
                tpath = None
            if tpath:
                self.log_lines([f"Audio transcripts saved to {tpath}"])
            if update:                    # tracks that could not be checked keep exactly what they had
                self.content_preview(update, "Audio check: preview",
                                     "This is what listening to the audio found. Nothing is saved until you press “Confirm and save” at the bottom right. “How it was decided” "
                                     "says whether the song was listened to or only its lyrics were read. Double-click a row to play it.")
            c = Counter(x[0] for x in out)
            few = sum(1 for x in out if x[1] == "audio (few words heard)")
            note = " (cancelled)" if self.cancel_evt.is_set() else ""
            self.flash_status(f"Verified {len(out)}{note}: {c['Explicit']} explicit, "
                              f"{c['Clean']} clean, {c['Unknown']} unknown"
                              + (f" ({len(keep)} kept the Content they already had)" if keep else "")
                              + (f"; {len(failed)} could not be checked" if failed else ""))
            if failed:
                self.log_lines([f"Audio check failed for {Path(r['path']).name}: {why}" for r, why in failed])
                self.notify(f"{len(failed)} track(s) could not be checked. They were left exactly as they were.\n\n"
                            f"The first problem: {failed[0][1]}", "Some tracks could not be checked", 20000,
                            button=("Open the log", lambda: open_path(crate.log_path() if crate.log_path().exists() else crate.data_dir())))
            elif few and few * 2 >= len(out):
                self.notify(f"{few} of {len(out)} track(s) came back as “few words heard”. If those songs do have lyrics, the speech "
                            "model is probably too small to pick the words out of loud music.\n\nTry a larger one: Setup → Speech "
                            "model size… (Small is a good next step; it is slower and downloads about 480 MB once), then verify again.",
                            "Few words heard", 16000, button=("Speech model size…", self.on_whisper_model))

        self.run_bg(work, done, cancellable=True)

    def content_preview(self, entries, win_title, intro):
        """Review explicit-content results before they are saved. entries = [(content, source, hits, words, path)].
        Results can be changed to Clean or Explicit, or left out (the track keeps what it had)."""
        by_path = {r["path"]: r for r in self.rows}
        entries = [e for e in entries if e[-1] in by_path]
        if not entries:
            return
        win = self.new_toplevel()
        win.title(f"{win_title}  (build {crate.BUILD})")
        fit_window(win, 1250, 720)
        win.transient(self)
        win.grab_set()
        lab = ttk.Label(win, text=intro, padding=8, justify="left")
        lab.pack(anchor="w")
        wrap_to_window(win, lab)

        def close():
            self.stop_play()
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", close)
        # order: results that differ from what the track had come first, then Explicit, Unknown, Clean
        rank = {"Explicit": 1, "Unknown": 2, "Clean": 3}
        items = {}
        for e in sorted(entries, key=lambda e: (by_path[e[-1]]["content"] == e[0], rank.get(e[0], 4),
                                                 (by_path[e[-1]]["artist"] or "").lower())):
            items[str(len(items))] = list(e)
        cols = [("artist", "Artist", 150), ("title", "Title", 220), ("was", "Was", 80), ("now", "Now", 80),
                ("how", "How it was decided", 190), ("words", "Words found", 300), ("file", "File name", 240)]
        btns = ttk.Frame(win, padding=8)
        btns.pack(side="bottom", fill="x")
        play = ttk.LabelFrame(win, padding=6, text="Listen to check a result")
        play.pack(side="bottom", fill="x", padx=8, pady=4)
        frame, tv = scrolled_tree(win, [c[0] for c in cols], name="preview_content", show="headings", selectmode="extended")
        for c, text, w in cols:
            tv.heading(c, text=text)
        frame.pack(fill="both", expand=True, padx=8)
        sel_var, tally = tk.StringVar(), tk.StringVar()

        def vals(iid):
            content, src, hits, words, path = items[iid]
            r = by_path[path]
            how = SRC_SHORT.get(src, src or "")
            return (r["artist"] or "", r["title"] or "", r["content"] or "", content, how + (f" ({hits})" if hits else ""),
                    str(words or ""), Path(path).name)

        for iid in items:
            tv.insert("", "end", iid=iid, values=vals(iid))
        autosize(tv, [c[0] for c in cols], [vals(i) for i in items], caps={"file": 480, "words": 520, "how": 300},
                 base={c[0]: c[2] for c in cols})

        def selected_items():
            return [i for i in tv.selection() if i in items]

        def update_labels(_=None):
            c = Counter(v[0] for v in items.values())
            sel_var.set(f"{len(selected_items())} of {len(items)} selected")
            tally.set(f"Will save: {c['Explicit']} explicit, {c['Clean']} clean, {c['Unknown']} unknown")

        def current_row():
            sel = selected_items()
            return by_path[items[sel[0]][-1]] if sel else None

        self.audition_bar(play, current_row).pack(fill="x")
        hf = ttk.Frame(play)
        hf.pack(fill="x", pady=(6, 0))
        heard = tk.Text(hf, height=8, wrap="word", bg=P["surface"], fg=P["text"], insertbackground=P["text"],
                        selectbackground=P["accent"], relief="flat", highlightthickness=1, highlightbackground=P["border"])
        hsb = ttk.Scrollbar(hf, orient="vertical", command=heard.yview)
        heard.configure(yscrollcommand=hsb.set)
        hsb.pack(side="right", fill="y")
        heard.pack(side="left", fill="x", expand=True)
        heard.configure(state="disabled")

        def show_heard(_=None):
            try:
                sel = selected_items()
                if len(sel) == 1:
                    path = items[sel[0]][-1]
                    src = str(items[sel[0]][1] or "")
                    text = (getattr(crate, "HEARD", {}).get(path)
                            or ("Not listened to: this result came from the online lyrics." if "lyrics" in src
                                else "No transcript was kept for this track. (Build " + str(getattr(crate, "BUILD", "?")) + ")"))
                else:
                    text = "Click one track in the list above to see what the speech model heard in it."
            except Exception as e:                       # show the problem instead of an empty box
                text = f"Could not show the transcript: {type(e).__name__}: {e}"
            heard.configure(state="normal")
            heard.delete("1.0", "end")
            heard.insert("1.0", text)
            heard.configure(state="disabled")

        heard_file = os.path.join(crate.data_dir(), "what_was_heard.txt")

        def heard_text():
            text = heard.get("1.0", "end").strip()
            sel = selected_items()
            if len(sel) == 1:
                r = by_path[items[sel[0]][-1]]
                text = f"{r['artist'] or ''} - {r['title'] or ''}\n{text}"
            return text

        def copy_heard():
            text = heard_text()
            if not selected_items():
                messagebox.showinfo("What was heard", "Click one track in the list first.", parent=win)
                return
            try:
                with open(heard_file, "w", encoding="utf-8") as f:
                    f.write(text)
            except OSError:
                pass
            self.clipboard_clear()
            self.clipboard_append(text)
            self.update()                      # hand the text to Windows now, so it can be pasted
            self.flash_status(f"Copied {len(text)} characters (also saved as what_was_heard.txt in the app's data folder)")

        bh = ttk.Frame(play)
        bh.pack(anchor="w", pady=(4, 0))
        ttk.Button(bh, text="Copy what was heard", command=copy_heard).pack(side="left")
        ttk.Button(bh, text="Open as a text file", command=lambda: (copy_heard(), open_path(heard_file))).pack(side="left", padx=6)
        tv.bind("<<TreeviewSelect>>", lambda e: (update_labels(), show_heard()))
        tv.bind("<Double-1>", lambda e: (current_row() is not None) and self.play_row(current_row()), add="+")

        def mark(value):
            for iid in selected_items():
                it = items[iid]
                if it[0] != value:
                    it[0], it[1], it[3] = value, "manual", "set by you"
                tv.item(iid, values=vals(iid))
            update_labels()

        def skip():
            for iid in selected_items():
                items.pop(iid, None)
                tv.delete(iid)
            update_labels()

        def select_changed():
            tv.selection_set([i for i, v in items.items() if by_path[v[-1]]["content"] != v[0]])

        def save():
            rows = [tuple(v) for v in items.values()]
            if not rows:
                messagebox.showinfo(win_title, "Nothing to save: every row was left out.")
                return
            close()
            self.con.executemany(
                "UPDATE tracks SET content=?, content_src=?, explicit_hits=?, explicit_words=? WHERE path=?", rows)
            self.con.commit()
            self.reload()
            c = Counter(x[0] for x in rows)
            self.flash_status(f"Saved {len(rows)}: {c['Explicit']} explicit, {c['Clean']} clean, {c['Unknown']} unknown")

        top_row, bottom_row = ttk.Frame(btns), ttk.Frame(btns)
        top_row.pack(fill="x")
        bottom_row.pack(fill="x", pady=(8, 0))
        # the confirm buttons go in first and on the right, so a narrow window can never push them out of sight
        ttk.Button(bottom_row, text="Confirm and save", style="Accent.TButton", command=save).pack(side="right")
        ttk.Button(bottom_row, text="Cancel (save nothing)", command=close).pack(side="right", padx=8)
        ttk.Label(bottom_row, textvariable=tally).pack(side="left")
        ttk.Label(top_row, textvariable=sel_var).pack(side="left")
        ttk.Button(top_row, text="Mark Clean", command=lambda: mark("Clean")).pack(side="left", padx=(12, 4))
        ttk.Button(top_row, text="Mark Explicit", command=lambda: mark("Explicit")).pack(side="left", padx=4)
        ttk.Button(top_row, text="Leave out", command=skip).pack(side="left", padx=4)
        ttk.Button(top_row, text="Select the ones that changed", command=select_changed).pack(side="left", padx=4)
        ttk.Button(top_row, text="Select all", command=lambda: tv.selection_set(tv.get_children())).pack(side="left", padx=4)
        update_labels()

    # ---- messages that go away by themselves
    def notify(self, text, title="", ms=10000, button=None):
        """A message that closes itself: a small panel in the corner of the window, in the current theme's colours. Click it
        to dismiss it sooner; point at it to keep it while you read. button=(label, command) adds one action, such as
        'Open the log'. There is only ever one: a new message replaces the old one."""
        self.close_notice()
        self.notice_log = (self.__dict__.get("notice_log", []) + [(time.time(), title, text)])[-30:]
        if self.__dict__.get("review_win") is not None:      # a pop-up would pull the main window in front of Review
            self.status.set(text)
            return
        win = tk.Toplevel(self)
        win.transient(self)
        if sys.platform != "darwin":
            win.overrideredirect(True)                       # no title bar and no focus stolen; macOS keeps its normal window
        win.configure(bg=P["accent"])                        # a thin border in the theme's accent colour
        box = tk.Frame(win, bg=P["surface"])
        box.pack(padx=2, pady=2)
        widgets = [win, box]
        if title:
            widgets.append(tk.Label(box, text=title, bg=P["surface"], fg=P["text"], font=ui_font(10, "bold"),
                                    anchor="w", justify="left"))
            widgets[-1].pack(fill="x", padx=14, pady=(10, 0))
        body = tk.Label(box, text=text, bg=P["surface"], fg=P["text"], anchor="w", justify="left", wraplength=int(380 * UI_SCALE))
        body.pack(fill="x", padx=14, pady=(4 if title else 10, 6))
        widgets.append(body)
        row = tk.Frame(box, bg=P["surface"])
        row.pack(fill="x", padx=14, pady=(0, 10))
        widgets.append(row)
        if button:
            ttk.Button(row, text=button[0], command=lambda: (self.close_notice(), button[1]())).pack(side="left", padx=(0, 10))
        hint = tk.Label(row, text="Closes by itself. Click to dismiss.", bg=P["surface"], fg=P["muted"], anchor="w")
        hint.pack(side="left")
        widgets.append(hint)
        for w in widgets:
            w.bind("<Button-1>", lambda e: self.close_notice())
        win.bind("<Enter>", lambda e: self.hold_notice())
        win.bind("<Leave>", lambda e: self.start_notice_timer(3000))
        win.update_idletasks()
        w, h = win.winfo_reqwidth() or 0, win.winfo_reqheight() or 0
        x = (self.winfo_rootx() or 0) + max(0, (self.winfo_width() or 0) - w - 24)
        y = (self.winfo_rooty() or 0) + max(0, (self.winfo_height() or 0) - h - 72)         # above the player bar
        win.geometry(f"+{x}+{y}")
        self.notice = win
        self.start_notice_timer(ms)

    def start_notice_timer(self, ms):
        self.hold_notice()
        if "notice" in self.__dict__:
            self.notice_job = self.after(ms, self.close_notice)

    def hold_notice(self):
        job = self.__dict__.pop("notice_job", None)
        if job is not None:
            self.after_cancel(job)

    def close_notice(self):
        self.hold_notice()
        win = self.__dict__.pop("notice", None)
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass

    def flash_status(self, text, ms=20000):
        """Show a result in the status line for a while, then go back to 'Ready' (unless something newer has replaced it)."""
        self.status.set(text)
        self.after(ms, lambda: self.status.set("Ready") if self.status.get() == text else None)

    def log_lines(self, lines):
        try:
            with open(crate.log_path(), "a", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
        except OSError:
            pass

    def show_whisper_report(self, steps, intro):
        """Show the result of the speech-recognition check, step by step, with advice for the one that failed."""
        win = self.new_toplevel()
        win.title("Speech recognition check")
        win.transient(self)
        win.grab_set()
        body = "\n\n".join(f"{'✓' if ok else '✗'}  {name}\n      " + detail.replace("\n", "\n      ") for name, ok, detail in steps)
        wrap = int(640 * UI_SCALE)
        ttk.Label(win, text=intro, justify="left", padding=(12, 12, 12, 4), wraplength=wrap).pack(anchor="w")
        ttk.Label(win, text=body, justify="left", padding=12, wraplength=wrap).pack(anchor="w")

        def copy():
            self.clipboard_clear()
            self.clipboard_append(intro + "\n\n" + body)

        btns = ttk.Frame(win, padding=12)
        btns.pack(fill="x")
        ttk.Button(btns, text="Copy this report", command=copy).pack(side="left")
        ttk.Button(btns, text="Close", command=win.destroy, style="Accent.TButton").pack(side="right")
        win.bind("<Escape>", lambda e: win.destroy())

    def on_whisper_model(self):
        """Setup > Speech model size: a larger model hears more of the words in music, at the cost of time."""
        win = self.new_toplevel()
        win.title("Speech model size")
        win.transient(self)
        win.grab_set()
        body = ttk.Frame(win, padding=16)
        body.pack(fill="both", expand=True)
        wrap = int(560 * UI_SCALE)
        ttk.Label(body, justify="left", wraplength=wrap,
                  text="“Verify with audio transcription” listens to a track and writes down the words it hears, to check for "
                       "explicit language. Words sung or rapped over loud music are hard to pick out, and a larger model hears more "
                       "of them, but it is slower and downloads once (the first time you use it). If many tracks come back "
                       "“few words heard” although they have lyrics, try Small.").pack(anchor="w")
        var = tk.StringVar(value=crate.whisper_model_name())
        for name, text in WHISPER_CHOICES:
            ttk.Radiobutton(body, text=text, value=name, variable=var).pack(anchor="w", pady=(6, 0))
        note = tk.StringVar()
        ttk.Label(body, textvariable=note, style="Muted.TLabel", wraplength=wrap, justify="left").pack(anchor="w", pady=(10, 0))

        def use():
            crate.save_setting("whisper_model", var.get())
            note.set(f"Saved: {var.get()}. It is used the next time you verify tracks.")
            self.status.set(f"Speech model: {var.get()}")

        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=(14, 0))
        ttk.Button(btns, text="Close", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="Use this size", style="Accent.TButton", command=use).pack(side="right", padx=6)
        win.bind("<Escape>", lambda e: win.destroy())

    def on_whisper_test(self):
        """Setup > Test audio transcription: check every step of listening to a track, on a short test sound."""
        def done(steps):
            good = all(ok for _, ok, _ in steps)
            self.status.set("Speech recognition works" if good else "Speech recognition is not working yet")
            self.show_whisper_report(steps, "Everything needed to listen to your tracks works, so “Verify with audio transcription” should run."
                                     if good else "Listening to tracks does not work yet. The step that failed, and what to do about it, is below.")

        self.run_bg(lambda say: crate.diagnose_whisper(say), done)

    def on_dupes(self):
        rows = list(self.rows)

        def work(say):
            say("Looking for duplicates (hashing same-size files)…")
            return crate.find_dupe_groups(rows)

        def done(groups):
            self.show_dupes(groups)
            self.nb.select(self.dupe_tab)
            self.status.set("Ready")

        self.run_bg(work, done)

    # -------------------------------------------------------- duplicates
    def show_dupes(self, groups):
        self.dtree.delete(*self.dtree.get_children())
        self.dupe_status, self.dupe_notes = {}, {}
        self.dupe_kinds = [kind for kind, _ in groups]
        for gi, (kind, g) in enumerate(groups):
            parent = f"g{gi}"
            self.dtree.insert("", "end", iid=parent, text=kind, open=True)
            for ri, r in enumerate(g):
                iid = f"g{gi}_{ri}"
                status = "keep" if ri == 0 else "extra"            # the best copy is suggested as the keeper
                self.dupe_status[iid] = (r, status)
                self.dtree.insert(parent, "end", iid=iid, text=status.upper(), tags=(status,), values=self.fmt(r))
        self.fit_dupe_columns()
        self.dinfo.set("Green = keep, orange = will be moved. The best copy is suggested as the keeper. Right-click a track "
                       "(or press Space) to unmark it, keep only the ones you pick, or move or delete just those. "
                       "Matches are by name, artist and length; clean and explicit versions, remixes, covers and "
                       "different artists are kept apart. Skim each group before moving anything.")
        self.refresh_dupe_info()
        self.pet_note_dupes(groups)

    def fit_dupe_columns(self, force=False):
        if force:
            self.dtree.forget_widths()
        rows = [self.fmt(r) for r, _ in self.dupe_status.values()]
        if rows:
            autosize(self.dtree, [c[0] for c in COLS], rows,
                     caps={"path": 1100, "title": 520, "artist": 320, "genre": 200, "content": 280},
                     base={c[0]: c[2] for c in COLS})
        f = tkfont.nametofont("TkDefaultFont")                    # the first column also shows each group's description
        wanted = max([f.measure(k) for k in self.dupe_kinds] + [0]) + int(70 * UI_SCALE)
        fix_width(self.dtree, "#0", max(260 * UI_SCALE, min(wanted, 600 * UI_SCALE)), scaled=True)
        if force:
            self.dtree.remember_widths()

    def refresh_dupe_info(self):
        total = len(self.dupe_status)
        extras = sum(1 for _, st in self.dupe_status.values() if st == "extra")
        self.dcount.set(f"{extras} of {total} tracks marked to move" if total else "")

    # ---- what is selected
    def dupe_targets(self):
        """Track rows selected in the duplicates table (a selected group heading means all of its tracks)."""
        out, seen = [], set()
        for iid in self.dtree.selection():
            for k in ([iid] if iid in self.dupe_status else self.dtree.get_children(iid)):
                if k in self.dupe_status and k not in seen:
                    seen.add(k)
                    out.append(k)
        return out

    def dupe_groups(self, iids):
        """The groups (heading ids) that these tracks belong to, in order."""
        out = []
        for iid in iids:
            p = self.dtree.parent(iid)
            if p and p not in out:
                out.append(p)
        return out

    def on_dupe_select(self, _=None):
        iids = self.dupe_targets()
        rows = [self.dupe_status[i][0] for i in iids]
        self.dinitial = {}
        for k, e in self.dfields.items():                       # one track selected: show its tags for editing
            e.delete(0, "end")
            if len(rows) == 1 and k in rows[0].keys():
                v = rows[0][k] or ""
                if k == "bpm":
                    v = fmt_bpm_edit(v)
                e.insert(0, v)
                self.dinitial[k] = str(v).strip()
        if not rows:
            self.dpath.set("")
            return
        path = rows[0]["path"]
        self.dpath.set(f"{len(rows)} selected   ·   {path}" if len(rows) > 1 else path)

    def on_dupe_double(self, e):
        iid = self.dtree.identify_row(e.y)
        if iid in self.dupe_status:
            self.play_row(self.dupe_status[iid][0])

    def dupe_popup(self, e):
        iid = self.dtree.identify_row(e.y)
        if not iid:
            return
        if iid not in self.dtree.selection():
            self.dtree.selection_set(iid)
        try:
            self.dmenu.tk_popup(e.x_root, e.y_root)
        finally:
            self.dmenu.grab_release()

    def on_dupe_play(self):
        iids = self.dupe_targets()
        if iids:
            self.play_row(self.dupe_status[iids[0]][0])

    def on_dupe_show(self):
        iids = self.dupe_targets()
        if iids:
            self.show_in_folder(self.dupe_status[iids[0]][0]["path"])

    # ---- marking tracks as keep / extra
    def set_status(self, iid, status, note=""):
        """Mark a track KEEP or EXTRA. A note (such as the result of the audio check) is shown beside it; any manual
        change clears the note."""
        row = self.dupe_status[iid][0]
        self.dupe_status[iid] = (row, status)
        if note:
            self.dupe_notes[iid] = note
        else:
            self.dupe_notes.pop(iid, None)
        self.dtree.item(iid, text=status.upper() + (f"   ·   {note}" if note else ""), tags=(status,))

    def on_mark(self, status):
        for iid in self.dupe_targets():
            self.set_status(iid, status)
        self.refresh_dupe_info()

    def on_toggle_extra(self, _=None):
        for iid in self.dupe_targets():
            self.set_status(iid, "keep" if self.dupe_status[iid][1] == "extra" else "extra")
        self.refresh_dupe_info()
        return "break"

    def on_keep_only(self):
        targets = self.dupe_targets()
        for parent in self.dupe_groups(targets):
            chosen = {i for i in targets if self.dtree.parent(i) == parent}
            for sib in self.dtree.get_children(parent):
                self.set_status(sib, "keep" if sib in chosen else "extra")
        self.refresh_dupe_info()

    def on_keep_group(self):
        for parent in self.dupe_groups(self.dupe_targets()):
            for sib in self.dtree.get_children(parent):
                self.set_status(sib, "keep")
        self.refresh_dupe_info()

    def on_reset_group(self):
        for parent in self.dupe_groups(self.dupe_targets()):
            for n, sib in enumerate(self.dtree.get_children(parent)):
                self.set_status(sib, "keep" if n == 0 else "extra")      # children are listed best copy first
        self.refresh_dupe_info()

    def on_select_extras(self):
        extras = [i for i, (_, st) in self.dupe_status.items() if st == "extra"]
        self.dtree.selection_set(extras)

    # ---- editing tags and file names from the duplicates table
    def on_dupe_apply_tags(self):
        rows = [self.dupe_status[i][0] for i in self.dupe_targets()]
        changes = edit_changes(self.dfields, self.dinitial)                     # only what you actually changed
        if not rows or not changes:
            messagebox.showinfo("Nothing to do", "Select tracks and change at least one field. (With several tracks "
                                "selected an empty box means “leave it”; to clear a tag, select one track and empty its box.)")
            return
        self.write_tag_changes(rows, changes)

    def on_dupe_rename(self):
        rows = [self.dupe_status[i][0] for i in self.dupe_targets()]
        if not rows:
            return
        if len(rows) == 1:
            self.rename_single(rows[0])
        else:
            self.rename_from_tags(rows)

    def on_dupe_edit_tags(self):
        self.dfields["artist"].focus_set()

    def sync_dupes(self):
        """After tags, names or locations changed (anywhere in the app), bring the Duplicates table up to date:
        re-read every row from the library, follow renamed or moved files, and drop tracks that are gone."""
        moves, self.path_moves = self.path_moves, {}
        if not self.dupe_status:
            return
        by_path = {r["path"]: r for r in self.rows}
        gone = []
        for iid, (old, status) in list(self.dupe_status.items()):
            new = by_path.get(moves.get(old["path"], old["path"]))
            if new is None:
                gone.append(iid)
                continue
            self.dupe_status[iid] = (new, status)
            self.dtree.item(iid, values=self.fmt(new))
        if gone:
            self.remove_dupe_rows(gone)
        self.refresh_dupe_info()
        self.on_dupe_select()

    # ---- listening: is it the same RECORDING?
    def on_audio_check(self):
        """Listen to the files in the duplicate groups (the groups you selected, or all) and compare each with the
        copy being kept. Names and lengths can match for two different recordings (a re-recording such as
        “Taylor's Version”, or two remixes by different people); the sound itself tells them apart."""
        groups = self.dupe_groups(self.dupe_targets()) or list(self.dtree.get_children())
        groups = [g for g in groups if len(self.dtree.get_children(g)) >= 2]
        if not groups:
            messagebox.showinfo("Check audio", "There are no duplicate groups to check. Choose Tools → Find duplicates first.")
            return
        if not crate.find_fpcalc():
            self.explain_fpcalc()
            return
        jobs = []
        for g in groups:
            kids = list(self.dtree.get_children(g))
            keeper = next((k for k in kids if self.dupe_status[k][1] == "keep"), kids[0])
            jobs.append((keeper, [k for k in kids if k != keeper]))
        path = lambda iid: self.dupe_status[iid][0]["path"]
        paths = sorted({path(k) for keeper, others in jobs for k in [keeper, *others]})
        have = crate.cached_fingerprints(self.con, paths)
        todo = len([p for p in paths if p not in have])
        if todo > 12 and not messagebox.askyesno(
                "Check audio",
                f"Listen to {todo} file(s) in {len(groups)} group(s)?\n\nThis takes about a second per file, runs in the "
                "background, and you can Cancel at any time. What is done is remembered, so checking again is quick.\n\n"
                "Each copy is compared with the one marked KEEP. A copy that is a different recording is marked KEEP "
                "too, so it will not be moved by mistake."):
            return

        def work(say):
            new, errors = crate.audio_fingerprints(paths, have, progress=lambda n, t: say(f"Listening to file {n} of {t}…"),
                                                   stop=self.cancel_evt)
            fps, sims = {**have, **new}, {}
            for keeper, others in jobs:
                for o in others:
                    a, b = fps.get(path(keeper)), fps.get(path(o))
                    sims[o] = crate.fp_similarity(a, b) if a and b else None
            return new, errors, sims

        def done(res):
            new, errors, sims = res
            crate.store_fingerprints(self.con, new)
            counts = Counter()
            for iid, sim in sims.items():
                if iid not in self.dupe_status:
                    continue
                status = self.dupe_status[iid][1]
                if sim is None:
                    counts["unread"] += 1
                    self.set_status(iid, status, "could not hear this one" if path(iid) in errors else "not checked")
                    continue
                verdict, pct = crate.audio_verdict(sim), round(sim * 100)
                counts[verdict] += 1
                if verdict == "same":
                    self.set_status(iid, status, f"same recording ({pct}%)")
                elif verdict == "similar":
                    self.set_status(iid, "keep", f"sounds similar, check by ear ({pct}%)")
                else:
                    self.set_status(iid, "keep", f"different recording ({pct}%)")
            self.refresh_dupe_info()
            bits = [f"{counts['same']} are the same recording (still marked as extras)",
                    f"{counts['different']} are different recordings (now marked KEEP)"]
            if counts["similar"]:
                bits.append(f"{counts['similar']} sound similar but not identical (now marked KEEP: listen and decide)")
            if counts["unread"]:
                bits.append(f"{counts['unread']} could not be checked")
            messagebox.showinfo("Check audio", "Compared each copy with the one you are keeping:\n\n• " + "\n• ".join(bits) +
                                "\n\nThe result is shown next to each track.")

        self.run_bg(work, done, cancellable=True)

    def explain_fpcalc(self):
        if messagebox.askyesno(
                "Check audio",
                "Listening to the files needs fpcalc (part of Chromaprint). It is built into the downloaded app, but was not "
                "found here (running from Python?).\n\nDownload it, unzip it, and put fpcalc on your PATH or in a folder named "
                "“tools” next to this program, then try again.\n\nOpen the download page now?"):
            webbrowser.open("https://acoustid.org/chromaprint")

    # ---- moving and deleting
    def groups_left_empty(self, iids):
        """How many groups would have no copy left if these tracks were moved or deleted."""
        gone, count = set(iids), 0
        for parent in self.dtree.get_children():
            kids = self.dtree.get_children(parent)
            if kids and all(k in gone for k in kids):
                count += 1
        return count

    def remove_dupe_rows(self, iids):
        """Drop tracks from the table after they were moved or deleted. A group left with fewer than two goes too."""
        parents = []
        for iid in iids:
            if iid in self.dupe_status:
                p = self.dtree.parent(iid)
                if p and p not in parents:
                    parents.append(p)
                del self.dupe_status[iid]
                self.dupe_notes.pop(iid, None)
                self.dtree.delete(iid)
        for p in parents:
            kids = self.dtree.get_children(p)
            if len(kids) < 2:
                for k in kids:
                    self.dupe_status.pop(k, None)
                self.dtree.delete(p)
        if not self.dupe_status:
            self.dinfo.set("All done. Choose Tools → Find duplicates again to re-check.")
        self.refresh_dupe_info()

    def move_dupe_tracks(self, iids):
        rows = [self.dupe_status[i][0] for i in iids]
        if not rows:
            messagebox.showinfo("Duplicates", "Nothing to move. Mark some tracks as extra, or select the ones to move.")
            return
        dest = filedialog.askdirectory(title="Choose a folder for these tracks (files are moved, not deleted)")
        if not dest:
            return
        empty = self.groups_left_empty(iids)
        warn = (f"\n\nWARNING: {empty} group(s) would have NO copy left in your library." if empty else "")
        if not messagebox.askyesno(
                "Move tracks",
                f"Move {len(rows)} file(s) to:\n{dest}\n\nBack up first, and keep the copy that has your cues and loops."
                + warn, icon="warning" if empty else "question"):
            return
        self.stop_if_playing({r["path"] for r in rows})
        moved, errors = [], []
        for iid in iids:
            r = self.dupe_status[iid][0]
            try:
                crate.move_to_quarantine(r["path"], dest)
                self.con.execute("DELETE FROM tracks WHERE path=?", (r["path"],))
                moved.append(iid)
            except Exception as e:
                errors.append(f"{Path(r['path']).name}: {e}")
        self.con.commit()
        self.remove_dupe_rows(moved)
        self.reload()
        self.status.set(f"Moved {len(moved)} file(s)")
        if errors:
            messagebox.showwarning("Some files failed", "\n".join(errors[:15]))

    def on_move_extras(self):
        self.move_dupe_tracks([i for i, (_, st) in self.dupe_status.items() if st == "extra"])

    def on_move_selected(self):
        self.move_dupe_tracks(self.dupe_targets())

    def on_dupe_delete(self, permanent):
        iids = self.dupe_targets()
        if not iids:
            return
        empty = self.groups_left_empty(iids)
        if empty and not messagebox.askyesno(
                "No copy left",
                f"{empty} group(s) would have NO copy left in your library. Continue?", icon="warning", default="no"):
            return
        paths = {i: self.dupe_status[i][0]["path"] for i in iids}
        gone = set(self.delete_tracks([self.dupe_status[i][0] for i in iids], permanent))
        self.remove_dupe_rows([i for i, p in paths.items() if p in gone])

    # ------------------------------------------------------------ folders
    def build_folder_box(self):
        box = ttk.Frame(self.pane)
        self.folder_box = box
        ttk.Label(box, text="Folders   (drag tracks onto a folder to move them)", style="Muted.TLabel",
                  padding=(6, 0, 6, 4)).pack(anchor="w")
        body = ttk.Frame(box)
        body.pack(fill="both", expand=True)
        ft = ttk.Treeview(body, show="tree", selectmode="browse")
        ft.column("#0", width=int(270 * UI_SCALE), stretch=True)       # stretch: the highlight fills the whole row
        vs = ttk.Scrollbar(body, orient="vertical", command=ft.yview)
        hs = ttk.Scrollbar(body, orient="horizontal", command=ft.xview)
        ft.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        ft.grid(row=0, column=0, sticky="nsew")
        vs.grid(row=0, column=1, sticky="ns")
        hs.grid(row=1, column=0, sticky="ew")
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        self.folder_tree = ft
        ft.bind("<ButtonPress-1>", self.ftree_press, add="+")             # drag a folder onto another to move it
        ft.bind("<B1-Motion>", self.ftree_motion, add="+")
        ft.bind("<ButtonRelease-1>", self.ftree_release, add="+")
        ft.bind("<<TreeviewSelect>>", self.on_folder_pick)
        ft.bind("<<TreeviewOpen>>", self.on_folder_open)
        ft.bind("<<TreeviewClose>>", lambda e: self.after(80, self.fit_folder_column))
        for seq in CONTEXT_SEQS:
            ft.bind(seq, self.folder_popup)
        self.style_tags()

    def build_folder_menu(self):
        m = tip_menu(tk.Menu(self, tearoff=0, **menu_colors()))
        m.add_command(label="Move the selected tracks here", command=self.on_move_here)
        m.add_command(label="New folder here…", command=self.on_new_folder)
        m.add_command(label="Rename folder…", command=self.on_rename_folder)
        m.add_command(label="Move folder to…", command=self.on_move_folder)
        m.add_command(label="Move up in the list", command=self.on_folder_up)
        m.add_command(label="Move down in the list", command=self.on_folder_down)
        m.add_command(label="Sort the folders inside A–Z", command=self.on_sort_folders)
        m.add_command(label="Delete folder…", command=self.on_delete_folder)
        m.add_command(label="Remove from library…", command=self.on_remove_root)
        m.add_separator()
        m.add_command(label="Show in file explorer", command=self.on_show_folder)
        m.add_command(label="Refresh folders", command=self.on_refresh_folders)
        self.fmenu = m
        self.menus.append(m)

    def is_root(self, path):
        k = crate.path_key(path)
        return any(crate.path_key(r) == k for r in self.roots)

    def folder_popup(self, e):
        iid = self.folder_tree.identify_row(e.y)
        if not iid:
            return
        self.menu_folder = iid                                  # (the table's selection is left alone)
        real = iid.startswith("d:") and not iid.endswith("|…")
        root = real and self.is_root(iid[2:])
        for label, on in (("Move the selected tracks here", real), ("New folder here…", real), ("Rename folder…", real),
                          ("Move folder to…", real and not root), ("Move up in the list", real),
                          ("Move down in the list", real), ("Sort the folders inside A–Z", real or iid == "all"),
                          ("Delete folder…", real), ("Remove from library…", root), ("Show in file explorer", real)):
            self.fmenu.entryconfigure(label, state="normal" if on else "disabled")
        try:
            self.fmenu.tk_popup(e.x_root, e.y_root)
        finally:
            self.fmenu.grab_release()

    def toggle_folders(self):
        show = self.show_folders.get()
        crate.save_setting("show_folders", show)
        if show:
            self.pane.insert(0, self.folder_box, weight=0)
        else:
            self.pane.forget(self.folder_box)

    def add_folder_node(self, parent, path, label=None):
        """Add a folder to the tree. A folder gets a '…' child (which is what shows the open arrow) unless it is
        known to hold no folders. What is not known yet is checked in the background (see flush_probes), so adding
        folders never waits for the disk."""
        path = crate.norm_path(path)                             # one spelling, so a node is always found again
        iid = "d:" + path
        key = crate.path_key(path)
        name = label or crate._pure(path).name or path
        n = self.folder_counts.get(key, 0)
        self.folder_tree.insert(parent, "end", iid=iid, text=f"{name}  ({n})")
        known = self.sub_cache.get(key)
        if known is not False:
            self.folder_tree.insert(iid, "end", iid=iid + "|…", text="…")
            if known is None:
                self.probe_queue.append(iid)
        return iid

    def flush_probes(self):
        """Find out, in the background, which of the folders just added have folders inside them, and take the open
        arrow off the ones that only hold files."""
        queue, self.probe_queue = self.probe_queue, []
        if queue:
            self.collect_probes([(i, crate.path_key(i[2:]), self.io_pool.submit(crate.has_subfolder, i[2:])) for i in queue])

    def collect_probes(self, pending):
        later = []
        for iid, key, fut in pending:
            if not fut.done():
                later.append((iid, key, fut))
                continue
            has = fut.result()
            self.sub_cache[key] = has
            ph = iid + "|…"
            if not has and self.folder_tree.exists(ph) and self.folder_tree.get_children(iid) == (ph,):
                self.folder_tree.delete(ph)                      # nothing to open: no arrow
        if later:
            self.after(80, lambda: self.collect_probes(later))

    def populate_folder(self, iid, sync=False):
        """Fill in a folder's subfolders the first time it is opened. The disk is read in the background so the
        window stays responsive; sync=True reads it right away."""
        ft = self.folder_tree
        kids = ft.get_children(iid)
        if not (len(kids) == 1 and kids[0].endswith("|…")):
            return
        placeholder, path = kids[0], iid[2:]
        if sync:
            self.fill_folder(iid, placeholder, crate.list_subfolders(path))
            return
        ft.item(placeholder, text="Loading…")
        self.wait_folder(iid, placeholder, self.io_pool.submit(crate.list_subfolders, path))

    def wait_folder(self, iid, placeholder, fut):
        if not fut.done():
            self.after(40, lambda: self.wait_folder(iid, placeholder, fut))
            return
        if self.folder_tree.exists(placeholder):                 # (the tree may have been rebuilt meanwhile)
            self.fill_folder(iid, placeholder, fut.result())

    def fill_folder(self, iid, placeholder, names):
        if self.folder_tree.exists(placeholder):
            self.folder_tree.delete(placeholder)
        self.sub_cache[crate.path_key(iid[2:])] = bool(names)
        for name in crate.order_children(iid[2:], names):        # in the order you arranged them
            self.add_folder_node(iid, os.path.join(iid[2:], name))
        self.flush_probes()
        self.fit_folder_column()

    def on_folder_open(self, _=None):
        iid = self.folder_tree.focus()
        if iid and iid.startswith("d:"):
            self.populate_folder(iid)
        self.after(120, self.fit_folder_column)

    def fit_folder_column(self):
        """Make the folder list as wide as its longest open name, so no name is cut off (the bar underneath scrolls
        sideways when the list is wider than the pane)."""
        try:
            ft = self.folder_tree
            f = tkfont.Font(font=str(ttk.Style().lookup("Treeview", "font") or "TkDefaultFont"))
            try:
                indent = int(float(str(ttk.Style().lookup("Treeview", "indent") or 20)))
            except (ValueError, TypeError, tk.TclError):
                indent = 20
            best = 0

            def walk(parent, depth):
                nonlocal best
                for iid in ft.get_children(parent):
                    best = max(best, (depth + 1) * indent + f.measure(ft.item(iid, "text")))
                    if str(ft.item(iid, "open")).lower() in ("1", "true"):
                        walk(iid, depth + 1)

            walk("", 0)
            ft.column("#0", width=max(int(270 * UI_SCALE), best + int(60 * UI_SCALE)), minwidth=max(int(270 * UI_SCALE), best + int(60 * UI_SCALE)), stretch=True)
        except Exception:                                    # fitting is a nicety: never let it stop the window opening
            pass

    def folder_nodes(self, parent=""):
        out = []
        for iid in self.folder_tree.get_children(parent):
            out.append(iid)
            out += self.folder_nodes(iid)
        return out

    def refresh_folders(self, rescan=False):
        """Rebuild the folder tree from the folders you scanned, keeping what was open and which one is chosen.
        rescan=True also forgets what was learned about which folders have folders inside them."""
        ft = self.folder_tree
        if rescan:
            self.sub_cache.clear()
        renamed, self.folder_rename = self.folder_rename, None   # (old, new) when a folder was just renamed

        def follow(iid):
            if renamed and iid.startswith("d:") and crate.is_inside(iid[2:], renamed[0]):
                return "d:" + crate.rebase_path(iid[2:], *renamed)
            return iid

        was_open = [follow(i) for i in self.folder_nodes() if str(ft.item(i, "open")).lower() in ("1", "true")]
        ft.delete(*ft.get_children())
        self.folder_counts = crate.folder_counts(r["path"] for r in self.rows)
        for k in crate.folders_with_subfolders(self.folder_counts):      # known from the library, no disk needed
            self.sub_cache[k] = True
        ft.insert("", "end", iid="all", text=f"All music  ({len(self.rows)})")
        for root in self.roots:
            self.add_folder_node("", root)
        for iid in sorted(was_open, key=len):                   # re-open parents before their children
            if ft.exists(iid):
                self.populate_folder(iid, sync=True)
                ft.item(iid, open=True)
        self.flush_probes()
        self.fit_folder_column()
        if self.folder_filter:
            self.folder_filter = crate.norm_path(self.folder_filter)
        target = "d:" + self.folder_filter if self.folder_filter else "all"
        if target != "all" and not self.folder_in_tree(self.folder_filter):
            # the folder is not in the tree (gone, or not shown): stay as close to it as possible, in the nearest
            # folder above it that is, rather than jumping to All music
            near, p = None, self.folder_filter
            while p:
                parent = crate.norm_path(os.path.dirname(p))
                if not parent or parent == p:
                    break
                p = parent
                if self.folder_in_tree(p):
                    near = p
                    break
            self.folder_filter = near
            target = "d:" + near if near else "all"
            self.refresh()
        self.setting_folder = True
        try:
            ft.selection_set([target])                          # (a list, so spaces and backslashes in a path are safe)
        except tk.TclError:                                     # never let a stray selection take the window down
            self.folder_filter = None
            try:
                ft.selection_set(["all"])
            except tk.TclError:
                pass
            self.refresh()
        finally:
            self.setting_folder = False

    def folder_in_tree(self, path):
        """Is this folder in the folder tree (opening the tree down to it if needed)? Never raises."""
        try:
            return self.folder_tree.exists("d:" + path) or self.reveal_folder(path)
        except Exception:
            return False

    def reveal_folder(self, path):
        """Open the tree down to a folder (reading each level from disk) so it can be selected, even if its
        parents were collapsed. Returns True if the folder is in the tree afterwards."""
        ft = self.folder_tree
        for root in self.roots:
            if crate.is_inside(path, root):
                current = root
                for part in crate._pure(path).relative_to(crate._pure(root)).parts:
                    iid = "d:" + current
                    if not ft.exists(iid):
                        return False
                    self.populate_folder(iid, sync=True)
                    ft.item(iid, open=True)
                    current = crate.norm_path(os.path.join(current, part))
                return ft.exists("d:" + current)
        return False

    def on_folder_pick(self, _=None):
        """A folder was clicked. The table is only rebuilt once the selection settles, and only if it really
        changed: opening or closing a folder can move the selection without you choosing anything."""
        if self.setting_folder:
            return
        if self.pick_job is not None:
            self.after_cancel(self.pick_job)
        self.pick_job = self.after(120, self.apply_folder_pick)

    def apply_folder_pick(self):
        self.pick_job = None
        sel = self.folder_tree.selection()
        if not sel:
            return
        new = None if sel[0] == "all" else sel[0][2:]
        if new != self.folder_filter:
            self.folder_filter = new
            self.refresh()

    def menu_folder_path(self):
        iid = self.menu_folder
        if not iid or not iid.startswith("d:") or iid.endswith("|…"):
            messagebox.showinfo("Folders", "Right-click one of the folders (not “All music”) to do that.")
            return None
        return iid[2:]

    def on_move_here(self):
        dest = self.menu_folder_path()
        if dest:
            sel = self.selected()
            if not sel:
                messagebox.showinfo("Folders", "Select the tracks to move in the table first.")
                return
            self.move_tracks_to(sel, dest)

    def on_new_folder(self):
        parent = self.menu_folder_path()
        if not parent:
            return
        name = crate.safe_filename(self.ask_text("New folder", f"Name for the new folder inside “{crate._pure(parent).name or parent}”:") or "")
        if not name:
            return
        try:
            os.makedirs(os.path.join(parent, name))
        except OSError as e:
            messagebox.showerror("New folder", f"Could not create the folder: {e}")
            return
        self.sub_cache[crate.path_key(parent)] = True            # it now has a folder in it
        self.menu_folder = "d:" + parent
        iid = "d:" + parent
        while iid and self.folder_tree.exists(iid):             # open the folder and everything above it so the new one shows
            self.folder_tree.item(iid, open=True)
            iid = self.folder_tree.parent(iid)
        self.refresh_folders()
        self.status.set(f"Created the folder “{name}”")

    def on_show_folder(self):
        path = self.menu_folder_path()
        if path:
            open_path(path)

    def on_rename_folder(self):
        path = self.menu_folder_path()
        if not path:
            return
        old_name = crate._pure(path).name or path
        name = crate.safe_filename(self.ask_text("Rename folder", f"New name for the folder “{old_name}”:", old_name) or "")
        if not name or name == old_name:
            return
        new = os.path.join(str(crate._pure(path).parent), name)
        if os.path.exists(new) and not os.path.samefile(path, new):
            messagebox.showerror("Rename folder", f"A folder named “{name}” already exists there.")
            return
        tracks = crate.tracks_inside(self.con, path)
        if not messagebox.askyesno(
                "Rename folder",
                f"Rename “{old_name}” to “{name}”?\n\n{len(tracks)} track(s) inside will be updated in this library. "
                "Serato and Rekordbox will show them as missing until you relocate them there.", icon="warning"):
            return
        self.stop_if_playing(set(tracks))
        try:
            os.rename(path, new)
        except OSError as e:
            messagebox.showerror("Rename folder", f"Could not rename the folder: {e}\n\n"
                                 "It may be open in another program (Serato, Rekordbox or File Explorer).")
            return
        moves = crate.rename_folder_paths(self.con, path, new)
        crate.rebase_folder_order(path, new)
        crate.replace_scan_root(path, new)
        self.path_moves.update(moves)
        if self.folder_filter and crate.is_inside(self.folder_filter, path):
            self.folder_filter = crate.rebase_path(self.folder_filter, path, new)
        self.folder_rename = (path, new)
        self.sub_cache.clear()
        self.reload()
        self.status.set(f"Renamed the folder to “{name}” ({len(moves)} track(s) updated)")

    def on_delete_folder(self):
        try:
            self._delete_folder()
        except Exception as e:                       # never fail silently: say what went wrong and write it to the log
            import traceback
            self.log_lines(["Delete folder failed:", traceback.format_exc()])
            messagebox.showerror("Delete folder", f"Something went wrong, so nothing was deleted:\n\n{type(e).__name__}: {e}")

    def _delete_folder(self):
        path = self.menu_folder_path()
        if not path:
            return
        if self.is_root(path):
            messagebox.showinfo("Delete folder", "This is a folder you scanned, so it cannot be deleted here. To stop "
                                "using it, choose “Remove from library…”. Your files are not touched.")
            return
        name = crate._pure(path).name or path
        music, other, folders = crate.folder_stats(path)
        if music == 0 and other == 0:
            if not messagebox.askyesno("Delete folder", f"Delete the empty folder “{name}”?\n\n{path}", icon="warning"):
                return
            try:
                crate.remove_empty_tree(path)
            except OSError as e:
                messagebox.showerror("Delete folder", f"Could not delete the folder: {e}")
                return
            self.sub_cache.clear()
            self.reload()
            self.status.set(f"Deleted the empty folder “{name}”")
            return
        try:
            from send2trash import send2trash
        except ImportError:
            messagebox.showerror(
                "Recycle Bin unavailable",
                ("This download is missing the Recycle Bin helper, so a folder with files in it cannot be deleted here."
                 if crate.is_frozen() else
                 "To send folders to the Recycle Bin, install the helper:\n\n    pip install send2trash\n\nthen restart the app."))
            return
        if not messagebox.askyesno(
                "Delete folder",
                f"Send the folder “{name}” and everything in it to the Recycle Bin?\n\n{path}\n\n"
                f"It holds {music} music file(s) and {other} other file(s), in {folders} subfolder(s). The music will be "
                "removed from your library, and Serato and Rekordbox will show those tracks as missing.\n\n"
                "You can restore the folder from the Recycle Bin.", icon="warning", default="no"):
            return
        tracks = crate.tracks_inside(self.con, path)
        self.stop_if_playing(set(tracks))
        try:
            send2trash(path)
        except Exception as e:
            messagebox.showerror("Delete folder", f"Could not delete the folder: {e}")
            return
        self.con.executemany("DELETE FROM tracks WHERE path=?", [(t,) for t in tracks])
        crate.forget_playlist_paths(self.con, tracks)
        self.con.commit()
        self.sub_cache.clear()
        self.reload()
        self.status.set(f"Sent “{name}” to the Recycle Bin ({len(tracks)} track(s) removed from the library)")

    def on_remove_root(self):
        path = self.menu_folder_path()
        if not path:
            return
        if not self.is_root(path):
            messagebox.showinfo("Remove from library", "Only the folders you scanned can be removed from the library. "
                                "Use “Delete folder…” for a folder inside one.")
            return
        tracks = crate.tracks_inside(self.con, path)
        if not messagebox.askyesno(
                "Remove from library",
                f"Stop using “{crate._pure(path).name or path}” in this library?\n\n{len(tracks)} track(s) will be removed "
                "from the app's library. Your files on disk are NOT touched, and you can scan the folder again any time.",
                icon="warning"):
            return
        self.stop_if_playing(set(tracks))
        self.con.executemany("DELETE FROM tracks WHERE path=?", [(t,) for t in tracks])
        self.con.commit()
        crate.remove_scan_root(path)
        self.reload()
        self.status.set(f"Removed {len(tracks)} track(s) from the library (the files were not touched)")

    def folder_drop_target(self, src_iid, y):
        """What dropping the dragged folder here would do: (node, 'into' | 'before' | 'after'), or None. The middle
        of a folder's row means 'put it inside'; its top or bottom edge means 'put it beside, above or below'."""
        ft = self.folder_tree
        iid = ft.identify_row(y)
        if not iid or not iid.startswith("d:") or iid.endswith("|…") or iid == src_iid:
            return None
        src, dest = src_iid[2:], iid[2:]
        zone, box = "into", ft.bbox(iid)
        if box:
            frac = (y - box[1]) / max(1, box[3])
            zone = "before" if frac < 0.25 else "after" if frac > 0.75 else "into"
        if zone == "after" and str(ft.item(iid, "open")).lower() in ("1", "true") and ft.get_children(iid):
            zone = "into"                                       # (below an open folder is where its contents begin)
        src_root, dest_root = self.is_root(src), self.is_root(dest)
        if zone == "into":
            if src_root or crate.is_inside(dest, src) or crate.same_folder(src, dest):
                return None                                     # not into itself, not where it already is
            return iid, "into"
        if dest_root:
            return (iid, zone) if src_root else None            # scanned folders can only be arranged among themselves
        if src_root or crate.is_inside(str(crate._pure(dest).parent), src):
            return None
        return iid, zone

    def ftree_press(self, e):
        self.fdrag = None
        iid = self.folder_tree.identify_row(e.y)
        if not iid or not iid.startswith("d:") or iid.endswith("|…"):
            return
        if str(self.folder_tree.identify_element(e.x, e.y)).endswith("indicator"):
            return                                                         # the open/close arrow is not a handle
        self.fdrag = {"iid": iid, "x": e.x, "y": e.y, "moved": False}

    def ftree_motion(self, e):
        d = self.fdrag
        if not d:
            return
        if not d["moved"]:
            if abs(e.x - d["x"]) + abs(e.y - d["y"]) < 8:
                return
            d["moved"] = True
            if self.pick_job is not None:                                  # no table rebuild while you are dragging
                self.after_cancel(self.pick_job)
                self.pick_job = None
        if self.drag_ghost is None:
            self.drag_ghost = tk.Label(self.folder_tree, bg=P["accent"], fg=P["accent_text"], padx=8, pady=2)
        self.drag_ghost.configure(text=f"Move the folder “{crate._pure(d['iid'][2:]).name}”")
        self.drag_ghost.place(x=e.x + 12, y=e.y + 8)
        self.folder_tree.configure(cursor="fleur")
        self.show_folder_drop(self.folder_drop_target(d["iid"], e.y))

    def show_folder_drop(self, target):
        """Light up the folder it would go into, or draw a line where it would be placed."""
        if target and target[1] == "into":
            self.set_drop_target(target[0])
            self.hide_drop_line()
            return
        self.set_drop_target(None)
        if not target:
            self.hide_drop_line()
            return
        box = self.folder_tree.bbox(target[0])
        if box:
            if self.drop_line is None:
                self.drop_line = tk.Frame(self.folder_tree, bg=P["accent2"], height=3)
            y = box[1] if target[1] == "before" else box[1] + box[3]
            self.drop_line.place(x=0, y=max(0, y - 1), relwidth=1.0, height=3)

    def hide_drop_line(self):
        if self.drop_line is not None:
            self.drop_line.destroy()
            self.drop_line = None

    def ftree_release(self, e):
        d, self.fdrag = self.fdrag, None
        if not d or not d["moved"]:
            return
        target = self.folder_drop_target(d["iid"], e.y)
        self.end_drag()
        if target and target[1] == "into":
            self.move_folder_to(d["iid"][2:], target[0][2:])
        elif target:
            self.place_folder(d["iid"][2:], target[0][2:], after=(target[1] == "after"))
        else:
            self.apply_folder_pick()                                       # dropped nowhere: it was just a click
        return "break"

    def place_folder(self, src, target, after):
        """Drop a folder above or below another one. Beside a folder in a different place, it is moved there first."""
        parent = crate.norm_path(str(crate._pure(target).parent))
        if not self.is_root(src) and not crate.same_folder(src, parent):
            src = self.move_folder_to(src, parent)
            if not src:
                return                                          # declined, or the move failed
        self.place_among(src, target, after)

    def place_among(self, src, target, after):
        """Show `src` just before or after `target` among the folders that share its place in the tree."""
        ft = self.folder_tree
        parent = ft.parent("d:" + src)
        sibs = [k[2:] for k in ft.get_children(parent) if k.startswith("d:") and not k.endswith("|…")]
        new = crate.moved_in_list(sibs, src, target, after)
        if parent == "":
            crate.save_setting("scan_roots", new)               # the scanned folders keep their order in this list
            self.roots = new
        else:
            crate.save_folder_order(parent[2:], new)
        self.refresh_folders()
        self.status.set(f"Placed “{crate._pure(src).name or src}” {'below' if after else 'above'} “{crate._pure(target).name or target}”")

    def shift_folder(self, delta):
        """Move the chosen folder one place up (-1) or down (+1) among the folders beside it."""
        path = self.menu_folder_path()
        if not path:
            return
        ft = self.folder_tree
        sibs = [k for k in ft.get_children(ft.parent(self.menu_folder)) if k.startswith("d:") and not k.endswith("|…")]
        i = sibs.index(self.menu_folder)
        if 0 <= i + delta < len(sibs):
            self.place_among(path, sibs[i + delta][2:], after=delta > 0)

    def on_folder_up(self):
        self.shift_folder(-1)

    def on_folder_down(self):
        self.shift_folder(1)

    def on_sort_folders(self):
        """Put the folders inside the chosen folder (or the scanned folders, for 'All music') back in A-Z order."""
        iid = self.menu_folder
        if iid == "all":
            crate.sort_roots()
            self.roots = crate.scan_roots()
        elif iid and iid.startswith("d:") and not iid.endswith("|…"):
            crate.clear_folder_order(iid[2:])
        else:
            return
        self.refresh_folders(rescan=False)
        self.status.set("Sorted the folders A to Z")

    def on_move_folder(self):
        path = self.menu_folder_path()
        if not path:
            return
        name = crate._pure(path).name or path
        dest = filedialog.askdirectory(title=f"Move the folder “{name}” into…", initialdir=str(crate._pure(path).parent))
        if dest:
            self.move_folder_to(path, dest)

    def move_folder_to(self, src, dest):
        """Move a whole folder into another folder, keeping the library, playlists and open tables up to date."""
        name = crate._pure(src).name or src
        if self.is_root(src):
            messagebox.showinfo("Move folder", "This is a folder you scanned, so it cannot be moved here. Move music into it "
                                "instead, or rename it.")
            return None
        if crate.is_inside(dest, src):
            messagebox.showerror("Move folder", "A folder cannot be moved into itself or into one of its own subfolders.")
            return None
        if crate.same_folder(src, dest):
            messagebox.showinfo("Move folder", f"“{name}” is already in that folder.")
            return None
        new = os.path.join(dest, name)
        if os.path.exists(new):
            messagebox.showerror("Move folder", f"“{crate._pure(dest).name or dest}” already has a folder named “{name}”.")
            return None
        tracks = crate.tracks_inside(self.con, src)
        drive = lambda q: os.path.splitdrive(q)[0].lower()
        slow = "\n\nThis is on another drive, so the files are copied across and it may take a while." if drive(src) != drive(dest) else ""
        if not messagebox.askyesno(
                "Move folder",
                f"Move the folder “{name}” into “{crate._pure(dest).name or dest}”?\n\n{src}\n→ {new}\n\n"
                f"{len(tracks)} track(s) inside will be updated in this library. Serato and Rekordbox will show them as "
                "missing until you relocate them there." + slow, icon="warning"):
            return None
        self.stop_if_playing(set(tracks))
        try:
            shutil.move(src, new)
        except (OSError, shutil.Error) as e:
            messagebox.showerror("Move folder", f"Could not move the folder: {e}\n\n"
                                 "It may be open in another program (Serato, Rekordbox or File Explorer).")
            return None
        moves = crate.rename_folder_paths(self.con, src, new)
        crate.rebase_folder_order(src, new)
        self.path_moves.update(moves)
        if self.folder_filter and crate.is_inside(self.folder_filter, src):
            self.folder_filter = crate.rebase_path(self.folder_filter, src, new)
        self.folder_rename = (src, new)
        self.sub_cache.clear()
        self.reload()
        self.reveal_folder(new)                                            # open the tree down to where it went
        self.status.set(f"Moved the folder “{name}” into “{crate._pure(dest).name or dest}” ({len(moves)} track(s) updated)")
        return crate.norm_path(new)

    # ---- dragging tracks onto a folder
    def folder_at(self, x_root, y_root):
        """The folder node under the pointer (screen position), or None."""
        ft = self.folder_tree
        x, y = x_root - ft.winfo_rootx(), y_root - ft.winfo_rooty()
        if not (0 <= x < ft.winfo_width() and 0 <= y < ft.winfo_height()):
            return None
        iid = ft.identify_row(y)
        return iid if iid and iid.startswith("d:") and not iid.endswith("|…") else None

    def set_drop_target(self, iid):
        if iid == self.drop_target:
            return
        if self.drop_target and self.folder_tree.exists(self.drop_target):
            self.folder_tree.item(self.drop_target, tags=())
        self.drop_target = iid
        if iid:
            self.folder_tree.item(iid, tags=("drop",))

    def end_drag(self):
        if self.drag_ghost is not None:
            self.drag_ghost.destroy()
            self.drag_ghost = None
        self.set_drop_target(None)
        self.hide_drop_line()
        self.tree.configure(cursor="")
        self.folder_tree.configure(cursor="")

    def tree_press(self, e):
        self.drag = None
        if self.tree.identify_region(e.x, e.y) != "cell":
            return
        iid = self.tree.identify_row(e.y)
        if not iid:
            return
        plain = not (e.state & SELECT_KEYS)                      # no Shift, Ctrl (or Command on a Mac) held
        self.drag = {"x": e.x, "y": e.y, "iid": iid, "moved": False, "kept": False}
        sel = self.tree.selection()
        if plain and iid in sel and len(sel) > 1:
            self.drag["kept"] = True
            return "break"                                       # keep the whole selection so it can be dragged

    def tree_motion(self, e):
        d = self.drag
        if not d or not self.show_folders.get():
            return
        if not d["moved"]:
            if abs(e.x - d["x"]) + abs(e.y - d["y"]) < 8:
                return
            d["moved"] = True
        n = len(self.selected())
        if self.drag_ghost is None:
            self.drag_ghost = tk.Label(self.tree, bg=P["accent"], fg=P["accent_text"], padx=8, pady=2)
        self.drag_ghost.configure(text=f"Move {n} track{'s' if n != 1 else ''}")
        self.drag_ghost.place(x=e.x + 12, y=e.y + 8)
        self.tree.configure(cursor="fleur")
        self.set_drop_target(self.folder_at(e.x_root, e.y_root))

    def star_click(self, e):
        """A plain click on a row's ★ cell turns that track's favorite on or off."""
        if e.state & SELECT_KEYS or self.tree.identify_region(e.x, e.y) != "cell":
            return
        iid = self.tree.identify_row(e.y)
        try:
            n = int(str(self.tree.identify_column(e.x)).lstrip("#"))
        except ValueError:
            return
        shown = [c for c in self.tree.get_column_order() if c not in self.tree.get_hidden()]
        if iid and 1 <= n <= len(shown) and shown[n - 1] == "favorite":
            self.on_favorite([iid])

    def tree_release(self, e):
        d, self.drag = self.drag, None
        if not d:
            return
        target = self.folder_at(e.x_root, e.y_root) if d["moved"] else None
        self.end_drag()
        if d["moved"]:
            if target:
                self.move_tracks_to(self.selected(), target[2:])
            return "break"
        if d["kept"]:
            self.tree.selection_set(d["iid"])                    # a plain click on one row of a selection selects just it

    def move_tracks_to(self, sel, dest):
        """Move tracks into a folder (after asking), keeping the library, playlists and open tables up to date."""
        sel = [r for r in sel if not crate.same_folder(r["path"], dest)]
        if not sel:
            messagebox.showinfo("Move tracks", "Those tracks are already in that folder.")
            return
        name = crate._pure(dest).name or dest
        if not messagebox.askyesno(
                "Move tracks",
                f"Move {len(sel)} file(s) to “{name}”?\n\n{dest}\n\n"
                "Serato and Rekordbox will show them as missing until you relocate them there.",
                icon="warning"):
            return
        self.stop_if_playing({r["path"] for r in sel})
        errors, moved = [], 0
        for r in sel:
            try:
                new = crate.move_file(r["path"], dest)
                self.con.execute("UPDATE tracks SET path=? WHERE path=?", (str(new), r["path"]))
                crate.update_playlist_paths(self.con, r["path"], new)
                self.path_moves[r["path"]] = str(new)
                moved += 1
            except Exception as e:
                errors.append(f"{Path(r['path']).name}: {e}")
        self.con.commit()
        self.reload()
        self.status.set(f"Moved {moved} file(s) to “{name}”")
        if errors:
            messagebox.showwarning("Some files failed", "\n".join(errors[:15]))

    def on_move_tracks(self):
        sel = self.selected()
        if not sel:
            return
        dest = filedialog.askdirectory(title=f"Move {len(sel)} track(s) to…")
        if dest:
            self.move_tracks_to(sel, dest)

    # ---- renaming from tags
    def ask_rename_pattern(self, sel):
        """Ask how to build the new names. Returns a pattern such as '{artist} - {title}', or None."""
        win = self.new_toplevel()
        win.title("Rename files from tags")
        win.transient(self)
        body = ttk.Frame(win, padding=14)
        body.pack(fill="both", expand=True)
        saved = crate.load_settings().get("rename_pattern") or crate.RENAME_PRESETS[0][1]
        pattern = tk.StringVar(value=saved)
        preset = tk.StringVar(value=next((n for n, p in crate.RENAME_PRESETS if p == saved), "Custom"))
        example = tk.StringVar()
        ttk.Label(body, text=f"Rename {len(sel)} file(s) using their tags. The file ending (.mp3, .wav…) is kept.",
                  wraplength=int(520 * UI_SCALE), justify="left").pack(anchor="w")
        ttk.Label(body, text="Choose a pattern").pack(anchor="w", pady=(12, 2))
        ttk.Combobox(body, textvariable=preset, state="readonly", width=36,
                     values=[n for n, _ in crate.RENAME_PRESETS] + ["Custom"]).pack(anchor="w")
        ttk.Label(body, text="Pattern (you can edit it)").pack(anchor="w", pady=(12, 2))
        ttk.Entry(body, textvariable=pattern, width=62).pack(anchor="w")
        ttk.Label(body, text="Tags you can use:  {artist}  {title}  {album}  {genre}  {bpm}  {key}", style="Muted.TLabel").pack(
            anchor="w", pady=(2, 10))
        ttk.Label(body, textvariable=example, wraplength=int(520 * UI_SCALE), justify="left").pack(anchor="w")

        def chose_preset(*_):
            for name, p in crate.RENAME_PRESETS:
                if name == preset.get():
                    pattern.set(p)

        def show_example(*_):
            usable = [r for r in sel if crate.render_name(pattern.get(), r)]
            first = f"Example:  {crate.render_name(pattern.get(), usable[0])}{Path(usable[0]['path']).suffix}" if usable else \
                "No selected track has every tag this pattern needs."
            example.set(f"{first}\n{len(usable)} of {len(sel)} track(s) can be renamed with this pattern; the rest are left alone.")

        preset.trace_add("write", chose_preset)
        pattern.trace_add("write", show_example)
        show_example()
        out = {"v": None}

        def go():
            out["v"] = pattern.get().strip() or None
            win.destroy()

        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=(14, 0))
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="Preview the new names…", style="Accent.TButton", command=go).pack(side="right", padx=6)
        win.grab_set()
        self.wait_window(win)
        if out["v"]:
            crate.save_setting("rename_pattern", out["v"])
        return out["v"]

    def on_rename_pattern(self, sel=None):
        sel = sel if sel is not None else self.selected()
        if not sel:
            messagebox.showinfo("Rename files", "Select the tracks to rename first.")
            return
        pattern = self.ask_rename_pattern(sel)
        if pattern:
            self.rename_from_tags(sel, pattern)

    def on_dupe_rename_pattern(self):
        self.on_rename_pattern([self.dupe_status[i][0] for i in self.dupe_targets()])

    # ---- the Content field
    def set_content(self, rows, value, counted=False):
        """Store Clean / Explicit / Unknown for tracks, or clear it ('Not checked'). This lives in the app's own
        library; it is not written into the music files. (counted: the creatures were already told about this edit.)"""
        value = None if value in (None, "", "Not checked") else value
        if not counted:
            self.note_manual_edit(rows, None, value)
        self.con.executemany(
            "UPDATE tracks SET content=?, content_src=?, explicit_hits=NULL, explicit_words=NULL WHERE path=?",
            [(value, "manual" if value else None, r["path"]) for r in rows])
        self.con.commit()

    def mark_content(self, value):
        sel = self.selected()
        if not sel:
            return
        self.set_content(sel, value)
        self.reload()

    def column_dialog(self, tree):
        """Choose which columns a table shows. Changes apply at once and are remembered."""
        win = self.new_toplevel()
        win.title("Choose columns")
        win.transient(self)
        body = ttk.Frame(win, padding=14)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Tick the columns you want to see. To change their order, drag a column heading. "
                  "To fit one column to its contents, double-click the right edge of its heading.",
                  wraplength=int(480 * UI_SCALE), justify="left").pack(anchor="w")
        grid = ttk.Frame(body)
        grid.pack(anchor="w", pady=10)
        keys, hidden = tree.get_column_order(), tree.get_hidden()
        checks = {}
        per_col = (len(keys) + 2) // 3

        def toggle(k):
            if not checks[k].get() and not any(v.get() for kk, v in checks.items() if kk != k):
                checks[k].set(True)                              # there must always be a column left to see
                return
            tree.set_column_visible(k, checks[k].get())

        for n, key in enumerate(keys):
            checks[key] = tk.BooleanVar(value=key not in hidden)
            ttk.Checkbutton(grid, text=str(tree.heading(key, "text") or key), variable=checks[key],
                            command=lambda k=key: toggle(k)).grid(row=n % per_col, column=n // per_col, sticky="w",
                                                                  padx=(0, 20), pady=2)

        def show_all():
            for k, v in checks.items():
                v.set(True)
                tree.set_column_visible(k, True)

        def reset():
            tree.reset_columns()
            now = tree.get_hidden()
            for k, v in checks.items():
                v.set(k not in now)

        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=(8, 0))
        def fit():
            if getattr(tree, "on_refit", None):
                tree.forget_widths()
                tree.on_refit()
            else:
                tree.fit_all()

        ttk.Button(btns, text="Fit columns to their contents", command=fit).pack(side="left")
        ttk.Button(btns, text="Show all", command=show_all).pack(side="left", padx=6)
        ttk.Button(btns, text="Back to default", command=reset).pack(side="left")
        ttk.Button(btns, text="Close", style="Accent.TButton", command=win.destroy).pack(side="right")
        win.grab_set()

    # ---- reviewing one proposed tag for many files (genres, titles)
    def field_preview(self, props, field, label, win_title, intro, write_label="Write tags", grouping_option=False, year_option=False):
        """Review proposed values for ONE tag before anything is written. props = [(row, value, meta)] where meta is
        {'conf': 0-1 or None, 'note': text, 'alts': [(value, description)]}. Every value can be edited, every file
        played, and rows can be skipped. 'Write' hands the rest to the usual write step (which asks first)."""
        win = self.new_toplevel()
        win.title(win_title)
        fit_window(win, 1250, 720)
        win.transient(self)
        win.grab_set()
        intro_label = ttk.Label(win, text=intro, padding=8, justify="left")
        intro_label.pack(anchor="w")
        wrap_to_window(win, intro_label)

        def close():
            self.stop_play()
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", close)
        items, cur, loading = {}, {"iid": None}, [False]
        has_conf = any(m.get("conf") is not None for _, _, m in props)
        btns = ttk.Frame(win, padding=8)
        btns.pack(side="bottom", fill="x")
        edit = ttk.LabelFrame(win, padding=6, text=f"Selected track: edit the new {label}, or listen to check it is the right file")
        edit.pack(side="bottom", fill="x", padx=8, pady=4)
        cols = [("artist", "Artist", 150)]
        if field != "title":
            cols.append(("title", "Title", 220))
        cols += [("old", f"Current {label}", 130), ("new", f"New {label}", 170)]
        if has_conf:
            cols.append(("match", "How sure", 330))
        cols.append(("file", "File name", 240))                  # last: the artist and title already say which track it is
        frame, tv = scrolled_tree(win, [c[0] for c in cols], name="preview_" + field, show="headings", selectmode="extended")
        for c, text, w in cols:
            tv.heading(c, text=text)
        frame.pack(fill="both", expand=True, padx=8)

        def vals(iid):
            r, value, meta = items[iid]
            out = {"file": Path(r["path"]).name, "artist": r["artist"] or "", "title": r["title"] or "",
                   "old": (r[field] or "") if field in r.keys() else "", "new": value}
            conf = meta.get("conf")
            out["match"] = ((f"{round(conf * 100)}%  " if conf else "") + (meta.get("note") or "")) if has_conf else ""
            return tuple(out[c[0]] for c in cols)

        for i, (r, value, meta) in enumerate(props):
            items[str(i)] = (r, value, meta)
            tv.insert("", "end", iid=str(i), values=vals(str(i)))
        autosize(tv, [c[0] for c in cols], [vals(i) for i in items], caps={"file": 480, "new": 420, "old": 420, "match": 560},
                 base={c[0]: c[2] for c in cols})

        new_var, path_var, alt_var, sel_var = tk.StringVar(), tk.StringVar(), tk.StringVar(), tk.StringVar()
        also_var = tk.BooleanVar(value=bool(crate.load_settings().get("genre_also_grouping", False)))
        year_var = tk.BooleanVar(value=bool(crate.load_settings().get("discogs_write_year", True)))
        ttk.Label(edit, text=f"New {label}").grid(row=0, column=0, sticky="w")
        entry = ttk.Entry(edit, textvariable=new_var, width=40)
        entry.grid(row=1, column=0, padx=(0, 8), sticky="we")
        alt_cb = ttk.Combobox(edit, textvariable=alt_var, state="readonly", width=46)
        if has_conf:
            ttk.Label(edit, text=f"Other possible {label}s").grid(row=0, column=1, sticky="w")
            alt_cb.grid(row=1, column=1, padx=(0, 8))
        edit.columnconfigure(0, weight=1)
        ttk.Label(edit, textvariable=path_var, style="Muted.TLabel").grid(row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))
        entry.state(["disabled"])
        alt_cb.state(["disabled"])

        def selected_items():
            return [i for i in tv.selection() if i in items]

        def current_row():
            sel = selected_items()
            return items[sel[0]][0] if sel else None

        def update_sel():
            sel_var.set(f"{len(selected_items())} of {len(items)} selected")

        self.audition_bar(edit, current_row).grid(row=3, column=0, columnspan=3, sticky="we", pady=(6, 0))
        if year_option:
            n_year = sum(1 for _, _, m in props if m.get("year") and not m.get("have_year"))
            ttk.Checkbutton(edit, variable=year_var, text=f"Also write the release year to the {n_year} track(s) that have no year "
                            "(years that are already there are never changed)").grid(row=4, column=0, columnspan=3, sticky="w", pady=(6, 0))
        if grouping_option:
            ttk.Checkbutton(edit, variable=also_var, text="Also put each track's other possible genres in its Grouping tag "
                            "(this replaces what Grouping has now). Genre stays one clean value.").grid(
                row=5, column=0, columnspan=3, sticky="w", pady=(6, 0))

        def on_pick(_=None):
            sel = selected_items()
            loading[0] = True
            alt_var.set("")
            if len(sel) == 1:
                r, value, meta = items[sel[0]]
                cur["iid"] = sel[0]
                entry.state(["!disabled"])
                new_var.set(value)
                alts = meta.get("alts") or []
                alt_cb.configure(values=[d for _, d in alts])
                alt_cb.state(["!disabled" if alts else "disabled"])
            else:
                cur["iid"] = None
                new_var.set("")
                entry.state(["disabled"])
                alt_cb.configure(values=[])
                alt_cb.state(["disabled"])
            path_var.set(items[sel[0]][0]["path"] if sel else "")
            loading[0] = False
            update_sel()

        def on_edit(*_):
            iid = cur["iid"]
            if loading[0] or iid is None or iid not in items:
                return
            r, _, meta = items[iid]
            items[iid] = (r, new_var.get().strip(), meta)       # blank = leave this file's tag as it is
            tv.item(iid, values=vals(iid))

        def on_alt(_=None):
            iid, i = cur["iid"], alt_cb.current()
            alts = items[iid][2].get("alts") if iid in items else None
            if alts and i is not None and 0 <= i < len(alts):
                new_var.set(alts[i][0])

        new_var.trace_add("write", on_edit)
        alt_cb.bind("<<ComboboxSelected>>", on_alt)
        tv.bind("<<TreeviewSelect>>", on_pick)
        tv.bind("<Double-1>", lambda e: (current_row() is not None) and self.play_row(current_row()), add="+")

        def skip():
            for iid in selected_items():
                items.pop(iid, None)
                tv.delete(iid)
            update_sel()

        def skip_low():
            for iid in list(items):
                r, value, meta = items[iid]
                if not value or (meta.get("conf") is not None and meta["conf"] < LOW_CONFIDENCE):
                    items.pop(iid)
                    tv.delete(iid)
            update_sel()

        def go():
            pairs = []
            for r, value, meta in items.values():
                changes = {}
                if value and value != ((r[field] or "") if field in r.keys() else ""):
                    changes[field] = value
                if grouping_option and also_var.get() and value and meta.get("also"):
                    changes["grouping"] = "Also: " + ", ".join(meta["also"])
                if year_option and year_var.get() and meta.get("year") and not meta.get("have_year"):
                    changes["date"] = meta["year"]
                if changes:
                    pairs.append((r, changes))
            if grouping_option:
                crate.save_setting("genre_also_grouping", bool(also_var.get()))
            if year_option:
                crate.save_setting("discogs_write_year", bool(year_var.get()))
            if not pairs:
                messagebox.showinfo(win_title, "Nothing to write: every row is skipped, blank or unchanged.")
                return
            close()
            self.write_pairs(pairs)

        ttk.Label(btns, textvariable=sel_var).pack(side="left")
        ttk.Button(btns, text="Skip selected", command=skip).pack(side="left", padx=(12, 4))
        if has_conf:
            ttk.Button(btns, text=f"Skip unsure ones (under {round(LOW_CONFIDENCE * 100)}%) and blanks", command=skip_low).pack(side="left", padx=4)
        ttk.Button(btns, text="Select all", command=lambda: tv.selection_set(tv.get_children())).pack(side="left", padx=4)
        ttk.Button(btns, text="Cancel", command=close).pack(side="right")
        ttk.Button(btns, text=write_label, style="Accent.TButton", command=go).pack(side="right", padx=6)
        update_sel()

    # ---- genres from the audio
    def genre_options(self, selected, blank, total):
        """Ask where to look, what to scan and how specific to be. Returns {'source', 'scope', 'level', 'contact'} or None."""
        win = self.new_toplevel()
        win.title("Find genres")
        win.transient(self)
        body = ttk.Frame(win, padding=16)
        body.pack(fill="both", expand=True)
        wrap = int(560 * UI_SCALE)
        source = tk.StringVar(value=crate.load_settings().get("genre_source", "audio"))
        ttk.Label(body, text="Where should it look?").pack(anchor="w", pady=(0, 2))
        ttk.Radiobutton(body, text="Audio fingerprint (AcoustID and MusicBrainz): finds the song even when its tags are wrong or blank",
                        value="audio", variable=source).pack(anchor="w")
        ttk.Radiobutton(body, text="Discogs: searches by artist and title (so the tags need both), and also offers the year",
                        value="discogs", variable=source).pack(anchor="w")
        about = tk.StringVar()
        ttk.Label(body, textvariable=about, justify="left", wraplength=wrap, style="Muted.TLabel").pack(anchor="w", pady=(8, 0))
        scope = tk.StringVar(value="selected" if selected else "blank")
        ttk.Label(body, text="Which tracks?").pack(anchor="w", pady=(12, 2))
        for value, text, n in (("selected", f"Selected tracks ({selected})", selected), ("blank", f"Tracks with no genre ({blank})", blank),
                               ("all", f"All tracks ({total})", total)):
            rb = ttk.Radiobutton(body, text=text, value=value, variable=scope)
            rb.pack(anchor="w")
            if n == 0:
                rb.state(["disabled"])
        level = tk.StringVar(value=next(k for k, v in GENRE_LEVELS.items() if v == crate.load_settings().get("genre_level", "semi")))
        ttk.Label(body, text="How specific?").pack(anchor="w", pady=(12, 2))
        ttk.Combobox(body, textvariable=level, state="readonly", width=62, values=list(GENRE_LEVELS)).pack(anchor="w")
        ttk.Label(body, text="The genres it can use are listed in the file genres.txt (next to the program; the packaged app keeps "
                  "a copy in its data folder). Edit that file to add, rename or remove genres.", style="Muted.TLabel", wraplength=wrap, justify="left").pack(anchor="w", pady=(4, 0))
        contact_box = ttk.Frame(body)
        contact_box.pack(anchor="w", fill="x")
        ttk.Label(contact_box, text="Your email (optional, audio fingerprint only): MusicBrainz asks programs to say who is using them").pack(anchor="w", pady=(12, 2))
        contact = tk.StringVar(value=str(crate.load_settings().get("musicbrainz_contact") or ""))
        ttk.Entry(contact_box, textvariable=contact, width=40).pack(anchor="w")
        est = tk.StringVar()
        ttk.Label(body, textvariable=est, style="Muted.TLabel", wraplength=wrap, justify="left").pack(anchor="w", pady=(12, 0))

        def update(*_):
            n = {"selected": selected, "blank": blank, "all": total}[scope.get()]
            if source.get() == "discogs":
                about.set("Each song is searched on Discogs by artist and title. Its genre and style labels are matched to your genre "
                          "list, and the year it was first released is offered too. You review every suggestion before anything is written.")
                est.set(f"Discogs allows about one question a second: roughly {max(1, round(n * 1.2 / 60))} minute(s) for {n} tracks. It runs "
                        "in the background, Cancel keeps what was found, and anything looked up is remembered, so repeating is quicker.")
            else:
                about.set("Each song is identified from its audio (a fingerprint, looked up on AcoustID), and its genres are read from "
                          "MusicBrainz, a free community music database. You review every suggestion before anything is written. Songs the "
                          "database does not know (many DJ edits and unreleased tracks) fall back to the artist's genres, or are left blank.")
                est.set(f"About {max(1, round(n * 2.5 / 60))} minute(s) the first time ({n} tracks, roughly 2 to 3 seconds each). It runs in the "
                        "background, Cancel keeps what was found, and anything looked up is remembered, so repeating is much quicker.")
            if source.get() == "discogs":
                contact_box.pack_forget()
            else:
                contact_box.pack(anchor="w", fill="x", before=est_label)

        est_label = body.pack_slaves()[-1]
        scope.trace_add("write", update)
        source.trace_add("write", update)
        update()
        out = {"v": None}

        def go():
            out["v"] = {"source": source.get(), "scope": scope.get(), "level": GENRE_LEVELS[level.get()], "contact": contact.get().strip()}
            win.destroy()

        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=(14, 0))
        ttk.Button(btns, text="AcoustID key…", command=self.on_acoustid_setup).pack(side="left")
        ttk.Button(btns, text="Discogs token…", command=self.on_discogs_setup).pack(side="left", padx=6)
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="Start", style="Accent.TButton", command=go).pack(side="right", padx=6)
        win.grab_set()
        self.wait_window(win)
        return out["v"]

    def on_genre_scan(self):
        sel = self.selected()
        blank = [r for r in self.rows if not (r["genre"] or "").strip()]
        opts = self.genre_options(len(sel), len(blank), len(self.rows))
        if not opts:
            return
        crate.save_setting("genre_source", opts["source"])
        if opts["source"] == "discogs":
            self.on_discogs_scan(opts)
            return
        if not crate.acoustid_key():
            if messagebox.askyesno("Find genres", "Identifying songs from their audio uses AcoustID, which needs a free key "
                                   "(it takes a minute to get). Set it up now?"):
                self.on_acoustid_setup()
            return
        if not crate.find_fpcalc():
            self.explain_fpcalc()
            return
        crate.save_setting("genre_level", opts["level"])
        crate.save_setting("musicbrainz_contact", opts["contact"])
        rows = {"selected": sel, "blank": blank, "all": list(self.rows)}[opts["scope"]]
        if not rows:
            messagebox.showinfo("Find genres from audio", "There are no tracks to scan.")
            return
        key, cache, level = crate.acoustid_key(), crate.load_kv(self.con), opts["level"]

        def work(say):
            def progress(n, t, r):
                say(f"Track {n} of {t}: {r['artist'] or '?'} - {r['title'] or Path(r['path']).name}")
            try:
                results, errors = crate.scan_genres(rows, key, level, cache, progress, self.cancel_evt)
                return results, errors, None, False
            except crate.GenreError as e:
                return getattr(e, "results", [None] * len(rows)), getattr(e, "errors", []), str(e), getattr(e, "bad_key", False)

        def done(res):
            results, errors, problem, bad_key = res
            crate.store_kv(self.con, cache)                  # on this thread: the database belongs to it
            found = [(r, g) for r, g in zip(rows, results) if g and g["genre"]]
            missing = sum(1 for g in results if g is not None and not g["genre"])
            skipped = sum(1 for g in results if g is None)
            if problem and bad_key:
                if messagebox.askyesno("Find genres from audio", problem + "\n\nOpen the AcoustID key setup now?"):
                    self.on_acoustid_setup()
            elif problem:
                messagebox.showwarning("Find genres from audio", problem)
            if not found:
                if not problem:
                    messagebox.showinfo("Find genres from audio", "No genres were found. " + (
                        f"{missing} track(s) could not be matched in the database. " if missing else "") + (
                        "The scan was cancelled before it got far. " if skipped else "") +
                        "DJ edits, bootlegs and unreleased tracks are often not listed.")
                return
            props = [(r, g["genre"], {"conf": g["conf"], "note": g["note"] + (f"  ·  {g['evidence']}" if g["evidence"] else ""),
                                      "alts": [(name, f"{name}  ({score:.0f})") for name, score in g["alts"]],
                                      "also": [name for name, score in g["alts"] if score >= 1.5][:3]}) for r, g in found]
            notes = [f"{len(found)} of {len(rows)} track(s) were identified"]
            if missing:
                notes.append(f"{missing} had no genre information")
            if skipped:
                notes.append(f"{skipped} were not reached")
            if errors:
                notes.append(f"{len(errors)} lookups failed")
            self.field_preview(props, "genre", "genre", "Genres found from the audio",
                               "; ".join(notes) + ". Check each suggestion: “How sure” shows how well it is supported and where it "
                               "came from. Edit any genre, skip the ones you do not want, then write.", "Write genres",
                               grouping_option=True)

        self.run_bg(work, done, cancellable=True)

    # ---- genres and years from Discogs
    def on_discogs_setup(self):
        win = self.new_toplevel()
        win.title("Discogs token")
        win.transient(self)
        win.grab_set()
        intro = ("Discogs is a huge community database of releases. Its genre and style labels (Deep House, Tech House, Funky House…) "
                 "suit DJ music, and it knows each release's year. To let this app ask it questions you need a free personal access "
                 "token, set up once:\n\n1.  Log in at discogs.com (make a free account if you need one).\n"
                 "2.  Open Settings, then Developers, and press “Generate new token”.\n3.  Copy the token and paste it below.\n\n"
                 "The token is saved in the app's settings file. It only lets the app search; it cannot change anything on Discogs.")
        ttk.Label(win, text=intro, justify="left", padding=12, wraplength=int(620 * UI_SCALE)).pack(anchor="w")
        key_var, result_var = tk.StringVar(value=crate.discogs_token()), tk.StringVar()
        ttk.Label(win, text="Discogs personal access token:", padding=(12, 4, 12, 0)).pack(anchor="w")
        ttk.Entry(win, textvariable=key_var, width=64).pack(padx=12, fill="x")
        ttk.Label(win, textvariable=result_var, padding=12, justify="left", wraplength=int(620 * UI_SCALE)).pack(anchor="w")

        def save():
            key = key_var.get().strip().strip("\"'")
            key_var.set(key)
            crate.save_setting("discogs_token", key)
            result_var.set("Checking the token with Discogs…")
            win.update_idletasks()
            verdict, why = crate.discogs_check_token(key)
            if verdict == "ok":
                result_var.set(f"✓ Discogs accepted the token (account: {why}). Saved.")
            elif verdict == "invalid":
                result_var.set("✗ Discogs does not accept this token. Saved anyway; check you copied all of it.")
            else:
                result_var.set(f"Saved, but Discogs could not be reached to check it ({why}).")

        btns = ttk.Frame(win, padding=12)
        btns.pack(fill="x")
        ttk.Button(btns, text="Close", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="Save and check", style="Accent.TButton", command=save).pack(side="right", padx=6)

    def discogs_options(self, selected, blank, total):
        """Ask which tracks and how specific. Returns {'scope', 'level'} or None."""
        win = self.new_toplevel()
        win.title("Genres and years from Discogs")
        win.transient(self)
        body = ttk.Frame(win, padding=16)
        body.pack(fill="both", expand=True)
        wrap = int(560 * UI_SCALE)
        ttk.Label(body, justify="left", wraplength=wrap,
                  text="Each song is searched on Discogs by artist and title (so the tags need an artist and a title). Its genre and "
                       "style labels are matched to your genre list, and the year it was first released is offered too. You review "
                       "every suggestion before anything is written.").pack(anchor="w")
        scope = tk.StringVar(value="selected" if selected else "blank")
        ttk.Label(body, text="Which tracks?").pack(anchor="w", pady=(12, 2))
        for value, text, n in (("selected", f"Selected tracks ({selected})", selected), ("blank", f"Tracks with no genre ({blank})", blank),
                               ("all", f"All tracks ({total})", total)):
            rb = ttk.Radiobutton(body, text=text, value=value, variable=scope)
            rb.pack(anchor="w")
            if n == 0:
                rb.state(["disabled"])
        level = tk.StringVar(value=next(k for k, v in GENRE_LEVELS.items() if v == crate.load_settings().get("genre_level", "semi")))
        ttk.Label(body, text="How specific?").pack(anchor="w", pady=(12, 2))
        ttk.Combobox(body, textvariable=level, state="readonly", width=62, values=list(GENRE_LEVELS)).pack(anchor="w")
        est = tk.StringVar()
        ttk.Label(body, textvariable=est, style="Muted.TLabel", wraplength=wrap, justify="left").pack(anchor="w", pady=(12, 0))

        def estimate(*_):
            n = {"selected": selected, "blank": blank, "all": total}[scope.get()]
            est.set(f"Discogs allows about one question a second: roughly {max(1, round(n * 1.2 / 60))} minute(s) for {n} tracks. It runs in the "
                    "background, Cancel keeps what was found, and anything looked up is remembered, so repeating is quicker.")

        scope.trace_add("write", estimate)
        estimate()
        out = {"v": None}

        def go():
            out["v"] = {"scope": scope.get(), "level": GENRE_LEVELS[level.get()]}
            win.destroy()

        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=(14, 0))
        ttk.Button(btns, text="Discogs token…", command=self.on_discogs_setup).pack(side="left")
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="Start", style="Accent.TButton", command=go).pack(side="right", padx=6)
        win.grab_set()
        self.wait_window(win)
        return out["v"]

    def on_missing_info(self):
        """One place to start looking for whatever the tracks are missing."""
        sel = self.selected()
        rows = sel or self.rows
        no_names = sum(1 for r in rows if not (r["artist"] or "").strip() or not (r["title"] or "").strip())
        no_genre = sum(1 for r in rows if not (r["genre"] or "").strip())
        win = self.new_toplevel()
        win.title("Find missing info")
        win.transient(self)
        win.grab_set()
        scope = f"the {len(sel)} selected track(s)" if sel else f"all {len(self.rows)} tracks (select some first to limit it)"
        ttk.Label(win, text=f"What should it look for? ({scope})", padding=(14, 12, 14, 4)).pack(anchor="w")
        options = [
            ("names", f"Title and artist   ({no_names} missing one)",
             "Fills blank titles and artists from the file names, or guesses missing artists online.", self.on_fill_tags),
            ("genre", f"Genre   ({no_genre} blank)",
             "Suggests genres from the audio fingerprint (AcoustID and MusicBrainz) or from Discogs.", self.on_genre_scan),
            ("year", "Year",
             "Looks up the year a song was first released on Discogs (the Discogs choice in Find genres offers genre and year together).",
             self.on_discogs_scan),
            ("art", "Artwork", "Finds cover pictures and embeds them in the files.", self.on_artwork_scan)]
        choice = tk.StringVar(value=getattr(self, "missing_choice", "names"))
        for value, text, hint, _cmd in options:
            ttk.Radiobutton(win, text=text, variable=choice, value=value).pack(anchor="w", padx=14, pady=(8, 0))
            ttk.Label(win, text=hint, style="Muted.TLabel", wraplength=int(520 * UI_SCALE), justify="left").pack(anchor="w", padx=38)
        ttk.Label(win, text="BPM and key are not looked up here: they come from analysing the audio, which Serato and Rekordbox do.",
                  style="Muted.TLabel", wraplength=int(520 * UI_SCALE), justify="left").pack(anchor="w", padx=14, pady=(12, 0))

        def go():
            self.missing_choice = choice.get()
            cmd = next(c for v, _t, _h, c in options if v == choice.get())
            win.destroy()
            self.after(50, cmd)

        btns = ttk.Frame(win, padding=14)
        btns.pack(fill="x")
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="Continue", command=go, style="Accent.TButton").pack(side="right", padx=6)
        win.bind("<Escape>", lambda e: win.destroy())

    def on_discogs_scan(self, opts=None):
        """Genres and years from Discogs. `opts` comes from the Find genres window; without it, its own window asks."""
        if not crate.discogs_token():
            if messagebox.askyesno("Genres from Discogs", "This needs a free Discogs personal access token (it takes a minute to get). "
                                   "Set it up now?"):
                self.on_discogs_setup()
            return
        sel = self.selected()
        blank = [r for r in self.rows if not (r["genre"] or "").strip()]
        if opts is None:
            opts = self.discogs_options(len(sel), len(blank), len(self.rows))
        if not opts:
            return
        crate.save_setting("genre_level", opts["level"])
        rows = {"selected": sel, "blank": blank, "all": list(self.rows)}[opts["scope"]]
        if not rows:
            messagebox.showinfo("Genres from Discogs", "There are no tracks to scan.")
            return
        token, cache, level = crate.discogs_token(), crate.load_kv(self.con), opts["level"]

        def work(say):
            def progress(n, t, r):
                say(f"Track {n} of {t}: {r['artist'] or '?'} - {r['title'] or Path(r['path']).name}")
            try:
                results, errors = crate.scan_discogs(rows, token, level, cache, progress, self.cancel_evt)
                return results, errors, None, False
            except crate.GenreError as e:
                return getattr(e, "results", [None] * len(rows)), getattr(e, "errors", []), str(e), getattr(e, "bad_key", False)

        def done(res):
            results, errors, problem, bad_key = res
            crate.store_kv(self.con, cache)
            found = [(r, g) for r, g in zip(rows, results) if g and (g["genre"] or g["year"])]
            missing = sum(1 for g in results if g is not None and not (g["genre"] or g["year"]))
            skipped = sum(1 for g in results if g is None)
            if problem and bad_key:
                if messagebox.askyesno("Genres from Discogs", problem + "\n\nOpen the Discogs token setup now?"):
                    self.on_discogs_setup()
            elif problem:
                messagebox.showwarning("Genres from Discogs", problem)
            if not found:
                if not problem:
                    messagebox.showinfo("Genres from Discogs", "Nothing was found. " + (
                        f"{missing} track(s) were not on Discogs, or had no genre from your list. " if missing else "") + (
                        "The scan was cancelled before it got far. " if skipped else "") +
                        "Tracks need an artist and a title; edits and unreleased tracks are often not listed.")
                return
            props = [(r, g["genre"], {"conf": g["conf"], "note": g["note"] + (f"  ·  {g['evidence']}" if g["evidence"] else ""),
                                      "alts": [(name, f"{name}  ({score:.0f})") for name, score in g["alts"]],
                                      "also": [name for name, score in g["alts"] if score >= 1.5][:3],
                                      "year": g["year"], "have_year": g["have_year"]}) for r, g in found]
            notes = [f"{len(found)} of {len(rows)} track(s) were found on Discogs"]
            if missing:
                notes.append(f"{missing} were not found or had no usable genre")
            if skipped:
                notes.append(f"{skipped} were not reached")
            if errors:
                notes.append(f"{len(errors)} lookups failed")
            self.field_preview(props, "genre", "genre", "Genres from Discogs",
                               "; ".join(notes) + ". Check each suggestion: “How sure” says how well it is supported. Edit any genre, "
                               "skip the ones you do not want, then write.", "Write genres", grouping_option=True, year_option=True)

        self.run_bg(work, done, cancellable=True)

    # ---- cover art
    def artwork_options(self, selected, total):
        """Ask which tracks, whether to replace pictures, and how large. Returns {'scope', 'replace', 'size'} or None."""
        win = self.new_toplevel()
        win.title("Find artwork")
        win.transient(self)
        body = ttk.Frame(win, padding=16)
        body.pack(fill="both", expand=True)
        wrap = int(580 * UI_SCALE)
        ttk.Label(body, justify="left", wraplength=wrap,
                  text="Finds a front cover for each track and shows you the pictures before anything is written. Each song is "
                       "identified from its sound (AcoustID) and its cover comes from the Cover Art Archive, a free community "
                       "archive. If that has none, Deezer is asked by artist and title, and its answer is only used when it is "
                       "clearly the same song and version.").pack(anchor="w")
        ready = bool(crate.acoustid_key() and crate.find_fpcalc())
        ttk.Label(body, wraplength=wrap, justify="left", style="Muted.TLabel",
                  text=("AcoustID is set up, so songs are identified from their sound." if ready else
                        "AcoustID is not set up, so only the artist and title tags are used (through Deezer). Setting it up "
                        "finds many more covers, including for tracks with poor tags.")).pack(anchor="w", pady=(6, 0))
        scope = tk.StringVar(value="selected" if selected else "all")
        ttk.Label(body, text="Which tracks?").pack(anchor="w", pady=(12, 2))
        for value, text, n in (("selected", f"Selected tracks ({selected})", selected),
                               ("all", f"All tracks ({total}); the ones that already have a picture are skipped", total)):
            rb = ttk.Radiobutton(body, text=text, value=value, variable=scope)
            rb.pack(anchor="w")
            if n == 0:
                rb.state(["disabled"])
        replace = tk.BooleanVar(value=False)
        ttk.Checkbutton(body, text="Replace pictures that are already there", variable=replace).pack(anchor="w", pady=(6, 0))
        size = tk.StringVar(value=next(k for k, v in ART_LEVELS.items() if v == crate.load_settings().get("art_size", "medium")))
        ttk.Label(body, text="How large?").pack(anchor="w", pady=(12, 2))
        ttk.Combobox(body, textvariable=size, state="readonly", width=48, values=list(ART_LEVELS)).pack(anchor="w")
        ttk.Label(body, wraplength=wrap, justify="left", style="Muted.TLabel",
                  text="Searching takes a second or two per track. It runs in the background, Cancel keeps what was found, and "
                       "nothing is changed until you review the pictures and choose Embed.").pack(anchor="w", pady=(12, 0))
        out = {"v": None}

        def go():
            out["v"] = {"scope": scope.get(), "replace": replace.get(), "size": ART_LEVELS[size.get()]}
            win.destroy()

        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=(14, 0))
        if not ready:
            ttk.Button(btns, text="AcoustID key…", command=self.on_acoustid_setup).pack(side="left")
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="Start", style="Accent.TButton", command=go).pack(side="right", padx=6)
        win.grab_set()
        self.wait_window(win)
        return out["v"]

    def on_artwork_scan(self):
        sel = self.selected()
        opts = self.artwork_options(len(sel), len(self.rows))
        if not opts:
            return
        crate.save_setting("art_size", opts["size"])
        rows = sel if opts["scope"] == "selected" else list(self.rows)
        if not rows:
            messagebox.showinfo("Find artwork", "There are no tracks to search for.")
            return
        key = crate.acoustid_key()
        use_acoustid = bool(key and crate.find_fpcalc())
        cache, store = crate.load_kv(self.con), crate.ArtStore()

        def work(say):
            def progress(n, t, r):
                say(f"Track {n} of {t}: {r['artist'] or '?'} - {r['title'] or Path(r['path']).name}")
            try:
                results, errors = crate.scan_artwork(rows, key, opts["size"], opts["replace"], cache, store, progress,
                                                     self.cancel_evt, use_acoustid)
                return results, errors, None, False
            except crate.ArtworkError as e:
                return getattr(e, "results", [None] * len(rows)), getattr(e, "errors", []), str(e), getattr(e, "bad_key", False)

        def done(res):
            results, errors, problem, bad_key = res
            crate.store_kv(self.con, cache)                  # on this thread: the database belongs to it
            found = [(r, g) for r, g in zip(rows, results) if g and g["status"] == "found"]
            count = Counter(g["status"] if g else "skipped" for g in results)
            if problem and bad_key:
                if messagebox.askyesno("Find artwork", problem + "\n\nOpen the AcoustID key setup now?"):
                    self.on_acoustid_setup()
            elif problem:
                messagebox.showwarning("Find artwork", problem)
            if not found:
                if not problem:
                    messagebox.showinfo("Find artwork", "No artwork was found to add. " + (
                        f"{count['none']} track(s) had no cover in the archives. " if count["none"] else "") + (
                        f"{count['has']} already had a picture. " if count["has"] else "") + (
                        f"{count['unsupported']} are a file type pictures cannot be added to. " if count["unsupported"] else "") + (
                        "The search was cancelled before it got far." if count["skipped"] else ""))
                store.close()
                return
            notes = [f"Found a cover for {len(found)} of {len(rows)} track(s)"]
            for key_, text in (("has", "already had a picture"), ("none", "had no cover in the archives"),
                               ("unsupported", "are a file type pictures cannot be added to"), ("skipped", "were not reached")):
                if count[key_]:
                    notes.append(f"{count[key_]} {text}")
            if errors:
                notes.append(f"{len(errors)} lookups failed")
            self.artwork_preview(found, store, "; ".join(notes) + ".")

        self.run_bg(work, done, cancellable=True)

    def artwork_preview(self, found, store, summary):
        """Review the covers found before anything is written: see each picture, replace one with a picture file of
        your own, skip tracks, then embed."""
        win = self.new_toplevel()
        win.title("Cover art found")
        fit_window(win, 1180, 720)
        win.transient(self)
        win.grab_set()
        intro_label = ttk.Label(win, text=summary + " Select a track to see its picture. Skip any you do not want, or choose a "
                                "picture of your own for one, then embed.", padding=8, justify="left")
        intro_label.pack(anchor="w")
        wrap_to_window(win, intro_label)
        items, thumbs, shown = {}, {}, {"iid": None}

        def close():
            win.destroy()
            store.close()

        win.protocol("WM_DELETE_WINDOW", close)
        btns = ttk.Frame(win, padding=8)
        btns.pack(side="bottom", fill="x")
        panel = ttk.LabelFrame(win, padding=8, text="Selected track")
        panel.pack(side="bottom", fill="x", padx=8, pady=4)
        cols = [("file", "File name", 280), ("artist", "Artist", 170), ("title", "Title", 250), ("album", "Album tag", 190),
                ("found", "Cover found", 260), ("size", "Size", 90)]
        frame, tv = scrolled_tree(win, [c[0] for c in cols], name="preview_artwork", show="headings", selectmode="extended")
        for c, text, w in cols:
            tv.heading(c, text=text)
        frame.pack(fill="both", expand=True, padx=8)

        def vals(iid):
            it = items[iid]
            r = it["row"]
            w, h = it["dims"]
            return (Path(r["path"]).name, r["artist"] or "", r["title"] or "", r["album"] or "",
                    it["source"] + (f": {it['album']}" if it["album"] else ""), f"{w} × {h}" if w else "")

        for n, (r, g) in enumerate(found):
            items[str(n)] = {"row": r, "file": g["file"], "mime": g["mime"], "source": g["source"], "album": g["album"], "dims": g["dims"]}
            tv.insert("", "end", iid=str(n), values=vals(str(n)))
        autosize(tv, [c[0] for c in cols], [vals(i) for i in items], caps={"file": 480, "found": 420},
                 base={c[0]: c[2] for c in cols})
        pic = ttk.Label(panel, text="", anchor="center")
        pic.grid(row=0, column=0, rowspan=3, padx=(0, 12))
        detail, count_var = tk.StringVar(), tk.StringVar()
        ttk.Label(panel, textvariable=detail, justify="left", wraplength=int(760 * UI_SCALE)).grid(row=0, column=1, sticky="nw")
        ttk.Label(panel, text="", style="Muted.TLabel").grid(row=1, column=1)

        def selected_items():
            return [i for i in tv.selection() if i in items]

        def update_count():
            count_var.set(f"{len(selected_items())} of {len(items)} selected")

        def show(iid):
            it = items[iid]
            if it["file"] not in thumbs:
                small = crate.make_thumbnail(it["file"], store.folder, 180)
                try:
                    thumbs[it["file"]] = tk.PhotoImage(file=str(small)) if small else None
                except Exception:
                    thumbs[it["file"]] = None
            img = thumbs[it["file"]]
            pic.configure(image=img or "", text="" if img else "(no preview available)")
            w, h = it["dims"]
            detail.set(f"{Path(it['row']['path']).name}\nCover from {it['source']}" + (f": {it['album']}" if it["album"] else "") +
                       (f"   ({w} × {h} pixels)" if w else "") + "\n" + it["row"]["path"])

        def on_pick(_=None):
            sel = selected_items()
            shown["iid"] = sel[0] if len(sel) == 1 else None
            if len(sel) == 1:
                show(sel[0])
            else:
                pic.configure(image="", text="")
                detail.set(f"{len(sel)} tracks selected" if sel else "")
            update_count()

        def choose_other():
            iid = shown["iid"]
            if iid is None:
                messagebox.showinfo("Cover art", "Select one track first.")
                return
            path = filedialog.askopenfilename(parent=win, title="Choose a picture for this track",
                                              filetypes=[("Pictures", "*.jpg *.jpeg *.png"), ("All files", "*.*")])
            if not path:
                return
            try:
                data = Path(path).read_bytes()
            except OSError as e:
                messagebox.showerror("Cover art", f"Could not read that file: {e}")
                return
            if not crate.image_type(data):
                messagebox.showerror("Cover art", "That file is not a JPEG or PNG picture.")
                return
            it = items[iid]
            it.update(file=store.save(f"user:{path}", data), mime=crate.image_type(data), source="A picture you chose",
                      album="", dims=crate.image_size(data))
            tv.item(iid, values=vals(iid))
            show(iid)

        def skip():
            for iid in selected_items():
                items.pop(iid, None)
                tv.delete(iid)
            on_pick()

        def go():
            pairs = [(it["row"], it["file"]) for it in items.values()]
            if not pairs:
                messagebox.showinfo("Cover art", "Nothing to embed: every track is skipped.")
                return
            if not messagebox.askyesno("Embed artwork", f"Embed artwork in {len(pairs)} file(s)?\n\n"
                                       "Close Serato and Rekordbox first, and make sure you have a backup."):
                return
            win.destroy()
            self.write_artworks(pairs, store.close)

        tv.bind("<<TreeviewSelect>>", on_pick)
        ttk.Label(btns, textvariable=count_var).pack(side="left")
        ttk.Button(btns, text="Skip selected", command=skip).pack(side="left", padx=(12, 4))
        ttk.Button(btns, text="Choose another picture…", command=choose_other).pack(side="left", padx=4)
        ttk.Button(btns, text="Select all", command=lambda: tv.selection_set(tv.get_children())).pack(side="left", padx=4)
        ttk.Button(btns, text="Cancel", command=close).pack(side="right")
        ttk.Button(btns, text="Embed artwork", style="Accent.TButton", command=go).pack(side="right", padx=6)
        update_count()

    def write_artworks(self, pairs, cleanup=None):
        """Embed each picture in its track (the pairs are (row, picture file); you have already confirmed)."""
        self.stop_if_playing({r["path"] for r, _ in pairs})

        def work(say):
            rows, errors = [], []
            for n, (r, picture) in enumerate(pairs, 1):
                try:
                    crate.write_artwork(r["path"], Path(picture).read_bytes(), replace=True)
                    rows.append(crate.read_one(Path(r["path"])))
                except Exception as e:
                    errors.append(f"{Path(r['path']).name}: {e}")
                if n % 10 == 0:
                    say(f"Embedding artwork… {n}/{len(pairs)}")
            return rows, errors

        def done(res):
            rows, errors = res
            self.upsert(rows)
            self.reload()
            self.status.set(f"Added artwork to {len(rows)} file(s)")
            if cleanup:
                cleanup()
            if errors:
                messagebox.showwarning("Some files failed", "\n".join(errors[:15]))

        self.run_bg(work, done)

    # ---- clean / explicit in the title
    def content_options(self, selected, marked, where=""):
        """Ask how to put clean / explicit into titles. Returns {'scope', 'style', 'explicit', 'remove'} or None."""
        win = self.new_toplevel()
        win.title("Add Clean / Explicit to titles")
        win.transient(self)
        body = ttk.Frame(win, padding=16)
        body.pack(fill="both", expand=True)
        wrap = int(540 * UI_SCALE)
        ttk.Label(body, justify="left", wraplength=wrap,
                  text="Serato and Rekordbox cannot show this app's Content column (it is kept in this app, not in your files), "
                       "but they do show song titles. This writes “(Clean)” or “(Explicit)” into the title tag of tracks whose "
                       "Content you have set, so you can see it and search for it there. You review every new title first.").pack(anchor="w")
        scope = tk.StringVar(value="selected" if selected else "marked")
        ttk.Label(body, text="Which tracks?").pack(anchor="w", pady=(12, 2))
        for value, text, n in (("selected", f"Selected tracks ({selected})", selected), ("marked", f"All tracks marked Clean or Explicit{where} ({marked})", marked)):
            rb = ttk.Radiobutton(body, text=text, value=value, variable=scope)
            rb.pack(anchor="w")
            if n == 0:
                rb.state(["disabled"])
        style = tk.StringVar(value=next(k for k, v in CONTENT_STYLES.items() if v == crate.load_settings().get("content_style", "paren")))
        word = tk.StringVar(value=next(k for k, v in CONTENT_WORDS.items() if v == crate.load_settings().get("content_word", "Explicit")))
        mode = tk.StringVar(value="add")
        row = ttk.Frame(body)
        row.pack(anchor="w", pady=(12, 0))
        ttk.Label(row, text="Written like").grid(row=0, column=0, sticky="w", padx=(0, 8))
        ttk.Combobox(row, textvariable=style, state="readonly", width=26, values=list(CONTENT_STYLES)).grid(row=0, column=1, sticky="w")
        ttk.Label(row, text="Explicit tracks").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=(6, 0))
        ttk.Combobox(row, textvariable=word, state="readonly", width=26, values=list(CONTENT_WORDS)).grid(row=1, column=1, sticky="w", pady=(6, 0))
        ttk.Radiobutton(body, text="Add the labels", value="add", variable=mode).pack(anchor="w", pady=(12, 0))
        ttk.Radiobutton(body, text="Remove these labels from the titles instead (undo)", value="remove", variable=mode).pack(anchor="w")
        ttk.Label(body, text="File names are not changed. A title that already says Clean, Explicit or Dirty is left alone.",
                  style="Muted.TLabel", wraplength=wrap, justify="left").pack(anchor="w", pady=(10, 0))
        out = {"v": None}

        def go():
            out["v"] = {"scope": scope.get(), "style": CONTENT_STYLES[style.get()], "explicit": CONTENT_WORDS[word.get()], "remove": mode.get() == "remove"}
            win.destroy()

        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=(14, 0))
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="Preview the new titles…", style="Accent.TButton", command=go).pack(side="right", padx=6)
        win.grab_set()
        self.wait_window(win)
        return out["v"]

    def on_dupe_content_titles(self):
        """The same, from the Duplicates tab: for the tracks you selected here, or every track in the duplicate list."""
        self.on_content_titles(rows=[self.dupe_status[i][0] for i in self.dupe_targets()],
                               pool=[r for r, _ in self.dupe_status.values()], where=" in the duplicate list")

    def on_content_titles(self, rows=None, pool=None, where=""):
        sel = self.selected() if rows is None else rows
        marked = [r for r in (self.rows if pool is None else pool) if r["content"] in ("Clean", "Explicit")]
        opts = self.content_options(len(sel), len(marked), where)
        if not opts:
            return
        crate.save_setting("content_style", opts["style"])
        crate.save_setting("content_word", opts["explicit"])
        rows = sel if opts["scope"] == "selected" else marked
        props, no_title, unknown = [], 0, 0
        for r in rows:
            title = (r["title"] or "").strip()
            if not title:
                no_title += 1
                continue
            if not opts["remove"] and r["content"] not in ("Clean", "Explicit"):
                unknown += 1
                continue
            new = crate.remove_content_label(title) if opts["remove"] else crate.add_content_label(title, r["content"], opts["style"], opts["explicit"])
            if new != title and new:
                props.append((r, new, {}))
        if not props:
            why = [f"{no_title} have no title tag" if no_title else "", f"{unknown} have Content that is not Clean or Explicit" if unknown else ""]
            messagebox.showinfo("Add Clean / Explicit to titles", "Nothing to change. " + "; ".join(w for w in why if w) +
                                ("." if any(why) else "Every title already has its label (or has none to remove)."))
            return
        verb = "without the Clean / Explicit label" if opts["remove"] else "with Clean / Explicit added"
        self.field_preview(props, "title", "title", "New titles",
                           f"{len(props)} title(s) will be written {verb}. Edit any title, or skip the ones you want left alone.",
                           "Write titles")

    # ------------------------------------------------------------ the creature
    def pet_now(self):
        return time.time()

    def pet_ready(self):
        """Set the creature up the first time it is needed (its state is kept in the settings file)."""
        if "pet" in self.__dict__:
            return
        self.pet = cratepet.Pet(crate.load_settings().get("pet"))
        self.pet_saved = self.pet_snapshot()
        self.pet_stats, self.pet_dupes_left = cratepet.tidy_stats([]), 0
        self.pet_images, self.pet_ticks, self.pet_eating, self.pet_shown = {}, 0, None, None
        self.pet_say, self.pet_say_until, self.pet_toast_job, self.pet_action = "", 0.0, None, None
        self.house, self.house_xf, self.house_hits = pethouse.House(), None, []
        self.house.sync(self.pet.pets)

    def pet_snapshot(self):
        d = copy.deepcopy(self.pet.dump())
        d.pop("t", None)                                   # the clock and the belly are saved together, so it is enough
        d["stomach"] = round(d["stomach"])                 # to save when something other than a little hunger changed
        return d

    def pet_save(self):
        crate.save_setting("pet", self.pet.dump())
        self.pet_saved = self.pet_snapshot()

    def pet_refresh(self):
        """After every change to the library: how tidy is it now, and did the creature earn a meal? Never lets a problem
        here get in the way of the real work."""
        try:
            self.pet_ready()
            stats = cratepet.tidy_stats(self.rows)
            self.pet_stats = stats
            present = {crate.path_key(r["path"]) for r in self.rows} if self.pet.d["dupe_keys"] else None
            events = self.pet.update(stats, self.pet_now(), present)
            self.pet_dupes_left = self.pet.dupes_left(present) if present is not None else 0
            if events or self.pet_snapshot() != self.pet_saved:
                self.pet_save()
            for ev in events:
                if ev["kind"] == "meal":
                    self.pet_say, self.pet_say_until = cratepet.meal_line(ev), self.pet_now() + 40
                    if self.pet.species:
                        self.pet_eating = 0
                    self.house.feast()                       # everybody in the house comes to eat
                    self.pet_toast(f"{self.pet.name} ate! +{ev['gain']:.1f}% tidier")
                elif ev["kind"] == "hatch":
                    name = self.pet.pets[ev["index"]]["name"]
                    self.pet_say, self.pet_say_until = cratepet.hatch_line(ev["species"], ev["shiny"]), self.pet_now() + 60
                    self.pet_toast(f"{name} hatched: a {'shiny ' if ev['shiny'] else ''}{cratepet.SPECIES[ev['species']].lower()}!", 14000)
                    self.pet.select(ev["index"])
                    self.pet_shown = None
                elif ev["kind"] == "egg":
                    self.pet_toast("Your library earned room for another creature: a new egg!", 14000)
            self.pet_draw_panel()
            self.pet_draw()
        except Exception:
            import traceback
            self.log_lines(["The creature could not be updated:", traceback.format_exc()])

    def pet_note_dupes(self, groups):
        """A duplicate scan found these copies. Finding them feeds nothing; only copies that leave the library do."""
        try:
            self.pet_ready()
            self.pet.note_dupe_scan([crate.path_key(r["path"]) for _, g in groups for r in g[1:]])
            self.pet_save()
        except Exception:
            pass

    def pet_toast(self, text, ms=9000):
        var = self.__dict__.get("pet_toast_var")
        if var is None:
            return
        var.set(text)
        if self.pet_toast_job:
            self.after_cancel(self.pet_toast_job)
        self.pet_toast_job = self.after(ms, lambda: var.set(""))

    def pet_mood(self):
        return self.pet.mood(self.pet_stats["score"]) if self.pet_stats["n"] else "content"

    def pet_image(self, eating, beat, scale, bg):
        """The picture for one frame, made once and kept (a sprite is 16 x 16 squares, enlarged by a whole number)."""
        return self.pet_image_of(self.pet.cur, eating, beat, scale, bg)

    def pet_image_of(self, p, eating, beat, scale, bg, mood=None):
        species, shiny = (p["species"], p["shiny"]) if p else (None, False)
        level = self.pet.level_of(p) if p else 0
        mood = mood or self.pet_mood()
        crown = level >= cratepet.CROWN_LEVEL
        key = (species, shiny, mood, beat, eating, crown, scale, bg, P["mode"])
        img = self.pet_images.get(key)
        if img is None:
            pal = pet_palette(species, shiny)
            rows = cratepet.frame(species, mood, beat, level, eating, shiny)
            small = tk.PhotoImage(width=16, height=16)
            small.put(" ".join("{" + " ".join(pal[c] if c else P[bg] for c in row) + "}" for row in rows))
            img = self.pet_images[key] = small.zoom(scale, scale)
        return img

    def pet_draw(self):
        """Show the creature's current frame in the toolbar and on its tab."""
        if "pet" not in self.__dict__:
            return
        beat, level = (self.pet_ticks // 2) % cratepet.IDLE_BEATS, self.pet.level_of()
        shown = (self.pet.species, self.pet.shiny, self.pet_mood(), beat, self.pet_eating, level >= cratepet.CROWN_LEVEL, self.pet.d["sel"], P["mode"])
        if shown == self.pet_shown:
            return
        self.pet_shown = shown
        if self.__dict__.get("pet_mini") is not None:
            self.pet_mini.configure(image=self.pet_image(self.pet_eating, beat, PET_MINI_SCALE, "surface"))
        if self.__dict__.get("pet_big") is not None:
            self.pet_big.configure(image=self.pet_image(self.pet_eating, beat, pet_scale(level), "bg"))
        self.pet_draw_collection(beat)

    def pet_tick(self):
        """Advance the animation by one beat."""
        try:
            self.pet_ready()
            self.pet_ticks += 1
            if self.pet_eating is not None:
                self.pet_eating += 1
                if self.pet_eating >= cratepet.EAT_BEATS:
                    self.pet_eating = None
            self.pet_draw()
            self.after(PET_TICK_MS, self.pet_tick)
        except tk.TclError:
            pass

    def pet_current_say(self):
        if self.pet_say and self.pet_now() < self.pet_say_until:
            return self.pet_say
        return cratepet.say(self.pet_mood(), time.localtime(self.pet_now()).tm_yday, empty=not self.pet_stats["n"],
                            egg=self.pet.species is None)

    def pet_draw_panel(self):
        """Bring the creature's tab up to date: tidiness, belly, growth, what would help, recent meals."""
        if "pet_tab" not in self.__dict__:
            return
        st, pet = self.pet_stats, self.pet
        n, score, days, nxt = st["n"], st["score"], pet.days_of(), pet.next_level()
        lvl = pet.level_of()
        self.pet_title.set(f"{pet.name} the {'shiny ✨ ' if pet.shiny else ''}{cratepet.SPECIES[pet.species].lower()}"
                           if pet.species else f"{pet.name} (an egg)")
        today = time.strftime("%Y-%m-%d", time.localtime(self.pet_now()))
        self.pet_stage_var.set(f"Level {lvl}  ·  {days} day{'s' if days != 1 else ''} of care"
                               + (f"  ·  {nxt[1]} more day{'s' if nxt[1] != 1 else ''} to " + ("hatch" if lvl == 0 else f"level {nxt[0]}") if nxt else "  ·  top level")
                               + ("\nToday counts as a day of care" if today in pet.d["care_days"] else
                                  "\nA day counts once your library gets tidier"))
        cap, have = cratepet.capacity(n, score), len(pet.pets)
        peak = pet.d["peak_cap"]
        more = []
        if n and peak < cratepet.MAX_PETS:
            need_tidy = cratepet.tidy_for_next(peak, n)
            need_songs = cratepet.songs_for_next(peak, score)
            if need_tidy is not None:
                more.append(f"at your {n:,} songs, {need_tidy:.0f}% tidy")
            if need_songs is not None and need_songs > n:
                more.append(f"or about {need_songs:,} songs at {score:.0f}% tidy")
        self.pet_family_var.set(
            f"Room for {peak} creature{'s' if peak != 1 else ''}, you have {have}. "
            + ("That is the most there is." if peak >= cratepet.MAX_PETS else
               ("The next egg needs " + (", ".join(more) if more else "a bigger and tidier library") + ".") if n else "")
            + "\nRoom you have earned is kept, even if you delete songs.")
        self.pet_tab_title()
        self.pet_draw_collection((self.pet_ticks // 2) % cratepet.IDLE_BEATS)
        self.pet_score_var.set("–" if score is None else f"{score:.0f}%")
        self.pet_score_bar.configure(value=score or 0)
        for key, _label, _weight, _action in cratepet.DIMENSIONS:
            bar, var = self.pet_bars[key]
            frac = st["fractions"].get(key, 0.0) if n else 0.0
            bar.configure(value=frac * 100)
            var.set(f"{frac * 100:.0f}%  ({round(frac * n):,} of {n:,})" if n else "")
        self.pet_belly.configure(value=pet.stomach)
        self.pet_belly_var.set(f"{pet.stomach:.0f}%" + ("  (hungry)" if self.pet_mood() == "hungry" else ""))
        self.pet_say_var.set(self.pet_current_say())
        craving = cratepet.craving(st, self.pet_dupes_left)
        self.pet_action = craving[0] if craving else None
        self.pet_craving_var.set(f"What would help most right now: {craving[1]}." if craving else
                                 ("Nothing right now: everything is tidy!" if n else "Scan a folder to get started."))
        self.pet_action_btn.configure(text=cratepet.ACTIONS[craving[0]] if craving else "")
        self.pet_action_btn.state(["!disabled"] if craving else ["disabled"])
        meals = pet.d["meals"][-6:][::-1]
        self.pet_meals_var.set("\n".join(f"{time.strftime('%b %d', time.localtime(m.get('t', 0)))}   {m['text']}   (+{m.get('gain', 0):.1f}% tidier)"
                                         for m in meals) or "None yet: tidy something up and watch.")

    def pet_poke(self):
        self.pet_ready()
        self.pet_say, self.pet_say_until = cratepet.poke(self.pet.species, self.pet_ticks), self.pet_now() + 4
        self.pet_draw_panel()

    def pet_rename(self):
        self.pet_ready()
        name = self.ask_text("Name your creature", "What would you like to call it? (up to 20 characters)", self.pet.name)
        if name:
            self.pet.set_name(name)
            self.pet_save()
            self.pet_draw_panel()

    def pet_tab_title(self):
        try:
            self.nb.tab(self.pet_tab, text=self.pet.name if len(self.pet.pets) == 1 else "Pets")
        except tk.TclError:
            pass

    def pet_select(self, i):
        self.pet_ready()
        self.pet.select(i)
        self.pet_save()
        self.pet_shown = None
        self.pet_draw_panel()
        self.pet_draw()

    def pet_draw_collection(self, beat):
        """The row of small pictures of every creature and egg you have; click one to look at it."""
        box = self.__dict__.get("pet_collection")
        if box is None:
            return
        pets = self.pet.pets
        sig = (len(pets), tuple((p["species"], p["shiny"], self.pet.level_of(p) >= cratepet.CROWN_LEVEL) for p in pets),
               self.pet.d["sel"], beat, self.pet_mood(), P["mode"])
        if sig == self.__dict__.get("pet_coll_sig"):
            return
        self.pet_coll_sig = sig
        for w in box.winfo_children():
            w.destroy()
        self.pet_thumbs = []
        for i, p in enumerate(pets):
            img = self.pet_image_of(p, None, beat, 3, "bg")
            self.pet_thumbs.append(img)
            lab = ttk.Label(box, image=img, cursor="hand2", relief="solid" if i == self.pet.d["sel"] else "flat", borderwidth=2)
            lab.pack(side="left", padx=3)
            lab.bind("<Button-1>", lambda e, i=i: self.pet_select(i))

    def pet_do_action(self):
        run = {"tags": self.on_fill_tags, "genres": self.on_genre_scan, "content": self.on_content,
               "loudness": self.on_loudness, "dupes": self.on_dupes}.get(self.pet_action)
        if run:
            run()

    def show_pet(self):
        self.nb.select(self.pet_tab)

    def build_pet(self):
        self.pet_ready()
        f = ttk.Frame(self.nb)
        self.pet_tab = f
        self.nb.add(f, text=self.pet.name if len(self.pet.pets) <= 1 else "Pets")
        self.pet_title, self.pet_stage_var, self.pet_say_var = tk.StringVar(), tk.StringVar(), tk.StringVar()
        body = ttk.Frame(f, padding=int(14 * UI_SCALE))
        body.pack(fill="both", expand=True)
        # ---- left: the house (every creature has a room), then whoever is selected. The text under the house is packed
        # first, from the bottom, so a short window shrinks the house and never cuts the text off.
        left = ttk.Frame(body)
        left.pack(side="left", fill="both", expand=True, padx=(0, int(22 * UI_SCALE)))
        self.pet_collection = ttk.Frame(left)
        self.pet_collection.pack(side="bottom", anchor="w", pady=(8, 0))
        self.pet_coll_sig = None
        self.pet_family_var = tk.StringVar()
        who = ttk.Frame(left)
        who.pack(side="bottom", fill="x", pady=(8, 0))
        self.house_canvas = tk.Canvas(left, highlightthickness=0, bg=P["bg"],
                                      width=int(300 * UI_SCALE), height=int(170 * UI_SCALE))
        self.house_canvas.pack(fill="both", expand=True)
        self.house_canvas.bind("<Button-1>", self.house_click)
        self.house_sig = None
        # the creatures' words are in Silkscreen too, whichever font the rest of the app uses (if the system will load it)
        self.house_plates, self.house_text = [], []
        self.pet_big = ttk.Label(who)
        self.pet_big.pack(side="left", padx=(0, 14))
        self.pet_big.bind("<Button-1>", lambda e: self.pet_poke())
        txt = ttk.Frame(who)
        txt.pack(side="left", fill="x", expand=True)
        wrap = int(260 * UI_SCALE)
        ttk.Label(txt, textvariable=self.pet_title, font=pet_font(self, 13, "bold")).pack(anchor="w")
        ttk.Label(txt, textvariable=self.pet_stage_var, style="Muted.TLabel", justify="left", wraplength=wrap).pack(anchor="w", pady=(1, 4))
        ttk.Label(txt, textvariable=self.pet_say_var, justify="left", wraplength=wrap, font=pet_font(self, 10)).pack(anchor="w")
        ttk.Button(txt, text="Rename…", command=self.pet_rename).pack(anchor="w", pady=(6, 0))
        # ---- right: how tidy the library is, what would help, meals and how it works
        right = ttk.Frame(body)
        right.pack(side="left", fill="y")
        rw = int(400 * UI_SCALE)
        head = ttk.Frame(right)
        head.pack(fill="x")
        info_btn = ttk.Button(head, text="Info", command=self.pet_info_window)
        info_btn.pack(side="right")
        tip_bind(info_btn, "How the creatures are fed, and how many there can be.")
        ttk.Label(head, text="How tidy is your library?", font=ui_font(12, "bold")).pack(side="left")
        top = ttk.Frame(right)
        top.pack(fill="x", pady=(4, 12))
        self.pet_score_var = tk.StringVar()
        ttk.Label(top, textvariable=self.pet_score_var, font=ui_font(24, "bold")).pack(side="left", padx=(0, 14))
        self.pet_score_bar = ttk.Progressbar(top, maximum=100, length=int(220 * UI_SCALE))
        self.pet_score_bar.pack(side="left", fill="x", expand=True)
        grid = ttk.Frame(right)
        grid.pack(fill="x")
        self.pet_bars = {}
        for i, (key, label, _weight, _action) in enumerate(cratepet.DIMENSIONS):
            ttk.Label(grid, text=label).grid(row=i, column=0, sticky="w", pady=3, padx=(0, 12))
            bar = ttk.Progressbar(grid, maximum=100, length=int(150 * UI_SCALE))
            bar.grid(row=i, column=1, sticky="we", pady=3)
            var = tk.StringVar()
            ttk.Label(grid, textvariable=var, style="Muted.TLabel").grid(row=i, column=2, sticky="w", padx=(12, 0))
            self.pet_bars[key] = (bar, var)
        i = len(cratepet.DIMENSIONS)
        ttk.Label(grid, text="Belly").grid(row=i, column=0, sticky="w", pady=(10, 3))
        self.pet_belly = ttk.Progressbar(grid, maximum=100, length=int(150 * UI_SCALE))
        self.pet_belly.grid(row=i, column=1, sticky="we", pady=(10, 3))
        self.pet_belly_var = tk.StringVar()
        ttk.Label(grid, textvariable=self.pet_belly_var, style="Muted.TLabel").grid(row=i, column=2, sticky="w", padx=(12, 0), pady=(10, 3))
        grid.columnconfigure(1, weight=1)
        self.pet_craving_var = tk.StringVar()
        ttk.Label(right, textvariable=self.pet_craving_var, wraplength=rw, justify="left").pack(anchor="w", pady=(16, 4))
        self.pet_action_btn = ttk.Button(right, text="", command=self.pet_do_action)
        self.pet_action_btn.pack(anchor="w")
        ttk.Label(right, text="Recent meals", font=ui_font(11, "bold")).pack(anchor="w", pady=(16, 2))
        self.pet_meals_var = tk.StringVar()
        ttk.Label(right, textvariable=self.pet_meals_var, justify="left", wraplength=rw).pack(anchor="w")

        self.pet_draw_panel()
        self.pet_shown = None                                  # whatever was drawn before, draw it on the new tab too
        self.pet_draw()
        self.after(500, self.house_tick)
        self.after(700, self.check_startup_font)

    def check_startup_font(self):
        """If Silkscreen was wanted at start but did not load, try again now that the window is up, and say why if it still fails."""
        if getattr(self, "wanted_font", "") != "Silkscreen" or FONT_STATE["choice"] == "Silkscreen":
            return
        try:
            if self.choose_font("Silkscreen"):
                return
        except Exception as e:
            FONT_STATE["why"] = f"{FONT_STATE['why']} ({e})"
        msg = "Silkscreen could not be loaded, so the normal font is used. " + FONT_STATE["why"]
        try:
            self.log_lines([msg])
        except Exception:
            pass
        self.flash_status(msg[:200])

    def pet_info_window(self):
        """The long explanation (how they are fed, how many there can be) in a window of its own, so the page stays tidy."""
        old = getattr(self, "pet_info_win", None)
        try:
            if old is not None and old.winfo_exists():
                old.deiconify()
                old.lift()
                return
        except tk.TclError:
            pass
        win = self.pet_info_win = self.new_toplevel()
        win.title("How the creatures work")
        win.transient(self)
        win.bind("<Escape>", lambda e: win.destroy())
        box = ttk.Frame(win, padding=16)
        box.pack(fill="both", expand=True)
        wrap = int(520 * UI_SCALE)
        ttk.Label(box, text=cratepet.HOW_IT_WORKS, wraplength=wrap, justify="left").pack(anchor="w")
        ttk.Label(box, textvariable=self.pet_family_var, style="Muted.TLabel", wraplength=wrap, justify="left").pack(anchor="w", pady=(12, 0))
        ttk.Button(box, text="Close", command=win.destroy, style="Accent.TButton").pack(anchor="e", pady=(14, 0))
        win.update_idletasks()
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        win.geometry(f"+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}")
        win.minsize(w, h)

    # ---- the house
    def house_sprite(self, species, shiny, mood, beat, eating, snack, asleep, flip, crown, scale):
        """A creature's picture with see-through corners (so the room shows round it), made once and kept."""
        key = ("house", species, shiny, mood, beat, eating, snack, asleep, flip, crown, scale, P["mode"])
        img = self.pet_images.get(key)
        if img is None:
            pal = pet_palette(species, shiny)
            grid = cratepet.frame(species, mood, beat, cratepet.CROWN_LEVEL if crown else 1, eating, shiny, asleep, snack)
            if flip:
                grid = [row[::-1] for row in grid]
            small = tk.PhotoImage(width=16, height=16)
            for y, row in enumerate(grid):
                small.put("{" + " ".join(pal[c] if c else "#000000" for c in row) + "}", to=(0, y))
            for y, row in enumerate(grid):
                for x, c in enumerate(row):
                    if not c:
                        small.transparency_set(x, y, True)
            img = self.pet_images[key] = small.zoom(scale, scale)
        return img

    def house_tick(self):
        """Move the house along one step (only while it is on screen) and draw it."""
        try:
            if self.nb.select() == str(self.pet_tab):
                self.house.sync(self.pet.pets)
                self.house.step(self.pet_mood() == "hungry")
                self.house_draw()
                self.after(HOUSE_TICK_MS, self.house_tick)
            else:
                self.after(400, self.house_tick)
        except tk.TclError:
            pass
        except Exception:
            import traceback
            self.log_lines(["The creatures' house failed:", traceback.format_exc()])
            self.after(2000, self.house_tick)

    HOUSE_HUES = ("#5b6fd6", "#d66b8f", "#4fb08a", "#d6a64f", "#8f6bd6", "#4fa9d6")
    HOUSE_BLANKETS = ("#d6504f", "#4f8fd6", "#e0b341", "#58b56b", "#b565d6", "#e07b3a")

    def house_draw(self):
        """The dollhouse: chunky blocks only, so it looks like an 8-bit picture. The house itself is drawn when something
        about it changes (the size, a bowl filling, a name); only the creatures are redrawn every tick."""
        cv, house = self.house_canvas, self.house
        w, h = cv.winfo_width(), cv.winfo_height()
        if w < 80 or h < 80:
            return
        L = house.L
        MARGIN, ROOM_W, ROOM_H, STAIR_W, STEP, DOOR_H = (pethouse.MARGIN, pethouse.ROOM_W, pethouse.ROOM_H, pethouse.STAIR_W,
                                                           pethouse.STEP, pethouse.DOOR_H)
        s = min((w - 8) / L.W, (h - 8) / L.H)
        ox, oy = (w - L.W * s) / 2, (h - L.H * s) / 2
        self.house_xf = (ox, oy, s)
        q = max(2, int(round(4 * s)))                                     # the size of one "pixel" of the picture

        def sn(v):
            return int(round(v / q)) * q

        def X(x):
            return ox + x * s

        def Y(y):
            return oy + y * s

        def rect(x0, y0, x1, y1, fill, tag="bg"):
            a, b, c, d = sn(X(x0)), sn(Y(y0)), sn(X(x1)), sn(Y(y1))
            cv.create_rectangle(a, b, max(c, a + q), max(d, b + q), fill=fill, outline="", tags=tag)

        dark = cratepet.is_dark(P)
        pets = self.pet.pets
        names = tuple((p.get("name") or "", p.get("species") is None) for p in pets)
        sel = self.pet.d["sel"]
        hour = local_hour()
        phase, trip = sky_for(hour)
        sig = (w, h, P["mode"], L.n, house.bowl_full, sel, names, phase, int(hour * 4))
        if sig != self.house_sig:                                         # ---- the sky, then the house
            self.house_sig = sig
            cv.configure(bg=P["bg"])
            cv.delete("all")
            self.house_plates = []
            sky = SKIES[phase]
            gy = sn(Y(L.H - 26))                                          # where the grass starts
            bands = len(sky)
            for i, colr in enumerate(sky):
                cv.create_rectangle(0, i * gy // bands, w, (i + 1) * gy // bands + 1, fill=colr, outline="", tags="bg")

            def prect(x0, y0, x1, y1, fill):                              # a block in canvas pixels, on the same grid
                a, b = int(x0 // q) * q, int(y0 // q) * q
                cv.create_rectangle(a, b, max(int(x1 // q) * q, a + q), max(int(y1 // q) * q, b + q), fill=fill, outline="", tags="bg")

            rng = random.Random(7)
            stars = [(rng.random(), rng.random() * 0.8) for _ in range(34)]
            star_n = {"night": 34, "dawn": 8, "dusk": 10, "day": 0}[phase]
            for sx, sy in stars[:star_n]:
                prect(sx * w, sy * gy, sx * w + q, sy * gy + q, "#f4f1c8" if phase == "night" else "#fbe9d0")
            arc_x = q * 3 + trip * (w - q * 9)
            arc_y = gy - q * 5 - math.sin(math.pi * trip) * (gy - q * 12) * 0.85
            if phase == "night":                                          # the moon: a pale disc with a bite taken out
                prect(arc_x, arc_y, arc_x + q * 4, arc_y + q * 4, "#e8ecff")
                prect(arc_x - q, arc_y - q, arc_x + q * 3, arc_y + q * 3, "#e8ecff")
                prect(arc_x + q * 2, arc_y - q, arc_x + q * 5, arc_y + q * 2, sky[1])
            else:                                                         # the sun
                sun = "#fff2a8" if phase == "day" else "#ffb35a"
                prect(arc_x, arc_y - q, arc_x + q * 4, arc_y + q * 5, sun)
                prect(arc_x - q, arc_y, arc_x + q * 5, arc_y + q * 4, sun)
            if phase == "day":                                            # a few blocky clouds
                for cx, cy in ((0.12, 0.22), (0.62, 0.12), (0.84, 0.34)):
                    x0, y0 = cx * w, cy * gy
                    prect(x0, y0 + q, x0 + q * 7, y0 + q * 2, "#ffffff")
                    prect(x0 + q, y0, x0 + q * 5, y0 + q, "#ffffff")
                    prect(x0 + q * 2, y0 + q * 2, x0 + q * 9, y0 + q * 3, "#e9f4ff")
            tint = {"day": 0.0, "dawn": 0.18, "dusk": 0.22, "night": 0.55}[phase]
            grass_tone = blend("#3f9b5a", "#050918", tint)
            cv.create_rectangle(0, gy, w, h, fill=grass_tone, outline="", tags="bg")
            WOOD, WOOD_D, WOOD_L = "#8a5a33", "#5b3a1f", "#b07a46"
            ROOF, ROOF_D = "#a8443a", "#7a2f29"
            GRASS, GRASS_D = grass_tone, blend("#2f7a45", "#050918", tint)
            hw = L.W / 2
            rect(0, L.H - 26, L.W, L.H, GRASS)                            # grass
            for gx in range(0, int(L.W), 24):
                rect(gx, L.H - 26, gx + 8, L.H - 22, GRASS_D)
            for j in range(7):                                            # the roof: steps up to a point
                half = (hw + 12) * (1 - j / 7.5)
                rect(hw - half, 52 - 8 * (j + 1) + 6, hw + half, 52 - 8 * j + 6, ROOF if j % 2 == 0 else ROOF_D)
            rect(hw + hw * 0.45, 4, hw + hw * 0.45 + 18, 28, WOOD_D)      # the chimney
            rect(hw + hw * 0.45 - 4, 0, hw + hw * 0.45 + 22, 6, WOOD)
            rect(MARGIN - 8, 52 - 2, L.W - MARGIN + 8, 52 + 6, WOOD_D)    # under the roof
            rect(MARGIN - 8, 52, MARGIN, L.H - 26, WOOD_D)                # outer walls
            rect(L.W - MARGIN, 52, L.W - MARGIN + 8, L.H - 26, WOOD_D)
            if L.stairs:
                sx0 = MARGIN + L.cols * ROOM_W
                rect(sx0, 52 + 6, sx0 + STAIR_W, 52 + L.rows * ROOM_H, blend(P["surface"], "#000000", 0.35))
            for k in range(L.slots):
                x0, y0, x1, y1 = L.rect(k)
                fl, col = L.cell(k)
                fy = L.floor_y(fl)
                used = k < L.n
                hue = self.HOUSE_HUES[k % len(self.HOUSE_HUES)]
                wall = blend(P["surface"], hue, 0.30 if used else 0.06)
                stripe = blend(wall, "#ffffff" if dark else "#000000", 0.07)
                rect(x0, y0 + 6, x1, fy, wall)
                for sx in range(int(x0) + 8, int(x1), 32):                # wallpaper stripes
                    rect(sx, y0 + 6, sx + 12, fy, stripe)
                rect(x0, fy - 8, x1, fy, blend(wall, "#000000", 0.28))    # skirting board
                if col > 0:                                               # the wall to the room on the left, with a doorway
                    rect(x0 - 4, y0 + 6, x0 + 4, fy - DOOR_H, WOOD_D)
                    rect(x0 - 4, fy - DOOR_H, x0 + 4, fy - DOOR_H + 4, WOOD_L)
                if not used:
                    continue
                sp = L.spots(k)
                p = pets[k] if k < len(pets) else {}
                egg = not p.get("species")
                d = sp["dir"]
                # a window, a picture or a shelf with a plant
                kind = k % 3
                wx = (x0 + x1) / 2 + (-d) * 8
                if kind == 0:
                    rect(wx - 30, y0 + 22, wx + 30, y0 + 70, WOOD_L)
                    rect(wx - 26, y0 + 26, wx + 26, y0 + 66, sky[2])
                    rect(wx - 2, y0 + 26, wx + 2, y0 + 66, WOOD_L)
                    rect(wx - 26, y0 + 44, wx + 26, y0 + 48, WOOD_L)
                    if phase == "night":
                        rect(wx - 18, y0 + 32, wx - 14, y0 + 36, "#f4f1c8")
                        rect(wx + 12, y0 + 52, wx + 16, y0 + 56, "#f4f1c8")
                    elif phase == "day":
                        rect(wx + 8, y0 + 30, wx + 20, y0 + 40, "#ffe27a")
                    else:
                        rect(wx + 6, y0 + 52, wx + 20, y0 + 60, "#ffb35a")
                elif kind == 1:
                    rect(wx - 26, y0 + 24, wx + 26, y0 + 66, WOOD_D)
                    rect(wx - 22, y0 + 28, wx + 22, y0 + 62, blend(hue, P["surface"], 0.4))
                    rect(wx - 14, y0 + 48, wx + 14, y0 + 62, hue)
                    rect(wx + 2, y0 + 34, wx + 12, y0 + 44, "#ffe27a")
                else:
                    rect(wx - 34, y0 + 52, wx + 34, y0 + 58, WOOD)
                    rect(wx - 8, y0 + 30, wx + 8, y0 + 52, "#3fae6b")
                    rect(wx - 14, y0 + 38, wx - 8, y0 + 50, "#2f8a55")
                    rect(wx - 6, y0 + 46, wx + 6, y0 + 52, "#b5693a")
                lx = (x0 + x1) / 2 + d * 52                               # a hanging lamp
                rect(lx - 2, y0 + 6, lx + 2, y0 + 22, WOOD_D)
                rect(lx - 12, y0 + 22, lx + 12, y0 + 32, "#f2c94c")
                rect(lx - 6, y0 + 32, lx + 6, y0 + 36, "#fff3b0")
                rg = (x0 + x1) / 2                                        # a rug
                rect(rg - 44, fy - 5, rg + 44, fy, blend(hue, "#000000", 0.2))
                rect(rg - 36, fy - 4, rg + 36, fy - 1, blend(hue, "#ffffff", 0.2))
                bx, _ = sp["bed"]
                if egg:                                                   # a basket with straw
                    rect(bx - 26, fy - 14, bx + 26, fy, "#a0733f")
                    rect(bx - 22, fy - 18, bx + 22, fy - 14, "#d8b878")
                    rect(bx - 26, fy - 14, bx + 26, fy - 11, "#6b4a24")
                else:                                                     # a bed
                    rect(bx - 32, fy - 26, bx - 26, fy, WOOD_D)
                    rect(bx + 26, fy - 18, bx + 32, fy, WOOD_D)
                    rect(bx - 28, fy - 16, bx + 28, fy - 4, "#e9e9f2")
                    rect(bx - 28, fy - 12, bx + 28, fy - 4, self.HOUSE_BLANKETS[k % len(self.HOUSE_BLANKETS)])
                    rect(bx - 28 if d == 1 else bx + 12, fy - 22, bx - 12 if d == 1 else bx + 28, fy - 14, "#ffffff")
                for kind2, (px_, _py) in (("food", sp["food"]), ("water", sp["water"])):
                    rect(px_ - 13, fy - 10, px_ + 13, fy, "#6d6d78")
                    rect(px_ - 11, fy - 13, px_ + 11, fy - 9, "#8d8d99")
                    if kind2 == "water":
                        rect(px_ - 9, fy - 12, px_ + 9, fy - 8, "#4aa3ff")
                    elif house.bowl_full:
                        rect(px_ - 9, fy - 14, px_ + 9, fy - 8, "#c98b3c")
                        rect(px_ - 5, fy - 17, px_ + 3, fy - 13, "#e8b765")
                    else:
                        rect(px_ - 9, fy - 12, px_ + 9, fy - 8, "#3a3a44")
            for fl in range(L.rows):                                      # the floors, in wood
                fy = L.floor_y(fl)
                rect(MARGIN, fy, L.W - MARGIN, fy + 8, WOOD)
                rect(MARGIN, fy + 6, L.W - MARGIN, fy + 8, WOOD_D)
                for px_ in range(int(MARGIN), int(L.W - MARGIN), 40):
                    rect(px_, fy, px_ + 2, fy + 6, WOOD_D)
            if L.stairs:                                                  # the stairs: two flights with a landing, per floor
                sxm = L.stair_x()
                m = 6
                dx = (2 * STEP + 8) / m
                for fl in range(L.rows - 1):
                    lo_f, hi_f = L.floor_y(fl), L.floor_y(fl + 1)
                    mid_f = (lo_f + hi_f) / 2
                    for j in range(m):                                    # the lower flight, up to the right (solid)
                        x0_ = sxm - STEP - 4 + j * dx
                        top = lo_f + (mid_f - lo_f) * (j + 1) / m - 2
                        rect(x0_, top, x0_ + dx + 1, top + 4, WOOD_L)
                        rect(x0_, top + 4, x0_ + dx + 1, lo_f, WOOD)
                    rect(sxm + STEP - 4, mid_f - 2, sxm + STEP + 20, mid_f + 4, WOOD_L)   # the landing
                    for j in range(m):                                    # the upper flight, up to the left (steps only)
                        x0_ = sxm + STEP + 4 - (j + 1) * dx
                        top = mid_f + (hi_f - mid_f) * (j + 1) / m - 2
                        rect(x0_, top, x0_ + dx + 1, top + 4, WOOD_L)
                        rect(x0_, top + 4, x0_ + dx + 1, top + 8, WOOD_D)
            for k in range(L.n):                                          # names on little plates
                x0, y0, x1, y1 = L.rect(k)
                p = pets[k]
                nm = p.get("name") or ("egg" if not p.get("species") else "")
                if nm:
                    img = pixfont.text_image(tk, nm, "#ffffff" if k == sel else "#c9cfe6", edge="#10131f",
                                             scale=max(2, int(round(2 * s))))
                    self.house_plates.append(img)
                    cv.create_image(sn(X(x0 + 10)), sn(Y(y0 + 14)), image=img, anchor="w", tags="bg")
        # ---- the creatures
        cv.delete("dyn")
        self.house_text = []                                              # keeps the pictures of the words alive while shown
        text_px = max(2, int(round(2 * s)))                             # one pixel of the lettering
        z = max(2, int(round(3 * s)))
        beat = (house.ticks // 4) % cratepet.IDLE_BEATS
        mood = self.pet_mood()
        self.house_hits = []
        for c in sorted(house.cr, key=lambda o: o.y):
            p = pets[c.i] if c.i < len(pets) else None
            if p is None:
                continue
            level = self.pet.level_of(p)
            if c.egg:
                img = self.house_sprite(None, bool(p.get("shiny")), "content", beat, None, True, False, False, False, z)
                lift = 0
            else:
                ps = pethouse.pose(c, mood)
                img = self.house_sprite(c.kind, bool(p.get("shiny")), ps["mood"], beat, ps["eating"], ps["snack"], ps["asleep"],
                                        c.face < 0, level >= cratepet.CROWN_LEVEL, z)
                lift = ps["lift"]
            fx, fyy = X(c.x), Y(c.y)
            cv.create_rectangle(fx - 7 * z, fyy - 1, fx + 7 * z, fyy + max(2, z), fill=blend(P["bg"], "#000000", 0.35),
                                outline="", tags="dyn")
            top = Y(c.y - lift) + 2 * z
            cv.create_image(fx, top, image=img, anchor="s", tags="dyn")
            self.house_hits.append((c.i, fx, top - 8 * z, 9 * z))
            if c.say_left > 0 and c.say:
                img = pixfont.text_image(tk, c.say, "#ffffff", edge="#10131f", scale=text_px)      # Silkscreen, drawn pixel by pixel
                self.house_text.append(img)
                cv.create_image(fx, top - 15 * z, image=img, anchor="s", tags="dyn")

    def house_click(self, e):
        if not self.house_xf:
            return
        ox, oy, s = self.house_xf
        for i, cx, cy, r in sorted(self.house_hits, key=lambda h: (e.x - h[1]) ** 2 + (e.y - h[2]) ** 2):
            if (e.x - cx) ** 2 + (e.y - cy) ** 2 <= r * r:
                p = self.pet.pets[i]
                self.house.poke(i, cratepet.poke(p.get("species"), self.pet_ticks + i))
                if i != self.pet.d["sel"]:
                    self.pet_select(i)
                return
        lx, ly = (e.x - ox) / s, (e.y - oy) / s
        bowl = self.house.bowl_at(lx, ly)
        if bowl and bowl[0] == "food":
            if not self.house.treat(self.pet_mood() == "hungry"):
                self.flash_status("The bowls stay empty while the library is hungry: a tidier library is what feeds them.")
        elif bowl:
            self.house.thirst()
        else:
            self.house.call(lx, ly)

    # ------------------------------------------------------------ playlists
    PL_STATUS = {"have": "Have", "maybe": "Check", "other": "Other version", "missing": "Missing"}

    def build_playlists(self):
        f = ttk.Frame(self.nb)
        self.pl_tab = f
        self.nb.add(f, text="Playlists")
        # One row: add a playlist, match it again, export it. Renaming and deleting are on the playlist's right-click menu,
        # and comparing, playing and fixing a song on the song's right-click menu.
        top = ResponsiveBar(f, padding=(12, 10, 12, 8), menus=self.menus)
        top.frame.pack(fill="x")
        self.pl_add_btn = top.add_popup("Add playlist ▾", lambda: self.post_menu(self.pl_add_btn, self.fill_pl_add_menu),
                                        self.fill_pl_add_menu, side="left")
        top.add_button("Match again with my library", self.on_rematch, short="Match again")
        self.pl_export_btn = top.add_popup("Export ▾", lambda: self.post_menu(self.pl_export_btn, self.fill_pl_export_menu),
                                           self.fill_pl_export_menu, side="left")
        self.pl_info = tk.StringVar(value="Use “Add playlist” to compare a playlist with your library.")
        pl_note = ttk.Label(f, textvariable=self.pl_info, style="Muted.TLabel", padding=(14, 0, 14, 6), justify="left")
        pl_note.pack(fill="x")                                  # the summary has a row of its own, so it is never cut off
        wrap_to_window(f, pl_note)
        body = ttk.PanedWindow(f, orient="horizontal")                    # drag the divider to resize the list of playlists
        body.pack(fill="both", expand=True, padx=8, pady=(0, 6))
        left = ttk.Frame(body)
        self.pl_list = ttk.Treeview(left, show="tree", selectmode="browse", height=6)
        self.pl_list.column("#0", width=int(260 * UI_SCALE), minwidth=int(120 * UI_SCALE), stretch=True)
        lsb = ttk.Scrollbar(left, orient="vertical", command=self.pl_list.yview)
        self.pl_list.configure(yscrollcommand=lsb.set)
        lsb.pack(side="right", fill="y")
        self.pl_list.pack(side="left", fill="both", expand=True)
        right = ttk.Frame(body)
        mid, self.pl_tree = scrolled_tree(right, [c[0] for c in PL_COLS], name="playlist_items", choose=self.column_dialog,
                                          show="headings", selectmode="extended", height=6)
        mid.pack(fill="both", expand=True)
        body.add(left, weight=0)
        body.add(right, weight=1)
        self.pl_tree.on_refit = self.show_playlist
        for key, label, width in PL_COLS:
            self.pl_tree.heading(key, text=label)
            fix_width(self.pl_tree, key, width)
        self.pl_list.bind("<<TreeviewSelect>>", self.on_playlist_pick)
        self.pl_tree.bind("<Double-1>", self.on_pl_double, add="+")
        for seq in CONTEXT_SEQS:
            self.pl_tree.bind(seq, self.pl_popup)
            self.pl_list.bind(seq, self.pl_list_popup)
        self.style_tags()

    def fill_pl_add_menu(self, m):
        m.delete(0, "end")
        for label, cmd in (("Import CSV…", self.on_import_csv), ("Import link…", self.on_import_link),
                           ("My Spotify playlists…", self.on_spotify_mine), ("Paste a list…", self.on_import_text)):
            m.add_command(label=label, command=cmd)
        m.add_separator()
        m.add_command(label="New empty playlist", command=self.on_new_playlist)

    def fill_pl_export_menu(self, m):
        m.delete(0, "end")
        m.add_command(label="Export playlist (M3U8)…", command=self.on_export_m3u)
        m.add_command(label="Copy files to a folder…", command=self.on_copy_playlist)
        m.add_separator()
        m.add_command(label="Save songs I need as CSV…", command=self.on_export_needed)

    def build_playlist_menus(self):
        m = tip_menu(tk.Menu(self, tearoff=0, **menu_colors()))
        m.add_command(label="Play the file I have", command=self.on_pl_play)
        m.add_command(label="Compare with my file…", command=self.on_pl_compare)
        m.add_command(label="Show in folder", command=self.on_pl_show)
        m.add_separator()
        m.add_command(label="Pick the file for this song…", command=self.on_pl_pick_file)
        m.add_command(label="Use the track selected in the Library", command=self.on_pl_use_selected)
        m.add_command(label="Mark as missing", command=self.on_pl_mark_missing)
        m.add_command(label="Match this song again", command=self.on_pl_unlock)
        m.add_separator()
        m.add_command(label="Move up", command=lambda: self.on_pl_move(-1))
        m.add_command(label="Move down", command=lambda: self.on_pl_move(1))
        m.add_command(label="Remove from this playlist", command=self.on_pl_remove)
        m.add_separator()
        m.add_command(label="Copy “Artist - Title”", command=self.on_pl_copy_name)
        sub = tip_menu(tk.Menu(m, tearoff=0, **menu_colors()))
        for site in SEARCH_SITES:
            sub.add_command(label=site, command=lambda s=site: self.on_pl_search(s))
        m.add_cascade(label="Search for it on", menu=sub)
        self.plmenu = m
        lm = tip_menu(tk.Menu(self, tearoff=0, **menu_colors()))
        lm.add_command(label="Rename playlist…", command=self.on_pl_rename)
        lm.add_command(label="Delete playlist…", command=self.on_pl_delete)
        lm.add_separator()
        lm.add_command(label="Save songs I need as CSV…", command=self.on_export_needed)
        lm.add_command(label="Export playlist (M3U8)…", command=self.on_export_m3u)
        lm.add_command(label="Copy files to a folder…", command=self.on_copy_playlist)
        self.pllistmenu = lm
        self.menus += [m, sub, lm]

    # ---- showing playlists
    def pl_pid(self):
        c = self.pl_current
        return int(c[1:]) if c and c.startswith("p") else None

    def pl_name(self):
        pid = self.pl_pid()
        if pid is None:
            return "Songs I need"
        return next((p["name"] for p in crate.list_playlists(self.con) if p["id"] == pid), "playlist")

    def refresh_playlists(self, select=None):
        keep = select or self.pl_current
        self.pl_list.delete(*self.pl_list.get_children())
        self.pl_list.insert("", "end", iid="need", text=f"★  Songs I need (all playlists)  ·  {len(crate.songs_needed(self.con))}")
        for p in crate.list_playlists(self.con):
            self.pl_list.insert("", "end", iid=f"p{p['id']}", text=f"{p['name']}  ·  {p['have']} of {p['total']} have")
        ids = self.pl_list.get_children()
        if keep not in ids:
            keep = ids[1] if len(ids) > 1 else ids[0]
        self.pl_current = keep
        self.pl_list.selection_set(keep)
        self.show_playlist()

    def on_playlist_pick(self, _=None):
        sel = self.pl_list.selection()
        if sel and sel[0] != self.pl_current:
            self.pl_current = sel[0]
            self.show_playlist()

    def show_playlist(self):
        self.pl_tree.delete(*self.pl_tree.get_children())
        self.pl_items = {}
        cur = self.pl_current
        if cur == "need":
            entries = crate.songs_needed(self.con)
        elif self.pl_pid() is not None:
            entries = [dict(e) for e in crate.playlist_entries(self.con, self.pl_pid())]
        else:
            entries = []
        by_path = {r["path"]: r for r in self.rows}
        keys = [c[0] for c in COLS]
        sizing = []
        counts = Counter()
        for n, e in enumerate(entries, 1):
            iid = f"i{e['id']}"
            lib = by_path.get(e.get("path"))
            cells = dict(zip(keys, self.fmt(lib))) if lib is not None else {}
            status = e.get("status") or "missing"
            counts[status] += 1
            vals = (n if cur != "need" else "", self.PL_STATUS.get(status, status), e.get("title") or "", e.get("artist") or "",
                    e.get("album") or "", fmt_secs(e.get("duration")), e.get("note") or "",
                    Path(e["path"]).name if e.get("path") else "", cells.get("song_key", ""), cells.get("bpm", ""),
                    ", ".join(e["playlists"]) if e.get("playlists") else "")
            self.pl_items[iid] = e
            self.pl_tree.insert("", "end", iid=iid, tags=(status,), values=vals)
            sizing.append(vals)
        if sizing:
            autosize(self.pl_tree, [c[0] for c in PL_COLS], sizing,
                     caps={"title": 420, "artist": 300, "album": 280, "note": 360, "match": 420, "playlist": 320},
                     base={c[0]: c[2] for c in PL_COLS})
        if cur == "need":
            self.pl_info.set(f"{len(entries)} song(s) you do not fully have, from all playlists" if entries
                             else "You have every song on your playlists.")
        elif entries:
            self.pl_info.set(f"{len(entries)} songs  ·  {counts['have']} have  ·  {counts['maybe']} to check  ·  "
                             f"{counts['other']} other version  ·  {counts['missing']} missing")
        else:
            self.pl_info.set("Use “Add playlist” to compare a playlist with your library." if not self.pl_pid() else "This playlist is empty.")

    def pl_selected(self):
        return [self.pl_items[i] for i in self.pl_tree.selection() if i in self.pl_items]

    def row_for_path(self, path):
        return next((r for r in self.rows if r["path"] == path), None)

    def pl_playable(self, e):
        """A row play_row can use for this playlist song, or None."""
        if not e.get("path"):
            return None
        return self.row_for_path(e["path"]) or {"path": e["path"], "title": e.get("title"), "artist": e.get("artist"),
                                               "duration": e.get("duration")}

    # ---- comparing a playlist song with your file
    def get_index(self):
        if self.library_index is None:
            self.library_index = crate.LibraryIndex(self.rows)
        return self.library_index

    def on_pl_double(self, e=None):
        """Double-click: compare when the match needs checking, otherwise play."""
        if e is not None and self.pl_tree.identify_region(e.x, e.y) != "cell":
            return                                           # (a double-click on a column edge fits the column instead)
        items = self.pl_selected()
        if items and items[0].get("status") in ("maybe", "other") and self.pl_pid() is not None:
            self.on_pl_compare()
        else:
            self.on_pl_play()

    def compare_rows(self, item, row):
        """[(label, what the playlist has, what your file has, 'same' | 'differs' | 'unknown' | 'info')]."""
        c = dict(zip(COL_KEYS, self.fmt(row)))
        want_title, want_artist = item.get("title") or "", item.get("artist") or ""
        have_title, have_artist = row["title"] or Path(row["path"]).stem, row["artist"] or ""
        credits = [m.group(1) for m in crate.FEAT_CREDIT.finditer(want_title)]
        art_e, art_r = crate.artist_keys(want_artist, *credits), crate.artist_set(row)
        words_e, words_r = crate.artist_words(want_artist, *credits), crate.row_artist_words(row)
        wb, wv = crate.name_parts(want_title)
        bases, hv = crate.row_parts(row)
        words_match = any(crate.playlist_title_match(wb, s, art_e, art_r, words_e, words_r) for s in bases)
        version_same = crate.version_signature(wv) == hv
        title_flag = "same" if words_match and version_same else "differs"
        title_note = "" if title_flag == "same" else ("  (same song, a different version)" if words_match else "")
        if not art_e or not art_r:
            artist_flag, artist_note = "unknown", ""
        elif crate.credits_same(crate._credit_keys([want_artist, *credits]), crate.artist_credits(row)):
            artist_flag, artist_note = "same", ""
        elif crate.artists_compatible(art_e, art_r):
            artist_flag, artist_note = "differs", "  (a different set of artists, such as a guest on one version)"
        else:
            artist_flag, artist_note = "differs", ""
        wl, hl = item.get("duration"), row["duration"]
        if wl and hl:
            delta = hl - wl
            length_flag = "same" if abs(delta) <= 3 else "differs"
            length_note = "" if length_flag == "same" else f"  ({'+' if delta > 0 else '-'}{fmt_time(round(abs(delta)))})"
        else:
            length_flag, length_note = "unknown", ""
        album_flag = "unknown"
        if item.get("album") and row["album"]:
            album_flag = "same" if crate.norm(item["album"]) == crate.norm(row["album"]) else "differs"
        return [("Title", want_title, have_title + title_note, title_flag), ("Artist", want_artist, have_artist + artist_note, artist_flag),
                ("Album", item.get("album") or "", row["album"] or "", album_flag),
                ("Length", fmt_secs(wl), c["duration"] + length_note, length_flag),
                ("Quality", "", f"{c['ext']}  {c['bitrate']} kbps  {c['sample_rate']}".strip(), "info"),
                ("BPM / key", "", f"{c['bpm']}  {c['song_key']}".strip(), "info"), ("Clean / explicit", "", c["content"], "info"),
                ("File", "", c["filename"], "info"), ("Folder", "", c["folder"], "info")]

    def on_pl_compare(self):
        items = self.pl_selected()
        if len(items) != 1:
            messagebox.showinfo("Compare", "Select one song to compare.")
            return
        if self.pl_pid() is None:
            messagebox.showinfo("Compare", "Open the playlist itself on the left to compare a song.")
            return
        item = dict(items[0])
        cands = crate.match_candidates(item, self.get_index(), self.saved_prefer())
        have = self.row_for_path(item.get("path")) if item.get("path") else None
        if have is not None and all(c["row"]["path"] != have["path"] for c in cands):
            cands.insert(0, {"row": have, "status": item.get("status"), "note": item.get("note") or ""})
        if not cands:
            messagebox.showinfo("Compare", "No file in your library looks like this song. You can search for it online from "
                                "the right-click menu, or use “Pick the file for this song…”.")
            return
        self.compare_dialog(item, cands)

    def compare_dialog(self, item, cands):
        win = self.new_toplevel()
        win.title("Compare with your file")
        win.transient(self)
        body = ttk.Frame(win, padding=14)
        body.pack(fill="both", expand=True)
        artist = f" by {item['artist']}" if item.get("artist") else ""
        ttk.Label(body, text=f"Is this your file for “{item['title']}”{artist}?").pack(anchor="w")
        why = item.get("note") or {"maybe": "needs a check", "other": "you only have a different version"}.get(item.get("status"), "")
        ttk.Label(body, text=("Why it is here: " + why) if why else "", style="Muted.TLabel").pack(anchor="w", pady=(0, 8))
        status_text = {"have": "match", "maybe": "check", "other": "other version"}

        def label_for(c):
            r = c["row"]
            return (f"{r['artist'] or '?'} - {r['title'] or Path(r['path']).stem}   ·   {fmt_len(r)}   ·   {str(r['ext']).lstrip('.')} "
                    f"{r['bitrate'] or ''}   ·   {crate.first_folder(r['path'], ROOTS)}   ·   {status_text.get(c['status'], '')}")

        pick = tk.StringVar(value=label_for(cands[0]))
        cur = {"i": 0}
        if len(cands) > 1:
            ttk.Label(body, text=f"{len(cands)} files could be this song. Choose which to compare:").pack(anchor="w")
            cb = ttk.Combobox(body, textvariable=pick, state="readonly", width=100, values=[label_for(c) for c in cands])
            cb.pack(anchor="w", pady=(2, 8))
        grid = ttk.Frame(body)
        grid.pack(fill="x")

        def draw():
            for w in grid.winfo_children():
                w.destroy()
            for col, head in enumerate(("", "The playlist song", "Your file")):
                ttk.Label(grid, text=head, style="Muted.TLabel").grid(row=0, column=col, sticky="w", padx=(0, 18))
            for n, (label, want, have, flag) in enumerate(self.compare_rows(item, cands[cur["i"]]["row"]), 1):
                ttk.Label(grid, text=label).grid(row=n, column=0, sticky="w", padx=(0, 18), pady=2)
                ttk.Label(grid, text=want).grid(row=n, column=1, sticky="w", padx=(0, 18))
                colors = {"same": (P["keep_bg"], P["keep_fg"], "✓  "), "differs": (P["extra_bg"], P["extra_fg"], "≠  ")}.get(flag)
                if colors:
                    tk.Label(grid, text=colors[2] + have, bg=colors[0], fg=colors[1], padx=6, anchor="w").grid(row=n, column=2, sticky="we", pady=1)
                else:
                    ttk.Label(grid, text=have, style="Muted.TLabel" if flag == "unknown" else "TLabel").grid(row=n, column=2, sticky="w")

        def chose(*_):
            labels = [label_for(c) for c in cands]
            if pick.get() in labels:
                cur["i"] = labels.index(pick.get())
                draw()

        pick.trace_add("write", chose)
        draw()
        ttk.Label(body, text="Green = matches the playlist song, orange = differs, grey = not known. A different length, or "
                  "“a different version”, often means a re-recording, a remix or an edit.", style="Muted.TLabel",
                  wraplength=int(700 * UI_SCALE), justify="left").pack(anchor="w", pady=(8, 4))
        self.audition_bar(body, lambda: cands[cur["i"]]["row"]).pack(fill="x", pady=(6, 4))
        online = ttk.Frame(body)
        online.pack(fill="x", pady=(2, 6))
        ttk.Label(online, text="Hear the playlist version:").pack(side="left")
        for site in SEARCH_SITES:
            ttk.Button(online, text=site, command=lambda s=site: self.search_online(item, s)).pack(side="left", padx=4)

        def yes():
            r = cands[cur["i"]]["row"]
            crate.set_item_match(self.con, item["id"], "have", r["path"], "confirmed by you", True)
            win.destroy()
            self.refresh_playlists()

        def no():
            r = cands[cur["i"]]["row"]
            crate.set_item_match(self.con, item["id"], "missing", None, f"not “{Path(r['path']).name}” (you checked)", True)
            win.destroy()
            self.refresh_playlists()

        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=(10, 0))
        ttk.Button(btns, text="Close", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="No, a different song", command=no).pack(side="right", padx=6)
        ttk.Button(btns, text="Yes, this is the song", style="Accent.TButton", command=yes).pack(side="right", padx=6)
        win.grab_set()

    def search_online(self, item, site):
        template, quote = SEARCH_SITES[site]
        webbrowser.open(template.format(q=quote(f"{item.get('artist') or ''} {item.get('title') or ''}".strip())))

    # ---- importing
    def saved_prefer(self):
        v = crate.load_settings().get("playlist_prefer", "quality")
        return v if v in PREFER_LABELS else "quality"

    def ask_text(self, title, prompt, initial=""):
        """A themed one-line question. Returns the text, or None if cancelled."""
        win = self.new_toplevel()
        win.title(title)
        win.transient(self)
        win.resizable(False, False)
        ttk.Label(win, text=prompt, wraplength=int(420 * UI_SCALE), justify="left").pack(padx=16, pady=(14, 4), anchor="w")
        var = tk.StringVar(value=initial)
        entry = ttk.Entry(win, textvariable=var, width=52)
        entry.pack(padx=16, pady=4)
        out = {"v": None}

        def ok(_=None):
            out["v"] = var.get().strip() or None
            win.destroy()

        row = ttk.Frame(win, padding=12)
        row.pack(fill="x")
        ttk.Button(row, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(row, text="OK", style="Accent.TButton", command=ok).pack(side="right", padx=6)
        entry.bind("<Return>", ok)
        entry.focus_set()
        win.grab_set()
        self.wait_window(win)
        return out["v"]

    def on_import_csv(self):
        path = filedialog.askopenfilename(title="Choose a playlist file",
                                          filetypes=[("Playlist files", "*.csv *.tsv *.txt"), ("All files", "*.*")])
        if not path:
            return
        try:
            headers, rows = crate.read_table(path)
        except crate.PlaylistError as e:
            messagebox.showerror("Import playlist", str(e))
            return
        except Exception as e:
            messagebox.showerror("Import playlist", f"Could not read that file: {e}")
            return
        self.import_csv_dialog(Path(path), headers, rows)

    def import_csv_dialog(self, path, headers, rows):
        win = self.new_toplevel()
        win.title("Import playlist")
        win.transient(self)
        body = ttk.Frame(win, padding=14)
        body.pack(fill="both", expand=True)
        has_head = tk.BooleanVar(value=crate.has_header(headers))
        name = tk.StringVar(value=path.stem)
        prefer = tk.StringVar(value=PREFER_LABELS[self.saved_prefer()])
        fields = [("title", "Song title"), ("artist", "Artist"), ("album", "Album"), ("duration", "Length"),
                  ("playlist", "Playlist name column")]
        choice = {k: tk.StringVar() for k, _ in fields}
        info = tk.StringVar()
        ttk.Label(body, text=f"File: {path.name}", style="Muted.TLabel").grid(row=0, column=0, columnspan=4, sticky="w")
        ttk.Label(body, text="Playlist name").grid(row=1, column=0, sticky="w", pady=(10, 2))
        ttk.Entry(body, textvariable=name, width=40).grid(row=1, column=1, columnspan=3, sticky="we", pady=(10, 2))
        ttk.Checkbutton(body, text="The first row holds column names", variable=has_head).grid(
            row=2, column=0, columnspan=4, sticky="w", pady=4)
        combos = {}
        for n, (key, label) in enumerate(fields):
            r, c = 3 + n // 2, (n % 2) * 2
            ttk.Label(body, text=label).grid(row=r, column=c, sticky="w", padx=(0, 6), pady=2)
            combos[key] = ttk.Combobox(body, textvariable=choice[key], state="readonly", width=26)
            combos[key].grid(row=r, column=c + 1, sticky="we", padx=(0, 12), pady=2)
        ttk.Label(body, text="If I own several copies, prefer").grid(row=6, column=0, columnspan=2, sticky="w", pady=(8, 2))
        ttk.Combobox(body, textvariable=prefer, state="readonly", width=20, values=list(PREFER_LABELS.values())).grid(
            row=6, column=2, sticky="w", pady=(8, 2))
        ttk.Label(body, textvariable=info).grid(row=7, column=0, columnspan=4, sticky="w", pady=(10, 2))
        prev = ttk.Treeview(body, columns=("title", "artist", "album", "length"), show="headings", height=7)
        for c, label, w in (("title", "Title", 260), ("artist", "Artist", 180), ("album", "Album", 180), ("length", "Length", 60)):
            prev.heading(c, text=label)
            prev.column(c, width=int(w * UI_SCALE), stretch=False)
        prev.grid(row=8, column=0, columnspan=4, sticky="nsew")

        def table():
            if has_head.get():
                return headers, rows
            return [f"Column {i + 1}" for i in range(len(headers))], [headers] + rows

        def pick(value):
            return None if not value or value == "(none)" else int(value.split(":")[0]) - 1

        def gather():
            hs, rs = table()
            mapping = {k: pick(choice[k].get()) for k, _ in fields}
            unit = crate.duration_unit(hs[mapping["duration"]]) if mapping["duration"] is not None else None
            return crate.table_to_items(hs, rs, mapping, unit)

        def update(*_):
            groups = gather()
            total = sum(len(v) for v in groups.values())
            shown = next(iter(groups.values()), [])
            prev.delete(*prev.get_children())
            for n, it in enumerate(shown[:7]):
                prev.insert("", "end", iid=str(n), values=(it["title"], it["artist"], it["album"], fmt_secs(it["duration"])))
            extra = f" in {len(groups)} playlists" if len(groups) > 1 else ""
            info.set(f"{total} songs found{extra}. First rows:" if total else "No songs found yet: choose the Song title column.")

        def auto(*_):
            hs, _ = table()
            m = crate.auto_map(hs) if has_head.get() else ({"title": 0} if len(hs) == 1 else {})
            labels = ["(none)"] + [f"{i + 1}: {h}" for i, h in enumerate(hs)]
            for key, _l in fields:
                combos[key].configure(values=labels)
                choice[key].set(labels[m[key] + 1] if m.get(key) is not None else "(none)")
            update()

        def do_import():
            groups = gather()
            if not groups:
                messagebox.showinfo("Import playlist", "No songs found. Choose which column holds the song title.")
                return
            crate.save_setting("playlist_prefer", PREFER_KEYS[prefer.get()])
            if list(groups) == [None]:
                named = [(name.get().strip() or path.stem, groups[None])]
            else:
                named = [(k or path.stem, v) for k, v in groups.items()]
            win.destroy()
            self.finish_import(named, path.name, PREFER_KEYS[prefer.get()])

        btns = ttk.Frame(body)
        btns.grid(row=9, column=0, columnspan=4, sticky="e", pady=(12, 0))
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="Import these songs", style="Accent.TButton", command=do_import).pack(side="right", padx=6)
        for v in choice.values():
            v.trace_add("write", update)
        has_head.trace_add("write", auto)
        auto()
        win.grab_set()

    def on_import_text(self):
        win = self.new_toplevel()
        win.title("Paste a list of songs")
        win.transient(self)
        body = ttk.Frame(win, padding=14)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Paste one song per line, for example “Daft Punk - One More Time”. Numbers at the start of a line are ignored.",
                  wraplength=int(520 * UI_SCALE), justify="left").pack(anchor="w")
        name = tk.StringVar(value="Pasted playlist")
        order = tk.StringVar(value="Artist - Title")
        row = ttk.Frame(body)
        row.pack(fill="x", pady=8)
        ttk.Label(row, text="Playlist name").pack(side="left")
        ttk.Entry(row, textvariable=name, width=28).pack(side="left", padx=6)
        ttk.Combobox(row, textvariable=order, state="readonly", width=14, values=list(TEXT_ORDERS)).pack(side="left", padx=6)
        text = tk.Text(body, width=70, height=14, bg=P["surface"], fg=P["text"], insertbackground=P["text"], relief="flat",
                       highlightthickness=1, highlightbackground=P["border"], highlightcolor=P["accent"])
        text.pack(fill="both", expand=True)

        def do_import():
            items = crate.parse_text_list(text.get("1.0", "end"), TEXT_ORDERS[order.get()])
            if not items:
                messagebox.showinfo("Paste a list", "Paste at least one song first.")
                return
            win.destroy()
            self.finish_import([(name.get().strip() or "Pasted playlist", items)], "pasted list", self.saved_prefer())

        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=(10, 0))
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="Import these songs", style="Accent.TButton", command=do_import).pack(side="right", padx=6)
        win.grab_set()

    def on_import_link(self):
        url = self.ask_text("Import from a link", "Paste a playlist link. Deezer links are read directly. Spotify links work for "
                            "playlists you own or collaborate on (you connect your account once). Other services explain how "
                            "to export a file.")
        if url:
            self.import_link(url)

    def import_link(self, url):
        if crate.identify_service(url) == "spotify" and not crate.spotify_connected():
            self.on_spotify_connect(then=lambda: self.import_link(url))
            return

        def work(say):
            say("Reading the playlist…")
            try:
                return ("ok",) + crate.playlist_from_link(url)
            except crate.PlaylistError as e:
                return ("error", e)

        def done(res):
            if res[0] == "error":
                if getattr(res[1], "needs_login", False):             # the Spotify login ran out
                    self.on_spotify_connect(then=lambda: self.import_link(url))
                else:
                    self.explain_link_error(res[1])
                return
            _, name, items = res
            self.finish_import([(name, items)], url, self.saved_prefer())

        self.run_bg(work, done)

    def on_spotify_connect(self, then=None):
        """Connect your Spotify account (once). Calls then() when it is connected."""
        win = self.new_toplevel()
        win.title("Connect Spotify")
        win.transient(self)
        body = ttk.Frame(win, padding=16)
        body.pack(fill="both", expand=True)
        wrap = int(580 * UI_SCALE)
        ttk.Label(body, justify="left", wraplength=wrap,
                  text="Spotify only lets an app read the playlists that you own or collaborate on, not other people's public "
                       "playlists and not Spotify's own. To connect your account you need your own free developer app. It "
                       "takes about three minutes:").pack(anchor="w")
        ttk.Label(body, justify="left", wraplength=wrap,
                  text="1.  Open the Spotify developer dashboard and log in. The account that owns the app needs Spotify "
                       "Premium (Spotify's rule).\n"
                       "2.  Click Create app. Name it anything. For Redirect URI enter exactly  " + crate.SPOTIFY_REDIRECT +
                       "  and tick “Web API”.\n"
                       "3.  Open the app's Settings and copy its Client ID into the box below.\n"
                       "4.  Click Connect. Your browser opens Spotify's login page: approve it, then come back here.").pack(
            anchor="w", pady=10)
        row = ttk.Frame(body)
        row.pack(fill="x", pady=4)

        def copy_redirect():
            self.clipboard_clear()
            self.clipboard_append(crate.SPOTIFY_REDIRECT)
            status.set("Copied the redirect address.")

        ttk.Button(row, text="Open the Spotify dashboard", command=lambda: webbrowser.open(crate.SPOTIFY_DASHBOARD)).pack(side="left")
        ttk.Button(row, text="Copy the redirect address", command=copy_redirect).pack(side="left", padx=6)
        ttk.Label(body, text="Client ID").pack(anchor="w", pady=(10, 2))
        cid = tk.StringVar(value=crate.spotify_client_id())
        ttk.Entry(body, textvariable=cid, width=54).pack(anchor="w")
        status = tk.StringVar(value="Connected. You can connect again to switch accounts." if crate.spotify_connected() else "")
        ttk.Label(body, textvariable=status, style="Muted.TLabel", wraplength=wrap, justify="left").pack(anchor="w", pady=(10, 0))
        closed = {"v": False}

        def close():
            closed["v"] = True
            self.cancel_evt.set()                                   # stops waiting for the browser
            win.destroy()

        def connect():
            status.set("Waiting for you to approve the login in your browser…")

            def work(say):
                say("Waiting for Spotify…")
                try:
                    return ("ok", crate.spotify_login(cid.get(), stop=self.cancel_evt))
                except crate.PlaylistError as e:
                    return ("error", e)

            def done(res):
                if closed["v"]:
                    return
                if res[0] == "error":
                    status.set("")
                    messagebox.showerror("Connect Spotify", str(res[1]))
                    return
                closed["v"] = True
                win.destroy()
                self.status.set(f"Connected to Spotify as {res[1]}")
                if then:
                    then()

            self.run_bg(work, done, cancellable=True)

        def disconnect():
            crate.spotify_disconnect()
            status.set("Disconnected. Your Client ID is kept.")

        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=(14, 0))
        ttk.Button(btns, text="Cancel", command=close).pack(side="right")
        ttk.Button(btns, text="Connect", style="Accent.TButton", command=connect).pack(side="right", padx=6)
        if crate.spotify_connected():
            ttk.Button(btns, text="Disconnect", command=disconnect).pack(side="left")
        win.protocol("WM_DELETE_WINDOW", close)
        win.grab_set()

    def on_spotify_mine(self):
        """Choose among your own Spotify playlists to import."""
        if not crate.spotify_connected():
            self.on_spotify_connect(then=self.on_spotify_mine)
            return

        def work(say):
            say("Reading your Spotify playlists…")
            try:
                return ("ok", crate.spotify_my_playlists())
            except crate.PlaylistError as e:
                return ("error", e)

        def done(res):
            if res[0] == "error":
                if getattr(res[1], "needs_login", False):
                    self.on_spotify_connect(then=self.on_spotify_mine)
                else:
                    messagebox.showerror("Spotify", str(res[1]))
                return
            self.spotify_picker(res[1])

        self.run_bg(work, done)

    def spotify_picker(self, plists):
        readable = [p for p in plists if p["readable"]]
        hidden = len(plists) - len(readable)
        if not readable:
            messagebox.showinfo("Spotify", "No playlists you own or collaborate on were found. (Spotify does not let apps "
                                "read playlists made by other people, even if you follow them.)")
            return
        win = self.new_toplevel()
        win.title("Your Spotify playlists")
        win.transient(self)
        body = ttk.Frame(win, padding=14)
        body.pack(fill="both", expand=True)
        ttk.Label(body, justify="left", wraplength=int(560 * UI_SCALE),
                  text="Choose the playlists to import (Ctrl or Shift to pick several)."
                       + (f"\n{hidden} playlist(s) you follow but do not own are not shown: Spotify does not let apps read those."
                          if hidden else "")).pack(anchor="w", pady=(0, 8))
        tv = ttk.Treeview(body, columns=("name", "songs", "owner"), show="headings", height=12, selectmode="extended")
        for c, label, w in (("name", "Playlist", 300), ("songs", "Songs", 60), ("owner", "Owner", 160)):
            tv.heading(c, text=label)
            tv.column(c, width=int(w * UI_SCALE), stretch=False)
        for i, p in enumerate(readable):
            tv.insert("", "end", iid=str(i), values=(p["name"], "" if p["total"] is None else p["total"], p["owner"]))
        tv.pack(fill="both", expand=True)

        def do_import():
            chosen = [readable[int(i)] for i in tv.selection()]
            if not chosen:
                messagebox.showinfo("Spotify", "Select at least one playlist.")
                return
            win.destroy()
            self.import_spotify(chosen)

        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=(10, 0))
        ttk.Button(btns, text="Select all", command=lambda: tv.selection_set(tv.get_children())).pack(side="left")
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="Import selected", style="Accent.TButton", command=do_import).pack(side="right", padx=6)
        win.grab_set()

    def import_spotify(self, chosen):
        prefer = self.saved_prefer()

        def work(say):
            out, errors = [], []
            for n, p in enumerate(chosen, 1):
                say(f"Reading “{p['name']}” ({n} of {len(chosen)})…")
                try:
                    name, items = crate.fetch_spotify_playlist(p["id"])
                    out.append((p["name"] or name, items))
                except crate.PlaylistError as e:
                    errors.append(f"{p['name']}: {e}")
            return out, errors

        def done(res):
            out, errors = res
            if out:
                self.finish_import(out, "Spotify", prefer)
            if errors:
                messagebox.showwarning("Some playlists could not be read", "\n\n".join(errors[:5]))

        self.run_bg(work, done)

    def explain_link_error(self, err):
        if err.export_url:
            if messagebox.askyesno("Playlist link", f"{err}\n\nOpen that page now?"):
                webbrowser.open(err.export_url)
        else:
            messagebox.showerror("Playlist link", str(err))

    def on_new_playlist(self):
        name = self.ask_text("New playlist", "Name for the new playlist:")
        if name:
            pid = crate.create_playlist(self.con, name, "made in the app", [])
            self.refresh_playlists(select=f"p{pid}")
            self.status.set(f"Created “{name}”. Right-click tracks in the Library and choose “Add to playlist…”.")

    def finish_import(self, groups, source, prefer):
        """Match each imported list against the library (in the background), then store it and show it."""
        rows = list(self.rows)

        def work(say):
            out = []
            for name, items in groups:
                say(f"Matching “{name}” against your library…")
                results = crate.match_playlist(items, rows, prefer,
                                               progress=lambda n, t, nm=name: say(f"Matching “{nm}”: {n} of {t}…"))
                out.append((name, [{**it, **res} for it, res in zip(items, results)]))
            return out

        def done(out):
            counts, last = Counter(), None
            for name, items in out:
                last = f"p{crate.create_playlist(self.con, name, source, items)}"
                counts.update(it["status"] for it in items)
            self.refresh_playlists(select=last)
            self.nb.select(self.pl_tab)
            total = sum(counts.values())
            self.status.set(f"Imported {total} songs: {counts['have']} have, {counts['maybe']} to check, "
                            f"{counts['other']} other version, {counts['missing']} missing")

        self.run_bg(work, done)

    # ------------------------------------------------------------ playlists the app makes
    def seed_text_for(self, row):
        """'Artist - Title' for a library track, from its tags or else its file name."""
        guess = crate.guess_from_filename(row["path"])
        artist, title = row["artist"] or guess.get("artist", ""), row["title"] or guess.get("title", "")
        return artist, title

    def on_make_from_song(self, row=None):
        """Make a playlist that goes with one song: only from your own music, or a 'best' one that also includes songs you
        do not own."""
        if row is None:
            sel = self.selected()
            row = sel[0] if len(sel) == 1 else None
        if not self.rows:
            messagebox.showinfo("Playlist from a song", "Scan your music first, so there is a library to choose from.")
            return
        win = self.new_toplevel()
        win.title("Make a playlist from a song")
        win.transient(self)
        win.resizable(False, False)
        body = ttk.Frame(win, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Start from one song. The app looks at public Deezer playlists that include it, the artist's popular songs "
                  "and similar artists, and your own genres, tempos and keys.", wraplength=int(480 * UI_SCALE), justify="left").pack(anchor="w")
        a0, t0 = self.seed_text_for(row) if row is not None else ("", "")
        song = tk.StringVar(value=(f"{a0} - {t0}" if a0 else t0))
        ttk.Label(body, text="Song (Artist - Title)").pack(anchor="w", pady=(12, 2))
        entry = ttk.Entry(body, textvariable=song, width=56)
        entry.pack(anchor="w")
        mode = tk.StringVar(value="library")
        ttk.Radiobutton(body, text="From my music: only songs I have", value="library", variable=mode).pack(anchor="w", pady=(12, 0))
        ttk.Radiobutton(body, text="Best playlist: the best matches, including songs I do not have (those are listed as Missing)",
                        value="best", variable=mode).pack(anchor="w")
        count = tk.IntVar(value=40)
        opts = ttk.Frame(body)
        opts.pack(anchor="w", pady=(12, 0))
        ttk.Label(opts, text="Songs").pack(side="left")
        ttk.Spinbox(opts, from_=10, to=150, increment=5, width=5, textvariable=count).pack(side="left", padx=(6, 18))
        clean = tk.BooleanVar(value=False)
        smooth = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text="Keep it clean (skip Explicit)", variable=clean).pack(side="left", padx=(0, 14))
        ttk.Checkbutton(opts, text="Order for smooth mixing", variable=smooth).pack(side="left")
        loose = tk.BooleanVar(value=False)
        ttk.Checkbutton(body, text="Also fill with songs that only share genre and tempo (less accurate)", variable=loose).pack(anchor="w", pady=(10, 0))
        ttk.Label(body, text="The “best” playlist needs an internet connection. Songs you do not have can then be saved as a CSV shopping list "
                  "from the Playlists tab.", style="Muted.TLabel", wraplength=int(480 * UI_SCALE), justify="left").pack(anchor="w", pady=(10, 0))

        def go(_=None):
            text = song.get().strip()
            if not text:
                messagebox.showinfo("Playlist from a song", "Type an artist and title first.")
                return
            artist, title = [x.strip() for x in text.split(" - ", 1)] if " - " in text else ("", text)
            try:
                n = max(10, min(150, int(count.get())))
            except (tk.TclError, ValueError):
                n = 40
            seed = row if (row is not None and text == (f"{a0} - {t0}" if a0 else t0)) else None
            win.destroy()
            self.run_playlist_from_song(artist, title, mode.get(), n, clean.get(), smooth.get(), seed, loose.get())

        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=(14, 0))
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="Make playlist", style="Accent.TButton", command=go).pack(side="right", padx=6)
        entry.bind("<Return>", go)
        entry.focus_set()

    def show_report(self, text, title="Playlist report"):
        """A window (not a toast) with the playlist maker's report, so it can be read and copied."""
        try:
            with open(os.path.join(crate.data_dir(), "playlist_report.txt"), "w", encoding="utf-8") as f:
                f.write(text)
        except OSError:
            pass
        win = self.new_toplevel()
        win.title(title)
        body = ttk.Frame(win, padding=14)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="This shows how the playlist was built. If the result looks wrong, press Copy and send it to me.",
                  wraplength=int(560 * UI_SCALE), justify="left").pack(anchor="w")
        box = tk.Text(body, width=84, height=22, wrap="word")
        box.pack(fill="both", expand=True, pady=8)
        box.insert("1.0", text)
        box.configure(state="disabled")

        def copy():
            self.clipboard_clear()
            self.clipboard_append(text)
            self.flash_status("Report copied")

        bt = ttk.Frame(body)
        bt.pack(fill="x")
        ttk.Button(bt, text="Close", command=win.destroy).pack(side="right")
        ttk.Button(bt, text="Copy", style="Accent.TButton", command=copy).pack(side="right", padx=6)

    def run_playlist_from_song(self, artist, title, mode, count, clean, smooth, seed_row, loose=False):
        rows = list(self.rows)

        def work(say):
            return crate.playlist_from_song(rows, artist, title, mode, count, clean, smooth, seed_row, say, loose)

        def done(res):
            self.after(300, lambda: self.show_report(res.get("report", "")))
            if not res["items"]:
                self.notify("Nothing in your library matched that song well enough to make a playlist. Try the “Best playlist” option, "
                            "or start from a song with a genre and tempo filled in.", "No playlist made", 12000)
                return
            pid = crate.create_playlist(self.con, res["name"], "made by the app", res["items"])
            self.refresh_playlists(select=f"p{pid}")
            self.nb.select(self.pl_tab)
            have = sum(1 for i in res["items"] if i["status"] == "have")
            miss = len(res["items"]) - have
            self.flash_status(f"Made “{res['name']}”: {have} from your library" + (f", {miss} you do not have" if miss else "")
                              + (f" ({res['note']})" if res["note"] else ""))
            lines = [f"{have} from your library" + (f", {miss} you do not have." if miss else ".")]
            lines += [p.strip()[0].upper() + p.strip()[1:] + "." for p in res["note"].split(";") if p.strip()]
            short = "songs asked for were found" in res["note"]
            if short and clean:
                lines.append("“Keep it clean” is on, which leaves out your Explicit songs.")
            self.notify("\n".join(lines), f"Made “{res['name']}”" + ("  (shorter than asked)" if short else ""), 25000 if short else 14000)

        self.run_bg(work, done)

    def on_auto_playlists(self):
        """Offer the playlists the library can make by itself (by genre and by tempo), then make the ones chosen."""
        if not self.rows:
            messagebox.showinfo("Auto playlists", "Scan your music first.")
            return
        rows = list(self.rows)

        def work(say):
            say("Looking for playlists your library can make…")
            return crate.auto_playlists(rows), crate.auto_playlists(rows, clean=True)

        def done(res):
            full, clean_only = res
            if not full:
                self.notify("Not enough songs with the same genre or tempo yet. Fill in genres (Find genres) and tempos first, "
                            "then try again.", "No playlists to make", 12000)
                return
            win = self.new_toplevel()
            win.title("Auto playlists")
            win.transient(self)
            body = ttk.Frame(win, padding=16)
            body.pack(fill="both", expand=True)
            ttk.Label(body, text="Your library can make these playlists by itself, each in a smooth tempo and key order. "
                      "Choose the ones you want. Making them again replaces earlier auto playlists of the same name.",
                      wraplength=int(480 * UI_SCALE), justify="left").pack(anchor="w")
            clean = tk.BooleanVar(value=False)
            box = ttk.Frame(body)
            box.pack(fill="both", expand=True, pady=10)
            lb = tk.Listbox(box, selectmode="extended", height=min(14, max(6, len(full))), width=52, bg=P["surface"], fg=P["text"],
                            selectbackground=P["accent"], selectforeground=P["bg"], relief="flat", highlightthickness=1,
                            highlightbackground=P["border"], exportselection=False)
            sb = ttk.Scrollbar(box, orient="vertical", command=lb.yview)
            lb.configure(yscrollcommand=sb.set)
            lb.pack(side="left", fill="both", expand=True)
            sb.pack(side="left", fill="y")
            shown = {"data": full}

            def fill():
                shown["data"] = clean_only if clean.get() else full
                lb.delete(0, "end")
                for name, rs in shown["data"]:
                    lb.insert("end", f"{name}   ({len(rs)} songs)")
                lb.selection_set(0, "end")

            ttk.Checkbutton(body, text="Keep them clean (leave out Explicit songs)", variable=clean, command=fill).pack(anchor="w")
            fill()

            def make():
                picks = [shown["data"][i] for i in lb.curselection()]
                win.destroy()
                if not picks:
                    return
                last = None
                for name, rs in picks:
                    full_name = f"Auto: {name}"
                    for p in crate.list_playlists(self.con):
                        if p["name"] == full_name and p["source"] == "auto playlist":
                            crate.delete_playlist(self.con, p["id"])
                    last = f"p{crate.create_playlist(self.con, full_name, 'auto playlist', [crate._lib_item(r) for r in rs])}"
                self.refresh_playlists(select=last)
                self.nb.select(self.pl_tab)
                self.flash_status(f"Made {len(picks)} playlist{'s' if len(picks) != 1 else ''}")

            btns = ttk.Frame(body)
            btns.pack(fill="x", pady=(10, 0))
            ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
            ttk.Button(btns, text="Make the chosen playlists", style="Accent.TButton", command=make).pack(side="right", padx=6)

        self.run_bg(work, done)

    def on_add_to_playlist(self):
        sel = self.selected()
        if not sel:
            return
        choice = self.pick_playlist(len(sel))
        if not choice:
            return
        pid, new_name = choice
        if pid is None:
            pid = crate.create_playlist(self.con, new_name, "made in the app", [])
        crate.add_library_tracks(self.con, pid, sel)
        self.refresh_playlists(select=f"p{pid}")
        self.status.set(f"Added {len(sel)} track(s) to “{self.pl_name()}”")

    def pick_playlist(self, count):
        """Ask which playlist to add tracks to. Returns (playlist id, None), (None, new name) or None."""
        plists = crate.list_playlists(self.con)
        win = self.new_toplevel()
        win.title("Add to playlist")
        win.transient(self)
        body = ttk.Frame(win, padding=14)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=f"Add {count} track(s) to:").pack(anchor="w")
        new_label = "＋ New playlist…"
        names = [p["name"] for p in plists] + [new_label]
        which = tk.StringVar(value=names[0])
        ttk.Combobox(body, textvariable=which, values=names, state="readonly", width=38).pack(anchor="w", pady=6)
        ttk.Label(body, text="Name for a new playlist:").pack(anchor="w")
        new = tk.StringVar()
        ttk.Entry(body, textvariable=new, width=40).pack(anchor="w", pady=4)
        out = {"v": None}

        def ok():
            if which.get() == new_label:
                if not new.get().strip():
                    messagebox.showinfo("Add to playlist", "Type a name for the new playlist.")
                    return
                out["v"] = (None, new.get().strip())
            else:
                out["v"] = (plists[names.index(which.get())]["id"], None)
            win.destroy()

        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=(10, 0))
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(btns, text="Add", style="Accent.TButton", command=ok).pack(side="right", padx=6)
        win.grab_set()
        self.wait_window(win)
        return out["v"]

    # ---- working with a playlist
    def pl_popup(self, e):
        iid = self.pl_tree.identify_row(e.y)
        if not iid:
            return
        if iid not in self.pl_tree.selection():
            self.pl_tree.selection_set(iid)
        try:
            self.plmenu.tk_popup(e.x_root, e.y_root)
        finally:
            self.plmenu.grab_release()

    def pl_list_popup(self, e):
        iid = self.pl_list.identify_row(e.y)
        if not iid or iid == "need":
            return
        self.pl_list.selection_set(iid)
        try:
            self.pllistmenu.tk_popup(e.x_root, e.y_root)
        finally:
            self.pllistmenu.grab_release()

    def pl_editable(self):
        """True when a real playlist (not the combined 'Songs I need' list) is open."""
        if self.pl_pid() is None:
            messagebox.showinfo("Playlists", "Open the playlist itself on the left to do that.")
            return False
        return True

    def on_pl_play(self, _=None):
        items = self.pl_selected()
        r = self.pl_playable(items[0]) if items else None
        if r is None:
            messagebox.showinfo("Playlists", "There is no file to play for this song: you do not have it yet.")
            return
        self.play_row(r)

    def on_pl_show(self):
        items = self.pl_selected()
        if items and items[0].get("path"):
            self.show_in_folder(items[0]["path"])

    def on_pl_pick_file(self):
        items = self.pl_selected()
        if not self.pl_editable() or len(items) != 1:
            return
        exts = " ".join("*" + x for x in sorted(crate.EXTS))
        path = filedialog.askopenfilename(title=f"Which file is “{items[0]['title']}”?",
                                          filetypes=[("Audio files", exts), ("All files", "*.*")])
        if path:
            crate.set_item_match(self.con, items[0]["id"], "have", str(Path(path)), "chosen by you", True)
            self.refresh_playlists()

    def on_pl_use_selected(self):
        items, sel = self.pl_selected(), self.selected()
        if not self.pl_editable():
            return
        if len(items) != 1 or len(sel) != 1:
            messagebox.showinfo("Playlists", "Select one song here and one track in the Library tab first.")
            return
        crate.set_item_match(self.con, items[0]["id"], "have", sel[0]["path"], "chosen by you", True)
        self.refresh_playlists()

    def on_pl_mark_missing(self):
        if self.pl_editable():
            for e in self.pl_selected():
                crate.set_item_match(self.con, e["id"], "missing", None, "marked missing by you", True)
            self.refresh_playlists()

    def on_pl_unlock(self):
        if not self.pl_editable():
            return
        for e in self.pl_selected():
            crate.set_item_match(self.con, e["id"], "missing", None, "", False)
        crate.rematch_playlist(self.con, self.pl_pid(), self.rows, self.saved_prefer())
        self.refresh_playlists()

    def on_pl_move(self, delta):
        items = self.pl_selected()
        if not self.pl_editable() or len(items) != 1:
            return
        crate.move_playlist_item(self.con, self.pl_pid(), items[0]["id"], delta)
        self.refresh_playlists()
        self.pl_tree.selection_set(f"i{items[0]['id']}")

    def on_pl_remove(self):
        items = self.pl_selected()
        if not self.pl_editable() or not items:
            return
        if messagebox.askyesno("Remove songs", f"Remove {len(items)} song(s) from “{self.pl_name()}”?\n\n"
                               "Your music files are not touched."):
            crate.remove_playlist_items(self.con, self.pl_pid(), [e["id"] for e in items])
            self.refresh_playlists()

    def on_pl_copy_name(self):
        items = self.pl_selected()
        if items:
            self.clipboard_clear()
            self.clipboard_append("\n".join(f"{e['artist']} - {e['title']}" if e.get("artist") else e["title"] for e in items))
            self.status.set(f"Copied {len(items)} song name(s)")

    def on_pl_search(self, site):
        items = self.pl_selected()
        if items:
            e = items[0]
            template, quote = SEARCH_SITES[site]
            webbrowser.open(template.format(q=quote(f"{e['artist']} {e['title']}".strip())))

    def on_pl_rename(self):
        pid = self.pl_pid()
        if pid is None:
            return
        name = self.ask_text("Rename playlist", "New name:", self.pl_name())
        if name:
            crate.rename_playlist(self.con, pid, name)
            self.refresh_playlists()

    def on_pl_delete(self):
        pid = self.pl_pid()
        if pid is None:
            return
        if messagebox.askyesno("Delete playlist", f"Delete the playlist “{self.pl_name()}”?\n\n"
                               "Only the list is deleted. Your music files are not touched.", icon="warning", default="no"):
            crate.delete_playlist(self.con, pid)
            self.pl_current = None
            self.refresh_playlists()

    def on_rematch(self):
        """Match the songs again, for example after adding the missing ones to your library."""
        pids = [self.pl_pid()] if self.pl_pid() is not None else [p["id"] for p in crate.list_playlists(self.con)]
        batches = [(pid, [dict(e) for e in crate.playlist_entries(self.con, pid) if not e["locked"]]) for pid in pids]
        rows, prefer = list(self.rows), self.saved_prefer()
        if not any(b for _, b in batches):
            messagebox.showinfo("Playlists", "There is nothing to match yet.")
            return

        def work(say):
            out = []
            for n, (pid, entries) in enumerate(batches, 1):
                say(f"Matching playlist {n} of {len(batches)}…")
                out.append((entries, crate.match_playlist(entries, rows, prefer)))
            return out

        def done(out):
            changed = sum(crate.apply_matches(self.con, entries, results) for entries, results in out)
            self.refresh_playlists()
            self.status.set(f"Matched again: {changed} song(s) changed" if changed else "Matched again: nothing changed")

        self.run_bg(work, done)

    def on_export_needed(self):
        pid = self.pl_pid()
        if pid is None:
            items = [dict(e) for e in self.pl_items.values()]
        else:
            items = [{**dict(e), "playlist": self.pl_name()} for e in crate.playlist_entries(self.con, pid)
                     if e["status"] in ("missing", "other")]
        if not items:
            messagebox.showinfo("Songs I need", "You have every song on this list.")
            return
        path = filedialog.asksaveasfilename(title="Save the songs you need", defaultextension=".csv",
                                            initialfile=f"Songs I need - {self.pl_name()}.csv", filetypes=[("CSV file", "*.csv")])
        if path:
            n = crate.export_needed_csv(path, items)
            self.status.set(f"Saved {n} songs to {path}")
            messagebox.showinfo("Songs I need", f"Saved {n} songs to:\n{path}")

    def playlist_files(self):
        """(entries with a usable file, number skipped) for the open playlist."""
        entries = [dict(e) for e in crate.playlist_entries(self.con, self.pl_pid())]
        usable = [e for e in entries if e["status"] in ("have", "maybe") and e.get("path") and os.path.exists(e["path"])]
        return usable, len(entries) - len(usable)

    def on_export_m3u(self):
        if not self.pl_editable():
            return
        usable, skipped = self.playlist_files()
        if not usable:
            messagebox.showinfo("Export playlist", "None of the songs on this playlist have a file yet.")
            return
        path = filedialog.asksaveasfilename(title="Save the playlist", defaultextension=".m3u8",
                                            initialfile=f"{crate.safe_filename(self.pl_name())}.m3u8", filetypes=[("Playlist", "*.m3u8")])
        if path:
            crate.export_m3u8(path, usable)
            note = f"\n\n{skipped} song(s) were left out because you do not have them." if skipped else ""
            messagebox.showinfo("Export playlist", f"Saved {len(usable)} songs to:\n{path}\n\n"
                                "In Rekordbox, use File > Import > Import Playlist." + note)

    def on_copy_playlist(self):
        if not self.pl_editable():
            return
        usable, skipped = self.playlist_files()
        if not usable:
            messagebox.showinfo("Copy files", "None of the songs on this playlist have a file yet.")
            return
        dest = filedialog.askdirectory(title="Copy the playlist's files into this folder (a crate you can drag into Serato)")
        if not dest:
            return
        folder = str(Path(dest) / crate.safe_filename(self.pl_name()))

        def work(say):
            return crate.copy_playlist_files(usable, folder, progress=lambda n, t: say(f"Copying {n} of {t}…"))

        def done(res):
            copied, errors = res
            self.status.set(f"Copied {copied} file(s) to {folder}")
            note = f"\n\n{skipped} song(s) were left out because you do not have them." if skipped else ""
            if errors:
                messagebox.showwarning("Some files failed", "\n".join(errors[:15]))
            messagebox.showinfo("Copy files", f"Copied {copied} file(s), numbered in playlist order, to:\n{folder}" + note)

        self.run_bg(work, done)

    # ------------------------------------------------------------ charts
    def draw_charts(self):
        c = self.canvas
        c.delete("all")
        rows = self.rows
        if not rows:
            self.summary.set("")
            c.create_text(20, 20, anchor="nw", fill=P["muted"],
                          text="No tracks yet. Click “Scan folder…” to get started.")
            return
        W, H = max(c.winfo_width(), 600), max(c.winfo_height(), 300)

        types = Counter(r["ext"].lstrip(".") for r in rows).most_common(8)

        def bucket(r):
            b = r["bitrate"]
            if r["ext"] in LOSSLESS:
                return "lossless"
            return ("<128" if b < 128 else "128-191" if b < 192 else
                    "192-255" if b < 256 else "256-319" if b < 320 else "320+")

        order = ["<128", "128-191", "192-255", "256-319", "320+", "lossless"]
        bc = Counter(bucket(r) for r in rows)

        lufs = [r["lufs"] for r in rows if r["lufs"] is not None]
        edges = list(range(-24, 0, 2))
        hist = [0] * len(edges)
        for v in lufs:
            hist[min(max(int((v + 24) // 2), 0), len(edges) - 1)] += 1

        pw = W // 3
        self.bars(c, 0, pw, H, "File types", [t for t, _ in types], [n for _, n in types], P["chart1"])
        self.bars(c, pw, pw, H, "Bitrate (kbps)", order, [bc[o] for o in order], P["chart2"])
        self.bars(c, 2 * pw, W - 2 * pw, H,
                  "Loudness (LUFS)" if lufs else "Loudness (Tools → Measure loudness)",
                  [str(e) for e in edges], hist, P["chart3"], every=2)

        gb = sum(r["size"] for r in rows) / 1e9
        low = sum(1 for r in rows if r["ext"] not in LOSSLESS and 0 < r["bitrate"] < 256)
        untagged = sum(1 for r in rows if not r["artist"] or not r["title"])
        clip = sum(1 for r in rows if r["true_peak"] is not None and r["true_peak"] > 0)
        med = f"{statistics.median(lufs):.1f} LUFS" if lufs else "not measured yet"
        cc = Counter(r["content"] or "Not checked" for r in rows)
        self.summary.set(f"{len(rows)} tracks · {gb:.1f} GB · {low} low-bitrate lossy · "
                         f"{untagged} missing artist/title\n"
                         f"Median loudness: {med} · {clip} possibly clipping (true peak above 0 dB)\n"
                         f"Content: {cc['Explicit']} explicit · {cc['Clean']} clean · "
                         f"{cc['Unknown']} unknown · {cc['Not checked']} not checked")

    @staticmethod
    def bars(c, x, w, h, title, labels, values, color, every=1):
        pad, top, bottom = 24, 44, 36
        c.create_text(x + w / 2, 18, text=title, fill=P["text"], font=ui_font(11, "bold"))
        if not values or max(values) == 0:
            c.create_text(x + w / 2, h / 2, text="no data", fill=P["muted"])
            return
        n, m = len(values), max(values)
        bw = (w - 2 * pad) / n
        base = h - bottom
        for i, (lab, v) in enumerate(zip(labels, values)):
            bx = x + pad + i * bw
            bh = (base - top) * v / m
            c.create_rectangle(bx + 2, base - bh, bx + bw - 2, base, fill=color, outline="")
            if v:
                c.create_text(bx + bw / 2, base - bh - 8, text=str(v), fill=P["text"], font=ui_font(8))
            if i % every == 0:
                c.create_text(bx + bw / 2, base + 12, text=lab, fill=P["muted"], font=ui_font(8))
        c.create_line(x + pad, base, x + w - pad, base, fill=P["border"])


if __name__ == "__main__":
    if sys.platform.startswith("win"):
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)    # crisp text on high-resolution screens
        except Exception:
            pass
        try:
            import ctypes
            # Windows groups taskbar icons by app identity; without our own, running from Python shows Python's icon
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("crate.App.1")
        except Exception:
            pass
    App().mainloop()

# crate is free software: GPL-3.0-or-later. See the LICENSE file.
"""The crate creature: a small 8-bit pet that lives in your library and eats when your library gets TIDIER.

This file has no screen code: the rules (how tidy a library is, what feeds the creature, how it grows) and the pixel
sprites (as grids of colour keys). The app draws them.

What feeds it, and what does not:
  * Food comes only from the library getting more organised: the tidiness percentage going up, or duplicate copies
    actually leaving the library. Both are measured as a SHARE of the library, so fixing 1% of 500 tracks feeds it exactly
    as much as fixing 1% of 20,000.
  * Adding or scanning tracks never feeds it. Adding untidy tracks lowers the percentage, so it feeds nothing.
  * A daily limit on food, and growth that counts DAYS of care rather than amounts, leave nothing to grind.
  * It gets hungry and sad if neglected, but never dies and never loses what it has grown into.
  * You start with an egg (level 0). It hatches into a random creature on your first day of care, and grows by LEVELS.
  * More creatures: room for another needs a BIGGER library (up to 20,000 songs) AND a TIDIER one. Room that has been
    earned is kept for good, so cleaning up or deleting songs never takes a creature or its progress away.
"""
import datetime
import random
import re

# ------------------------------------------------------------------ how tidy is a library?
# (key, what it means, weight, which app feature improves it)
DIMENSIONS = (
    ("names", "Artist and title tags", 3, "tags"),
    ("genre", "Genre", 2, "genres"),
    ("content", "Clean / Explicit known", 2, "content"),
    ("loudness", "Loudness measured", 1, "loudness"),
)
ACTIONS = {"tags": "Fill tags…", "genres": "Find genres…", "content": "Check explicit content",
           "loudness": "Measure loudness", "dupes": "Find duplicates"}
_REAL = re.compile(r"[^\W_]", re.UNICODE)                      # at least one letter or digit


def _text_ok(v):
    return bool(v) and bool(_REAL.search(str(v)))


def tidy_stats(rows):
    """How organised a library is. rows: tracks with artist, title, genre, content and lufs. Returns
    {'n', 'fractions': {dimension: 0..1}, 'score': 0..100}. Everything is a share of the library, so a big library and a
    small one are measured the same way. An empty library has no score (None)."""
    n = len(rows)
    if n == 0:
        return {"n": 0, "fractions": {}, "score": None}
    done = {k: 0 for k, *_ in DIMENSIONS}
    for r in rows:
        have = r.keys()                                          # a row that lacks a column simply has nothing there
        get = lambda k: r[k] if k in have else None
        if _text_ok(get("artist")) and _text_ok(get("title")):
            done["names"] += 1
        if _text_ok(get("genre")):
            done["genre"] += 1
        if get("content") in ("Clean", "Explicit"):
            done["content"] += 1
        if get("lufs") is not None:
            done["loudness"] += 1
    fractions = {k: done[k] / n for k in done}
    total = sum(w for _, _, w, _ in DIMENSIONS)
    score = 100.0 * sum(fractions[k] * w for k, _, w, _ in DIMENSIONS) / total
    return {"n": n, "fractions": fractions, "score": score}


def dims_done(row):
    """Which tidiness dimensions this track has (a mapping with artist, title, genre, content and lufs)."""
    have = row.keys()
    get = lambda k: row[k] if k in have else None
    done = set()
    if _text_ok(get("artist")) and _text_ok(get("title")):
        done.add("names")
    if _text_ok(get("genre")):
        done.add("genre")
    if get("content") in ("Clean", "Explicit"):
        done.add("content")
    if get("lufs") is not None:
        done.add("loudness")
    return done


def manual_points(before, after, n):
    """How many points of the library's score a hand edit of one track just earned: what it newly has, weighted like the
    score itself, as a share of an n-track library. (The score rising already pays for one share; Pet.note_manual adds
    the extra that makes hand work worth MANUAL_MULT times as much.)"""
    if n <= 0:
        return 0.0
    gained = dims_done(after) - dims_done(before)
    total = sum(w for _, _, w, _ in DIMENSIONS)
    return 100.0 * sum(w for k, _, w, _ in DIMENSIONS if k in gained) / total / n


# ------------------------------------------------------------------ the creature's life
FOOD_PER_POINT = 4.0        # food for each percentage point the library gets tidier
DAILY_FOOD_LIMIT = 40.0     # the most it can eat in a day from automatic fixes (so there is nothing to grind)
MANUAL_DAILY_LIMIT = 120.0  # ...and the most extra it can eat in a day from fixes made by hand
DECAY_PER_DAY = 5.0         # how much hungrier it gets each day
MIN_GAIN = 0.25             # a tidiness gain smaller than this is saved up until it adds up to a meal
MANUAL_MULT = 5.0           # a fix you make by hand feeds this many times as much as the same fix done automatically
DUPE_SHARE = 0.25           # clearing duplicates counts as this share of the library's tidiness
HUNGRY_BELOW = 25.0
SPECIES = {"cat": "Cat", "dog": "Dog", "bear": "Bear", "bunny": "Bunny", "duck": "Duck", "blob": "Blob"}
# the chance of each (they add up to 100): the blob is the rare one
SPECIES_WEIGHTS = {"cat": 19, "dog": 19, "bear": 19, "bunny": 19, "duck": 19, "blob": 5}
SHINY_CHANCE = 0.0001       # 0.01% for every creature
DEFAULT_NAME = "Cubby"
MAX_LEVEL = 25
CROWN_LEVEL = 10            # from this level on, it wears a crown
KEEP_DAYS = 1000            # care days remembered (level 25 needs 325)
MAX_LIBRARY = 20000         # a library counts as bigger up to this many songs, and no further
MAX_PETS = 10               # the most creatures a 20,000-song library at 100% tidy has room for


def days_for_level(level):
    """Care days needed to reach a level: 1, 3, 6, 10, 15 ... (each level takes one more day than the last)."""
    return level * (level + 1) // 2


def level_for_days(days):
    level = 0
    while level < MAX_LEVEL and days >= days_for_level(level + 1):
        level += 1
    return level


def capacity(n, score):
    """How many creatures a library has room for right now: always 1, plus more as the library gets BIGGER (up to
    20,000 songs) and TIDIER. The two multiply, so a small library has room for one however tidy it is (200 songs at 100%
    tidy: 1), and an untidy big one gains little."""
    if not n or score is None:
        return 1
    size = min(n, MAX_LIBRARY) / MAX_LIBRARY
    return 1 + int(size * (min(100.0, max(0.0, score)) / 100.0) * (MAX_PETS - 1) + 1e-9)


def songs_for_next(cap, score):
    """(songs needed at this tidiness, or None if no size is enough) to reach room for cap + 1 creatures."""
    if score is None or score <= 0 or cap >= MAX_PETS:
        return None
    need = cap * MAX_LIBRARY / ((MAX_PETS - 1) * score / 100.0)
    return int(need) + 1 if need <= MAX_LIBRARY else None


def tidy_for_next(cap, n):
    """The tidiness (percent) needed at this library size to reach room for cap + 1 creatures, or None."""
    if not n or cap >= MAX_PETS:
        return None
    need = cap * 100.0 * MAX_LIBRARY / ((MAX_PETS - 1) * min(n, MAX_LIBRARY))
    return need if need <= 100.0 else None


def roll_creature(rng=None):
    """(species, shiny) for a hatching egg."""
    rng = rng or random.SystemRandom()
    species = rng.choices(list(SPECIES_WEIGHTS), weights=list(SPECIES_WEIGHTS.values()))[0]
    return species, rng.random() < SHINY_CHANCE


def _day(ts):
    return datetime.date.fromtimestamp(ts).isoformat()


def _num(v, lo, hi, default):
    if v is None:
        return default
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return min(hi, max(lo, v)) if v == v else default


def _clean_pet(p, n):
    if not isinstance(p, dict):
        return None
    sp = p.get("species")
    return {"name": (str(p.get("name") or "").strip()[:20] or (DEFAULT_NAME if n == 0 else f"{DEFAULT_NAME} {n + 1}")),
            "species": sp if sp in SPECIES else None,                    # None: still an egg
            "shiny": bool(p.get("shiny")) and sp in SPECIES,
            "from_day": str(p.get("from_day") or "")[:10], "born": str(p.get("born") or "")[:10]}


class Pet:
    """The creatures' saved state and rules (the whole family, one belly, one library). All times are passed in, so it
    can be tested. The 'selected' creature is the one shown on the tab."""

    def __init__(self, data=None):
        d = data if isinstance(data, dict) else {}
        meals = [m for m in d.get("meals") or [] if isinstance(m, dict) and "text" in m][-12:]
        care = sorted(set(str(x)[:10] for x in (d.get("care_days") or []) if x))[-KEEP_DAYS:]
        pets = []
        if isinstance(d.get("pets"), list):
            for p in d["pets"][:MAX_PETS]:
                c = _clean_pet(p, len(pets))
                if c:
                    pets.append(c)
        elif d:                                                         # from before eggs: the one creature you had
            old = d.get("species")
            pets.append(_clean_pet({"name": d.get("name"), "born": d.get("born"),
                                    "species": old if care and old in SPECIES else None}, 0))
        self.d = {
            "pets": pets, "sel": 0, "born": str(d.get("born") or "")[:10], "peak_cap": int(_num(d.get("peak_cap"), 0, MAX_PETS, 0)),
            "stomach": _num(d.get("stomach"), 0, 100, 60.0),
            "score": _num(d.get("score"), 0, 100, None),                  # damaged: unknown, so it starts from a fresh baseline
            "seen": _num(d.get("seen"), 0, 100, None),
            "fractions": {k: _num(v, 0, 1, 0.0) for k, v in (d.get("fractions") or {}).items()} if isinstance(d.get("fractions"), dict) else {},
            "t": _num(d.get("t"), 0, 1e12, None),                        # damaged: unknown (never "the year 1970")
            "day": str(d.get("day") or ""), "fed_today": _num(d.get("fed_today"), 0, 1000, 0.0),
            "manual_fed_today": _num(d.get("manual_fed_today"), 0, 1000, 0.0),
            "care_days": care, "meals": meals,
            "dupe_keys": [str(x) for x in (d.get("dupe_keys") or [])][:20000],
            "manual_pts": _num(d.get("manual_pts"), 0, 1e6, 0.0), "manual_n": int(_num(d.get("manual_n"), 0, 1e9, 0)),
        }
        self.d["peak_cap"] = max(self.d["peak_cap"], len(pets))
        self.d["sel"] = int(_num(d.get("sel"), 0, max(0, len(pets) - 1), 0))

    def dump(self):
        return dict(self.d)

    # -- the family
    @property
    def pets(self):
        return self.d["pets"]

    @property
    def cur(self):
        """The selected creature (a dict), or None before the first egg."""
        p = self.d["pets"]
        return p[self.d["sel"]] if p else None

    def select(self, i):
        if 0 <= i < len(self.d["pets"]):
            self.d["sel"] = i

    def days_of(self, p=None):
        """Care days this creature has had: the days since it arrived (the first egg counts them all)."""
        p = p or self.cur
        if not p:
            return 0
        start = p["from_day"]
        return sum(1 for x in self.d["care_days"] if not start or x > start)

    def level_of(self, p=None):
        p = p or self.cur
        return 0 if (not p or p["species"] is None) else max(1, level_for_days(self.days_of(p)))

    def next_level(self, p=None):
        """(level, care days still needed) for its next level, or None at the top. An egg's next level is 1."""
        p = p or self.cur
        if not p:
            return None
        days, lvl = self.days_of(p), self.level_of(p)
        if lvl >= MAX_LEVEL:
            return None
        return lvl + 1, max(1, days_for_level(lvl + 1) - days) if lvl else max(1, 1 - days)

    @property
    def name(self):
        return self.cur["name"] if self.cur else DEFAULT_NAME

    @property
    def species(self):
        return self.cur["species"] if self.cur else None

    @property
    def shiny(self):
        return bool(self.cur and self.cur["shiny"])

    @property
    def stomach(self):
        return self.d["stomach"]

    def set_name(self, name, i=None):
        name = str(name or "").strip()[:20]
        p = self.d["pets"][self.d["sel"] if i is None else i] if self.d["pets"] else None
        if name and p:
            p["name"] = name

    def mood(self, score=None):
        score = self.d["score"] if score is None else score
        if self.d["stomach"] < HUNGRY_BELOW:
            return "hungry"
        if score is not None and score >= 95:
            return "ecstatic"
        if self.d["stomach"] >= 55 or (score is not None and score >= 80):
            return "happy"
        return "content"

    # -- duplicates: food comes from copies actually leaving the library
    def note_manual(self, points, tracks=1):
        """Remember score points earned by fixing tracks by hand; update() turns them into extra food."""
        self.d["manual_pts"] += max(0.0, float(points))
        self.d["manual_n"] += max(1, int(tracks))

    def note_dupe_scan(self, keys):
        """Remember which copies the last duplicate scan found (their path keys). Finding them feeds nothing."""
        self.d["dupe_keys"] = sorted(set(keys))

    def dupes_left(self, present_keys):
        return sum(1 for k in self.d["dupe_keys"] if k in present_keys)

    # -- the daily update
    def update(self, stats, now, present_keys=None, rng=None):
        """Bring the creatures up to date with the library. Returns a list of events: {'kind': 'meal'} when they ate,
        {'kind': 'egg'} when the library earned room for another, {'kind': 'hatch', 'index': i} when an egg hatched."""
        d, events = self.d, []
        n = stats["n"]
        if n == 0 or stats["score"] is None:
            return events
        first = d["t"] is None
        if first:
            d["born"] = d.get("born") or _day(now)
        elapsed = 0.0 if first or now < d["t"] else (now - d["t"]) / 86400.0
        d["stomach"] = max(0.0, d["stomach"] - DECAY_PER_DAY * elapsed)
        today = _day(now)
        if d["day"] != today:
            d["day"], d["fed_today"], d["manual_fed_today"] = today, 0.0, 0.0
        gain, said, improved = 0.0, [], False
        if d["seen"] is not None and stats["score"] - d["seen"] > 1e-6:
            improved = True                                              # any real step up counts as a day of care
        d["seen"] = stats["score"]
        if not first and d["score"] is not None:
            delta = stats["score"] - d["score"]
            if delta < 0:
                d["score"], d["fractions"] = stats["score"], dict(stats["fractions"])    # the library got messier: a new starting point
            elif delta >= MIN_GAIN:
                gain += delta
                for k, label, _, _ in DIMENSIONS:
                    before, after = d["fractions"].get(k, 0.0), stats["fractions"][k]
                    if after - before >= 0.005:
                        said.append(f"{label} {round(before * 100)}% to {round(after * 100)}%")
                d["score"], d["fractions"] = stats["score"], dict(stats["fractions"])
        else:
            d["score"], d["fractions"] = stats["score"], dict(stats["fractions"])
        if present_keys is not None and d["dupe_keys"]:
            left = self.dupes_left(present_keys)
            gone = len(d["dupe_keys"]) - left
            if gone > 0:
                gain += gone / n * 100.0 * DUPE_SHARE
                said.append(f"{gone} duplicate cop{'y' if gone == 1 else 'ies'} gone")
                d["dupe_keys"] = [k for k in d["dupe_keys"] if k in present_keys]
                improved = True
        bonus = d["manual_pts"] * (MANUAL_MULT - 1.0)                    # hand work: the score paid for one share, this is the rest
        manual_gain = 0.0
        if bonus >= MIN_GAIN:
            manual_gain = bonus
            said.append(f"{d['manual_n']} track{'s' if d['manual_n'] != 1 else ''} fixed by hand (worth {MANUAL_MULT:g}x)")
            d["manual_pts"], d["manual_n"] = 0.0, 0
            improved = True
        food = gain * FOOD_PER_POINT
        room = max(0.0, DAILY_FOOD_LIMIT - d["fed_today"])
        eaten = min(food, room)
        extra_food = manual_gain * FOOD_PER_POINT                         # hand work has a bigger daily allowance of its own
        extra = min(extra_food, max(0.0, MANUAL_DAILY_LIMIT - d["manual_fed_today"]))
        food += extra_food
        if eaten + extra >= 0.5:
            d["manual_fed_today"] += extra
            eaten += extra
            d["stomach"] = min(100.0, d["stomach"] + eaten)
            d["fed_today"] += eaten - extra
            events.append({"kind": "meal", "gain": gain + manual_gain, "food": eaten, "text": ", ".join(said) or "a tidier library",
                           "full": eaten < food})
            d["meals"] = (d["meals"] + [{"t": now, "text": events[-1]["text"], "gain": round(gain + manual_gain, 2)}])[-12:]
        if eaten >= 0.5 or improved or (stats["score"] >= 90 and not first):
            self._care_day(today)
        d["t"] = now
        self._family(stats, today, events, rng)
        return events

    def _family(self, stats, today, events, rng):
        """Eggs: the first one, one for each bit of room the library has earned, and hatching."""
        d = self.d
        d["peak_cap"] = min(MAX_PETS, max(d["peak_cap"], capacity(stats["n"], stats["score"]), 1))   # earned for good
        while len(d["pets"]) < d["peak_cap"]:
            first_egg = not d["pets"]
            d["pets"].append(_clean_pet({"name": "", "from_day": "" if first_egg else today, "born": today}, len(d["pets"])))
            events.append({"kind": "egg", "index": len(d["pets"]) - 1})
        for i, p in enumerate(d["pets"]):
            if p["species"] is None and self.days_of(p) >= 1:
                p["species"], p["shiny"] = roll_creature(rng)
                events.append({"kind": "hatch", "index": i, "species": p["species"], "shiny": p["shiny"]})

    def _care_day(self, today):
        if today not in self.d["care_days"]:
            self.d["care_days"] = (self.d["care_days"] + [today])[-KEEP_DAYS:]


def craving(stats, dupes_left=0):
    """What would help most right now: (action key, plain words, how much), or None if everything is tidy. It weighs
    each gap by how much it matters, so it is never just 'the biggest pile'."""
    if not stats["n"]:
        return None
    best = None
    for k, label, w, action in DIMENSIONS:
        gap = w * (1.0 - stats["fractions"][k])
        missing = round((1.0 - stats["fractions"][k]) * stats["n"])
        if missing and (best is None or gap > best[3]):
            best = (action, f"{label}: {missing} track{'s' if missing != 1 else ''} to go", missing, gap)
    if dupes_left:
        gap = 2.0 * dupes_left / stats["n"]
        if best is None or gap > best[3]:
            best = ("dupes", f"{dupes_left} duplicate cop{'y' if dupes_left == 1 else 'ies'} still in the library", dupes_left, gap)
    return best[:3] if best else None


# ------------------------------------------------------------------ the sprites
# A sprite is a 16 x 16 grid; each cell is a colour KEY (or None for see-through). The app turns keys into colours of the
# current theme. Keys: O outline, B body, S body shade, L belly, P inner ear, E eyes and mouth, W eye shine, K blush,
# T tongue, G gold (crown), x the middle of a sparkle (and c its points), c / v / w the stripes of the "sleeve snack" it eats.
# ------------------------------------------------------------------ colours: matching the selected theme
WHITE, BLACK, GOLD = "#ffffff", "#000000", "#ffd166"


def _rgb(h):
    h = h.lstrip("#")
    return [int(h[i:i + 2], 16) for i in (0, 2, 4)]


def blend(color, other, amount):
    """A colour mixed towards another by a fraction (0 = unchanged, 1 = the other colour)."""
    a, b = _rgb(color), _rgb(other)
    return "#" + "".join(f"{round(x + (y - x) * amount):02x}" for x, y in zip(a, b))


def luminance(h):
    def f(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (f(c) for c in _rgb(h))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    """How well two colours stand apart: 1 (identical) to 21 (black on white). 3 is plainly visible, 4.5 comfortable text."""
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def fit_contrast(color, against, ratio, toward):
    """The colour, moved towards `toward` just far enough to stand out from every colour in `against` by `ratio`."""
    for step in range(21):
        c = blend(color, toward, step / 20)
        if all(contrast(c, a) >= ratio for a in against):
            return c
    return toward


def is_dark(theme):
    return luminance(theme["bg"]) < 0.3


def palette_for(theme, species, shiny=False):
    """A colour for every colour key of the sprites, taken from the selected theme: each creature is one of the theme's
    colours (or a mix of two), brightened or darkened just enough to be clearly visible against that theme's backgrounds.
    A shiny one is golden. theme: bg, surface, text, accent, accent2, chart3, extra_fg (hex colours)."""
    dark = is_dark(theme)
    mixes = {"cat": theme["accent"], "egg": theme["accent"], "dog": theme["accent2"], "bear": theme["chart3"],
             "bunny": blend(theme["accent"], theme["accent2"], 0.5), "duck": blend(theme["accent2"], theme["chart3"], 0.5),
             "blob": blend(theme["accent"], theme["chart3"], 0.5)}
    primary = mixes.get(species, theme["accent"])
    other = theme["accent"] if species in ("dog", "duck") else theme["accent2"]
    backs = (theme["bg"], theme["surface"])
    if dark:
        ink = blend(theme["bg"], BLACK, 0.55)                               # eyes and outline: darker than the background
        body = fit_contrast(primary, backs, 3.0, WHITE)                     # bright enough to stand out against it,
        if shiny:
            body = blend(body, GOLD, 0.9)
        body = fit_contrast(body, [ink], 4.5, WHITE)                        # and for the dark eyes to read on it
    else:
        ink = fit_contrast(theme["text"], backs, 7.0, BLACK)                # eyes and outline: the theme's dark text colour
        if shiny:
            primary = blend(primary, GOLD, 0.9)
        body = fit_contrast(primary, [ink], 7.0, WHITE)                     # a lighter shade, so the dark eyes and outline show
    blush = blend(theme["extra_fg"], body, 0.2)
    if contrast(blush, body) < 1.3:                                         # cheeks have to show on this body colour
        blush = fit_contrast(blush, [body], 1.3, WHITE if luminance(body) < 0.5 else ink)
    return {
        "O": ink, "E": ink, "W": WHITE, "B": body, "S": blend(body, ink, 0.3), "L": blend(body, WHITE, 0.5 if luminance(body) < 0.45 else 0.8),
        "K": blush, "P": blush, "T": blend(blush, ink, 0.25),
        "N": fit_contrast("#ffa62b", [body], 1.8, BLACK if luminance(body) > 0.4 else WHITE),   # a duck's bill
        "G": fit_contrast(GOLD, backs, 2.0, BLACK if not dark else WHITE),   # the crown: gold, kept visible on any theme
        "c": fit_contrast(theme["chart3"], backs, 2.5, WHITE if dark else BLACK),
        "x": theme["text"],                                                 # the middle of a sparkle: the theme's text colour
        "v": fit_contrast(other, backs, 2.0, WHITE if dark else BLACK), "w": WHITE,   # the stripes of the snack
    }


BASES = {
    "cat": (
        "................",
        "..OO........OO..",
        ".OBBO......OBBO.",
        ".OBPBOOOOOOBPBO.",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBBBO.",
        "..OOBBBBBBBBOO..",
        "...OBBLLLLBBOO..",
        "...OBLLLLLLBBSO.",
        "...OBLLLLLLBSSO.",
        "...OSBBBBBBSSO..",
        "...OOOOOOOOOO...",
    ),
    "dog": (
        "................",
        "................",
        "....OOOOOOOO....",
        "..OOBBBBBBBBOO..",
        ".OSSBBBBBBBBSSO.",
        ".OSSBBBBBBBBSSO.",
        ".OSSBBBBBBBBSSO.",
        ".OSOBBBBBBBBOSO.",
        ".OOOBBBEEBBBOOO.",
        "..OOBBBBBBBBOO..",
        "..OBBBLLLLBBBO..",
        "..OBBLLLLLLBBO..",
        "..OBBLLLLLLBBO..",
        "..OSBBBBBBBBSO..",
        "...OOOOOOOOOO...",
        "................",
    ),
    "bear": (
        "................",
        "..OOO......OOO..",
        ".OBBBO....OBBBO.",
        ".OBPBOOOOOOBPBO.",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBLEELBBBBO.",
        ".OBBBLLLLLLBBBO.",
        "..OBBLLLLLLBBO..",
        "..OBBBBBBBBBBO..",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBSSO.",
        "..OOSSSSSSSSOO..",
        "...OOOOOOOOOO...",
    ),
    "bunny": (
        "................",
        "...OO......OO...",
        "..OBPO....OBPO..",
        "..OBPO....OBPO..",
        "..OBBBOOOOBBBO..",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBBBO.",
        "..OBBBLLLLBBBO..",
        "..OBBLLLLLLBBO..",
        "..OBLLLLLLLLBO..",
        "..OSBBBBBBBBSO..",
        "...OOOOOOOOOO...",
        "................",
    ),
    "duck": (
        "................",
        ".......OO.......",
        "......OBBO......",
        "....OOBBBBOO....",
        "...OBBBBBBBBO...",
        "..OBBBBBBBBBBO..",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBBBO.",
        ".OBBBNNNNNNBBBO.",
        ".OBBBBNNNNBBBBO.",
        "..OBBBBBBBBBBO..",
        "..OBBLLLLLLBBO..",
        "..OSBLLLLLLBSO..",
        "...OOSSSSSSOO...",
        "................",
        "................",
    ),
    "blob": (
        "................",
        "................",
        ".....OOOOOO.....",
        "...OOBBBBBBOO...",
        "..OBBBBBBBBBBO..",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBBBO.",
        ".OBBBBBBBBBBSSO.",
        "..OBBBBBBBBSSO..",
        "...OOSSSSSSOO...",
        ".....OOOOOO.....",
        "................",
        "................",
    ),
    "egg": (                                   # level 0: it has no face yet
        "................",
        "......OOOO......",
        ".....OBBBBO.....",
        "....OBBBBBBO....",
        "...OBBBLLBBBO...",
        "...OBBLLBBBBO...",
        "..OBBBBBBBSSBO..",
        "..OBBSSBBBSSBO..",
        "..OBBSSBBBBBBO..",
        "..OBBBBBBLLBBO..",
        "..OBBBLBBLLBBO..",
        "..OSBBBBBBBBSO..",
        "...OSSBBBBSSO...",
        "....OOSSSSOO....",
        ".....OOOOOO.....",
        "................",
    ),
}
# where a crown sits on each (the first of its two rows); the crown is six squares wide, in the middle
CROWN_ROW = {"cat": 1, "dog": 0, "bear": 1, "bunny": 4, "duck": 1, "blob": 0}
CROWN = {sp: ((5, r), (7, r), (8, r), (10, r), (5, r + 1), (6, r + 1), (7, r + 1), (8, r + 1), (9, r + 1), (10, r + 1))
         for sp, r in CROWN_ROW.items()}
EYES_OPEN = {"E": ((4, 6), (5, 6), (4, 7), (5, 7), (10, 6), (11, 6), (10, 7), (11, 7)), "W": ((4, 6), (10, 6))}
EYES_JOY = {"E": ((3, 7), (4, 6), (5, 6), (6, 7), (9, 7), (10, 6), (11, 6), (12, 7))}           # ^ ^
EYES_BLINK = {"E": ((4, 7), (5, 7), (10, 7), (11, 7))}
EYES_SAD = {"E": ((4, 7), (5, 7), (4, 8), (5, 8), (10, 7), (11, 7), (10, 8), (11, 8)), "W": ((4, 7), (10, 7)), "c": ((4, 9), (11, 9))}
BLUSH = {"K": ((3, 8), (4, 8), (11, 8), (12, 8))}
MOUTHS = {
    "flat": {"E": ((7, 9), (8, 9))},
    "smile": {"E": ((6, 9), (9, 9), (7, 10), (8, 10))},
    "frown": {"E": ((6, 10), (9, 10), (7, 9), (8, 9))},
    "open": {"E": ((7, 9), (8, 9)), "T": ((7, 10), (8, 10))},
    "chew": {"E": ((7, 9), (8, 10), (7, 10), (8, 9))},
}
SNACK = ((("v", 0, 0), ("v", 1, 0), ("v", 2, 0), ("v", 3, 0)), (("c", 0, 1), ("c", 1, 1), ("c", 2, 1), ("c", 3, 1)),
         (("w", 0, 2), ("w", 1, 2), ("w", 2, 2), ("w", 3, 2)))
SPARKLES = (((15, 1), (0, 4)), ((0, 1), (15, 8)))                  # where the sparkles are, on each beat (empty space)
FACES = {                                                          # mood -> (eyes, mouth)
    "content": (EYES_OPEN, "flat"), "happy": (EYES_JOY, "smile"), "ecstatic": (EYES_JOY, "smile"),
    "hungry": (EYES_SAD, "frown"), "eating": (EYES_JOY, "open"), "chewing": (EYES_JOY, "chew"),
}
IDLE_BEATS = 4                                                      # the idle animation repeats every 4 beats
EAT_BEATS = 7                                                       # the eating animation is 7 beats long


def _paint(grid, parts, dx=0, dy=0):
    for key, cells in parts.items():
        for x, y in cells:
            if 0 <= x + dx < 16 and 0 <= y + dy < 16:
                grid[y + dy][x + dx] = key


def frame(species, mood, beat=0, level=1, eating=None, shiny=False, asleep=False, snack=True):
    """The sprite for one moment: a 16 x 16 grid of colour keys.
    species: one of SPECIES, or None / "egg" for an egg. mood: content, happy, ecstatic or hungry. beat: which beat of
    the idle animation (0 to 3). level: from CROWN_LEVEL up it wears a crown. shiny: always sparkling.
    eating: None, or which beat (0 to 6) of the eating animation, which overrides the mood.
    asleep: eyes closed, no hopping (for napping). snack: False to show the eating mouth without the snack (drinking)."""
    species = species if species in BASES else "egg"
    mood = mood if mood in FACES else "content"
    grid = [list(row.replace(".", " ")) for row in BASES[species]]
    grid = [[None if c == " " else c for c in row] for row in grid]
    if species == "egg":                                          # an egg only wobbles
        dx = {1: -1, 3: 1}.get(beat % IDLE_BEATS, 0) if eating is None else 0
        if dx:
            grid = [row[-dx:] + row[:-dx] for row in grid]
        if shiny:
            _sparkle(grid, beat)
        return grid
    dy = 0
    if eating is not None:
        eyes, mouth = FACES["eating" if eating in (1, 2, 3) else "chewing" if eating in (4, 5) else "happy"]
        mouth = "open" if eating in (1, 2, 3) else ("chew" if eating == 4 else "flat" if eating == 5 else "smile")
        dy = -1 if eating == 6 else 0
    elif asleep:
        eyes, mouth = EYES_BLINK, "flat"
    else:
        eyes, mouth = FACES[mood]
        beat %= IDLE_BEATS
        if beat == 2 and mood in ("content", "happy"):
            eyes = EYES_BLINK if mood == "content" else EYES_JOY
        if mood in ("happy", "ecstatic"):
            dy = -1 if beat in (1, 3) else 0                      # a little hop
        elif mood == "hungry" and beat in (1, 3):
            eyes = dict(eyes, c=tuple((x, y + 1) for x, y in eyes["c"]))     # the tears run down
    _paint(grid, BLUSH)
    _paint(grid, eyes)
    _paint(grid, MOUTHS[mouth])
    if eating is not None and eating <= 3 and snack:              # the snack coming in from the right
        x, y = ((11, 8), (10, 8), (9, 9), (8, 9))[eating]
        for sy in range(-1, 4):                                   # a dark outline, so it shows against any body colour
            for sx in range(-1, 5):
                if 0 <= x + sx < 16 and 0 <= y + sy < 16 and (eating < 3 or sx > 1):
                    grid[y + sy][x + sx] = "O"
        for key, sx, sy in (c for row in SNACK for c in row):
            if 0 <= x + sx < 16 and 0 <= y + sy < 16 and (eating < 3 or sx > 1):
                grid[y + sy][x + sx] = key
    if level >= CROWN_LEVEL:
        for x, y in CROWN[species]:
            grid[y][x] = "G"
    if (mood == "ecstatic" and eating is None) or eating == 6 or (shiny and eating is None):
        _sparkle(grid, beat if eating is None else 0)
    if dy:
        blank = [None] * 16
        grid = ([blank] + grid[:15]) if dy > 0 else (grid[1:] + [blank])
    return grid


def _sparkle(grid, beat):
    for x, y in SPARKLES[beat % 2]:
        for ddx, ddy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
            if 0 <= x + ddx < 16 and 0 <= y + ddy < 16 and grid[y + ddy][x + ddx] is None:
                grid[y + ddy][x + ddx] = "c" if (ddx, ddy) != (0, 0) else "x"


# ------------------------------------------------------------------ what it says
LINES = {
    "hungry": ("I'm hungry… a tidier library would make my day.", "My tummy is rumbling. Could we fill in some tags?",
               "It's been a while. I'd love a snack!"),
    "content": ("Hello! Tidy something up and I get a snack.", "Nice to see you. Is there anything to organise today?",
                "I'm doing fine. A few more genres would be lovely."),
    "happy": ("Mmm, this library is getting nice and tidy!", "I'm full and happy. Thank you!", "Everything is in good shape."),
    "ecstatic": ("So tidy! I'm sparkling!", "This is the tidiest library I've ever lived in!", "Perfect. Just perfect."),
}
EMPTY_LINE = "Scan a folder and I'll move in!"
POKES = {"cat": ("purr…", "mrrp!", "*headbutt*"), "blob": ("boop!", "blorp~", "hehe!"),
         "dog": ("woof!", "*tail wag*", "arf arf!"), "bear": ("grrr… hug?", "*happy rumble*", "hehe, that tickles"),
         "bunny": ("*nose twitch*", "thump thump!", "*binky*"), "duck": ("quack!", "*waddle*", "qua-ack!"),
         "egg": ("*the egg wobbles*", "*tap tap* from inside…", "*it feels warm*")}
EGG_LINES = ("An egg! Take care of your library for a day and it will hatch.", "Something is moving in there…",
             "Tidy something up and I will hatch!")
HOW_IT_WORKS = ("They eat when your library gets tidier: more tracks with artist and title tags, genres, Clean or Explicit known and "
                "loudness measured, or duplicate copies actually leaving. It is always a share of your library, so a big library "
                "is no better than a small one at feeding, and adding or scanning tracks never feeds them (untidy ones make them hungrier). "
                "A day counts as a day of care when your library got tidier that day. You start with an egg that hatches into a random "
                "creature on your first day of care, and each creature levels up with its days of care. More creatures need a BIGGER "
                "library (counted up to 20,000 songs) and a TIDIER one together; room you have earned is kept for good, so cleaning up "
                "and deleting songs never takes a creature away. Fixing tracks yourself (editing tags, Review mode, marking Clean or Explicit) "
                "feeds them 5 times as much as the same fixes done automatically.")


def say(mood, seed=0, empty=False, egg=False):
    """A line the creature says; seed (for example the day of the year) picks one, so it does not change on every click."""
    if empty:
        return EMPTY_LINE
    if egg:
        return EGG_LINES[seed % len(EGG_LINES)]
    lines = LINES.get(mood) or LINES["content"]
    return lines[seed % len(lines)]


def poke(species, seed=0):
    lines = POKES.get(species or "egg") or POKES["cat"]
    return lines[seed % len(lines)]


def hatch_line(species, shiny):
    return f"It hatched! It's a {'shiny ' if shiny else ''}{SPECIES[species].lower()}!"


def meal_line(event):
    return f"Yum! {event['text']}." + (" I'm full for today, but thank you!" if event.get("full") else "")

# crate is free software: GPL-3.0-or-later. See the LICENSE file.
"""The pets' house: a little dollhouse where every creature has a room of its own, and now and then goes visiting.

This file has no screen code, only the rules of the little world (the app draws it). Time moves in ticks, about eight a
second. Everything random comes from a generator that is passed in, so the world can be tested.

The house:
  * one room per creature (an egg gets a room too, with a basket), side by side on a floor, with a doorway in each wall;
  * with more than one floor there is a stairwell on the right, and the creatures climb it to reach the other floors;
  * a room has a bed, a food bowl and a water bowl, and a few things on the walls that are only for show.

What the creatures do on their own, because of what they need:
  * wander about their room, nap on the bed when tired, eat from the bowl when peckish, drink when thirsty, play when bored;
  * now and then walk to another creature's room (a visit): they chat, may play or nap together, share a snack, and go home.

What is only for show: the bowls' contents. Real food still comes only from your library getting tidier (see cratepet.py).
While the library is hungry the bowls are empty, and a creature that goes to one just waits and looks sad.
"""
import math
import random

ROOM_W, ROOM_H = 168, 150             # one room, in the house's own units (the app scales it to the window)
WALL = 8                              # the thickness of a floor, and of the walls between rooms
MARGIN = 14                           # the house's outer wall, at each side
STAIR_W = 56                          # the stairwell, when there is more than one floor
ROOF_H, GROUND_H = 52, 26
DOOR_H = 72                           # the height of a doorway
STEP = 18                             # how far each way a creature stands from the middle of the stairs
WALK = 2.6                            # units per tick
EAT_TICKS, DRINK_TICKS = 40, 28
EMOTES = (":D", ":<", "(._.)", ":)", "^_^", "<3", ":P", ">_<", "(o_o)", "!", "~", "XD")   # only letters Silkscreen has

AWAKE_FREE = ("idle", "walk", "stay")  # states in which a creature can be drawn into a chat


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def grid(n):
    """(columns, floors) of the house for n creatures."""
    n = max(n, 1)
    cols = 1 if n == 1 else 2 if n in (2, 4) else 3 if n in (3, 5, 6) else 4
    return cols, -(-n // cols)


class Layout:
    """Where everything is, for a house with n rooms. Room k is on floor k // cols (the ground floor is 0)."""

    def __init__(self, n):
        self.n = max(n, 1)
        self.cols, self.rows = grid(self.n)
        self.stairs = self.rows > 1
        self.slots = self.cols * self.rows
        self.W = 2 * MARGIN + self.cols * ROOM_W + (STAIR_W if self.stairs else 0)
        self.H = ROOF_H + self.rows * ROOM_H + GROUND_H

    def cell(self, k):
        return divmod(k, self.cols)                       # (floor, column)

    def rect(self, k):
        fl, col = self.cell(k)
        x0, y0 = MARGIN + col * ROOM_W, ROOF_H + (self.rows - 1 - fl) * ROOM_H
        return x0, y0, x0 + ROOM_W, y0 + ROOM_H

    def floor_y(self, fl):
        """The height at which feet touch the floor of floor fl."""
        return ROOF_H + (self.rows - fl) * ROOM_H - WALL

    def stair_x(self):
        return MARGIN + self.cols * ROOM_W + STAIR_W / 2

    def bounds(self, k):
        """(xmin, xmax, ymin, ymax): where a creature's feet may stand in room k."""
        x0, _, x1, _ = self.rect(k)
        fy = self.floor_y(self.cell(k)[0])
        return x0 + WALL + 24, x1 - WALL - 24, fy - 20, fy - 3

    def spots(self, k):
        """The bed, the bowls and where to stand to use them. Every second room is the other way round."""
        x0, _, x1, _ = self.rect(k)
        fy = self.floor_y(self.cell(k)[0])
        d = -1 if k % 2 else 1
        near, far = (x1, x0) if d == 1 else (x0, x1)      # the wall the bowls are against, and the one the bed is against
        bed = (far - d * -44, fy - 8)
        food, water = (near - d * 80, fy), (near - d * 30, fy)
        return {"dir": d, "bed": bed, "nest": bed, "food": food, "water": water,
                "eat": (food[0] - d * 38, fy - 8), "drink": (water[0] - d * 34, fy - 16)}

    def slot_at(self, x, y):
        """The room that contains this point, or None."""
        for k in range(self.n):
            x0, y0, x1, y1 = self.rect(k)
            if x0 <= x <= x1 and y0 <= y <= y1:
                return k
        return None


class Critter:
    def __init__(self, i, kind):
        self.i, self.kind = i, kind                      # kind: a species, or "egg"
        self.x = self.y = self.tx = self.ty = 0.0
        self.fl = self.tfl = 0                           # the floor it is on, and the floor it is heading for
        self.path = []                                   # waypoints still to walk
        self.state, self.goal, self.age, self.left = "idle", "wander", 0, 20
        self.face = 1
        self.energy = self.food = self.water = self.fun = 0.8
        self.say, self.say_left = "", 0
        self.cool, self.partner, self.hop = 0, None, 0
        self.visit = None                                # the creature whose room this one is visiting (None: at home)
        self.visit_left = 0

    @property
    def egg(self):
        return self.kind == "egg"

    def look(self, tx):
        if abs(tx - self.x) > 1:
            self.face = 1 if tx > self.x else -1


class House:
    def __init__(self, rng=None):
        self.rng = rng or random.Random()
        self.cr = []
        self.L = Layout(1)
        self.ticks = 0
        self.feast_left = 0                             # ticks the bowls stay full after a real meal
        self.hungry = False
        self._handlers = {"idle": self._idle, "walk": self._walk, "sleep": self._sleep, "eat": self._eat,
                          "drink": self._drink, "beg": self._beg, "play": self._play, "chat": self._chat_state,
                          "stay": self._stay}

    # ------------------------------------------------------------ the family
    def sync(self, pets):
        """Make the creatures match the saved family: [{'species': name or None}, ...] (None: still an egg)."""
        n = len(pets)
        new = Layout(n)
        relayout = (new.cols, new.rows) != (self.L.cols, self.L.rows)
        self.L = new
        for i, p in enumerate(pets):
            kind = p.get("species") or "egg"
            if i >= len(self.cr):
                c = Critter(i, kind)
                self.cr.append(c)
                self._home(c)
            elif self.cr[i].kind != kind:
                c = self.cr[i]
                was_egg = c.egg
                c.kind = kind
                if was_egg and kind != "egg":                # it hatched: it hops out of the basket
                    self._home(c)
                    c.state, c.left, c.hop = "idle", 12, 6
                    c.say, c.say_left = "!", 30
        del self.cr[n:]
        if relayout:                                         # the house grew: everybody goes back to their own room
            for c in self.cr:
                self._home(c)

    def _home(self, c):
        """Put a creature in its own room (an egg in its basket)."""
        c.fl = c.tfl = self.L.cell(c.i)[0]
        c.path, c.visit = [], None
        c.state, c.goal, c.left = "idle", "wander", 20
        if c.egg:
            c.x, c.y = self.L.spots(c.i)["nest"]
        else:
            xmin, xmax, ymin, ymax = self.L.bounds(c.i)
            c.x, c.y = self.rng.uniform(xmin, xmax), self.rng.uniform(ymin, ymax)
        c.tx, c.ty = c.x, c.y

    def room_of(self, c):
        """The room a creature is standing in (None on the stairs)."""
        L = self.L
        if L.stairs and c.x >= MARGIN + L.cols * ROOM_W:
            return None
        col = clamp(int((c.x - MARGIN) // ROOM_W), 0, L.cols - 1)
        k = c.fl * L.cols + col
        return k if k < L.n else None

    # ------------------------------------------------------------ what you can do
    def poke(self, i, text):
        c = self.cr[i]
        c.hop = 5
        c.say, c.say_left = text, 36
        if c.state == "sleep":
            self._wake(c)

    def treat(self, hungry):
        """You touched a bowl. Returns False when the library is hungry (the bowls stay empty: only a tidier library
        feeds them), otherwise everybody awake goes to eat."""
        if hungry:
            for c in self.cr:
                if not c.egg and c.state != "sleep":
                    c.say, c.say_left = "…", 24
            return False
        self.feast(treat=True)
        return True

    def feast(self, treat=False):
        """A real meal (or a treat): the bowls fill and everyone comes to eat."""
        self.feast_left = 700
        for c in self.cr:
            if c.egg:
                continue
            if c.state == "sleep":
                self._wake(c)
            c.food = min(c.food, 0.3)
            self._go(c, "eat")
            c.say, c.say_left = "!", 20

    def call(self, x, y):
        """You clicked the floor of a room: the creature nearest to that spot, on that floor, walks over. Returns its
        number, or None."""
        k = self.L.slot_at(x, y)
        if k is None:
            return None
        fl = self.L.cell(k)[0]
        awake = [c for c in self.cr if not c.egg and c.state not in ("sleep", "chat") and c.fl == fl and self.room_of(c) is not None]
        if not awake:
            return None
        c = min(awake, key=lambda o: (o.x - x) ** 2 + (o.y - y) ** 2)
        xmin, xmax, ymin, ymax = self.L.bounds(k)
        c.goal = "wander"
        if c.visit is not None:
            c.visit_left = max(c.visit_left, 120)
        self._route(c, clamp(x, xmin, xmax), clamp(y, ymin, ymax), fl)
        self._set(c, "walk")
        c.say, c.say_left = "!", 18
        return c.i

    def bowl_at(self, x, y):
        """('food' or 'water', room) if the point is on a bowl, else None."""
        for k in range(self.L.n):
            sp = self.L.spots(k)
            for kind in ("food", "water"):
                bx, by = sp[kind]
                if abs(x - bx) <= 22 and by - 24 <= y <= by + 8:
                    return kind, k
        return None

    def thirst(self):
        """You clicked a water bowl: everybody awake that is free goes for a drink."""
        for c in self.cr:
            if not c.egg and c.state in ("idle", "walk", "stay"):
                self._go(c, "drink")

    # ------------------------------------------------------------ one tick
    def step(self, hungry=False):
        self.hungry = hungry
        self.ticks += 1
        if self.feast_left > 0:
            self.feast_left -= 1
        for c in self.cr:
            if c.egg:
                c.hop, c.say_left = max(0, c.hop - 1), max(0, c.say_left - 1)
                continue
            self._needs(c)
            c.age += 1
            c.cool = max(0, c.cool - 1)
            c.hop = max(0, c.hop - 1)
            if c.say_left > 0:
                c.say_left -= 1
            if c.visit is not None and c.state not in ("walk", "chat"):
                c.visit_left -= 1
            self._handlers[c.state](c)
        self._meetings()

    @property
    def bowl_full(self):
        return self.feast_left > 0 or not self.hungry

    def _needs(self, c):
        asleep = c.state == "sleep"
        c.energy = clamp(c.energy + (0.006 if asleep else -0.0022), 0, 1)
        c.food = clamp(c.food - 0.0018, 0, 1)
        c.water = clamp(c.water - 0.0022, 0, 1)
        c.fun = clamp(c.fun - 0.0025, 0, 1)

    # ------------------------------------------------------------ getting about
    def _set(self, c, state, left=0):
        c.state, c.age, c.left = state, 0, left

    def _wake(self, c):
        self._set(c, "idle", 6)
        c.say, c.say_left = "~", 16

    def _route(self, c, tx, ty, tfl):
        """Plan the walk to (tx, ty) on floor tfl: along the floor, and up or down the stairs when the floors differ."""
        L = self.L
        pts = []
        fl = c.fl
        if tfl != fl and L.stairs:
            sx = L.stair_x()
            while fl != tfl:
                nxt = fl + 1 if tfl > fl else fl - 1
                lo, hi = L.floor_y(fl) - 8, L.floor_y(nxt) - 8
                # two flights with a landing between them (up: right then left; down: the same way back)
                pts += [(sx - STEP, lo), (sx + STEP, (lo + hi) / 2), (sx - STEP, hi)]
                fl = nxt
        pts.append((tx, ty))
        c.path, c.tfl = pts, tfl
        c.tx, c.ty = tx, ty

    def _where(self, c):
        """The room whose things this creature uses right now: its own, or the one it is visiting."""
        if c.visit is None:
            return c.i
        k = self.room_of(c)
        return c.i if k is None else k

    def _go(self, c, goal, room=None):
        """Head for wherever `goal` happens: in this creature's own room, or in `room`."""
        L = self.L
        if room is None:
            room = self._where(c)
        c.goal = goal
        sp = L.spots(room)
        fl = L.cell(room)[0]
        xmin, xmax, ymin, ymax = L.bounds(room)
        slot = sum(1 for o in self.cr if o is not c and not o.egg and o.goal == goal and o.state in ("walk", goal)
                   and self.room_of(o) == room)
        if goal in ("eat", "beg"):
            tx, ty = sp["eat"][0] - sp["dir"] * (slot % 2) * 16, sp["eat"][1] - slot * 8
        elif goal == "drink":
            tx, ty = sp["drink"][0] - sp["dir"] * (slot % 2) * 12, sp["drink"][1] - slot * 6
        elif goal == "sleep":
            tx, ty = sp["bed"][0] + (slot % 3 - 1) * 24, sp["bed"][1] + (slot // 3) * 6
        else:
            goal = c.goal = "wander"
            tx, ty = self.rng.uniform(xmin, xmax), self.rng.uniform(ymin, ymax)
        self._route(c, clamp(tx, xmin - 10, xmax + 10), clamp(ty, ymin, ymax), fl)
        self._set(c, "walk")

    def _go_home(self, c):
        """The visit is over."""
        c.visit, c.cool = None, 420
        self._go(c, "wander", room=c.i)

    def _start_visit(self, c):
        """Walk to another creature's room."""
        others = [o for o in self.cr if o is not c]
        if not others:
            return self._go(c, "wander")
        weights = [0.3 if o.egg else (1.0 if o.state != "sleep" else 0.6) for o in others]
        host = self.rng.choices(others, weights=weights)[0]
        k = self.room_of(host)
        k = host.i if k is None else k
        xmin, xmax, ymin, ymax = self.L.bounds(k)
        tx = clamp(host.x - 40 * host.face, xmin, xmax)
        ty = clamp(host.y, ymin, ymax)
        c.visit, c.visit_left, c.goal = host.i, self.rng.randint(300, 560), "visit"
        self._route(c, tx, ty, self.L.cell(k)[0])
        self._set(c, "walk")
        c.say, c.say_left = self.rng.choice((":D", "~", "^_^")), 20

    def _decide(self, c):
        others = any(o is not c for o in self.cr)
        weights = {"wander": 3.0,
                   "sleep": max(0.0, 1 - c.energy) * 9,
                   "drink": max(0.0, 1 - c.water) * 5,
                   "play": max(0.0, 1 - c.fun) * 5,
                   "visit": 1.7 if others and c.cool == 0 and c.energy > 0.3 else 0.0}
        if self.bowl_full:
            weights["eat"] = max(0.0, 1 - c.food) * 6
        elif self.hungry:
            weights["beg"] = 2.5
        goal = self.rng.choices(list(weights), weights=list(weights.values()))[0]
        if goal == "visit":
            self._start_visit(c)
        elif goal == "play":
            c.goal = "play"
            self._set(c, "play", self.rng.randint(60, 110))
        else:
            self._go(c, goal)

    def _arrive(self, c):
        g = c.goal
        room = self.room_of(c)
        face = self.L.spots(room if room is not None else c.i)["dir"]
        if g == "sleep":
            self._set(c, "sleep", self.rng.randint(160, 300))
        elif g == "eat":
            c.face = face
            if self.bowl_full:
                self._set(c, "eat", EAT_TICKS)
            else:
                self._set(c, "beg", 50)
        elif g == "beg":
            c.face = face
            self._set(c, "beg", 50)
            c.say, c.say_left = "…", 40
        elif g == "drink":
            c.face = face
            self._set(c, "drink", DRINK_TICKS)
        elif g == "visit":
            host = self.cr[c.visit] if c.visit is not None and c.visit < len(self.cr) else None
            if host is not None and not host.egg and host.state in AWAKE_FREE + ("play", "eat", "drink", "beg") \
                    and self.room_of(host) == room and host.cool == 0 and c.cool == 0:
                self._chat(c, host)
            else:
                if host is not None and host.egg:
                    c.say, c.say_left = "<3", 30
                self._set(c, "stay", self.rng.randint(20, 50))
        elif c.visit is not None:
            self._set(c, "stay", self.rng.randint(20, 50))
        else:
            self._set(c, "idle", self.rng.randint(14, 48))

    # ------------------------------------------------------------ the states
    def _walk_path(self, c, speed):
        """Move along the planned route. True when the end is reached."""
        if not c.path:
            return True
        px, py = c.path[0]
        dx, dy = px - c.x, py - c.y
        d = math.hypot(dx, dy)
        if d <= speed:
            c.x, c.y = px, py
            c.path.pop(0)
            if len(c.path) == 1:
                c.fl = c.tfl                          # the stairs are climbed: the last stretch is on the new floor
            return not c.path
        c.x += dx / d * speed
        c.y += dy / d * speed
        c.look(px)
        return False

    def _idle(self, c):
        c.left -= 1
        if c.left > 0:
            return
        if c.visit is not None:
            self._set(c, "stay", self.rng.randint(15, 45))
        else:
            self._decide(c)

    def _walk(self, c):
        if self._walk_path(c, WALK):
            self._arrive(c)

    def _sleep(self, c):
        c.left -= 1
        if c.age % 26 == 1:
            c.say, c.say_left = "z", 18
        if c.left <= 0 or c.energy >= 1:
            self._wake(c)

    def _eat(self, c):
        c.left -= 1
        c.food = clamp(c.food + 0.025, 0, 1)
        if c.left <= 0:
            c.say, c.say_left = "yum!", 24
            self._set(c, "idle", self.rng.randint(14, 40))

    def _drink(self, c):
        c.left -= 1
        c.water = clamp(c.water + 0.035, 0, 1)
        if c.left <= 0:
            c.say, c.say_left = "*glug*", 20
            self._set(c, "idle", self.rng.randint(14, 40))

    def _beg(self, c):
        c.left -= 1
        if c.left <= 0:
            self._set(c, "idle", self.rng.randint(20, 60))

    def _play(self, c):
        c.left -= 1
        if c.age % 12 == 3:
            c.hop = 4
            c.say, c.say_left = self.rng.choice((":D", "XD", "!")), 14
        c.fun = clamp(c.fun + 0.012, 0, 1)
        if c.left <= 0:
            self._set(c, "idle", self.rng.randint(14, 40))

    def _stay(self, c):
        """Hanging about in somebody else's room."""
        c.left -= 1
        host = self.cr[c.visit] if c.visit is not None and c.visit < len(self.cr) else None
        room = self.room_of(c)
        host_here = host is not None and room is not None and self.room_of(host) == room
        if c.visit_left <= 0 or c.energy < 0.25 or c.water < 0.1:
            return self._go_home(c)
        if not host_here and c.visit_left > 40:
            c.visit_left = 40                          # nobody home: not much point staying
        if c.left > 0 or room is None:
            return
        r = self.rng.random()
        if host_here and host.state == "sleep" and r < 0.35 and c.energy < 0.85:
            self._go(c, "sleep", room=room)            # curl up next to the sleeper
        elif host_here and r < 0.55 and host.cool == 0 and c.cool == 0 and host.state in AWAKE_FREE:
            self._chat(c, host)
        elif r < 0.72 and self.bowl_full and c.food < 0.7:
            self._go(c, "eat", room=room)
        elif r < 0.85 and c.water < 0.6:
            self._go(c, "drink", room=room)
        elif r < 0.95:
            xmin, xmax, ymin, ymax = self.L.bounds(room)
            c.goal = "stay"
            self._route(c, self.rng.uniform(xmin, xmax), self.rng.uniform(ymin, ymax), c.fl)
            self._set(c, "walk")
        else:
            c.left = self.rng.randint(20, 50)
            c.say, c.say_left = self.rng.choice(EMOTES), 16

    def _chat(self, a, b):
        left = self.rng.randint(18, 30)
        for x, y in ((a, b), (b, a)):
            self._set(x, "chat", left)
            x.partner, x.cool = y.i, 140
            x.look(y.x)
            x.say, x.say_left = self.rng.choice(EMOTES), 24

    def _chat_state(self, c):
        c.left -= 1
        if c.left > 0:
            if c.left % 9 == 0:
                c.say, c.say_left = self.rng.choice(EMOTES), 18
            return
        o = self.cr[c.partner] if c.partner is not None and c.partner < len(self.cr) else None
        if o is None or o.state != "chat" or o.partner != c.i or c.i > o.i:
            self._set(c, "idle", 10)             # (the creature with the lower number decides for both)
            return
        r = self.rng.random()
        room = self.room_of(c)
        if c.energy < 0.5 and o.energy < 0.5 and room is not None and self.room_of(o) == room:
            for x in (c, o):
                self._go(x, "sleep", room=room)  # sleepy friends curl up together
        elif r < 0.45:
            for x in (c, o):
                x.goal = "play"
                self._set(x, "play", self.rng.randint(60, 100))
        else:
            for x in (c, o):
                self._set(x, "idle", self.rng.randint(8, 30))

    # ------------------------------------------------------------ meetings
    def _meetings(self):
        free = [c for c in self.cr if not c.egg and c.state in AWAKE_FREE and c.cool == 0]
        for n, a in enumerate(free):
            for b in free[n + 1:]:
                if a.state in AWAKE_FREE and b.state in AWAKE_FREE and a.fl == b.fl and abs(a.x - b.x) < 46 \
                        and abs(a.y - b.y) < 26 and self.rng.random() < 0.12:
                    self._chat(a, b)


def pose(c, mood):
    """How to draw a creature right now: {'mood', 'eating', 'snack', 'asleep', 'lift'} (eating: None or a beat 0 to 6;
    lift: how many units to raise it, for hops and steps)."""
    out = {"mood": mood, "eating": None, "snack": True, "asleep": False, "lift": 0}
    st = c.state
    if st == "sleep":
        out["asleep"] = True
    elif st == "eat":
        out["eating"] = (c.age // 4) % 7
    elif st == "drink":
        out["eating"], out["snack"] = 1 + (c.age // 4) % 3, False
    elif st in ("chat", "play"):
        out["mood"] = "happy" if mood in ("content", "hungry") else mood
    elif st == "beg" or (mood == "hungry" and st in AWAKE_FREE):
        out["mood"] = "hungry"
    if st == "walk":
        out["lift"] = 3 if (c.age // 2) % 2 else 0
    if c.hop:
        out["lift"] = max(out["lift"], 8 if c.hop > 2 else 4)
    return out

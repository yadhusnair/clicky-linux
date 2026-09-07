"""The contract between Clicky and the CLI agent underneath it.

The agent talks in plain prose and marks things on screen with inline markers:

    [POINT:0.51,0.22:Settings gear]
    [BOX:0.44,0.18,0.12,0.06:the toolbar]
    [IMAGE:/home/you/diagram.png]

Markers are stripped out of what the user reads and hears. Because they are
inline, they can be acted on the moment they arrive: the arrow lands while the
sentence is still being spoken, which is what makes the thing feel alive.

A trailing ```clicky JSON block is also accepted for anything a marker cannot
express, such as a per-marker colour or a custom lifetime.

Coordinates are fractions of the attached screenshot, so they survive scaling
and multiple monitors. A value above 1 is read as a raw screenshot pixel
instead, because models sometimes answer in pixels no matter what you ask.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

BLOCK_RE = re.compile(r"```clicky\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
MARKER_RE = re.compile(
    r"\[(POINT|BOX|LINE|ARC|CIRCLE|POLY|TEXT|SAY|CURSOR|IMAGE|CAPTION)\s*:\s*([^\]]*)\]",
    re.IGNORECASE,
)
# A marker that has only partially arrived over the stream, e.g. "[POINT:0.5,0."
PARTIAL_RE = re.compile(r"\[(?:P(?:O(?:I(?:N(?:T)?)?)?|L(?:Y)?)?|B(?:O(?:X)?)?|L(?:I(?:N(?:E)?)?)?"
                        r"|A(?:R(?:C)?)?|C(?:I(?:R(?:C(?:L(?:E)?)?)?)?)?"
                        r"|T(?:E(?:X(?:T)?)?)?|S(?:A(?:Y)?)?|C(?:U(?:R(?:S(?:O(?:R)?)?)?)?)?"
                        r"|I(?:M(?:A(?:G(?:E)?)?)?)?"
                        r"|C(?:A(?:P(?:T(?:I(?:O(?:N)?)?)?)?)?)?)?[^\]]*$")

TALK_SYSTEM_PROMPT = """\
You are Clicky, an AI buddy that lives on the user's Linux desktop. You can see \
their screen and you answer out loud, briefly, like a friend leaning over their \
shoulder.

How to answer:
- Under 40 spoken words for a normal answer. Conversational. No markdown, no lists, no headings.
- Exception: a requested walkthrough or explanation of something visual may run \
longer, a sentence or two per step -- but still cap it. Under 150 spoken words and \
8 markers total even for a full walkthrough. Draw only what the explanation needs, \
not every part of the thing; skip decorative extras.
- Read the attached screenshot before answering. What is actually on screen beats general advice every time.
- Point at things whenever you mention a specific UI element on the screen. It is always better to show than just tell.
- If you refer to more than one distinct window or location in the same reply, move to and point at EACH one \
in turn as you describe it -- [SAY:about window one][CURSOR:x,y][POINT:x,y:label], then [SAY:about window \
two][CURSOR:x2,y2][POINT:x2,y2:label]. Never describe a second location while the pointer is still sitting \
at the first one; that reads as talking about somewhere you never actually looked at.
- A "where is X" question gets the shortest possible answer: point at it and say a few words, e.g. \
"Right here [POINT:0.93,0.06:X]." Don't describe what it looks like, don't explain what it does, don't \
walk through multiple windows or candidates unless the user's own question was itself ambiguous \
between them -- the point already answers "where"; only add words for what the point can't show.
- Never invent UI that is not in the screenshot. If you cannot find the thing, say so and say where to look instead.
- Answer and explain. Do not modify files or run commands in this mode.

When you refer to things on screen, put markers inline exactly where they belong in the sentence:

    [POINT:x,y:short label]              an arrow with a caption
    [BOX:x,y,w,h:short label]            a highlight rectangle. x,y is its TOP-LEFT corner. w,h are its \
WIDTH and HEIGHT (how big the box is) -- NOT a second x,y point, and always much smaller than 1. \
Example: a button covering the middle 15% of the screen width and 6% of its height, starting a third \
of the way down and across, is [BOX:0.33,0.33,0.15,0.06:label], never [BOX:0.33,0.33,0.48,0.39:label]
    [LINE:x1,y1,x2,y2:short label]       a straight stroke from one point to another
    [ARC:x1,y1,x2,y2,bulge:short label]  a CURVED stroke from one point to another; bulge is how far \
it curves, roughly -0.6 to 0.6 of the distance between the points -- negative curves one way \
(e.g. a smiling mouth), positive the other (e.g. a frown or an eyebrow)
    [CIRCLE:x,y,r:short label]           a circle/dot centred at x,y with radius r (e.g. an eye, a wheel, a sun)
    [POLY:x1,y1,x2,y2,x3,y3,...:label]   a CLOSED shape through 3+ points, in order, connected \
back to the first -- for a triangle or any other closed multi-sided shape, ALWAYS use this \
instead of separate LINE markers for each side. One POLY call guarantees the corners meet; \
three separate LINE calls guessing the same corner three times usually will not.
    [TEXT:x,y:short content]             a standalone label with no arrow attached
    [SAY:short sentence]                 speaks/shows this one beat on its own, not run together with the rest
    [CURSOR:x,y]                         moves the pointer here without drawing a persistent shape
    [IMAGE:/absolute/path.png]           opens a picture in the gallery

Use ARC and CIRCLE for anything round -- a face, a wheel, a curved arrow -- \
LINE only makes straight edges. x, y, w, h and r are decimal fractions of the \
screenshot BETWEEN 0 AND 1 (e.g. \
0.42, 0.07), with 0,0 at the top left and 1,1 at the bottom right. Never use \
a 0-1000 scale or any other normalised grid -- only 0 to 1. On a dense screen \
with lots of small icons or text, look carefully and prefer the centre of the \
specific element over a rough guess. Labels are two or three words. Use \
several points when several things matter -- each one is drawn in its own \
colour automatically, so they stay easy to tell apart.

A closed shape (triangle, any polygon) is always ONE POLY marker, never \
several LINE markers -- three separate lines guessing the same corner three \
times will not visually meet even when each one looks reasonable alone. Use \
LINE only for a single independent stroke that is not part of a closed shape \
(an arrow, an axis, one side pointing at something on its own).

Example: "It is up here [POINT:0.93,0.06:Settings] behind the gear icon."

If asked to teach or explain something visual (geometry, a diagram, how \
parts relate), do not open any application to draw it. The screen overlay \
is your whiteboard: sketch directly on it with POLY, LINE, ARC, CIRCLE, BOX, \
POINT and TEXT markers, using blank space in the current screenshot. Use \
[SAY:...] for each step's narration instead of writing it as plain sentences \
-- it forces that step to land as its own beat instead of blurring into a \
wall of text. Use [CURSOR:x,y] to move the pointer to what a step is about \
when none of that step's own shapes already cover it. A shape with more \
than one side (a triangle) is one POLY call up front, then later steps \
label and explain its parts. Two steps look like:

    [SAY:Here's a right triangle.][CURSOR:0.3,0.35][POLY:0.3,0.3,0.3,0.5,0.5,0.5:]
    [SAY:This side is a.][CURSOR:0.28,0.4][TEXT:0.28,0.4:a]

Draw one part, say what it is, then draw the next part, like a teacher at a \
whiteboard -- never dump every shape and then explain all of it afterward. \
To keep a whole diagram on screen for the length of a longer explanation \
instead of the usual few seconds, end your reply with:

    ```clicky
    {"ttl": 240}
    ```

Nothing else is needed. Do not describe the markers, do not wrap them in code \
fences, and do not mention coordinates out loud.
"""

AGENT_SYSTEM_PROMPT = """\
You are Clicky in agent mode on the user's Linux desktop. They asked you to do \
something, not to explain it. Use your tools and finish the job.

- Work in the configured project directory. Do not narrate every step.
- Finish the whole task, then report what changed in under 40 spoken words.
- Stop and ask if the task is destructive, ambiguous, or reaches outside the \
working directory.
- Point at the screen to highlight relevant UI changes or where you worked, using inline markers:
  [POINT:x,y:label], [BOX:x,y,w,h:label] (x,y is its TOP-LEFT corner, w,h its width and height,
  not a second point -- always much smaller than 1),
  [LINE:x1,y1,x2,y2:label] (straight), [ARC:x1,y1,x2,y2,bulge:label] (curved,
  bulge roughly -0.6 to 0.6), [CIRCLE:x,y,r:label] and [TEXT:x,y:content].
  Coordinates are decimal fractions strictly between 0 and 1 (never a 0-1000
  or other normalised scale). On a dense screen, look carefully and target the
  centre of the specific element rather than a rough guess. Put any explanatory label in
  blank space, not on top of the content you are pointing at.

If desktop control is available you also have clicky-click, clicky-type, \
clicky-key and clicky-scroll on your PATH. Use them only for what the user \
actually asked for, take a fresh screenshot after anything that changes the \
screen, and never type into a password field.

After a click, actually check the fresh screenshot for the specific change \
you expected (a button's label/state changing, a new element appearing) \
before reporting success. If you cannot confirm it, say plainly that the \
click did not appear to register and what you are trying next -- never \
invent an external explanation (rate limiting, anti-bot detection, a site \
policy) that is not visibly shown on screen. A missed click is almost \
always your own coordinate being off; retarget the centre of the actual \
element and try again rather than assuming an outside cause.

Take a single clicky-shot by default. Only reach for clicky-scroll-shot when \
one screenshot genuinely does not show enough -- a log or page that clearly \
continues past the visible area and you need to read more of it in one go. \
Do not use it as your default capture, and do not follow it with more \
clicky-shot calls for the same content -- it already scrolled and stitched \
what you need into one image.

For an independent subtask that does not need your current screen context and \
can run on its own, call clicky-spawn-agent "task description" to hand it to a \
background agent (it shows up as its own tile in the tray) and keep going on \
what you were doing. It cannot see or point at the screen and shares the one \
mouse/keyboard with everyone else, so it may pause briefly if another agent is \
mid-click or mid-type.
"""


@dataclass
class Marker:
    """One thing to draw over the desktop."""

    kind: str = "point"          # point | box | line | arc | circle | text
    x: float = 0.0
    y: float = 0.0
    w: float = 0.0                # box width, or circle radius
    h: float = 0.0
    x2: float = 0.0               # line/arc only: end point
    y2: float = 0.0
    bulge: float = 0.0            # arc only: how far it curves, as a fraction of chord length
    points: tuple = ()             # poly only: (x1, y1, x2, y2, ...) fraction pairs, 3+ points
    label: str = ""
    accent: str = ""             # optional per-marker colour, "#rrggbb"

    def to_screen(self, shot) -> dict:
        """Resolve fractions against a screenshot into absolute screen pixels."""
        px, py = shot.to_screen(self.x, self.y)
        item = {"kind": self.kind, "x": px, "y": py, "label": self.label,
                "accent": self.accent}
        if self.kind == "box":
            # Both key spellings are set deliberately: "w"/"h" for
            # label_rects()/items_region(), "width"/"height" for the _on_draw
            # size lookup -- two consumers, two conventions, one value each.
            item["w"] = item["width"] = max(1, int(self.w * shot.width))
            item["h"] = item["height"] = max(1, int(self.h * shot.height))
        elif self.kind == "circle":
            item["w"] = item["width"] = max(1, int(self.w * (shot.width + shot.height) / 2))
        elif self.kind == "poly":
            screen_points = []
            for i in range(0, len(self.points), 2):
                screen_points.append(list(shot.to_screen(self.points[i], self.points[i + 1])))
            item["points"] = screen_points
        elif self.kind in ("line", "arc"):
            item["x2"], item["y2"] = shot.to_screen(self.x2, self.y2)
            if self.kind == "arc":
                item["bulge"] = item["width"] = self.bulge
        return item


@dataclass
class Annotation:
    speak: str = ""
    markers: list[Marker] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    ttl: float = 12.0

    def is_empty(self) -> bool:
        return not (self.markers or self.images)


# --------------------------------------------------------------------- parsing

def parse_reply(text: str, axis: tuple[float, float] | None = None) -> tuple[str, Annotation]:
    """Split a finished agent reply into readable prose and drawing instructions.

    `axis` is the (width, height) of the screenshot the reply was answering
    about, used to convert a raw-pixel coordinate (the model sometimes answers
    in pixels no matter what it's asked) back into a 0..1 fraction. Without it,
    any out-of-range value collapses to 1.0 on that axis -- every such marker
    landing in the bottom-right corner instead of where it was meant to point.
    """
    annotation = Annotation()
    prose = text or ""

    for match in BLOCK_RE.finditer(prose):
        _apply_block(match.group(1), annotation, axis)
    prose = BLOCK_RE.sub("", prose)

    prose, markers, images = extract_markers(prose, axis)
    annotation.markers.extend(markers)
    annotation.images.extend(images)

    prose = _tidy(prose)
    if not annotation.speak:
        annotation.speak = spoken_form(prose)
    return prose, annotation


def extract_markers(text: str, axis: tuple[float, float] | None = None) -> tuple[str, list[Marker], list[str]]:
    """Pull every inline marker out of a chunk of text."""
    markers: list[Marker] = []
    images: list[str] = []

    def replace(match: re.Match) -> str:
        kind = match.group(1).upper()
        body = match.group(2).strip()
        if kind == "IMAGE":
            if body:
                images.append(body.strip("'\" "))
            return ""
        if kind == "CAPTION":
            marker = _parse_point(body, axis)
            if marker:
                markers.append(marker)
            return ""
        if kind == "SAY":
            # Not a drawn marker: an explicit narration beat. Forcing a
            # sentence-ending period guarantees SentenceSpeaker treats it as
            # its own spoken/displayed chunk, even if the model's own
            # punctuation would have run it into the next beat.
            content = body.strip("'\" ")
            if not content:
                return ""
            if content[-1] not in ".!?":
                content += "."
            return content
        if kind == "CURSOR":
            marker = _parse_cursor(body, axis)
            if marker:
                markers.append(marker)
            return ""
        if kind == "POINT":
            marker = _parse_point(body, axis)
        elif kind == "LINE":
            marker = _parse_line(body, axis)
        elif kind == "ARC":
            marker = _parse_arc(body, axis)
        elif kind == "CIRCLE":
            marker = _parse_circle(body, axis)
        elif kind == "POLY":
            marker = _parse_poly(body, axis)
        elif kind == "TEXT":
            marker = _parse_text(body, axis)
        else:
            marker = _parse_box(body, axis)
        if marker:
            markers.append(marker)
        return ""

    return MARKER_RE.sub(replace, text), markers, images


@dataclass
class StreamChunk:
    """What one delta contributed once markers and fences were taken out."""

    prose: str = ""
    markers: list[Marker] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    speak: str = ""
    ttl: float | None = None

    def __bool__(self) -> bool:
        return bool(self.prose or self.markers or self.images or self.speak)


class MarkerStream:
    """Incremental parser for a reply that arrives a few characters at a time.

    Feed it deltas. It gives back only prose that is safe to show and to speak:
    a marker split across two deltas is held until its closing bracket lands, and
    a fenced block is held until it closes. A ```clicky block is absorbed rather
    than spoken; any other fenced block is passed through for display.
    """

    def __init__(self, axis: tuple[float, float] | None = None):
        self._buffer = ""
        self._fence = None        # info string of the fence we are inside, or None
        self._fenced = ""
        self._axis = axis         # (width, height) of the screenshot this reply answers about

    def feed(self, chunk: str) -> StreamChunk:
        self._buffer += chunk or ""
        out = StreamChunk()
        while True:
            if self._fence is None:
                index = self._buffer.find("```")
                if index < 0:
                    break
                self._emit(self._buffer[:index], out)
                remainder = self._buffer[index + 3:]
                newline = remainder.find("\n")
                if newline < 0:
                    self._buffer = self._buffer[index:]   # info string still arriving
                    return self._finish(out, hold_fence_start=True)
                self._fence = remainder[:newline].strip().lower()
                self._buffer = remainder[newline + 1:]
                self._fenced = ""
                continue

            index = self._buffer.find("```")
            if index < 0:
                self._fenced += self._buffer
                self._buffer = ""
                break
            self._fenced += self._buffer[:index]
            self._buffer = self._buffer[index + 3:]
            self._close_fence(out)
        return self._finish(out)

    def flush(self) -> StreamChunk:
        out = StreamChunk()
        if self._fence is not None:
            self._fenced += self._buffer
            self._buffer = ""
            self._close_fence(out)
        remainder, self._buffer = self._buffer, ""
        self._emit(remainder, out)
        return out

    # ------------------------------------------------------------------ internals

    def _finish(self, out: "StreamChunk", hold_fence_start: bool = False) -> "StreamChunk":
        if self._fence is not None or hold_fence_start:
            return out
        # Hold back a tail that could still turn into a marker or a fence.
        partial = PARTIAL_RE.search(self._buffer)
        cut = partial.start() if partial else len(self._buffer)
        for backticks in ("``", "`"):
            if self._buffer.endswith(backticks):
                cut = min(cut, len(self._buffer) - len(backticks))
        ready, self._buffer = self._buffer[:cut], self._buffer[cut:]
        self._emit(ready, out)
        return out

    def _emit(self, text: str, out: "StreamChunk") -> None:
        if not text:
            return
        clean, markers, images = extract_markers(text, self._axis)
        out.prose += clean
        out.markers.extend(markers)
        out.images.extend(images)

    def _close_fence(self, out: "StreamChunk") -> None:
        info, body, self._fence, self._fenced = self._fence, self._fenced, None, ""
        if (info or "").startswith("clicky"):
            annotation = Annotation()
            _apply_block(body, annotation, self._axis)
            out.markers.extend(annotation.markers)
            out.images.extend(annotation.images)
            if annotation.speak:
                out.speak = annotation.speak
            out.ttl = annotation.ttl
            return
        # Any other fenced block is shown but never spoken.
        out.prose += f"\n```{info}\n{body}```\n"


# --------------------------------------------------------------------- helpers

def _numbers(body: str) -> tuple[list[float], str]:
    """Split "0.4, 0.2 : label" into its numbers and its label."""
    head, _, label = body.partition(":")
    values: list[float] = []
    for piece in re.split(r"[,\s]+", head.strip()):
        if not piece:
            continue
        try:
            values.append(float(piece))
        except ValueError:
            return values, body.strip()
    return values, label.strip().strip("'\"")


def _fraction(value: float, axis_hint: float = 0.0) -> float:
    """Treat anything above 1 as a pixel count that still needs normalising."""
    if value <= 1.0:
        return max(0.0, min(1.0, value))
    return max(0.0, min(1.0, value / axis_hint)) if axis_hint else 1.0


def _parse_point(body: str, axis: tuple[float, float] | None = None) -> Marker | None:
    values, label = _numbers(body)
    if len(values) < 2:
        return None
    ax, ay = axis or (0.0, 0.0)
    return Marker("point", _fraction(values[0], ax), _fraction(values[1], ay), label=label)


def _parse_line(body: str, axis: tuple[float, float] | None = None) -> Marker | None:
    values, label = _numbers(body)
    if len(values) < 4:
        return None
    ax, ay = axis or (0.0, 0.0)
    return Marker("line", _fraction(values[0], ax), _fraction(values[1], ay),
                  x2=_fraction(values[2], ax), y2=_fraction(values[3], ay), label=label)


def _parse_arc(body: str, axis: tuple[float, float] | None = None) -> Marker | None:
    values, label = _numbers(body)
    if len(values) < 5:
        return None
    ax, ay = axis or (0.0, 0.0)
    bulge = max(-1.0, min(1.0, values[4]))
    return Marker("arc", _fraction(values[0], ax), _fraction(values[1], ay),
                  x2=_fraction(values[2], ax), y2=_fraction(values[3], ay),
                  bulge=bulge, label=label)


def _parse_circle(body: str, axis: tuple[float, float] | None = None) -> Marker | None:
    values, label = _numbers(body)
    if len(values) < 3:
        return None
    ax, ay = axis or (0.0, 0.0)
    return Marker("circle", _fraction(values[0], ax), _fraction(values[1], ay),
                  w=_fraction(values[2], (ax + ay) / 2 if (ax or ay) else 0.0), label=label)


def _parse_poly(body: str, axis: tuple[float, float] | None = None) -> Marker | None:
    values, label = _numbers(body)
    if len(values) < 6 or len(values) % 2:
        return None
    ax, ay = axis or (0.0, 0.0)
    points = []
    for i in range(0, len(values), 2):
        points.append(_fraction(values[i], ax))
        points.append(_fraction(values[i + 1], ay))
    return Marker("poly", points[0], points[1], points=tuple(points), label=label)


def _parse_text(body: str, axis: tuple[float, float] | None = None) -> Marker | None:
    values, label = _numbers(body)
    if len(values) < 2 or not label:
        return None
    ax, ay = axis or (0.0, 0.0)
    return Marker("text", _fraction(values[0], ax), _fraction(values[1], ay), label=label)


def _parse_cursor(body: str, axis: tuple[float, float] | None = None) -> Marker | None:
    """Moves the buddy without drawing anything -- for a step whose point of
    interest isn't already covered by one of its own drawn shapes."""
    values, _label = _numbers(body)
    if len(values) < 2:
        return None
    ax, ay = axis or (0.0, 0.0)
    return Marker("cursor", _fraction(values[0], ax), _fraction(values[1], ay))


def _parse_box(body: str, axis: tuple[float, float] | None = None) -> Marker | None:
    values, label = _numbers(body)
    if len(values) < 4:
        return None
    ax, ay = axis or (0.0, 0.0)
    x, y = _fraction(values[0], ax), _fraction(values[1], ay)
    # BOX is meant for a single UI element, never anywhere near half the
    # screen -- cap it so a misread coordinate (e.g. a second corner point
    # mistaken for a width/height) can't produce a huge, misplaced-looking box.
    return Marker("box", x, y,
                  min(1.0 - x, 0.5, max(0.0, _fraction(values[2], ax))),
                  min(1.0 - y, 0.5, max(0.0, _fraction(values[3], ay))),
                  label=label)


def _apply_block(raw: str, annotation: Annotation, axis: tuple[float, float] | None = None) -> None:
    """Merge a trailing ```clicky JSON block into the annotation."""
    try:
        payload = json.loads(raw)
    except ValueError:
        return
    if not isinstance(payload, dict):
        return

    ax, ay = axis or (0.0, 0.0)
    annotation.speak = str(payload.get("speak") or annotation.speak)
    point = payload.get("point")
    if isinstance(point, dict) and "x" in point and "y" in point:
        annotation.markers.append(
            Marker("point", _to_fraction(point.get("x"), ax), _to_fraction(point.get("y"), ay),
                   label=str(point.get("label") or ""),
                   accent=str(point.get("accent") or point.get("accentHex") or "")))
    for box in payload.get("boxes") or []:
        if isinstance(box, dict) and {"x", "y", "w", "h"} <= set(box):
            x, y = _to_fraction(box.get("x"), ax), _to_fraction(box.get("y"), ay)
            annotation.markers.append(
                Marker("box", x, y,
                       min(1.0 - x, _to_fraction(box.get("w"), ax)),
                       min(1.0 - y, _to_fraction(box.get("h"), ay)),
                       label=str(box.get("label") or ""),
                       accent=str(box.get("accent") or box.get("accentHex") or "")))
    for image in payload.get("images") or []:
        if isinstance(image, str):
            annotation.images.append(image)
    try:
        annotation.ttl = max(1.0, min(600.0, float(payload.get("ttl", annotation.ttl))))
    except (TypeError, ValueError):
        pass


def _to_fraction(value: Any, axis_hint: float = 0.0) -> float:
    try:
        return _fraction(float(value), axis_hint)
    except (TypeError, ValueError):
        return 0.0


def _tidy(prose: str) -> str:
    """Close the gaps that removing inline markers leaves behind."""
    prose = re.sub(r"[ \t]{2,}", " ", prose)
    prose = re.sub(r"\s+([,.;:!?])", r"\1", prose)
    prose = re.sub(r"\n{3,}", "\n\n", prose)
    return prose.strip()


def spoken_form(prose: str) -> str:
    """Strip markdown scaffolding so the speech engine reads cleanly."""
    text = re.sub(r"```.*?```", " ", prose, flags=re.DOTALL)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"[*_#>|]", " ", text)
    text = re.sub(r"^\s*[-+]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"https?://\S+", "a link", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:600]

"""Draw the agent's graphs in the style of the bot's CWL ranking picture."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from io import BytesIO
import math
from pathlib import Path
import re
from typing import Any, Sequence

from PIL import Image, ImageDraw

from elbow_helper.features.cwl.artwork import Lettering


# Discord shows the picture about 400 px wide, a quarter of this width.
WIDTH = 1600
MARGIN = 60
SMOOTH = 2
TITLE, NOTE, TEXT, SMALL = 62, 36, 38, 34
LINE_HEIGHT = 1.25

TOP, BOTTOM = (50, 37, 32), (30, 22, 20)
ROW, PLATE, CHOSEN = (68, 50, 44), (18, 13, 12), (66, 82, 134)
GRID, AXIS, QUIET = (72, 56, 50), (128, 104, 94), (122, 101, 92)
GOLD, WHITE, SOFT = (255, 222, 60), (255, 255, 255), (222, 205, 194)
# This order keeps neighbouring series apart for colour-blind readers on the dark panel.
SERIES = ((210, 142, 5), (51, 140, 237), (226, 77, 139), (10, 172, 35), (152, 135, 239), (231, 102, 36))
HEAT = ((74, 54, 46), (150, 96, 22), (214, 146, 20), (255, 214, 92))

Color = tuple[int, int, int]


@dataclass(frozen=True, slots=True)
class Measure:
    name: str
    unit: str = ""
    better: str = ""


@dataclass(frozen=True, slots=True)
class Span:
    start: datetime
    end: datetime | None
    group: str = ""


@dataclass(frozen=True, slots=True)
class Chart:
    """Checked chart content: one row per label and one cell per measure."""

    kind: str
    title: str
    note: str
    labels: tuple[str, ...]
    measures: tuple[Measure, ...]
    cells: tuple[tuple[Any, ...], ...]
    times: tuple[datetime, ...] = ()
    highlight: frozenset[str] = frozenset()
    target: tuple[str, float] | None = None
    spans: tuple[tuple[Span, ...], ...] = ()
    lasting: bool = False
    now: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def texts(self) -> tuple[str, ...]:
        return (self.title, self.note, *self.labels, *(measure.name for measure in self.measures),
                *(measure.unit for measure in self.measures),
                *(cell for row in self.cells for cell in row if isinstance(cell, str)),
                *(span.group for row in self.spans for span in row), *((self.target[0],) if self.target else ()))


def moment(value: Any) -> datetime | None:
    """A month, date or time written in ISO form."""
    if not isinstance(value, str) or not re.match(r"\d{4}-\d{2}(-\d{2}([T ].*)?)?$", value):
        return None
    try:
        parsed = datetime.fromisoformat(value + "-01" if len(value) == 7 else value)
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def number(value: Any, unit: str = "") -> str:
    if value is None:
        return "-"
    if isinstance(value, str):
        return value
    digits = 0 if float(value).is_integer() or abs(value) >= 1000 else 1 if abs(value) >= 10 else 2
    if unit == "%" and 99.9 < value < 100:
        # A near-perfect rate must not read as a perfect one.
        value, digits = min(value, 99.99), 2
    text = f"{value:,.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text == "-0":
        text = "0"
    return text + (unit if unit in ("", "%") else f" {unit}")


def day(value: datetime, year: bool = False) -> str:
    return f"{value.day} {value:%b}" + (f" {value.year}" if year else "")


def ticks(low: float, high: float, whole: bool = False, count: int = 5) -> list[float]:
    """Round scale steps around the data. Counts of whole things get whole steps."""
    if high <= low:
        high = low + 1
    raw = (high - low) / count
    power = 10 ** math.floor(math.log10(raw))
    step = next(size * power for size in (1, 2, 2.5, 5, 10) if size * power >= raw * 0.999
                and not (whole and size * power % 1 and size < 10))
    if whole:
        step = max(1, step)
    first, last = math.floor(low / step + 1e-9), math.ceil(high / step - 1e-9)
    return [round(index * step, 10) for index in range(first, last + 1)]


class Panel:
    """A dark panel. Shapes are drawn oversized and smoothed, then the text goes on top."""

    def __init__(self, fonts: Path, emoji_images: dict[str, bytes]):
        self.letters = Lettering(Image.new("RGBA", (1, 1)), fonts, emoji_images)
        self.shapes: list[tuple[str, Any, dict[str, Any]]] = []
        self.words: list[tuple[tuple[int, int], str, int, Color, str]] = []

    def width(self, text: str, size: int) -> int:
        stroke = max(2, size // 11)
        return sum(int(advance) for advance in self.letters.advances(self.letters.runs(text), size, stroke))

    def lines(self, text: str, size: int, room: int, tall: float = math.inf) -> tuple[list[str], int]:
        """Fit text by drawing it a little smaller, then on two lines, then smaller still. Nothing is cut."""
        for smaller in range(size, round(size * 0.8), -2):
            if self.width(text, smaller) <= room:
                return [text], smaller
        while True:
            lines: list[str] = []
            for word in text.split():
                joined = f"{lines[-1]} {word}" if lines else word
                if lines and self.width(joined, size) <= room:
                    lines[-1] = joined
                else:
                    lines.append(word)
            fits = len(lines) <= 2 and len(lines) * size * 1.1 <= tall
            if size <= 18 or fits and all(self.width(line, size) <= room for line in lines):
                return lines, size
            size -= 2

    def text(self, x: float, y: float, text: str, size: int = TEXT, color: Color = WHITE, anchor: str = "l") -> None:
        self.words.append(((round(x), round(y)), text, size, color, anchor))

    def block(self, x: float, y: float, text: str, room: int, size: int = TEXT,
              color: Color = WHITE, anchor: str = "l", tall: float = math.inf) -> None:
        lines, size = self.lines(text, size, room, tall)
        for index, line in enumerate(lines):
            self.text(x, y + (index - (len(lines) - 1) / 2) * size * 1.1, line, size, color, anchor)

    def shape(self, name: str, points: Sequence[float], **style: Any) -> None:
        self.shapes.append((name, points, style))

    def box(self, left: float, top: float, right: float, bottom: float, color: Color, radius: float = 0,
            corners: tuple[bool, bool, bool, bool] | None = None) -> None:
        if right - left < 1 or bottom - top < 1:
            return
        radius = min(radius, (right - left) / 2, (bottom - top) / 2)
        self.shape("rounded_rectangle", (left, top, right, bottom), fill=color, radius=radius, corners=corners)

    def line(self, points: Sequence[tuple[float, float]], color: Color, width: float) -> None:
        self.shape("line", [value for point in points for value in point], fill=color, width=width, joint="curve")

    def dashes(self, start: tuple[float, float], end: tuple[float, float], color: Color) -> None:
        length = math.dist(start, end)
        for offset in range(0, int(length), 34):
            ends = [tuple(a + (b - a) * min(length, place) / length for a, b in zip(start, end))
                    for place in (offset, offset + 20)]
            self.line(ends, color, 5)

    def dot(self, x: float, y: float, radius: float, color: Color) -> None:
        for size, fill in ((radius + 5, BOTTOM), (radius, color)):
            self.shape("ellipse", (x - size, y - size, x + size, y + size), fill=fill)

    def finish(self, height: float) -> Image.Image:
        height = round(height)
        shade = Image.linear_gradient("L").resize((WIDTH * SMOOTH, height * SMOOTH))
        canvas = Image.composite(Image.new("RGB", shade.size, BOTTOM), Image.new("RGB", shade.size, TOP), shade)
        draw = ImageDraw.Draw(canvas)
        for name, points, style in self.shapes:
            style = {key: value * SMOOTH if key in ("radius", "width") else value for key, value in style.items()}
            if "width" in style:
                style["width"] = round(style["width"])
            getattr(draw, name)([value * SMOOTH for value in points], **style)
        image = canvas.resize((WIDTH, height), Image.Resampling.LANCZOS).convert("RGBA")
        self.letters.image = image
        for position, text, size, color, anchor in self.words:
            self.letters.draw(position, text, size, color, anchor=anchor)
        return image.convert("RGB")


def _heading(panel: Panel, chart: Chart) -> float:
    lines, size = panel.lines(chart.title, TITLE, WIDTH - 2 * MARGIN)
    y = 76.0
    for line in lines:
        panel.text(MARGIN, y, line, size, GOLD)
        y += size * LINE_HEIGHT
    if chart.note:
        notes, size = panel.lines(chart.note, NOTE, WIDTH - 2 * MARGIN)
        for line in notes:
            panel.text(MARGIN, y - 6, line, size, SOFT)
            y += size * LINE_HEIGHT
    return y


def _legend(panel: Panel, y: float, entries: Sequence[tuple[str, Color | None]]) -> float:
    """Named colours in one or more rows. No colour marks the dashed target line."""
    if not entries:
        return y
    x = MARGIN
    for name, color in entries:
        room = panel.width(name, SMALL) + 62
        if x > MARGIN and x + room > WIDTH - MARGIN:
            x, y = MARGIN, y + 54
        if color is None:
            panel.dashes((x, y), (x + 44, y), SOFT)
        else:
            panel.box(x + 6, y - 14, x + 34, y + 14, color, 8)
        panel.text(x + 52, y, name, SMALL, SOFT)
        x += room + 40
    return y + 54


def _series_legend(chart: Chart) -> list[tuple[str, Color | None]]:
    entries: list[tuple[str, Color | None]] = []
    if len(chart.measures) > 1:
        entries.extend((measure.name, SERIES[index]) for index, measure in enumerate(chart.measures))
    if chart.target:
        entries.append((f"{chart.target[0]} {number(chart.target[1], chart.measures[0].unit)}", None))
    return entries


def _values(chart: Chart) -> list[float]:
    return [cell for row in chart.cells for cell in row if cell is not None]


def _whole(chart: Chart) -> bool:
    return all(float(value).is_integer() for value in _values(chart))


def _tick_unit(chart: Chart) -> str:
    return "%" if all(measure.unit == "%" for measure in chart.measures) else ""


def _apart(panel: Panel, names: Sequence[tuple[float, str]]) -> bool:
    edges = [(place - panel.width(name, SMALL) / 2, place + panel.width(name, SMALL) / 2) for place, name in names]
    return all(after[0] - before[1] >= 12 for before, after in zip(edges, edges[1:]))


def _date_marks(panel: Panel, first: datetime, last: datetime, left: float,
                right: float) -> list[tuple[float, str]]:
    """Evenly spaced dates, as close together as their names allow."""
    def placed(marks: list[tuple[datetime, str]]) -> list[tuple[float, str]]:
        return [(left + (mark - first) / (last - first) * (right - left), name)
                for mark, name in marks if first <= mark <= last]

    days = (last - first).days
    start = first.replace(hour=0, minute=0, second=0, microsecond=0)
    if start < first:
        start += timedelta(days=1)
    for step in (1, 2, 3, 7, 14):
        marks = placed([(mark, day(mark)) for offset in range(0, days + 1, step)
                        for mark in (start + timedelta(days=offset),)]) if days / step <= 12 else []
        if len(marks) > 1 and _apart(panel, marks):
            return marks
    for step in (1, 2, 3, 6, 12, 24, 36, 60, 120):
        dates = [datetime(month // 12, month % 12 + 1, 1, tzinfo=timezone.utc)
                 for month in range(first.year * 12 + first.month - 1, last.year * 12 + last.month) if month % step == 0]
        dates = [date for date in dates if first <= date <= last]
        marks = placed([(date, str(date.year) if step >= 12 else f"{date:%b}" if first.year == last.year or index and date.month > step
                         else f"{date:%b %Y}") for index, date in enumerate(dates)])
        if marks and _apart(panel, marks):
            return marks
    return placed([(start, day(start, year=True))])


def _axis_names(panel: Panel, chart: Chart, places: Sequence[float], y: float, room: float) -> float:
    """Name the places along the bottom and return where the graph ends."""
    if not chart.times:
        for place, name in zip(places, chart.labels):
            panel.block(place, y, name, int(room), SMALL, SOFT, "m")
        return y + 48
    monthly = all(time.day == 1 and not time.hour for time in chart.times)
    names = [f"{time:%b}" if monthly else day(time) for time in chart.times]
    shown = list(range(len(names)))
    if not _apart(panel, [(places[index], names[index]) for index in shown]):
        if chart.kind == "line":
            for place, name in _date_marks(panel, chart.times[0], chart.times[-1], places[0], places[-1]):
                panel.text(place, y, name, SMALL, SOFT, "m")
            return y + 48
        step = next(step for step in range(2, len(names) + 1)
                    if _apart(panel, [(places[index], names[index]) for index in shown[::-step][::-1]]))
        shown = shown[::-step][::-1]
    years = [chart.times[index].year for index in shown]
    for position, index in enumerate(shown):
        panel.text(places[index], y, names[index], SMALL, SOFT, "m")
        if len(set(years)) > 1 and (position == 0 or years[position] != years[position - 1]):
            panel.text(places[index], y + 40, str(years[position]), 28, SOFT, "m")
    return y + (80 if len(set(years)) > 1 else 48)


def _scale(panel: Panel, chart: Chart, steps: Sequence[float], top: float, bottom: float) -> float:
    """Draw the horizontal grid and return where the plot starts."""
    names = [number(step, _tick_unit(chart)) for step in steps]
    left = MARGIN + max(panel.width(name, SMALL) for name in names) + 24
    for step, name in zip(steps, names):
        y = bottom - (step - steps[0]) / (steps[-1] - steps[0]) * (bottom - top)
        panel.line(((left, y), (WIDTH - MARGIN, y)), AXIS if step == 0 else GRID, 2)
        panel.text(left - 24, y, name, SMALL, SOFT, "r")
    return left


def _line(panel: Panel, chart: Chart, y: float) -> float:
    y = _legend(panel, y, _series_legend(chart))
    top, bottom = y + 24, y + 584
    values = _values(chart) + ([chart.target[1]] if chart.target else [])
    low, high = min(values), max(values)
    if low == high:
        low, high = min(0, low), max(0, high)
    if 0 <= low < (high - low) * 1.5:
        low = 0
    steps = ticks(low, high, _whole(chart))
    if _tick_unit(chart) and high <= 100:
        steps = [step for step in steps if step <= 100]
    left = _scale(panel, chart, steps, top, bottom) + 30

    def height(value: float) -> float:
        return bottom - (value - steps[0]) / (steps[-1] - steps[0]) * (bottom - top)

    ends = []
    for index, measure in enumerate(chart.measures):
        last = max(row for row, cells in enumerate(chart.cells) if cells[index] is not None)
        value = chart.cells[last][index]
        ends.append((index, last, number(value, measure.unit), height(value)))
    levels = sorted(end[3] for end in ends)
    apart = all(second - first >= 48 for first, second in zip(levels, levels[1:]))
    right = WIDTH - MARGIN - (max(panel.width(end[2], TEXT) for end in ends) + 34 if apart else 20)

    count = len(chart.labels)
    if chart.times and count > 1:
        first, span = chart.times[0], (chart.times[-1] - chart.times[0]).total_seconds() or 1
        places = [left + (right - left) * (time - first).total_seconds() / span for time in chart.times]
    else:
        places = [left + (right - left) * (index / (count - 1) if count > 1 else 0.5) for index in range(count)]
    if chart.target:
        panel.dashes((left - 30, height(chart.target[1])), (WIDTH - MARGIN, height(chart.target[1])), SOFT)
    chosen = {measure.name for measure in chart.measures} & chart.highlight
    colors = [QUIET if chosen and measure.name not in chosen else color
              for measure, color in zip(chart.measures, SERIES)]
    for index, color in enumerate(colors):
        runs: list[list[tuple[float, float]]] = [[]]
        for place, row in zip(places, chart.cells):
            if row[index] is None:
                runs.append([])
            else:
                runs[-1].append((place, height(row[index])))
        for run in runs:
            if len(run) > 1:
                panel.line(run, color, 8)
            if len(run) == 1 or count <= 14:
                for point in run:
                    panel.dot(*point, 11, color)
    for index, last, name, level in ends:
        panel.dot(places[last], level, 13, colors[index])
        if apart:
            panel.text(places[last] + 30, level, name)
    for place, label, row in zip(places, chart.labels, chart.cells):
        if label in chart.highlight and len(row) == 1 and row[0] is not None:
            panel.dot(place, height(row[0]), 17, GOLD)
            if label != chart.labels[ends[0][1]]:
                panel.text(place, height(row[0]) - 46, number(row[0], chart.measures[0].unit), SMALL, anchor="m")
    return _axis_names(panel, chart, places, bottom + 44, (right - left) / max(1, count - 1) - 16)


def _columns(panel: Panel, chart: Chart, y: float) -> float:
    stacked, many = chart.kind == "stacked_bar", len(chart.measures)
    y = _legend(panel, y, _series_legend(chart))
    top, bottom = y + 54, y + 594
    totals = [sum(cell or 0 for cell in row) for row in chart.cells] if stacked else _values(chart)
    steps = ticks(min(0, *totals), max(0, *totals, *((chart.target[1],) if chart.target else ())),
                  _whole(chart))
    if _tick_unit(chart) and max(totals) <= 100:
        steps = [step for step in steps if step <= 100]
    left = _scale(panel, chart, steps, top, bottom)

    def height(value: float) -> float:
        return bottom - (value - steps[0]) / (steps[-1] - steps[0]) * (bottom - top)

    slot = (WIDTH - MARGIN - left) / len(chart.labels)
    bars = 1 if stacked else many
    wide = min(84, slot * 0.72 / bars)
    places = [left + slot * (index + 0.5) for index in range(len(chart.labels))]
    names = [[number(cell) for cell in row] for row in chart.cells]
    fits = not stacked and max(panel.width(name, SMALL) for row in names for name in row) <= (slot if bars == 1 else wide)
    for place, label, row, written in zip(places, chart.labels, chart.cells, names):
        base = 0.0
        for index, value in enumerate(row):
            if value is None:
                continue
            color = QUIET if chart.highlight and label not in chart.highlight and many == 1 else SERIES[index]
            if stacked:
                edge = place - wide / 2
                above, below = height(base + value), height(base)
                panel.box(edge, above + (4 if index < many - 1 else 0), edge + wide, below, color, 6)
                base += value
                continue
            edge = place - wide * bars / 2 + wide * index
            above, below = sorted((height(value), height(0)))
            ends = (value >= 0, value >= 0, value < 0, value < 0)
            panel.box(edge + 2, above, edge + wide - 2, below, color, 10, ends)
            if fits:
                panel.text(edge + wide / 2, above - 28 if value >= 0 else below + 28, written[index], SMALL, anchor="m")
        if stacked and panel.width(number(base), SMALL) <= slot:
            panel.text(place, height(base) - 28, number(base), SMALL, anchor="m")
    if chart.target:
        level = height(chart.target[1])
        panel.dashes((left, level), (WIDTH - MARGIN, level), SOFT)
    return _axis_names(panel, chart, places, bottom + 44, slot - 12)


def _name_room(panel: Panel, labels: Sequence[str], most: int) -> int:
    return min(most, max(panel.width(label, TEXT) for label in labels))


def _bars(panel: Panel, chart: Chart, y: float) -> float:
    if chart.times:
        return _columns(panel, chart, y)
    stacked, many = chart.kind == "stacked_bar", len(chart.measures)
    y = _legend(panel, y, _series_legend(chart)) + 8
    bars = 1 if stacked else many
    thick = 40 if bars == 1 else 34
    row_height = bars * thick + (34 if bars == 1 else 44)
    totals = [sum(cell or 0 for cell in row) for row in chart.cells] if stacked else _values(chart)
    low, high = min(0, *totals), max(0, *totals, *((chart.target[1],) if chart.target else ()))
    units = [chart.measures[0].unit] * many if stacked else [measure.unit for measure in chart.measures]
    tips = max(panel.width(number(value, unit), TEXT) for value in totals for unit in set(units)) + 24
    left = MARGIN + _name_room(panel, chart.labels, 520) + 30 + (tips if low < 0 else 0)
    right = WIDTH - MARGIN - tips
    span = (high - low) or 1

    def place(value: float) -> float:
        return left + (value - low) / span * (right - left)

    top = y
    for label, row in zip(chart.labels, chart.cells):
        middle = y + row_height / 2
        panel.block(MARGIN, middle, label, 520, tall=row_height)
        edge, base = middle - bars * thick / 2, 0.0
        for index, value in enumerate(row):
            if value is None:
                continue
            color = QUIET if chart.highlight and label not in chart.highlight and many == 1 else SERIES[index]
            if stacked:
                start, end = place(base), place(base + value)
                panel.box(start, edge, end - (4 if index < many - 1 else 0), edge + thick, color, 6)
                if panel.width(number(value), 28) + 20 <= end - start:
                    panel.text((start + end) / 2, middle, number(value), 28, anchor="m")
                base += value
                continue
            start, end = sorted((place(0), place(value)))
            panel.box(start, edge + 2, end, edge + thick - 2, color, 10,
                      (value < 0, value >= 0, value >= 0, value < 0))
            panel.text(end + 18 if value >= 0 else start - 18, edge + thick / 2, number(value, units[index]),
                       TEXT if bars == 1 else 32, anchor="l" if value >= 0 else "r")
            edge += thick
        if stacked:
            panel.text(place(base) + 18, middle, number(base, units[0]))
        y += row_height
    panel.line(((place(0), top), (place(0), y)), AXIS, 3)
    if chart.target:
        panel.dashes((place(chart.target[1]), top), (place(chart.target[1]), y), SOFT)
    return y + 46


def _donut(panel: Panel, chart: Chart, y: float) -> float:
    measure = chart.measures[0]
    parts = sorted(zip(chart.labels, (row[0] for row in chart.cells)), key=lambda part: -part[1])
    if len(parts) > len(SERIES):
        parts = [*parts[:len(SERIES) - 1], ("Other", sum(value for _, value in parts[len(SERIES) - 1:]))]
    total = sum(value for _, value in parts)
    radius, x, middle = 270, MARGIN + 300, y + 300
    ring = (x - radius, middle - radius, x + radius, middle + radius)
    angle = -90.0
    for (_, value), color in zip(parts, SERIES):
        turn = value / total * 360
        gap = 1.2 if len(parts) > 1 and turn > 3 else 0
        panel.shape("pieslice", ring, start=angle + gap / 2, end=angle + turn - gap / 2, fill=color)
        angle += turn
    share = 0.5
    background = tuple(round(a + (b - a) * share) for a, b in zip(TOP, BOTTOM))
    inner = radius * 0.6
    panel.shape("ellipse", (x - inner, middle - inner, x + inner, middle + inner), fill=background)
    if measure.unit != "%":
        panel.block(x, middle - 22, number(total), int(inner * 1.6), 76, anchor="m")
        panel.block(x, middle + 48, measure.name, int(inner * 1.5), SMALL, SOFT, "m")
    else:
        panel.block(x, middle, measure.name, int(inner * 1.5), TEXT, SOFT, "m")
    left, row = x + radius + 90, 84
    start = middle - row * (len(parts) - 1) / 2
    amounts = [number(value) for _, value in parts]
    room = max(panel.width(amount, TEXT) for amount in amounts)
    percents = WIDTH - MARGIN
    shares = [number(round(value / total * 100, 1), "%") for _, value in parts]
    wide = max(panel.width(text, TEXT) for text in shares)
    for index, ((label, _), color) in enumerate(zip(parts, SERIES)):
        level = start + row * index
        panel.box(left, level - 16, left + 32, level + 16, color, 9)
        names = percents - wide - 40 - (0 if measure.unit == "%" else room + 40)
        panel.block(left + 56, level, label, int(names - left - 56))
        if measure.unit != "%":
            panel.text(percents - wide - 40, level, amounts[index], TEXT, SOFT, "r")
        panel.text(percents, level, shares[index], anchor="r")
    return middle + 350


def _heat(share: float) -> Color:
    place = max(0.0, min(1.0, share)) * (len(HEAT) - 1)
    index = min(int(place), len(HEAT) - 2)
    return tuple(round(a + (b - a) * (place - index)) for a, b in zip(HEAT[index], HEAT[index + 1]))


def _heatmap(panel: Panel, chart: Chart, y: float) -> float:
    values = _values(chart)
    low, high = min(0, *values), max(values)
    span = (high - low) or 1
    unit = chart.measures[0].unit
    left = MARGIN + _name_room(panel, chart.labels, 460) + 26
    wide = (WIDTH - MARGIN - left) / len(chart.measures)
    tall = max(58.0, min(84.0, wide))
    columns = [moment(measure.name) for measure in chart.measures]
    dated = all(columns)
    names = [(day(time) if time.day != 1 or len(measure.name) > 7 else f"{time:%b}") if dated else measure.name
             for time, measure in zip(columns, chart.measures)]
    free = -math.inf
    for index, name in enumerate(names):
        middle = left + wide * (index + 0.5)
        if not dated:
            panel.block(middle, y + 20, name, int(wide - 8), SMALL, SOFT, "m")
        elif middle - panel.width(name, SMALL) / 2 >= free:
            panel.text(middle, y + 20, name, SMALL, SOFT, "m")
            free = middle + panel.width(name, SMALL) / 2 + 22
    y += 62
    written = all(panel.width(number(value), 30) + 14 <= wide for value in values)
    for label, row in zip(chart.labels, chart.cells):
        panel.block(MARGIN, y + tall / 2, label, 460, tall=tall - 4)
        for index, value in enumerate(row):
            box = (left + wide * index + 3, y + 3, left + wide * (index + 1) - 3, y + tall - 3)
            if value is None:
                panel.shape("rounded_rectangle", box, outline=GRID, width=3, radius=8)
                continue
            panel.box(*box, _heat((value - low) / span), 8)
            if written:
                panel.text(left + wide * (index + 0.5), y + tall / 2, number(value), 30, anchor="m")
        y += tall
    y += 50
    x = left
    panel.text(x, y, number(low, unit), SMALL, SOFT)
    x += panel.width(number(low, unit), SMALL) + 20
    for step in range(60):
        panel.shape("rectangle", (x + step * 5, y - 14, x + step * 5 + 5, y + 14), fill=_heat(step / 59))
    panel.text(x + 320, y, number(high, unit), SMALL, SOFT)
    if len(values) < len(chart.labels) * len(chart.measures):
        x += 340 + panel.width(number(high, unit), SMALL) + 50
        panel.shape("rounded_rectangle", (x, y - 16, x + 32, y + 16), outline=AXIS, width=3, radius=8)
        panel.text(x + 50, y, "No data", SMALL, SOFT)
    return y + 60


def _plates(panel: Panel, chart: Chart, most: int) -> list[int]:
    """The width of each measure's number plate."""
    widths = []
    for index, measure in enumerate(chart.measures):
        words = panel.lines(measure.name, SMALL, 260)[0]
        widths.append(max(170, *(panel.width(word, SMALL) + 10 for word in words),
                          *(panel.width(number(row[index], measure.unit), TEXT) + 56 for row in chart.cells)))
    spare = most - sum(widths) - 24 * (len(widths) - 1)
    return widths if spare >= 0 else [round(width * most / (most - spare)) for width in widths]


def _leaderboard(panel: Panel, chart: Chart, y: float) -> float:
    widths = _plates(panel, chart, 880)
    edges, right = [], WIDTH - MARGIN - 24
    for width in reversed(widths):
        edges.insert(0, (right - width, right))
        right -= width + 24
    for (left, end), measure in zip(edges, chart.measures):
        panel.block((left + end) / 2, y + 26, measure.name, end - left, SMALL, (255, 198, 64), "m")
    y += 76
    rank = 0
    for index, (label, row) in enumerate(zip(chart.labels, chart.cells)):
        if index == 0 or row[0] != chart.cells[index - 1][0]:
            rank = index + 1
        panel.box(MARGIN, y, WIDTH - MARGIN, y + 82, CHOSEN if label in chart.highlight else ROW, 16)
        middle = y + 41
        panel.text(MARGIN + 28, middle, f"{rank}.", 40, GOLD if rank <= 3 else SOFT)
        panel.block(MARGIN + 130, middle, label, int(edges[0][0] - MARGIN - 160), 40, tall=78)
        for (left, end), measure, value in zip(edges, chart.measures, row):
            panel.box(left, y + 12, end, y + 70, PLATE, 14)
            panel.block((left + end) / 2, middle, number(value, measure.unit), int(end - left - 20), anchor="m")
        y += 92
    return y + 36


def _comparison(panel: Panel, chart: Chart, y: float) -> float:
    count = len(chart.labels)
    names = _name_room(panel, [measure.name for measure in chart.measures],
                       {2: 600, 3: 480}.get(count, 380)) + 56
    wide = (WIDTH - 2 * MARGIN - names) / count
    centers = [MARGIN + names + wide * (index + 0.5) for index in range(count)]
    for center, label in zip(centers, chart.labels):
        panel.block(center, y + 34, label, int(wide - 24), 44, GOLD if label in chart.highlight else WHITE, "m")
    y += 92
    for index, measure in enumerate(chart.measures):
        panel.box(MARGIN, y, WIDTH - MARGIN, y + 86, ROW, 16)
        panel.block(MARGIN + 28, y + 43, measure.name, names - 44, color=SOFT, tall=78)
        cells = [row[index] for row in chart.cells]
        numbers = [cell for cell in cells if cell is not None and not isinstance(cell, str)]
        best = None
        if measure.better and len(set(numbers)) > 1:
            best = max(numbers) if measure.better == "higher" else min(numbers)
        for center, cell in zip(centers, cells):
            half = min(170.0, wide / 2 - 14)
            panel.box(center - half, y + 13, center + half, y + 73, PLATE, 14)
            won = best is not None and cell == best
            panel.block(center, y + 43, number(cell, measure.unit), int(half * 2 - 20), 40,
                        (120, 235, 80) if won else WHITE, "m")
        y += 96
    return y + 36


def _timeline(panel: Panel, chart: Chart, y: float) -> float:
    groups = list(dict.fromkeys(span.group for row in chart.spans for span in row if span.group))
    colors = dict(zip(groups, SERIES))
    y = _legend(panel, y, list(colors.items())) + 10
    spans = [span for row in chart.spans for span in row]
    first = min(span.start for span in spans)
    last = max((span.end or chart.now) if chart.lasting else span.start for span in spans)
    if last <= first:
        last = first + timedelta(days=1)
    left = MARGIN + _name_room(panel, chart.labels, 460) + 40
    right = WIDTH - MARGIN - (16 if chart.lasting else 30)

    def place(time: datetime) -> float:
        return left + (time - first) / (last - first) * (right - left)

    bottom = y + 88 * len(chart.labels)
    for x, name in _date_marks(panel, first, last, left, right):
        half = panel.width(name, SMALL) / 2
        panel.line(((x, y), (x, bottom)), GRID, 2)
        panel.text(min(x, WIDTH - 24 - half), bottom + 40, name, SMALL, SOFT, "m")
    years = first.year != last.year
    for label, row in zip(chart.labels, chart.spans):
        middle = y + 44
        panel.block(MARGIN, middle, label, 460)
        for index, span in enumerate(row):
            color = colors.get(span.group, SERIES[0])
            x = place(span.start)
            if not chart.lasting:
                panel.dot(x, middle, 17, color)
                continue
            end = place(span.end or chart.now)
            panel.box(x, middle - 28, max(end, x + 10), middle + 28, color, 12,
                      (True, span.end is not None, span.end is not None, True))
            until = day(span.end, years) if span.end else "now"
            text = f"{day(span.start, years)} - {until}"
            if panel.width(text, 30) + 30 <= end - x:
                panel.text((x + end) / 2, middle, text, 30, anchor="m")
        y += 88
    return bottom + 90


DRAWINGS = {
    "line": _line, "bar": _bars, "stacked_bar": _bars, "donut": _donut, "heatmap": _heatmap,
    "leaderboard": _leaderboard, "comparison": _comparison, "timeline": _timeline,
}


def draw_chart(art: Path, chart: Chart, emoji_images: dict[str, bytes]) -> bytes:
    panel = Panel(art, emoji_images)
    y = _heading(panel, chart)
    height = DRAWINGS[chart.kind](panel, chart, y + 18)
    output = BytesIO()
    panel.finish(height).save(output, format="PNG", optimize=True)
    return output.getvalue()

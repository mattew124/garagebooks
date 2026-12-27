"""The words printed beside each field of a PDF form, so a person can tell its fields apart whatever the form calls
them. The words and where they are come from poppler's pdftotext; the fields' places from the form itself."""

import io
import subprocess  # nosec B404
import tempfile
from html.parser import HTMLParser

import pikepdf

from . import pdfform

TIMEOUT = 20
LEFT_REACH, ABOVE_REACH, RIGHT_REACH = 250, 30, 60     # points between a field and the words that name it


class _Words(HTMLParser):
    """pdftotext -bbox's XHTML -> pages, each a list of (x0, y0, x1, y1, word) with y measured from the top."""

    def __init__(self):
        super().__init__()
        self.pages, self.box = [], None

    def handle_starttag(self, tag, attrs):
        if tag == "page":
            self.pages.append([])
        elif tag == "word":
            a = dict(attrs)
            self.box = [float(a[k]) for k in ("xmin", "ymin", "xmax", "ymax")] + [""]

    def handle_data(self, data):
        if self.box:
            self.box[4] += data

    def handle_endtag(self, tag):
        if tag == "word" and self.box:
            self.pages[-1].append(tuple(self.box))
            self.box = None


def _words(data):
    with tempfile.NamedTemporaryFile(suffix=".pdf") as handle:
        handle.write(data)
        handle.flush()
        try:
            out = subprocess.run(["pdftotext", "-bbox", handle.name, "-"], capture_output=True,  # nosec B603 B607
                                 timeout=TIMEOUT, check=True).stdout
        except (OSError, subprocess.SubprocessError):
            return []
    parser = _Words()
    parser.feed(out.decode("utf-8", "replace"))
    return parser.pages


def _phrases(words):
    """Words that follow each other on a line, joined."""
    out = []
    for x0, y0, x1, y1, word in sorted(words, key=lambda w: (round((w[1] + w[3]) / 6), w[0])):
        last = out[-1] if out else None
        if last and abs((last[1] + last[3]) - (y0 + y1)) < 6 and 0 <= x0 - last[2] < 1.2 * (y1 - y0):
            out[-1] = (last[0], min(last[1], y0), x1, max(last[3], y1), f"{last[4]} {word}")
        else:
            out.append((x0, y0, x1, y1, word))
    return out


def _widgets(data):
    """-> {(page number, x0, y0, x1, y1) in top-down points: (field name, the widget's own "on" state or None)}."""
    found = []
    with pikepdf.open(io.BytesIO(data)) as pdf:
        pages = {}
        for number, page in enumerate(pdf.pages):
            box = [float(v) for v in page.obj.get("/MediaBox", [0, 0, 595, 842])]
            for annot in page.obj.get("/Annots", []):
                pages[annot.objgen] = (number, box)
        for name, kind, _value, _obj, widgets in pdfform._terminals(pdf):
            for widget in widgets:
                if widget.objgen not in pages or "/Rect" not in widget:
                    continue
                number, box = pages[widget.objgen]
                x0, y0, x1, y1 = (float(v) for v in widget.Rect)
                rect = (min(x0, x1) - box[0], box[3] - max(y0, y1), max(x0, x1) - box[0], box[3] - min(y0, y1))
                states = pdfform.on_states(widget) if kind == pdfform.BUTTON else ()
                found.append((name, kind, number, rect, states[0] if states else None))
    return found


def _near(phrases, rect, right_first=False):
    """The phrase that most likely names the field at `rect`: on its line to the left, or just above it; for a tick
    box or option button (`right_first`), the words just after it."""
    x0, y0, x1, y1 = rect
    best = []
    for px0, py0, px1, py1, text in phrases:
        same_line = min(y1, py1) - max(y0, py0) > 0
        if right_first and same_line and -2 <= px0 - x1 <= RIGHT_REACH:
            best.append((0, px0 - x1, text))
        elif same_line and -2 <= x0 - px1 <= LEFT_REACH:
            best.append((1, x0 - px1, text))
        elif min(x1, px1) - max(x0, px0) > 0 and -2 <= y0 - py1 <= ABOVE_REACH:
            best.append((1, (y0 - py1) * 3 + 10, text))
    return min(best)[2].strip(" :") if best else ""


def labels(data):
    """-> ({field name: label}, {(field name, state): label}). A field or state with no words near it is left out."""
    pages, widgets = _words(data), _widgets(data)
    phrases = []
    for number, words in enumerate(pages):
        inside = [w for w in words if not any(
            n == number and r[0] <= (w[0] + w[2]) / 2 <= r[2] and r[1] <= (w[1] + w[3]) / 2 <= r[3]
            for _f, _k, n, r, _s in widgets)]          # a filled-in value is not a label
        phrases.append(_phrases(inside))
    fields, states, captions = {}, {}, set()
    for name, kind, number, rect, state in widgets:
        if kind == pdfform.BUTTON and state is not None and number < len(phrases):
            said = _near(phrases[number], rect, right_first=True)
            if said:
                states[name, state] = said
                captions.add((number, said))
    groups = {}
    for name, kind, number, rect, state in widgets:
        groups.setdefault((name, kind), []).append((number, rect, state))
    for (name, kind), places in groups.items():
        number, rect, state = min(places, key=lambda p: (p[0], p[1][1], p[1][0]))
        if number >= len(phrases):
            continue
        if kind == pdfform.BUTTON and len(places) == 1:
            said = states.get((name, state), "")
        elif kind == pdfform.BUTTON:           # an option group: the question, not one of the answers
            said = _near([p for p in phrases[number] if (number, p[4].strip(" :")) not in captions], rect)
        else:
            said = _near(phrases[number], rect)
        if said:
            fields.setdefault(name, said[:200])
    return fields, states

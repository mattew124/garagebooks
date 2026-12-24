"""Guess an expense from an invoice PDF already in OneDrive.

Only ever a *proposal*: the import page shows it for the owner to correct and
confirm. The file's name and folder are the most reliable source (the owner
chose them), the PDF text second, and an amount is never guessed when there is
no clear "Total" line: a wrong cost silently skews the whole TCO.
"""

import logging
import os
import re
import shutil
import subprocess  # nosec B404 - runs poppler and tesseract, list arguments only
import tempfile
import time
import calendar
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from PIL import Image

from . import docinfo
from .docinfo import Timer
import contextlib

log = logging.getLogger("garagebooks.invoices")

TEXT_TIMEOUT = 30
OCR_TIMEOUT = 120
OCR_MAX_PAGES = 3
# Fewer characters than this per document means a scan with no text layer.
MIN_TEXT_CHARS = 40
# At LOG_LEVEL=debug the document each read was made from is kept here, in memory (tmpfs: gone when the container
# restarts), newest DEBUG_KEEP_MAX only, so a read that found nothing can be reproduced.
DEBUG_KEEP_DIR = Path("/dev/shm/garagebooks-debug")  # nosec B108 - the container's one writable in-memory place
DEBUG_KEEP_MAX = 20

# A label must be confirmed by the owner this many times before it is trusted.
LEARN_AFTER = 2
# How the text of a PDF is read (extract_text: pdftotext, OCR, the photo reading). The import remembers each reading
# with this number; raise it when a change would read a file better, and every file is read again once.
READ_VERSION = 1
LEARNABLE = ("amount", "date", "odometer_km")
_LABEL_OK = re.compile(r"[a-z][a-z &/'()-]{1,38}[a-z)]")
_DATE_FORMATS = ("%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d", "%d %b %Y", "%d %B %Y")

FILENAME_DATE = re.compile(r"^\s*(?:(\d{4})-(\d{2})-(\d{2})|(\d{4})(\d{2})(\d{2})|(\d{2})(\d{2})(\d{2}))(?!\d)")
# Only dates the document labels as its own (never "expiry date", "due date", "next ... date").
_DATE_VALUE = r"(?:(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})|(\d{1,2})\s+([A-Za-z]{3,9})\s+(\d{4}))"
# A labelled date may also have a two-digit year, as a till prints it ("Date: 05/12/26").
_LABELLED_DATE = r"(?:(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4}|\d{2})(?!\d)|(\d{1,2})\s+([A-Za-z]{3,9})\s+(\d{4}))"
TEXT_DATE = re.compile(
    r"(?:(?:tax\s+)?invoice\s+date|date\s+of\s+issue|issue\s+date|date\s+issued|statement\s+date|payment\s+date"
    r"|date\s+paid|receipt\s+date|period\s+of\s+insurance\s*:?\s*from|policy\s+start(?:\s+date)?|^\s*date)"
    r"\s*:?\s*" + _LABELLED_DATE, re.I | re.M)
FILENAME_TRAILING_DATE = re.compile(r"(?:^|[\s_\-])(\d{2})(\d{2})(\d{2})(?=\.pdf$)", re.I)
TOTAL_LINE = re.compile(r"^\W*(?:grand\s+|sale\s+)?total(?:\s+(?:amount|due|paid|inc\.?\s*gst|incl\.?\s*gst|\(inc[^)]*\)))?\b[^\d\n$]*\$?\s*([\d,]+\.\d{2})\s*$", re.I)
# "Annual premium  $1,250.00" or "Amount paid:  $55.00": a label and its figure in
# adjacent layout columns (insurers' certificates don't say "Total").
PAID_LABEL = re.compile(r"(?:annual premium|amount paid|pay annually)\s*:?", re.I)
MONEY = re.compile(r"\$\s*([\d,]+\.\d{2})")
ODOMETER = re.compile(r"odometer\s*:?\s*([\d,]+)(?:\s*km)?", re.I)
_NAME_JOINERS = {"&", "and", "of", "the", "t/as"}
# "Legal Pty Ltd ABN 11 ... trading as Brand Name": the brand is what the owner knows the business by.
TRADING_AS = re.compile(r"\b(?:trading\s+as|t/as?)\s+(.+)", re.I)
_REGISTRATION_WORDS = {"abn", "acn", "afsl", "afs", "arbn", "arsn"}
COMPANY = re.compile(r"([A-Z][\w&'.\- ]{2,60}?\s(?:Pty\.?\s+Ltd\.?|Pty\.?\s+Limited|Limited|Ltd\.?))\b")


def extract_text(pdf):
    """Text of a PDF via poppler's pdftotext, falling back to OCR (pdftoppm +
    tesseract) for scans. '' when nothing can be read or the tools are missing:
    the caller then just has less to propose, never an error (the log says why)."""
    timer = Timer()
    method, ocr_pages = "text", 0
    with _scratch() as tmp:
        path = Path(tmp) / "in.pdf"
        path.write_bytes(pdf)
        text = _run(["pdftotext", "-layout", str(path), "-"], TEXT_TIMEOUT)
        if len(text.strip()) < MIN_TEXT_CHARS:
            if shutil.which("pdftoppm") and shutil.which("tesseract"):
                text, ocr_pages = _ocr_pages(path)
                method = "ocr" if text.strip() else "none"
            else:
                method = "none"
                log.warning("extract: no text layer and OCR isn't installed (pdftoppm, tesseract)")
    log.debug("extract method=%s chars=%d ocr_pages=%d bytes=%d ms=%d%s", method, len(text.strip()), ocr_pages,
              len(pdf), timer.ms, _kept(keep_for_debug(pdf, ".pdf")))
    return text


def _kept(path):
    return f" kept={path}" if path else ""


def keep_for_debug(data, suffix):
    """At debug, keep `data` in DEBUG_KEEP_DIR as <hash><suffix> (so one document is kept once) and return its path;
    None otherwise. A failure here never breaks the read."""
    if not log.isEnabledFor(logging.DEBUG):
        return None
    try:
        DEBUG_KEEP_DIR.mkdir(mode=0o700, exist_ok=True)
        kept = DEBUG_KEEP_DIR / f"{docinfo.sha12(data)}{suffix}"
        if not kept.exists():
            kept.write_bytes(data)
        now = time.time_ns()
        os.utime(kept, ns=(now, now))    # newest last, whatever the clock's granularity
        for old in sorted(DEBUG_KEEP_DIR.iterdir(), key=lambda p: p.stat().st_mtime_ns)[:-DEBUG_KEEP_MAX]:
            old.unlink()
        return kept
    except OSError as exc:
        log.debug("couldn't keep a document for debugging: %s", exc)
        return None


def _ocr_pages(path):
    """-> (the text of a scan's first pages, how many pages were read). A page that gave nothing usable may be
    on its side (a phone's photo): it is turned upright if tesseract's detector says so, and read again."""
    stem = str(path.parent / "page")
    # Raw greyscale (PGM): PNG compression of a phone's tall scan took 12 s a page, this under one.
    _run(["pdftoppm", "-r", "200", "-l", str(OCR_MAX_PAGES), "-gray", str(path), stem], OCR_TIMEOUT)
    pages = sorted(path.parent.glob("page*.pgm"))
    texts = [_run(["tesseract", str(page), "-", "--psm", "6"], OCR_TIMEOUT) for page in pages]
    if not _usable("\n".join(texts)):
        texts = [_upright_read(page, text) for page, text in zip(pages, texts, strict=True)]
    return "\n".join(texts), len(pages)


def _usable(text):
    """Enough text, with an amount in it (or what a card slip gives): a scan like that isn't looked at again."""
    return len(text.strip()) >= MIN_TEXT_CHARS and (_amount(text) is not None or _paid_by_card(text) is not None)


# The page turns tesseract's detector asks for (clockwise degrees), as the Pillow transpose that makes them.
_TURNS = {"90": Image.Transpose.ROTATE_270, "180": Image.Transpose.ROTATE_180, "270": Image.Transpose.ROTATE_90}
_ROTATE = re.compile(r"Rotate:\s*(\d+)")


_SURE = re.compile(r"Orientation confidence:\s*([\d.]+)")
MIN_TURN_CONFIDENCE = 2.0


def page_turn(picture):
    """The Pillow transpose that stands a photographed page upright, or None when it is already, or tesseract's
    detector isn't sure (or isn't installed): this one changes the saved file, not just a second reading."""
    with _scratch() as tmp:
        path = Path(tmp) / "page.pgm"
        small = picture.convert("L")
        small.thumbnail((2000, 2000))
        small.save(path)
        out = _run(["tesseract", str(path), "-", "--psm", "0"], OCR_TIMEOUT)
    found, sure = _ROTATE.search(out), _SURE.search(out)
    if not found or not sure or float(sure.group(1)) < MIN_TURN_CONFIDENCE:
        return None
    return _TURNS.get(found.group(1))


def preview(pdf):
    """A JPEG of a PDF's first page, to show on the form. None when it can't be drawn."""
    with _scratch() as tmp:
        path = Path(tmp) / "in.pdf"
        path.write_bytes(pdf)
        stem = Path(tmp) / "page"
        _run(["pdftoppm", "-jpeg", "-singlefile", "-scale-to", "1000", str(path), str(stem)], OCR_TIMEOUT)
        page = stem.with_suffix(".jpg")
        return page.read_bytes() if page.exists() else None


def _scratch():
    # The container's root is read-only; /dev/shm is its one writable (in-memory) place.
    scratch = "/dev/shm" if os.access("/dev/shm", os.W_OK) else None  # nosec B108 - private TemporaryDirectory in the only writable place
    return tempfile.TemporaryDirectory(prefix="tmexp-", dir=scratch)


def _upright_read(page, text):
    """`text` (the reading of a page), or the reading of the page turned upright when the detector says it is
    on its side. The detector costs about a second, and runs only for a page that read badly."""
    found = _ROTATE.search(_run(["tesseract", str(page), "-", "--psm", "0"], OCR_TIMEOUT))
    turn = _TURNS.get(found.group(1)) if found else None
    if turn is None:
        return text
    upright = page.with_name(page.stem + "-upright.pgm")
    with Image.open(page) as picture:
        picture.transpose(turn).save(upright)
    return _run(["tesseract", str(upright), "-", "--psm", "6"], OCR_TIMEOUT)


def _ocr(pdf, dpi, psm):
    """One more OCR reading of a scan's first page, at another resolution and page layout. '' when it can't."""
    if not (shutil.which("pdftoppm") and shutil.which("tesseract")):
        return ""
    with _scratch() as tmp:
        path = Path(tmp) / "in.pdf"
        path.write_bytes(pdf)
        stem = Path(tmp) / "page"
        _run(["pdftoppm", "-r", str(dpi), "-gray", "-singlefile", str(path), str(stem)], OCR_TIMEOUT)
        page = stem.with_suffix(".pgm")
        return _run(["tesseract", str(page), "-", "--psm", str(psm)], OCR_TIMEOUT) if page.exists() else ""


def _run(cmd, timeout):
    try:
        done = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)  # nosec B603 - fixed tool names, our own temp path, no shell
    except FileNotFoundError:
        log.warning("extract: %s isn't installed", cmd[0])
        return ""
    except subprocess.TimeoutExpired:
        log.warning("extract: %s timed out after %ds", cmd[0], timeout)
        return ""
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("extract: %s failed: %s", cmd[0], exc)
        return ""
    if done.returncode != 0:
        log.warning("extract: %s exited %d: %s", cmd[0], done.returncode,
                    done.stderr.decode("utf-8", "replace").strip()[:200])
        return ""
    return done.stdout.decode("utf-8", "replace")


def _valid(year, month, day):
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _date_from_filename(name):
    m = FILENAME_DATE.match(name)
    if m:
        g = m.groups()
        if g[0]:
            return _valid(int(g[0]), int(g[1]), int(g[2]))
        if g[3]:
            return _valid(int(g[3]), int(g[4]), int(g[5]))
        return _valid(2000 + int(g[6]), int(g[7]), int(g[8]))
    m = FILENAME_TRAILING_DATE.search(name)       # 'Registration_Renewal_Notice_251010.pdf'
    return _valid(2000 + int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


# The day the work was done, when a garage's invoice says so apart from the invoice date.
SERVICE_DATE = re.compile(
    r"(?:date\s+of\s+(?:service|work)|service\s+date|date\s+serviced|date\s+completed|(?:work|job)\s+completed(?:\s+(?:on|date))?"
    r"|completed\s+(?:on|date))\s*:?\s*" + _LABELLED_DATE, re.I)


def _service_date(text):
    m = SERVICE_DATE.search(text)
    if not m:
        return None
    if m.group(1):
        return _valid(_full_year(m.group(3)), int(m.group(2)), int(m.group(1)))
    return _parse_date(f"{m.group(4)} {m.group(5)} {m.group(6)}")


def _date_from_text(text):
    for m in TEXT_DATE.finditer(text):
        if m.group(1):
            found = _valid(_full_year(m.group(3)), int(m.group(2)), int(m.group(1)))
        else:
            found = _parse_date(f"{m.group(4)} {m.group(5)} {m.group(6)}")
        if found:
            return found
    return None


def _full_year(year):
    """'26' is 2026: a two-digit year on an invoice is this century's."""
    return int(year) + (2000 if len(year) == 2 else 0)


def _category_in(haystack, categories):
    low = haystack.lower()
    hits = [c for c in categories if c.lower() in low]
    return max(hits, key=len) if hits else None


def _category_in_heading(text, categories):
    """The one category named in the document's heading (its first few lines), if exactly one:
    a registration notice with a long insurer section is still a registration notice."""
    lines = [line for line in text.splitlines() if line.strip()][:5]
    # Title-like pieces only: a column of up to five words that isn't a sentence ("VEHICLE REGISTRATION").
    pieces = [c.strip() for line in lines for c in re.split(r"\s{2,}", line.strip())]
    heading = "\n".join(c for c in pieces if len(c.split()) <= 5 and not c.endswith((".", ":")))
    found = {name for name in categories if re.search(r"\b" + re.escape(name.lower()) + r"\b", heading.lower())}
    # 'Air filter' sits inside 'Cabin air filter': keep only the longest of nested names
    found = {n for n in found if not any(n != m and n.lower() in m.lower() for m in found)}
    return found.pop() if len(found) == 1 else None


def _category_from_text(text, categories):
    """The category the PDF is about: the one its heading names, else the one it keeps naming
    (at least three times, and clearly the most). Longer names are counted first and removed,
    so 'Cabin air filter' isn't also counted as 'Air filter'."""
    titled = _category_in_heading(text, categories)
    if titled:
        return titled
    low, counts = text.lower(), {}
    for name in sorted(categories, key=len, reverse=True):
        pattern = re.compile(r"\b" + re.escape(name.lower()) + r"\b")
        counts[name] = len(pattern.findall(low))
        low = pattern.sub(" ", low)
    ranked = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
    if ranked and ranked[0][1] >= 3 and (len(ranked) == 1 or ranked[0][1] > ranked[1][1]):
        return ranked[0][0]
    return None


def _table_totals(text):
    """Amounts under a 'Total...' heading when the headings sit on one line and the figures on
    the next ('Annual Premium  GST  Total Annual Premium' / '$100.00  $10.00  $110.00')."""
    rows = [[c.strip() for c in re.split(r"\s{2,}", line.strip()) if c.strip()] for line in text.splitlines()]
    found = []
    for i, headers in enumerate(rows):
        if len(headers) < 2 or any("$" in h for h in headers):
            continue
        for below in rows[i + 1:i + 3]:
            money = [c for c in below if MONEY.fullmatch(c)]
            if len(money) == len(headers):
                for head, figure in zip(headers, money, strict=True):
                    if head.lower().startswith("total"):
                        found.append(Decimal(MONEY.fullmatch(figure).group(1).replace(",", "")))
                break
    return found


# A "Total ..." (or amount due) label, for lines that carry several figures at once.
TOTAL_LABEL = re.compile(r"(?:grand\s+)?total\b.*|amount\s+(?:due|payable)|balance\s+due", re.I)


def _option_figures(text):
    """Figures on 'Total Due  $301.00  $590.00' lines: one line, several amounts, i.e. options
    (a registration renewal for 6 or 12 months). Surcharge lines that aren't totals don't count."""
    options = []
    for line in text.splitlines():
        columns = [c.strip() for c in re.split(r"\s{2,}", line.strip()) if c.strip()]
        if len(columns) >= 3 and TOTAL_LABEL.fullmatch(columns[0]):
            money = [MONEY.fullmatch(c) for c in columns[1:]]
            if len(money) >= 2 and all(money):
                options.append([Decimal(m.group(1).replace(",", "")) for m in money])
    return options


# A dealer's invoice for the car itself: "Drive away price", "Total payable", "Balance payable" (whole dollars
# too). The largest wins, so a balance after a deposit never beats the price. A deposit line isn't one.
PURCHASE_TOTAL = re.compile(
    r"^\W*(?:total\s+(?:payable|price|vehicle\s+price|amount\s+payable)|drive[\s-]*away(?:\s+price)?|balance\s+(?:payable|due)"
    r"|amount\s+payable)\b[^\d\n$]*(?:AUD\s*)?\$?\s*([\d,]+(?:\.\d{2})?)\s*$", re.I)


def _amount(text, multi="max"):
    options = _option_figures(text)
    if options:      # the Settings choice decides, whatever other totals the document shows
        figures = [f for line in options for f in line]
        return {"max": max, "min": min}[multi](figures) if multi in ("max", "min") else None
    totals = []
    for line in text.splitlines():
        m = TOTAL_LINE.match(line.strip())
        if m:
            with contextlib.suppress(InvalidOperation):
                totals.append(Decimal(m.group(1).replace(",", "")))
        m = PURCHASE_TOTAL.match(line.strip())
        if m:
            with contextlib.suppress(InvalidOperation):
                totals.append(Decimal(m.group(1).replace(",", "")))
        columns = [c.strip() for c in re.split(r"\s{2,}", line.strip())]
        for label, figure in zip(columns, columns[1:], strict=False):
            m = MONEY.fullmatch(figure)
            if m and PAID_LABEL.fullmatch(label):
                totals.append(Decimal(m.group(1).replace(",", "")))
    totals += _table_totals(text)
    # "Total" also heads sub-totals; the grand total is the largest.
    return max(totals) if totals else None


def _reads_as_a_company(before):
    """Is what precedes 'trading as' a legal name (capitalised words, numbers like ABN 11 000...)
    rather than a sentence such as 'Brand CTP Insurance is provided by Other Ltd (ACN 1)'? That
    sentence names some third party in a footnote, not who the document is from."""
    words = before.split()
    return bool(words) and all(
        w.strip(".,;:()")[:1].isupper() or w.strip(".,;:()")[:1].isdigit() or w.lower() in _NAME_JOINERS
        or not w.strip(".,;:()") for w in words)


def _trading_name(text):
    """The name after 'trading as' / 't/as': capitalised words, up to a registration number
    (ABN, AFSL...) or the end of the column. Prose ('trading as a sole trader') isn't a name."""
    for column in re.split(r"\s{2,}|\n", text):
        m = TRADING_AS.search(column)
        if not m or not _reads_as_a_company(column[:m.start()]):
            continue
        words = []
        for word in m.group(1).split():
            bare = word.strip(".,;:()")
            if not bare or bare.lower() in _REGISTRATION_WORDS or any(ch.isdigit() for ch in bare):
                break
            if not (bare[0].isupper() or bare.lower() in _NAME_JOINERS):
                break
            words.append(word.rstrip(".,;:"))
            if len(words) >= 6:
                break
        while words and words[-1].lower() in _NAME_JOINERS:
            words.pop()
        name = " ".join(words)
        if len(name) >= 3:
            return name[:100]
    return None


def _vendor_from_text(text):
    """The PDF's own trading name, then the company at the start of a line."""
    trading = _trading_name(text)
    if trading:
        return trading
    for column in re.split(r"\s{2,}|\n", text):  # layout text puts columns side by side
        m = COMPANY.match(column.strip())
        name_found = " ".join(m.group(1).split()) if m else ""
        # A name is capitalised words ("Example Insurer Limited"); a sentence has lower-case ones.
        if name_found and all(w[0].isupper() or w[0].isdigit() or w.lower() in _NAME_JOINERS for w in name_found.split()):
            return name_found[:100]
    return None


def _filename_vendor(name, category):
    """The vendor part of a 'Category - Vendor' file name."""
    stem = re.sub(r"\.pdf$", "", name, flags=re.I)
    parts = [p.strip() for p in stem.split(" - ")]
    for i, part in enumerate(parts):
        if part.lower() == category.lower() and i + 1 < len(parts):
            return parts[i + 1][:100]
    return None


def norm_label(raw):
    """A printed label as stored: lower case, no colon. None for anything that isn't
    plainly a label: digits (dates, policy numbers), or a lone word without a colon
    (too ambiguous to trust)."""
    text = " ".join(raw.lower().replace("\u00a0", " ").split())
    colon = text.endswith(":")
    text = text.rstrip(":").strip(" -\u2013\u2014.")
    if not _LABEL_OK.fullmatch(text) or (not colon and " " not in text):
        return None
    return text


def _parse_date(text):
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            pass
    return None


def _parse_value(field, text):
    text = text.strip()
    if field == "amount":
        m = MONEY.fullmatch(text) or re.fullmatch(r"([\d,]+\.\d{2})", text)
        return Decimal(m.group(1).replace(",", "")) if m else None
    if field == "date":
        return _parse_date(text)
    m = re.fullmatch(r"([\d,]+)(?:\s*km)?", text, re.I)
    return float(m.group(1).replace(",", "")) if m else None


def _variants(field, value):
    """Every way the PDF might print this value."""
    if field == "amount":
        return {f"{value:,.2f}", f"{value:.2f}"}
    if field == "date":
        d = value
        return {d.strftime(f) for f in ("%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d", "%d %b %Y", "%d %B %Y")} | {
            f"{d.day}/{d.month}/{d.year}", f"{d.day} {d.strftime('%b %Y')}", f"{d.day} {d.strftime('%B %Y')}"}
    n = int(round(float(value)))
    return {f"{n:,}", str(n)}


def find_labels(text, field, value):
    """Labels printed next to `value` in the PDF text: the previous layout column, or
    the words before it in the same column. Only labels, never values, are returned."""
    variants = {v.lower() for v in _variants(field, value)}
    found = set()
    for line in text.splitlines():
        columns = [c.strip() for c in re.split(r"\s{2,}", line.strip()) if c.strip()]
        for i, col in enumerate(columns):
            bare = re.sub(r"\s*km$", "", col.lower()).strip()
            bare = bare.lstrip("$ ") if field == "amount" and bare.startswith("$") else bare
            if bare in variants:
                label = norm_label(columns[i - 1]) if i else None
            else:
                label = None
                for v in variants:
                    if bare.endswith(v) and len(bare) > len(v):
                        label = norm_label(bare[:-len(v)].rstrip("$ "))
                        break
            if label:
                found.add(label)
    return found


def _by_labels(text, field, labels):
    """-> ('none' | 'one' | 'many', value). The value(s) that follow any learned label."""
    values = set()
    for line in text.splitlines():
        columns = [c.strip() for c in re.split(r"\s{2,}", line.strip()) if c.strip()]
        for i, col in enumerate(columns):
            low = " ".join(col.lower().split())
            for label in labels:
                if norm_label(low) == label and i + 1 < len(columns):
                    got = _parse_value(field, columns[i + 1])
                elif low.startswith(label) and len(low) > len(label) and low[len(label):].lstrip(": ")[:1]:
                    rest = col[len(label):] if col.lower().startswith(label) else ""
                    got = _parse_value(field, rest.lstrip(": "))
                else:
                    continue
                if got is not None:
                    values.add(got)
    if not values:
        return "none", None
    return ("one", next(iter(values))) if len(values) == 1 else ("many", None)


def service_items_in(text, names):
    """The service items (by name, in the order of `names`'s first appearance in the text) the text mentions.
    Whole words, any case; the longest names are matched first and removed, so 'Cabin air filter' doesn't also
    tick 'Air filter'."""
    low = text.lower()
    found = []
    for name in sorted(names, key=len, reverse=True):
        pattern = re.compile(r"\b" + re.escape(name.lower()) + r"\b")
        m = pattern.search(low)
        if m:
            found.append((m.start(), name))
            low = pattern.sub(lambda hit: " " * len(hit.group(0)), low)
    return [name for _, name in sorted(found)]


# ---- a registration notice: the GST on its CTP part, and how to pay it ---------------------------------------

_GST_AFTER = re.compile(r"\bGST\b([^\n]{0,90})", re.I)
_EX_GST = re.compile(r"excl|\bex\.?\s+gst|before\s+gst", re.I)
CARD_REF = re.compile(r"card\s+payment\s+ref(?:erence)?(?:\s+(?:no|number)\.?)?\s*:?\s*(\d+(?: \d+){0,5}|[A-Za-z0-9]{6,30})", re.I)
BILLER = re.compile(r"biller\s+code\s*:?\s*(\d{3,8})", re.I)
BPAY_REF = re.compile(r"\bref(?:erence)?(?:\s+(?:no|number)\.?)?\s*:?\s*(\d+(?: \d+){0,5})", re.I)


_INCL_GST = re.compile(r"incl(?:uding|udes|usive\s+of)?\.?\s+GST\s+of\s+\$\s*([\d,]+\.\d{2})", re.I)


def _gst_stated(text, total, multi):
    """The GST a notice states (the CTP insurance part's): the figure after a 'GST' label, one per line. Two
    figures on one line are 6 and 12 month options, chosen as the amount is. Never more than the total.
    A CTP breakdown prints "Total CTP insurance premium $200.00 incl GST of $10.00 $400.00 incl GST of $20.00":
    the figures after "incl GST of" are the GST (the premium beside them is not), so they come first."""
    stated = []
    for m in _INCL_GST.finditer(text):
        figure = Decimal(m.group(1).replace(",", ""))
        if figure not in stated:
            stated.append(figure)
    if stated:
        gst = stated[0] if len(stated) == 1 else {"max": max, "min": min}.get(multi, lambda _: None)(stated)
        return gst if gst is not None and (total is None or gst <= total) else None
    for m in _GST_AFTER.finditer(text):
        if _EX_GST.search(m.group(0)):
            continue
        figures = [Decimal(f.replace(",", "")) for f in re.findall(r"\$\s*([\d,]+\.\d{2})", m.group(1))]
        if not figures:
            continue
        gst = figures[0] if len(figures) == 1 else {"max": max, "min": min}[multi](figures) if multi in ("max", "min") else None
        if gst is not None and (total is None or gst <= total):
            return gst
    return None


ONLINE_REF = re.compile(r"payment\s+reference\s+number[^\n]*\n(?:[^\n]*\n){0,3}?[^\n]*?\bref(?:erence)?\s*:\s*(\d+(?: \d+){0,5})", re.I)


def _payment_references(text, multi="max"):
    """-> (card payment reference, BPAY biller code, BPAY reference), each None when the notice has none. The online
    payment reference is the "Ref:" under "Enter Payment Reference Number" (or after "card payment reference"). The
    biller code follows "Biller Code:", and the BPAY reference the "Ref:" under it: one per 6 and 12 month option, chosen
    as the amount is when they differ."""
    card = CARD_REF.search(text) or ONLINE_REF.search(text)
    biller = BILLER.search(text)
    refs = []
    if biller:
        for m in BPAY_REF.finditer(text[biller.end():biller.end() + 200]):
            if m.group(1) not in refs:
                refs.append(m.group(1))
    elif re.search(r"\bBPAY\b", text):
        bpay = re.search(r"\bBPAY\b", text)
        m = BPAY_REF.search(text[bpay.end():bpay.end() + 120])
        refs = [m.group(1)] if m else []
    ref = None
    if refs:
        ref = refs[0] if len(refs) == 1 else {"max": refs[-1], "min": refs[0]}.get(multi, refs[0])
    return (card.group(1) if card else None, biller.group(1) if biller else None, ref)


# ---- the car a purchase invoice describes ------------------------------------------------------------------

_VIN_LABEL = re.compile(r"\b(?:VIN|chassis(?:\s+(?:no|number)\.?)?|vehicle\s+identification\s+number)\s*(?:/\s*chassis(?:\s+no\.?)?)?\s*[:#]?\s*"
                        r"([A-HJ-NPR-Z0-9]{17})(?![A-Za-z0-9])", re.I)
_BUILD_YEAR = re.compile(r"(?:year\s+of\s+manufacture|date\s+of\s+manufacture|manufactured|build\s+(?:date|year)|year\s+built)"
                         r"\s*:?\s*(?:\d{1,2}[/ .-])?(\d{4})\b", re.I)
_MODEL_YEAR = re.compile(r"\b(?:model\s+year|year)\s*:\s*(\d{4})\b", re.I)
_BODY = re.compile(r"\bbody\s*(?:type|style)\s*:?\s*([A-Za-z][A-Za-z /-]{1,38}?)(?=\s{2,}|\n|$)", re.I)
_MAKE = re.compile(r"\bmake\s*:\s*([A-Za-z][A-Za-z-]{1,29})", re.I)
_MODEL = re.compile(r"\bmodel\s*:\s*(?!year)([A-Za-z0-9][A-Za-z0-9 -]{0,29}?)(?=\s{2,}|\n|$)", re.I)


def _car_details(text):
    """What a purchase invoice says about the car, as far as it says it: VIN, year built, model year, body
    type, make and model. A plain 'Year' is the model year; manufacture and build dates are the year built."""
    out = {}
    for key, pattern, convert in (("vin", _VIN_LABEL, str.upper), ("build_year", _BUILD_YEAR, int), ("model_year", _MODEL_YEAR, int),
                                  ("body_type", _BODY, str.strip), ("make", _MAKE, str.strip), ("model", _MODEL, str.strip)):
        m = pattern.search(text)
        if m:
            out[key] = convert(m.group(1))
    return out


# ---- what a row can say beyond the basics: skip, notes, the period covered, the issuing authority -------

# Words that make a document an invoice, receipt, notice or policy: without one (and without an amount) it
# is probably a brochure or a covering letter, so the import row starts skipped.
INVOICE_WORDS = re.compile(
    r"\b(?:tax\s+invoice|invoice|receipt|total|amount\s+due|amount\s+payable|balance\s+(?:due|payable)|premium|renewal"
    r"|notice|policy|certificate\s+of\s+insurance|statement|quote|payable)\b", re.I)


def _looks_like_an_invoice(text, name):
    return bool(INVOICE_WORDS.search(text) or INVOICE_WORDS.search(name))


# What an insurer's endorsement or a refund says, as short notes: the first match of each, in this order.
_NOTE_RULES = (
    (re.compile(r"change\s+of\s+address", re.I), "Change of address"),
    (re.compile(r"additional\s+premium", re.I), "Additional premium"),
    (re.compile(r"(?:refund|return)\s+of\s+premium|premium\s+refund", re.I), "Refund of premium"),
    (re.compile(r"policy\s+(?:change|amendment)|endorsement", re.I), "Policy change"),
)
_MONTHS = re.compile(r"\b(\d{1,2})\s+months?\b", re.I)
_DATE_ANY = re.compile(_DATE_VALUE)


def _find_dates(text, limit=2):
    """Up to `limit` dates in `text`, in order."""
    found = []
    for m in _DATE_ANY.finditer(text):
        got = (_valid(int(m.group(3)), int(m.group(2)), int(m.group(1))) if m.group(1)
               else _parse_date(f"{m.group(4)} {m.group(5)} {m.group(6)}"))
        if got:
            found.append(got)
        if len(found) == limit:
            break
    return found


def _after(text, pattern, span=90):
    """The text just after the first match of `pattern` (a few words and dates' worth), or ''."""
    m = re.search(pattern, text, re.I)
    return text[m.end():m.end() + span] if m else ""


def _add_months(day, months):
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def _registration_months(text, multi):
    """The months a registration notice covers: its 'Registration period' line, or the 6 and 12 month options
    on the 'Amount due' line (the Settings choice picks one, as it does for the amount)."""
    for pattern in (r"registration\s+period\b", r"\bamount\s+due\b"):
        # Every place the label appears: a header's "Amount due" has only the total, with no months.
        for m in re.finditer(pattern, text, re.I):
            figures = sorted({int(n) for n in _MONTHS.findall(text[m.end():m.end() + 200].split("\n")[0])})
            if len(figures) == 1:
                return figures[0]
            if len(figures) > 1:
                return {"max": figures[-1], "min": figures[0]}.get(multi)
    return None


def _period(text, category, multi):
    """-> (start, end) of the insurance or registration period the document covers; either may be None."""
    both = _find_dates(_after(text, r"period\s+of\s+insurance\s*:?\s*(?:from)?|(?:registration|policy)\s+period\s*:?\s*(?:from)?"))
    start = end = None
    if len(both) >= 2:
        start, end = both[0], both[1]
    else:
        begins = _find_dates(_after(text, r"policy\s+(?:start|effective|commencement)(?:\s+date)?\s*:?", 40), 1)
        ends = _find_dates(_after(text, r"policy\s+(?:end|expiry|finish)(?:\s+date)?\s*:?", 40), 1)
        start, end = begins[0] if begins else None, ends[0] if ends else None
    if end is None:
        # The first "expiry date" with a date on its line: a notice also uses the words in its instructions.
        found = (_find_dates(text[m.end():m.end() + 70].split("\n")[0], 2)
                 for m in re.finditer(r"(?:registration\s+)?expiry\s+date\s*:?\s*", text, re.I))
        expiries = next((dates for dates in found if dates), [])
        if len(expiries) == 1:
            end = expiries[0]
        elif len(expiries) == 2 and multi in ("max", "min"):
            end = max(expiries) if multi == "max" else min(expiries)
    if start is None and end is not None and (category or "").lower() == "registration":
        months = _registration_months(text, multi)
        if months:
            start = _add_months(end, -months) + timedelta(days=1)
    if start and end and end < start:
        return None, None
    return start, end


def _notes(text, category, multi):
    """Short notes a row can fill in: what an insurance endorsement changes, a refund, the months a
    registration covers. '' when nothing can be read easily."""
    notes = [label for pattern, label in _NOTE_RULES if pattern.search(text)]
    if re.search(r"\brefund\b", text, re.I) and not any("efund" in n for n in notes):
        notes.append("Refund")
    if (category or "").lower() == "registration":
        months = _registration_months(text, multi)
        if months:
            notes.insert(0, f"{months} months registration")
    return "; ".join(n if i == 0 else n[:1].lower() + n[1:] for i, n in enumerate(notes))


# The authority that issues a registration notice: the vendor is that, not the CTP insurer the notice names.
_AUTHORITY_WORDS = {"of", "and", "for", "the"}
AUTHORITY = re.compile(r"\b(Department\s+of\s+[A-Z][\w&']*(?:\s+[\w&']+){0,6}|Transport\s+for\s+[A-Z][\w]*|VicRoads"
                       r"|Service\s+NSW|Main\s+Roads\s+Western\s+Australia|Registration\s+Services)")


def _authority(text):
    for column in re.split(r"\s{2,}|\n", text):
        m = AUTHORITY.match(column.strip())
        if m:
            words = []
            for word in m.group(1).split():
                if word[0].isupper() or word.lower() in _AUTHORITY_WORDS:
                    words.append(word)
                else:
                    break
            while words and words[-1].lower() in _AUTHORITY_WORDS:
                words.pop()
            return " ".join(words)[:100]
    return None


# ---- a fuel receipt ----------------------------------------------------------

FUEL_BRANDS = ("7-Eleven", "Ampol", "BP", "Caltex", "Costco", "Liberty", "Metro Petroleum", "Mobil", "OTR", "Pearl Energy",
               "Puma", "Reddy Express", "Shell", "Speedway", "United")
_PUMP = re.compile(r"\bPUMP\b\s*[#:]?\s*\w?\d", re.I)
_GRADE = re.compile(r"\b(?:unleaded|ulp|diesel|e10|e85|autogas|lpg|[up](?:91|95|98)|premi\w{1,3}\s*9[1-8])\b", re.I)
# The pump's line, "40.00L @ $2.000/L", as OCR reads it too: a comma for the point, the L as a 1, junk for the @.
_PUMP_LINE = re.compile(r"(?<![\d.,])(\d{1,3}[.,]\d{2,3})\s?(?:L|l|1(?=\s)|litres?\b)[^\d$\n]{0,8}\$\s?(\d[.,]\s?[\dB]{3})")
# "40.00L @ 2.000 $/L": the price before the dollars per litre, its cost on another line.
_PUMP_LINE_PRICE_FIRST = re.compile(r"(?<![\d.,])(\d{1,3}[.,]\d{2,3})\s?(?:L|l|1(?=\s)|litres?\b)[^\d$\n]{0,8}"
                                    r"(\d[.,]\s?[\dB]{3})\s?\$?\s?/\s?[Ll1]")
_PUMP_LINE_CENTS = re.compile(r"(?<![\d.,])(\d{1,3}[.,]\d{2,3})\s?(?:L|l|1(?=\s)|litres?\b)[^\d$\n]{0,8}(\d{2,3}[.,]\d)\s?(?:c|¢)\s?/\s?L", re.I)
_ANY_FIGURE = re.compile(r"(?<![\d.,])(\d{1,4}\.\d{2})(?!\d)")
# How tills print the moment of a sale: a date beside a clock, either way round, the date in figures or with
# the month's name ("05/03/26 07:45", "Date: 05/12/26 Time: 5:45:10 PM", "07:45 05/03/2026", "DEC 05,26 08:17").
_CLOCK = r"(?P<hour>\d{1,2})[:\-](?P<minute>\d{2})(?!\d)(?::\d{2})?(?:\s?(?P<half>[AP])\.?M\b)?"
_FIGURES = r"(?P<day>\d{1,2})/(?P<month>\d{1,2})/(?P<year>\d{4}|\d{2})(?!\d)"
_RECEIPT_STAMPS = (
    re.compile(r"(?<!\d)" + _FIGURES + r"\s+(?:time\s*:?\s*)?" + _CLOCK, re.I),
    re.compile(r"(?<!\d)" + _CLOCK + r"\s+" + _FIGURES, re.I),
    re.compile(r"\b(?P<name>[A-Z]{3})\s+(?P<day>\d{1,2}),\s?(?P<year>\d{4}|\d{2})\s+" + _CLOCK, re.I),
    re.compile(r"(?<!\d)(?P<day>\d{1,2})[\s-]+(?P<name>[A-Z]{3,9})[\s-]+(?P<year>\d{4})\s+" + _CLOCK, re.I),
    re.compile(r"(?<!\d)(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})[ T]+" + _CLOCK, re.I),
)
# A date without a clock, as a till prints it ("2 Dec 2026", "02-Dec-2026", "2026-12-02", "02/12/2026").
_RECEIPT_DATE = re.compile(
    r"(?<![\d/.-])(?:(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})|(?P<day2>\d{1,2})[/.-](?P<month2>\d{1,2})[/.-](?P<year2>\d{4})"
    r"|(?P<day3>\d{1,2})[\s-]+(?P<name>[A-Za-z]{3,9})[\s-]+(?P<year3>\d{4}))(?!\d)")
# Words before a date on its line that make it some other day than the sale: an expiry, the next service.
_NOT_THE_SALE = re.compile(r"expir|valid|until|\bdue\b|\bnext\b|before|renew", re.I)
# Other ways to read a scan, tried in turn until the pump's line adds up: (dots per inch, tesseract page layout).
_REREADS = ((200, 4), (300, 6))


def fuel_figures(text):
    """-> (litres, price per litre in dollars) from a pump's line, or None. Only figures that multiply out to
    an amount printed somewhere in `text` (within 2 cents) are believed: a misread digit gives no answer."""
    printed = {Decimal(f) for f in _ANY_FIGURE.findall(text.replace(",", "."))}
    for pattern, scale in ((_PUMP_LINE, 1), (_PUMP_LINE_PRICE_FIRST, 1), (_PUMP_LINE_CENTS, 100)):
        for m in pattern.finditer(text):
            litres = Decimal(m.group(1).replace(",", "."))
            price = Decimal(m.group(2).replace(",", ".").replace(" ", "").replace("B", "8")) / scale
            cost = litres * price
            if cost >= 1 and any(abs(cost - figure) <= Decimal("0.02") for figure in printed):
                return litres.quantize(Decimal("0.01")), price.quantize(Decimal("0.001"))
    return None


def complete_fuel_figures(guess):
    """Of the amount, the litres and the price per litre, work out the one missing from the other two, in `guess`.
    A fill-up's three figures say the same thing, so any two give the third; with fewer, or all three, nothing
    changes."""
    amount, litres, price = guess.get("amount"), guess.get("litres"), guess.get("unit_price")
    if [amount, litres, price].count(None) != 1 or any(v is not None and v <= 0 for v in (amount, litres, price)):
        return
    if amount is None:
        guess["amount"] = (litres * price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    elif litres is None:
        guess["litres"] = (amount / price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    else:
        guess["unit_price"] = (amount / litres).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


def _fuel_brand(text):
    head = "\n".join([line for line in text.splitlines() if line.strip()][:6])
    return next((b for b in FUEL_BRANDS if re.search(r"(?<![\w-])" + re.escape(b) + r"(?![\w-])", head, re.I)), None)


def fuel_grade(text):
    """The fuel type a service station's receipt names, in the app's own words ("Premium 95", "Diesel"), or None
    for anything else. Diesel and the ethanol blends win over a number that may be a brand's (V-Power 98 beside
    DIESEL); 95 and 98 mean premium, 91 and plain unleaded mean Unleaded 91."""
    if not _is_fuel_receipt(text):
        return None
    t = text.lower()
    if re.search(r"\bdiesel\b", t):
        return "Diesel"
    if re.search(r"\be85\b", t):
        return "E85"
    if re.search(r"\be10\b", t):
        return "E10"
    if re.search(r"\b(?:lpg|autogas)\b", t):
        return "LPG"
    grade = re.search(r"\b(?:[up]|premi\w{1,3}\s*|ulp\s*|unleaded\s*)(91|95|98)\b", t)
    if grade:
        return "Unleaded 91" if grade.group(1) == "91" else f"Premium {grade.group(1)}"
    return "Unleaded 91" if re.search(r"\b(?:unleaded|ulp)\b", t) else None


# A till's payment lines ("EFTPOS: $80.00", "SALE AUD $80.00", "PURCHASE $77.00", "Card $80.00", "Amount $80.00").
# Cash handed over and the change are not among them: neither is what the sale cost.
_PAID_LINE = re.compile(r"^\W*(?:eftpos|purchase|sale(?:\s+aud)?|credit|debit|visa|mastercard|amex|card|amount(?:\s+paid)?|total\s+paid)\b[^\d\n$]*"
                        r"\$?\s*([\d,]+\.\d{2})\s*$", re.I | re.M)


def _paid_by_card(text):
    """What a receipt with no total line was paid: the figure its payment lines give most often. None without."""
    paid = Counter(Decimal(f.replace(",", "")) for f in _PAID_LINE.findall(text))
    return paid.most_common(1)[0][0] if paid else None


_RECEIPT_WORD = re.compile(r"\b(?:tax\s+invoice|receipt)\b", re.I)
# Cash and change lines: a till's, though they give no figure to read (the cash is more than the sale).
_TENDER_LINE = re.compile(r"^\W*(?:cash(?:\s+tendered)?|change(?:\s+due)?|tendered)\b", re.I | re.M)


def _is_receipt(text):
    """A till's receipt, fuel or not: a fuel receipt, or a document that says it is a receipt (or a tax invoice)
    and has payment lines (a card figure, or the cash and change). A plain invoice or a quote has neither."""
    return _is_fuel_receipt(text) or bool(_RECEIPT_WORD.search(text) and (_PAID_LINE.search(text) or _TENDER_LINE.search(text)))


def _is_fuel_receipt(text):
    """A service station's receipt: a pump number with a grade or a brand, or a grade from a known brand.
    A grade or "5.00L" alone isn't one: a service invoice names those too."""
    brand, grade, pump = _fuel_brand(text), _GRADE.search(text), _PUMP.search(text)
    return bool((pump and (grade or brand)) or (grade and brand))


# A station's street, suburb, state and postcode, as a till's heading or its card slip prints them.
_STATES = "QLD|OLD|NSW|VIC|SA|WA|TAS|NT|ACT"              # OCR reads QLD as OLD
_STREET = re.compile(r"(?<![\w/.-])(\d{1,5}[A-Za-z]?(?:[-/]\d{1,5})?[ \t]+(?:[A-Z][A-Za-z'\-]{1,20}[ \t]+){1,4}?"
                     r"(?:Road|Rd|Street|St|Avenue|Ave|Highway|Hwy|Drive|Dr|Parade|Pde|Terrace|Tce|Boulevard|Blvd|Way|Lane|Court|Ct"
                     r"|Place|Pl|Crescent|Cres|Esplanade|Circuit|Motorway)\b)", re.I)
_SUBURB = r"([A-Za-z][A-Za-z']+(?:[ \t][A-Za-z][A-Za-z']+){0,3}?)"
_SUBURB_STATE = re.compile(rf"^\W*{_SUBURB},?[ \t]+({_STATES})(?:[ \t]+(\d{{4}}))?\W*$", re.M | re.I)
_SAME_LINE = re.compile(rf"^[ \t]*,[ \t]*{_SUBURB},?[ \t]+({_STATES})\b(?:[ \t]+(\d{{4}}))?", re.I)
# "10000 Exampleton  PH: 07 0000 0000": a store number, the suburb, then the phone.
_BEFORE_PHONE = re.compile(rf"^\W*(?:\d{{3,6}}[ \t|]+)?{_SUBURB}[ \t]+(?:PH|Phone|Tel)\b", re.M | re.I)
_HEADING_LINES = 10
_NEW_READING = "\x1e"                                     # between one reading of a scan and the next
_ADDRESS_SIGN = re.compile(r"\bP[Hhi]:")


def station_queries(text):
    """The fuel station's address as lookups to try, best first ("12 Example Road, Suburb, QLD 4000"), from
    one or more readings of its receipt. Only for a fuel receipt, only a street from its heading, and only with
    a suburb: a street's name alone could be anywhere. [] otherwise."""
    if not _is_fuel_receipt(text):
        return []
    streets, places = {}, {}                  # value -> [how often read, how it was read: lower is surer]

    def note(found, value, rank):
        seen = found.setdefault(value.lower(), [0, rank, value])
        seen[0] += 1
        seen[1] = min(seen[1], rank)

    # Each reading has its own heading: its first few lines.
    for line in (line for reading in text.split(_NEW_READING)
                 for line in [x for x in reading.splitlines() if x.strip()][:_HEADING_LINES]):
        m = _STREET.search(line)
        if m:
            same = _SAME_LINE.match(line[m.end():])
            street = " ".join(m.group(1).split())
            note(streets, street, 0)
            if same:
                note(places, _place(*same.groups()), 0)
    for m in _SUBURB_STATE.finditer(text):
        note(places, _place(*m.groups()), 1)
    states = [_place("", s, None).strip(", ") for _, s, _ in (m.groups() for m in _SUBURB_STATE.finditer(text))]
    for m in _BEFORE_PHONE.finditer(text):
        note(places, ", ".join([_title(m.group(1)), *states[:1]]), 2)
    best = lambda found: [v[2] for v in sorted(found.values(), key=lambda v: (-v[0], v[1]))]  # noqa: E731 - used twice, right here
    pairs = sorted(((i + j, i, f"{street}, {place}") for i, street in enumerate(best(streets))
                    for j, place in enumerate(best(places))))
    return [query for _, _, query in pairs]


def _title(suburb):
    return " ".join(w.capitalize() for w in suburb.split())


def _place(suburb, state, postcode):
    state = "QLD" if state.upper() == "OLD" else state.upper()
    return f"{_title(suburb)}, {state}" + (f" {postcode}" if postcode else "")


def reread_fuel(pdf, text):
    """More OCR text for a fuel receipt whose pump line or station address couldn't be made out of `text`:
    other readings of the scan, until the litres and price add up and there is an address. '' for any other
    document, and when there is nothing to add. Only fuel_figures and station_queries read it: the amount, date
    and the rest stay as the first reading had them."""
    def done(read):
        # An address is only worth reading again for when the receipt shows signs of having one.
        sought = _ADDRESS_SIGN.search(read) or _STREET.search(read) or _SUBURB_STATE.search(read)
        return fuel_figures(read) and (station_queries(read) or not sought)

    if not _is_fuel_receipt(text) or done(text):
        return ""
    extra = ""
    for dpi, psm in _REREADS:
        extra += _NEW_READING + _ocr(pdf, dpi, psm)
        if done(text + extra):
            break
    return extra


def _is_the_sale(text, at):
    """Is the date at `at` in `text` free of words that say it is an expiry or a later appointment?"""
    return not _NOT_THE_SALE.search(text[text.rfind("\n", 0, at) + 1:at])


def _receipt_stamp(text):
    """-> (date, "HH:MM") of the first date printed beside a time, as a till prints them; (None, None)."""
    found = [(m.start(), read) for pattern in _RECEIPT_STAMPS for m in pattern.finditer(text)
             if _is_the_sale(text, m.start()) and (read := _stamp(m.groupdict()))[0]]
    return min(found, key=lambda f: f[0])[1] if found else (None, None)


def _receipt_date(text):
    """The first date on a receipt that is the sale's own (see _NOT_THE_SALE); None without one."""
    for m in _RECEIPT_DATE.finditer(text):
        if not _is_the_sale(text, m.start()):
            continue
        if m["year"]:
            found = _valid(int(m["year"]), int(m["month"]), int(m["day"]))
        elif m["year2"]:
            found = _valid(int(m["year2"]), int(m["month2"]), int(m["day2"]))
        else:
            found = _parse_date(f"{m['day3']} {m['name']} {m['year3']}")
        if found:
            return found
    return None


_GENERIC_HEADING = re.compile(r"tax invoice|receipt|invoice|customer copy|merchant copy|eftpos|welcome|thank", re.I)
_HEADING_NAME = re.compile(r"[A-Za-z][A-Za-z&'.\- ]{2,40}")


def _heading_name(text):
    """A receipt's own heading as the vendor, when it has no company name: its first lines, a short run of
    words with no digits ("Example Auto Parts"), that isn't just the word Receipt."""
    for line in [line.strip() for line in text.splitlines() if line.strip()][:3]:
        if _HEADING_NAME.fullmatch(line) and len(line.split()) <= 5 and not _GENERIC_HEADING.search(line):
            return line
    return None


def _stamp(g):
    """-> (date, "HH:MM") of one stamp's pieces; (None, None) when they aren't a real moment."""
    year = _full_year(g["year"])
    when = (_parse_date(f"{g['day']} {g['name']} {year}") if g.get("name")
            else _valid(year, int(g["month"]), int(g["day"])))
    hour, minute = int(g["hour"]), int(g["minute"])
    if g["half"]:                       # 12-hour clock: 12:05 AM is 00:05, 5:45 PM is 17:45
        if not 1 <= hour <= 12:
            return None, None
        hour = hour % 12 + (12 if g["half"].upper() == "P" else 0)
    if not when or hour > 23 or minute > 59:
        return None, None
    return when, f"{hour:02d}:{minute:02d}"


def propose(folder, name, text, categories, learned=None, multi_amount=None, fuel_category=None, fuel_text=""):
    """-> {date, category, vendor, amount, odometer_km, missing}. `missing` names the
    required fields (date, category, amount) that couldn't be worked out. A fuel receipt also gives time,
    litres and unit_price, and is put in `fuel_category` (the category that records litres); `fuel_text` is
    reread_fuel's extra readings of it. `learned` is
    {"labels": {field: {label}}, "vendors": {vendor lower-case: category}}: what the
    owner's earlier corrections taught (see db.learned)."""
    labels = (learned or {}).get("labels", {})
    vendors = (learned or {}).get("vendors", {})

    def learned_value(field):
        return _by_labels(text, field, labels[field]) if labels.get(field) else ("none", None)

    # The PDF is trusted over its file name (which is often arbitrary); the name is the fallback.
    # Date: a label the owner taught, then the built-in text rules, then the file name.
    fuel_receipt = _is_fuel_receipt(text)
    receipt = _is_receipt(text)
    stamp, at = _receipt_stamp(text) if receipt else (None, None)
    figures = fuel_figures(text + "\n" + fuel_text) if fuel_receipt else None

    kind, value = learned_value("date")
    if kind != "none":
        when = value                       # a learned label that finds several dates leaves it blank
    else:
        when = stamp or _date_from_text(text) or (receipt and _receipt_date(text)) or _date_from_filename(name)

    kind, amount = learned_value("amount")
    if kind == "none":
        amount = _amount(text, multi_amount or "max")
        if amount is None and receipt:
            amount = _paid_by_card(text)

    kind, odo_value = learned_value("odometer_km")
    if kind == "none":
        odo = ODOMETER.search(text)
        odometer = odo.group(1).replace(",", "") if odo else None
    else:
        odometer = str(int(odo_value)) if odo_value is not None else None

    # Vendor: the PDF's trading name or company; the file name's "Category - Vendor" only as a fallback.
    named = _category_in(name, categories)
    # A service station is known by its brand, not the company that runs it.
    vendor = (_fuel_brand(text) if fuel_receipt else None) or _vendor_from_text(text) or (_heading_name(text) if receipt else None)
    # Category: the vendor the owner has taught, then the folder they filed it in, then what the PDF
    # keeps naming, and only then the file name.
    category = vendors.get(vendor.lower()) if vendor else None
    if category not in categories:
        category = None
    category = (category or (fuel_category if fuel_receipt and fuel_category in categories else None)
                or _category_in(folder, categories) or _category_from_text(text, categories) or named)
    # The file name's vendor is a last resort, and only while the file name isn't contradicted by the PDF.
    if vendor is None and named and category == named:
        vendor = _filename_vendor(name, named)

    registration = (category or "").lower() == "registration"
    if registration:
        vendor = _authority(text) or vendor
    start, end = _period(text, category, multi_amount or "max")
    gst = _gst_stated(text, amount, multi_amount or "max") if registration else None
    card_ref, biller, bpay_ref = _payment_references(text, multi_amount or "max") if registration else (None, None, None)
    out = {"time": at if when == stamp else None,
           "litres": figures[0] if figures else None, "unit_price": figures[1] if figures else None,
           "fuel_grade": fuel_grade(text + "\n" + fuel_text) if fuel_receipt else None,
           "service_date": _service_date(text),
           "date": when, "category": category, "vendor": vendor, "amount": amount, "odometer_km": odometer,
           "car_details": _car_details(text),
           "gst_amount": gst, "card_payment_ref": card_ref, "bpay_biller_code": biller, "bpay_ref": bpay_ref,
           "period_start": start, "period_end": end, "notes": _notes(text, category, multi_amount or "max"),
           # Readable, yet no amount and nothing that reads as an invoice: a brochure, say. A scan with no text
           # at all is not suggested for skipping: nobody can tell what it is.
           "suggest_skip": bool(text.strip()) and amount is None and not _looks_like_an_invoice(text, name)}
    out["missing"] = [f for f in ("date", "category", "amount") if out[f] is None]
    return out


# ---- refunds (an email or credit note that gives money back) ---------------------

# In a subject line: the email is about money coming back. "refund policy" is about something else.
_REFUND_SUBJECT = re.compile(r"\b(?:refund(?:ed|s)?(?!\s+polic)|credit\s+(?:note|memo)|reversal|reimburse(?:d|ment)?)\b", re.I)
# In the text: words that only a refund says, not the small print of an invoice ("our refund policy").
_REFUND_TEXT = re.compile(
    r"\bwe(?:'ve|\s+have)\s+(?:issued\s+a\s+)?refund(?:ed)?\b|\b(?:has|have)\s+been\s+refunded\b|\byour\s+refund\b"
    r"|\brefund\s+(?:amount|total|of)\b|\btotal\s+refunded\b|^\W*credit\s+(?:note|memo)\b", re.I | re.M)
REFUND_AMOUNT = re.compile(
    r"\b(?:refund(?:ed)?|credit(?:ed)?)(?:\s+(?:amount|total|of))?\b[^\n$\d]{0,40}?\$\s*([\d,]+\.\d{2})", re.I)


def is_refund(subject, text):
    """Does this email (its subject and text) or document give money back rather than ask for it?"""
    return bool(_REFUND_SUBJECT.search(subject or "") or _REFUND_TEXT.search(text or ""))


# The figure on a line of its own with the word on the next ("$1,234.50" then "Refunded 12 Feb 2026"), as an
# insurer's refund email lays it out. A blank line may come between them.
REFUND_FIGURE_ABOVE = re.compile(r"\$\s*([\d,]+\.\d{2})[ \t]*\n(?:[ \t]*\n)?[ \t]*(?:refunded|refund\s+amount)\b", re.I)


def refund_amount(text):
    """The figure beside "refunded", "refund amount", "credited" and the like, or on the line above
    "Refunded". -> Decimal or None."""
    text = (text or "").replace("\r\n", "\n")
    found = [m for pattern in (REFUND_AMOUNT, REFUND_FIGURE_ABOVE) for m in pattern.finditer(text)]
    for m in sorted(found, key=lambda m: m.start()):
        try:
            return Decimal(m.group(1).replace(",", ""))
        except InvalidOperation:
            continue
    return None


def place_in_filename(name, charging=False):
    """Where a charging invoice was, from a file name like "240110 Charging - Exampleton, QLD.pdf" (what the PDF
    doesn't say). Only for a charging category: elsewhere the part after the dash is the vendor. -> the text, or None."""
    stem = (name or "").strip()
    if not charging or not stem.lower().endswith(".pdf"):
        return None
    head, dash, place = stem[:-4].partition(" - ")
    words = head.split(None, 1)
    if words and len(words[0]) == 6 and words[0].isdigit():          # the yymmdd the file name starts with
        head = words[1] if len(words) > 1 else ""
    head, place = head.strip(), place.strip()
    if not dash or not head or not head[0].isalpha() or "-" in head or not place:
        return None
    return place[:300]


# ---- a Tesla charging invoice: where it was, and what it cost with GST -------------------------------------------

LOCATION_HEADING = "charging location"
_COUNTRY_SUFFIX = ", AU"


def _street_first(street):
    """Tesla prints a street as "Example Highway 253"; a map finds "253 Example Highway". Only a trailing house
    number is moved: a street without one is used as printed."""
    name, _, number = street.rpartition(" ")
    return f"{number} {name}" if name and number[:1].isdigit() and len(number) <= 6 else street


def _charging_location(text):
    """The "Charging Location" block of a Tesla invoice (the site's name, its street, then "2450 Suburb State, AU"),
    read from the column the heading sits in -> "253 Example Highway, Suburb State 2450", or None when the block is
    missing or has no street and suburb."""
    lines = (text or "").replace("\r\n", "\n").split("\n")
    for i, line in enumerate(lines):
        column = line.lower().find(LOCATION_HEADING)
        if column < 0:
            continue
        block = []
        for below in lines[i + 1:i + 6]:
            cell = below[column:].strip() if column and len(below) > column else below.strip() if not column else ""
            if not cell or cell.upper().startswith("S/N"):
                break
            block.append(cell)
        if len(block) < 3:
            return None
        street, locality = _street_first(block[1]), block[2].removesuffix(_COUNTRY_SUFFIX)
        postcode, _, rest = locality.partition(" ")
        if postcode.isdigit() and rest:
            locality = f"{rest} {postcode}"
        return f"{street}, {locality}"[:300]
    return None


def charging_details(text):
    """What a Tesla charging invoice says -> {location, total}: where the charge was (the full address) and the Total
    Amount, which includes the GST (the table above it is before GST). Either is None when the text doesn't give it."""
    return {"location": _charging_location(text), "total": _amount(text or "", "max")}

"""A photo of an invoice is tidied before it becomes the saved PDF: cut to the paper, straightened and turned
the right way up. The pictures are drawn here: invented lines of text on a white sheet on a dark table."""
import base64
import io

import pytest
from PIL import Image, ImageDraw

from garagebooks import images, invoices, pagetidy, validation
from tests.test_app import ORIGIN
from tests.test_local import app_for, client, root  # noqa: F401 - fixtures

pytestmark = pytest.mark.usefixtures("admin")


def sheet(size=(600, 900)):
    """A sheet with ruled "lines of text"."""
    page = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(page)
    for y in range(80, size[1] - 80, 40):
        draw.rectangle((60, y, size[0] - 60, y + 12), fill="black")
    return page


def on_table(angle=0, table=(1200, 1600)):
    """The sheet lying on a dark table, `angle` degrees off square."""
    photo = Image.new("RGB", table, (60, 45, 35))
    paper = sheet().convert("RGBA").rotate(angle, expand=True, resample=Image.Resampling.BICUBIC)
    photo.paste(paper, ((table[0] - paper.width) // 2, (table[1] - paper.height) // 2), paper)
    return photo


def jpeg(picture):
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=95)
    return out.getvalue()


def saved(pdf):
    """The picture inside a PDF that images.to_pdf made."""
    start, end = pdf.index(b"\xff\xd8\xff"), pdf.rindex(b"\xff\xd9") + 2
    return Image.open(io.BytesIO(pdf[start:end])).convert("L")


def dark_share(picture):
    return sum(picture.histogram()[:100]) / (picture.width * picture.height)


@pytest.fixture(autouse=True)
def no_turn(monkeypatch):
    """Tesseract's detector, which says nothing unless a test sets it."""
    monkeypatch.setattr(invoices, "page_turn", lambda picture: None)


def test_the_table_around_the_paper_is_cut_off():
    page = saved(images.to_pdf(jpeg(on_table())))
    assert page.width == pytest.approx(600, abs=40) and page.height == pytest.approx(900, abs=40)


@pytest.mark.parametrize("angle", [pytest.param(5, id="anticlockwise"), pytest.param(-4, id="clockwise")])
def test_a_crooked_sheet_is_straightened(angle):
    page = saved(images.to_pdf(jpeg(on_table(angle))))
    # Square again: along the middle of a printed line it is dark nearly all the way across.
    middle = page.crop((page.width // 5, 0, page.width * 4 // 5, page.height))
    rows = middle.resize((1, page.height), Image.Resampling.BOX).tobytes()
    assert min(rows) < 25


def test_the_page_is_turned_as_tesseract_says(monkeypatch):
    monkeypatch.setattr(invoices, "page_turn", lambda picture: Image.Transpose.ROTATE_270)
    page = saved(images.to_pdf(jpeg(on_table())))
    assert page.width > page.height


@pytest.mark.parametrize("picture", [
    pytest.param(sheet(), id="paper-fills-the-frame"),
    pytest.param(Image.new("RGB", (600, 900), (60, 45, 35)), id="no-paper"),
])
def test_a_photo_with_nothing_to_tidy_is_kept_as_it_is(picture):
    data = jpeg(picture)
    assert data in images.to_pdf(data)


def test_as_taken_leaves_the_photo_alone():
    data = jpeg(on_table(5))
    assert data in validation.parse_invoice_upload("a.jpg", data, tidy=False)


@pytest.mark.parametrize(("out", "turn"), [
    pytest.param("Rotate: 90\nOrientation confidence: 6.1\n", Image.Transpose.ROTATE_270, id="sure"),
    pytest.param("Rotate: 90\nOrientation confidence: 0.4\n", None, id="unsure"),
    pytest.param("Rotate: 0\nOrientation confidence: 9.0\n", None, id="upright"),
    pytest.param("", None, id="no-tesseract"),
])
def test_only_a_confident_detector_turns_the_saved_page(monkeypatch, out, turn):
    monkeypatch.undo()
    monkeypatch.setattr(invoices, "_run", lambda cmd, timeout: out)
    assert invoices.page_turn(sheet()) == turn


@pytest.mark.parametrize(("as_taken", "tidied"), [pytest.param("", True, id="tidied"), pytest.param("1", False, id="as-taken")])
def test_prefill_shows_the_page_that_will_be_saved(client, monkeypatch, as_taken, tidied):
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: "")
    shown = []
    monkeypatch.setattr(invoices, "preview", lambda pdf: shown.append(pdf) or b"JPEG")
    data = jpeg(on_table())
    resp = client.post("/api/prefill", data={"invoice_file": (io.BytesIO(data), "a.jpg"), "photo_as_taken": as_taken},
                       headers=ORIGIN)
    assert resp.get_json()["preview"] == "data:image/jpeg;base64," + base64.b64encode(b"JPEG").decode()
    assert (data not in shown[0]) is tidied


def test_prefill_of_a_pdf_has_no_preview(client, monkeypatch):
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: "")
    resp = client.post("/api/prefill", data={"invoice_file": (io.BytesIO(b"%PDF-1.4\n%%EOF\n"), "a.pdf")}, headers=ORIGIN)
    assert resp.get_json()["preview"] is None


def test_a_sheet_on_its_side_and_crooked_is_turned_then_straightened(monkeypatch):
    """The lines can only be measured once they run across the page."""
    monkeypatch.setattr(invoices, "page_turn", lambda picture: Image.Transpose.ROTATE_270)
    page = saved(images.to_pdf(jpeg(on_table(95, table=(1600, 1600)))))
    assert page.height > page.width
    middle = page.crop((page.width // 5, 0, page.width * 4 // 5, page.height))
    assert min(middle.resize((1, page.height), Image.Resampling.BOX).tobytes()) < 25


def slanted(corners, table=(1200, 1600)):
    """A sheet seen at a slant: its corners (top left, top right, bottom right, bottom left) on the table,
    with ruled lines running between its two sides."""
    photo = Image.new("RGB", table, (60, 45, 35))
    draw = ImageDraw.Draw(photo)
    draw.polygon(corners, fill="white")
    top_left, top_right, bottom_right, bottom_left = corners

    def at(across, down):
        left = [a + (b - a) * down for a, b in zip(top_left, bottom_left, strict=True)]
        right = [a + (b - a) * down for a, b in zip(top_right, bottom_right, strict=True)]
        return tuple(a + (b - a) * across for a, b in zip(left, right, strict=True))

    for line in range(2, 19):
        y = line / 21
        draw.polygon([at(.1, y), at(.9, y), at(.9, y + .012), at(.1, y + .012)], fill="black")
    return photo


@pytest.mark.parametrize("corners", [
    pytest.param([(350, 250), (850, 250), (1050, 1350), (150, 1350)], id="leaning-away"),
    pytest.param([(200, 200), (950, 400), (950, 1200), (200, 1450)], id="from-one-side"),
    pytest.param([(260, 230), (930, 330), (1060, 1300), (140, 1420)], id="every-side-askew"),
])
def test_a_sheet_seen_at_a_slant_is_squared_up(corners):
    page = saved(images.to_pdf(jpeg(slanted(corners))))
    inset = 6
    for x in (inset, page.width - inset):
        for y in (inset, page.height - inset):
            assert page.getpixel((x, y)) > 200          # paper right into the corners, no table
    for left in (page.width // 5, page.width * 3 // 5):  # a line is level: dark on one row in either half
        part = page.crop((left, 0, left + page.width // 5, page.height))
        assert min(part.resize((1, page.height), Image.Resampling.BOX).tobytes()) < 25


def test_a_shape_that_is_not_four_sided_is_not_warped():
    """A hand or a second paper over the edge: better a plain crop than a page pulled out of shape."""
    photo = on_table()
    ImageDraw.Draw(photo).ellipse((750, 550, 1100, 1000), fill="white")
    assert pagetidy.paper_corners(photo) is None


WHOLE = "EXAMPLE FUEL\nDate: 05/01/2026\nPUMP 1\nUnleaded 91\n40.00 L @ $2.000/L\nTOTAL $80.00\n"


@pytest.mark.parametrize(("cut", "as_taken", "amount", "litres", "reads"), [
    pytest.param("EXAMPLE FUEL\nPUMP 1\nUnleaded 91\n", WHOLE, "80.00", "40.00", 2, id="gaps-filled"),
    pytest.param("EXAMPLE FUEL\nPUMP 1\nUnleaded 91\nTOTAL $90.00\n", WHOLE, "90.00", None, 2, id="totals-disagree"),
    pytest.param(WHOLE, "TOTAL $11.00\n", "80.00", "40.00", 1, id="nothing-missing"),
])
def test_prefill_reads_the_photo_as_taken_for_what_the_cut_page_lost(client, monkeypatch, cut, as_taken,
                                                                     amount, litres, reads):
    data = jpeg(on_table())
    seen = []
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: seen.append(pdf) or (as_taken if data in pdf else cut))
    monkeypatch.setattr(invoices, "reread_fuel", lambda pdf, text: "")
    monkeypatch.setattr(invoices, "preview", lambda pdf: b"JPEG")
    got = client.post("/api/prefill", data={"invoice_file": (io.BytesIO(data), "a.jpg")}, headers=ORIGIN).get_json()
    assert (got["amount"], got["litres"], len(seen)) == (amount, litres, reads)
    assert data not in seen[0]

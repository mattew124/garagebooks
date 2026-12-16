"""A photo as an invoice on the Add form: JPEG, PNG, WebP and HEIC become a one-page PDF at upload, so
everything after it (storage, OneDrive, reading) stays PDF-only.

The pictures are drawn here with Pillow: a few words of invented text on a white page.
"""
import io
import re

import pillow_heif
import pytest
from PIL import Image, ImageDraw

from garagebooks import images, invoices, validation
from tests.test_app import ORIGIN, form
from tests.test_local import app_for, choose, client, files, root, upload  # noqa: F401 - fixtures
from tests.test_validation import PDF

pillow_heif.register_heif_opener()
pytestmark = pytest.mark.usefixtures("admin")


def photo(fmt, size=(60, 40), mode="RGB", exif_orientation=None, **save):
    """A picture of `size` in `fmt`, as the bytes of a file."""
    page = Image.new(mode, size, "white" if mode == "RGB" else (255, 255, 255, 0))
    ImageDraw.Draw(page).text((4, 4), "Example Car Wash", fill="black")
    out = io.BytesIO()
    if exif_orientation:
        exif = Image.Exif()
        exif[0x0112] = exif_orientation
        save["exif"] = exif
    page.save(out, fmt, **save)
    return out.getvalue()


def pages(pdf):
    return len(re.findall(rb"/Type\s*/Page(?!s)", pdf))


def media_box(pdf):
    """-> (width, height) of the first page, in points."""
    m = re.search(rb"/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]", pdf)
    return float(m.group(1)), float(m.group(2))


FORMATS = [
    pytest.param(lambda: photo("JPEG"), "jpeg", id="jpeg"),
    pytest.param(lambda: photo("PNG"), "png", id="png"),
    pytest.param(lambda: photo("PNG", mode="RGBA"), "png", id="png-with-transparency"),
    pytest.param(lambda: photo("WEBP"), "webp", id="webp"),
    pytest.param(lambda: photo("HEIF"), "heic", id="heic"),
]


@pytest.mark.parametrize(("make", "kind"), FORMATS)
def test_each_kind_of_photo_becomes_a_one_page_pdf(make, kind):
    data = make()
    assert images.kind_of(data) == kind
    pdf = images.to_pdf(data)
    assert pdf.startswith(b"%PDF-") and pages(pdf) == 1


def test_a_jpeg_is_embedded_as_it_is_not_encoded_again():
    data = photo("JPEG")
    assert data in images.to_pdf(data)


@pytest.mark.parametrize(("orientation", "portrait"), [
    pytest.param(None, False, id="upright"),
    pytest.param(1, False, id="orientation-1"),
    pytest.param(6, True, id="turned-a-quarter-by-the-camera"),
    pytest.param(8, True, id="turned-the-other-way"),
])
def test_the_pages_shape_follows_the_cameras_orientation(orientation, portrait):
    width, height = media_box(images.to_pdf(photo("JPEG", size=(60, 40), exif_orientation=orientation)))
    assert (height > width) is portrait


def test_a_page_is_about_a4_whatever_the_pixels():
    """A phone photo has no dpi: left alone its page would be metres wide, and rendering it to read took ages."""
    width, height = media_box(images.to_pdf(photo("JPEG", size=(3000, 2000))))
    assert max(width, height) == pytest.approx(842, abs=2)


@pytest.mark.parametrize(("data", "kind"), [
    pytest.param(b"%PDF-1.4\n%%EOF\n", None, id="pdf"),
    pytest.param(b"hello", None, id="text"),
    pytest.param(b"\xff\xd8\xff\xe0 anything", "jpeg", id="jpeg-header"),
    pytest.param(b"RIFF\x00\x00\x00\x00WAVEfmt ", None, id="riff-that-is-not-webp"),
    pytest.param(b"\x00\x00\x00\x18ftypmp42\x00\x00", None, id="mp4-is-not-heic"),
    pytest.param(b"\x00\x00\x00\x18ftypheic\x00\x00", "heic", id="heic-header"),
])
def test_the_kind_is_read_from_the_first_bytes(data, kind):
    assert images.kind_of(data) == kind


@pytest.mark.parametrize(("name", "data"), [
    pytest.param("receipt.pdf", photo("PNG"), id="png-named-pdf"),
    pytest.param("receipt.jpg", photo("PNG"), id="png-named-jpg"),
    pytest.param("receipt", photo("WEBP"), id="no-extension"),
])
def test_a_photo_is_known_by_its_bytes_not_its_name(name, data):
    assert validation.parse_invoice_upload(name, data).startswith(b"%PDF-")


@pytest.mark.parametrize(("name", "data", "says"), [
    pytest.param("a.jpg", b"", "empty", id="empty"),
    pytest.param("a.jpg", b"hello", "PDF or a photo", id="not-an-image"),
    pytest.param("a.jpg", b"\xff\xd8\xff\xe0" + b"junk" * 20, "couldn't be read", id="broken-jpeg"),
    pytest.param("a.heic", b"\x00\x00\x00\x18ftypheic" + b"\x00" * 30, "couldn't be read", id="broken-heic"),
    pytest.param("a.jpg", b"\xff\xd8\xff" + b"0" * (validation.MAX_PDF_BYTES + 1), "too large", id="over-the-limit"),
])
def test_a_file_that_is_no_use_is_refused_in_words(name, data, says):
    with pytest.raises(ValueError, match=says):
        validation.parse_invoice_upload(name, data)


def test_a_decompression_bomb_is_refused_not_decoded(monkeypatch):
    """Pillow's limit stays on: a small file that unpacks into a huge picture is refused."""
    data = photo("PNG", size=(60, 40))
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    with pytest.raises(ValueError, match="too many pixels"):
        validation.parse_invoice_upload("a.png", data)


def test_a_pdf_is_passed_through_untouched():
    assert validation.parse_invoice_upload("a.pdf", PDF) == PDF
    assert validation.parse_invoice_upload(None, b"") is None


@pytest.mark.parametrize(("name", "pdf_name"), [
    pytest.param("IMG_0001.HEIC", "IMG_0001.pdf", id="heic"),
    pytest.param("Receipt.final.jpeg", "Receipt.final.pdf", id="dotted-stem"),
    pytest.param("scan.pdf", "scan.pdf", id="already-pdf"),
    pytest.param("noext", "noext.pdf", id="no-extension"),
    pytest.param(None, "invoice.pdf", id="none"),
])
def test_the_pdfs_name_ends_in_pdf(name, pdf_name):
    assert validation.pdf_name(name) == pdf_name


# ---- the Add form's two doors: reading it, and saving it ---------------------------------------------

def test_prefill_reads_a_photo_as_the_pdf_made_from_it(client, monkeypatch):
    seen = []
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: seen.append(pdf) or "Example Tyres Pty Ltd\nTOTAL $55.00\n")
    resp = client.post("/api/prefill", data={"invoice_file": (io.BytesIO(photo("JPEG")), "IMG_0001.JPG", "image/jpeg")},
                       headers=ORIGIN)
    assert resp.status_code == 200 and resp.get_json()["amount"] == "55.00"
    assert len(seen) == 1 and seen[0].startswith(b"%PDF-") and pages(seen[0]) == 1


def test_prefill_refuses_a_file_that_is_neither(client):
    resp = client.post("/api/prefill", data={"invoice_file": (io.BytesIO(b"hello"), "notes.txt")}, headers=ORIGIN)
    assert resp.status_code == 400 and "PDF or a photo" in resp.get_json()["error"]


@pytest.mark.parametrize(("make", "name"), [
    pytest.param(lambda: photo("JPEG"), "IMG_0001.JPG", id="jpeg"),
    pytest.param(lambda: photo("HEIF"), "IMG_0002.HEIC", id="heic"),
    pytest.param(lambda: photo("PNG"), "Screenshot.png", id="png"),
])
def test_saving_with_a_photo_stores_a_pdf(client, admin, root, make, name):
    choose(client)
    data = {**form(admin, invoice_url=""), "invoice_file": (io.BytesIO(make()), name, "image/jpeg")}
    assert client.post("/new", data=data, headers=ORIGIN).status_code == 303
    (stored,) = files(root)
    assert stored.endswith(".pdf")
    assert (root / stored).read_bytes().startswith(b"%PDF-")


def test_saving_with_a_pdf_still_works(client, admin, root):
    choose(client)
    assert upload(client, admin).status_code == 303 and len(files(root)) == 1


def test_prefill_with_no_file_says_the_upload_didnt_arrive(client):
    """A phone's upload that stalls reaches the app as a form with no file in it: say that, not "choose a file"."""
    resp = client.post("/api/prefill", data={"photo_as_taken": "1"}, headers=ORIGIN)
    assert resp.status_code == 400 and "didn't arrive" in resp.get_json()["error"]

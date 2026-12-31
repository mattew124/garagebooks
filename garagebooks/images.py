"""A photo of an invoice (JPEG, PNG, WebP or HEIC, as a phone takes it) as a one-page PDF.

The Add form's photo is first tidied (`_tidy`): cut to the paper, squared up, straightened and turned the right way up.

Done once, at upload, by `validation.parse_invoice_upload`: from there on the invoice is a PDF, so storage,
OneDrive and the reading of it never meet an image. The kind is told by the file's first bytes, never its name
or the browser's content type. Pillow's limit on a picture's size stays on.
"""
import io
import warnings

import img2pdf
import pillow_heif
from PIL import Image, ImageOps, UnidentifiedImageError

from .errors import UserError
from . import invoices, pagetidy

pillow_heif.register_heif_opener()

_HEIC_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}
_PILLOW_FORMAT = {"jpeg": "JPEG", "png": "PNG", "webp": "WEBP", "heic": "HEIF"}
_ORIENTATION = 0x0112
A4_LONG_SIDE_IN = 11.69
JPEG_QUALITY = 90
READING_SIDE = 1600         # the longest side of a photo sent to an AI to read: legible, and few tokens
READING_QUALITY = 85


class ImageRefused(UserError, ValueError):
    """The photo can't be used; the message is for the person who chose it."""


def kind_of(data):
    """'jpeg', 'png', 'webp' or 'heic' from a file's first bytes; None for anything else (a PDF too)."""
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[4:8] == b"ftyp" and data[8:12] in _HEIC_BRANDS:
        return "heic"
    return None


def to_pdf(data, tidy=True):
    """-> a one-page PDF of the picture, sized as A4 and turned upright as the camera says, and with `tidy`
    cut to the paper, straightened and turned as its text reads. A JPEG or a PNG that needs nothing done is
    embedded as it is, not encoded again. Raises ImageRefused."""
    kind = kind_of(data)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=[_PILLOW_FORMAT[kind]]) as picture:
                picture.load()
                tidied = _tidy(picture) if tidy else None
                if tidied is None:
                    embedded = _as_embedded(data, kind, picture)
                    width, height = _size(picture)
                else:
                    embedded = _as_jpeg(tidied)
                    width, height = tidied.size
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ImageRefused("That photo is too large (too many pixels). Choose a smaller one.") from None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise ImageRefused("That photo couldn't be read. Choose it again, or save it as a PDF.") from None
    dpi = min(600, max(150, max(width, height) / A4_LONG_SIDE_IN))
    layout = img2pdf.get_fixed_dpi_layout_fun((dpi, dpi))
    try:
        return img2pdf.convert(embedded, layout_fun=layout)
    except (img2pdf.ImageOpenError, ValueError):
        raise ImageRefused("That photo couldn't be read. Choose it again, or save it as a PDF.") from None


def for_reading(data):
    """-> the photo as a JPEG for an AI to read: upright as the camera says, on white, and no longer than
    READING_SIDE on its longest side (never enlarged). Raises ImageRefused."""
    kind = kind_of(data)
    if kind is None:
        raise ImageRefused("That isn't a photo.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=[_PILLOW_FORMAT[kind]]) as picture:
                picture.load()
                upright = _on_white(ImageOps.exif_transpose(picture))
    except (Image.DecompressionBombError, Image.DecompressionBombWarning, UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise ImageRefused("That photo couldn't be read.") from None
    upright.thumbnail((READING_SIDE, READING_SIDE))
    out = io.BytesIO()
    upright.save(out, "JPEG", quality=READING_QUALITY)
    return out.getvalue()


def _size(picture):
    """The width and height once upright."""
    width, height = picture.size
    return (height, width) if picture.getexif().get(_ORIENTATION, 1) in (5, 6, 7, 8) else (width, height)


def _as_embedded(data, kind, picture):
    """The bytes to put in the PDF: the file itself when it is a plain upright JPEG, or a PNG without
    transparency; otherwise the picture turned upright, on white, as a JPEG."""
    upright = picture.getexif().get(_ORIENTATION, 1) == 1
    if upright and kind in ("jpeg", "png") and picture.mode in ("RGB", "L"):
        return data
    return _as_jpeg(_on_white(ImageOps.exif_transpose(picture)))


def _as_jpeg(picture):
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=JPEG_QUALITY)
    return out.getvalue()


def _tidy(picture):
    """-> the page cut out, straightened and turned the right way, or None when it needs none of that."""
    page = _on_white(ImageOps.exif_transpose(picture))
    corners = pagetidy.paper_corners(page)
    if corners and pagetidy.keystone(corners) < pagetidy.KEYSTONE:
        corners = None      # a rectangle: cut to it and straighten by its text, don't warp its crooked edges
    if corners:
        page = pagetidy.flatten(page, corners)

    def find():
        # A flattened page is all paper: looking again could only cut into it.
        return None if corners else pagetidy.paper_box(page)

    box = find()
    # Turned before it is straightened: the lines of text can only be measured once they run across the page.
    turn = invoices.page_turn(page.crop(box) if box else page)
    if turn is not None:
        page = page.transpose(turn)
        box = find()
    angle = pagetidy.skew(page.crop(box) if box else page)
    if angle:
        # The whole photo is turned, then the paper found again, so no wedge of table is left in the corners.
        page = page.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True,
                           fillcolor="black" if box else "white")
        box = find()
    if box:
        page = page.crop(box)
    return page if corners or box or angle or turn is not None else None


def _on_white(picture):
    """RGB, with any transparency laid over white (a JPEG has none to keep)."""
    rgba = picture.convert("RGBA")
    page = Image.new("RGB", rgba.size, "white")
    page.paste(rgba, mask=rgba.getchannel("A"))
    return page

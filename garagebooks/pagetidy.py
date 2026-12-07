"""Tidies a photo of a page, with Pillow alone: finds the sheet of paper on its background and measures how far
off square its lines of text are. It only ever says no when unsure: a wrong cut loses part of an invoice."""
from PIL import Image, ImageChops

SEARCH_SIDE = 400          # the paper is looked for in a small copy
SKEW_SIDE = 600
MAX_SKEW = 10              # degrees
MIN_SKEW = 0.75
MARGIN = 0.005


def paper_box(picture):
    """-> (left, top, right, bottom) of a light sheet on a darker background, or None when there is no clear one
    or it already fills the frame."""
    small = picture.convert("L")
    small.thumbnail((SEARCH_SIDE, SEARCH_SIDE))
    width, height = small.size
    pixels = small.tobytes()
    cut = _threshold(small)
    light, dark = [p for p in pixels if p > cut], [p for p in pixels if p <= cut]
    if not light or not dark or sum(light) / len(light) - sum(dark) / len(dark) < 50:
        return None
    area, left, top, right, bottom = _largest_light(pixels, width, height, cut)
    box_area = (right - left) * (bottom - top)
    if area < 0.12 * width * height or box_area > 0.92 * width * height or area < 0.6 * box_area:
        return None
    scale_x, scale_y = picture.width / width, picture.height / height
    pad_x, pad_y = picture.width * MARGIN, picture.height * MARGIN
    return (max(0, int(left * scale_x - pad_x)), max(0, int(top * scale_y - pad_y)),
            min(picture.width, int(right * scale_x + pad_x)), min(picture.height, int(bottom * scale_y + pad_y)))


def skew(picture):
    """-> the degrees (anticlockwise) to turn the picture so its lines of text lie level; 0.0 when unsure."""
    grey = picture.convert("L")
    # The edges are left out: the shadow and background there would be measured instead of the text.
    inset_x, inset_y = grey.width // 12, grey.height // 12
    grey = grey.crop((inset_x, inset_y, grey.width - inset_x, grey.height - inset_y))
    grey.thumbnail((SKEW_SIDE, SKEW_SIDE))
    cut = _threshold(grey)
    ink = grey.point(lambda p: 255 if p < cut else 0)
    scores = {step / 2: _lines_score(ink, step / 2) for step in range(-2 * MAX_SKEW, 2 * MAX_SKEW + 1)}
    best = max(scores, key=scores.get)
    return best if abs(best) >= MIN_SKEW and scores[best] > 1.15 * scores[0.0] else 0.0


def _lines_score(ink, angle):
    """How sharply the rows of ink stand apart once turned: highest when the lines are level."""
    turned = ink.rotate(angle, resample=Image.Resampling.BILINEAR) if angle else ink
    rows = turned.resize((1, turned.height), Image.Resampling.BOX)
    return sum(p * p for p in ImageChops.difference(rows, ImageChops.offset(rows, 0, 1)).tobytes())


def _threshold(grey):
    """Otsu's split of a greyscale picture into dark and light."""
    histogram = grey.histogram()
    total = sum(histogram)
    all_sum = sum(i * n for i, n in enumerate(histogram))
    below = below_sum = 0
    best, cut = 0.0, 127
    for level, count in enumerate(histogram):
        below += count
        below_sum += level * count
        if not below or below == total:
            continue
        gap = below_sum / below - (all_sum - below_sum) / (total - below)
        spread = below * (total - below) * gap * gap
        if spread > best:
            best, cut = spread, level
    return cut


def _largest_light(pixels, width, height, cut):
    """-> (pixels, left, top, right, bottom) of the biggest joined-up light area."""
    seen = bytearray(len(pixels))
    best = (0, 0, 0, 0, 0)
    for start, value in enumerate(pixels):
        if value <= cut or seen[start]:
            continue
        seen[start] = 1
        stack, area = [start], 0
        left, top, right, bottom = width, height, 0, 0
        while stack:
            at = stack.pop()
            y, x = divmod(at, width)
            area += 1
            left, top, right, bottom = min(left, x), min(top, y), max(right, x + 1), max(bottom, y + 1)
            for near, inside in ((at - 1, x > 0), (at + 1, x < width - 1), (at - width, y > 0), (at + width, y < height - 1)):
                if inside and not seen[near] and pixels[near] > cut:
                    seen[near] = 1
                    stack.append(near)
        if area > best[0]:
            best = (area, left, top, right, bottom)
    return best

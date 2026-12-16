"""Tidies a photo of a page, with Pillow alone: finds the sheet of paper on its background, squares up one seen at
a slant, and measures how far off level its lines of text are. It only ever says no when unsure: a wrong cut loses part of an invoice."""
import math

from PIL import Image, ImageChops

SEARCH_SIDE = 400          # the paper is looked for in a small copy
SKEW_SIDE = 600
MAX_SKEW = 10              # degrees
MIN_SKEW = 0.75
MARGIN = 0.005
FOUR_SIDED = 0.95          # how much of the paper's outline its four corners must cover
KEYSTONE = 4               # degrees: opposite edges closer to parallel than this are a rectangle, not a slanted view


def paper_box(picture):
    """-> (left, top, right, bottom) of a light sheet on a darker background, or None when there is no clear one
    or it already fills the frame."""
    paper = _find_paper(picture)
    if paper is None:
        return None
    area, scale_x, scale_y = paper
    xs, ys = [x for x, _ in area], [y for _, y in area]
    pad_x, pad_y = picture.width * MARGIN, picture.height * MARGIN
    return (max(0, int(min(xs) * scale_x - pad_x)), max(0, int(min(ys) * scale_y - pad_y)),
            min(picture.width, int(max(xs) * scale_x + pad_x)), min(picture.height, int(max(ys) * scale_y + pad_y)))


def paper_corners(picture):
    """-> the sheet's corners (top left, top right, bottom right, bottom left), or None when there is no clear
    sheet or its outline isn't four-sided."""
    paper = _find_paper(picture)
    if paper is None:
        return None
    outline, scale_x, scale_y = paper
    corners = [min(outline, key=lambda p: p[0] + p[1]), max(outline, key=lambda p: p[0] - p[1]),
               max(outline, key=lambda p: p[0] + p[1]), min(outline, key=lambda p: p[0] - p[1])]
    if _area(corners) < FOUR_SIDED * _area(_hull(outline)):
        return None
    # Pulled in by a pixel of the small copy, so no sliver of table is left along an edge.
    middle_x, middle_y = sum(x for x, _ in corners) / 4, sum(y for _, y in corners) / 4
    return [((x + (1 if x < middle_x else -1)) * scale_x, (y + (1 if y < middle_y else -1)) * scale_y)
            for x, y in corners]


def keystone(corners):
    """-> degrees by which the sheet's opposite edges lean apart (the larger of top against bottom, left against
    right): about 0 for a rectangle however it is turned, large for a sheet photographed at a slant. A receipt's torn
    or cut edges are slightly off parallel too, and squaring those up would tilt the printed lines."""
    top_left, top_right, bottom_right, bottom_left = corners

    def heading(start, end):
        return math.degrees(math.atan2(end[1] - start[1], end[0] - start[0]))

    return max(abs(heading(top_left, top_right) - heading(bottom_left, bottom_right)),
               abs(heading(top_left, bottom_left) - heading(top_right, bottom_right)))


def flatten(picture, corners):
    """-> the four-cornered sheet as a rectangle, as if photographed square on."""
    top_left, top_right, bottom_right, bottom_left = corners
    width = round(max(math.dist(top_left, top_right), math.dist(bottom_left, bottom_right)))
    height = round(max(math.dist(top_left, bottom_left), math.dist(top_right, bottom_right)))
    flat = [(0, 0), (width, 0), (width, height), (0, height)]
    return picture.transform((width, height), Image.Transform.PERSPECTIVE, _perspective(flat, corners),
                             resample=Image.Resampling.BICUBIC)


def _perspective(flat, corners):
    """The eight numbers Pillow wants: where in the photo each point of the flat page comes from."""
    rows = []
    for (x, y), (u, v) in zip(flat, corners, strict=True):
        rows.append([x, y, 1, 0, 0, 0, -u * x, -u * y, u])
        rows.append([0, 0, 0, x, y, 1, -v * x, -v * y, v])
    # Gauss-Jordan elimination: eight equations, eight unknowns.
    for col in range(8):
        pivot = max(range(col, 8), key=lambda r: abs(rows[r][col]))
        rows[col], rows[pivot] = rows[pivot], rows[col]
        for r in range(8):
            if r != col:
                factor = rows[r][col] / rows[col][col]
                rows[r] = [a - factor * b for a, b in zip(rows[r], rows[col], strict=True)]
    return [rows[i][8] / rows[i][i] for i in range(8)]


def _find_paper(picture):
    """-> (the sheet's leftmost and rightmost point on each row of a small copy, and the scales back to the
    picture), or None."""
    small = picture.convert("L")
    small.thumbnail((SEARCH_SIDE, SEARCH_SIDE))
    width, height = small.size
    pixels = small.tobytes()
    cut = _threshold(small)
    light, dark = [p for p in pixels if p > cut], [p for p in pixels if p <= cut]
    if not light or not dark or sum(light) / len(light) - sum(dark) / len(dark) < 50:
        return None
    area, rows = _largest_light(pixels, width, height, cut)
    outline = [(x, y) for y, (left, right) in rows.items() for x in (left, right + 1)]
    xs = [x for x, _ in outline]
    box_area = (max(xs) - min(xs)) * len(rows)
    if area < 0.12 * width * height or box_area > 0.92 * width * height or area < 0.5 * box_area:
        return None
    return outline, picture.width / width, picture.height / height


def _hull(points):
    """The convex outline round the points (Andrew's monotone chain)."""
    def half(ordered):
        chain = []
        for p in ordered:
            while len(chain) > 1 and ((chain[-1][0] - chain[-2][0]) * (p[1] - chain[-2][1])
                                      <= (chain[-1][1] - chain[-2][1]) * (p[0] - chain[-2][0])):
                chain.pop()
            chain.append(p)
        return chain[:-1]
    ordered = sorted(set(points))
    return half(ordered) + half(ordered[::-1])


def _area(corners):
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(corners, corners[1:] + corners[:1], strict=True))) / 2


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
    """-> (pixels, {row: (leftmost, rightmost)}) of the biggest joined-up light area."""
    seen = bytearray(len(pixels))
    best = (0, {})
    for start, value in enumerate(pixels):
        if value <= cut or seen[start]:
            continue
        seen[start] = 1
        stack, area, rows = [start], 0, {}
        while stack:
            at = stack.pop()
            y, x = divmod(at, width)
            area += 1
            left, right = rows.get(y, (x, x))
            rows[y] = (min(left, x), max(right, x))
            for near, inside in ((at - 1, x > 0), (at + 1, x < width - 1), (at - width, y > 0), (at + width, y < height - 1)):
                if inside and not seen[near] and pixels[near] > cut:
                    seen[near] = 1
                    stack.append(near)
        if area > best[0]:
            best = (area, rows)
    return best

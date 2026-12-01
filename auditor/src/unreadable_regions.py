"""Recover the visible context of a mask without attempting to read hidden text."""
import io

from review_identifier_boxes import pixels


def mask_row(image, box):
    """Find a single solid, neutral mask and nearby printed ink on its left."""
    if box is None:
        return None
    width, height = image.size
    left, top, right, bottom = pixels(box, width, height)
    cx, cy = (left + right) // 2, (top + bottom) // 2
    rgb = image.convert("RGB")
    tone = rgb.getpixel((cx, cy))
    if not 70 <= min(tone) <= max(tone) <= 205 or max(tone) - min(tone) > 24:
        return None
    gray = rgb.convert("L")
    at = gray.load()
    shade = at[cx, cy]

    def extent(center, limit, at_position, step):
        position = center
        while position != limit and abs(at_position(position + step) - shade) <= 4:
            position += step
        return position

    # Refuse a field hint centered on a large background, or off the mark.
    x0 = extent(cx, max(0, left - (right-left)//2), lambda x: at[x, cy], -1)
    x1 = extent(cx, min(width-1, right + (right-left)//2), lambda x: at[x, cy], 1) + 1
    y0 = extent(cy, max(0, top - (bottom-top)//2), lambda y: at[cx, y], -1)
    y1 = extent(cy, min(height-1, bottom + (bottom-top)//2), lambda y: at[cx, y], 1) + 1
    mask_width, mask_height = x1-x0, y1-y0
    if (not 6 <= mask_height <= height/8 or not mask_height*1.5 <= mask_width <= width/2
            or not .6 <= (right-left)/mask_width <= 1.6
            or not .6 <= (bottom-top)/mask_height <= 1.6
            or min(x0, y0, width-x1, height-y1) == 0):
        return None
    mask = gray.crop((x0, y0, x1, y1)).histogram()
    if sum(mask[shade-4:shade+5]) < .97*mask_width*mask_height:
        return None

    # The local band is defined by this mask, so different layouts and line
    # spacings are handled without extending to the preceding or following row.
    padding = max(2, mask_height//6)
    band_top, band_bottom = max(0,y0-padding), min(height,y1+padding)
    start = max(0, x0-6*mask_height)
    threshold = shade-30
    ink = {}
    for x in range(start, x0):
        occupied = [y for y in range(band_top, band_bottom) if at[x,y] <= threshold]
        # A stroke spanning the band is a border rather than same-line print.
        if 2 <= len(occupied) < .8*(band_bottom-band_top):
            ink[x] = occupied
    if not ink or x0-max(ink) > mask_height:
        return None
    columns = []
    previous = max(ink)
    for x in reversed(ink):
        if previous-x > max(3, mask_height*3//5):
            break
        columns.append(x)
        previous = x
    text_left, text_right = min(columns), max(columns)+1
    text_top = min(ink[x][0] for x in columns)
    text_bottom = max(ink[x][-1] for x in columns)+1
    if (not .6*mask_height <= text_right-text_left <= 5*mask_height
            or not .4*mask_height <= text_bottom-text_top <= 1.15*mask_height
            or text_top <= band_top or text_bottom >= band_bottom
            or abs((text_top+text_bottom)-(y0+y1)) > .6*mask_height):
        return None
    inset = max(2, mask_height//10)
    return (max(0,text_left-inset), max(0,min(y0,text_top)-inset),
            min(width,x1+inset), min(height,max(y1,text_bottom)+inset))


def refine_unreadable(raw, box, other_boxes):
    """Return a local evidence box only when the adjacent context is unambiguous."""
    if raw is None or box is None:
        return None, "source_page_only"
    try:
        from PIL import Image
    except ImportError:
        return None, "image_unavailable"
    try:
        with Image.open(io.BytesIO(raw)) as image:
            width, height = image.size
            bounds = mask_row(image, box) if width*height <= 25_000_000 else None
    except (OSError, ValueError, Image.DecompressionBombError):
        return None, "image_unavailable"
    if bounds is None:
        return None, "mask_row_unconfirmed"
    left, top, right, bottom = bounds
    for other in other_boxes:
        x0, y0, x1, y1 = pixels(other, width, height)
        if min(right,x1) > max(left,x0) and min(bottom,y1) > max(top,y0):
            return None, "adjacent_field_overlap"
    return [left/width, top/height, right/width, bottom/height], "mask_row"

# SPDX-License-Identifier: GPL-3.0-or-later
"""Read projections and generate inspection images. Never write into a document."""
import base64
import hashlib
import re
from .qt import QImage, QBuffer, QIODevice, Qt
from .motor import check, integer

RGBA = QImage.Format.Format_RGBA8888
ARGB = QImage.Format.Format_ARGB32
SMOOTH = Qt.TransformationMode.SmoothTransformation
NEAREST = Qt.TransformationMode.FastTransformation
KEEP = Qt.AspectRatioMode.KeepAspectRatio


def pixels(image):
    rgba = image.convertToFormat(RGBA)
    return bytes(rgba.constBits().asstring(rgba.width()*rgba.height()*4))


def png(image):
    buffer = QBuffer()
    check(buffer.open(QIODevice.OpenModeFlag.WriteOnly) and image.save(buffer, "PNG"),
          "Cannot encode PNG")
    return base64.b64encode(bytes(buffer.data())).decode("ascii")


def render(doc, node, box, limit):
    integer(limit, 1, 2048)
    x, y, w, h = box
    if node is None:
        image = doc.projection(x, y, w, h)
    else:
        check(node.colorModel() == "RGBA" and node.colorDepth() == "U8",
              "Layer inspection requires RGBA U8")
        raw = bytes(node.projectionPixelData(x, y, w, h))
        check(len(raw) == w*h*4, "No layer projection")
        # Krita RGBA U8 stores BGRA on little-endian hosts.
        image = QImage(raw, w, h, w*4, ARGB).copy()
    check(not image.isNull() and (image.width(), image.height()) == (w, h),
          "Unexpected projection dimensions")
    if limit != max(w, h):
        image = image.scaled(limit, limit, KEEP, NEAREST if limit > max(w, h) else SMOOTH)
    check(not image.isNull(), "Empty preview")
    return image


def analyze(image):
    """Bound CPU cost on the UI thread. Composite transparent pixels over white."""
    if max(image.width(), image.height()) > 192:
        image = image.scaled(192, 192, KEEP, SMOOTH)
    b = pixels(image)
    w, h = image.width(), image.height()
    lum, bins, palette = [], [0]*16, {}
    for i in range(0, len(b), 4):
        r, g, blue, a = b[i:i+4]
        v = (54*r + 183*g + 19*blue) >> 8
        value = 255-(255-v)*a//255
        lum.append(value)
        bins[value//16] += 1
        if a >= 128:
            key = "#%02x%02x%02x" % tuple((c//32)*32+16 for c in (r, g, blue))
            palette[key] = palette.get(key, 0)+1
    error = sum(abs(v-lum[(i//w+1)*w-1-i%w]) for i, v in enumerate(lum))
    return dict(sample=[w, h], mean_luma=round(sum(lum)/len(lum), 2), histogram=bins,
                mirror_mae=round(error/len(lum), 2),
                palette=sorted(palette, key=palette.get, reverse=True)[:8])


def inspect(image, mode, old=None):
    raw = pixels(image)
    w, h = image.width(), image.height()
    info = dict(size=[w, h], sha256=hashlib.sha256(raw).hexdigest())
    if mode == "stats":
        info.update(analyze(image))
    elif mode == "mirror":
        image = image.mirrored(True, False)
    elif mode == "gray":
        image = image.convertToFormat(QImage.Format.Format_Grayscale8)
    elif mode in ("red", "green", "blue", "alpha"):
        channel = ("red", "green", "blue", "alpha").index(mode)
        image = QImage(raw[channel::4], w, h, w, QImage.Format.Format_Grayscale8).copy()
    elif mode in ("diff", "edges"):
        check(max(w, h) <= 512, "Use limit <= 512 for edges/diff")
        out = bytearray(w*h)
        if mode == "diff":
            check(old is not None and len(old) == len(raw), "Take a matching baseline first")
            for i in range(len(out)):
                k = i*4
                out[i] = max(abs(raw[j]-old[j]) for j in range(k, k+4))
            info["changed_pixels"] = len(out)-out.count(0)
        else:
            gray = image.convertToFormat(QImage.Format.Format_Grayscale8)
            stride = gray.bytesPerLine()
            data = gray.constBits().asstring(stride*h)
            for y in range(h-1):
                for x in range(w-1):
                    i = y*stride+x
                    out[y*w+x] = min(255, abs(data[i]-data[i+1])+abs(data[i]-data[i+stride]))
        image = QImage(bytes(out), w, h, w, QImage.Format.Format_Grayscale8).copy()
    else:
        check(mode in ("color", "baseline"), "Unknown preview mode")
    info["png"] = png(image)
    return info, raw

def locate(image, target, tolerance):
    """Report a preview-space bounding box, excluding mostly transparent pixels."""
    check(isinstance(target, str) and re.fullmatch("#[0-9a-fA-F]{6}", target), "Use #RRGGBB")
    integer(tolerance, 0, 255)
    w, h = image.width(), image.height()
    check(max(w, h) <= 512, "Use limit <= 512 for locate")
    r, g, b = bytes.fromhex(target[1:])
    raw = pixels(image)
    mask = bytearray(w*h)
    left, top, right, bottom = w, h, -1, -1
    for i in range(len(mask)):
        j = i*4
        if raw[j+3] >= 128 and max(abs(raw[j]-r), abs(raw[j+1]-g), abs(raw[j+2]-b)) <= tolerance:
            mask[i] = 255
            y, x = divmod(i, w)
            left, top = min(left, x), min(top, y)
            right, bottom = max(right, x), max(bottom, y)
    bounds = None if right < 0 else [left, top, right-left+1, bottom-top+1]
    result = QImage(bytes(mask), w, h, w, QImage.Format.Format_Grayscale8).copy()
    return dict(png=png(result), size=[w, h], matches=mask.count(255),
                preview_bounds=bounds), raw

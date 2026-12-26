# SPDX-License-Identifier: GPL-3.0-or-later
"""Compile compact gestures to pen samples. No Qt or raster drawing here."""
from math import atan2, ceil, degrees, hypot, isfinite
from random import Random
import re


def check(ok, message):
    if not ok:
        raise ValueError(message)


def number(n, lo, hi):
    check(type(n) in (float, int) and lo <= n <= hi and isfinite(n),
          f"Expected a number in [{lo}, {hi}]")
    return n


def integer(n, lo, hi):
    check(type(n) is int, "Expected integer")
    return number(n, lo, hi)


def label(s, limit=96):
    check(isinstance(s, str) and 0 < len(s) <= limit and s.isprintable(), "Invalid name")
    return s


def fields(obj, allowed):
    check(isinstance(obj, dict), "Expected an object")
    extra = set(obj) - set(allowed.split())
    check(not extra, f"Unknown keys: {sorted(extra)}")


def rect(box, w, h):
    check(isinstance(box, list) and len(box) == 4, "Expected [x,y,width,height]")
    x, y, a, b = [integer(i, 0, max(w, h)) for i in box]
    check(a and b and x+a <= w and y+b <= h, "Region outside document")
    return [x, y, a, b]


def measure(points):
    check(isinstance(points, list) and 2 <= len(points) <= 1024, "Need 2..1024 points")
    for p in points:
        check(isinstance(p, list) and len(p) == 2, "Expected [x,y]")
        for v in p:
            number(v, -100000, 100000)
    segments = []
    for (x, y), (a, b) in zip(points, points[1:]):
        segments.append(dict(length=hypot(a-x, b-y), angle=degrees(atan2(b-y, a-x))))
    return dict(segments=segments, length=sum(s["length"] for s in segments))


def curve(points, smooth, step):
    """Cubic Hermite interpolation with tangents capped at short corners."""
    yield points[0]
    for i, (a, b) in enumerate(zip(points, points[1:])):
        p, q = points[max(0, i-1)], points[min(len(points)-1, i+2)]
        length = hypot(b[0]-a[0], b[1]-a[1])
        if length == 0:
            yield b
            continue
        left = length / (length + hypot(a[0]-p[0], a[1]-p[1]))
        right = length / (length + hypot(b[0]-q[0], b[1]-q[1]))
        count = max(1, ceil(length/step))
        for k in range(1, count+1):
            t = k/count
            u = 1-t
            xy = []
            for j in (0, 1):
                line = u*a[j]+t*b[j]
                cubic = (u*u*(1+2*t)*a[j] + t*t*(1+2*u)*b[j]
                         + u*u*t*left*(b[j]-p[j]) - u*t*t*right*(q[j]-a[j]))
                xy.append(line + smooth*(cubic-line))
            yield (*xy, *(u*x+t*y for x, y in zip(a[2:], b[2:])))


def compile_batch(items, w, h, presets, dynamic):
    check(isinstance(items, list) and 1 <= len(items) <= 256, "Need 1..256 gestures")
    result, total, distance = [], 0, 0
    for g in items:
        fields(g, "points preset size color opacity flow erase smooth step taper duration "
                  "count offset jitter seed end_offset")
        check(all(k in g for k in ("points", "preset", "size")), "Need points, preset and size")
        raw = g["points"]
        check(isinstance(raw, list) and 2 <= len(raw) <= 2048, "Need 2..2048 control points")
        name = label(g["preset"], 256)
        check(name in presets, f"Unknown preset: {name}")
        color = g.get("color", "#202020")
        check(isinstance(color, str) and re.fullmatch("#[0-9a-fA-F]{6}", color), "Use #RRGGBB")
        erase = g.get("erase", False)
        check(type(erase) is bool, "erase must be boolean")
        style = (name, number(g["size"], 0.1, 1024), color,
                 number(g.get("opacity", 1), 0, 1), number(g.get("flow", 1), 0, 1), erase)
        step = number(g.get("step", 4), 0.5, 256)
        smooth = number(g.get("smooth", 0.85), 0, 1)
        taper = number(g.get("taper", 0), 0, 0.5)
        duration = number(g.get("duration", 400), 1, 60000)
        n = integer(g.get("count", 1), 1, 256)
        check(len(result)+n <= 256, "Max 256 strokes per batch")
        start = g.get("offset", [0, 0])
        end = g.get("end_offset", start)
        for v in (start, end):
            check(isinstance(v, list) and len(v) == 2, "Use offset [dx,dy]")
            for x in v:
                number(x, -16384, 16384)
        rng = Random(integer(g.get("seed", 0), 0, 2**32-1))
        jitter = number(g.get("jitter", 0), 0, 128)
        points = []
        for p in raw:
            check(isinstance(p, list) and 2 <= len(p) <= 7, "Use [x,y,p,xt,yt,rotation,speed]")
            if not dynamic:
                check(len(p) == 2 and not taper and "duration" not in g,
                      "This build only supports constant-pressure paths")
            x, y, pressure, xt, yt, rot, speed = p + [1, 0, 0, 0, 0.5][len(p)-2:]
            number(x, 0, w-1)
            number(y, 0, h-1)
            for v in (pressure, xt, yt, speed):
                number(v, 0, 1)
            points.append((x, y, pressure, xt, yt, number(rot, -360, 360), speed))
        for i in range(n):
            controls = []
            for j, p in enumerate(points):
                t = j/(len(points)-1)
                xy = [p[k]+i*((1-t)*start[k]+t*end[k])+rng.uniform(-jitter, jitter)
                      for k in (0, 1)]
                controls.append((*xy, *p[2:]))
            samples, lengths = [], []
            for p in curve(controls, smooth, step):
                check(0 <= p[0] < w and 0 <= p[1] < h, "Stroke leaves canvas, reduce smooth/offset")
                total += 1
                check(total <= 60000 and len(samples) < 8192, "Sample budget exceeded")
                length = 0 if not samples else hypot(p[0]-samples[-1][0], p[1]-samples[-1][1])
                distance += length
                check(distance <= 250000, "Path length budget exceeded")
                lengths.append((lengths[-1] if lengths else 0)+length)
                samples.append(p)
            check(lengths[-1] > 0, "Empty stroke")
            check(not taper or len(samples) >= 3, "Reduce step to support taper")
            pen = []
            for (x, y, pressure, xt, yt, rot, speed), length in zip(samples, lengths):
                t = length/lengths[-1]
                fade = min(1, t/taper, (1-t)/taper) if taper else 1
                pen.append((x, y, pressure*fade, xt, yt, rot, 0.0, duration*t, speed))
            result.append((style, pen))
    return result

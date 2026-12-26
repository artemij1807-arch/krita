# SPDX-License-Identifier: GPL-3.0-or-later
"""All calls into libkis run on the GUI thread, in bounded batches."""
import json
import secrets
import sys
import time
from pathlib import Path
import krita
from .qt import QByteArray, QColor, QPointF, QPainterPath, QUuid
from .motor import check, compile_batch, fields, integer, label, measure, rect
from . import vision

META = "cortex-regions-v1"
BLENDS = {"normal", "multiply", "screen", "overlay", "addition", "darken", "lighten"}


def uid(node):
    return node.uniqueId().toString()


def layers(node):
    for child in node.childNodes():
        yield child
        yield from layers(child)


def flush(doc):
    doc.waitForDone()
    doc.refreshProjection()
    doc.waitForDone()


def capabilities():
    node = krita.Node
    if hasattr(node, "paintPolylineStroke") and hasattr(krita, "StrokePoint"):
        return "pen"
    return "path" if hasattr(node, "paintPath") else "none"


def read_regions(doc):
    # Treat annotations from opened documents as untrusted data.
    try:
        data = bytes(doc.annotation(META))
        if not data or len(data) > 65536:
            return {}
        regions = json.loads(data)
        check(isinstance(regions, dict) and len(regions) <= 128, "Bad regions")
        out = {}
        for key, entry in regions.items():
            fields(entry, "box note")
            note = entry.get("note", "")
            out[label(key)] = dict(box=rect(entry["box"], doc.width(), doc.height()),
                                   note=label(note, 256) if note != "" else "")
        return out
    except (ValueError, KeyError, TypeError, RecursionError):
        return {}


class Canvas:
    def __init__(self, doc, output):
        self.doc = doc
        self.id = secrets.token_hex(8)
        self.rev = 0
        self.regions = read_regions(doc)
        self.owned = set()
        self.drafts = set()
        self.baseline = None
        self.output = output/self.id
        self.output.mkdir(mode=0o700)
        self.recording = False
        self.frames = 0

    def info(self):
        return dict(doc=self.id, rev=self.rev, width=self.doc.width(), height=self.doc.height(),
                    recording=self.recording, frames=self.frames)

    def state(self):
        doc = self.doc
        doc.waitForDone()
        return dict(self.info(), regions=self.regions, profile=doc.colorProfile(),
                    layers=[dict(id=uid(n), name=n.name(), kind=n.type(), visible=n.visible(),
                                 opacity=n.opacity(), locked=n.locked(), blend=n.blendingMode(),
                                 writable=uid(n) in self.owned, draft=uid(n) in self.drafts)
                            for n in layers(doc.rootNode())])

    def add(self, name, draft):
        check(type(draft) is bool, "draft must be boolean")
        node = self.doc.createNode(label(name), "paintlayer")
        check(node and self.doc.rootNode().addChildNode(node, None), "Layer creation failed")
        self.owned.add(uid(node))
        if draft:
            self.drafts.add(uid(node))
        self.doc.setActiveNode(node)
        flush(self.doc)
        return uid(node)

    def node(self, key, write=False):
        check(isinstance(key, str), "Expected layer UUID")
        node = self.doc.nodeByUniqueID(QUuid(key))
        check(node and uid(node) == key, "Layer not found")
        if write:
            check(key in self.owned and node.type() == "paintlayer" and not node.locked(),
                  "Only unlocked paint layers created by this session are writable")
        return node

    def preview(self, args):
        fields(args, "region limit layer mode target tolerance")
        doc = self.doc
        area = args.get("region", [0, 0, doc.width(), doc.height()])
        if isinstance(area, str):
            area = self.regions[area]["box"]
        box = rect(area, doc.width(), doc.height())
        limit = args.get("limit", 512)
        mode = args.get("mode", "color")
        node = self.node(args["layer"]) if "layer" in args else None
        if node:
            check(sys.byteorder == "little", "Layer bytes require little-endian")
        key = (args.get("layer"), box, limit)
        if mode in ("baseline", "diff"):
            integer(limit, 1, 512)
        old = self.baseline[1] if self.baseline and self.baseline[0] == key else None
        flush(doc)
        image = vision.render(doc, node, box, limit)
        if mode == "locate":
            result, raw = vision.locate(image, args["target"], args.get("tolerance", 24))
        else:
            fields(args, "region limit layer mode")
            result, raw = vision.inspect(image, mode, old)
        if mode == "baseline":
            self.baseline = key, raw
        return dict(self.info(), box=box, mode=mode, **result)

    def remember(self, args):
        fields(args, "name box note")
        name, note = label(args["name"]), args.get("note", "")
        if note != "":
            label(note, 256)
        regions = self.regions.copy()
        if args["box"] is None:
            del regions[name]
        else:
            regions[name] = dict(box=rect(args["box"], self.doc.width(), self.doc.height()),
                                 note=note)
        data = json.dumps(regions, ensure_ascii=False).encode()
        check(len(data) <= 65536 and len(regions) <= 128, "Region limit reached")
        self.doc.setAnnotation(META, "Cortex regions in image pixels", QByteArray(data))
        self.doc.setModified(True)
        self.regions = regions
        return {"regions": regions}

    def mask(self, args):
        fields(args, "layer box feather name")
        node = self.node(args["layer"], True)
        check(args["layer"] not in self.drafts, "Accept the layer before adding a mask")
        box = rect(args["box"], self.doc.width(), self.doc.height())
        feather = integer(args.get("feather", 0), 0, 128)
        mask = self.doc.createTransparencyMask(label(args.get("name", "Cortex mask")))
        selection = mask.selection()
        selection.select(*box, 255)
        if feather:
            selection.feather(feather)
        mask.setSelection(selection)
        check(node.addChildNode(mask, None), "Could not add transparency mask")
        flush(self.doc)
        return {"mask": uid(mask)}

    def change(self, args):
        fields(args, "layer action name visible opacity blend inherit_alpha")
        key = args["layer"]
        node = self.node(key, True)
        action = args.get("action", "edit")
        if action in ("accept", "discard"):
            fields(args, "layer action")
            check(key in self.drafts, "Expected a draft")
            if action == "discard":
                check(not node.childNodes(), "Draft contains children")
                check(node.remove(), "Could not discard draft")
                self.owned.remove(key)
            self.drafts.remove(key)
        else:
            check(action == "edit", "Unknown layer action")
            if "name" in args:
                label(args["name"])
            if "opacity" in args:
                integer(args["opacity"], 0, 255)
            for k in ("visible", "inherit_alpha"):
                check(type(args.get(k, True)) is bool, "Expected boolean")
            check(args.get("blend", "normal") in BLENDS, "Unsupported blend")
            for key, setter in (("name", node.setName), ("visible", node.setVisible),
                                ("opacity", node.setOpacity), ("blend", node.setBlendingMode),
                                ("inherit_alpha", node.setInheritAlpha)):
                if key in args:
                    setter(args[key])
        flush(self.doc)
        return {}

    def record(self):
        check(self.frames < 2000, "Session frame limit reached; stop recording")
        doc = self.doc
        image = vision.render(doc, None, [0, 0, doc.width(), doc.height()], 1280)
        path = self.output/("frame-%06d.png" % self.frames)
        check(image.save(str(path), "PNG"), "Frame save failed")
        self.frames += 1

    def export(self, args):
        fields(args, "format")
        fmt = args.get("format", "kra")
        check(fmt in ("kra", "png"), "Use kra or png")
        path = self.output/f"canvas-{self.rev}-{secrets.token_hex(4)}.{fmt}"
        doc = self.doc
        flush(doc)
        previous = doc.batchmode()
        try:
            doc.setBatchmode(True)
            ok = doc.exportImage(str(path), krita.InfoObject())
            doc.waitForDone()
            check(ok and path.is_file() and path.stat().st_size, "Export failed")
        finally:
            doc.setBatchmode(previous)
        return dict(path=str(path), bytes=path.stat().st_size)


def snapshot(view):
    pairs = [("currentBrushPreset", "setCurrentBrushPreset"),
             ("foregroundColor", "setForeGroundColor"),
             ("currentBlendingMode", "setCurrentBlendingMode"),
             ("eraserMode", "setEraserMode"), ("globalAlphaLock", "setGlobalAlphaLock"),
             ("disablePressure", "setDisablePressure"), ("brushSize", "setBrushSize"),
             ("paintingOpacity", "setPaintingOpacity"), ("paintingFlow", "setPaintingFlow")]
    return [(getattr(view, setter), getattr(view, getter)())
            for getter, setter in pairs if hasattr(view, getter) and hasattr(view, setter)]


def apply_brush(view, presets, style):
    name, size, color, opacity, flow, erase = style
    view.setCurrentBrushPreset(presets[name])
    check(view.currentBrushPreset() and view.currentBrushPreset().name() == name,
          "Preset selection failed")
    view.setCurrentBlendingMode("normal")
    if hasattr(view, "setEraserMode"):
        view.setEraserMode(erase)
    else:
        check(not erase, "No eraser API in this build")
    if hasattr(view, "setGlobalAlphaLock"):
        view.setGlobalAlphaLock(False)
    if hasattr(view, "setDisablePressure"):
        view.setDisablePressure(False)
    view.setBrushSize(size)
    view.setPaintingOpacity(opacity)
    view.setPaintingFlow(flow)
    view.setForeGroundColor(krita.ManagedColor.fromQColor(QColor(color), view.canvas()))


def paint(node, samples, backend):
    if backend == "pen":
        node.paintPolylineStroke([krita.StrokePoint(QPointF(x, y), *s) for x, y, *s in samples])
    else:
        path = QPainterPath(QPointF(*samples[0][:2]))
        for x, y, *_ in samples[1:]:
            path.lineTo(x, y)
        node.paintPath(path)


class Studio:
    def __init__(self, app, output):
        self.app, self.output = app, Path(output)
        self.docs = {}
        self.presets = None

    def prune(self):
        opened = self.app.documents()
        self.docs = {k: c for k, c in self.docs.items() if c.doc in opened}

    def attach(self, doc):
        self.prune()
        check(doc is not None, "Open a document first")
        for c in self.docs.values():
            if doc == c.doc:
                return c
        check(doc.colorModel() == "RGBA" and doc.colorDepth() == "U8",
              "Use an RGB/Alpha 8-bit document")
        check(doc.width()*doc.height() <= 36000000, "Maximum 36 MP")
        c = Canvas(doc, self.output)
        self.docs[c.id] = c
        return c

    def active(self, c):
        window = self.app.activeWindow()
        view = window.activeView() if window else None
        check(view and view.document() == c.doc and self.app.activeDocument() == c.doc,
              "Document changed; focus the intended canvas first")
        check(c.doc.width()*c.doc.height() <= 36000000 and c.doc.colorModel() == "RGBA"
              and c.doc.colorDepth() == "U8", "Unsupported canvas")
        return view

    def draw(self, c, args):
        fields(args, "layer strokes")
        backend = capabilities()
        check(backend != "none", "Krita lacks a native stroke API")
        doc = c.doc
        node = c.node(args["layer"], True)
        check(node.visible() and not node.alphaLocked(), "Layer hidden or alpha locked")
        if self.presets is None:
            self.presets = self.app.resources("preset")
        jobs = compile_batch(args["strokes"], doc.width(), doc.height(),
                             self.presets, backend == "pen")
        began = time.monotonic()
        for start in range(0, len(jobs), 8):
            view = self.active(c)
            node = c.node(args["layer"], True)
            check(node.visible() and not node.alphaLocked(), "Layer hidden or alpha locked")
            prior = doc.activeNode()
            saved = snapshot(view)
            try:
                doc.setActiveNode(node)
                check(doc.activeNode() == node, "Cannot activate layer")
                style = None
                for new_style, samples in jobs[start:start+8]:
                    if style != new_style:
                        doc.waitForDone()
                        apply_brush(view, self.presets, new_style)
                        style = new_style
                        if hasattr(node, "paintAbility"):
                            check(node.paintAbility() == "PAINT", "Preset cannot paint on this node")
                    paint(node, samples, backend)
                doc.waitForDone()
            finally:
                doc.waitForDone()
                if prior:
                    doc.setActiveNode(prior)
                for setter, value in saved:
                    if value is not None:
                        setter(value)
            if start+8 < len(jobs):
                yield
        flush(doc)
        return dict(submitted=len(jobs), samples=sum(len(row[1]) for row in jobs),
                    elapsed_ms=round((time.monotonic()-began)*1000), backend=backend)

    def dispatch(self, command):
        fields(command, "op doc rev args")
        op, args = command["op"], command.get("args", {})
        self.prune()
        if op == "status":
            fields(args, "")
            return dict(version=self.app.version(), backend=capabilities(),
                        documents=[dict(c.info(), active=c.doc == self.app.activeDocument())
                                   for c in self.docs.values()])
        if op == "measure":
            fields(args, "points")
            return measure(args["points"])
        if op == "presets":
            fields(args, "query offset")
            self.presets = self.app.resources("preset")
            offset = integer(args.get("offset", 0), 0, 1000000)
            matches = sorted(n for n in self.presets if args.get("query", "").casefold() in n.casefold())
            return dict(total=len(matches), names=matches[offset:offset+100])
        if op == "swatches":
            fields(args, "presets size color")
            names = args["presets"]
            check(isinstance(names, list) and 1 <= len(names) <= 24, "Use 1..24 names")
            self.presets = self.app.resources("preset")
            check(capabilities() != "none", "Krita lacks a native stroke API")
            rows = []
            strokes = []
            for i, preset in enumerate(names):
                x, y = 320*(i % 3), 144*(i // 3)
                rows.append(dict(preset=preset, box=[x, y, 320, 144]))
                stroke = dict(preset=preset, size=integer(args.get("size", 22), 1, 64),
                              color=args.get("color", "#284D78"),
                              points=[[x+42, y+94], [x+108, y+48],
                                      [x+209, y+92], [x+278, y+48]])
                if capabilities() == "pen":
                    stroke["taper"] = 0.3
                strokes.append(stroke)
            height = ((len(names)+2)//3)*144
            compile_batch(strokes, 960, height, self.presets, capabilities() == "pen")
            info = yield from self.dispatch(dict(op="new", args=dict(
                name="Cortex brushes", width=960, height=height)))
            report = yield from self.dispatch(dict(op="draw", doc=info["doc"], rev=info["rev"],
                                                    args=dict(layer=info["layer"], strokes=strokes)))
            return dict(report, samples_by_box=rows, layer=info["layer"])
        if op == "new":
            fields(args, "width height name")
            w = integer(args["width"], 1, 16384)
            h = integer(args["height"], 1, 16384)
            check(w*h <= 36000000, "Maximum 36 MP")
            window = self.app.activeWindow()
            check(window and len(self.docs) < 12, "Need a window and <12 attached documents")
            doc = self.app.createDocument(w, h, label(args.get("name", "Cortex")),
                                          "RGBA", "U8", "", 120.0)
            check(doc, "Krita could not create document")
            window.showView(window.addView(doc))
            c = self.attach(doc)
            self.active(c)
            return dict(c.info(), layer=c.add("Sketch", False))
        c = self.docs.get(command.get("doc"))
        check(c, "Unknown or closed canvas. Call status")
        if op == "focus":
            fields(args, "")
            window = self.app.activeWindow()
            view = next((v for v in window.views() if v.document() == c.doc), None)
            check(view, "Activate the original window first")
            window.showView(view)
        self.active(c)
        if op in ("state", "focus"):
            fields(args, "")
            return c.state()
        if op == "see":
            return c.preview(args)
        if op == "export":
            return dict(c.info(), **c.export(args))
        check(op in ("draw", "add", "change", "mask", "remember", "record"), "Unknown operation")
        check(type(command.get("rev")) is int and command["rev"] == c.rev,
              "Stale revision. Read state")
        # A failed or interrupted write also invalidates stale requests.
        c.rev += 1
        if op == "draw":
            result = yield from self.draw(c, args)
        elif op == "add":
            fields(args, "name draft")
            result = dict(layer=c.add(args["name"], args.get("draft", True)))
        elif op == "change":
            result = c.change(args)
        elif op == "mask":
            result = c.mask(args)
        elif op == "remember":
            result = c.remember(args)
        else:
            fields(args, "enabled")
            check(type(args["enabled"]) is bool, "enabled must be boolean")
            c.recording = args["enabled"]
            result = dict(folder=str(c.output))
        if c.recording and op in ("draw", "change", "mask", "record"):
            c.record()
        return dict(c.info(), **result)

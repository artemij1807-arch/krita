# SPDX-License-Identifier: GPL-3.0-or-later
"""Real QImage + a libkis test double. No claims about actual brush pixels."""
import base64
import importlib.util
import sys
import tempfile
import types
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

if not (importlib.util.find_spec("PyQt5") or importlib.util.find_spec("PyQt6")):
    raise unittest.SkipTest("Requires PyQt5 or PyQt6")

root = Path(__file__).resolve().parents[1]
package = types.ModuleType("test_cortex")
package.__path__ = [str(root)]
sys.modules[package.__name__] = package
from test_cortex.qt import QImage, QUuid, QColor
from test_cortex import vision
fake = types.SimpleNamespace(Node=Mock(paintPolylineStroke=True), StrokePoint=lambda *args: args,
                             ManagedColor=Mock(), InfoObject=Mock())
with patch.dict(sys.modules, {"krita": fake}):
    from test_cortex import studio


class VisionTests(unittest.TestCase):
    def setUp(self):
        self.image = QImage(5, 6, vision.RGBA)
        self.image.fill(QColor("#ff0000"))

    def test_channels(self):
        for mode, value in [("alpha", 255), ("green", 0), ("red", 255), ("blue", 0)]:
            data, _ = vision.inspect(self.image, mode)
            out = QImage.fromData(base64.b64decode(data["png"]))
            self.assertEqual(out.pixelColor(4, 5).red(), value)

    def test_layer_and_zoom(self):
        n = Mock()
        n.colorModel.return_value = "RGBA"
        n.colorDepth.return_value = "U8"
        n.projectionPixelData.return_value = bytes([0, 0, 255, 255]*30)
        img = vision.render(None, n, [14, 4, 5, 6], 60)
        self.assertEqual(img.pixelColor(2, 1).name(), "#ff0000")
        self.assertEqual(img.width(), 50)

    def test_locate(self):
        self.image.setPixelColor(2, 4, QColor("#00ff00"))
        info, _ = vision.locate(self.image, "#00ff00", 0)
        self.assertEqual(info["preview_bounds"], [2, 4, 1, 1])
        self.assertEqual(vision.locate(self.image, "#000000", 0)[0]["matches"], 0)

    def test_analysis(self):
        stats, old = vision.inspect(self.image, "stats")
        self.assertEqual(sum(stats["histogram"]), 30)
        self.assertEqual(stats["mirror_mae"], 0)
        self.image.setPixelColor(2, 4, QColor("#00ff00"))
        data, _ = vision.inspect(self.image, "diff", old)
        self.assertEqual(data["changed_pixels"], 1)
        for mode in ("gray", "color", "edges"):
            data, _ = vision.inspect(self.image, mode)
            self.assertEqual(data["size"], [5, 6])


def run(job):
    while True:
        try:
            next(job)
        except StopIteration as done:
            return done.value


class StudioTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        app, doc, view = Mock(), Mock(), Mock()
        self.app, self.doc, self.view = app, doc, view
        doc.colorModel.return_value, doc.colorDepth.return_value = "RGBA", "U8"
        doc.width.return_value, doc.height.return_value = 512, 320
        doc.annotation.return_value = b""
        app.activeWindow.return_value.activeView.return_value = view
        view.document.return_value = doc
        app.documents.return_value = [doc]
        app.activeDocument.return_value = app.createDocument.return_value = doc
        n = self.node = doc.createNode.return_value
        n.uniqueId.return_value = QUuid.createUuid()
        n.type.return_value = "paintlayer"
        n.childNodes.return_value = []
        n.alphaLocked.return_value = n.locked.return_value = False
        n.paintAbility.return_value = "PAINT"
        doc.nodeByUniqueID.return_value = doc.activeNode.return_value = n
        app.resources.return_value = {"Test": Mock()}
        view.currentBrushPreset.return_value.name.return_value = "Test"
        self.studio = studio.Studio(app, tmp.name)
        self.info = run(self.studio.dispatch(dict(op="new", args=dict(width=512, height=320))))
        self.g = dict(points=[[10, 10], [50, 80]], preset="Test", size=4)

    def cmd(self, op, rev=0, **args):
        return self.studio.dispatch(dict(op=op, rev=rev, doc=self.info["doc"], args=args))

    def test_validate_all_before_drawing(self):
        with self.assertRaises(ValueError):
            run(self.cmd("draw", layer=self.info["layer"], strokes=[self.g, {}]))
        self.node.paintPolylineStroke.assert_not_called()
        with self.assertRaisesRegex(ValueError, "Stale"):
            run(self.cmd("draw", layer=self.info["layer"], strokes=[self.g]))

    def test_switch_mid_job(self):
        job = self.cmd("draw", layer=self.info["layer"], strokes=[dict(self.g, count=10)])
        next(job)
        self.assertEqual(self.node.paintPolylineStroke.call_count, 8)
        self.view.setBrushSize.assert_called_with(self.view.brushSize())
        self.app.activeDocument.return_value = Mock()
        with self.assertRaisesRegex(ValueError, "Document changed"):
            run(job)
        self.assertEqual(self.node.paintPolylineStroke.call_count, 8)

    def test_no_discard(self):
        with self.assertRaises(ValueError):
            run(self.cmd("change", layer=self.info["layer"], action="discard"))
        self.node.remove.assert_not_called()

    def test_draft(self):
        draft = run(self.cmd("add", name="Test"))
        run(self.cmd("change", draft["rev"], layer=draft["layer"], action="discard"))
        self.node.remove.assert_called_once()

    def test_regions(self):
        box = [0, 0, 64, 32]
        run(self.cmd("remember", name="eye", box=box))
        self.doc.annotation.return_value = self.doc.setAnnotation.call_args.args[-1]
        self.assertEqual(studio.read_regions(self.doc)["eye"]["box"], box)
        self.doc.annotation.return_value = b'{"a":{"box":[0,0,500,700]}}'
        self.assertEqual(studio.read_regions(self.doc), {})

    def test_swatch(self):
        self.doc.width.return_value = 960
        info = run(self.cmd("swatches", presets=["Test", "Test"]))
        self.assertEqual(info["submitted"], 2)

    def test_fallback(self):
        with patch.object(studio, "capabilities", return_value="path"):
            run(self.cmd("draw", layer=self.info["layer"], strokes=[self.g]))
        self.node.paintPath.assert_called_once()
        self.node.paintPolylineStroke.assert_not_called()

    def test_mask(self):
        mask = self.doc.createTransparencyMask.return_value
        run(self.cmd("mask", layer=self.info["layer"], box=[0, 0, 8, 8], feather=2))
        mask.selection.return_value.feather.assert_called_once_with(2)
        self.node.addChildNode.assert_called_once_with(mask, None)

    def test_invalid_export(self):
        with self.assertRaises(ValueError):
            run(self.cmd("export", format="../example"))
        self.doc.exportImage.assert_not_called()

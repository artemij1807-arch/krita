# SPDX-License-Identifier: GPL-3.0-or-later
import json
from pathlib import Path
import tempfile
import sys
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bridge
from motor import compile_batch, measure, rect


class MotorTests(unittest.TestCase):
    def plan(self, dynamic=True, **kwargs):
        g = dict(points=[[24, 50], [120, 33], [200, 125]], size=12, preset="A")
        return compile_batch([dict(g, **kwargs)], 256, 200, ["A"], dynamic)

    def test_sensors(self):
        pen = self.plan(points=[[1, 3, 0.4, 0, 0.2, 20, 0.4], [151, 3, 1, 0.1, 1, 90, 1]])[0][1]
        self.assertEqual(pen[0], (1, 3, 0.4, 0, 0.2, 20, 0.0, 0, 0.4))
        self.assertEqual(pen[-1], (151, 3, 1, 0.1, 1, 90, 0.0, 400, 1))
        self.assertTrue(all(a[-2] < b[-2] for a, b in zip(pen, pen[1:])))

    def test_taper(self):
        pen = self.plan(taper=0.25)[0][1]
        self.assertEqual([pen[0][2], pen[-1][2], max(p[2] for p in pen)], [0, 0, 1])

    def test_fan(self):
        args = dict(offset=[0, 2], end_offset=[0, 4], count=5)
        pen = self.plan(**args)[-1][1]
        self.assertEqual((pen[0][1], pen[-1][1]), (58, 141))
        self.assertEqual(self.plan(**args, jitter=2, seed=4), self.plan(**args, jitter=2, seed=4))

    def test_limits(self):
        for bad in [dict(points=[[0, 0], [1, 1, -1]]), dict(size=float("nan")),
                    dict(step=0), dict(size=True), dict(count=257), dict(erase="false"),
                    dict(color="#ffff"), dict(preset="B"), dict(count=2, offset=[100, 0]),
                    dict(count=256, step=0.5), dict(typo=4), dict(points=[[1, 2], [1, 2]])]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.plan(**bad)

    def test_path(self):
        self.plan(False)
        with self.assertRaises(ValueError):
            self.plan(False, taper=0.2)

    def test_measure(self):
        self.assertEqual(measure([[0, 0], [3, 4], [3, 8]])["length"], 9)
        self.assertEqual(rect([0, 1, 4, 4], 4, 5), [0, 1, 4, 4])
        with self.assertRaises(ValueError):
            rect([0, 1, 4, 5], 4, 5)


class QueueTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = patch.object(bridge, "HOME", Path(temp.name)/"test")
        home.start()
        self.addCleanup(home.stop)
        self.q = bridge.Queue()
        self.key = "a"*32
        self.ask = self.q.box/(self.key+".ask")
        self.reply = self.ask.with_suffix(".reply")
        self.events = []

    def step(self, command):
        self.events.append(command)
        yield
        self.events.append("done")
        return {"ok": True}

    def test_serial(self):
        bridge.atomic(self.ask, dict(command=1, deadline=time.time()+10))
        self.q.tick(self.step)
        self.assertFalse(self.reply.exists())
        self.q.tick(self.step)
        self.assertEqual(bridge.read(self.reply), {"ok": True})
        self.assertEqual(self.events, [1, "done"])

    def test_bad_request(self):
        for bad in ("{}", "h", "x"*(bridge.MAX+1)):
            self.ask.write_text(bad)
            self.q.tick(self.step)
            self.assertIn("error", bridge.read(self.reply))
        self.assertEqual(self.events, [])

    def test_stop(self):
        bridge.atomic(self.ask, dict(command=1, deadline=time.time()+10))
        self.q.tick(self.step)
        self.q.close()
        self.assertIn("Cancelled", bridge.read(self.reply)["error"])
        self.assertEqual(self.events, [1])
        with self.assertRaises(RuntimeError):
            bridge.session()

    def test_deadline(self):
        bridge.atomic(self.ask, dict(command=1, deadline=0))
        self.q.tick(self.step)
        self.assertIn("Cancelled", bridge.read(self.reply)["error"])
        self.assertFalse(self.events)

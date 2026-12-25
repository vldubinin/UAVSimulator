"""Супровід цілі без Unreal: проста кінематика двох літаків, рамка цілі рахується з їхнього взаємного положення."""
import math
import sys
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from uavlab.analysis.metrics import pursuit_metrics  # noqa: E402
from uavlab.controller import Context, load_controller  # noqa: E402
from uavlab.observation import LazySensors, Observation  # noqa: E402

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "visual_pursuit.py"


class PursuitTest(unittest.TestCase):
    def fly(self, method, blind=(0.0, 0.0), seconds=60.0):
        """Ціль: пряма, розворот праворуч 15 с, пряма. Повертає (час, дальність, кут на ціль)."""
        ctrl = load_controller(EXAMPLE)
        test = self

        class FakeTracker:
            def init(self, frame, box):
                self.lost = False

            def update(self, frame):
                self.lost |= test.box is None
                return not self.lost, test.box or (0, 0, 0, 0)
        ctrl._make_tracker = FakeTracker
        ctrl._load_detector = lambda p: (lambda frame: [(5.0, 5.0, 30.0, 10.0)] + ([test.box] if test.box else []))
        ctrl.ctx = Context(params={"method": method})
        ctrl.on_start(ctrl.ctx)
        rng, own, target = np.random.default_rng(1), np.zeros(2), np.array([0.0, 100.0])
        heading = roll = th = 0.0
        speed, log = 60.0, []
        for i in range(int(seconds * 10)):
            t = i * 0.1
            th += (6.0 if 15 < t < 30 else 0.0) * 0.1
            target = target + 6.0 * np.array([math.sin(math.radians(th)), math.cos(math.radians(th))])
            d = target - own
            az = math.radians((math.degrees(math.atan2(d[0], d[1])) - heading + 180) % 360 - 180)
            dist = float(np.hypot(*d))
            self.box = None
            if abs(az) < math.radians(44) and not blind[0] <= t < blind[1]:
                u, w = 320 * math.tan(az), 320 * 11 / dist
                r = math.radians(roll)
                x, y = u * math.cos(r), 240 + u * math.sin(r) * -1  # крен праворуч: ціль праворуч іде вгору
                self.box = tuple(np.array([320 + x - w / 2, y - 2, w, 4]) + rng.normal(0, 1, 4) * (1, 1, .5, .2))
            jpg = cv2.imencode(".jpg", np.full((480, 640, 3), i % 250, np.uint8))[1].tobytes()
            obs = Observation(t=t, wall_time=0.0, sensors=LazySensors({"camera": jpg}))
            obs.sensors._parsed["attitude_indicator"] = {"roll_deg": roll, "pitch_deg": 0.0}
            obs.sensors._raw["attitude_indicator"] = b""
            cmd = ctrl.step(obs)
            roll += (cmd.roll_deg - roll) * 0.2
            heading += math.degrees(9.81 * math.tan(math.radians(roll)) / speed) * 0.1
            speed += ((cmd.thrust - 0.6) * 60 - (speed - 60) * 0.3) * 0.1
            own = own + speed * 0.1 * np.array([math.sin(math.radians(heading)), math.cos(math.radians(heading))])
            log.append((t, dist, math.degrees(az)))
        return np.array(log)

    def test_both_methods_follow_turning_target(self):
        for method in ("csrt", "detector"):
            with self.subTest(method=method):
                t, dist, az = self.fly(method).T
                self.assertLess(np.abs(az).max(), 40.0)
                self.assertTrue(((dist > 30) & (dist < 300)).all(), (dist.min(), dist.max()))
                self.assertLess(np.abs(az[t > 45]).max(), 5.0)

    def test_only_detector_recovers_target(self):
        for method, found in (("csrt", False), ("detector", True)):
            with self.subTest(method=method):
                t, dist, az = self.fly(method, blind=(17.0, 18.5)).T
                self.assertEqual(bool(np.abs(az[-1]) < 10 and dist[-1] < 400), found)

    def test_silhouette_span(self):
        """Розмах крила вимірюється за будь-якого крену й біля краю кадру; порожній кадр — None."""
        span = sys.modules[load_controller(EXAMPLE).__class__.__module__].silhouette_span
        sky = np.full((480, 640, 3), 225, np.uint8)
        self.assertIsNone(span(sky, 320.0, 200.0, 80.0))
        for roll in (0, 25, -40):
            for x, width in ((320, 80), (320, 50), (45, 80)):
                with self.subTest(roll=roll, x=x, width=width):
                    frame, dx, dy = sky.copy(), width / 2 * math.cos(math.radians(roll)), width / 2 * math.sin(math.radians(roll))
                    cv2.line(frame, (round(x - dx), round(200 - dy)), (round(x + dx), round(200 + dy)), (60, 60, 60), 2)
                    self.assertAlmostEqual(span(frame, float(x), 200.0, 1.2 * width), width, delta=0.12 * width)

    def test_unknown_method_and_missing_package(self):
        ctrl = load_controller(EXAMPLE)
        ctrl.ctx = Context(params={"method": "magic"})
        with self.assertRaisesRegex(ValueError, "method"):
            ctrl.on_start(ctrl.ctx)
        ctrl.ctx = Context(params={"method": "csrt"})
        with mock.patch.dict(sys.modules, {"cv2": object()}), self.assertRaisesRegex(RuntimeError, "contrib"):
            ctrl.on_start(ctrl.ctx)

    def test_metrics(self):
        t = np.arange(0, 10, 0.1)
        truth = pd.DataFrame({"sim_time": t, "pursuit_target.range_m": 100.0 + t, "pursuit_target.ahead_m": np.where(t < 5, 100.0, -100.0),
                              "pursuit_target.right_m": 0.0, "pursuit_target.up_m": 0.0})
        m = pursuit_metrics(truth, 90.0, 4 / 3)
        self.assertAlmostEqual(m["in_view_fraction"], 0.5, places=2)
        self.assertAlmostEqual(m["range_m"]["max"], 109.9, places=1)
        self.assertIsNone(pursuit_metrics(pd.DataFrame({"sim_time": t}), 90.0, 4 / 3))


if __name__ == "__main__":
    unittest.main()

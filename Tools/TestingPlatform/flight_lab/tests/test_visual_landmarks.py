"""Адаптер visual_landmarks на синтетичній сцені: відома поза камери -> рамки орієнтирів -> PoseTracker."""
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np
import pandas as pd

from uavlab.analysis.metrics import position_estimate_metrics
from uavlab.controller import Context, load_controller
from uavlab.observation import LazySensors, Observation

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "visual_landmarks.py"
W, H, FOV = 800, 450, 70.0
REF = (50.0463, 36.2817)
GROUND = 190.0


class VisualLandmarksTest(unittest.TestCase):
    def setUp(self):
        self.ctrl = load_controller(EXAMPLE)
        self.vision = sys.modules[type(self.ctrl).__module__].vision
        self.addCleanup(self.vision.configure_camera, 640, 480, 90.0)
        self.ctrl._load_detector = lambda ctx: (lambda frame: self.boxes)
        rng = np.random.default_rng(3)
        centres = np.c_[rng.uniform(-250, 250, 60), rng.uniform(100, 900, 60)]
        size = rng.uniform(8, 25, (60, 2))
        signs = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]])
        self.corners = centres[:, None] + signs[None] * size[:, None]  # (60, 4, 2): схід, північ
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.map_file = Path(tmp.name) / "map.json"
        self.map_file.write_text(json.dumps([
            {"elementId": str(i), "bbox": {name: dict(zip(("latitude", "longitude"), self.geo(*c)))
                                           for name, c in zip(("x_min", "x_max", "y_min", "y_max"), obj)}}
            for i, obj in enumerate(self.corners)]), encoding="utf-8")

    def geo(self, east, north):
        return self.vision.local_m_to_latlon(east, north, *REF)

    def start(self, east=0.0, north=0.0, altitude=110.0, heading=0.0):
        lat, lon = self.geo(east, north)
        ctx = Context(params={"waypoints": [[*REF, 100.0], [50.06, 36.30, 100.0]], "camera_hfov_deg": FOV,
                              "waypoint_radius_m": 60.0, "landmark_map": str(self.map_file), "ground_altitude_m": GROUND,
                              "start_pose": {"latitude": lat, "longitude": lon, "altitude": altitude + GROUND,
                                             "heading_deg": heading}})
        self.ctrl.ctx = ctx
        self.ctrl.on_start(ctx)
        return ctx

    def see(self, cam, heading=0.0, pitch=0.0, roll=0.0):
        """Рамки детектора для камери в точці cam (схід, північ, висота над землею)."""
        rotation = self.vision.camera_rotation(heading, pitch, roll)
        f = W / 2 / math.tan(math.radians(FOV / 2))
        self.boxes = []
        for obj in self.corners:
            p = (np.c_[obj, np.zeros(4)] - cam) @ rotation.T
            if (p[:, 2] < 5).any():
                continue
            px = p[:, :2] / p[:, 2:] * f + (W / 2, H / 2)
            (x1, y1), (x2, y2) = px.min(axis=0), px.max(axis=0)
            if x1 > 0 and y1 > 0 and x2 < W and y2 < H:
                self.boxes.append((0, 0.9, (x1, y1, x2, y2)))

    def step(self, i, extra=None):
        jpg = cv2.imencode(".jpg", np.full((H, W, 3), i * 5, np.uint8))[1].tobytes()
        t = 10.0 + 0.1 * i
        cmd = self.ctrl.step(Observation(t=t, wall_time=0.0, sensors=LazySensors({"camera": jpg, **(extra or {})})))
        return t, jpg, cmd, self.ctrl.ctx._take()[0]

    def test_known_pose_is_recovered(self):
        self.start()
        steps, truth = [], []
        for i in range(12):
            cam = np.array([0.0, 6.0 * i, 110.0])
            self.see(cam, pitch=-1.0 * min(i, 5), roll=2.0 * i)  # летить на північ, опускає ніс і кренить
            self.assertGreaterEqual(len(self.boxes), 6)
            t, jpg, _, logs = self.step(i)
            lat, lon = self.geo(cam[0], cam[1])
            truth.append({"sim_time": t, "geo.latitude": lat, "geo.longitude": lon, "geo.altitude_m": cam[2] + GROUND})
            steps.append({"sim_time": t, **{f"log.{k}": v for k, v in logs.items()}})
        m = position_estimate_metrics(pd.DataFrame(steps), pd.DataFrame(truth))
        self.assertEqual(m["raw"]["fix_fraction"], 1.0)
        self.assertLess(m["raw"]["total_m"]["max"], 0.5)
        self.assertLess(m["filtered"]["total_m"]["max"], 1.0)     # згладжена оцінка не відстає від руху
        self.assertEqual(self.ctrl.index, 1)

        same = self.ctrl.step(Observation(t=11.3, wall_time=0.0, sensors=LazySensors({"camera": jpg})))
        self.assertFalse(self.ctrl.ctx._take()[0]["has_fix"])     # той самий кадр не є новим фіксом
        self.assertIsNotNone(same)

    def test_simulator_landmark_pixels_are_not_used(self):
        """Топіки, пікселі яких симулятор рахує зі справжньої пози, не впливають на оцінку."""
        lies = json.dumps({"objects": [{"id": str(j), "latitude": REF[0], "longitude": REF[1], "altitude": 0,
                                        "pixel_x": 40.0 * j, "pixel_y": 5.0, "visible": True} for j in range(15)]}).encode()
        results = []
        for extra in (None, {"cesium_objects": lies, "custom_objects": lies}):
            self.start()
            self.see(np.array([3.0, 2.0, 108.0]))
            logs = self.step(1, extra)[3]
            results.append([logs[k] for k in ("raw_lat", "raw_lon", "raw_alt_m", "matches", "landmarks_visible")])
        self.assertEqual(*results)

    def test_prediction_follows_own_estimate(self):
        """Хибна стартова поза не виправляється сама: справжнього положення алгоритм не знає."""
        self.start(east=900.0, heading=180.0)
        self.see(np.array([0.0, 0.0, 110.0]))
        self.assertFalse(self.step(1)[3]["has_fix"])

    def test_fix_is_recovered_after_gap_and_turn(self):
        self.start()
        self.see(np.array([0.0, 0.0, 110.0]))
        self.assertTrue(self.step(0)[3]["has_fix"])
        self.boxes = []
        for i in range(1, 5):
            self.assertFalse(self.step(i)[3]["has_fix"])
        self.see(np.array([0.0, 30.0, 110.0]), roll=20.0)
        logs = self.step(5)[3]
        self.assertAlmostEqual(logs["raw_alt_m"], 110.0 + GROUND, delta=0.5)

    def smooth(self, fixes, dt=0.1, **start):
        smoother = self.vision.PoseSmoother()
        if start:
            smoother.start((*REF, 100.0), start["heading"], 0.0)
        out = []
        for i, (east, north, alt) in enumerate(fixes, 1):
            lat, lon, up = smoother.update((*self.geo(east, north), alt), i * dt)
            out.append((*self.vision.latlon_to_local_m(lat, lon, *REF), up))
        return np.array(out)

    def test_smoother_follows_fast_flight(self):
        """Швидкість понад 60 м/с: раніше фільтр відкидав майже кожен фікс і завмирав."""
        true = np.array([[7.0 * i, 0.0, 100.0] for i in range(1, 151)])
        noisy = true + np.random.default_rng(1).normal(0, 12, true.shape)
        for start in ({"heading": 90.0}, {}):
            error = np.linalg.norm(self.smooth(noisy, **start) - true, axis=1)
            self.assertLess(error[-50:].max(), np.linalg.norm(noisy - true, axis=1)[-50:].max())
            self.assertLess(np.median(error[-50:]), 12.0)

    def test_smoother_rejects_outlier_and_restarts(self):
        true = np.array([[6.0 * i, 0.0, 100.0] for i in range(1, 61)])
        spike = true.copy()
        spike[30] += (0, 500, 0)
        self.assertLess(np.linalg.norm(self.smooth(spike, heading=90.0) - true, axis=1).max(), 1.0)
        moved = true.copy()
        moved[30:] += (0, 500, 0)                                 # це вже не викид, а помилка самого фільтра
        self.assertLess(np.linalg.norm(self.smooth(moved, heading=90.0) - moved, axis=1)[-1], 1.0)

    def test_start_pose_is_required(self):
        ctx = self.start()
        del ctx.params["start_pose"]
        with self.assertRaisesRegex(ValueError, "start_pose"):
            self.ctrl.on_start(ctx)


if __name__ == "__main__":
    unittest.main()

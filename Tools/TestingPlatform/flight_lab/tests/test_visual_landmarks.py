"""Адаптер visual_landmarks на синтетичній сцені: відома поза камери -> проєкції орієнтирів -> PnP."""
import math
import sys
import unittest
from pathlib import Path

import cv2
import numpy as np
import pandas as pd

from uavlab.analysis.metrics import position_estimate_metrics
from uavlab.controller import Context, load_controller
from uavlab.observation import LazySensors, Observation
import json

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "visual_landmarks.py"
W, H, FOV = 800, 450, 70.0
REF = (50.0463, 36.2817)


class VisualLandmarksTest(unittest.TestCase):
    def test_known_pose_is_recovered(self):
        ctrl = load_controller(EXAMPLE)
        module = sys.modules[type(ctrl).__module__]
        ctrl._load_detector = lambda ctx: (lambda frame: self.boxes)
        ctx = Context(params={"waypoints": [[*REF, 100.0], [50.06, 36.30, 100.0]], "camera_hfov_deg": FOV,
                              "waypoint_radius_m": 60.0})
        ctrl.ctx = ctx
        ctrl.on_start(ctx)

        rng = np.random.default_rng(3)
        points = np.c_[rng.uniform(-150, 150, 14), rng.uniform(150, 500, 14), rng.uniform(0, 40, 14)]  # схід, північ, вгору
        f = W / 2 / math.tan(math.radians(FOV / 2))
        steps, truth = [], []
        for i in range(12):
            cam = np.array([0.0, 4.0 * i, 110.0])                      # летить на північ
            c, s = math.cos(math.radians(12)), math.sin(math.radians(12))  # камера нахилена вниз на 12°
            R = np.array([[1, 0, 0], [0, -s, -c], [0, c, -s]])
            p = (points - cam) @ R.T
            px = np.c_[f * p[:, 0] / p[:, 2] + W / 2, f * p[:, 1] / p[:, 2] + H / 2]
            vis = (px[:, 0] > 0) & (px[:, 0] < W) & (px[:, 1] > 0) & (px[:, 1] < H)
            self.assertGreaterEqual(vis.sum(), 6)
            self.boxes = [(0, 0.9, (x - 5, y - 5, x + 5, y + 5)) for x, y in px[vis]]
            objects = []
            for j in np.where(vis)[0]:
                lat, lon = module.vision.local_m_to_latlon(points[j, 0], points[j, 1], *REF)
                objects.append({"id": str(j), "latitude": lat, "longitude": lon, "altitude": points[j, 2],
                                "pixel_x": px[j, 0], "pixel_y": px[j, 1], "visible": True})
            jpg = cv2.imencode(".jpg", np.full((H, W, 3), i * 9, np.uint8))[1].tobytes()
            t = 10.0 + 0.1 * i
            ctrl.step(Observation(t=t, wall_time=0.0, sensors=LazySensors(
                {"camera": jpg, "custom_objects": json.dumps({"objects": objects}).encode()})))
            logs, _ = ctx._take()
            lat, lon = module.vision.local_m_to_latlon(cam[0], cam[1], *REF)
            truth.append({"sim_time": t, "geo.latitude": lat, "geo.longitude": lon, "geo.altitude_m": cam[2]})
            steps.append({"sim_time": t, **{f"log.{k}": v for k, v in logs.items()}})
        m = position_estimate_metrics(pd.DataFrame(steps), pd.DataFrame(truth))
        self.assertEqual(m["raw"]["fix_fraction"], 1.0)
        self.assertLess(m["raw"]["total_m"]["max"], 0.5)
        self.assertLess(m["filtered"]["total_m"]["max"], 45.0)
        # PoseSmoother відстає від руху і частину правильних фіксів відкидає: "стрибок" рахується від
        # відсталої оцінки. Це властивість вихідного алгоритму; тест лише фіксує її.
        self.assertGreater(m["filtered"]["total_m"]["max"], m["raw"]["total_m"]["max"])
        self.assertEqual(ctrl.index, 1)

        same = ctrl.step(Observation(t=11.3, wall_time=0.0, sensors=LazySensors({"camera": jpg})))
        self.assertFalse(ctx._take()[0]["has_fix"])               # той самий кадр не є новим фіксом
        self.assertIsNotNone(same)


if __name__ == "__main__":
    unittest.main()

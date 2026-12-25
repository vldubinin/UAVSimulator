"""Адаптер visual_landmarks на синтетичній сцені: відома поза камери -> рамки орієнтирів -> PoseTracker."""
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
import pandas as pd

from uavlab.analysis.metrics import position_estimate_metrics
from uavlab.bench import start_pose_error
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
        self.ctrl._load_detector = lambda ctx: self.detect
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

    def detect(self, frame):
        """Детектор бачить кадр, уже вирівняний на власну оцінку крену."""
        return self.project(self.ctrl.tracker.roll_deg if self.ctrl.roll_compensation else 0.0) if self.boxes else []

    def geo(self, east, north):
        return self.vision.local_m_to_latlon(east, north, *REF)

    def start(self, east=0.0, north=0.0, altitude=110.0, heading=0.0):
        lat, lon = self.geo(east, north)
        ctx = Context(params={"waypoints": [[*REF, 100.0], [50.06, 36.30, 100.0]], "camera_hfov_deg": FOV,
                              "waypoint_radius_m": 60.0, "landmark_map": str(self.map_file), "ground_altitude_m": GROUND, "cruise_speed_mps": 60},
                      start_pose={"latitude": lat, "longitude": lon, "altitude": altitude + GROUND, "heading_deg": heading})
        self.ctrl.ctx = ctx
        self.ctrl.on_start(ctx)
        return ctx

    def see(self, cam, heading=0.0, pitch=0.0, roll=0.0):
        """Рамки детектора для камери в точці cam (схід, північ, висота над землею)."""
        self.view = (np.asarray(cam, float), heading, pitch, roll)
        self.boxes = self.project(0.0)

    def project(self, levelled_deg):
        cam, heading, pitch, roll = self.view
        rotation = self.vision.camera_rotation(heading, pitch, roll - levelled_deg)
        f = W / 2 / math.tan(math.radians(FOV / 2))
        boxes = []
        for obj in self.corners:
            p = (np.c_[obj, np.zeros(4)] - cam) @ rotation.T
            if (p[:, 2] < 5).any():
                continue
            px = p[:, :2] / p[:, 2:] * f + (W / 2, H / 2)
            (x1, y1), (x2, y2) = px.min(axis=0), px.max(axis=0)
            if x1 > 0 and y1 > 0 and x2 < W and y2 < H:
                boxes.append((0, 0.9, (x1, y1, x2, y2)))
        return boxes

    def step(self, i, extra=None):
        jpg = cv2.imencode(".jpg", np.full((H, W, 3), i * 5 % 255, np.uint8))[1].tobytes()
        t = 10.0 + 0.1 * i
        cmd = self.ctrl.step(Observation(t=t, wall_time=0.0, sensors=LazySensors({"camera": jpg, **(extra or {})})))
        return t, jpg, cmd, self.ctrl.ctx._take()[0]

    def test_known_pose_is_recovered(self):
        for compensation in (True, False):
            with self.subTest(roll_compensation=compensation):
                self.check_known_pose(compensation)

    def test_level_image_removes_roll(self):
        """Повернутий кадр відповідає камері без крену: точка кадру збігається з проєкцією."""
        v = self.vision
        v.configure_camera(W, H, FOV)
        for roll in (30.0, -45.0):
            point = v.camera_rotation(0.0).T @ np.array([20.0, 15.0, 100.0])
            def pixel(r):
                c = v.camera_rotation(0.0, 0.0, r) @ point
                return c[:2] / c[2] * v.FX + (v.CX, v.CY)
            image = np.zeros((H, W, 3), np.uint8)
            cv2.circle(image, tuple(int(round(x)) for x in pixel(roll)), 4, (255, 255, 255), -1)
            y, x = np.nonzero(v.level_image(image, roll)[:, :, 0] > 100)
            np.testing.assert_allclose((x.mean(), y.mean()), pixel(0.0), atol=1.5)

    def check_known_pose(self, compensation):
        self.start().params["roll_compensation"] = compensation
        self.ctrl.on_start(self.ctrl.ctx)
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
        self.assertLess(m["raw"]["total_m"]["max"], 1.5)          # камера повертається різко, без команди: фільтр трохи відстає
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
        self.assertAlmostEqual(logs["raw_alt_m"], 110.0 + GROUND, delta=2.0)  # крен без команди: прогноз трохи зміщує розв'язок

    def regain(self, offset_m, visible_s):
        """5 с наосліп на північ, потім visible_s рамки з пози, зсунутої вбік. (моменти фіксів, похибка трекера)."""
        self.start(north=-600.0)
        fixes, errors = [], []
        for i in range(100):
            cam = np.array([0.0, -600.0 + 6.0 * i, 110.0])
            seen = i < 5 or 55 <= i < 55 + 10 * visible_s
            self.see(cam + [offset_m if i >= 55 else 0.0, 0.0, 0.0])
            self.boxes = self.boxes if seen else []
            if self.step(i)[3]["has_fix"]:
                fixes.append(i)
            east, north = self.vision.latlon_to_local_m(*self.ctrl.tracker.location()[:2], *REF)
            errors.append(math.hypot(east - cam[0], north - cam[1]))
        return fixes, errors

    def test_regained_fix_needs_trial(self):
        """Після довгої втрати збіг має протриматися TRIAL_SURE_S, якщо точок багато, і TRIAL_S, якщо мало."""
        for enough, seconds in ((self.vision.TRIAL_SURE_INLIERS, self.vision.TRIAL_SURE_S), (10 ** 6, self.vision.TRIAL_S)):
            with self.subTest(enough=enough), mock.patch.object(self.vision, "TRIAL_SURE_INLIERS", enough):
                fixes, errors = self.regain(0.0, 4.5)
                trial = round(seconds * 10)
                self.assertEqual([i for i in fixes if 5 <= i < 55 + trial], [])
                self.assertIn(55 + trial + 1, fixes)
                self.assertLess(errors[-1], 2.0)

    def test_short_false_match_is_rejected(self):
        """Хибний збіг на 1 с не зсуває оцінку: далі триває числення шляху."""
        fixes, errors = self.regain(60.0, 1.0)
        self.assertEqual([i for i in fixes if i >= 5], [])
        self.assertLess(errors[-1], 20.0)

    def test_speed_estimate_changes_no_faster_than_aircraft(self):
        """Хибні поправки не змінюють оцінку швидкості швидше, ніж літак здатен розганятися."""
        self.start()
        self.see(np.array([0.0, 0.0, 110.0]))
        self.step(0)
        tracker = self.ctrl.tracker
        level, speed = np.eye(3), tracker.speed_mps
        for i in range(1, 11):
            tracker.predict(tracker.time + 0.1)
            back = np.r_[-4.0 * tracker.rotation[2], np.zeros(3)]  # щоразу «відстали на 4 м»
            tracker._correct(back, tracker._cov[:6, :6] * 0.5, level)
            tracker.fix_time = tracker.time
        self.assertLess(tracker.speed_mps, speed - 0.5)
        self.assertGreaterEqual(tracker.speed_mps, speed - self.vision.SPEED_RATE_MAX * 1.0 - 1e-6)

    def test_weak_false_match_is_rejected(self):
        """Хибний збіг за малою кількістю точок відкидається, навіть коли тримається 2 с."""
        with mock.patch.object(self.vision, "TRIAL_SURE_INLIERS", 10 ** 6):
            fixes, errors = self.regain(60.0, 2.0)
        self.assertEqual([i for i in fixes if i >= 5], [])
        self.assertLess(errors[-1], 20.0)

    def test_fix_far_from_prediction_is_rejected(self):
        """Поки прогноз точний, фікс далеко за його невизначеністю не приймається."""
        self.start()
        for i in range(10):
            self.see(np.array([0.0, 6.0 * i, 110.0]))
            self.assertTrue(self.step(i)[3]["has_fix"])
        self.see(np.array([25.0, 60.0, 110.0]))
        self.assertFalse(self.step(10)[3]["has_fix"])

    def test_smoother_resumes_after_long_loss(self):
        """Після довгої втрати згладжувач починає з нового фіксу, а не зі старого прогнозу."""
        smoother = self.vision.PoseSmoother()
        smoother.start((*REF, 100.0), 0.0, 0.0)
        lat, lon = self.geo(900.0, -400.0)
        smoother.resume((lat, lon, 90.0), np.array([-60.0, 0.0, 0.0]), 20.0)
        lat, lon = self.geo(894.0, -400.0)
        east, north = self.vision.latlon_to_local_m(*smoother.update((lat, lon, 90.0), 20.1)[:2], *REF)
        self.assertLess(math.hypot(east - 894.0, north + 400.0), 0.5)

    def smooth(self, fixes, dt=0.1, speed=60.0, **start):
        smoother = self.vision.PoseSmoother(speed_mps=speed)
        if start:
            smoother.start((*REF, 100.0), start["heading"], 0.0)
        out = []
        for i, (east, north, alt) in enumerate(fixes, 1):
            lat, lon, up = smoother.update((*self.geo(east, north), alt), i * dt)
            out.append((*self.vision.latlon_to_local_m(lat, lon, *REF), up))
        return np.array(out)

    def test_smoother_follows_fast_flight(self):
        """Політ, швидший за крейсерську швидкість, не вважається викидом."""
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

    def test_smoother_works_for_both_aircraft(self):
        """Cessna (60 м/с) і Rascal (20 м/с): шумні фікси, розворот 20 °/с, перерва 2 с і викиди."""
        for speed in (60.0, 20.0):
            with self.subTest(speed=speed):
                rng = np.random.default_rng(2)
                heading = np.radians(90.0 + np.clip(np.arange(300) - 100, 0, 45) * 2.0)
                true = np.c_[np.cumsum(speed * 0.1 * np.c_[np.sin(heading), np.cos(heading)], axis=0), np.full(300, 100.0)]
                fixes = true + rng.normal(0, 12, true.shape)
                outliers = np.arange(20, 300, 23)
                turn = rng.uniform(0, 2 * np.pi, len(outliers))
                fixes[outliers, :2] += 200 * np.c_[np.cos(turn), np.sin(turn)]
                smoother = self.vision.PoseSmoother(speed_mps=speed)
                smoother.start((*REF, 100.0), 90.0, 0.0)
                error, jumps = np.full(300, np.nan), []
                for i in range(300):
                    if 220 <= i < 240:
                        continue                                  # фіксів немає
                    before = smoother._pos + smoother._vel * (0.1 * (i + 1) - smoother._last_time)
                    lat, lon, up = smoother.update((*self.geo(*fixes[i, :2]), fixes[i, 2]), 0.1 * (i + 1))
                    if i in outliers:
                        jumps.append(np.linalg.norm(smoother._pos - before))
                    error[i] = np.linalg.norm(np.array([*self.vision.latlon_to_local_m(lat, lon, *REF), up]) - true[i])
                self.assertLess(max(jumps), 0.01)                 # жоден викид не змінив прогнозу
                self.assertLess(np.nanmedian(error), 12.0)
                self.assertLess(np.nanmax(error), 60.0)

    def test_gate_scales_with_aircraft_speed(self):
        gate = self.vision.pose_gate_m
        self.assertEqual(gate(60, 0), gate(20, 0))                # похибка фіксу від літака не залежить
        self.assertAlmostEqual((gate(60, 2) - gate(60, 0)) / (gate(20, 2) - gate(20, 0)), 3.0)

    def test_attitude_round_trip(self):
        for angles in ((10.0, -20.0, 45.0), (350.0, 5.0, -50.0), (180.0, 0.0, 0.0)):
            np.testing.assert_allclose(self.vision.attitude_of(self.vision.camera_rotation(*angles)), angles, atol=1e-6)

    def test_pose_with_few_coplanar_points_and_outlier(self):
        """Крен 45°, шість точок в одній площині, одна пара хибна: розв'язок лишається біля істини."""
        v, rng = self.vision, np.random.default_rng(4)
        v.configure_camera(W, H, FOV)
        true_p, true_r = np.array([0.0, 0.0, 110.0]), v.camera_rotation(3.0, -8.0, 45.0)
        world = np.array([[-60, 220, 0], [40, 260, 0], [90, 330, 0], [-20, 400, 0], [10, 180, 0], [60, 210, 0]], float)
        cam = (world - true_p) @ true_r.T
        image = cam[:, :2] / cam[:, 2:] * v.FX + (v.CX, v.CY) + rng.normal(0, 2, (6, 2))
        image[5] += (35, -20)
        p, r, error, _, _ = v.solve_pose(world, image, true_p + (6, -5, 4), v.camera_rotation(5.0, -9.0, 42.0),
                                         np.diag([8.0] * 3 + [math.radians(3.0)] * 3) ** 2)
        self.assertLess(np.linalg.norm(p - true_p), 10.0)
        self.assertGreater(error[5], v.PNP_REPROJECTION_ERROR_PX)

    def test_prediction_follows_commands_without_fix(self):
        """Числення шляху: розворот праворуч за командою, без жодного кадру."""
        self.start()
        lat, lon = self.geo(0.0, 0.0)
        tracker = self.vision.PoseTracker(self.ctrl.landmarks, (lat, lon, 110.0), 0.0, 0.0, 60.0)
        tracker.command = (30.0, 0.0)
        tracker.predict(10.0)
        rate = math.degrees(9.81 * math.tan(math.radians(30)) / 60.0)
        self.assertAlmostEqual(tracker.heading_deg, rate * 10.0, delta=rate)
        self.assertIsNone(tracker.update([], 10.1))

    def test_guidance_reaches_target_inside_turn_circle(self):
        ap, second = sys.modules["autopilote"], sys.modules["autopilote_lookahead"]
        cases = ((0.0, 150.0), (300.0, -200.0), (-400.0, 50.0), (900.0, 300.0))
        for (ahead, side), law in ((c, law) for law in (ap.Autopilote, second.LookaheadAutopilote) for c in cases):
            pilot, pos, heading, roll, best = law(), np.zeros(2), 0.0, 0.0, 1e9
            target = (*self.geo(side, ahead), 100.0)
            for _ in range(1500):
                cmd = pilot.compute_command((*self.geo(*pos), 100.0), target, heading, 60.0)
                roll += (cmd.roll_deg - roll) * 0.2
                heading = (heading + math.degrees(9.81 * math.tan(math.radians(roll)) / 60.0) * 0.1) % 360.0
                pos = pos + 6.0 * np.array([math.sin(math.radians(heading)), math.cos(math.radians(heading))])
                best = min(best, np.linalg.norm(pos - (side, ahead)))
                self.assertLessEqual(abs(cmd.roll_deg), ap.BANK_MAX_DEG)
            self.assertLess(best, 100.0, (ahead, side, law.__name__))

    def test_guidance_law_is_selected_by_parameter(self):
        self.start().params["guidance"] = "lookahead"
        self.ctrl.on_start(self.ctrl.ctx)
        self.assertEqual(type(self.ctrl.autopilot).__name__, "LookaheadAutopilote")
        self.ctrl.ctx.params["guidance"] = "pid"
        with self.assertRaisesRegex(ValueError, "guidance"):
            self.ctrl.on_start(self.ctrl.ctx)

    @staticmethod
    def posterior(tracker, sigma_m):
        """Коваріація пози після вимірювання з похибкою sigma_m і 0,01 рад."""
        return np.linalg.inv(np.linalg.inv(tracker._cov[:6, :6]) + np.diag([sigma_m ** -2] * 3 + [1e4] * 3))

    def test_covariance_follows_motion(self):
        """Похибка, внесена в стан, переноситься так само, як її переносить коваріація."""
        v = self.vision
        self.start()
        def fly(change=np.zeros(11)):
            t = v.PoseTracker(self.ctrl.landmarks, (*REF, 100.0), 40.0, 0.0, 60.0)
            t.command = (35.0, -3.0)
            t.predict(2.0)
            t.wind, t.climb = np.array([3.0, -7.0]) + change[7:9], change[9:].copy()
            t.position, t.speed_mps = t.position + change[:3], t.speed_mps + change[6]
            t.rotation = cv2.Rodrigues(change[3:6])[0] @ t.rotation
            t._cov = np.outer(change, change)
            t.predict(2.1)
            return t
        base = fly()
        with mock.patch.object(v, "DRIFT_SIGMA", (0.0,) * 6), mock.patch.object(v, "TILT_CHANGE_SIGMA", 0.0):
            for i, size in enumerate([1.0] * 3 + [0.02] * 3 + [1.0] * 5):
                t = fly(np.eye(11)[i] * size)
                moved = np.r_[t.position - base.position, cv2.Rodrigues(t.rotation @ base.rotation.T)[0].ravel()]
                np.testing.assert_allclose(np.sqrt(np.diag(t._cov)[:6]), np.abs(moved), rtol=0.05, atol=0.1 * abs(size) if i in (5, 6) else 0.03 * size)

    def test_tracker_learns_sink_in_turn(self):
        """Літак просідає на 2 м/с у крені, хоча тангаж нульовий: наосліп прогноз висоти це враховує."""
        self.start()
        tracker = self.vision.PoseTracker(self.ctrl.landmarks, (*REF, 500.0), 0.0, 0.0, 60.0)
        tracker.command = (45.0, 0.0)
        height, solved = 500.0, {}
        def solve(boxes, position, rotation, age, level):
            change = np.array([0.0, 0.0, solved["z"] - position[2], 0.0, 0.0, 0.0])
            return position + change[:3], rotation, 20, change, self.posterior(tracker, 1.0)
        tracker._solve = solve
        for i in range(1, 401):
            height -= 0.2
            solved["z"] = height
            tracker.update([], 0.1 * i)
        self.assertAlmostEqual(tracker._climb_correction(), -2.0, delta=0.4)
        tracker.predict(60.0)                                       # 20 с без фіксу
        self.assertAlmostEqual(tracker.position[2], height - 40.0, delta=8.0)

    def test_tracker_learns_own_speed(self):
        """Прямий політ на 10 % швидше за крейсерську: швидкість відносно землі (своя + вітер) сходиться до справжньої."""
        self.start(north=-900.0)
        for i in range(150):
            self.see(np.array([0.0, -900.0 + 6.6 * i, 110.0]))
            self.step(i)
        self.assertAlmostEqual(self.ctrl.tracker.speed_mps + self.ctrl.tracker.wind[1], 66.0, delta=1.0)
        self.assertAlmostEqual(self.ctrl.tracker.wind[0], 0.0, delta=0.5)

    def test_tracker_separates_wind_from_speed_in_turn(self):
        """Віраж у вітрі: вітер не обертається з літаком, тож оцінюється окремо від швидкості, і числення враховує знесення."""
        self.start()
        tracker = self.vision.PoseTracker(self.ctrl.landmarks, (*REF, 500.0), 0.0, 0.0, 60.0)
        plane = self.vision.PoseTracker(self.ctrl.landmarks, (*REF, 500.0), 0.0, 0.0, 54.0)
        plane.wind = np.array([3.0, -9.0])
        tracker.command = plane.command = (30.0, 0.0)
        noise = np.random.default_rng(1)
        def solve(boxes, position, rotation, age, level):
            z = np.r_[plane.position + noise.normal(0, 1.0, 3) - position, cv2.Rodrigues(plane.rotation @ rotation.T)[0].ravel()]
            posterior = self.posterior(tracker, 1.0)
            change = posterior @ np.diag([1.0] * 3 + [1e4] * 3) @ z
            return position + change[:3], cv2.Rodrigues(change[3:])[0] @ rotation, 20, change, posterior
        tracker._solve = solve
        for i in range(1, 601):
            plane.predict(0.1 * i)
            tracker.update([], 0.1 * i)
        np.testing.assert_allclose(tracker.wind, plane.wind, atol=1.5)
        self.assertAlmostEqual(tracker.speed_mps, 54.0, delta=1.5)
        plane.predict(80.0)
        tracker.predict(80.0)                                       # 20 с без фіксу
        self.assertLess(np.linalg.norm(tracker.position - plane.position), 40.0)

    def test_guidance_compensates_wind(self):
        """Обидва закони виводять на точку в боковому вітрі; без поправки перший з них летить кривою погоні."""
        ap, la = sys.modules["autopilote"], sys.modules["autopilote_lookahead"]
        def fly(law, wind, told, target=(1500.0, 900.0)):
            pilot, x, y, h, roll, best, length = law(), 0.0, 0.0, 0.0, 0.0, 1e9, 0.0
            for _ in range(600):
                c = pilot.compute_command((*self.geo(x, y), 100.0), (*self.geo(*target), 100.0), h, 60.0, None, wind if told else (0.0, 0.0))
                roll += (c.roll_deg - roll) * 0.2
                h += math.degrees(9.81 * math.tan(math.radians(roll)) / 60.0) * 0.1
                step = (60.0 * math.sin(math.radians(h)) + wind[0], 60.0 * math.cos(math.radians(h)) + wind[1])
                x, y, length = x + 0.1 * step[0], y + 0.1 * step[1], length + 6.0
                best = min(best, math.hypot(x - target[0], y - target[1]))
                if best < 40.0:
                    break
            return best, length
        for law in (ap.Autopilote, la.LookaheadAutopilote):
            for wind in ((0.0, 0.0), (0.0, -15.0), (-15.0, 0.0), (10.0, 10.0)):
                with self.subTest(law=law.__name__, wind=wind):
                    self.assertLess(fly(law, wind, True)[0], 40.0)
        self.assertLess(fly(ap.Autopilote, (10.0, -12.0), True)[1], fly(ap.Autopilote, (10.0, -12.0), False)[1])

    def test_guidance_holds_reduced_speed(self):
        ap = sys.modules["autopilote"]
        def thrust(speed, cruise=60.0):
            return ap.Autopilote().compute_command((*self.geo(0.0, 0.0), 100.0), (*self.geo(0.0, 900.0), 100.0), 0.0, speed, cruise).thrust
        self.assertAlmostEqual(thrust(60.0, None), ap.THRUST_LEVEL)
        self.assertAlmostEqual(thrust(ap.SPEED_FACTOR * 60.0), ap.THRUST_LEVEL)
        self.assertLess(thrust(60.0), ap.THRUST_LEVEL)
        self.assertGreater(thrust(45.0), ap.THRUST_LEVEL)

    def test_guidance_avoids_turn_without_landmarks(self):
        """Ціль позаду: коротший розворот — праворуч, але там немає орієнтирів, тож вибрано лівий."""
        ap = sys.modules["autopilote"]
        target = (*self.geo(30.0, -900.0), 100.0)
        def side(visible):
            pilot = ap.Autopilote()
            pilot.visible_landmarks = visible
            return pilot.compute_command((*self.geo(0.0, 0.0), 100.0), target, 0.0, 60.0).roll_deg
        lon0 = self.geo(0.0, 0.0)[1]
        self.assertGreater(side(None), 0)
        self.assertGreater(side(lambda p, course, roll: 50), 0)
        self.assertLess(side(lambda p, course, roll: 0 if p[1] > lon0 + 1e-4 else 50), 0)

    def test_landmark_heights(self):
        """Схил: із висотами поза точна; пропущена висота береться в сусіда."""
        slope = {str(i): GROUND - 0.06 * c[:, 1].mean() for i, c in enumerate(self.corners)}
        path = self.map_file.with_name("heights.json")
        path.write_text(json.dumps({k: v for k, v in slope.items() if k != "7"}), encoding="utf-8")
        landmarks = self.vision.LandmarkMap.load(self.map_file, path, GROUND)
        self.assertAlmostEqual(landmarks.centres[3, 2], slope["3"] - GROUND, places=6)
        self.assertAlmostEqual(landmarks.centres[7, 2], slope["7"] - GROUND, delta=15.0)
        self.assertTrue((self.vision.LandmarkMap.load(self.map_file).centres[:, 2] == 0).all())
        path.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "немає висот"):
            self.vision.LandmarkMap.load(self.map_file, path, GROUND)

    def test_visible_from_counts_map_in_view(self):
        self.start()
        here = (*self.geo(0.0, -100.0), 110.0)
        self.assertGreater(self.ctrl.landmarks.visible_from(here, 0.0), 20)
        self.assertEqual(self.ctrl.landmarks.visible_from(here, 180.0), 0)

    def test_start_pose_is_required(self):
        ctx = self.start()
        ctx.start_pose = None
        with self.assertRaisesRegex(ValueError, "conditions.start"):
            self.ctrl.on_start(ctx)

    def test_speed_comes_from_manifest(self):
        ctx = self.start()
        del ctx.params["cruise_speed_mps"]
        with self.assertRaisesRegex(ValueError, "cruise_speed_mps"):
            self.ctrl.on_start(ctx)
        ctx.manifest = {"aircraft": [{"tags": ["Target"], "flight_dynamics": {"initial_speed_mps": 60}},
                                     {"tags": ["AutoTracker"], "flight_dynamics": {"initial_speed_mps": 20}}]}
        self.ctrl.on_start(ctx)
        self.assertEqual((self.ctrl.speed_mps, self.ctrl.smoother.speed_mps), (20.0, 20.0))

    def test_bench_checks_actual_start(self):
        start = {"latitude": REF[0], "longitude": REF[1], "altitude": 400.0, "heading_deg": 359.0}
        def truth(north=0.0, alt=400.0, heading=1.0):
            lat, lon = self.geo(0.0, north)
            return {"geo": {"latitude": lat, "longitude": lon, "altitude_m": alt}, "heading_deg": heading}
        self.assertIsNone(start_pose_error(start, truth(north=5.0)))
        for bad in (truth(north=60.0), truth(alt=300.0), truth(heading=90.0)):
            self.assertIn("не збігається", start_pose_error(start, bad))


if __name__ == "__main__":
    unittest.main()

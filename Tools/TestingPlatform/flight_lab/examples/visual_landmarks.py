"""
Алгоритм візуальної навігації за орієнтирами на стенді: YOLO -> зіставлення з відомими точками ->
PnP -> згладжування -> visual_autopilote/autopilote.py. Логіка алгоритму не змінена; тут лише
адаптер «Observation -> Command» і перемикання точок маршруту.

Відмінність від uav_fly_test.py: детектор працює синхронно, а оцінка положення рахується один раз
на кожен НОВИЙ кадр. Затримку обробки задає стенд (simulation.lockstep.latency_s), тож вона не
залежить від відеокарти.

    uavlab run examples/visual_landmarks.py -c test_configs/visual_landmarks.yaml
"""

import math
import sys
from pathlib import Path

from uavlab import Command, Controller

VISUAL_DIR = Path(__file__).resolve().parents[2] / "custom_objects_dataset" / "visual_autopilote"
sys.path.append(str(VISUAL_DIR))  # append: копії модулів поруч (uavlab improve) мають пріоритет
import autopilote  # noqa: E402
import landmark_pnp as vision  # noqa: E402
from common import latlon_to_local_m  # noqa: E402

LANDMARK_TOPICS = ("cesium_objects", "custom_objects")


class VisualLandmarks(Controller):
    rate_hz = 10

    def on_start(self, ctx):
        self.waypoints = [tuple(wp) for wp in ctx.params.get("waypoints", [])]
        if not self.waypoints:
            raise ValueError("controller_params.waypoints порожній")
        flags = ctx.manifest.get("sensor_flags")
        if flags is not None and not (flags.get("camera") and (flags.get("custom_objects") or flags.get("cesium_objects"))):
            raise ValueError("у меню Unreal вимкнено камеру або орієнтири (custom_objects / cesium_objects) — політ був би без зору")
        self.radius_m = float(ctx.params.get("waypoint_radius_m", 100.0))
        self.hfov_deg = float(ctx.params.get("camera_hfov_deg", 90.0))
        self.cruise_thrust = float(ctx.params.get("cruise_thrust", 0.70))
        self._override(autopilote, ctx, "autopilote_overrides")
        self._override(vision, ctx, "vision_overrides")
        self.detect = self._load_detector(ctx)

        self.autopilot = autopilote.Autopilote()
        self.smoother = vision.PoseSmoother()
        self.index = 0
        self.reference = None      # опорна точка локальної площини: центр перших видимих орієнтирів
        self.frame_shape = None
        self.last_frame = None

    @staticmethod
    def _override(module, ctx, key):
        """controller_params.<key>: {КОНСТАНТА: значення} — підміна констант модуля лише на цей тест."""
        for name, value in (ctx.params.get(key) or {}).items():
            if not hasattr(module, name):
                raise ValueError(f"{key}: невідома константа {name}")
            setattr(module, name, value)
            ctx.event("override", module=module.__name__, name=name, value=value)

    def _load_detector(self, ctx):
        from ultralytics import YOLO

        weights = Path(ctx.params.get("weights") or VISUAL_DIR / "full-set-best.pt")
        if not weights.is_file():
            raise FileNotFoundError(f"weights: файл не знайдено: {weights}")
        model = YOLO(str(weights))
        ctx.event("detector", weights=str(weights), classes=len(model.names))

        def detect(frame):
            boxes = model.predict(frame, verbose=False, conf=vision.CONF_THRESHOLD)[0].boxes
            return [(int(c), p, tuple(b)) for c, p, b in zip(boxes.cls.tolist(), boxes.conf.tolist(), boxes.xyxy.tolist())]
        return detect

    def _locate(self, obs, landmarks):
        """(сирий фікс, згладжений фікс, кількість детекцій, кількість зіставлень) за поточним кадром."""
        frame = obs.camera
        if self.frame_shape != frame.shape:
            self.frame_shape = frame.shape
            vision.configure_camera(frame.shape[1], frame.shape[0], self.hfov_deg)
        matches = vision.build_matches(self.detect(frame), landmarks)
        matched = sum(m[-1] is not None for m in matches)
        raw = vision.estimate_drone_position(matches, *self.reference)
        return raw, self.smoother.update(raw, obs.t) if raw is not None else None, len(matches), matched

    def step(self, obs):
        landmarks = [lm for topic in LANDMARK_TOPICS if isinstance(obs.get(topic), dict)
                     for lm in vision.landmarks_from_dict(obs.get(topic))]
        if self.reference is None and landmarks:
            self.reference = (sum(lm.latitude for lm in landmarks) / len(landmarks),
                              sum(lm.longitude for lm in landmarks) / len(landmarks))

        frame_bytes = obs.get("camera")
        position = None
        if self.reference is not None and frame_bytes is not None and frame_bytes != self.last_frame:
            self.last_frame = frame_bytes
            raw, position, detections, matched = self._locate(obs, landmarks)
            self.ctx.log("detections", detections)
            self.ctx.log("matches", matched)
            for prefix, fix in (("raw", raw), ("est", position)):
                if fix is not None:
                    for name, value in zip(("lat", "lon", "alt_m"), fix):
                        self.ctx.log(f"{prefix}_{name}", float(value))
        self.ctx.log("landmarks_visible", len(landmarks))
        self.ctx.log("has_fix", position is not None)
        if position is not None:
            self.ctx.map_marker("estimate", position[0], position[1], "оцінка", "purple")
            self._advance(position, obs.t)
        self.ctx.log("waypoints_reached", self.index)

        if self.reference is None or self.index >= len(self.waypoints):
            self.ctx.log("status", "no landmarks yet" if self.reference is None else "mission complete")
            return Command(thrust=self.cruise_thrust)

        cmd = self.autopilot.compute_command(position, self.waypoints[self.index])
        self.ctx.log("status", cmd.status)
        self.ctx.log("dist_to_wp_m", cmd.dist_m)
        self.ctx.log("est_heading_deg", cmd.heading_deg)
        self.ctx.log("bearing_deg", cmd.bearing_deg)
        return Command(cmd.roll_deg, cmd.pitch_deg, cmd.yaw_rate_deg_s, cmd.thrust)

    def _advance(self, position, t):
        lat, lon, alt = self.waypoints[self.index] if self.index < len(self.waypoints) else (None,) * 3
        if lat is None:
            return
        east, north = latlon_to_local_m(lat, lon, position[0], position[1])
        if math.sqrt(east ** 2 + north ** 2 + (alt - position[2]) ** 2) <= self.radius_m:
            self.ctx.event("waypoint_reached", index=self.index, t=t)
            self.index += 1

    def is_done(self, obs):
        return self.index >= len(self.waypoints)

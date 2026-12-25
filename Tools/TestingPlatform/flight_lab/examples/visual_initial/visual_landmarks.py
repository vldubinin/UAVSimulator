"""
Алгоритм візуальної навігації за орієнтирами на стенді: YOLO -> зіставлення з картою орієнтирів ->
PnP -> згладжування -> visual_autopilote/autopilote.py. Тут адаптер «Observation -> Command» і
перемикання точок маршруту.

Де орієнтир має бути в кадрі, алгоритм рахує сам: проєктує карту (landmark_map) з власної оцінки пози
(landmark_pnp.PoseTracker). Топіки cesium_objects / custom_objects, пікселі яких симулятор рахує зі
справжнього положення камери, не використовуються. На старті поза відома: conditions.start тесту.
Висоти маршруту й оцінки — над землею (рівень орієнтирів = ground_altitude_m над еліпсоїдом).

Відмінність від uav_fly_test.py: детектор працює синхронно, а оцінка положення рахується один раз
на кожен НОВИЙ кадр. Затримку обробки задає стенд (simulation.lockstep.latency_s), тож вона не
залежить від відеокарти.

    uavlab run examples/visual_landmarks.py -c test_configs/visual_landmarks.yaml
"""

import math
import sys
from pathlib import Path

import uavlab
from uavlab import Command, Controller

# Від пакета стенда, а не від цього файлу: uavlab improve запускає копію алгоритму з іншої теки.
TOOLS_DIR = Path(uavlab.__file__).resolve().parents[2]
VISUAL_DIR = TOOLS_DIR / "custom_objects_dataset" / "visual_autopilote"
sys.path.append(str(VISUAL_DIR))  # append: копії модулів поруч (uavlab improve) мають пріоритет
import autopilote  # noqa: E402
import landmark_pnp as vision  # noqa: E402
from common import latlon_to_local_m  # noqa: E402

DEFAULT_MAP = TOOLS_DIR / "attitude_control" / "marker" / "map_objects.json"


class VisualLandmarks(Controller):
    rate_hz = 10

    def on_start(self, ctx):
        self.waypoints = [tuple(wp) for wp in ctx.params.get("waypoints", [])]
        if not self.waypoints:
            raise ValueError("controller_params.waypoints порожній")
        flags = ctx.manifest.get("sensor_flags")
        if flags is not None and not flags.get("camera"):
            raise ValueError("у меню Unreal вимкнено камеру — політ був би без зору")
        if ctx.start_pose is None:
            raise ValueError("потрібна відома точка старту: задайте conditions.start у конфігу тесту")
        self.start_pose = ctx.start_pose
        self.speed_mps = self._cruise_speed(ctx)
        self.ground_m = float(ctx.params.get("ground_altitude_m", 0.0))
        self.radius_m = float(ctx.params.get("waypoint_radius_m", 100.0))
        self.hfov_deg = float(ctx.params.get("camera_hfov_deg", 90.0))
        self.cruise_thrust = float(ctx.params.get("cruise_thrust", 0.70))
        self._override(autopilote, ctx, "autopilote_overrides")
        self._override(vision, ctx, "vision_overrides")
        self.detect = self._load_detector(ctx)

        self.autopilot = autopilote.Autopilote()
        self.smoother = vision.PoseSmoother()
        self.landmarks = vision.LandmarkMap.load(ctx.params.get("landmark_map") or DEFAULT_MAP)
        self.tracker = None        # створюється на першому кроці: потрібен час симуляції
        self.index = 0
        self.frame_shape = None
        self.last_frame = None

    @staticmethod
    def _cruise_speed(ctx):
        """controller_params.cruise_speed_mps, інакше швидкість на старті апарата з маніфесту."""
        speed = ctx.params.get("cruise_speed_mps")
        for aircraft in ctx.manifest.get("aircraft") or []:
            if speed is None and "AutoTracker" in (aircraft.get("tags") or []):
                speed = (aircraft.get("flight_dynamics") or {}).get("initial_speed_mps")
        if speed is None or float(speed) <= 0:
            raise ValueError("невідома крейсерська швидкість: задайте controller_params.cruise_speed_mps")
        return float(speed)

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

    def _locate(self, obs):
        """(сирий фікс, згладжений фікс, кількість детекцій) за поточним кадром."""
        frame = obs.camera
        if self.frame_shape != frame.shape:
            self.frame_shape = frame.shape
            vision.configure_camera(frame.shape[1], frame.shape[0], self.hfov_deg)
        detections = self.detect(frame)
        raw = self.tracker.update(detections, obs.t)
        return raw, self.smoother.update(raw, obs.t) if raw is not None else None, len(detections)

    def step(self, obs):
        if self.tracker is None:
            s = self.start_pose
            position = (s["latitude"], s["longitude"], s["altitude"] - self.ground_m)
            self.tracker = vision.PoseTracker(self.landmarks, position, s["heading_deg"], obs.t, self.speed_mps)

        frame_bytes = obs.get("camera")
        position = None
        if frame_bytes is not None and frame_bytes != self.last_frame:
            self.last_frame = frame_bytes
            raw, position, detections = self._locate(obs)
            self.ctx.log("detections", detections)
            self.ctx.log("matches", self.tracker.matched)
            self.ctx.log("landmarks_visible", self.tracker.expected)
            for prefix, fix in (("raw", raw), ("est", position)):
                if fix is not None:  # висота в журналі — над еліпсоїдом, як у ground truth
                    for name, value in zip(("lat", "lon", "alt_m"), (fix[0], fix[1], fix[2] + self.ground_m)):
                        self.ctx.log(f"{prefix}_{name}", float(value))
        self.ctx.log("has_fix", position is not None)
        if position is not None:
            self.ctx.map_marker("estimate", position[0], position[1], "оцінка", "purple")
            self._advance(position, obs.t)
        self.ctx.log("waypoints_reached", self.index)

        if self.index >= len(self.waypoints):
            self.ctx.log("status", "mission complete")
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

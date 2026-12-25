"""
Супровід рухомої цілі за камерою: ціль у кадрі -> кути на неї та дальність -> крен, тангаж, тяга.

controller_params.method:
    csrt | kcf  — класичний трекер OpenCV (потрібен opencv-contrib-python). Нейромережі немає; ціль, яку
                  трекер загубив, повторно не шукається. Рамка трекера показує лише напрямок: її розмір за
                  віддаленням цілі не встигає, тому розмах цілі вимірюється за її темним силуетом (silhouette_span).
    detector    — YOLO (клас target_class) + фільтр Калмана: пропуски детектора перекриває прогноз.

На старті ціль попереду на initial_range_m (так її ставить стенд: aircraft.target_spawn_offset_m); далі
алгоритм має лише камеру та власні крен і тангаж (attitude_indicator).

    uavlab run examples/visual_pursuit.py -c test_configs/visual_pursuit.yaml
"""

import math
from pathlib import Path

import numpy as np

import uavlab
from uavlab import Command, Controller

ROLL_GAIN, ROLL_RATE_GAIN, ROLL_MAX_DEG = 1.5, 1.0, 40.0      # град. крену на град. азимута цілі (і на град./с)
PITCH_GAIN, PITCH_MAX_DEG = 0.6, 12.0                         # град. тангажа на град. кута місця цілі
THRUST_CRUISE, THRUST_GAIN, THRUST_RATE_GAIN = 0.6, 0.004, 0.02  # тяга на метр і на м/с похибки дальності
SPAN_GAIN = 0.1                                               # згладжування розмаху силуету, частка за кадр
RATE_DECAY_S = 1.0                                            # стала часу згасання
LOST_AFTER_S = 3.0                                            # стільки діє прогноз без вимірювань


def silhouette_span(frame, cx, cy, width):
    """Розмах темного тонкого силуету (крила) навколо точки (cx, cy), пікселі; None — не видно. width — очікуваний розмах."""
    import cv2

    half = int(max(30, 1.1 * width))
    gray = cv2.copyMakeBorder(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), half, half, half, half, cv2.BORDER_REPLICATE)
    patch = gray[int(cy):int(cy) + 2 * half, int(cx):int(cx) + 2 * half]
    if cx < 0 or cy < 0 or patch.shape != (2 * half, 2 * half):
        return None
    dark = cv2.morphologyEx(patch, cv2.MORPH_BLACKHAT, np.ones((9, 9), np.uint8))
    ys, xs = np.nonzero(dark > max(40, 0.35 * dark.max()))
    near = np.abs(ys - half) < 0.35 * width + 6
    radius = np.sort(np.hypot(xs[near] - half, ys[near] - half))
    if len(radius) < 5:
        return None
    gaps = np.flatnonzero(np.diff(np.r_[0.0, radius]) > max(5.0, 0.25 * width))  # за великим розривом — уже не ціль
    return 2.0 * radius[max(gaps[0] - 1, 0) if len(gaps) else -1]


class AngleFilter:
    """Калман зі сталою швидкістю для (азимут, кут місця, логарифм дальності), незалежно за осями."""

    NOISE = np.array([0.7, 0.7, 0.12])        # СКВ вимірювання: град., град., частка дальності
    ACCEL = np.array([8.0, 8.0, 0.15])        # СКВ прискорення цілі в цих координатах

    def __init__(self, first):
        self.x = np.array([first, np.zeros(3)], dtype=float)  # значення, швидкості
        self.p = np.zeros((3, 2, 2))
        self.p[:, 0, 0], self.p[:, 1, 1] = self.NOISE ** 2, np.array([5.0, 5.0, 0.1]) ** 2

    def predict(self, dt):
        f = np.array([[1.0, dt], [0.0, math.exp(-dt / RATE_DECAY_S)]])  # швидкість кута згасає: інакше прогноз без вимірювань відлітає
        g = np.array([dt * dt / 2.0, dt])
        self.x = f @ self.x
        self.p = f @ self.p @ f.T + self.ACCEL[:, None, None] ** 2 * np.outer(g, g)

    def distance(self, z):
        """Відхилення вимірювання від прогнозу в СКВ, найбільше за осями."""
        return float(np.max(np.abs(z - self.x[0]) / np.sqrt(self.p[:, 0, 0] + self.NOISE ** 2)))

    def update(self, z):
        gain = self.p[:, :, 0] / (self.p[:, 0, 0] + self.NOISE ** 2)[:, None]
        self.x = self.x + gain.T * (z - self.x[0])
        self.p = self.p - gain[:, :, None] * self.p[:, None, 0, :]


class VisualPursuit(Controller):
    rate_hz = 10

    def on_start(self, ctx):
        p = ctx.params
        self.method = str(p.get("method", "detector"))
        self.range_m = float(p.get("desired_range_m", 100.0))
        self.initial_range_m = float(p.get("initial_range_m", 100.0))
        self.span_m = float(p.get("target_span_m", 11.0))
        self.hfov = math.radians(float(p.get("camera_hfov_deg", 90.0)))
        self.filter, self.tracker, self.last_frame, self.time = None, None, None, None
        self.seen_time, self.span_px = None, None
        if self.method == "detector":
            self.detect = self._load_detector(p)
        elif self.method in ("csrt", "kcf"):
            self._make_tracker()  # помилка про відсутній пакет — до старту польоту
        else:
            raise ValueError(f"method: csrt | kcf | detector, а не {self.method}")

    def _make_tracker(self):
        import cv2

        name = f"Tracker{self.method.upper()}_create"
        make = getattr(cv2, name, None) or getattr(getattr(cv2, "legacy", None), name, None)
        if make is None:
            raise RuntimeError("немає трекера OpenCV: встановіть opencv-contrib-python замість opencv-python")
        return make()

    @staticmethod
    def _load_detector(p):
        from ultralytics import YOLO

        weights = p.get("weights")
        if weights and not Path(weights).is_absolute():  # відносний шлях — від теки flight_lab, а не від поточної
            weights = Path(uavlab.__file__).resolve().parents[1] / weights
        if not weights or not Path(weights).is_file():
            raise FileNotFoundError(f"weights: файл не знайдено: {weights}")
        model = YOLO(str(weights))
        wanted = [i for i, name in model.names.items() if name == p.get("target_class", "airplane")]
        if not wanted:
            raise ValueError(f"target_class: детектор не знає такого класу ({p.get('target_class', 'airplane')})")
        size, conf = int(p.get("detector_imgsz", 640)), float(p.get("detector_conf", 0.05))

        def detect(frame):
            boxes = model.predict(frame, verbose=False, conf=conf, imgsz=size, classes=wanted)[0].boxes
            return [(x1, y1, x2 - x1, y2 - y1) for x1, y1, x2, y2 in boxes.xyxy.tolist()]
        return detect

    def _measure(self, box, roll_deg, shape):
        """Рамка (x, y, w, h) -> (азимут, кут місця, ln дальності) відносно носа літака, без впливу крену."""
        h, w = shape[:2]
        focal = w / 2.0 / math.tan(self.hfov / 2.0)
        right, up = (box[0] + box[2] / 2.0 - w / 2.0) / focal, (h / 2.0 - box[1] - box[3] / 2.0) / focal
        c, s = math.cos(math.radians(roll_deg)), math.sin(math.radians(roll_deg))
        right, up = right * c + up * s, up * c - right * s
        size = max(math.hypot(box[2], box[3]), 1.0)
        return np.array([math.degrees(math.atan(right)), math.degrees(math.atan(up)), math.log(focal * self.span_m / size)])

    def _find(self, frame, roll_deg, dt):
        """Вимірювання цілі в новому кадрі або None."""
        if self.method == "detector":
            found = [self._measure(b, roll_deg, frame.shape) for b in self.detect(frame)]
            if self.filter is None:
                expected = np.array([0.0, 0.0, math.log(self.initial_range_m)])
                return min(found, key=lambda z: abs(z - expected)[:2].sum(), default=None)
            best = min(found, key=self.filter.distance, default=None)
            return best if best is not None and self.filter.distance(best) < 4.0 else None
        if self.tracker is None:
            h, w = frame.shape[:2]
            bw = w / 2.0 / math.tan(self.hfov / 2.0) * self.span_m / self.initial_range_m
            bh = max(0.35 * bw, 8.0)
            self.tracker = self._make_tracker()
            box = tuple(int(round(v)) for v in (w / 2.0 - bw / 2.0, h / 2.0 - bh / 2.0, bw, bh))
            self.tracker.init(frame, box)
            self.span_px = bw
            return self._measure(box, roll_deg, frame.shape)
        ok, box = self.tracker.update(frame)
        if not ok:
            return None
        cx, cy = box[0] + box[2] / 2.0, box[1] + box[3] / 2.0
        span = silhouette_span(frame, cx, cy, self.span_px)
        if span is not None and 0.6 * self.span_px < span < 1.6 * self.span_px:
            self.span_px += SPAN_GAIN * (span - self.span_px)
        return self._measure((cx - self.span_px / 2.0, cy, self.span_px, 0.0), roll_deg, frame.shape)

    def step(self, obs):
        attitude = obs.get("attitude_indicator")
        if not isinstance(attitude, dict):
            raise ValueError("немає сенсора attitude_indicator — увімкніть його в меню Unreal")
        dt = 0.0 if self.time is None else obs.t - self.time
        self.time = obs.t
        if self.filter is not None:
            self.filter.predict(dt)

        raw = obs.get("camera")
        measured = None
        if raw is not None and raw != self.last_frame:
            self.last_frame = raw
            measured = self._find(obs.camera, attitude["roll_deg"], dt)
        if measured is not None:
            self.seen_time = obs.t
            if self.filter is None:
                self.filter = AngleFilter(measured)
            else:
                self.filter.update(measured)

        tracking = self.filter is not None and obs.t - self.seen_time <= LOST_AFTER_S
        self.ctx.log("target_measured", measured is not None)
        self.ctx.log("target_tracked", tracking)
        if not tracking:
            self.filter = None if self.method == "detector" else self.filter
            self.ctx.log("status", "target lost — level flight")
            return Command(thrust=THRUST_CRUISE)

        (azimuth, elevation, log_range), (azimuth_rate, _, log_rate) = self.filter.x
        distance = math.exp(log_range)
        for name, value in (("target_azimuth_deg", azimuth), ("target_elevation_deg", elevation), ("target_range_m", distance)):
            self.ctx.log(name, float(value))
        self.ctx.log("status", "pursuit")
        roll = ROLL_GAIN * azimuth + ROLL_RATE_GAIN * azimuth_rate
        pitch = attitude["pitch_deg"] + PITCH_GAIN * elevation
        thrust = THRUST_CRUISE + THRUST_GAIN * (distance - self.range_m) + THRUST_RATE_GAIN * log_rate * distance
        return Command(float(np.clip(roll, -ROLL_MAX_DEG, ROLL_MAX_DEG)), float(np.clip(pitch, -PITCH_MAX_DEG, PITCH_MAX_DEG)),
                       0.0, float(np.clip(thrust, 0.2, 1.0)))

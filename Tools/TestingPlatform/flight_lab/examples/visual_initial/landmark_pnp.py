"""
Візуальне позиціювання за орієнтирами: зіставлення детекцій з відомими точками, PnP, згладжування.
Без мережі, вікон і детектора — спільний код для uav_fly_test.py та адаптера стенда
(flight_lab/examples/visual_landmarks.py).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

from common import Position, latlon_to_local_m, local_m_to_latlon

# Внутрішні параметри камери — CameraFrameComponent завжди віддає 640x480,
# HFOV=90° -> fx=fy=320px, головна точка в центрі кадру, дисторсія відсутня.
IMG_W, IMG_H = 640, 480
FX = FY = 320.0
CX, CY = IMG_W / 2.0, IMG_H / 2.0
CAMERA_MATRIX = np.array([[FX, 0, CX], [0, FY, CY], [0, 0, 1]], dtype=np.float64)
DIST_COEFFS = np.zeros(4, dtype=np.float64)

MIN_PNP_POINTS = 6       # запас понад мінімальні 4 точки EPnP — щоб RANSAC міг відкинути 1-2 хибні
PNP_REPROJECTION_ERROR_PX = 8.0  # поріг inlier'а для cv2.solvePnPRansac, пікселі
MAX_POSE_SPEED_MPS = 60.0  # фізично неможливий "стрибок" сирого PnP-фіксу відкидається

CONF_THRESHOLD: float = 0.25

# Поріг зіставлення детекції з орієнтиром: частка діагоналі кадру.
MATCH_MAX_DIST_FRAC: float = 0.15
MATCH_MAX_DIST_PX: float = MATCH_MAX_DIST_FRAC * math.hypot(IMG_W, IMG_H)


def configure_camera(width: int, height: int, hfov_deg: float) -> None:
    """Перераховує внутрішні параметри й поріг зіставлення під фактичний розмір кадру та кут огляду."""
    global IMG_W, IMG_H, FX, FY, CX, CY, CAMERA_MATRIX, MATCH_MAX_DIST_PX
    IMG_W, IMG_H = width, height
    FX = FY = (width / 2.0) / math.tan(math.radians(hfov_deg) / 2.0)
    CX, CY = width / 2.0, height / 2.0
    CAMERA_MATRIX = np.array([[FX, 0, CX], [0, FY, CY], [0, 0, 1]], dtype=np.float64)
    MATCH_MAX_DIST_PX = MATCH_MAX_DIST_FRAC * math.hypot(width, height)


Detection = tuple[int, float, tuple[float, float, float, float]]  # (cls_id, conf, xyxy)


# ── Відомі орієнтири (cesium_objects / custom_objects) ──────────────────────

class Landmark:
    __slots__ = ("id", "latitude", "longitude", "altitude", "pixel_x", "pixel_y")

    def __init__(self, id_: str, latitude: float, longitude: float, altitude: float,
                 pixel_x: float, pixel_y: float) -> None:
        self.id = id_
        self.latitude = latitude
        self.longitude = longitude
        self.altitude = altitude
        self.pixel_x = pixel_x
        self.pixel_y = pixel_y


def parse_landmarks(payload: bytes) -> list[Landmark]:
    """Розбирає payload cesium_objects/custom_objects у список видимих орієнтирів."""
    try:
        data = json.loads(payload.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return []
    return landmarks_from_dict(data)


def landmarks_from_dict(data: dict) -> list[Landmark]:
    landmarks: list[Landmark] = []
    for obj in data.get("objects", []):
        if not obj.get("visible", True):
            continue
        px, py = obj.get("pixel_x", -1), obj.get("pixel_y", -1)
        if px < 0 or py < 0:
            continue
        landmarks.append(Landmark(
            obj.get("id", ""), obj.get("latitude", 0.0), obj.get("longitude", 0.0),
            obj.get("altitude", 0.0), px, py,
        ))
    return landmarks


def match_detection_to_landmark(
    cx_px: float, cy_px: float, landmarks: list[Landmark], used: set[str]
) -> Optional[Landmark]:
    """Найближчий (у пікселях) ще не використаний орієнтир у межах MATCH_MAX_DIST_PX."""
    best: Optional[Landmark] = None
    best_dist = math.inf
    for lm in landmarks:
        if lm.id in used:
            continue
        d = math.hypot(cx_px - lm.pixel_x, cy_px - lm.pixel_y)
        if d < best_dist:
            best_dist, best = d, lm
    if best is not None and best_dist <= MATCH_MAX_DIST_PX:
        return best
    return None


# Один запис зіставлення: (cls_id, conf, xyxy, cx_px, cy_px, landmark|None).
Match = tuple[int, float, tuple[float, float, float, float], float, float, Optional[Landmark]]


def build_matches(detections: list[Detection], landmarks: list[Landmark]) -> list[Match]:
    used: set[str] = set()
    out: list[Match] = []
    for cls_id, conf, xyxy in detections:
        x1, y1, x2, y2 = xyxy
        cx_px, cy_px = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        match = match_detection_to_landmark(cx_px, cy_px, landmarks, used)
        if match is not None:
            used.add(match.id)
        out.append((cls_id, conf, xyxy, cx_px, cy_px, match))
    return out


# ── PnP-оцінка власної позиції дрона ─────────────────────────────────────────

def estimate_drone_position(
    matches: list[Match], ref_lat: float, ref_lon: float
) -> Optional[Position]:
    """
    cv2.solvePnPRansac замість "голого" solvePnP: один хибний 2D-3D збіг здатен
    зіпсувати ввесь розв'язок EPnP. RANSAC підбирає найбільшу узгоджену
    підмножину точок (inliers, поріг PNP_REPROJECTION_ERROR_PX) і рахує позу
    лише по ній, ігноруючи викиди.
    """
    pnp_pairs = [(cx, cy, lm) for _, _, _, cx, cy, lm in matches if lm is not None]
    if len(pnp_pairs) < MIN_PNP_POINTS:
        return None

    image_pts = np.array([[cx, cy] for cx, cy, _ in pnp_pairs], dtype=np.float64)
    world_pts = np.array([
        (*latlon_to_local_m(lm.latitude, lm.longitude, ref_lat, ref_lon), lm.altitude)
        for _, _, lm in pnp_pairs
    ], dtype=np.float64)

    ok, rvec, tvec, inliers = cv2.solvePnPRansac(
        world_pts, image_pts, CAMERA_MATRIX, DIST_COEFFS,
        reprojectionError=PNP_REPROJECTION_ERROR_PX, confidence=0.99, iterationsCount=200,
        flags=cv2.SOLVEPNP_EPNP,
    )
    if not ok or inliers is None or len(inliers) < 4:
        return None

    R, _ = cv2.Rodrigues(rvec)
    cam_pos = (-R.T @ tvec).flatten()  # позиція камери у світових (схід, північ, вгору) координатах
    lat, lon = local_m_to_latlon(cam_pos[0], cam_pos[1], ref_lat, ref_lon)
    alt = cam_pos[2]
    if not all(math.isfinite(v) for v in (lat, lon, alt)):
        return None
    return lat, lon, alt


@dataclass
class PoseSmoother:
    """
    Експоненційне згладжування сирої PnP-позиції (lat/lon/alt), з попереднім
    відсіюванням фізично неможливих "стрибків" (implied_speed > MAX_POSE_SPEED_MPS):
    навіть після RANSAC поодинокий кадр може дати позицію, що "телепортує"
    дрона на сотні метрів. Такий сирий фікс просто ігнорується — повертається
    попередня згладжена оцінка.
    """
    alpha: float = 0.25  # менше -> сильніше згладжування, повільніша реакція на реальний рух
    lat: Optional[float] = None
    lon: Optional[float] = None
    alt: Optional[float] = None
    _last_time: Optional[float] = None

    def update(self, raw: Position, now: float) -> Position:
        raw_lat, raw_lon, raw_alt = raw
        if self.lat is None:
            self.lat, self.lon, self.alt, self._last_time = raw_lat, raw_lon, raw_alt, now
            return self.lat, self.lon, self.alt

        dt = now - self._last_time if self._last_time is not None else 0.0
        if dt > 1e-3:
            east, north = latlon_to_local_m(raw_lat, raw_lon, self.lat, self.lon)
            implied_speed = math.hypot(east, north, raw_alt - self.alt) / dt
            if implied_speed > MAX_POSE_SPEED_MPS:
                return self.lat, self.lon, self.alt  # відкидаємо викид, лишаємо попередню оцінку

        self.lat = self.alpha * raw_lat + (1.0 - self.alpha) * self.lat
        self.lon = self.alpha * raw_lon + (1.0 - self.alpha) * self.lon
        self.alt = self.alpha * raw_alt + (1.0 - self.alpha) * self.alt
        self._last_time = now
        return self.lat, self.lon, self.alt


# ── Відстеження пози за картою орієнтирів ────────────────────────────────────
# Очікуване положення орієнтирів у кадрі рахується з ВЛАСНОЇ оцінки пози, а не зі справжнього
# положення камери. Потрібні лише карта орієнтирів і відома поза на старті.

TRACK_RADII_PX = (40.0, 12.0)    # допуск зіставлення рамок: грубий прохід, потім уточнення
TRACK_MAX_RANGE_M = 1500.0       # дальші орієнтири детектор майже не бачить
TRACK_MIN_INLIER_FRAC = 0.5      # менша узгоджена частка зіставлень — хибний фікс
CRUISE_SPEED_MPS = 60.0          # типова швидкість для прогнозу пози
GATE_NOISE_M = 60.0              # допустиме відхилення пози від прогнозу
GATE_SPEED_FRACTION = 0.5        # зростання цього допуску з часом, частка швидкості
# Коли звичайний прогноз не дав фіксу, перевіряються ці повороти камери: (крен, тангаж, курс), град.
TRACK_RECOVERY_DEG = ((-6, 0, 0), (6, 0, 0), (-12, 0, 0), (12, 0, 0), (-20, 0, 0), (20, 0, 0),
                      (0, -4, 0), (0, 4, 0), (0, 0, -4), (0, 0, 4))
TRACK_RECOVERY_MIN_INLIERS = 12  # перебір поворотів легше дає випадковий збіг, тому вимога суворіша


def pose_gate_m(speed_mps: float, since_fix_s: float) -> float:
    """Допустиме відхилення фіксу від прогнозу через since_fix_s секунд після останнього прийнятого."""
    return GATE_NOISE_M + GATE_SPEED_FRACTION * speed_mps * max(since_fix_s, 0.0)


@dataclass
class LandmarkMap:
    """Карта: контури орієнтирів у локальній площині (схід, північ, 0). Висота 0 — рівень землі."""
    ref: tuple[float, float]
    footprints: np.ndarray  # (N, 4, 3)
    centres: np.ndarray     # (N, 3)

    @classmethod
    def load(cls, path) -> "LandmarkMap":
        """Формат map_objects.json: [{"elementId", "bbox": {x_min, x_max, y_min, y_max}}, ...]."""
        with open(path, encoding="utf-8") as f:
            corners = [[(c["latitude"], c["longitude"]) for c in obj["bbox"].values()] for obj in json.load(f)]
        geo = np.array(corners, dtype=np.float64)
        if geo.ndim != 3 or geo.shape[1:] != (4, 2):
            raise ValueError(f"{path}: очікується список орієнтирів із чотирма кутами bbox")
        ref = tuple(geo.mean(axis=(0, 1)))
        footprints = np.array([[(*latlon_to_local_m(lat, lon, *ref), 0.0) for lat, lon in obj] for obj in geo])
        return cls(ref, footprints, footprints.mean(axis=1))


def camera_rotation(heading_deg: float, pitch_deg: float = 0.0, roll_deg: float = 0.0) -> np.ndarray:
    """Матриця «світ (схід, північ, вгору) -> камера (праворуч, вниз, вперед)»."""
    h, p, r = (math.radians(v) for v in (heading_deg, pitch_deg, roll_deg))
    forward = np.array([math.sin(h) * math.cos(p), math.cos(h) * math.cos(p), math.sin(p)])
    right = np.array([math.cos(h), -math.sin(h), 0.0])
    up = np.cross(right, forward)
    return np.array([right * math.cos(r) - up * math.sin(r), -(right * math.sin(r) + up * math.cos(r)), forward])


class PoseTracker:
    """Прогноз пози -> проєкція карти -> зіставлення рамок -> PnP. Висоти — над рівнем орієнтирів."""

    def __init__(self, landmarks: LandmarkMap, start: Position, heading_deg: float, now: float,
                 speed_mps: float = CRUISE_SPEED_MPS) -> None:
        self.map = landmarks
        self.speed_mps = speed_mps  # прогноз руху: уздовж осі камери з цією швидкістю
        self.position = np.array([*latlon_to_local_m(start[0], start[1], *landmarks.ref), start[2]])
        self.rotation = camera_rotation(heading_deg)
        self.time = now        # час, якому відповідає поза
        self.expected = 0      # скільки орієнтирів карти очікувалося в кадрі
        self.matched = 0       # скільки зіставлено в останньому проході

    def update(self, detections: list[Detection], now: float) -> Optional[Position]:
        """Нова позиція (lat, lon, висота) або None; без фіксу наступний прогноз — від останньої вдалої пози."""
        dt = max(now - self.time, 0.0)
        boxes = np.array([d[2] for d in detections], dtype=np.float64).reshape(-1, 4)
        predicted = self.position + self.rotation[2] * self.speed_mps * dt
        solved = self._solve(boxes, predicted, self.rotation, dt)
        expected, matched = self.expected, self.matched
        if solved is None and len(boxes) >= MIN_PNP_POINTS:
            for roll, pitch, yaw in TRACK_RECOVERY_DEG:
                turn, _ = cv2.Rodrigues(np.radians([pitch, yaw, roll], dtype=np.float64))
                attempt = self._solve(boxes, predicted, turn @ self.rotation, dt)
                if attempt is not None and attempt[2] >= TRACK_RECOVERY_MIN_INLIERS \
                        and (solved is None or attempt[2] > solved[2]):
                    solved, expected, matched = attempt, self.expected, self.matched
        self.expected, self.matched = expected, matched
        if solved is None:
            return None
        self.position, self.rotation, _ = solved
        self.time = now
        lat, lon = local_m_to_latlon(self.position[0], self.position[1], *self.map.ref)
        return lat, lon, float(self.position[2])

    def _solve(self, boxes: np.ndarray, predicted: np.ndarray, rotation: np.ndarray, dt: float):
        """(позиція, поворот, кількість узгоджених точок) або None."""
        position = predicted
        self.expected = self.matched = 0
        for radius in TRACK_RADII_PX:
            ids, image_pts = self._match(boxes, position, rotation, radius)
            self.matched = len(ids)
            if len(ids) < MIN_PNP_POINTS:
                return None
            ok, rvec, tvec, inliers = cv2.solvePnPRansac(
                self.map.centres[ids], image_pts, CAMERA_MATRIX, DIST_COEFFS,
                rvec=cv2.Rodrigues(rotation)[0], tvec=(-rotation @ position).reshape(3, 1), useExtrinsicGuess=True,
                reprojectionError=PNP_REPROJECTION_ERROR_PX, confidence=0.99, iterationsCount=200,
                flags=cv2.SOLVEPNP_ITERATIVE,
            )
            if not ok or inliers is None or len(inliers) < max(MIN_PNP_POINTS, TRACK_MIN_INLIER_FRAC * len(ids)):
                return None
            rotation, _ = cv2.Rodrigues(rvec)
            position = (-rotation.T @ tvec).ravel()
        if not np.isfinite(position).all() \
                or np.linalg.norm(position - predicted) > pose_gate_m(self.speed_mps, dt):
            return None
        return position, rotation, len(inliers)

    def _match(self, boxes: np.ndarray, position: np.ndarray, rotation: np.ndarray, radius: float):
        """
        Взаємно найближчі пари «орієнтир — детекція» за різницею рамок у межах radius пікселів:
        (індекси орієнтирів, піксельні точки їхніх центрів). Через перспективу центр рамки не є
        проєкцією центра контуру, тому до центра детекції додається різниця, узята з прогнозу.
        """
        depth = (self.map.centres - position) @ rotation[2]
        cam = (self.map.footprints - position) @ rotation.T
        ids = np.flatnonzero((cam[:, :, 2] > 5.0).all(axis=1) & (depth < TRACK_MAX_RANGE_M))
        px = cam[ids, :, :2] / cam[ids, :, 2:] * FX + (CX, CY)
        centre = (self.map.centres[ids] - position) @ rotation.T
        centre = centre[:, :2] / centre[:, 2:] * FX + (CX, CY)
        inside = ((centre > 0) & (centre < (IMG_W, IMG_H))).all(axis=1)
        ids, px, centre = ids[inside], px[inside], centre[inside]
        self.expected = len(ids)
        if not len(ids) or not len(boxes):
            return ids[:0], np.zeros((0, 2))
        projected = np.concatenate([px.min(axis=1), px.max(axis=1)], axis=1)
        dist = np.linalg.norm(projected[:, None] - boxes[None], axis=2) / 2.0
        nearest_landmark, nearest_box = dist.argmin(axis=0), dist.argmin(axis=1)
        box_ids = np.arange(len(boxes))
        keep = (nearest_box[nearest_landmark] == box_ids) & (dist[nearest_landmark, box_ids] < radius)
        lm = nearest_landmark[keep]
        offset = centre[lm] - (projected[lm, :2] + projected[lm, 2:]) / 2.0
        return ids[lm], (boxes[keep, :2] + boxes[keep, 2:]) / 2.0 + offset

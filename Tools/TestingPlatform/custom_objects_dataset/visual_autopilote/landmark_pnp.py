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

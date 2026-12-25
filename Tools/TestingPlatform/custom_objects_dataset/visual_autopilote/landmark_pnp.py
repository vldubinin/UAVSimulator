"""
Візуальне позиціювання за орієнтирами: зіставлення детекцій з відомими точками, PnP, згладжування.
Без мережі, вікон і детектора — спільний код для uav_fly_test.py та адаптера стенда
(flight_lab/examples/visual_landmarks.py).
"""

from __future__ import annotations

import copy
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
CRUISE_SPEED_MPS = 60.0    # типова крейсерська швидкість літака; для іншого передати speed_mps
MAX_SPEED_FACTOR = 1.5     # межа оцінки швидкості, у крейсерських
# Допуск на відхилення фіксу від прогнозу = похибка самого фіксу + можлива похибка прогнозу. Перша частина
# залежить від камери й висоти, а не від літака; друга росте з часом без фіксів пропорційно швидкості.
GATE_NOISE_M = 60.0
GATE_SPEED_FRACTION = 0.5
SMOOTH_MAX_REJECTS = 10    # стільки відкинутих фіксів поспіль — перезапуск фільтра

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


def pose_gate_m(speed_mps: float, since_fix_s: float) -> float:
    """Допустиме відхилення фіксу від прогнозу через since_fix_s секунд після останнього прийнятого."""
    return GATE_NOISE_M + GATE_SPEED_FRACTION * speed_mps * max(since_fix_s, 0.0)


@dataclass
class PoseSmoother:
    """
    Альфа-бета фільтр сирої PnP-позиції: прогноз за власною оцінкою швидкості, далі часткова поправка
    в бік фіксу. Тому оцінка не відстає від рівномірного руху. Фікс, що відхиляється від прогнозу
    більше ніж на pose_gate_m, відкидається (повертається прогноз). Після
    SMOOTH_MAX_REJECTS відкинутих поспіль фільтр починає з поточного фіксу: помилився він сам.
    """
    alpha: float = 0.15  # частка поправки положення: менше -> сильніше згладжування
    beta: float = 0.01   # частка поправки швидкості
    speed_mps: float = CRUISE_SPEED_MPS  # крейсерська швидкість літака
    _ref: Optional[tuple[float, float]] = None
    _pos: Optional[np.ndarray] = None  # схід, північ, висота, м
    _vel: Optional[np.ndarray] = None  # м/с
    _last_time: Optional[float] = None
    _last_fix_time: Optional[float] = None
    _rejects: int = 0

    def start(self, position: Position, heading_deg: float, now: float) -> None:
        """Необов'язково: відома поза на старті, рух за курсом із крейсерською швидкістю."""
        h = math.radians(heading_deg)
        self._ref = (position[0], position[1])
        self._vel = self.speed_mps * np.array([math.sin(h), math.cos(h), 0.0])
        self._restart(np.array([0.0, 0.0, position[2]]), now)

    def resume(self, position: Position, velocity: np.ndarray, now: float) -> Position:
        """Після довгої втрати: починає з фіксу і відомої швидкості (схід, північ, вгору), а не зі старого прогнозу."""
        if self._ref is None:
            self._ref = (position[0], position[1])
        self._vel = np.asarray(velocity, dtype=np.float64)
        self._restart(np.array([*latlon_to_local_m(position[0], position[1], *self._ref), position[2]]), now)
        return self._position()

    def update(self, raw: Position, now: float, turn_deg: float = 0.0) -> Position:
        """turn_deg — власна оцінка зміни курсу після попереднього виклику: на неї повертається швидкість."""
        if turn_deg and self._vel is not None:
            c, s = math.cos(math.radians(turn_deg)), math.sin(math.radians(turn_deg))
            east, north, up = self._vel
            self._vel = np.array([east * c + north * s, north * c - east * s, up])
        if self._ref is None:
            self._ref = (raw[0], raw[1])
        fix = np.array([*latlon_to_local_m(raw[0], raw[1], *self._ref), raw[2]])
        if self._pos is None:
            self._restart(fix, now)
            return self._position()

        dt = max(now - self._last_time, 0.0)
        self._pos = self._pos + self._vel * dt
        self._last_time = now
        residual = fix - self._pos
        if np.linalg.norm(residual) > pose_gate_m(self.speed_mps, now - self._last_fix_time):
            self._rejects += 1
            if self._rejects >= SMOOTH_MAX_REJECTS:
                self._restart(fix, now)
            return self._position()

        self._rejects, self._last_fix_time = 0, now
        self._pos = self._pos + self.alpha * residual
        if dt > 1e-3:
            self._vel = self._vel + self.beta / dt * residual
            speed = np.linalg.norm(self._vel)
            if speed > MAX_SPEED_FACTOR * self.speed_mps:
                self._vel *= MAX_SPEED_FACTOR * self.speed_mps / speed
        return self._position()

    def _restart(self, fix: np.ndarray, now: float) -> None:
        self._pos, self._last_time, self._last_fix_time, self._rejects = fix, now, now, 0
        if self._vel is None:
            self._vel = np.zeros(3)

    def _position(self) -> Position:
        lat, lon = local_m_to_latlon(self._pos[0], self._pos[1], *self._ref)
        return lat, lon, float(self._pos[2])


# ── Відстеження пози за картою орієнтирів ────────────────────────────────────
# Очікуване положення орієнтирів у кадрі рахується з ВЛАСНОЇ оцінки пози, а не зі справжнього
# положення камери. Потрібні лише карта орієнтирів і відома поза на старті.

TRACK_RADII_PX = (40.0, 12.0)    # допуск зіставлення рамок: грубий прохід, потім уточнення
TRACK_WIDE_RADIUS_PX = 80.0      # додатковий перший прохід після TRACK_WIDE_AFTER_S без фіксу
TRACK_WIDE_AFTER_S = 2.0
TRACK_MAX_RANGE_M = 1500.0       # дальші орієнтири детектор майже не бачить
TRACK_MIN_POINTS = 5             # з апріорною позою досить менше точок, ніж для PnP без неї
TRACK_MIN_INLIER_FRAC = 0.5      # менша узгоджена частка зіставлень — хибний фікс
TRACK_MIN_BOX_FRAC = 0.5         # справжня поза пояснює більшість рамок у кадрі
TRACK_STALE_BOX_FRAC = 0.7       # після TRACK_WIDE_AFTER_S без фіксу: забудова повторюється, легко зчепитись не з тими
# Найбільше відхилення фіксу від числення шляху: запас + частка пройденого наосліп шляху. Виміряне числення
# відхиляється (90 % випадків) на 54 м за 10 с, 151 м за 20 с, 238 м за 30 с при 60 м/с.
TRACK_GATE_M = 60.0
TRACK_GATE_FRACTION = 0.17
# Після довгої втрати новий збіг — лише гіпотеза: вона має протриматися TRIAL_S, доки числення шляху триває.
TRIAL_S = 3.0
TRIAL_MIN_INLIERS = 8
TRIAL_SURE_S = 1.0               # випробування коротше, якщо в кожному його фіксі зіставлено стільки точок і така частка рамок:
TRIAL_SURE_INLIERS = 15
TRIAL_SURE_BOX_FRAC = 0.75
FIX_MAX_DEVIATION = 4.0          # відхилення фіксу від прогнозу в його СКВ (відстань Махаланобіса), більше — хибне зіставлення
TRIAL_MIN_FIX_FRAC = 0.7         # частка кадрів випробування з фіксом
TRIAL_MAX_GAP_S = 0.5            # довша перерва — гіпотезу відкинуто
# Динаміка орієнтації під дією власних команд: кут прямує до команди зі сталою часу, с. Числа — за записами польотів Cessna 172.
COMMAND_DELAY_S = 0.2            # затримка обробки кадру й приводів
ROLL_RATE_MAX_DPS = 75.0
ROLL_TIME_CONSTANT_S = 0.5
PITCH_TIME_CONSTANT_S = 0.65
GRAVITY = 9.81
# Фільтр Калмана: стан — положення (3), кути камери (3), повітряна швидкість, вітер на схід і на північ, вертикальна поправка (2).
# Фікс зважується за власною точністю, тому з кількома далекими орієнтирами оцінка швидкості й вітру не псується.
# Прямий політ бачить лише суму швидкості й вітру; розділяє їх розворот, бо вітер не обертається разом із літаком.
# Невизначеність на старті та її зростання за корінь із секунди: положення, м; тангаж і крен, град.; курс, град.; швидкість,
# складові вітру, вертикальна поправка, м/с. Похибка тангажа й крену не накопичується: вони прямують до відомої команди.
START_SIGMA = (3.0, 2.0, 2.0, 3.0, 6.0, 1.5)
DRIFT_SIGMA = (1.0, 5.0, 1.5, 2.0, 0.15, 0.2)
TILT_CHANGE_SIGMA = 0.2                 # додаток до другого числа на кожен градус, якого крену ще бракує до команди
FIX_FLOOR_M = 0.5                       # спільна для сусідніх кадрів похибка карти, якої не видно з розкиду рамок
WIND_MAX_MPS = 20.0
SPEED_RATE_MAX = 3.0             # м/с²: швидше літак не розганяється й не гальмує, більша поправка — похибка слабких фіксів
SPEED_MIN_FACTOR = 0.7           # нижня межа цієї оцінки, у крейсерських; верхня — MAX_SPEED_FACTOR
CLIMB_MAX_MPS = 5.0              # межа вертикальної швидкості, якої не пояснює тангаж (кут атаки, більший у крені)
PIXEL_SIGMA = 3.0                # похибка центра рамки, пікс.
# Коли звичайний прогноз не дав фіксу, перевіряються ці повороти камери: (крен, тангаж, курс), град.
TRACK_RECOVERY_DEG = tuple((r, p, y) for y in (0, -6, 6, -12, 12) for p in (0, -5, 5) for r in (0, -8, 8, -16, 16)
                           if (r, p, y) != (0, 0, 0))
# Після TRACK_WIDE_AFTER_S без фіксу замість них: стільки припущень про положення й курс за кадр, узятих навмання з
# невизначеності фільтра, розширеної в SEARCH_SPREAD разів. Збіг потім ще перевіряється випробуванням TRIAL_S.
SEARCH_HYPOTHESES = 30
SEARCH_SPREAD = 2.0
TRACK_RECOVERY_MIN_INLIERS = 8   # перебір поворотів легше дає випадковий збіг, тому вимога суворіша


@dataclass
class LandmarkMap:
    """Карта: контури орієнтирів (схід, північ, висота) у локальних метрах. Висота 0 — ground_m над еліпсоїдом."""
    ref: tuple[float, float]
    footprints: np.ndarray  # (N, 4, 3)
    centres: np.ndarray     # (N, 3)

    @classmethod
    def load(cls, path, heights_path=None, ground_m: float = 0.0) -> "LandmarkMap":
        """
        Формат map_objects.json: [{"elementId", "bbox": {x_min, x_max, y_min, y_max}}, ...]. heights_path —
        висоти основ {"elementId": метри над еліпсоїдом}; без нього місцевість вважається рівною на ground_m.
        """
        with open(path, encoding="utf-8") as f:
            objects = json.load(f)
        corners = [[(c["latitude"], c["longitude"]) for c in obj["bbox"].values()] for obj in objects]
        geo = np.array(corners, dtype=np.float64)
        if geo.ndim != 3 or geo.shape[1:] != (4, 2):
            raise ValueError(f"{path}: очікується список орієнтирів із чотирма кутами bbox")
        ref = tuple(geo.mean(axis=(0, 1)))
        footprints = np.array([[(*latlon_to_local_m(lat, lon, *ref), 0.0) for lat, lon in obj] for obj in geo])
        if heights_path is not None:
            with open(heights_path, encoding="utf-8") as f:
                heights = json.load(f)
            z = np.array([heights.get(obj["elementId"], np.nan) for obj in objects], dtype=np.float64) - ground_m
            known, plan = np.flatnonzero(np.isfinite(z)), footprints.mean(axis=1)[:, :2]
            if not len(known):
                raise ValueError(f"{heights_path}: немає висот для орієнтирів карти")
            for i in np.flatnonzero(np.isnan(z)):  # висоти немає — беремо найближчого орієнтира
                z[i] = z[known[np.linalg.norm(plan[known] - plan[i], axis=1).argmin()]]
            footprints[:, :, 2] = z[:, None]
        return cls(ref, footprints, footprints.mean(axis=1))

    def visible_from(self, position: Position, heading_deg: float, roll_deg: float = 0.0,
                     max_range_m: float = 1000.0) -> int:
        """Скільки орієнтирів карти потрапило б у кадр із цієї пози (без урахування затулення)."""
        eye = np.array([*latlon_to_local_m(position[0], position[1], *self.ref), position[2]])
        x, y, z = ((self.centres - eye) @ camera_rotation(heading_deg, 0.0, roll_deg).T).T
        ahead = (z > 50.0) & (z < max_range_m)
        return int((ahead & (np.abs(x) * FX < CX * z) & (np.abs(y) * FY < CY * z)).sum())


def camera_rotation(heading_deg: float, pitch_deg: float = 0.0, roll_deg: float = 0.0) -> np.ndarray:
    """Матриця «світ (схід, північ, вгору) -> камера (праворуч, вниз, вперед)»."""
    h, p, r = (math.radians(v) for v in (heading_deg, pitch_deg, roll_deg))
    forward = np.array([math.sin(h) * math.cos(p), math.cos(h) * math.cos(p), math.sin(p)])
    right = np.array([math.cos(h), -math.sin(h), 0.0])
    up = np.cross(right, forward)
    return np.array([right * math.cos(r) - up * math.sin(r), -(right * math.sin(r) + up * math.cos(r)), forward])


def level_image(frame: np.ndarray, roll_deg: float) -> np.ndarray:
    """Кадр, повернутий навколо центра так, ніби крену roll_deg не було. Кути поза кадром чорні."""
    turn = cv2.getRotationMatrix2D((CX, CY), -roll_deg, 1.0)
    return cv2.warpAffine(frame, turn, (frame.shape[1], frame.shape[0]))


def attitude_of(rotation: np.ndarray) -> tuple[float, float, float]:
    """Обернене до camera_rotation: (курс, тангаж, крен), градуси."""
    forward = rotation[2]
    heading, pitch = math.atan2(forward[0], forward[1]), math.asin(max(-1.0, min(1.0, forward[2])))
    level = camera_rotation(math.degrees(heading), math.degrees(pitch))
    roll = math.atan2(-float(rotation[0] @ -level[1]), float(rotation[0] @ level[0]))
    return math.degrees(heading) % 360.0, math.degrees(pitch), math.degrees(roll)


def solve_pose(world: np.ndarray, image: np.ndarray, position: np.ndarray, rotation: np.ndarray,
               covariance: np.ndarray, guess=None):
    """
    PnP з апріорною позою: найменші квадрати за похибкою проєкції та відхиленням від прогнозу (covariance —
    його коваріація 6×6: положення, м; кути в осях камери, рад), зі зменшенням
    ваги грубих похибок. Без випадкових підвибірок: орієнтири лежать майже в одній площині, і за підвибіркою
    з кількох точок поза нестійка. guess — (положення, поворот), з яких починається пошук. Повертає (позиція, поворот, похибки проєкції, пікс., відхилення, коваріація) або None.
    """
    p, r = (np.array(a, dtype=np.float64) for a in (guess or (position, rotation)))
    turn = cv2.Rodrigues(r @ rotation.T)[0].ravel()  # відхилення орієнтації від прогнозу, рад
    prior = np.linalg.inv(covariance)
    for iteration in range(12):
        cam = (world - p) @ r.T
        if (cam[:, 2] < 1.0).any():
            return None
        x, y, z = cam.T
        error = image - np.c_[FX * x / z + CX, FY * y / z + CY]
        size = np.linalg.norm(error, axis=1)
        d_proj = np.zeros((len(world), 2, 3))
        d_proj[:, 0, 0], d_proj[:, 0, 2] = FX / z, -FX * x / z ** 2
        d_proj[:, 1, 1], d_proj[:, 1, 2] = FY / z, -FY * y / z ** 2
        d_turn = np.zeros((len(world), 3, 3))  # похідна w × cam за w
        d_turn[:, 0, 1], d_turn[:, 0, 2] = z, -y
        d_turn[:, 1, 0], d_turn[:, 1, 2] = -z, x
        d_turn[:, 2, 0], d_turn[:, 2, 1] = y, -x
        jac = np.concatenate([d_proj @ -r, d_proj @ d_turn], axis=2)
        weight = 1.0 / (PIXEL_SIGMA ** 2 * (1.0 + (size / PNP_REPROJECTION_ERROR_PX) ** 2) ** 2)
        hessian = np.einsum("nki,n,nkj->ij", jac, weight, jac) + prior
        gradient = np.einsum("nki,n,nk->i", jac, weight, error) - prior @ np.r_[p - position, turn]
        step = np.linalg.solve(hessian, gradient)
        p = p + step[:3]
        r = cv2.Rodrigues(step[3:])[0] @ r
        turn = turn + step[3:]
        if np.linalg.norm(step[:3]) < 0.01 and np.linalg.norm(step[3:]) < 1e-5:
            break
    cam = (world - p) @ r.T
    if (cam[:, 2] < 1.0).any() or not np.isfinite(p).all():
        return None
    error = np.linalg.norm(image - (cam[:, :2] / cam[:, 2:] * FX + (CX, CY)), axis=1)
    return p, r, error, np.r_[p - position, turn], np.linalg.inv(hessian)


class PoseTracker:
    """
    Прогноз пози за власними командами -> проєкція карти -> зіставлення рамок -> PnP. Висоти — над рівнем
    орієнтирів. Поза (position, rotation) дійсна й без фіксу: тоді це числення шляху.
    """

    def __init__(self, landmarks: LandmarkMap, start: Position, heading_deg: float, now: float,
                 speed_mps: float = CRUISE_SPEED_MPS) -> None:
        self.map = landmarks
        self.cruise_mps = speed_mps
        self.speed_mps = speed_mps  # власна оцінка швидкості вздовж осі камери; починається з крейсерської
        self.position = np.array([*latlon_to_local_m(start[0], start[1], *landmarks.ref), start[2]])
        self.rotation = camera_rotation(heading_deg)
        self.wind = np.zeros(2)    # власна оцінка вітру (куди дме): схід, північ, м/с
        self._cov = np.diag(self._sigmas(START_SIGMA)) ** 2
        self._random = np.random.default_rng(0)  # зерно стале: однаковий політ — однакові припущення
        self.climb = np.zeros(2)   # власна оцінка вертикальної поправки, м/с: стала і множник при tan²(крену)
        self.time = now        # час, якому відповідає поза
        self._commands = [(-math.inf, (0.0, 0.0))]  # (час, (крен, тангаж)): діють із затримкою COMMAND_DELAY_S
        self.fix_time = now    # час останнього фіксу
        self.expected = 0      # скільки орієнтирів карти очікувалося в кадрі
        self.matched = 0       # скільки зіставлено в останньому проході
        self._trial: Optional[PoseTracker] = None  # гіпотеза пози після довгої втрати
        self._trial_since, self._trial_frames, self._trial_fixes = 0.0, 0, 0
        self._trial_sure = False  # усі фікси випробування певні
        self._strict = False   # це сам трекер гіпотези: вимоги як після довгої втрати

    @property
    def command(self) -> tuple[float, float]:
        """Остання видана команда: крен, тангаж, град."""
        return self._commands[-1][1]

    @command.setter
    def command(self, value: tuple[float, float]) -> None:
        self._commands = self._commands[-20:] + [(self.time, value)]
        if self._trial is not None:
            self._trial.command = value

    @staticmethod
    def _sigmas(values) -> np.ndarray:
        """СКВ стану; кути — у порядку (тангаж, курс, крен)."""
        position, tilt, heading, speed, wind, climb = values
        return np.array([position] * 3 + [math.radians(a) for a in (tilt, heading, tilt)] + [speed, wind, wind, climb, climb])

    @staticmethod
    def _attitude_axes(rotation: np.ndarray) -> np.ndarray:
        """Стовпці — осі тангажа, курсу й крену в осях камери."""
        forward = rotation[2]
        right = np.array([forward[1], -forward[0], 0.0]) / max(math.hypot(forward[0], forward[1]), 1e-6)
        return np.column_stack([rotation @ right, rotation[:, 2], [0.0, 0.0, 1.0]])

    @property
    def heading_deg(self) -> float:
        return attitude_of(self.rotation)[0]

    @property
    def roll_deg(self) -> float:
        return attitude_of(self.rotation)[2]

    def _climb_terms(self) -> np.ndarray:
        return np.array([1.0, min(math.tan(math.radians(self.roll_deg)) ** 2, 2.0)])

    def _climb_correction(self) -> float:
        return float(np.clip(self.climb @ self._climb_terms(), -CLIMB_MAX_MPS, CLIMB_MAX_MPS))

    def location(self) -> Position:
        lat, lon = local_m_to_latlon(self.position[0], self.position[1], *self.map.ref)
        return lat, lon, float(self.position[2])

    def velocity(self) -> np.ndarray:
        """Швидкість відносно землі (схід, північ, вгору), м/с."""
        return self.rotation[2] * self.speed_mps + np.array([*self.wind, self._climb_correction()])

    def predict(self, now: float) -> None:
        """Переносить позу на момент now: орієнтація йде за командою, курс змінюється від крену."""
        if self._trial is not None:
            self._trial.predict(now)
        while now - self.time > 1e-6:
            dt = min(now - self.time, 0.1)
            heading, pitch, roll = attitude_of(self.rotation)
            active = next(value for since, value in reversed(self._commands) if since <= self.time + dt / 2.0 - COMMAND_DELAY_S)
            missing = active[0] - roll
            limit = ROLL_RATE_MAX_DPS * dt
            roll += max(-limit, min(limit, missing * (1.0 - math.exp(-dt / ROLL_TIME_CONSTANT_S))))
            pitch += (active[1] - pitch) * (1.0 - math.exp(-dt / PITCH_TIME_CONSTANT_S))
            turn_rate = GRAVITY * math.tan(math.radians(roll)) / self.speed_mps  # рад/с
            heading += math.degrees(turn_rate) * dt
            before, self.rotation = self.rotation, camera_rotation(heading, pitch, roll)
            self._spread(before, turn_rate, dt, abs(missing))
            self.position = self.position + self.rotation[2] * self.speed_mps * dt
            self.position[:2] += self.wind * dt
            self.position[2] += self._climb_correction() * dt
            self.time += dt

    def _spread(self, before: np.ndarray, turn_rate: float, dt: float, missing_deg: float) -> None:
        """Переносить коваріацію на крок dt: похибки кутів, швидкості й вітру накопичуються в положенні та курсі."""
        r, f, axes = self.rotation, np.eye(11), self._attitude_axes(self.rotation)
        fade = np.diag([math.exp(-dt / PITCH_TIME_CONSTANT_S), 1.0, math.exp(-dt / ROLL_TIME_CONSTANT_S)])
        f[3:6, 3:6] = axes @ fade @ np.linalg.inv(self._attitude_axes(before))
        f[3:6, 6] = r[:, 2] * turn_rate / self.speed_mps * dt  # швидше — повільніший розворот, рад на м/с
        shift = np.column_stack([r[1], -r[0], np.zeros(3)]) * self.speed_mps * dt  # положення рахується вже за новим поворотом
        f[:3, 3:6] = shift @ f[3:6, 3:6]
        f[:3, 6], f[0, 7], f[1, 8] = r[2] * dt + shift @ f[3:6, 6], dt, dt
        f[2, 9:] = self._climb_terms() * dt
        sigma = self._sigmas(DRIFT_SIGMA)
        sigma[5] += math.radians(TILT_CHANGE_SIGMA * missing_deg)
        noise = np.eye(11)
        noise[3:6, 3:6] = axes
        self._cov = f @ self._cov @ f.T + noise @ np.diag(sigma) ** 2 @ noise.T * dt

    def update(self, detections: list[Detection], now: float, image_roll_deg: float = 0.0) -> Optional[Position]:
        """
        Нова позиція (lat, lon, висота) за кадром або None, якщо фіксу немає. image_roll_deg — кут, на який
        кадр вирівняно перед детектором (level_image): поза рахується для вирівняної камери й повертається назад.
        """
        self.predict(now)
        if self._trial is not None:
            return self._continue_trial(detections, now, image_roll_deg)
        age = max(now - self.fix_time, 0.0)
        boxes = np.array([d[2] for d in detections], dtype=np.float64).reshape(-1, 4)
        level = camera_rotation(0.0) @ camera_rotation(0.0, 0.0, image_roll_deg).T
        rotation = level @ self.rotation
        solved = self._solve(boxes, self.position, rotation, age, level)
        expected, matched = self.expected, self.matched
        if solved is None and len(boxes) >= TRACK_RECOVERY_MIN_INLIERS:
            for shift, turn in self._guesses(age, level):
                attempt = self._solve(boxes, self.position, rotation if shift is not None else turn @ rotation, age, level,
                                      None if shift is None else (self.position + shift, turn @ rotation))
                if attempt is not None and attempt[2] >= TRACK_RECOVERY_MIN_INLIERS and (solved is None or attempt[2] > solved[2]):
                    solved, expected, matched = attempt, self.expected, self.matched
        self.expected, self.matched = expected, matched
        if solved is None:
            return None
        if age > TRACK_WIDE_AFTER_S and not self._strict:
            self._start_trial(solved, level, now)
            return None
        self._correct(solved[3], solved[4], level)
        self.position, self.rotation = solved[0], level.T @ solved[1]
        self.fix_time = now
        return self.location()

    def _correct(self, change: np.ndarray, covariance: np.ndarray, level: np.ndarray) -> None:
        """Поправка швидкості, вітру й коваріації за відхиленням пози change від прогнозу (кути — в осях вирівняної камери)."""
        turn = np.eye(6)
        turn[3:, 3:] = level.T
        change, posterior = turn @ change, turn @ covariance @ turn.T
        posterior[:3, :3] += np.eye(3) * FIX_FLOOR_M ** 2
        pose, cross = self._cov[:6, :6], self._cov[6:, :6]
        gain = cross @ np.linalg.inv(pose)
        speed, east, north, *climb = gain @ change
        limit = SPEED_RATE_MAX * max(self.time - self.fix_time, 0.0)
        speed = min(max(speed, -limit), limit)
        self.climb = self.climb + climb
        self.speed_mps = min(max(self.speed_mps + float(speed), SPEED_MIN_FACTOR * self.cruise_mps), MAX_SPEED_FACTOR * self.cruise_mps)
        wind = self.wind + (east, north)
        self.wind = wind * min(1.0, WIND_MAX_MPS / max(float(np.linalg.norm(wind)), 1e-6))
        cov = np.empty_like(self._cov)
        cov[:6, :6], cov[6:, :6] = posterior, gain @ posterior
        cov[:6, 6:] = cov[6:, :6].T
        cov[6:, 6:] = self._cov[6:, 6:] - gain @ (pose - posterior) @ gain.T
        self._cov = (cov + cov.T) / 2.0

    def _guesses(self, age: float, level: np.ndarray):
        """Інші початкові пози, коли прогноз не дав фіксу: (зсув або None, поворот вирівняної камери)."""
        if age <= TRACK_WIDE_AFTER_S or self._strict:
            for roll, pitch, yaw in TRACK_RECOVERY_DEG:
                yield None, cv2.Rodrigues(np.radians([pitch, yaw, roll], dtype=np.float64))[0]
            return
        errors = self._random.multivariate_normal(np.zeros(6), self._cov[:6, :6] * SEARCH_SPREAD ** 2, SEARCH_HYPOTHESES, method="cholesky")
        for error in errors:
            yield error[:3], cv2.Rodrigues(level @ error[3:])[0]

    def _start_trial(self, solved, level: np.ndarray, now: float) -> None:
        trial = copy.copy(self)
        trial._correct(solved[3], solved[4], level)
        trial.position, trial.rotation, trial.fix_time, trial._strict = solved[0], level.T @ solved[1], now, True
        self._trial, self._trial_since, self._trial_frames, self._trial_fixes = trial, now, 0, 0
        self._trial_sure = True

    def _continue_trial(self, detections: list[Detection], now: float, image_roll_deg: float) -> Optional[Position]:
        """Веде гіпотезу поруч із численням шляху; приймає її після TRIAL_S або відкидає."""
        trial = self._trial
        fix = trial.update(detections, now, image_roll_deg)
        self.expected, self.matched = trial.expected, trial.matched
        self._trial_frames += 1
        self._trial_fixes += fix is not None
        self._trial_sure &= fix is None or (trial.matched >= TRIAL_SURE_INLIERS and trial.matched >= TRIAL_SURE_BOX_FRAC * len(detections))
        if now - trial.fix_time > TRIAL_MAX_GAP_S:
            self._trial = None
        elif fix is not None and now - self._trial_since >= (TRIAL_SURE_S if self._trial_sure else TRIAL_S):
            self._trial = None
            if self._trial_fixes >= TRIAL_MIN_FIX_FRAC * self._trial_frames:
                self.position, self.rotation, self.speed_mps, self.fix_time = trial.position, trial.rotation, trial.speed_mps, now
                self.climb, self.wind, self._cov = trial.climb, trial.wind, trial._cov
                return self.location()
        return None

    def _solve(self, boxes: np.ndarray, predicted: np.ndarray, start_rotation: np.ndarray, age: float,
               level: np.ndarray, guess=None):
        """(позиція, поворот, кількість узгоджених точок, відхилення від прогнозу, коваріація) або None. level — вирівнювання кадру.
        guess — (положення, поворот), з яких починається зіставлення; сам прогноз від цього не змінюється. age — час без фіксу, с."""
        position, rotation = guess or (predicted, start_rotation)
        turn = np.eye(6)
        turn[3:, 3:] = level
        covariance = turn @ self._cov[:6, :6] @ turn.T
        self.expected = self.matched = 0
        inliers = 0
        for radius in (TRACK_WIDE_RADIUS_PX,) * (age > TRACK_WIDE_AFTER_S) + TRACK_RADII_PX:
            ids, image_pts = self._match(boxes, position, rotation, radius)
            self.matched = len(ids)
            if len(ids) < TRACK_MIN_POINTS:
                return None
            solved = solve_pose(self.map.centres[ids], image_pts, predicted, start_rotation, covariance, (position, rotation))
            if solved is None:
                return None
            position, rotation, error, change, posterior = solved
            inliers = int((error < PNP_REPROJECTION_ERROR_PX).sum())
            if inliers < max(TRACK_MIN_POINTS, TRACK_MIN_INLIER_FRAC * len(ids)):
                return None
        strict = self._strict or age > TRACK_WIDE_AFTER_S
        if inliers < (TRACK_STALE_BOX_FRAC if strict else TRACK_MIN_BOX_FRAC) * len(boxes):
            return None
        if strict and inliers < TRIAL_MIN_INLIERS:
            return None
        if np.linalg.norm(position - predicted) > TRACK_GATE_M + TRACK_GATE_FRACTION * self.speed_mps * age:
            return None
        if age <= TRACK_WIDE_AFTER_S and change @ np.linalg.solve(covariance, change) > FIX_MAX_DEVIATION ** 2:
            return None
        return position, rotation, inliers, change, posterior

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

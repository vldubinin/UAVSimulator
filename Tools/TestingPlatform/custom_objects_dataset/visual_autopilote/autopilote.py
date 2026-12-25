"""
Autopilote.

Один публічний метод, compute_command, приймає:
  - drone_position — розраховану (PnP) позицію дрона (lat, lon, alt_m), або
    None, якщо фіксу зараз немає;
  - target_position — позицію поточної цільової точки (lat, lon, alt_m).

Курс можна передати (heading_deg). Якщо його немає, Autopilote сам оцінює його (throttled, як
_HeadingEstimator у uav_fly_test.py) з послідовних drone_position, тримаючи
власний внутрішній стан між викликами.

Повертає ControlCommand (common.py) — команди керування: roll_deg, pitch_deg,
yaw_rate_deg_s, thrust (0..1), і опційні інформаційні поля для логу/друку в
UavFlyTest (status, dist_m, heading_deg, bearing_deg).

Логіка керування:
  1. Крен пропорційний відхиленню курсу від напрямку на ціль, не більший за
     BANK_MAX_DEG. Тяга зростає з креном і тримає швидкість SPEED_FACTOR
     від крейсерської: радіус розвороту пропорційний її квадрату.
  2. Маневр — найкоротший із трьох: розворот праворуч, ліворуч або спершу
     політ прямо, а потім розворот. Останній потрібен, коли ціль лежить
     усередині кола розвороту і вийти на неї одразу неможливо.
     Якщо задано visible_landmarks, ділянки шляху, де карта обіцяє мало
     орієнтирів у кадрі, коштують дорожче: там оцінка положення губиться.
  3. Тангаж пропорційний відхиленню висоти, у вузьких межах: камера, закріплена
     на літаку, має бачити орієнтири.

Коротка (< POSITION_LOSS_HOLD_S) втрата фіксу позиції не перериває маневр —
утримується остання команда.
"""

from __future__ import annotations

import math
import time
from typing import Callable, Optional

from common import ControlCommand, Position, latlon_to_local_m, local_m_to_latlon, wrap180

# Оцінка курсу з послідовних drone_position — троттлено на інтервал і мінімальне
# зміщення, щоб шум одиночного PnP-фіксу не домінував над реальним рухом.
HEADING_UPDATE_INTERVAL_S: float = 0.5
MIN_HEADING_DISPLACEMENT_M: float = 2.0
# Фізично неможливий стрибок оціненого курсу (шум позиції, а не реальний
# розворот) відкидається — лишається попередня оцінка.
MAX_HEADING_RATE_DEG_S: float = 60.0

# Курс: крен = BANK_GAIN * відхилення курсу, у межах ±BANK_MAX_DEG.
BANK_GAIN: float = 1.5
BANK_MAX_DEG: float = 45.0
THRUST_LEVEL: float = 0.55
THRUST_TURN: float = 0.75
SPEED_FACTOR: float = 0.85
THRUST_PER_MPS: float = 0.03
THRUST_MIN: float = 0.2
# Радіус розвороту більший за розрахунковий для координованого віражу в стільки разів.
TURN_RADIUS_FACTOR: float = 1.1
# Точку зараховано на цій відстані, тому ціль може лежати настільки всередині кола розвороту.
CAPTURE_MARGIN_M: float = 60.0
# Розворот починається із запасом радіуса, а розпочатий триває за менших вимог: інакше коливання оцінки швидкості
# посеред віражу переносять ціль «усередину кола» і літак відлітає від неї.
START_RADIUS_RESERVE: float = 1.15
CONTINUE_MARGIN_M: float = 70.0
EXTEND_STEP_M: float = 50.0
EXTEND_MAX_M: float = 1500.0
# Метр шляху, з якого видно менше ніж стільки орієнтирів карти, рахується за стільки метрів: мало орієнтирів — фікси
# рідкі; майже немає (край карти) — положення губиться напевно.
SPARSE_LANDMARKS: int = 40
SPARSE_PATH_COST: float = 2.0
BLIND_LANDMARKS: int = 10
BLIND_PATH_COST: float = 10.0
EXTEND_CANDIDATES: int = 8        # стільки найкоротших варіантів «прямо, потім розворот» порівнюється за видимістю
PATH_SAMPLE_M: float = 100.0
DRIFT_ITERATIONS: int = 4         # знесення залежить від тривалості шляху, а вона — від знесення
MANEUVER_SWITCH_M: float = 100.0  # новий маневр вибирається, лише якщо він коротший на стільки

# Висота: тангаж = ALT_PITCH_GAIN_DEG_PER_M * відхилення висоти, у цих межах.
ALT_PITCH_GAIN_DEG_PER_M: float = 0.3
TURN_PITCH_DEG: float = 3.0  # додаток до тангажа в крені BANK_MAX_DEG: у розвороті потрібна більша підіймальна сила
PITCH_MAX_UP_DEG: float = 10.0
PITCH_MAX_DOWN_DEG: float = 10.0

# Короткочасна втрата фіксу позиції (< цього) не має переривати вже розпочатий
# маневр — попередня команда просто утримується до відновлення фіксу.
POSITION_LOSS_HOLD_S: float = 2.0


def _turn_path(ahead_m: float, side_m: float, radius_m: float, margin_m: float = CAPTURE_MARGIN_M) -> tuple[float, float]:
    """(дуга, пряма) шляху «розворот у бік side_m > 0, потім пряма» до точки, м; inf, якщо точка всередині кола."""
    dx, dy = ahead_m, side_m - radius_m  # від центра кола; літак на колі в точці (0, -radius)
    centre_dist = math.hypot(dx, dy)
    if centre_dist < radius_m - margin_m:
        return math.inf, 0.0
    straight = math.sqrt(max(centre_dist ** 2 - radius_m ** 2, 0.0))
    angle = math.atan2(dx, -dy) - math.atan2(straight, radius_m)  # кут дуги до точки сходу на пряму
    angle %= 2.0 * math.pi
    if angle > 2.0 * math.pi - 0.1:
        angle = 0.0  # ціль майже точно попереду
    return radius_m * angle, straight


def _turn_radius(speed_mps: float) -> float:
    return TURN_RADIUS_FACTOR * speed_mps ** 2 / (9.81 * math.tan(math.radians(BANK_MAX_DEG)))


class Autopilote:
    def __init__(self) -> None:
        self._prev_lat: Optional[float] = None
        self._prev_lon: Optional[float] = None
        self._prev_time: Optional[float] = None
        self._heading_deg: Optional[float] = None
        self._last_fix_time: Optional[float] = None
        self._last_command: Optional[ControlCommand] = None
        # (позиція, курс, крен) -> кількість орієнтирів карти, які мали б бути в кадрі; None — не враховувати
        self.visible_landmarks: Optional[Callable[[Position, float, float], int]] = None
        self._maneuver = 0  # 1 — праворуч, -1 — ліворуч, 0 — прямо
        self._wind = (0.0, 0.0)
        self._path_radius = 0.0
        self._aim = (0.0, 0.0)  # (відстань, відхилення курсу) до цілі з поправкою на знесення за час вибраного маневру
        self._path = (0.0, 1, 0.0, 0.0)  # шлях вибраного маневру: (прямо, бік, дуга, прямо), м

    def compute_command(
        self,
        drone_position: Optional[Position],
        target_position: Position,
        heading_deg: Optional[float] = None,
        speed_mps: float = 60.0,
        cruise_mps: Optional[float] = None,
        wind_mps: tuple[float, float] = (0.0, 0.0),
    ) -> ControlCommand:
        """speed_mps — швидкість відносно повітря, wind_mps — куди дме вітер (схід, північ)."""
        now = time.monotonic()
        self._wind = (float(wind_mps[0]), float(wind_mps[1]))

        if drone_position is None:
            return self._on_lost_fix(now)

        lat, lon, alt = drone_position
        target_lat, target_lon, target_alt = target_position

        if heading_deg is None:
            heading_deg = self._update_heading(lat, lon, now)

        east, north = latlon_to_local_m(target_lat, target_lon, lat, lon)
        alt_error_m = alt - target_alt  # додатне = вище цілі, потрібно знижуватись
        dist_m = math.sqrt(east ** 2 + north ** 2 + (target_alt - alt) ** 2)
        bearing_deg = math.degrees(math.atan2(east, north)) % 360.0

        if heading_deg is None:
            command = ControlCommand(
                0.0, self._altitude_pitch(alt_error_m), 0.0, THRUST_LEVEL,
                "estimating heading — level flight",
                dist_m, None, bearing_deg,
            )
        else:
            error_deg = wrap180(bearing_deg - heading_deg)
            pitch_deg = self._altitude_pitch(alt_error_m)
            yaw_rate_deg_s = 0.0
            roll_deg, status = self._steer(drone_position, target_position, heading_deg, math.hypot(east, north), error_deg, speed_mps)
            thrust = THRUST_LEVEL + (THRUST_TURN - THRUST_LEVEL) * abs(roll_deg) / BANK_MAX_DEG
            if cruise_mps is not None:
                thrust += THRUST_PER_MPS * (SPEED_FACTOR * cruise_mps - speed_mps)
            thrust = max(THRUST_MIN, min(1.0, thrust))
            pitch_deg = min(PITCH_MAX_UP_DEG, pitch_deg + TURN_PITCH_DEG * (roll_deg / BANK_MAX_DEG) ** 2)

            command = ControlCommand(
                roll_deg, pitch_deg, yaw_rate_deg_s, thrust, status,
                dist_m, heading_deg, bearing_deg,
            )

        self._last_fix_time = now
        self._last_command = command
        return command

    def _steer(self, position: Position, target: Position, heading_deg: float, dist_m: float, error_deg: float,
               speed_mps: float) -> tuple[float, str]:
        """(крен, стан): крен пропорційний відхиленню курсу від напрямку на ціль."""
        self._maneuver = self._choose_maneuver(position, heading_deg, dist_m, error_deg, speed_mps)
        if self._maneuver == 0:
            return 0.0, f"target inside turn circle, extending ({error_deg:+.1f}° off course)"
        error_deg = self._aim[1]
        turn_deg = error_deg
        if abs(error_deg) > 30.0 and error_deg * self._maneuver < 0:
            turn_deg = 360.0 * self._maneuver + error_deg  # довшим боком
        roll_deg = max(-BANK_MAX_DEG, min(BANK_MAX_DEG, BANK_GAIN * turn_deg))
        return roll_deg, f"turning to target ({error_deg:+.1f}° off course, alt err {position[2] - target[2]:+.0f}m)"

    def _on_lost_fix(self, now: float) -> ControlCommand:
        """Фіксу немає прямо зараз. Якщо він пропав щойно (< POSITION_LOSS_HOLD_S) —
        не переривати вже розпочатий маневр і утримати останню команду; інакше
        (тривала втрата) — безпечний рівний політ."""
        if self._last_command is not None and self._last_fix_time is not None \
                and now - self._last_fix_time < POSITION_LOSS_HOLD_S:
            held = self._last_command
            return ControlCommand(
                held.roll_deg, held.pitch_deg, held.yaw_rate_deg_s, held.thrust,
                f"no fix — holding last maneuver ({now - self._last_fix_time:.1f}s)",
                held.dist_m, held.heading_deg, held.bearing_deg,
            )
        return ControlCommand(
            0.0, 0.0, 0.0, THRUST_LEVEL,
            "no position fix — level flight",
        )

    def _choose_maneuver(self, position: Position, heading_deg: float, dist_m: float, error_deg: float,
                         speed_mps: float) -> int:
        radius = _turn_radius(speed_mps)
        e, h = math.radians(error_deg), math.radians(heading_deg)
        ahead, right = dist_m * math.cos(e), dist_m * math.sin(e)
        # Вітер за секунду польоту, поділений на швидкість: на стільки метрів зносить за метр шляху в повітрі.
        drift = ((self._wind[0] * math.sin(h) + self._wind[1] * math.cos(h)) / speed_mps,
                 (self._wind[0] * math.cos(h) - self._wind[1] * math.sin(h)) / speed_mps)
        reserve = START_RADIUS_RESERVE * radius
        turning = self._maneuver  # розворот, що вже триває
        paths = {side: self._drift_path(ahead, right, 0.0, side, radius, drift, CONTINUE_MARGIN_M) if side == self._maneuver
                 else self._drift_path(ahead, right, 0.0, side, reserve, drift) for side in (1, -1)}
        extended = [self._drift_path(ahead, right, EXTEND_STEP_M * n, side, reserve, drift)
                    for n in range(1, int(EXTEND_MAX_M / EXTEND_STEP_M) + 1) for side in (1, -1)]
        def full_cost(path):
            path_radius = radius if path[0] == 0.0 and path[1] == self._maneuver else reserve
            return path[0] + path[2] + path[3] + self._blind_cost(position, heading_deg, path_radius, speed_mps, *path)

        extended.sort(key=lambda path: path[0] + path[2] + path[3])
        paths[0] = min(extended[:EXTEND_CANDIDATES], key=full_cost)
        cost = {maneuver: full_cost(path) for maneuver, path in paths.items()}
        best = min(cost, key=cost.get)
        # Політ прямо триває, лише доки розворот неможливий або довший; між розворотами — запас проти перемикань.
        margin = MANEUVER_SWITCH_M if self._maneuver else 0.0
        chosen = best if cost[best] < cost[self._maneuver] - margin else self._maneuver
        self._path = path = paths[chosen]
        self._path_radius = radius if chosen and chosen == turning else reserve
        length = path[0] + path[2] + path[3]
        if math.isfinite(length):
            ahead, right = ahead - drift[0] * length, right - drift[1] * length
        self._aim = (math.hypot(ahead, right), math.degrees(math.atan2(right, ahead)))
        return chosen

    @staticmethod
    def _drift_path(ahead: float, right: float, before: float, side: int, radius: float,
                    drift: tuple[float, float], margin: float = CAPTURE_MARGIN_M) -> tuple[float, int, float, float]:
        """Шлях відносно повітря (прямо, бік, дуга, прямо) до точки, яку за час польоту зносить назустріч вітру."""
        path = (before, side, *_turn_path(ahead - before, side * right, radius, margin))
        if drift == (0.0, 0.0):
            return path
        for _ in range(DRIFT_ITERATIONS):
            length = path[0] + path[2] + path[3]
            if not math.isfinite(length):
                break
            path = (before, side, *_turn_path(ahead - drift[0] * length - before, side * (right - drift[1] * length), radius, margin))
        return path

    def _blind_cost(self, position: Position, heading_deg: float, radius: float, speed_mps: float,
                    before: float, side: int, arc: float, after: float) -> float:
        """Надбавка до довжини шляху «пряма before, дуга, пряма after» за ділянки без орієнтирів у кадрі, м."""
        length = before + arc + after
        if self.visible_landmarks is None or not math.isfinite(length):
            return 0.0
        extra, east, north, s = 0.0, 0.0, 0.0, 0.0
        steps = max(1, math.ceil(length / PATH_SAMPLE_M))
        step = length / steps
        for _ in range(steps):
            turned = min(max(s + step / 2.0 - before, 0.0), arc)
            course = heading_deg + side * math.degrees(turned / radius)
            east += step * math.sin(math.radians(course))
            north += step * math.cos(math.radians(course))
            s += step
            roll = side * BANK_MAX_DEG if before < s < before + arc else 0.0
            ground = (east + self._wind[0] * s / speed_mps, north + self._wind[1] * s / speed_mps)
            here = (*local_m_to_latlon(*ground, position[0], position[1]), position[2])
            visible = self.visible_landmarks(here, course, roll)
            extra += (BLIND_PATH_COST if visible < BLIND_LANDMARKS else SPARSE_PATH_COST if visible < SPARSE_LANDMARKS else 1.0) - 1.0
        return step * extra

    @staticmethod
    def _altitude_pitch(alt_error_m: float) -> float:
        return max(-PITCH_MAX_DOWN_DEG, min(PITCH_MAX_UP_DEG, -ALT_PITCH_GAIN_DEG_PER_M * alt_error_m))

    def _update_heading(self, lat: float, lon: float, now: float) -> Optional[float]:
        if self._prev_time is None:
            self._prev_lat, self._prev_lon, self._prev_time = lat, lon, now
            return self._heading_deg

        elapsed = now - self._prev_time
        if elapsed < HEADING_UPDATE_INTERVAL_S:
            return self._heading_deg

        east, north = latlon_to_local_m(lat, lon, self._prev_lat, self._prev_lon)
        if math.hypot(east, north) >= MIN_HEADING_DISPLACEMENT_M:
            candidate_deg = math.degrees(math.atan2(east, north)) % 360.0
            if self._heading_deg is None:
                self._heading_deg = candidate_deg
            else:
                # Відкидаємо стрибок курсу, що вимагав би нефізичної швидкості
                # розвороту, — це шум оцінки позиції, а не реальний маневр.
                implied_rate = abs(wrap180(candidate_deg - self._heading_deg)) / elapsed
                if implied_rate <= MAX_HEADING_RATE_DEG_S:
                    self._heading_deg = candidate_deg
        self._prev_lat, self._prev_lon, self._prev_time = lat, lon, now
        return self._heading_deg

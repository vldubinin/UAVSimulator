"""
Другий закон наведення: на випереджальну точку траєкторії.

Траєкторія «пряма, дуга, пряма» до цільової точки планується так само, як в Autopilote, але потім лишається
незмінною. Літак тримає на ній точку на відстані LOOKAHEAD_S секунд польоту попереду: бічне прискорення
2 V² sin(η) / L, де η — кут між курсом і напрямком на точку (Park, Deyst, How, 2004). Новий план — для нової цілі,
після відходу від траєкторії далі REPLAN_M або коли вона закінчилась.
"""

from __future__ import annotations

import math
from typing import Optional

import autopilote as base
from common import Position, latlon_to_local_m, wrap180

LOOKAHEAD_S: float = 2.5
REPLAN_M: float = 80.0
PATH_STEP_M: float = 10.0


class LookaheadAutopilote(base.Autopilote):
    def __init__(self) -> None:
        super().__init__()
        self._target: Optional[Position] = None
        self._origin = (0.0, 0.0)
        self._points: list[tuple[float, float]] = []
        self._nearest = 0
        self._last = 0  # індекс точки, де траєкторія доходить до цілі

    def _steer(self, position: Position, target: Position, heading_deg: float, dist_m: float, error_deg: float,
               speed_mps: float) -> tuple[float, str]:
        # Відхилення й бічне прискорення рахуються за рухом відносно землі: вітер змінює і напрямок, і швидкість.
        h = math.radians(heading_deg)
        move = (speed_mps * math.sin(h) + self._wind[0], speed_mps * math.cos(h) + self._wind[1])
        ground_mps, course_deg = math.hypot(*move), math.degrees(math.atan2(*move))
        lookahead = LOOKAHEAD_S * ground_mps
        if target != self._target or self._advance(position) > REPLAN_M or self._nearest >= self._last:
            self._maneuver = 0 if target != self._target else self._maneuver
            self._maneuver = self._choose_maneuver(position, heading_deg, dist_m, error_deg, speed_mps)
            self._plan(position, heading_deg, self._path_radius, lookahead, speed_mps)
            self._target = target
        here = latlon_to_local_m(position[0], position[1], *self._origin)
        point = next((p for p in self._points[self._nearest:] if math.dist(p, here) >= lookahead), self._points[-1])
        east, north = point[0] - here[0], point[1] - here[1]
        eta = math.radians(wrap180(math.degrees(math.atan2(east, north)) - course_deg))
        side_accel = 2.0 * ground_mps ** 2 * math.sin(max(-math.pi / 2, min(math.pi / 2, eta))) / max(math.hypot(east, north), 1.0)
        roll = math.degrees(math.atan(side_accel / 9.81))
        return max(-base.BANK_MAX_DEG, min(base.BANK_MAX_DEG, roll)), f"following path ({math.degrees(eta):+.1f}° to lookahead point)"

    def _advance(self, position: Position) -> float:
        """Пересуває найближчу точку вперед уздовж траєкторії; повертає відстань до неї."""
        here = latlon_to_local_m(position[0], position[1], *self._origin)
        window = range(self._nearest, min(self._nearest + 30, len(self._points)))
        self._nearest = min(window, key=lambda i: math.dist(self._points[i], here))
        return math.dist(self._points[self._nearest], here)

    def _plan(self, position: Position, heading_deg: float, radius: float, lookahead: float, speed_mps: float) -> None:
        before, side, arc, after = self._path
        length = before + arc + after
        self._origin, self._nearest = (position[0], position[1]), 0
        east = north = 0.0
        self._points = [(0.0, 0.0)]
        for i in range(math.ceil((length + 2.0 * lookahead) / PATH_STEP_M)):  # продовження за ціль — щоб точка попереду була завжди
            turned = min(max((i + 0.5) * PATH_STEP_M - before, 0.0), arc)
            course = math.radians(heading_deg + side * math.degrees(turned / radius))
            east, north = east + PATH_STEP_M * math.sin(course), north + PATH_STEP_M * math.cos(course)
            time_s = (i + 1) * PATH_STEP_M / speed_mps
            self._points.append((east + self._wind[0] * time_s, north + self._wind[1] * time_s))
        self._last = math.ceil(length / PATH_STEP_M)

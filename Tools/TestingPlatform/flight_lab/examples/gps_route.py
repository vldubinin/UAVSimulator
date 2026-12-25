"""
Маршрут за сенсором GPS — контроль без зору для visual_landmarks.py: ті самі закони наведення, тяга й правило
зарахування точок, інше лише джерело положення. Курс і швидкість — за переміщенням між показами GPS.
Орієнтирів алгоритм не знає, тому шлях за їхньою видимістю не вибирає.

    uavlab run examples/gps_route.py -c test_configs/gps_route.yaml
"""

import math
import sys
from collections import deque
from pathlib import Path

import uavlab
from uavlab import Command, Controller

VISUAL_DIR = Path(uavlab.__file__).resolve().parents[2] / "custom_objects_dataset" / "visual_autopilote"
sys.path.append(str(VISUAL_DIR))  # append: копії модулів поруч (uavlab improve) мають пріоритет
import autopilote  # noqa: E402
import autopilote_lookahead  # noqa: E402
from common import latlon_to_local_m  # noqa: E402

BASELINE_S = 0.5      # відрізок шляху, за яким рахуються курс і швидкість
MIN_BASELINE_M = 5.0


class GpsRoute(Controller):
    rate_hz = 10

    def on_start(self, ctx):
        self.waypoints = [tuple(wp) for wp in ctx.params.get("waypoints", [])]
        if not self.waypoints:
            raise ValueError("controller_params.waypoints порожній")
        if ctx.start_pose is None:
            raise ValueError("потрібна відома точка старту: задайте conditions.start у конфігу тесту")
        guidance = ctx.params.get("guidance", "heading")
        laws = {"heading": autopilote.Autopilote, "lookahead": autopilote_lookahead.LookaheadAutopilote}
        if guidance not in laws:
            raise ValueError(f"guidance: {guidance}; можливі: {', '.join(laws)}")
        self.autopilot = laws[guidance]()
        self.cruise_mps = float(ctx.params["cruise_speed_mps"])
        self.ground_m = float(ctx.params.get("ground_altitude_m", 0.0))
        # Зараховувати точку ближче, ніж вимагає перевірка, — запас на похибку власної оцінки положення.
        self.credit_m = float(ctx.params.get("waypoint_credit_m", ctx.params.get("waypoint_radius_m", 100.0)))
        self.heading_deg, self.speed_mps = float(ctx.start_pose["heading_deg"]), self.cruise_mps
        self.track = deque()  # (час, широта, довгота) за останні BASELINE_S
        self.chord, self.chord_time, self.turn_rate = None, 0.0, 0.0
        self.index = 0

    def _update_course(self, t, lat, lon):
        """Курс у цю мить: хорда відстає від нього на половину повороту за відрізок."""
        self.track.append((t, lat, lon))
        while len(self.track) > 2 and t - self.track[1][0] >= BASELINE_S - 1e-6:
            self.track.popleft()
        t0, lat0, lon0 = self.track[0]
        east, north = latlon_to_local_m(lat, lon, lat0, lon0)
        distance = math.hypot(east, north)
        if t - t0 < BASELINE_S - 1e-6 or distance < MIN_BASELINE_M:
            return
        chord = math.degrees(math.atan2(east, north))
        if self.chord is not None and t > self.chord_time:
            rate = ((chord - self.chord + 180.0) % 360.0 - 180.0) / (t - self.chord_time)
            self.turn_rate += 0.3 * (rate - self.turn_rate)
        self.chord, self.chord_time = chord, t
        self.heading_deg, self.speed_mps = (chord + self.turn_rate * (t - t0) / 2.0) % 360.0, distance / (t - t0)

    def step(self, obs):
        geo = obs.get("drone_geo_position")
        position = None
        if isinstance(geo, dict):
            position = (geo["latitude"], geo["longitude"], geo["altitude_m"] - self.ground_m)
            self._update_course(obs.t, *position[:2])
            for name, value in (("lat", position[0]), ("lon", position[1]), ("alt_m", geo["altitude_m"])):
                self.ctx.log(f"est_{name}", float(value))
            self._advance(position, obs.t)
        else:
            self.track.clear()
        self.ctx.log("has_fix", position is not None)
        self.ctx.log("waypoints_reached", self.index)
        if self.index >= len(self.waypoints):
            return Command(thrust=0.7)
        cmd = self.autopilot.compute_command(position, self.waypoints[self.index], self.heading_deg, self.speed_mps, self.cruise_mps)
        self.ctx.log("status", cmd.status)
        self.ctx.log("dist_to_wp_m", cmd.dist_m)
        self.ctx.log("est_heading_deg", self.heading_deg)
        self.ctx.log("est_speed_mps", self.speed_mps)
        return Command(cmd.roll_deg, cmd.pitch_deg, cmd.yaw_rate_deg_s, cmd.thrust)

    def _advance(self, position, t):
        if self.index >= len(self.waypoints):
            return
        lat, lon, alt = self.waypoints[self.index]
        east, north = latlon_to_local_m(lat, lon, position[0], position[1])
        if math.sqrt(east ** 2 + north ** 2 + (alt - position[2]) ** 2) <= self.credit_m:
            self.ctx.event("waypoint_reached", index=self.index, t=t)
            self.index += 1

    def is_done(self, obs):
        return self.index >= len(self.waypoints)

"""gps_route на плоскій моделі польоту: повний маршрут А1 за показами GPS, за спокою та в боковому вітрі."""
import math
import unittest
from pathlib import Path
from unittest import mock

import yaml

from uavlab.controller import Context, load_controller

ROOT = Path(__file__).resolve().parents[1]
DEG = 111320.0


class GpsRouteTest(unittest.TestCase):
    def fly(self, guidance, wind_north=0.0, gps_lost=(0.0, 0.0)):
        cfg = yaml.safe_load((ROOT / "test_configs" / "gps_route.yaml").read_text(encoding="utf-8"))
        ctrl = load_controller(ROOT / "examples" / "gps_route.py")
        start = cfg["conditions"]["start"]
        ctrl.ctx = ctx = Context(params={**cfg["controller_params"], "guidance": guidance}, start_pose=start)
        ctrl.on_start(ctx)
        k = DEG * math.cos(math.radians(start["latitude"]))
        east = north = roll = pitch = 0.0
        alt, heading, t, worst = start["altitude"], start["heading_deg"], 0.0, 0.0
        with mock.patch("time.monotonic", lambda: t):
            while t < 300 and not ctrl.is_done(None):
                geo = {"latitude": start["latitude"] + north / DEG, "longitude": start["longitude"] + east / k, "altitude_m": alt}
                obs = mock.Mock(t=t)
                obs.get = lambda topic: None if gps_lost[0] <= t < gps_lost[1] else geo
                cmd = ctrl.step(obs)
                for _ in range(5):
                    roll += (cmd.roll_deg - roll) * 0.05
                    pitch += (cmd.pitch_deg - pitch) * 0.05
                    heading += math.degrees(9.81 * math.tan(math.radians(roll)) / 60.0) * 0.02
                    ve, vn = 60 * math.sin(math.radians(heading)), 60 * math.cos(math.radians(heading)) + wind_north
                    east, north, alt = east + ve * 0.02, north + vn * 0.02, alt + 60 * math.sin(math.radians(pitch)) * 0.02
                t += 0.1
                if t > 2 and not gps_lost[0] <= t < gps_lost[1] + 1:
                    course = math.degrees(math.atan2(ve, vn))
                    worst = max(worst, abs((ctrl.heading_deg - course + 180) % 360 - 180))
        return ctrl.index, worst

    def test_flies_whole_route(self):
        for guidance in ("heading", "lookahead"):
            with self.subTest(guidance):
                index, course_error = self.fly(guidance)
                self.assertEqual(index, 6)
                self.assertLess(course_error, 6.0)

    def test_wind_and_short_gps_loss(self):
        self.assertEqual(self.fly("heading", wind_north=-10.0)[0], 6)
        self.assertEqual(self.fly("heading", gps_lost=(20.0, 23.0))[0], 6)


if __name__ == "__main__":
    unittest.main()

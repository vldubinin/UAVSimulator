"""Зараховані точки маршруту звіряються зі справжнім положенням.   python -m unittest discover tests"""
import unittest

import numpy as np
import pandas as pd

from uavlab.analysis.metrics import route_metrics

DEG_M = 111_320.0


class RouteMetricsTest(unittest.TestCase):
    def test_false_credit_is_not_confirmed(self):
        t = np.arange(0.0, 60.0, 0.1)                               # на північ, 50 м/с, 100 м над землею
        truth = pd.DataFrame({"sim_time": t, "geo.latitude": 50 * t / DEG_M, "geo.longitude": 0.0, "geo.altitude_m": 290.0})
        params = {"waypoints": [[1000 / DEG_M, 0.0, 100.0], [2000 / DEG_M, 0.0, 100.0], [9000 / DEG_M, 0.0, 100.0]],
                  "waypoint_radius_m": 100, "ground_altitude_m": 190}
        event = lambda i, at: {"kind": "waypoint_reached", "index": i, "t": at}
        m = route_metrics(truth, [event(0, 18.0), event(1, 55.0)], params)  # другу зараховано за 750 м від неї
        self.assertEqual((m["planned"], m["credited"], m["confirmed"], m["all_confirmed"]), (3, 2, 1, 0.0))
        self.assertEqual([p["confirmed"] for p in m["points"]], [True, False])
        self.assertAlmostEqual(m["points"][1]["true_distance_at_credit_m"], 750.0, delta=1.0)
        self.assertIsNone(route_metrics(truth, [], {}))


if __name__ == "__main__":
    unittest.main()

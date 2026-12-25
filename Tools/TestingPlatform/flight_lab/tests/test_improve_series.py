"""Цикл покращення (llm | optuna | hybrid) і серії на аналітичній «симуляції» замість Unreal."""
import json
import math
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from uavlab import improve, pause
from uavlab.config import load_config
from uavlab.improve import tuner
from uavlab.series import Series

ALGO = "from uavlab import Controller, Command\nSIGN = -1\nclass C(Controller):\n    def step(self, obs):\n        return Command()\n"


def fake_flight(controller, config_path, sessions_dir, extra_path, log_path, show_map=False):
    """Похибка залежить від коефіцієнта; з помилкою в коді (SIGN = -1) критерій недосяжний."""
    cfg = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))
    kp = cfg["autopilot_pid"].get("roll", {}).get("kp", 0.6)
    bug = "SIGN = -1" in Path(controller).read_text(encoding="utf-8")
    fake_flight.calls.append(cfg)
    s = Path(sessions_dir) / f"s{len(fake_flight.calls)}"
    s.mkdir(parents=True)
    error = abs(kp - 2.5) + (5.0 if bug else 0.0)
    (s / "summary.json").write_text(json.dumps({"stop_reason": "goal_reached"}))
    (s / "metrics.json").write_text(json.dumps({"err": error, "time_sync": {"valid": True, "physics_time_ratio_median": 1.0}}))
    (s / "manifest.json").write_text("{}")
    return s


def fake_analyze(session_dir, cfg, use_llm):
    if use_llm:
        fake_analyze.llm += 1
        (session_dir / "report.json").write_text("{}")


class FakeAgent:
    calls = 0

    def __init__(self, *a, **k):
        self.usages = []

    def propose(self, v, context, extra):
        FakeAgent.calls += 1
        v.entry_path.write_text(v.entry_path.read_text(encoding="utf-8").replace("SIGN = -1", "SIGN = 1"), encoding="utf-8")
        return {"summary": "знак", "diff": "-SIGN = -1\n+SIGN = 1"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        fake_flight.calls, fake_analyze.llm, FakeAgent.calls = [], 0, 0
        for target, new in (("uavlab.improve._run_version", fake_flight), ("uavlab.analysis.analyze_session", fake_analyze),
                            ("uavlab.improve.ChangeAgent", FakeAgent), ("time.sleep", lambda s: None),
                            ("uavlab.pause.unreal_alive", lambda: True),
                            ("uavlab.pause.PAUSE_FILE", self.tmp / "pause")):
            p = mock.patch(target, new)
            p.start()
            self.addCleanup(p.stop)
        self.algo = self.tmp / "algo.py"


class ImproveTest(Base):
    def go(self, method, algo=ALGO, tol=0.3, **ic):
        self.algo.write_text(algo, encoding="utf-8")
        val = self.tmp / "val.yaml"
        val.write_text(yaml.safe_dump({"controller_params": {"route": "new"}}))
        cfg = load_config(None, {
            "controller_params": {"route": "old"}, "autopilot_pid": {"roll": {"kp": 0.6}},
            "acceptance": [{"metric": "err", "max": tol}],
            "improve": {"runs_dir": str(self.tmp / "runs"), "method": method, "validation_configs": [str(val)],
                        "tuner": {"space": {"autopilot_pid.roll.kp": {"low": 0.5, "high": 4.0}}, "budget": 10,
                                  "patience": 10}, **ic}})
        return json.loads((improve.run_improve(self.algo, cfg) / "summary.json").read_text(encoding="utf-8"))

    def test_optuna_solves_parameter_defect_without_llm(self):
        r = self.go("optuna", ALGO.replace("-1", "1"))
        self.assertEqual((r["stop_reason"], r["best"]["all_passed"]), ("all_criteria_passed", True))
        self.assertEqual((FakeAgent.calls, fake_analyze.llm), (0, 0))
        self.assertAlmostEqual(r["best_autopilot_pid"]["roll"]["kp"], 2.5, delta=0.3)
        # валідація: знайдений коефіцієнт перенесено, маршрут нового сценарію — збережено
        self.assertEqual(fake_flight.calls[-1]["controller_params"]["route"], "new")
        self.assertEqual(fake_flight.calls[-1]["autopilot_pid"], r["best_autopilot_pid"])

    def test_optuna_alone_cannot_fix_code(self):
        r = self.go("optuna")
        self.assertEqual((r["stop_reason"], r["best"]["all_passed"], r["flights"]), ("tuner_finished", False, 11))

    def test_hybrid_calls_llm_then_retunes(self):
        r = self.go("hybrid", tol=0.3, tuner={"space": {"autopilot_pid.roll.kp": {"low": 0.5, "high": 4.0}},
                                               "budget": 4, "patience": 10, "retune_budget": 3}, max_iterations=1)
        self.assertEqual(FakeAgent.calls, 1)
        self.assertEqual([s["trials"] for s in r["tuner_stages"]][:1], [4])
        self.assertEqual([h["source"] for h in r["history"]][:5], ["optuna"] * 4 + ["llm"])
        self.assertTrue(all(h["source"] == "optuna" for h in r["history"][5:]) and len(r["history"]) > 5)
        center = r["tuner_stages"][1]["center"]["autopilot_pid.roll.kp"]
        for h in r["history"][5:]:
            self.assertLessEqual(abs(h["autopilot_pid"]["autopilot_pid.roll.kp"] - center), 0.25 * 3.5 + 1e-9)

    def test_flight_limit_is_common(self):
        for method in ("optuna", "hybrid"):
            self.assertEqual((self.go(method, max_flights=5)["flights"]), 5)
            shutil.rmtree(self.tmp / "runs")

    def test_interrupted_tuning_resumes_identically(self):
        full = self.go("optuna")
        shutil.rmtree(self.tmp / "runs")
        real, n = fake_flight, len(fake_flight.calls)

        def dies(*a, **k):
            return None if len(real.calls) == n + 5 else real(*a, **k)
        with mock.patch("uavlab.improve._run_version", dies), self.assertRaises(SystemExit):
            self.go("optuna")
        run = next((self.tmp / "runs").iterdir())
        improve.resume_improve(run)
        again = json.loads((run / "summary.json").read_text(encoding="utf-8"))
        key = lambda r: [h["autopilot_pid"] for h in r["history"]]
        self.assertEqual(key(full), key(again))

    def test_loss_keeps_acceptance_order(self):
        ev = lambda p, v, h=None: {"passed": p, "total": 3, "violation": v, "hard_fail": h}
        order = [ev(3, 0), ev(2, .1), ev(2, 10), ev(1, 0.1), ev(0, 30), ev(3, 0, "crash")]
        losses = [tuner.loss_of(e) for e in order]
        self.assertEqual(losses, sorted(losses))


    def test_pause_between_stages_resumes_identically(self):
        full = self.go("optuna")
        shutil.rmtree(self.tmp / "runs")
        n = len(fake_flight.calls)

        def flight(*a, **k):
            if len(fake_flight.calls) == n + 3:
                pause.set_pause()                                 # під час 4-го польоту
            return fake_flight(*a, **k)
        with mock.patch("uavlab.improve._run_version", flight), self.assertRaises(pause.Paused):
            self.go("optuna")
        self.assertEqual(len(fake_flight.calls), n + 4)           # поточний політ завершено, новий не почато
        run = next((self.tmp / "runs").iterdir())
        with self.assertRaises(pause.Paused):
            improve.resume_improve(run)
        pause.clear()
        improve.resume_improve(run)
        again = json.loads((run / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual([h["autopilot_pid"] for h in full["history"]], [h["autopilot_pid"] for h in again["history"]])
        self.assertEqual(len(fake_flight.calls), 2 * n)


class SeriesTest(Base):
    def test_pause_and_closed_unreal_do_not_cost_attempts(self):
        s = self.make()

        def flight(*a, **k):
            if len(fake_flight.calls) == 2:
                pause.set_pause()
            return fake_flight(*a, **k)
        with self.assertRaises(pause.Paused) as e:
            s.run(flight)
        self.assertEqual((e.exception.code, len(s.rows())), (pause.EXIT_CODE, 3))
        pause.clear()
        with mock.patch("uavlab.pause.unreal_alive", lambda: False), self.assertRaises(pause.Paused):
            s.run(fake_flight)
        alive = iter([True, False, False])
        with mock.patch("uavlab.pause.unreal_alive", lambda: next(alive)), self.assertRaises(pause.Paused):
            s.run(lambda *a, **k: None)                           # Unreal закрили посеред польоту
        self.assertEqual(len(s.rows()), 3)
        s.run(fake_flight)
        rows = s.rows()
        self.assertEqual(len({(r["cell"], r["seed"]) for r in rows}), 6)
        self.assertEqual((len(rows), {r["valid"] for r in rows}, {r["attempt"] for r in rows}), (6, {"True"}, {"1"}))
        self.assertEqual(len({r["fingerprint"] for r in rows if r["cell"] == "good"}), 1)

    def make(self, **extra):
        self.algo.write_text(ALGO.replace("-1", "1"), encoding="utf-8")
        (self.tmp / "t.yaml").write_text(yaml.safe_dump({"acceptance": [{"metric": "err", "max": 1.0}]}))
        cell = {"controller": "algo.py", "config": "t.yaml"}
        spec = {"name": "x", "seeds": [1, 2, 3], "pause_s": 0, "metrics": {"err": "err"}, "cells": [
            {"id": "good", **cell, "set": {"autopilot_pid": {"roll": {"kp": 2.0}}, "conditions": {"turbulence": {"level": "light"}}}},
            {"id": "bad", **cell, "set": {"autopilot_pid": {"roll": {"kp": 0.5}}}}], **extra}
        (self.tmp / "s.yaml").write_text(yaml.safe_dump(spec))
        return Series(self.tmp / "s.yaml")

    def test_shuffled_order_is_repeatable(self):
        order = lambda **k: [(s, c["id"]) for s, c in self.make(seeds=list(range(12)), **k).plan()]
        plain, mixed = order(), order(shuffle_seed=7)
        self.assertEqual(mixed, order(shuffle_seed=7))
        self.assertNotEqual(mixed, plain)
        self.assertEqual(sorted(mixed), sorted(plain))           # ті самі прогони, зерна — по черзі
        self.assertEqual([s for s, _ in mixed], [s for s, _ in plain])

    def test_start_jitter_is_repeatable_and_bounded(self):
        from uavlab.series import with_seed
        cfg = {"conditions": {"start": {"latitude": 50.0, "longitude": 36.0, "altitude": 400.0, "heading_deg": 5.0}}}
        jitter = {"position_m": 40, "altitude_m": 10, "heading_deg": 10}
        starts = [with_seed(cfg, s, jitter)["conditions"]["start"] for s in range(50)]
        self.assertEqual(starts[3], with_seed(cfg, 3, jitter)["conditions"]["start"])
        self.assertEqual(len({s["latitude"] for s in starts}), 50)
        self.assertEqual(cfg["conditions"]["start"]["latitude"], 50.0)      # вихідний конфіг не змінено
        for s in starts:
            east = (s["longitude"] - 36.0) * 111320.0 * math.cos(math.radians(50.0))
            self.assertLessEqual(math.hypot(east, (s["latitude"] - 50.0) * 111320.0), 40.1)
            self.assertLessEqual(abs(s["altitude"] - 400.0), 10.0)
            self.assertLessEqual(abs((s["heading_deg"] - 5.0 + 180.0) % 360.0 - 180.0), 10.0)

    def test_table_resume_and_invalid_runs(self):
        failing = {"left": 1}

        def flaky(*a, **k):
            if len(fake_flight.calls) == 3 and failing["left"]:
                failing["left"] -= 1
                return None
            return fake_flight(*a, **k)
        s = self.make()
        text = s.run(flaky).read_text(encoding="utf-8")
        self.assertIn("| good | 3/3 | 3/3 | 0.5 ± 0 |", text)
        self.assertIn("| bad | 3/3 | 0/3 | 2 ± 0 |", text)
        self.assertIn("no_session", text)
        self.assertEqual([c["conditions"]["turbulence"]["seed"] for c in fake_flight.calls if c["conditions"]], [1, 2, 3])
        n = len(fake_flight.calls)
        self.make().run(flaky)
        self.assertEqual(len(fake_flight.calls), n)            # повторний запуск нічого не дублює
        self.algo.write_text(ALGO, encoding="utf-8")
        with self.assertRaises(SystemExit):                     # змінений алгоритм не змішується зі старим
            Series(self.tmp / "s.yaml").run(flaky)


if __name__ == "__main__":
    unittest.main()

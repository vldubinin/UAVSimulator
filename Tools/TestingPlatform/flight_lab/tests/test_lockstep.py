"""Покроковий режим стенда проти імітації Unreal (без рушія).   python -m unittest discover tests"""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

import zmq

from uavlab.bench import run_test
from uavlab.config import load_config

DT, BUS_EVERY = 0.02, 2
CONTROLLER = '''
import time
SLOW = 0.0
from uavlab import Controller, Command
class C(Controller):
    rate_hz = 12.5
    def step(self, obs):
        if SLOW and not getattr(self, "slept", False):
            self.slept = True
            time.sleep(SLOW)
        return Command(roll_deg=obs.t, pitch_deg=0.0, yaw_rate_deg_s=0.0, thrust=0.5)
'''


class FakeUnreal(threading.Thread):
    """Мінімальна копія логіки UTestSessionSubsystem + UAttitudeControlComponent::WaitForStepDone."""

    def __init__(self, ports, frames, connect_delay=0.0):
        super().__init__(daemon=True)
        self.ports, self.frames, self.connect_delay = ports, frames, connect_delay
        self.log, self.start_req, self.acked, self.resends, self.stop_reason = [], None, 0, 0, None
        self.commands = []

    def reply(self, req):
        c = req["command"]
        if c == "START":
            self.start_req = req
            return {"ok": True, "session_id": "s", "mode": "AutoTrack", "autopilot_active": True,
                    "lockstep_active": "lockstep" in req, "fixed_step_active": True, "fixed_step_s": DT,
                    "physics_cap_per_frame_s": 0.0208}
        if c == "STOP":
            self.stop_reason = req.get("reason")
        if c == "STATUS":
            return {"ok": True, "running": False}
        if c == "GET_MANIFEST":
            return {"ok": True, "manifest": {}}
        return {"ok": True, "aircraft": ["A"]}

    def pump(self, timeout=0):
        while self.rep.poll(timeout):
            self.rep.send_string(json.dumps(self.reply(json.loads(self.rep.recv_string()))))
            timeout = 0

    def run(self):
        ctx = zmq.Context()
        self.rep, pub, pull, ev = ctx.socket(zmq.REP), ctx.socket(zmq.PUB), ctx.socket(zmq.PULL), ctx.socket(zmq.PUB)
        self.rep.bind(f"tcp://127.0.0.1:{self.ports[2]}")
        ev.bind(f"tcp://127.0.0.1:{self.ports[3]}")
        while self.start_req is None:
            self.pump(50)
        time.sleep(self.connect_delay)
        pub.setsockopt(zmq.SNDHWM, 2)
        pub.bind(f"tcp://127.0.0.1:{self.ports[0]}")
        pull.bind(f"tcp://127.0.0.1:{self.ports[1]}")
        seq = 0
        for frame in range(self.frames):
            t = 100.0 + frame * DT
            began = last = time.monotonic()
            while self.acked < seq and self.stop_reason is None:      # WaitForStepDone
                if pull.poll(5):
                    m = json.loads(pull.recv_string())
                    if m["command_type"] == "STEP_DONE":
                        self.acked = max(self.acked, m["seq"])
                    else:
                        self.commands.append((frame, m))
                self.pump()
                if time.monotonic() - last > 0.1:
                    last = time.monotonic(); self.resends += 1; pub.send_multipart(packet)
                assert time.monotonic() - began < 10, f"зависло на пакеті {seq}"
            if self.stop_reason:
                break
            if frame % BUS_EVERY == 1:
                seq += 1
                truth = {"attitude_deg": {}, "velocity_world_mps": [20, 0, 0], "airspeed_mps": 20.0}
                packet = [json.dumps({"seq": seq, "timestamp": t, "sensors": [{"topic": "flight_truth", "timestamp": t}]}).encode(),
                          json.dumps(truth).encode()]
                self.log.append((seq, frame, t)); pub.send_multipart(packet)
        while self.stop_reason is None:
            self.pump(50)
        for s in (self.rep, pub, pull, ev):
            s.close(0)
        ctx.term()


class LockstepTest(unittest.TestCase):
    def fly(self, base, slow=0.0, **kw):
        ports = [base + i for i in range(4)]
        sim = FakeUnreal(ports, **kw); sim.start()
        with tempfile.TemporaryDirectory() as tmp:
            algo = Path(tmp) / "algo.py"; algo.write_text(CONTROLLER.replace("SLOW = 0.0", f"SLOW = {slow}"), encoding="utf-8")
            names = ("sensors", "commands", "control", "events")
            cfg = load_config(None, {
                "simulation": {"lockstep": {"enabled": True, "latency_s": 0.1}},
                "stop": {"time_limit_s": 1.99, "telemetry_timeout_s": 1.0}, "analysis": {"enabled": False},
                "endpoints": {n: f"tcp://127.0.0.1:{p}" for n, p in zip(names, ports)},
                "record": {"sessions_dir": str(Path(tmp) / "s")}})
            out = run_test(algo, cfg)
            steps = [json.loads(x) for x in (out / "steps.jsonl").read_text(encoding="utf-8").splitlines()] \
                if (out / "steps.jsonl").exists() else None
        sim.join(5)
        self.assertFalse(sim.is_alive())
        return sim, steps

    def test_every_packet_processed_in_order_and_repeatable(self):
        first, _ = self.fly(45550, frames=400)
        late, _ = self.fly(45560, frames=400, connect_delay=0.3)
        self.assertEqual(first.start_req["lockstep"], {"latency_s": 0.1, "timeout_s": 120.0})
        self.assertEqual(first.stop_reason, "time_limit")
        key = lambda s: [(f, m["obs_time"], round(m["roll"], 9)) for f, m in s.commands]
        self.assertGreater(len(first.commands), 20)
        self.assertEqual(key(first), key(late))              # однаково незалежно від моменту під'єднання
        slow, _ = self.fly(45570, frames=400, slow=1.5)       # крок довший за telemetry_timeout_s
        self.assertEqual(slow.stop_reason, "time_limit")
        self.assertEqual(key(first), key(slow))              # і від швидкості алгоритму
        times = {t for _, _, t in first.log}
        for frame, m in first.commands:                       # команда приходить до початку наступного кадру
            self.assertIn(m["obs_time"], times)
            self.assertAlmostEqual(100.0 + frame * DT - m["obs_time"], DT, places=6)


if __name__ == "__main__":
    unittest.main()

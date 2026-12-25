"""
Політ, що записується як траєкторія цілі для А2: чергування рівних ділянок, віражів і зміни висоти.
Розклад заданий часом і не залежить від супроводжувача.

    uavlab run examples/target_trajectory.py -c test_configs/target_trajectory.yaml
"""

from uavlab import Command, Controller


class TargetTrajectory(Controller):
    rate_hz = 20

    def on_start(self, ctx):
        p = ctx.params
        self.segments = [tuple(map(float, s)) for s in p["segments"]]  # (тривалість с, крен град, висота відносно старту м)
        self.thrust = float(p.get("thrust", 0.6))
        self.kp_alt, self.kd_alt = float(p.get("kp_alt_deg_per_m", 0.15)), float(p.get("kd_alt_deg_per_mps", 0.8))
        self.max_pitch = float(p.get("max_pitch_deg", 6.0))
        self.start_time, self.start_alt, self.last = None, None, None
        self.finished = False

    def step(self, obs):
        geo = obs.get("drone_geo_position")
        if not isinstance(geo, dict):
            return Command(thrust=self.thrust)
        alt = float(geo["altitude_m"])
        if self.start_time is None:
            self.start_time, self.start_alt = obs.t, alt
        climb = 0.0 if self.last is None or obs.t - self.last[0] < 1e-3 else (alt - self.last[1]) / (obs.t - self.last[0])
        self.last = (obs.t, alt)
        t = obs.t - self.start_time
        for duration, roll, height in self.segments:
            if t < duration:
                break
            t -= duration
        else:
            self.finished = True
            roll, height = 0.0, self.segments[-1][2]
        pitch = self.kp_alt * (self.start_alt + height - alt) - self.kd_alt * climb + 3.0 * (roll / 45.0) ** 2
        return Command(roll, max(-self.max_pitch, min(self.max_pitch, pitch)), 0.0, self.thrust)

    def is_done(self, obs):
        return self.finished

"""
Bench — головний цикл стенда:

  1. зв'язок з Unreal (PING на :5557) -> START (start: auto) або очікування session_start (start: wait);
  2. маніфест умов тесту (GET_MANIFEST) -> manifest.json, ctx.manifest;
  3. цикл: вичитати шину (:5555) -> записати truth/сенсори -> з частотою rate_hz викликати
     controller.step(obs) -> PUSH команди (:5556) -> записати крок;
  4. зупинка: session_end з Unreal (Q у меню) | критерій стенда (час, аварія, дистанція, висота,
     втрата телеметрії, виняток алгоритму, is_done) | Ctrl+C  -> STOP у Unreal;
  5. фіналізація запису -> автоматичний аналіз (метрики + Claude) -> report.html.
"""

from __future__ import annotations

import math
import time
import traceback
from pathlib import Path
from typing import Optional

import zmq

from . import simclock
from .livemap import start_live_map
from .controller import Command, Context, load_controller
from .observation import BINARY_TOPICS, LazySensors, Observation, Truth, parse_payload
from .recorder import SessionRecorder
from .stop_criteria import StopCriteria
from .tile_watch import HINT as TILE_HINT, TileWatch
from .transport import CommandClient, SensorBusClient, SessionClient, SessionUnavailable

TRUTH_TOPIC = "flight_truth"


def _log(msg: str) -> None:
    print(f"[uavlab] {msg}", flush=True)


def _to_command(value) -> Optional[Command]:
    if value is None or isinstance(value, Command):
        return value
    if isinstance(value, dict):
        return Command(**value)
    if isinstance(value, (tuple, list)) and len(value) == 4:
        return Command(*value)
    raise TypeError(f"step() має повертати Command, dict, (roll, pitch, yaw_rate, thrust) або None, а не {type(value).__name__}")


class _Waiter:
    """Очікування старту сесії: або через UTestSessionSubsystem, або (fallback) за першим пакетом шини."""

    def __init__(self, bus: SensorBusClient, session: SessionClient, has_session: bool) -> None:
        self.bus, self.session, self.has_session = bus, session, has_session
        self.buffered_events: list[dict] = []

    def wait_for_session_start(self) -> Optional[str]:
        _log("Очікування старту: натисніть Start у меню Unreal (Ctrl+C — скасувати)...")
        while True:
            if self.has_session:
                for ev in self.session.poll_events():
                    self.buffered_events.append(ev)
                    if ev.get("type") == "session_start":
                        return ev.get("session_id")
                time.sleep(0.05)
            else:
                for _, payloads in self.bus.receive_all(200):
                    if TRUTH_TOPIC in payloads:
                        return None


def _map_state(t: float, truth: Optional[dict], payloads: dict, progress, status) -> dict:
    """Стан для живої карти: позиція з flight_truth, інакше з сенсора drone_geo_position."""
    msg = {"t": t, "reached": progress, "status": status}
    if isinstance(truth, dict) and isinstance(truth.get("geo"), dict):
        g = truth["geo"]
        msg.update(lat=g.get("latitude"), lon=g.get("longitude"), alt=g.get("altitude_m", 0.0),
                   heading=truth.get("heading_deg"), airspeed=truth.get("airspeed_mps", 0.0),
                   roll=(truth.get("attitude_deg") or {}).get("roll", 0.0))
    elif "drone_geo_position" in payloads:
        g = parse_payload("drone_geo_position", payloads["drone_geo_position"])
        if isinstance(g, dict):
            msg.update(lat=g.get("latitude"), lon=g.get("longitude"), alt=g.get("altitude_m", 0.0))
    return msg


def _report_time_mode(resp: dict, sim_cfg: dict) -> None:
    if not sim_cfg.get("fixed_step_s"):
        return
    if "fixed_step_active" not in resp:
        _log("УВАГА: збірка Unreal не підтримує fixed_step_s — час іде в реальному режимі; при низькому FPS "
             "фізика відставатиме від годинника. Перезберіть C++ модуль.")
        return
    cap = resp.get("physics_cap_per_frame_s") or 0.0
    _log(f"Фіксований крок часу: {resp.get('fixed_step_s'):.4f} с/кадр (ліміт фізики {cap:.4f} с/кадр) — "
         "секунди стенда = секунди фізики")
    if cap and resp.get("fixed_step_s", 0) > cap + 1e-6:
        _log(f"УВАГА: крок більший за ліміт фізики — фізика відставатиме у {resp['fixed_step_s'] / cap:.2f} раза. "
             f"Зменшіть simulation.fixed_step_s до <= {cap:.4f}.")


def _start_fields(cfg: dict) -> dict:
    """Поля команди START із конфігу (START лишається сумісним зі старими збірками: нове — лише коли задано)."""
    fields: dict = {"mode": cfg.get("mode")}
    if cfg.get("scenario_slot"):
        fields["scenario_slot"] = cfg["scenario_slot"]
    if cfg.get("autopilot_pid"):
        fields["pid_overrides"] = cfg["autopilot_pid"]  # застосовуються до побудови маніфесту
    if (cfg.get("simulation") or {}).get("fixed_step_s"):
        fields["fixed_step_s"] = float(cfg["simulation"]["fixed_step_s"])
    lock = (cfg.get("simulation") or {}).get("lockstep") or {}
    if lock.get("enabled"):
        fields["lockstep"] = {"latency_s": float(lock.get("latency_s", 0.0)), "timeout_s": float(lock.get("timeout_s", 120.0))}
    air = cfg.get("aircraft") or {}
    for key, name in (("tracker", "tracker_class"), ("target", "target_class"),
                      ("target_spawn_offset_m", "target_spawn_offset_m"), ("record_slot", "record_slot")):
        if air.get(key) is not None:
            fields[name] = air[key]
    if air.get("override_recorded_target_class"):
        fields["override_recorded_target_class"] = True
    if cfg.get("conditions"):
        fields["conditions"] = cfg["conditions"]
    return fields


def _wait_for_tiles(session: SessionClient, fields: dict, timeout_s: float) -> float:
    """PREPARE + очікування тайлів у точці старту. Таймаут — помилка: прогін над недовантаженою
    місцевістю не можна порівнювати з іншими."""
    resp = session.request("PREPARE", **{k: fields[k] for k in ("mode", "scenario_slot", "conditions") if k in fields})
    if not resp.get("ok"):
        raise SystemExit(f"[uavlab] Unreal відхилив PREPARE: {resp.get('error')}")
    began = time.monotonic()
    while True:
        tiles = session.request("STATUS").get("tiles") or {}
        waited = time.monotonic() - began
        if tiles.get("ready"):
            _log(f"Тайли в точці старту завантажено за {waited:.1f} с")
            return waited
        if waited > timeout_s:
            session.try_request("RESET_CONDITIONS")
            raise SystemExit(f"[uavlab] Тайли не завантажились за {timeout_s:.0f} с "
                             f"(прогрес {tiles.get('progress', 0):.1f} %)")
        time.sleep(0.25)


TILE_CHECK_S = 5.0           # як часто перевіряти відмови сервера плиток, с годинника ПК
START_TOLERANCE_M = 20.0     # перший пакет може надійти за кілька кадрів після старту
START_TOLERANCE_DEG = 5.0


def start_pose_error(start: dict, truth: Optional[dict]) -> Optional[str]:
    """Чи літак справді стартував із conditions.start. Опис розбіжності або None."""
    geo = (truth or {}).get("geo") or {}
    if not geo or truth.get("heading_deg") is None:
        return None
    east = (geo["longitude"] - start["longitude"]) * math.cos(math.radians(start["latitude"])) * 111_320.0
    north = (geo["latitude"] - start["latitude"]) * 111_320.0
    distance = math.hypot(east, north, geo["altitude_m"] - start["altitude"])
    turn = abs((truth["heading_deg"] - start["heading_deg"] + 180.0) % 360.0 - 180.0)
    if distance <= START_TOLERANCE_M and turn <= START_TOLERANCE_DEG:
        return None
    return f"старт не збігається з conditions.start: {distance:.0f} м, курс {turn:.0f}°"


def run_test(controller_path: str | Path, cfg: dict) -> Path:
    controller_path = Path(controller_path).resolve()
    controller = load_controller(controller_path, cfg.get("controller_class"))
    ep = cfg["endpoints"]
    sim_cfg = cfg.get("simulation") or {}

    zctx = zmq.Context()
    bus = SensorBusClient(zctx, ep["sensors"])
    lockstep = bool((sim_cfg.get("lockstep") or {}).get("enabled"))
    if lockstep and cfg["start"] != "auto":
        raise SystemExit("[uavlab] Покроковий режим (simulation.lockstep) працює лише зі start: auto.")
    commands = CommandClient(zctx, ep["commands"], lockstep=lockstep)
    session = SessionClient(zctx, ep["control"], ep["events"])
    tiles = TileWatch((cfg.get("wait_for_tiles") or {}).get("max_errors", 10))
    tiles_checked = time.monotonic()

    _log(f"Тест: {cfg['name']}  |  алгоритм: {controller_path.name} ({type(controller).__name__})")

    # ── 1. Зв'язок і старт ────────────────────────────────────────────────
    ping = session.try_request("PING")
    has_session = bool(ping and ping.get("ok"))
    if not has_session:
        if cfg["start"] == "auto":
            raise SystemExit(
                "[uavlab] Unreal не відповідає на канал керування сесією "
                f"({ep['control']}). Запустіть PIE/гру з UAVSimulator (UTestSessionSubsystem) "
                "або вкажіть start: wait, щоб стартувати вручну з меню."
            )
        _log("УВАГА: канал сесії недоступний — режим сумісності (без маніфесту, старт/стоп лише вручну).")

    waiter = _Waiter(bus, session, has_session)
    session_id: Optional[str] = None
    status = session.try_request("STATUS") if has_session else None

    if status and status.get("running"):
        if any(k in _start_fields(cfg) for k in ("lockstep", "conditions", "tracker_class", "target_class")):
            raise SystemExit("[uavlab] Симуляція вже запущена, а конфіг задає умови, літаки або покроковий режим — "
                             "вони діють лише зі старту. Зупиніть симуляцію (Q) і повторіть.")
        session_id = status.get("session_id")
        _log(f"Симуляція вже запущена — під'єднуюсь до сесії {session_id}")
    elif cfg["start"] == "auto":
        fields = _start_fields(cfg)
        new_fields = [k for k in ("conditions", "tracker_class", "target_class", "lockstep", "target_spawn_offset_m") if k in fields]
        if (new_fields or (cfg.get("wait_for_tiles") or {}).get("enabled")) and not session.request("LIST_AIRCRAFT").get("ok"):
            # Стара збірка мовчки пропустила б невідомі поля START — прогін пішов би не в тих умовах.
            raise SystemExit(f"[uavlab] Збірка Unreal не підтримує {', '.join(new_fields) or 'wait_for_tiles'} — перезберіть C++ модуль.")
        wait_cfg = cfg.get("wait_for_tiles") or {}
        if wait_cfg.get("enabled"):
            _wait_for_tiles(session, fields, float(wait_cfg.get("timeout_s", 180.0)))
        resp = session.request("START", **fields)
        if not resp.get("ok"):
            raise SystemExit(f"[uavlab] Unreal відхилив START: {resp.get('error')}")
        session_id = resp.get("session_id")
        _log(f"Симуляцію запущено: режим {resp.get('mode')}, сесія {session_id}")
        if not resp.get("autopilot_active"):
            _log("УВАГА: автопілот (UAttitudeControlComponent) не активний — команди не впливатимуть на літак. "
                 "Використовуйте режим AutoTrack або PlaybackAndAutoTrack.")
        _report_time_mode(resp, sim_cfg)
        if fields.get("record_slot") and resp.get("record_slot") != fields["record_slot"]:
            session.try_request("STOP", reason="record_unavailable")
            raise SystemExit("[uavlab] Збірка Unreal не вміє записувати траєкторію (record_slot) — перезберіть C++ модуль.")
        if lockstep and not resp.get("lockstep_active"):
            session.try_request("STOP", reason="lockstep_unavailable")
            raise SystemExit("[uavlab] Unreal не ввімкнув покроковий режим: потрібні автопілот (AutoTrack / "
                             "PlaybackAndAutoTrack) та активна шина сенсорів.")
        if lockstep:
            _log(f"Покроковий режим: симуляція чекає на алгоритм, затримка команд {sim_cfg['lockstep']['latency_s']} с")
    else:
        session_id = waiter.wait_for_session_start()

    if has_session and sim_cfg.get("fixed_step_s") and cfg["start"] != "auto":
        # Сесію стартували з меню — фіксований крок вмикаємо вже після старту.
        _report_time_mode(session.try_request("SET_FIXED_STEP", fixed_step_s=float(sim_cfg["fixed_step_s"])) or {},
                          sim_cfg)

    if has_session and cfg.get("autopilot_pid") and cfg["start"] != "auto":
        # Сесію стартували з меню — PID-перевизначення шлемо вже після старту.
        resp = session.try_request("SET_AUTOPILOT_PID", pid_overrides=cfg["autopilot_pid"])
        if not (resp and resp.get("ok")):
            _log(f"УВАГА: autopilot_pid не застосовано: {(resp or {}).get('error')}")

    manifest: dict = {}
    if has_session:
        resp = session.try_request("GET_MANIFEST")
        manifest = (resp or {}).get("manifest", {}) if resp and resp.get("ok") else {}
    if cfg.get("autopilot_pid") and manifest.get("aircraft") and not any(
            "gain_schedule_active" in (a.get("autopilot") or {}) for a in manifest["aircraft"]):
        _log("УВАГА: autopilot_pid задано, але збірка Unreal ще не підтримує pid_overrides "
             "(немає gain_schedule_active у маніфесті) — PID НЕ змінено. Перезберіть C++ модуль.")
    session_id = session_id or time.strftime("%Y%m%d_%H%M%S_local")

    rec_cfg = cfg["record"]
    recorder = SessionRecorder(
        Path(rec_cfg["sessions_dir"]), f"{session_id}_{controller_path.stem}", cfg, controller_path,
        sensors_max_hz=rec_cfg.get("sensors_max_hz", 10.0), record_sensors=rec_cfg.get("sensors", True),
        extra_sources=rec_cfg.get("extra_sources") or [],
        sensor_topics=rec_cfg.get("sensor_topics"), max_sensor_payload_kb=rec_cfg.get("max_sensor_payload_kb", 16),
    )
    recorder.write_manifest(manifest)
    for ev in waiter.buffered_events:
        recorder.add_event(ev)
    _log(f"Запис сесії: {recorder.dir.resolve()}")

    start_pose = (cfg.get("conditions") or {}).get("start")
    start_pose = {k: float(v) for k, v in start_pose.items()} if start_pose else None
    start_checked = start_pose is None
    ctx = Context(manifest=manifest, params=dict(cfg.get("controller_params") or {}), start_pose=start_pose,
                  session_id=session_id, session_dir=recorder.dir)
    controller.ctx = ctx

    # Модулі алгоритму бачать час симуляції замість годинника ПК (простір імен `time` у їхніх файлах).
    clock_dirs = [controller_path.parent] + [
        (Path(e) if Path(e).is_absolute() else controller_path.parent / e).parent
        if (Path(e) if Path(e).is_absolute() else controller_path.parent / e).is_file()
        else (Path(e) if Path(e).is_absolute() else controller_path.parent / e)
        for e in (rec_cfg.get("extra_sources") or [])]
    use_sim_clock = bool(sim_cfg.get("sim_clock", True))

    stop = StopCriteria(cfg["stop"])
    rate_hz = float(controller.rate_hz or cfg["control_rate_hz"])
    period = 1.0 / max(rate_hz, 0.1)
    use_truth = bool(cfg.get("use_truth", True))

    stop_reason: Optional[str] = None
    unreal_stopped = False
    live = None
    map_progress = None
    map_status = None
    step_errors = collisions = 0
    started_wall = time.time()
    first_t: Optional[float] = None
    last_t: Optional[float] = None

    try:
        controller.on_start(ctx)
        if use_sim_clock:
            patched = simclock.patch_user_modules(clock_dirs)
            if patched:
                _log(f"Годинник симуляції підставлено в модулі алгоритму: {', '.join(sorted(patched))}")
        if (cfg.get("viz") or {}).get("enabled"):
            live = start_live_map(cfg, manifest)
        recorder.add_event({"type": "bench", "kind": "test_started", "session_id": session_id,
                            "rate_hz": rate_hz, "use_truth": use_truth})

        latest_payloads: dict[str, bytes] = {}
        sensor_times: dict[str, float] = {}
        latest_truth: Optional[dict] = None
        latest_bus_time: Optional[float] = None
        new_data = False
        last_bus_wall = time.monotonic()
        last_step_wall: Optional[float] = None
        last_step_sim: Optional[float] = None
        clock_repatched = False
        last_print = 0.0
        prev_cmd: Optional[Command] = None
        pending_seq: Optional[int] = None  # покроковий режим: пакет, обробку якого ще не підтверджено
        last_seq = 0

        while stop_reason is None:
            timeout_ms = 20
            if pending_seq is not None:  # минула ітерація завершилась — усі її команди вже надіслано
                commands.step_done(pending_seq)
                pending_seq = None
                last_bus_wall = time.monotonic()  # увесь час кроку шина чекала на нас, а не мовчала

            # ── шина сенсорів ──────────────────────────────────────────────
            for envelope, payloads in bus.receive_all(timeout_ms, limit=1 if lockstep else None):
                if lockstep:
                    seq = int(envelope.get("seq", 0))
                    pending_seq = seq
                    last_bus_wall = time.monotonic()
                    if seq <= last_seq:
                        continue  # повтор: Unreal не дочекався підтвердження й надіслав пакет ще раз
                    last_seq = seq
                bus_time = float(envelope.get("timestamp", 0.0))
                wall = time.time()
                last_bus_wall = time.monotonic()
                for topic, payload in payloads.items():
                    latest_payloads[topic] = payload
                    sensor_times[topic] = bus_time
                    if topic == TRUTH_TOPIC:
                        latest_truth = parse_payload(topic, payload)
                        if isinstance(latest_truth, dict):
                            recorder.add_truth(bus_time, wall, latest_truth)
                    elif topic not in BINARY_TOPICS:
                        recorder.add_sensor(topic, bus_time, payload)
                latest_bus_time = bus_time
                first_t = bus_time if first_t is None else first_t
                last_t = bus_time
                new_data = True

            # ── події сесії з Unreal ───────────────────────────────────────
            if has_session:
                for ev in session.poll_events():
                    recorder.add_event(ev)
                    if ev.get("type") == "session_end":
                        stop_reason = f"unreal:{ev.get('reason', 'stop')}"
                        unreal_stopped = True
                    elif ev.get("kind") == "collision":
                        collisions += 1
                        _log(f"Зіткнення з {ev.get('other_actor')} (швидкість {ev.get('speed_mps', 0):.1f} м/с)")
                        if stop.on_crash:
                            stop_reason = "crash"
            if stop_reason:
                break

            if live is not None and latest_bus_time is not None:
                live.update(_map_state(latest_bus_time, latest_truth, latest_payloads, map_progress, map_status))

            if time.monotonic() - last_bus_wall > stop.telemetry_timeout_s:
                stop_reason = "telemetry_lost"
                break
            if latest_bus_time is None:
                continue

            truth_obj = Truth(latest_truth) if isinstance(latest_truth, dict) else None
            if not start_checked and isinstance(latest_truth, dict):
                start_checked = True
                mismatch = start_pose_error(start_pose, latest_truth)
                if mismatch:
                    _log(f"ПОМИЛКА: {mismatch}")
                    recorder.add_event({"type": "bench", "kind": "start_mismatch", "detail": mismatch})
                    stop_reason = "start_mismatch"
                    break
            if time.monotonic() - tiles_checked > TILE_CHECK_S:
                tiles_checked = time.monotonic()
                if tiles.failed():
                    _log(f"ПОМИЛКА: {TILE_HINT}")
                    recorder.add_event({"type": "bench", "kind": "tiles_unavailable", "errors": tiles.errors})
                    stop_reason = "tiles_unavailable"
                    break
            reason = stop.check_truth(latest_bus_time, truth_obj)
            if reason:
                stop_reason = reason
                break

            # ── крок алгоритму ─────────────────────────────────────────────
            # Крок алгоритму за часом СИМУЛЯЦІЇ (не годинника ПК): rate_hz — кроків за секунду світу Unreal,
            # тож при повільній симуляції алгоритм не отримує зайвих кроків з тими самими даними.
            now = time.monotonic()
            if not new_data:
                continue
            if last_step_sim is not None and latest_bus_time - last_step_sim < period * 0.999:
                continue
            dt_sim = 0.0 if last_step_sim is None else latest_bus_time - last_step_sim
            last_step_sim = latest_bus_time
            new_data = False
            simclock.CLOCK.set(latest_bus_time)

            obs = Observation(
                t=latest_bus_time,
                wall_time=time.time(),
                dt=dt_sim,
                sensors=LazySensors({t: p for t, p in latest_payloads.items() if t != TRUTH_TOPIC or use_truth}),
                truth=truth_obj if use_truth else None,
                sensor_times=dict(sensor_times),
            )

            t0 = time.perf_counter()
            cmd: Optional[Command] = None
            done = False
            try:
                cmd = _to_command(controller.step(obs))
                done = bool(controller.is_done(obs))
            except Exception:
                step_errors += 1
                tb = traceback.format_exc()
                _log(f"Виняток у step():\n{tb}")
                recorder.add_event({"type": "bench", "kind": "controller_exception", "sim_time": obs.t, "traceback": tb})
                if step_errors >= stop.max_step_errors:
                    stop_reason = "controller_exception"
            latency_ms = (time.perf_counter() - t0) * 1000.0

            sent = commands.send(cmd, obs.t if lockstep else None) if cmd is not None else False
            logs, ctrl_events = ctx._take()
            if live is not None:
                live.add_markers(ctx._take_map())
                for key in ("waypoints_reached", "waypoint_index"):
                    if isinstance(logs.get(key), (int, float)) and not isinstance(logs.get(key), bool):
                        map_progress = int(logs[key])
                        break
                if isinstance(logs.get("status"), str):
                    map_status = logs["status"][:60]
            else:
                ctx._take_map()
            for e in ctrl_events:
                recorder.add_event({"type": "controller", "sim_time": obs.t, **e})

            row = {
                "sim_time": obs.t,
                "wall_time": obs.wall_time,
                "dt_wall": (now - last_step_wall) if last_step_wall is not None else None,
                "dt_sim": dt_sim,
                "step_latency_ms": latency_ms,
                "cmd_sent": sent,
                "cmd_held": cmd is None,
            }
            effective = cmd or prev_cmd
            if effective is not None:
                row.update({"cmd.roll_deg": effective.roll_deg, "cmd.pitch_deg": effective.pitch_deg,
                            "cmd.yaw_rate_deg_s": effective.yaw_rate_deg_s, "cmd.thrust": effective.thrust})
            for k, v in logs.items():
                row[f"log.{k}"] = v if isinstance(v, (int, float, str, bool)) or v is None else str(v)
            recorder.add_step(row)
            last_step_wall = now
            prev_cmd = effective
            if use_sim_clock and not clock_repatched:  # модулі, імпортовані ліниво в першому step()
                simclock.patch_user_modules(clock_dirs)
                clock_repatched = True

            if done and stop_reason is None:
                stop_reason = "goal_reached"
            if stop_reason is None:
                stop_reason = stop.check_progress(obs.t, logs)
                if stop_reason:
                    _log(f"Немає прогресу за '{stop.progress_key}' {stop.no_progress_s} с — зупинка")

            if now - last_print >= 1.0 and truth_obj is not None:
                last_print = now
                c = effective or Command()
                _log(f"t={stop.elapsed(obs.t):6.1f}s  alt={truth_obj.alt_m or 0:7.1f}m  "
                     f"V={truth_obj.airspeed_mps:5.1f}м/с  roll={truth_obj.roll_deg:6.1f}°  "
                     f"pitch={truth_obj.pitch_deg:6.1f}°  | cmd roll={c.roll_deg:6.1f} pitch={c.pitch_deg:6.1f} "
                     f"yaw_rate={c.yaw_rate_deg_s:5.1f} thr={c.thrust:4.2f}")

    except KeyboardInterrupt:
        stop_reason = stop_reason or "user_interrupt"
    finally:
        stop_reason = stop_reason or "unknown"
        _log(f"Зупинка тесту: {stop_reason}")
        if live is not None:
            live.finish(stop_reason)
        if has_session and not unreal_stopped:
            try:
                session.request("STOP", reason=stop_reason)
            except SessionUnavailable as exc:
                _log(f"Не вдалося зупинити симуляцію в Unreal: {exc}")
        try:
            controller.on_stop(ctx)
        except Exception:
            recorder.add_event({"type": "bench", "kind": "on_stop_exception", "traceback": traceback.format_exc()})
        recorder.add_event({"type": "bench", "kind": "test_stopped", "reason": stop_reason})
        summary = {
            "session_id": session_id,
            "test_name": cfg["name"],
            "objective": cfg.get("objective", ""),
            "controller_file": controller_path.name,
            "controller_class": type(controller).__name__,
            "stop_reason": stop_reason,
            "sim_duration_s": (last_t - first_t) if first_t is not None and last_t is not None else 0.0,
            "wall_duration_s": time.time() - started_wall,
            "truth_samples": recorder.truth_count,
            "controller_steps": recorder.step_count,
            "control_rate_hz": rate_hz,
            "use_truth": use_truth,
            "collisions": collisions,
            "controller_exceptions": step_errors,
            "lockstep": lockstep,
            "lockstep_latency_s": float(sim_cfg["lockstep"].get("latency_s", 0.0)) if lockstep else None,
            "session_channel": has_session,
            "sensor_topics_not_recorded": recorder.skipped_sensor_topics,
        }
        recorder.finalize(summary)
        bus.close()
        commands.close()
        session.close()
        zctx.term()

    _log(f"Сесію збережено: {recorder.dir.resolve()}  ({recorder.truth_count} пакетів truth, {recorder.step_count} кроків)")

    if cfg["analysis"].get("enabled", True):
        from .analysis import analyze_session
        try:
            analyze_session(recorder.dir, cfg["analysis"])
        except Exception:
            _log("Аналіз не вдався (сесію збережено, повторіть: uavlab analyze <тека сесії>):\n" + traceback.format_exc())
    if live is not None and (cfg.get("viz") or {}).get("keep_open", True):
        live.wait_closed()  # інакше вікно (daemon-процес) закриється разом зі стендом
    return recorder.dir

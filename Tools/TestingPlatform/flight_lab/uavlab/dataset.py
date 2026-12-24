"""
Генерація датасету детектора в Unreal: `uavlab dataset dataset.yaml`. Unreal має бути в режимі Play.

dataset.yaml:
    out_dir: ../datasets/clear       # відносно файлу; тека має бути новою або порожньою
    conditions: {}                   # умови середовища, як у конфігу тесту; після генерації повертаються
    stall_timeout_s: 600             # скільки чекати, якщо кадри не просуваються
    params:                          # властивості YoloMarkerDatasetActor; не вказані беруться з меню та карти
      objects_source_file_path: ../objects.json
      orbit_radii_meters: [150, 250]
      azimuth_step: 30
      randomize_camera_roll: true
      random_seed: 1337

Результат: images/, labels/, data.yaml, dataset.json і dataset_run.json (параметри й підсумок).
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Optional

import yaml

RUN_FILE = "dataset_run.json"
KEYS = {"out_dir", "conditions", "stall_timeout_s", "params"}


def _log(msg: str) -> None:
    print(f"[uavlab dataset] {msg}", flush=True)


def load_spec(path: str | Path) -> dict:
    path = Path(path).resolve()
    return resolve_spec(yaml.safe_load(path.read_text(encoding="utf-8")) or {}, path.parent)


def resolve_spec(spec: dict, base: Path) -> dict:
    """Перевіряє ключі й робить шляхи абсолютними."""
    if set(spec) - KEYS:
        raise SystemExit(f"[uavlab dataset] невідомі ключі: {', '.join(sorted(set(spec) - KEYS))}")
    out = {"conditions": spec.get("conditions") or {}, "params": dict(spec.get("params") or {}),
           "stall_timeout_s": float(spec.get("stall_timeout_s", 600))}
    if spec.get("out_dir"):
        out["out_dir"] = str((base / spec["out_dir"]).resolve())
    source = out["params"].get("objects_source_file_path")
    if source:
        source = (base / source).resolve()
        if not source.is_file():
            raise SystemExit(f"[uavlab dataset] немає файлу об'єктів {source}")
        out["params"]["objects_source_file_path"] = str(source)
    return out


def _connect():
    import zmq

    from .config import DEFAULTS
    from .transport import SessionClient

    ep = DEFAULTS["endpoints"]
    return SessionClient(zmq.Context.instance(), ep["control"], ep["events"], timeout_ms=30000)


def _ask(session, command: str, **fields) -> dict:
    resp = session.request(command, **fields)
    if not resp.get("ok"):
        raise SystemExit(f"[uavlab dataset] {command}: {resp.get('error')}")
    return resp


def generate(spec: dict, session: Any = None, poll_s: float = 2.0) -> dict:
    """Запускає генерацію, чекає на завершення, повертає підсумок (його ж пише в dataset_run.json)."""
    if not spec.get("out_dir"):
        raise SystemExit("[uavlab dataset] потрібен out_dir")
    out = Path(spec["out_dir"])
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"[uavlab dataset] тека не порожня: {out}. Вкажіть нову, щоб не змішати різні датасети.")

    own = session is None
    session = session or _connect()
    running = conditions_set = False
    try:
        if spec["conditions"]:
            _ask(session, "SET_CONDITIONS", conditions=spec["conditions"])
            conditions_set = True
        started = time.time()
        running = True  # від цього моменту будь-яка помилка має зупинити генерацію
        status = _ask(session, "START_DATASET", output_dir=str(out), params=spec["params"])
        _log(f"старт: кадрів за планом {status['shots_total']}, вихід {out}")
        cursor, moved_at, logged_at = -1, time.time(), 0.0
        while True:
            status = _ask(session, "DATASET_STATUS")
            if status["state"] != "running":
                running = False
                break
            now = time.time()
            if status["shot"] != cursor:
                cursor, moved_at = status["shot"], now
            elif now - moved_at > spec["stall_timeout_s"]:
                raise SystemExit(f"[uavlab dataset] немає поступу {spec['stall_timeout_s']:.0f} с на кадрі {cursor}")
            if now - logged_at > 30:
                logged_at = now
                left = (now - started) / cursor * (status["shots_total"] - cursor) / 60 if cursor > 0 else None
                _log(f"{cursor}/{status['shots_total']}, збережено {status['saved']}"
                     + (f", лишилось ≈{left:.0f} хв" if left is not None else ""))
            time.sleep(poll_s)
    finally:
        if running:
            session.try_request("CANCEL_DATASET")
        if conditions_set:
            session.try_request("RESET_CONDITIONS")
        if own:
            session.close()

    result = {"spec": spec, "state": status["state"], "saved": status["saved"], "shots_total": status["shots_total"],
              "duration_s": round(time.time() - started, 1), "data_yaml": str(out / "data.yaml")}
    if status["state"] != "done":
        raise SystemExit(f"[uavlab dataset] генерацію зупинено: {status['state']}, збережено {status['saved']}")
    if not status["saved"] or not (out / "data.yaml").is_file():
        raise SystemExit("[uavlab dataset] не збережено жодного придатного кадру — подробиці в журналі Unreal")
    (out / RUN_FILE).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    _log(f"готово: {status['saved']} кадрів за {result['duration_s'] / 60:.1f} хв")
    return result


def finished(out_dir: Path) -> Optional[dict]:
    """Підсумок завершеної генерації або None."""
    f = Path(out_dir) / RUN_FILE
    return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None

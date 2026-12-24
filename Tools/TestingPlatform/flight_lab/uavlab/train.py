"""
Навчання детектора YOLO: `uavlab train train.yaml`. Unreal для цього не потрібен.

train.yaml:
    out_dir: ../detectors/yolov8n    # відносно файлу; сюди потраплять ваги й журнали
    data: ../datasets/clear          # тека датасету або data.yaml
    model: yolov8n.pt                # початкові ваги: файл поруч із конфігом або назва моделі ultralytics
    args: {epochs: 100, imgsz: 640, batch: 8, patience: 20, seed: 0}   # параметри model.train()

Результат: weights/best.pt і train_run.json (параметри, метрики на валідаційній частині). Перерване навчання
продовжується з останньої епохи. Навчання йде в окремому процесі, щоб після нього звільнити відеопам'ять.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

import yaml

RUN_FILE = "train_run.json"
SPEC_FILE = "train_spec.json"
KEYS = {"out_dir", "data", "model", "args"}
DEFAULT_ARGS = {"epochs": 100, "imgsz": 640, "batch": 8, "patience": 20, "workers": 2, "seed": 0}


def _log(msg: str) -> None:
    print(f"[uavlab train] {msg}", flush=True)


def load_spec(path: str | Path) -> dict:
    path = Path(path).resolve()
    return resolve_spec(yaml.safe_load(path.read_text(encoding="utf-8")) or {}, path.parent)


def resolve_spec(spec: dict, base: Path) -> dict:
    if set(spec) - KEYS:
        raise SystemExit(f"[uavlab train] невідомі ключі: {', '.join(sorted(set(spec) - KEYS))}")
    out = {"model": str(spec.get("model") or "yolov8n.pt"), "args": {**DEFAULT_ARGS, **(spec.get("args") or {})}}
    if {"data", "project", "name", "exist_ok", "resume"} & set(out["args"]):
        raise SystemExit("[uavlab train] data, project, name, exist_ok, resume у args не задаються")
    local = (base / out["model"]).resolve()
    if local.is_file():
        out["model"] = str(local)
    if spec.get("out_dir"):
        out["out_dir"] = str((base / spec["out_dir"]).resolve())
    if spec.get("data"):
        data = (base / spec["data"]).resolve()
        out["data"] = str(data / "data.yaml" if data.is_dir() else data)
    return out


def finished(out_dir: Path) -> Optional[dict]:
    f = Path(out_dir) / RUN_FILE
    return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None


def train(spec: dict) -> dict:
    """Навчає в окремому процесі й повертає підсумок."""
    if not spec.get("out_dir") or not spec.get("data"):
        raise SystemExit("[uavlab train] потрібні out_dir і data")
    if not Path(spec["data"]).is_file():
        raise SystemExit(f"[uavlab train] немає датасету {spec['data']}")
    out = Path(spec["out_dir"])
    out.mkdir(parents=True, exist_ok=True)
    spec_path = out / SPEC_FILE
    if spec_path.is_file():
        if json.loads(spec_path.read_text(encoding="utf-8")) != spec:
            raise SystemExit(f"[uavlab train] у {out} вже є навчання з іншими параметрами. Вкажіть нову теку.")
    elif any(out.iterdir()):
        raise SystemExit(f"[uavlab train] тека не порожня: {out}. Вкажіть нову.")
    done = finished(out)
    if done:
        _log(f"вже навчено: {done['weights']}")
        return done
    spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    code = subprocess.run([sys.executable, "-m", "uavlab.train", str(spec_path)]).returncode
    done = finished(out)
    if code or not done:
        raise SystemExit(f"[uavlab train] навчання не завершено (код {code})")
    return done


def _worker(spec: dict) -> None:
    from ultralytics import YOLO

    out = Path(spec["out_dir"])
    last = out / "weights" / "last.pt"
    started = time.time()
    if last.is_file():
        _log("продовжую перерване навчання")
        model = YOLO(str(last))
        model.train(resume=True)
    else:
        model = YOLO(spec["model"])
        model.train(data=spec["data"], project=str(out.parent), name=out.name, exist_ok=True, **spec["args"])
    best = out / "weights" / "best.pt"
    if not best.is_file():
        raise SystemExit(f"[uavlab train] немає файлу ваг {best}")
    metrics = {k: float(v) for k, v in (model.trainer.metrics or {}).items()}
    result = {"spec": spec, "weights": str(best), "metrics": metrics, "duration_s": round(time.time() - started, 1)}
    (out / RUN_FILE).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    _log(f"готово: {best}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    _worker(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))

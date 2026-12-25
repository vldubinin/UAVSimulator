"""
Оцінка всіх ваг детектора на одному незалежному наборі: `uavlab evaluate evaluate.yaml`. Unreal не потрібен.

evaluate.yaml:
    data: ../datasets/validation     # набір, якого не бачило жодне навчання (усі його кадри, train і val)
    out_dir: ../detectors/evaluation
    weights: {d1: ../detectors/d1/weights/best.pt, old: ../../custom_objects_dataset/visual_autopilote/full-set-best.pt}
    args: {imgsz: 640, batch: 16}    # необов'язково: параметри model.val()

Клас рамки не враховується (single_cls): навігація зіставляє рамки за положенням, а нумерація класів у наборах різна.
Результат: evaluation.json і evaluation.md. Готові оцінки не повторюються, доки файл ваг і набір ті самі.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml

from . import pause

KEYS = {"data", "out_dir", "weights", "args"}
METRICS = {"precision": "metrics/precision(B)", "recall": "metrics/recall(B)", "map50": "metrics/mAP50(B)",
           "map50_95": "metrics/mAP50-95(B)"}


def _log(msg: str) -> None:
    print(f"[uavlab evaluate] {msg}", flush=True)


def load_spec(path: str | Path) -> dict:
    path = Path(path).resolve()
    spec = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if set(spec) - KEYS or not {"data", "out_dir", "weights"} <= set(spec):
        raise SystemExit("[uavlab evaluate] потрібні data, out_dir, weights [, args]")
    data = (path.parent / spec["data"]).resolve()
    weights = {str(k): str((path.parent / v).resolve()) for k, v in spec["weights"].items()}
    missing = [p for p in [str(data / "data.yaml"), *weights.values()] if not Path(p).is_file()]
    if missing:
        raise SystemExit(f"[uavlab evaluate] немає файлів: {', '.join(missing)}")
    return {"data": str(data), "out_dir": str((path.parent / spec["out_dir"]).resolve()), "weights": weights,
            "args": {"imgsz": 640, "batch": 16, "workers": 2, **(spec.get("args") or {})}}


def _images(data: Path) -> list[Path]:
    images = sorted(p for p in (data / "images").rglob("*") if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
    if not images:
        raise SystemExit(f"[uavlab evaluate] у {data} немає кадрів")
    return images


def _hash(paths: list[Path]) -> str:
    h = hashlib.sha256()
    for p in paths:
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def _validate(weights: str, data_yaml: Path, args: dict, out: Path, name: str) -> dict:
    from ultralytics import YOLO

    r = YOLO(weights).val(data=str(data_yaml), split="val", single_cls=True, plots=False, project=str(out), name=name,
                          exist_ok=True, verbose=False, **args)
    return {k: round(float(r.results_dict[v]), 5) for k, v in METRICS.items()}


def evaluate(spec: dict, validate=_validate) -> dict:
    data, out = Path(spec["data"]), Path(spec["out_dir"])
    out.mkdir(parents=True, exist_ok=True)
    images = _images(data)
    listing, data_yaml = out / "images.txt", out / "data_eval.yaml"
    listing.write_text("\n".join(str(p) for p in images), encoding="utf-8")
    names = yaml.safe_load((data / "data.yaml").read_text(encoding="utf-8"))["names"]
    data_yaml.write_text(yaml.safe_dump({"train": str(listing), "val": str(listing), "names": names}, allow_unicode=True),
                         encoding="utf-8")
    labels = sorted((data / "labels").rglob("*.txt"))
    key = {"data": spec["data"], "data_sha256": _hash(images + labels), "images": len(images), "args": spec["args"]}
    file = out / "evaluation.json"
    result = json.loads(file.read_text(encoding="utf-8")) if file.is_file() else {**key, "weights": {}}
    if {k: result.get(k) for k in key} != key:
        raise SystemExit(f"[uavlab evaluate] у {out} вже є оцінка на іншому наборі або з іншими параметрами. Вкажіть нову теку.")
    for name, path in spec["weights"].items():
        sha = _hash([Path(path)])
        if result["weights"].get(name, {}).get("sha256") == sha:
            _log(f"{name}: уже оцінено")
            continue
        pause.check(f"оцінка {name}")
        result["weights"][name] = {"path": path, "sha256": sha, **validate(path, data_yaml, spec["args"], out, name)}
        file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        _log(name + ": " + ", ".join(f"{k} {result['weights'][name][k]:.3f}" for k in METRICS))
    lines = [f"Набір: `{data}`, кадрів {len(images)}, клас рамки не враховано.", "",
             "| Ваги | " + " | ".join(METRICS) + " |", "|---|" + "---|" * len(METRICS)]
    lines += [f"| {n} | " + " | ".join(f"{result['weights'][n][k]:.3f}" for k in METRICS) + " |" for n in spec["weights"]]
    (out / "evaluation.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return result

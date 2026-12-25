"""
Пакетний запуск серії тестів і зведена таблиця.

    uavlab series series.yaml            # запустити або продовжити перервану серію
    uavlab series series.yaml --report   # лише перерахувати таблицю

series.yaml:
    name: e3_visual
    out_dir: series                  # відносно series.yaml
    seeds: [1, 2, 3, 4, 5]           # повтори: зерно турбулентності й похибок сенсорів (якщо вони задані)
    max_attempts: 2                  # спроб на прогін, якщо він недійсний (Unreal не відповів, фізика відстала)
    pause_s: 3
    shuffle_seed: 7                  # необов'язково: випадковий, але відтворюваний порядок умов у межах кожного зерна
    start_jitter: {position_m: 40, altitude_m: 10, heading_deg: 10}  # необов'язково: зсув старту, свій для кожного
                                     # зерна й однаковий для всіх умов; без нього повтори без збурень збігаються
    cells:                           # умови, що порівнюються
      - {id: a1_clear, controller: ../examples/visual_landmarks.py, config: ../test_configs/visual_landmarks.yaml}
      - {id: a1_light, controller: ..., config: ..., set: {conditions: {turbulence: {level: light}}}}
    metrics:                         # стовпці таблиці: {назва: шлях у metrics.json}
      points: controller_logs.waypoints_reached.max
      error_m: position_estimate.filtered.total_m.rms

Успіх прогону — виконані всі критерії acceptance з конфігу (без критеріїв стовпець порожній). Недійсні
прогони лишаються в runs.csv, але до зведення не входять. Порядок — усі умови з першим зерном, потім із
другим тощо, щоб повільні зміни стану комп'ютера не накладались на відмінність між умовами.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import random
import re
import statistics
import time
from pathlib import Path
from typing import Callable, Optional

import yaml

from . import pause
from .config import _deep_merge, load_config

INVALID_STOPS = {"telemetry_lost", "user_interrupt", "unknown", "start_mismatch", "tiles_unavailable", "unreal:bench:lockstep_timeout"}


def _log(msg: str) -> None:
    print(f"[uavlab series] {msg}", flush=True)


def with_seed(cfg: dict, seed: int, start_jitter: Optional[dict] = None) -> dict:
    """Зерно прогону — у кожне джерело випадковості, що задане в умовах, і в зсув точки старту."""
    out = _deep_merge(cfg, {})
    for key in ("turbulence", "sensor_errors"):
        if isinstance((out.get("conditions") or {}).get(key), dict):
            out["conditions"][key]["seed"] = int(seed)
    if start_jitter:
        rng, start = random.Random(f"start:{seed}"), out["conditions"]["start"]
        distance, bearing = start_jitter.get("position_m", 0.0) * math.sqrt(rng.random()), rng.uniform(0.0, 2.0 * math.pi)
        start["latitude"] += distance * math.cos(bearing) / 111320.0
        start["longitude"] += distance * math.sin(bearing) / (111320.0 * math.cos(math.radians(start["latitude"])))
        start["altitude"] += rng.uniform(-1.0, 1.0) * start_jitter.get("altitude_m", 0.0)
        start["heading_deg"] = (start["heading_deg"] + rng.uniform(-1.0, 1.0) * start_jitter.get("heading_deg", 0.0)) % 360.0
    return out


def substitute(value, variables: dict[str, str]):
    """${назва} у рядках → значення. Невідома назва — помилка, щоб політ не пішов із чужими вагами."""
    if isinstance(value, dict):
        return {k: substitute(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute(v, variables) for v in value]
    if isinstance(value, str):
        def lookup(m):
            if m[1] not in variables:
                raise SystemExit(f"[uavlab series] невідома змінна ${{{m[1]}}}; є: {', '.join(variables) or 'жодної'}")
            return variables[m[1]]
        return re.sub(r"\$\{([^}]+)\}", lookup, value)
    return value


class Series:
    def __init__(self, path: str | Path, variables: Optional[dict[str, str]] = None,
                 out_root: Optional[Path] = None) -> None:
        self.path = Path(path).resolve()
        spec = substitute(yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}, variables or {})
        known = {"name", "out_dir", "seeds", "max_attempts", "pause_s", "cells", "metrics", "shuffle_seed", "start_jitter"}
        if set(spec) - known:
            raise SystemExit(f"[uavlab series] невідомі ключі: {', '.join(sorted(set(spec) - known))}")
        self.seeds = [int(s) for s in spec.get("seeds") or [1]]
        self.max_attempts = int(spec.get("max_attempts", 2))
        self.shuffle_seed = spec.get("shuffle_seed")
        self.start_jitter = spec.get("start_jitter")
        if set(self.start_jitter or {}) - {"position_m", "altitude_m", "heading_deg"}:
            raise SystemExit("[uavlab series] start_jitter: лише position_m, altitude_m, heading_deg")
        self.pause_s = float(spec.get("pause_s", 3.0))
        self.metrics: dict[str, str] = dict(spec.get("metrics") or {})
        self.dir = ((out_root or self.path.parent / spec.get("out_dir", "series")) / spec.get("name", self.path.stem)).resolve()
        self.cells = []
        for c in spec.get("cells") or []:
            if set(c) - {"id", "controller", "config", "set"} or not {"id", "controller", "config"} <= set(c):
                raise SystemExit(f"[uavlab series] cells: потрібні id, controller, config [, set]: {c}")
            controller = (self.path.parent / c["controller"]).resolve()
            config = (self.path.parent / c["config"]).resolve()
            for f in (controller, config):
                if not f.is_file():
                    raise SystemExit(f"[uavlab series] {c['id']}: немає файлу {f}")
            cfg = load_config(config, c.get("set"))
            cfg["start"] = "auto"
            cfg["analysis"]["enabled"] = False
            if self.start_jitter and not {"latitude", "longitude", "altitude", "heading_deg"} <= set((cfg.get("conditions") or {}).get("start") or {}):
                raise SystemExit(f"[uavlab series] {c['id']}: start_jitter потребує повного conditions.start")
            self.cells.append({"id": str(c["id"]), "controller": controller, "cfg": cfg})
        ids = [c["id"] for c in self.cells]
        if not ids or len(set(ids)) != len(ids) or len(set(self.seeds)) != len(self.seeds):
            raise SystemExit("[uavlab series] потрібна щонайменше одна умова; id умов і зерна не повинні повторюватись")
        self.runs_path = self.dir / "runs.csv"

    # ── журнал прогонів ──────────────────────────────────────────────────
    def rows(self) -> list[dict]:
        if not self.runs_path.exists():
            return []
        with self.runs_path.open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))

    def _append(self, row: dict) -> None:
        rows = self.rows() + [{k: "" if v is None else str(v) for k, v in row.items()}]
        fields = list(dict.fromkeys(k for r in rows for k in r))
        tmp = self.runs_path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fields, restval="")
            w.writeheader()
            w.writerows(rows)
        os.replace(tmp, self.runs_path)

    def _fingerprint(self, cell: dict) -> str:
        """Відбиток умов: код алгоритму + конфіг. Зміна посеред серії змішала б різні експерименти."""
        cfg = {k: v for k, v in cell["cfg"].items() if not k.startswith("_") and k not in ("analysis", "viz", "record", "improve")}
        h = hashlib.sha256(json.dumps(cfg, sort_keys=True, ensure_ascii=False, default=str).encode())
        if self.start_jitter:
            h.update(json.dumps(self.start_jitter, sort_keys=True).encode())
        extra = [Path(cell["controller"].parent / e) for e in cell["cfg"]["record"].get("extra_sources") or []]
        for f in [cell["controller"], *sorted(p for p in extra if p.is_file())]:
            h.update(f.read_bytes())
        return h.hexdigest()[:12]

    # ── виконання ────────────────────────────────────────────────────────
    def run(self, runner: Optional[Callable] = None) -> Path:
        from .improve import _run_version

        runner = runner or _run_version
        self.dir.mkdir(parents=True, exist_ok=True)
        prints = {c["id"]: self._fingerprint(c) for c in self.cells}
        for r in self.rows():
            if r["cell"] in prints and r["fingerprint"] != prints[r["cell"]]:
                raise SystemExit(f"[uavlab series] '{r['cell']}': алгоритм або конфіг змінився після початку серії. "
                                 f"Задайте нову назву серії (name) — старі прогони лишаться в {self.dir}.")
        plan = self.plan()
        for n, (seed, cell) in enumerate(plan, 1):
            mine = [r for r in self.rows() if r["cell"] == cell["id"] and int(r["seed"]) == seed]
            if any(r["valid"] == "True" for r in mine):
                continue
            for attempt in range(len(mine) + 1, self.max_attempts + 1):
                what = f"[{n}/{len(plan)}] {cell['id']}, зерно {seed}, спроба {attempt}"
                pause.check(what)
                pause.check_unreal(what)
                _log(what)
                row = self._run_one(runner, cell, seed, attempt, prints[cell["id"]])
                if not row["valid"]:
                    pause.check_unreal(what)  # Unreal закрито посеред польоту: спроба не рахується
                self._append(row)
                self.report()
                time.sleep(self.pause_s)
                if row["valid"]:
                    break
                _log(f"  прогін недійсний: {row['invalid_reason']}")
        return self.report()

    def plan(self) -> list[tuple[int, dict]]:
        out = []
        for seed in self.seeds:
            cells = list(self.cells)
            if self.shuffle_seed is not None:
                random.Random(f"{self.shuffle_seed}:{seed}").shuffle(cells)
            out += [(seed, c) for c in cells]
        return out

    def missing(self) -> int:
        """Скільки запланованих прогонів досі не мають дійсного результату."""
        good = {(r["cell"], int(r["seed"])) for r in self.rows() if r["valid"] == "True"}
        return sum((c["id"], s) not in good for c in self.cells for s in self.seeds)

    def _run_one(self, runner, cell: dict, seed: int, attempt: int, fingerprint: str) -> dict:
        from .analysis import analyze_session
        from .improve.acceptance import evaluate, get_metric

        work = self.dir / "runs" / f"{cell['id']}_s{seed}_a{attempt}"
        work.mkdir(parents=True, exist_ok=True)
        cfg = with_seed(cell["cfg"], seed, self.start_jitter)
        cfg["record"]["sessions_dir"] = str(work)
        cpath = work / "config.yaml"
        cpath.write_text(yaml.safe_dump({k: v for k, v in cfg.items() if not k.startswith("_")},
                                        allow_unicode=True, sort_keys=False), encoding="utf-8")
        row = {"cell": cell["id"], "seed": seed, "attempt": attempt, "valid": False, "invalid_reason": None,
               "success": None, "stop_reason": None, "fingerprint": fingerprint, "session": None}
        session = runner(cell["controller"], cpath, work, str(cell["controller"].parent), work / "run.log")
        if session is None or not (session / "summary.json").exists():
            row["invalid_reason"] = "no_session"
            return row
        analyze_session(session, cfg["analysis"], use_llm=False)
        metrics = json.loads((session / "metrics.json").read_text(encoding="utf-8"))
        summary = json.loads((session / "summary.json").read_text(encoding="utf-8"))
        row.update(session=str(session.relative_to(self.dir)), stop_reason=summary.get("stop_reason"))
        sync = metrics.get("time_sync") or {}
        row["physics_time_ratio"] = sync.get("physics_time_ratio_median")
        if summary.get("stop_reason") in INVALID_STOPS or str(summary.get("stop_reason")).startswith("unreal:user"):
            row["invalid_reason"] = summary.get("stop_reason")
        elif not sync or sync.get("valid") is False:
            row["invalid_reason"] = "physics_time_lag" if sync else "no_truth"
        else:
            row["valid"] = True
        if cfg.get("acceptance"):
            row["success"] = evaluate(cfg["acceptance"], metrics, summary)["all_passed"]
        row.update({name: get_metric(metrics, path) for name, path in self.metrics.items()})
        return row

    # ── зведення ─────────────────────────────────────────────────────────
    def report(self) -> Path:
        rows, out, lines = self.rows(), [], []
        for cell in self.cells:
            mine = [r for r in rows if r["cell"] == cell["id"] and int(r["seed"]) in self.seeds]
            good = [r for r in mine if r["valid"] == "True"]
            rated = [r for r in good if r["success"] in ("True", "False")]
            rec = {"cell": cell["id"], "planned": len(self.seeds), "valid": len(good), "invalid": len(mine) - len(good),
                   "success": sum(r["success"] == "True" for r in rated) if rated else None}
            for name in self.metrics:
                x = [float(r[name]) for r in good if r.get(name) not in (None, "") and math.isfinite(float(r[name]))]
                rec[f"{name}_n"] = len(x)
                rec[f"{name}_mean"] = statistics.fmean(x) if x else None
                rec[f"{name}_sd"] = statistics.stdev(x) if len(x) > 1 else None
            out.append(rec)
        with (self.dir / "summary.csv").open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, list(out[0]))
            w.writeheader()
            w.writerows(out)

        def cell_text(rec, name):
            mean, sd, n = rec[f"{name}_mean"], rec[f"{name}_sd"], rec[f"{name}_n"]
            if mean is None:
                return "—"
            return f"{mean:.3g}" + (f" ± {sd:.2g}" if sd is not None else "") + (f" (n={n})" if n != rec["valid"] else "")

        lines = [f"# Серія {self.dir.name}", "", "Середнє ± вибіркове стандартне відхилення за дійсними прогонами.", "",
                 "| Умова | Дійсних / план | Успішних | " + " | ".join(self.metrics) + " |",
                 "|---" * (3 + len(self.metrics)) + "|"]
        for rec in out:
            ok = "—" if rec["success"] is None else f"{rec['success']}/{rec['valid']}"
            lines.append(f"| {rec['cell']} | {rec['valid']}/{rec['planned']} | {ok} | "
                         + " | ".join(cell_text(rec, m) for m in self.metrics) + " |")
        bad = [r for r in rows if r["valid"] != "True"]
        if bad:
            lines += ["", "Недійсні прогони (не враховано):", ""]
            lines += [f"- {r['cell']}, зерно {r['seed']}, спроба {r['attempt']}: {r['invalid_reason']}" for r in bad]
        path = self.dir / "summary.md"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

"""
Увесь експеримент однією командою: датасет → навчання детекторів → серії польотів.

    uavlab pipeline pipeline.yaml    # запустити або продовжити: завершені кроки пропускаються

pipeline.yaml (будь-який розділ можна пропустити; шляхи відносно файлу):
    name: visual_v1
    out_dir: pipelines
    dataset: {conditions: {...}, params: {...}}      # як dataset.yaml, без out_dir
    train:                                           # один або кілька детекторів; як train.yaml, без out_dir
      - {id: yolov8n, model: yolov8n.pt, args: {epochs: 100}}      # data за замовчуванням — цей датасет
    series: [series_visual.yaml]                     # у них ${train.yolov8n} — шлях до навчених ваг

Unreal має бути в режимі Play для датасету й серій. Результати: <out_dir>/<name>/{dataset,train,series}.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from . import dataset, pause, train
from .series import Series


def _log(msg: str) -> None:
    print(f"[uavlab pipeline] {msg}", flush=True)


class Pipeline:
    def __init__(self, path: str | Path) -> None:
        path = Path(path).resolve()
        spec = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if set(spec) - {"name", "out_dir", "dataset", "train", "series"}:
            raise SystemExit("[uavlab pipeline] дозволені ключі: name, out_dir, dataset, train, series")
        base = path.parent
        self.dir = (base / spec.get("out_dir", "pipelines") / spec.get("name", path.stem)).resolve()
        self.dataset = None
        if spec.get("dataset") is not None:
            if "out_dir" in spec["dataset"]:
                raise SystemExit("[uavlab pipeline] dataset: out_dir не задається, його визначає конвеєр")
            self.dataset = dataset.resolve_spec(spec["dataset"], base)

        self.trainings: dict[str, dict] = {}
        for t in spec.get("train") or []:
            t = dict(t)
            tid = str(t.pop("id", ""))
            if not tid or tid in self.trainings or set(tid) & set('/\\:.{}'):
                raise SystemExit(f"[uavlab pipeline] train: потрібен унікальний id без крапок і скісних рисок: '{tid}'")
            if "out_dir" in t or not (t.get("data") or self.dataset):
                raise SystemExit(f"[uavlab pipeline] train {tid}: out_dir не задається; без dataset потрібне поле data")
            self.trainings[tid] = train.resolve_spec(t, base)
            self.trainings[tid]["out_dir"] = str(self.dir / "train" / tid)

        self.series_paths = [(base / s).resolve() for s in spec.get("series") or []]
        self.variables = {f"train.{t}": str(Path(s["out_dir"]) / "weights" / "best.pt") for t, s in self.trainings.items()}
        self.series = [Series(p, self.variables, self.dir / "series") for p in self.series_paths]  # помилки — до старту
        if len({s.dir for s in self.series}) != len(self.series):
            raise SystemExit("[uavlab pipeline] series: назви (name) не повинні повторюватись")

    def _dataset_dir(self) -> tuple[Path, bool]:
        """Тека датасету й чи він готовий. Перервану генерацію не продовжуємо й не стираємо — поруч нова тека."""
        n = 1
        while True:
            out = self.dir / ("dataset" if n == 1 else f"dataset_{n}")
            done = dataset.finished(out)
            if done:
                old = {k: v for k, v in done["spec"].items() if k != "out_dir"}
                if old != self.dataset:
                    raise SystemExit("[uavlab pipeline] параметри датасету змінились. Задайте нову назву конвеєра (name).")
                return out, True
            if not out.exists() or not any(out.iterdir()):
                return out, False
            n += 1

    def run(self) -> list[Path]:
        data = None
        if self.dataset is not None:
            out, ready = self._dataset_dir()
            if ready:
                _log(f"датасет уже готовий: {out}")
            else:
                pause.check("генерація датасету")
                _log("крок: генерація датасету")
                dataset.generate({**self.dataset, "out_dir": str(out)})
            data = str(out / "data.yaml")
        for tid, spec in self.trainings.items():
            if train.finished(Path(spec["out_dir"])) is None:
                pause.check(f"навчання {tid}")
            _log(f"крок: навчання {tid}")
            train.train({**spec, "data": spec.get("data") or data})
        reports = []
        for s in self.series:
            if s.missing():
                pause.check(f"серія {s.dir.name}")
            _log(f"крок: серія {s.dir.name}")
            reports.append(s.run())
        gaps = {s.dir.name: s.missing() for s in self.series if s.missing()}
        if gaps:
            raise SystemExit("[uavlab pipeline] бракує дійсних польотів: "
                             + ", ".join(f"{k} — {v}" for k, v in gaps.items()) + ". Причини — у summary.md серії.")
        _log("усі кроки завершено")
        return reports

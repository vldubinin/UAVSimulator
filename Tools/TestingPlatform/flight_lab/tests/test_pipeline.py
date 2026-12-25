"""Конвеєр датасет → навчання → серії, без Unreal і без справжнього навчання."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from uavlab import dataset, pause, train  # noqa: E402
from uavlab.pipeline import Pipeline  # noqa: E402
from uavlab.series import Series, substitute  # noqa: E402


class FakeSession:
    def __init__(self, states, saved=5, fail_start=False):
        self.states, self.saved, self.fail_start, self.calls = list(states), saved, fail_start, []

    def request(self, command, **f):
        self.calls.append(command)
        if command == "SET_CONDITIONS":
            self.conditions = f["conditions"]
        if command == "START_DATASET":
            if self.fail_start:
                return {"ok": False, "error": "bad"}
            self.out = Path(f["output_dir"])
            self.out.mkdir(parents=True)
            (self.out / "data.yaml").write_text("nc: 1\nnames: {0: building}")
            for split in ("train", "val"):
                (self.out / "images" / split).mkdir(parents=True)
                (self.out / "images" / split / "f.jpg").write_text("x")
            self.starts = getattr(self, "starts", []) + [(f["params"], self.conditions)]
        state = self.states.pop(0) if command == "DATASET_STATUS" else "running"
        return {"ok": True, "state": state, "shot": 1, "shots_total": 5, "saved": self.saved}

    try_request = request


def spec(tmp_path, **kw):
    return dataset.resolve_spec({"out_dir": "d", "conditions": {"rain_intensity": 0}, **kw}, tmp_path)


class PipelineTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name).resolve()
        self.patch(pause, "PAUSE_FILE", self.tmp / "pause")  # справжня позначка паузи не впливає на тести

    def patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)

    def test_dataset_done_restores_conditions(self):
        tmp_path = self.tmp
        s = FakeSession(["running", "done"])
        r = dataset.generate(spec(tmp_path), s, poll_s=0)
        assert r["saved"] == 5 and dataset.finished(tmp_path / "d") == r
        assert s.calls[-1] == "RESET_CONDITIONS" and "CANCEL_DATASET" not in s.calls
        with self.assertRaisesRegex(SystemExit, "не порожня"):
            dataset.generate(spec(tmp_path), s, poll_s=0)

    def test_dataset_parts_pause_resume_and_merge(self):
        s = spec(self.tmp, parts=4, condition_sets=[{"fog": 0}, {"fog": 1}])
        first = FakeSession(["done", "running", "cancelled"])
        with self.assertRaises(SystemExit):                       # друга частина обірвалась
            dataset.generate(s, first, poll_s=0)
        pause.set_pause()
        with self.assertRaises(pause.Paused):
            dataset.generate(s, FakeSession([]), poll_s=0)
        pause.clear()
        second = FakeSession(["done"] * 3)
        r = dataset.generate(s, second, poll_s=0)
        done = [(p["part_index"], c["fog"]) for p, c in first.starts[:1] + second.starts]
        assert done == [(0, 0), (1, 1), (2, 0), (3, 1)] and r["saved"] == 20
        assert second.conditions == {"rain_intensity": 0, "fog": 1}
        data = yaml.safe_load((self.tmp / "d" / "data.yaml").read_text(encoding="utf-8"))
        assert len(data["train"]) == len(data["val"]) == 4 and data["names"] == {0: "building"}
        assert len(list((self.tmp / "d" / "parts").glob("01_incomplete_*"))) == 1
        with self.assertRaisesRegex(SystemExit, "іншими параметрами"):
            dataset.generate({**s, "conditions": {}}, second, poll_s=0)
        with self.assertRaisesRegex(SystemExit, "ділитися"):
            spec(self.tmp, parts=3, condition_sets=[{}, {}])

    def test_dataset_failure_cancels(self):
        tmp_path = self.tmp
        for n, (session, stall) in enumerate([(FakeSession(["running"] * 99), -1), (FakeSession([], fail_start=True), 600)]):
            s = spec(tmp_path, stall_timeout_s=stall, out_dir=f"d{n}")
            with self.assertRaises(SystemExit):
                dataset.generate(s, session, poll_s=0)
            assert session.calls[-2:] == ["CANCEL_DATASET", "RESET_CONDITIONS"] and dataset.finished(s["out_dir"]) is None

    def test_dataset_unusable_is_error(self):
        tmp_path = self.tmp
        for n, (states, saved) in enumerate([(["cancelled"], 5), (["done"], 0)]):
            with self.assertRaises(SystemExit):
                dataset.generate(spec(tmp_path, out_dir=f"d{n}"), FakeSession(states, saved), poll_s=0)
            assert dataset.finished(tmp_path / f"d{n}") is None

    def test_substitute(self):
        assert substitute({"a": ["${x}/b", 1]}, {"x": "C:\\w"}) == {"a": ["C:\\w/b", 1]}
        with self.assertRaises(SystemExit):
            substitute("${y}", {"x": "1"})

    def test_pipeline_order_weights_and_resume(self):
        tmp_path = self.tmp
        (tmp_path / "algo.py").write_text("")
        (tmp_path / "t.yaml").write_text("{}")
        (tmp_path / "s.yaml").write_text(yaml.safe_dump({"name": "s", "cells": [{
            "id": "c", "controller": "algo.py", "config": "t.yaml", "set": {"controller_params": {"weights": "${train.n}"}}}]}))
        cfg = {"name": "p", "dataset": {"params": {"random_seed": 1}}, "train": [{"id": "n"}], "series": ["s.yaml"]}
        (tmp_path / "p.yaml").write_text(yaml.safe_dump(cfg))
        log = []

        def gen(s):
            log.append("dataset")
            out = Path(s["out_dir"])
            out.mkdir(parents=True)
            (out / "data.yaml").write_text("nc: 1")
            (out / dataset.RUN_FILE).write_text(json.dumps({"spec": s}))

        self.patch(dataset, "generate", gen)
        self.patch(train, "train", lambda s: log.append(("train", s["data"])))
        self.patch(Series, "run", lambda self: log.append(("series", self.cells[0]["cfg"]["controller_params"]["weights"])))
        self.patch(Series, "missing", lambda self: 0)
        root = tmp_path / "pipelines" / "p"
        root.joinpath("dataset").mkdir(parents=True)
        root.joinpath("dataset", "part.jpg").write_text("")  # слід перерваної генерації
        Pipeline(tmp_path / "p.yaml").run()
        assert log == ["dataset", ("train", str(root / "dataset_2" / "data.yaml")),
                       ("series", str(root / "train" / "n" / "weights" / "best.pt"))]
        log.clear()
        Pipeline(tmp_path / "p.yaml").run()
        assert "dataset" not in log
        cfg["dataset"]["params"]["random_seed"] = 2
        (tmp_path / "p.yaml").write_text(yaml.safe_dump(cfg))
        with self.assertRaisesRegex(SystemExit, "змінились"):
            Pipeline(tmp_path / "p.yaml").run()

    def test_session_is_directory_not_log(self):
        """run.log поруч із сесією змінюється останнім, але теку польоту має бути знайдено."""
        from uavlab import improve

        def popen(*a, **k):
            (self.tmp / "session").mkdir()
            return mock.Mock(stdout=iter(["рядок\n"]), returncode=0)

        self.patch(improve.subprocess, "Popen", popen)
        found = improve._run_version(self.tmp / "a.py", self.tmp / "c.yaml", self.tmp, "", self.tmp / "run.log")
        self.assertEqual(found, self.tmp / "session")

    def test_train_rejects_changed_spec(self):
        tmp_path = self.tmp
        (tmp_path / "data.yaml").write_text("nc: 1")
        s = train.resolve_spec({"out_dir": "o", "data": "data.yaml"}, tmp_path)
        (tmp_path / "o").mkdir()
        (tmp_path / "o" / train.SPEC_FILE).write_text(json.dumps({**s, "model": "other.pt"}))
        with self.assertRaisesRegex(SystemExit, "іншими параметрами"):
            train.train(s)


if __name__ == "__main__":
    unittest.main()

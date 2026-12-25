"""Оцінка ваг на незалежному наборі (без справжнього YOLO).   python -m unittest discover tests"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from uavlab import evaluate, pause


class EvaluateTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name).resolve()
        p = mock.patch.object(pause, "PAUSE_FILE", self.tmp / "pause")
        p.start()
        self.addCleanup(p.stop)
        for split, n in (("train", 2), ("val", 1)):
            for kind, suffix in (("images", ".jpg"), ("labels", ".txt")):
                (self.tmp / "d" / kind / split).mkdir(parents=True)
                for i in range(n):
                    (self.tmp / "d" / kind / split / f"{split}{i}{suffix}").write_text("0 .5 .5 .1 .1")
        (self.tmp / "d" / "data.yaml").write_text("names: {0: building}")
        for w in ("a", "b"):
            (self.tmp / f"{w}.pt").write_text(w)
        self.calls = []

    def spec(self, **extra):
        f = self.tmp / "e.yaml"
        f.write_text(yaml.safe_dump({"data": "d", "out_dir": "out", "weights": {"a": "a.pt", "b": "b.pt"}, **extra}))
        return evaluate.load_spec(f)

    def fake(self, weights, data_yaml, args, out, name):
        listing = Path(yaml.safe_load(data_yaml.read_text(encoding="utf-8"))["val"]).read_text(encoding="utf-8").splitlines()
        self.calls.append((name, len(listing)))
        return {"precision": 0.9, "recall": 0.8, "map50": 0.7, "map50_95": 0.6 if name == "a" else 0.5}

    def test_all_weights_on_all_images_and_resume(self):
        evaluate.evaluate(self.spec(), self.fake)
        self.assertEqual(self.calls, [("a", 3), ("b", 3)])            # і train, і val
        self.assertIn("| b | 0.900 | 0.800 | 0.700 | 0.500 |", (self.tmp / "out" / "evaluation.md").read_text(encoding="utf-8"))
        (self.tmp / "b.pt").write_text("new")
        evaluate.evaluate(self.spec(), self.fake)
        self.assertEqual(self.calls[2:], [("b", 3)])                  # лише змінені ваги
        with self.assertRaisesRegex(SystemExit, "іншому наборі"):
            evaluate.evaluate(self.spec(args={"imgsz": 320}), self.fake)
        (self.tmp / "d" / "labels" / "val" / "val0.txt").write_text("0 .1 .1 .1 .1")
        with self.assertRaisesRegex(SystemExit, "іншому наборі"):
            evaluate.evaluate(self.spec(), self.fake)

    def test_missing_weights(self):
        with self.assertRaisesRegex(SystemExit, "немає файлів"):
            self.spec(weights={"x": "x.pt"})


if __name__ == "__main__":
    unittest.main()

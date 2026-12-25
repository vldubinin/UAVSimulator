"""Відмови сервера плиток за журналом Unreal.   python -m unittest discover tests"""
import tempfile
import unittest
from pathlib import Path

from uavlab.series import INVALID_STOPS
from uavlab.tile_watch import TileWatch

BAD = "[2026.12.24-17.35.28:739][260]LogCesium: Error: [TilesetJsonLoader.cpp:1268] Received status code 400 for tile content https://x\n"


class TileWatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "u.log"
        self.addCleanup(self.tmp.cleanup)

    def add(self, text):
        with open(self.log, "ab") as f:
            f.write(text.encode())

    def test_only_new_errors_count(self):
        self.add(BAD * 50)
        watch = TileWatch(3, self.log)
        self.assertFalse(watch.failed())                 # старі помилки не рахуються
        self.add(BAD * 2 + "LogCesium: Received status code 200 for tile content\n" + BAD[:60])
        self.assertFalse(watch.failed())
        self.add(BAD[60:])                               # недописаний рядок дочитано
        self.assertTrue(watch.failed())
        self.assertEqual(watch.errors, 3)

    def test_new_log_missing_log_and_off(self):
        self.assertFalse(TileWatch(1, self.log).failed())  # журналу немає
        self.add("x\n" * 5000)
        watch = TileWatch(2, self.log)
        self.log.write_text(BAD * 2, encoding="utf-8")     # Unreal перезапущено
        self.assertTrue(watch.failed())
        self.add(BAD * 20)
        self.assertFalse(TileWatch(None, self.log).failed())

    def test_run_is_invalid(self):
        self.assertIn("tiles_unavailable", INVALID_STOPS)


if __name__ == "__main__":
    unittest.main()

"""
Стеження за відмовами сервера плиток Cesium. Коли сеанс Google застаріває, сервер відповідає 4xx, нові ділянки
землі не завантажуються, і камера бачить дірки. STATUS цього не показує, тому рахуються рядки журналу Unreal.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

DEFAULT_LOG = Path(__file__).resolve().parents[4] / "Saved" / "Logs" / "UAVSimulator.log"
FAILURE = re.compile(rb"Received status code [45]\d\d for tile content")
HINT = "сервер відмовляє в плитках Cesium, у кадрі будуть дірки. Перезапустіть Play і повторіть."


class TileWatch:
    def __init__(self, max_errors: Optional[int] = 10, log: Path = DEFAULT_LOG) -> None:
        self.max_errors, self.log, self.errors = max_errors, Path(log), 0
        self.offset = self.log.stat().st_size if self.log.is_file() else 0

    def failed(self) -> bool:
        """Чи стало відмов від створення об'єкта не менше ніж max_errors (None — не стежити)."""
        if self.max_errors is None or not self.log.is_file():
            return False
        if self.log.stat().st_size < self.offset:  # Unreal почав новий журнал
            self.offset = 0
        with open(self.log, "rb") as f:
            f.seek(self.offset)
            new = f.read()
        whole = new.rfind(b"\n") + 1  # недописаний рядок дочитаємо наступного разу
        self.offset += whole
        self.errors += len(FAILURE.findall(new[:whole]))
        return self.errors >= self.max_errors

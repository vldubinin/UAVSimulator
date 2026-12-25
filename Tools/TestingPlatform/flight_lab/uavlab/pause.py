"""
Пауза довгих робіт: `uavlab pause`, `uavlab pause --clear`, `uavlab pause --status`.

Пауза — файл-позначка в теці стенда. Поки він є, series, improve, pipeline, dataset і train не починають
нової частини роботи: поточний політ, епоха чи частина датасету завершується, далі команда закінчується з
кодом EXIT_CODE. Продовження — `uavlab pause --clear` і та сама команда.
"""

from __future__ import annotations

import time
from pathlib import Path

PAUSE_FILE = Path(__file__).resolve().parents[1] / ".uavlab_pause"
EXIT_CODE = 75


class Paused(SystemExit):
    """Роботу призупинено між частинами; це не помилка. Код процесу — EXIT_CODE."""

    def __init__(self, reason: str) -> None:
        super().__init__(EXIT_CODE)
        self.reason = reason

    def __str__(self) -> str:
        return self.reason


def requested() -> bool:
    return PAUSE_FILE.exists()


def set_pause() -> None:
    if not requested():
        PAUSE_FILE.write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")


def clear() -> None:
    PAUSE_FILE.unlink(missing_ok=True)


def status() -> str:
    return f"пауза з {PAUSE_FILE.read_text(encoding='utf-8').strip()}" if requested() else "паузи немає"


def check(next_step: str) -> None:
    """Викликати перед кожною новою частиною роботи."""
    if requested():
        raise Paused(f"не розпочато: {next_step}")


def unreal_alive() -> bool:
    import zmq

    from .config import DEFAULTS
    from .transport import SessionClient

    ep = DEFAULTS["endpoints"]
    session = SessionClient(zmq.Context.instance(), ep["control"], ep["events"], timeout_ms=5000)
    try:
        return bool((session.try_request("PING") or {}).get("ok"))
    finally:
        session.close()


def check_unreal(next_step: str) -> None:
    """Закритий Unreal — привід призупинитися, а не невдала спроба польоту."""
    if not unreal_alive() and not unreal_alive():
        raise Paused(f"Unreal не відповідає на PING; не розпочато: {next_step}")

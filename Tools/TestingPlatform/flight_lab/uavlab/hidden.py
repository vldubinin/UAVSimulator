"""
Приховані зміни умов прогону (розділ `hidden` конфігу) — для перевірки аналізатора на внесених дефектах.

Стенд застосовує їх сам і не записує в теку сесії: ні в config.yaml, ні в події, ні в пакет для ВММ. Що саме
внесено, відомо лише з конфігу серії. Тому назви умов (cells.id) теж мають бути нейтральними.

    hidden:
      params: {camera_hfov_deg: 80}                     # поверх controller_params
      module_constants: {autopilote: {BANK_GAIN: 6.0}}  # константи модулів алгоритму
      autopilot_pid: {roll: {kp: 0.5}}                  # внутрішній регулятор; фактичні PID видно в маніфесті
      camera_delay_s: 0.5                               # алгоритм отримує кадри камери із запізненням
"""

from __future__ import annotations

import sys
from collections import deque
from typing import Optional

from .config import _deep_merge

KEYS = {"params", "module_constants", "autopilot_pid", "camera_delay_s"}


def split(cfg: dict) -> tuple[dict, dict]:
    """(конфіг без розділу hidden, сам розділ)."""
    hidden = cfg.get("hidden") or {}
    if set(hidden) - KEYS:
        raise SystemExit(f"[uavlab] hidden: невідомі ключі: {', '.join(sorted(set(hidden) - KEYS))}")
    return {k: v for k, v in cfg.items() if k != "hidden"}, hidden


def params(cfg: dict, hidden: dict) -> dict:
    return _deep_merge(cfg.get("controller_params") or {}, hidden.get("params") or {})


def start_config(cfg: dict, hidden: dict) -> dict:
    """Конфіг лише для команди START."""
    if not hidden.get("autopilot_pid"):
        return cfg
    return {**cfg, "autopilot_pid": _deep_merge(cfg.get("autopilot_pid") or {}, hidden["autopilot_pid"])}


def set_constants(hidden: dict) -> None:
    """Після on_start: модулі алгоритму вже імпортовано."""
    for module, values in (hidden.get("module_constants") or {}).items():
        for name, value in values.items():
            if not hasattr(sys.modules.get(module), name):
                raise SystemExit(f"[uavlab] hidden: немає константи {module}.{name}")
            setattr(sys.modules[module], name, value)


class CameraDelay:
    def __init__(self, delay_s: Optional[float]) -> None:
        self.delay_s, self.frames, self.current = float(delay_s or 0.0), deque(), None

    def apply(self, payloads: dict, t: float) -> dict:
        """payloads із кадром, знятим не пізніше ніж t − delay_s; доки такого немає, кадру немає."""
        if self.delay_s <= 0 or "camera" not in payloads:
            return payloads
        self.frames.append((t, payloads["camera"]))
        while self.frames and self.frames[0][0] <= t - self.delay_s + 1e-6:
            self.current = self.frames.popleft()[1]
        rest = {k: v for k, v in payloads.items() if k != "camera"}
        return rest if self.current is None else {**rest, "camera": self.current}

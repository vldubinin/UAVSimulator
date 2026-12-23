"""
Підбір коефіцієнтів Optuna (TPE) як етап `uavlab improve`. Кожна спроба — звичайна версія робочого
простору: той самий тест, ті самі заморожені критерії, те саме порівняння з найкращою, що й для правок ВММ.

Дослідження Optuna не зберігається окремо: перед кожною спробою воно відновлюється з уже оцінених
версій етапу. Тому перерваний прогін (`--resume`) продовжується так само, як неперерваний.
"""

from __future__ import annotations

import copy
from typing import Any, Optional

ALLOWED_ROOTS = ("controller_params", "autopilot_pid")
NARROW_FRACTION = 0.25   # повторний підбір: ± частка повного діапазону навколо поточного значення


def get_path(cfg: dict, path: str) -> Any:
    node: Any = cfg
    for key in path.split("."):
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def set_path(cfg: dict, path: str, value: Any) -> None:
    *parents, last = path.split(".")
    for key in parents:
        if not isinstance(cfg.get(key), dict):
            cfg[key] = {}
        cfg = cfg[key]
    cfg[last] = value


def check_space(space: dict) -> None:
    """space: {"autopilot_pid.roll.kp": {"low": 0.5, "high": 4}, "...": {"choices": [...]}}"""
    if not space:
        raise SystemExit("[uavlab improve] Для підбору коефіцієнтів задайте improve.tuner.space у конфігу.")
    for path, s in space.items():
        if path.split(".")[0] not in ALLOWED_ROOTS or "." not in path:
            raise SystemExit(f"[uavlab improve] tuner.space: '{path}' — дозволено лише {', '.join(ALLOWED_ROOTS)}.<...>")
        if "choices" in s:
            ok = isinstance(s["choices"], list) and len(s["choices"]) > 1
        else:
            ok = all(isinstance(s.get(k), (int, float)) for k in ("low", "high")) and s["low"] < s["high"]
        if not ok:
            raise SystemExit(f"[uavlab improve] tuner.space: '{path}' потребує low < high або choices (щонайменше два).")


def loss_of(ev: dict) -> float:
    """Скаляр з тим самим порядком, що acceptance.score: жорсткий провал, кількість невиконаних, перевищення."""
    total = max(1, ev["total"])
    return (total + 1) * bool(ev["hard_fail"]) + (ev["total"] - ev["passed"]) + ev["violation"] / (10.0 * total + 1.0)


def _distributions(space: dict, center: Optional[dict]) -> dict:
    from optuna.distributions import CategoricalDistribution, FloatDistribution

    out = {}
    for path, s in space.items():
        if "choices" in s:
            out[path] = CategoricalDistribution(s["choices"])
            continue
        low, high, now = float(s["low"]), float(s["high"]), (center or {}).get(path)
        if isinstance(now, (int, float)) and low <= now <= high:
            half = NARROW_FRACTION * (high - low)
            low, high = max(low, now - half), min(high, now + half)
        out[path] = FloatDistribution(low, high, log=bool(s.get("log")))
    return out


def suggest(space: dict, observations: list[tuple[dict, float]], seed: int, startup: int,
            center: Optional[dict] = None) -> dict:
    """Наступна точка за вже отриманими (параметри, втрати). center — звузити діапазони навколо цих значень."""
    import optuna

    optuna.logging.set_verbosity(optuna.logging.WARNING)
    dists = _distributions(space, center)
    n = len(observations)
    study = optuna.create_study(sampler=optuna.samplers.TPESampler(seed=seed * 1000 + n, n_startup_trials=startup))
    for x, loss in observations:
        try:
            study.add_trial(optuna.trial.create_trial(params=x, distributions=dists, value=loss))
        except ValueError:
            continue  # точка поза діапазоном або неповна (напр. база без явно заданого коефіцієнта)
    return dict(study.ask(dists).params)


def apply(cfg: dict, x: dict) -> dict:
    out = copy.deepcopy(cfg)
    for path, value in x.items():
        set_path(out, path, value)
    return out


def current(cfg: dict, space: dict) -> dict:
    return {p: v for p in space if (v := get_path(cfg, p)) is not None}


def transfer(changed: dict, base: dict, target: dict) -> dict:
    """target + лише те, чим changed відрізняється від base: знайдені коефіцієнти переносяться на новий
    сценарій, а його власні параметри (маршрут, радіус) лишаються."""
    out = copy.deepcopy(target)
    for key, value in changed.items():
        old = base.get(key)
        if value == old:
            continue
        if isinstance(value, dict) and isinstance(old or {}, dict):
            out[key] = transfer(value, old or {}, out.get(key) if isinstance(out.get(key), dict) else {})
        else:
            out[key] = copy.deepcopy(value)
    return out

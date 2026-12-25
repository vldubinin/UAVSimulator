"""Конфіг тесту (YAML). Усі ключі опційні — нижче дефолти. Умови тесту (місце, оточення,
сенсори) налаштовуються в меню Unreal і приходять у маніфесті — тут їх не дублюємо."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Optional

import yaml

DEFAULTS: dict[str, Any] = {
    "name": "Untitled flight test",
    "objective": "",                 # критерій успіху словами — ключовий вхід для LLM-аналізу
    "start": "auto",                 # auto — стенд сам шле START; wait — чекати Start у меню Unreal
    "mode": "AutoTrack",             # ESimulatorMode для start: auto (AutoTrack | PlaybackAndAutoTrack)
    "scenario_slot": None,           # слот записаної траєкторії цілі (PlaybackAndAutoTrack)
    # Літаки (імена — `uavlab aircraft`); None — вибрані в меню. Для відтворюваної цілі за замовчуванням
    # діє клас, яким траєкторію записано; замінити його можна лише з override_recorded_target_class: true.
    "aircraft": {"tracker": None, "target": None, "override_recorded_target_class": False,
                 "target_spawn_offset_m": None,
                 "record_slot": None},   # AutoTrack: записати цей політ як траєкторію цілі в новий слот
    # Умови середовища на час сесії; {} — налаштування меню. Після сесії меню відновлюється. Ключі:
    # solar_time, time_speed, clouds {coverage, density, speed}, rain_intensity, fog_intensity,
    # street_lights_brightness, wind [...], ew_zones [...], start {latitude, longitude, altitude, heading_deg},
    # turbulence {level: none|light|moderate або sigma_mps, length_scale_m, height_agl_m, seed} — модель Драйдена
    #   (height_agl_m — варіант для малих висот; sigma_mps тоді — вертикальна складова),
    # sensor_errors {seed, gps {horizontal_m, vertical_m, correlation_s, ew_shift_m, ew_loss_intensity},
    #   altimeter {noise_m, bias_m}, attitude {noise_deg, bias_deg}, gyro {noise_dps, bias_dps},
    #   accelerometer {noise_mps2, bias_mps2}} — нулі означають ідеальні сенсори,
    # sensors {altimeter, attitude_indicator, camera, drone_geo_position: true|false} — решта, як у меню.
    "conditions": {},
    # Дочекатися тайлів Cesium у точці старту до спавну літака.
    # max_errors — стільки відмов сервера плиток роблять прогін недійсним (null — не перевіряти).
    "wait_for_tiles": {"enabled": False, "timeout_s": 180.0, "max_errors": 10},
    "control_rate_hz": 20.0,         # частота виклику step(); Controller.rate_hz має пріоритет
    "use_truth": True,
    # Синхронізація часу стенда і симулятора (Docs/14 «Синхронізація часу»):
    "simulation": {
        # Фіксований крок часу Unreal на час тесту, с/кадр: кожен кадр = рівно стільки секунд світу,
        # незалежно від FPS. Має бути <= ліміту фізики за кадр (MaxSubsteps × MaxSubstepDeltaTime =
        # 16 × 0.0013 = 0.0208 с), тоді час світу = час фізики. 0 / null — реальний час (фізика відстає
        # від годинника при низькому FPS).
        "fixed_step_s": 0.02,
        # Покроковий режим: симуляція чекає, доки алгоритм обробить кожен пакет шини, а команда діє через
        # latency_s часу симуляції від часу своїх даних. Затримка алгоритму тоді задана явно й однакова на
        # будь-якому комп'ютері. Потребує fixed_step_s > 0 і start: auto. timeout_s — реальний час, після
        # якого Unreal вважає алгоритм завислим.
        "lockstep": {"enabled": False, "latency_s": 0.1, "timeout_s": 120.0},
        # Підміняти time.monotonic/time/perf_counter у модулях алгоритму на час симуляції (uavlab.simclock).
        "sim_clock": True,
        # Мінімально допустиме відношення «час фізики / час світу» (метрика time_sync); нижче — прогін
        # не придатний для часових критеріїв (uavlab improve вважає це перериванням, а не провалом версії).
        "min_physics_time_ratio": 0.9,
    },               # False — obs.truth = None (чесний тест лише на сенсорах)
    "controller_class": None,        # якщо у файлі кілька підкласів Controller
    "controller_params": {},         # -> ctx.params
    "stop": {
        "time_limit_s": 180.0,       # симуляційних секунд від першого пакета
        "on_crash": True,            # зупинка на події collision з Unreal
        "max_distance_m": None,      # від точки старту (по горизонталі)
        "min_altitude_m": None,      # абсолютна висота (geo altitude)
        "telemetry_timeout_s": 5.0,  # нема пакетів шини стільки секунд -> зупинка
        "max_step_errors": 1,        # винятків у step() до зупинки
        "progress_key": None,        # ім'я змінної ctx.log, що має зростати (напр. waypoint_index)
        "no_progress_s": None,       # ... і якщо не зростала стільки секунд — зупинка "no_progress"
    },
    # Жива карта (tkintermapview, окреме вікно): літак, трек, точки маршруту, зони РЕБ, маркери ctx.map_marker.
    "viz": {
        "enabled": False,                     # або `uavlab run ... --map`
        "follow": True,                       # центрувати карту на літаку
        "update_hz": 5.0,
        "waypoints_param": "waypoints",       # controller_params.<...>: [[lat, lon, alt], ...]
        "radius_param": "waypoint_radius_m",  # controller_params.<...>: радіус захоплення, м
        "tile_server": None,                  # None — OpenStreetMap
        "keep_open": True,                    # після тесту чекати, доки вікно закриють (False — закрити самому)
    },
    "endpoints": {
        "sensors": "tcp://127.0.0.1:5555",
        "commands": "tcp://127.0.0.1:5556",
        "control": "tcp://127.0.0.1:5557",
        "events": "tcp://127.0.0.1:5558",
    },
    "record": {
        "sessions_dir": "sessions",  # відносно поточної теки
        "sensors": True,             # сирі JSON-payload'и сенсорів у sensors.jsonl
        "sensors_max_hz": 10.0,      # обмеження частоти запису sensors.jsonl
        "sensor_topics": None,       # які топіки писати в sensors.jsonl (None — усі, крім завеликих)
        "max_sensor_payload_kb": 16, # payload більший за це не пишеться (custom_objects ~75 КБ/кадр)
        "extra_sources": [],         # додаткові .py-файли/теки алгоритму (відносно файлу алгоритму) для LLM
    },
    # PID внутрішнього автопілота на час сесії (Blueprint не змінюється), напр. {"roll": {"kp": 3, "ki": 0.1}}.
    # Поля осі: kp, ki, kd, integral_clamp, derivative_filter_s, invert_output, gain_schedule (keep|disable).
    "autopilot_pid": {},
    # Формальні критерії "пройдено" для uavlab improve: [{metric: "attitude_tracking.roll.rms_error", max: 3}].
    # Порожньо — improve згенерує їх з objective на першій ітерації і заморозить.
    "acceptance": [],
    "improve": {
        "runs_dir": "improve",
        # llm — код і параметри змінює лише ВММ; optuna — лише підбір коефіцієнтів; hybrid — спершу підбір,
        # ВММ підключається, коли він не дав результату, а після прийнятої правки коду — короткий повторний підбір.
        "method": "llm",
        "tuner": {
            "space": {},                   # {"autopilot_pid.roll.kp": {low, high[, log]}, "controller_params.x": {choices}}
            "budget": 12,                  # прогонів першого підбору
            "retune_budget": 4,            # прогонів після прийнятої правки коду
            "patience": 6,                 # стільки прогонів поспіль без нової найкращої версії — підбір зупиняється
            "startup": 4,                  # перші випадкові точки до моделі TPE
            "seed": 1,
        },
        "max_flights": None,               # спільна межа прогонів (з базовим) для всіх методів; None — без межі
        "max_iterations": 5,
        "max_cost_usd": 5.0,               # оцінка за токенами (аналіз + агент)
        "allow": ["params", "code", "autopilot_pid"],
        "approve": False,                  # True — підтверджувати кожну правку в консолі
        "model": "claude-opus-5-5",
        "effort": "high",
        "max_agent_turns": 20,
        "analyze_each_iteration": True,    # повний LLM-аналіз кожної версії (діагноз для агента)
        "validation_configs": [],          # додаткові сценарії для фінальної перевірки найкращої версії
        "pause_between_runs_s": 3.0,
        "map": False,                      # жива карта на кожному тесті циклу (або `uavlab improve ... --map`)
    },
    "analysis": {
        "enabled": True,
        "model": "claude-opus-5-5",
        "effort": "high",
        "language": "uk",
        "max_tokens": 32000,
        "include_plots": True,
        "include_source": True,
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: Optional[str | Path] = None, overrides: Optional[dict] = None) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    if path:
        with open(path, encoding="utf-8") as f:
            cfg = _deep_merge(cfg, yaml.safe_load(f) or {})
        cfg["_config_path"] = str(Path(path).resolve())
    return _deep_merge(cfg, overrides or {})

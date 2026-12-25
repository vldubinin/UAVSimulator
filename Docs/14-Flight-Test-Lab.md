# 14 — Стенд віртуальних льотних випробувань (Flight Test Lab) з LLM-аналізом

Наскрізний конвеєр: **умови тесту в Unreal → алгоритм керування користувача на Python →
запис повної телеметрії → автоматичний аналіз Claude → звіт про слабкі місця й рекомендації.**

```
 Unreal (UAVSimulator)                               Python-стенд  Tools/TestingPlatform/flight_lab  (пакет uavlab)
 ┌───────────────────────────────┐                   ┌───────────────────────────────────────────┐
 │ USensorBusComponent  PUB :5555│──сенсори+truth──▶ │ Bench: цикл з частотою rate_hz            │
 │   + UFlightTruthComponent     │                   │   Observation -> Controller.step(obs)     │
 │     (топік flight_truth)      │                   │   -> Command                              │
 │ UAttitudeControlComponent     │◀──SET_ATTITUDE──  │   SessionRecorder (sessions/<id>/)        │
 │                    PULL :5556 │                   │   StopCriteria                            │
 │ UTestSessionSubsystem         │◀─REQ/REP─────────▶│ після зупинки:                            │
 │   REP :5557 (керування)       │                   │   metrics -> plots -> pack -> Claude      │
 │   PUB :5558 (події сесії)     │──session_*/event─▶│   -> report.json + report.html            │
 └───────────────────────────────┘                   └───────────────────────────────────────────┘
```

## Робочий процес користувача

1. **Умови тесту — у меню Unreal** (як завжди): місце (Cesium georeference), оточення
   (час доби, дощ, туман, хмари, вітер, зони РЕБ), сенсори (секція *Sensors*), режим.
   Стенд нічого з цього не дублює — він отримує все в **маніфесті** (див. нижче).
2. **Алгоритм** — один `.py` файл з підкласом `uavlab.Controller` (або функцією `step(obs)`).
3. **Конфіг тесту** (YAML, опційно): назва, **мета тесту словами** (`objective` — ключовий вхід
   для LLM), режим старту, критерії зупинки, параметри алгоритму.
4. **Запуск**: `uavlab run my_algo.py -c my_test.yaml`.
   - `start: auto` — стенд сам стартує симуляцію (команда `START`, меню ховається);
   - `start: wait` — стенд чекає, доки користувач натисне **Start** у меню.
5. **Зупинка** — з будь-якого боку: `Q` / Start на геймпаді в Unreal, критерій стенда
   (ліміт часу, зіткнення, дистанція, висота, втрата телеметрії, виняток алгоритму,
   `is_done()`), або `Ctrl+C`. Стенд у будь-якому разі шле `STOP` (меню повертається).
6. **Аналіз** автоматично: метрики → графіки → пакет → Claude → `report.html`.
   Повторно (без Unreal): `uavlab analyze sessions/<id>`.

## Встановлення

```bash
cd Tools/TestingPlatform/flight_lab
pip install -e .                 # pyzmq, numpy, pandas, matplotlib, pyyaml, anthropic
pip install -e .[camera]         # + opencv-python, якщо алгоритм читає obs.camera
```

Ключ Claude: змінна `ANTHROPIC_API_KEY` (або профіль `ant auth login`). Без ключа стенд
усе одно записує сесію і будує звіт з метриками/графіками, а LLM-частину можна запустити
пізніше `uavlab analyze`.

## Підключення алгоритму

```python
from uavlab import Controller, Command

class MyAutopilot(Controller):
    rate_hz = 20                                  # опційно; дефолт — control_rate_hz з конфігу

    def on_start(self, ctx):                      # опційно
        self.kp = ctx.params.get("kp", 0.3)       # controller_params з YAML
        # ctx.manifest — повні умови тесту з Unreal

    def step(self, obs) -> Command:               # обов'язково
        err = 120.0 - obs.truth.alt_m             # або obs.get("altimeter")["altitude_m"]
        self.ctx.log("alt_error_m", err)          # внутрішня змінна -> телеметрія + LLM
        return Command(roll_deg=0, pitch_deg=self.kp * err, yaw_rate_deg_s=0, thrust=0.7)

    def is_done(self, obs) -> bool:               # опційно: мету досягнуто -> тест зупиняється
        return False
```

- `Command` — **градуси** (крен/тангаж — абсолютні уставки, `yaw_rate_deg_s` — °/с), `thrust` — [0,1].
  Переведення в радіани для `SET_ATTITUDE_TARGET` робить стенд (`transport.build_attitude_command`).
  Уставки відпрацьовує внутрішній PID `UAttitudeControlComponent` (див. [03](03-PilotInput-and-Autopilot.md)).
- `step()` може повернути `None` — нова команда не шлеться, автопілот тримає попередню уставку.
- Також приймаються `dict` з полями `Command` або кортеж `(roll, pitch, yaw_rate, thrust)`.
- Файл з функціями замість класу: `def step(obs)` або `def step(obs, ctx)` + опційні
  `on_start(ctx)`, `on_stop(ctx)`, `is_done(obs)`, константа `RATE_HZ`.
- `ctx.event("waypoint_reached", index=2)` — подія алгоритму в `events.jsonl` і в аналіз.
- Виняток у `step()` логується з traceback; після `stop.max_step_errors` тест зупиняється.

### `Observation`

| Поле | Опис |
|------|------|
| `obs.t` | симуляційний час (с) останнього пакета шини |
| `obs.truth` | `Truth` (ground truth `flight_truth`) або `None` при `use_truth: false` |
| `obs.sensors` / `obs.get(topic)` | `{topic: payload}`: JSON-топіки — `dict`, `camera`/`segmentation_mask` — JPEG `bytes` |
| `obs.camera` | декодований кадр BGR (numpy) — потребує `opencv-python` |
| `obs.sensor_times` | `{topic: час пакета}` — для оцінки «віку» даних |

`Truth`: `lat`, `lon`, `alt_m`, `roll_deg`, `pitch_deg`, `yaw_deg`, `heading_deg`, `course_deg`,
`yaw_rate_dps`, `airspeed_mps`, `ground_speed_mps`, `vertical_speed_mps`, `aoa_deg`, `throttle`,
`position_m`; повний словник — `truth.raw`.

**`use_truth: false`** — «чесний» тест: алгоритм бачить лише бортові сенсори (увімкнені в
меню), але `flight_truth` однаково пишеться й іде в аналіз.

## Конфіг тесту (YAML)

Повний перелік дефолтів — `uavlab/config.py` (`DEFAULTS`). Основне:

```yaml
name: "Утримання висоти при боковому вітрі"
objective: "Тримати 120 м ±5 м, курс 90° ±3°, 3 хв, без виходу на AoA > 15°"
start: auto                # auto | wait
mode: AutoTrack            # AutoTrack | PlaybackAndAutoTrack (режими з автопілотом)
scenario_slot: null        # слот траєкторії цілі для PlaybackAndAutoTrack
control_rate_hz: 20
use_truth: true
controller_class: null     # якщо у файлі кілька підкласів Controller
controller_params: {kp: 0.3}
stop:
  time_limit_s: 180        # симуляційний час
  on_crash: true
  max_distance_m: null
  min_altitude_m: null
  telemetry_timeout_s: 5
  max_step_errors: 1
  progress_key: null       # змінна ctx.log, що має зростати (напр. waypoint_index)
  no_progress_s: null      # ... не зростала стільки секунд -> зупинка "no_progress" (кружляння, зависання)
record:
  sessions_dir: sessions
  sensors_max_hz: 10
  sensor_topics: null      # які топіки писати в sensors.jsonl (null — усі)
  max_sensor_payload_kb: 16  # більші payload'и не пишуться (custom_objects ~75 КБ/кадр -> сотні МБ за тест)
  extra_sources: []        # модулі алгоритму з інших тек — щоб LLM бачив увесь код
analysis:
  enabled: true
  model: claude-opus-5-5
  effort: high
  language: uk
```

Готові приклади: `flight_lab/examples/hold_altitude.py` + `test_configs/hold_altitude.yaml`,
`examples/waypoints_gps.py` + `test_configs/waypoints_gps.yaml` (адаптер наявного
`custom_objects_dataset/gps_autopilote/autopilote.py`, позиція — з сенсора `drone_geo_position`; конфіг
навмисно погіршує автопілот для демонстрації `improve` — див.
[Демонстраційний сценарій](#демонстраційний-сценарій-waypoints_gps-з-навмисним-погіршенням)).

## Unreal-сторона

### `UTestSessionSubsystem` (`Subsystem/TestSessionSubsystem.h/.cpp`)

`UTickableWorldSubsystem`, лише Game/PIE світи. Сокети біндяться в `OnWorldBeginPlay`, опитуються
щотіку з `ZMQ_DONTWAIT` (ігровий потік не блокується).

**REP `tcp://*:5557`** — запит/відповідь JSON, відповідь завжди `{"ok": bool, ...}`:

| Запит | Відповідь / дія |
|-------|-----------------|
| `{"command":"PING"}` | `{"ok":true,"protocol":1}` |
| `{"command":"STATUS"}` | `running`, `session_id`, `sim_time`, `mode` |
| `{"command":"GET_MANIFEST"}` | `{"manifest":{...}}` — під час сесії той, що зібраний на старті |
| `{"command":"START","mode":"AutoTrack","scenario_slot":"..."}` | `mode`/`scenario_slot` опційні; `AUAVSimulatorPlayerController::StartSimulationAndHideMenu()`; відповідь `session_id`, `mode`, `autopilot_active` |
| `{"command":"STOP","reason":"time_limit"}` | `StopSimulationAndShowMenu()` (те саме, що `Q`); причина в `session_end` — `bench:<reason>` |
| `{"command":"SET_AUTOPILOT_PID","pid_overrides":{"roll":{"kp":3}}}` | PID автопілота всіх активних літаків **на час сесії** (Blueprint не змінюється); оновлює маніфест, подія `pid_changed`; відповідь `applied_to` |

| `{"command":"LIST_AIRCRAFT"}` | `aircraft` — імена Blueprint-нащадків `AAirplane` (`Util/AircraftCatalog`) |
| `{"command":"START_DATASET","output_dir","params"}` / `DATASET_STATUS` / `CANCEL_DATASET` | генерація датасету детектора; відповідь `state` (idle, running, done, cancelled), `shot`, `shots_total`, `saved`, `output_dir`. Під час неї `START`, `PREPARE` і зміна умов відхиляються |
| `{"command":"SET_CONDITIONS","conditions":{...}}` / `RESET_CONDITIONS` | умови середовища (нижче) / повернення налаштувань меню |
| `{"command":"PREPARE","mode","scenario_slot","conditions"}` | застосовує умови й починає довантаження тайлів Cesium у точці старту; готовність — `STATUS.tiles {warmup_active, ready, progress}` |

`START` додатково приймає (усе діє лише на сесію): `conditions`; `tracker_class`, `target_class`,
`override_recorded_target_class`, `target_spawn_offset_m`; `record_slot` (лише `AutoTrack`: записати політ як
траєкторію цілі в новий слот; наявний слот не перезаписується); `lockstep {latency_s, timeout_s}`; `fixed_step_s`.
Невдалий старт повертає `ok: false` з причиною й не лишає сцену наполовину створеною.

**Літаки.** Апарат і ціль вибираються окремо. У режимах відтворення ціль за замовчуванням має клас, яким
траєкторію записано; інший клас — лише з `override_recorded_target_class: true`.

**Умови** (`UTestConditionsSubsystem`). Опис спершу перевіряється повністю; невідомий ключ — помилка. Перед
першою зміною запам'ятовується стан світу, після сесії він відновлюється; слоти меню не змінюються.
Маніфест (`environment`) містить фактичний стан, прочитаний зі світу.

| Ключ | Значення |
|------|----------|
| `solar_time`, `time_speed` | година доби 0–24; швидкість плину часу (0 — стоїть) |
| `clouds {coverage, density, speed}`, `rain_intensity`, `fog_intensity`, `street_lights_brightness` | як у меню |
| `wind [...]`, `ew_zones [...]` | формат `env_actors.json` |
| `start {latitude, longitude, altitude, heading_deg}` | точка старту замість `PlayerStart`; стенд звіряє її з фактичною (20 м, 5°) і зупиняє прогін із `start_mismatch` |
| `turbulence {level \| sigma_mps, length_scale_m \| height_agl_m, seed}` | неперервна турбулентність Драйдена |
| `sensor_errors {seed, gps, altimeter, attitude, gyro, accelerometer}` | похибки сенсорів |
| `sensors {altimeter, attitude_indicator, camera, drone_geo_position}` | `true`/`false`: увімкнути сенсор на час сесії; не вказані — як у меню |

**Турбулентність** (`Util/DrydenTurbulence`). Просторове «заморожене» поле поривів зі спектром Драйдена за
MIL-F-8785C, додається до вітру в центрі тиску кожної поверхні. Порив залежить від точки й зерна, тому
прогони з одним зерном порівнянні. Рівні: `light` σ = 0,77 м/с (W20 = 15 вузлів), `moderate` σ = 1,54 м/с
(30 вузлів); σ = 0,1·W20, L = 304,8 м. Типово поле ізотропне: це модель від 1000 ft (≈ 305 м) над місцевістю.
`height_agl_m` (3–305 м) вмикає модель малих висот: L_w = h, L_u = L_v = h / (0,177 + 0,000823h)^1,2, σ_w = 0,1·W20,
σ_u = σ_v = σ_w / (0,177 + 0,000823h)^0,4, h у футах. Висота стала для всього польоту, з `length_scale_m` не поєднується.

**Похибки сенсорів** (`Util/SensorErrorModel`), за замовчуванням нульові. `noise_*` — СКВ білого шуму;
`bias_*` — СКВ сталого зсуву, що обирається раз на політ. GPS: корельована похибка (`horizontal_m`,
`vertical_m`, `correlation_s`), зсув у зоні РЕБ `ew_shift_m` × інтенсивність, втрата сигналу від
`ew_loss_intensity` (топік зникає з пакетів). `drone_position` і `flight_truth` завжди точні.

**Покроковий режим** (`lockstep`). Симуляція чекає, доки алгоритм підтвердить обробку пакета шини
(`{"command_type":"STEP_DONE","seq"}` у сокет команд; `seq` — у конверті пакета). Команда несе `obs_time` і
діє з моменту `obs_time + latency_s` часу симуляції, але не раніше наступного кадру. Камера при цьому кодує
кадр у тому самому такті з частотою за часом симуляції. Результат не залежить від швидкості комп'ютера чи
детектора. Без підтвердження пакет повторюється щоразу через 0,1 с; через `timeout_s` реального часу сесія
завершується з причиною `lockstep_timeout`.

`START` також приймає `"pid_overrides"` — вони застосовуються в `NotifySimulationStarted()` **до** побудови
маніфесту. Поля осі (`roll` / `pitch` / `yaw_rate`): `kp`, `ki`, `kd`, `integral_clamp`, `derivative_filter_s`,
`invert_output` (bool), `gain_schedule` (`"keep"` | `"disable"` — `FPidController::DisableGainSchedule()`
обнуляє криву лише для екземпляра). Після зміни викликається `FPidController::Reset()`. У конфігу стенда —
секція `autopilot_pid`. Маніфест містить `gain_schedule_active` по осях, `flight_truth` —
`autopilot.gain_schedule_multiplier` (множник на поточній швидкості: ефективний Kp = Kp × множник).

**PUB `tcp://*:5558`** — односкладові JSON-події:

- `{"type":"session_start","session_id","sim_time","manifest"}`
- `{"type":"session_end","session_id","reason","sim_time","duration_s"}` — `reason`: `user` (Q / Start
  на геймпаді) або `bench:<причина>`
- `{"type":"event","kind":"collision","actor","other_actor","other_class","impulse_ns","speed_mps","sim_time"}` —
  `OnComponentHit` фізичного меша кожного `AAirplane` (cooldown 0.5 с). Рішення зупиняти тест
  приймає стенд (`stop.on_crash`).

**Хуки:** `AUAVSimulatorGameModeBase::StartSimulation()` → (спавн у `StartSimulationImpl()`) →
`NotifySimulationStarted()`; `StopSimulation()` → `NotifySimulationStopped()` **до** знищення
літаків. Тому старт/стоп з меню й зі стенда проходять одним шляхом.

`session_id` = `YYYYMMDD_HHMMSS_<ESimulatorMode>`; тека сесії стенда — `<session_id>_<файл алгоритму>`.

### Маніфест умов тесту

Збирається `BuildManifest()` з наявних джерел (нічого не дублюється):

| Ключ | Джерело |
|------|---------|
| `level`, `simulation` | рівень; `ESimulatorMode`, слот сценарію, офсет цілі, endpoint команд, класи літаків, режим бортової камери |
| `physics` | `UPhysicsSettings`: substepping, max substeps, max substep dt |
| `location` | `ACesiumGeoreference` origin lat/lon/height |
| `menu_settings` | **усі** `USaveGame`-слоти секцій меню (`ScenarioSettings`, `SensorSettings`, `EnvironmentSettings`, `GlobalSettings`) через `FJsonObjectConverter` — час доби, швидкість часу, дощ, туман, хмари, зорі, вуличні вогні тощо |
| `sensor_flags` | фактично застосовані прапорці `UUAVSimulationSubsystem` (`SensorsMode` + 13 сенсорів) |
| `ew_zones`, `wind_vectors` | `UUAVSimulationSubsystem::EWZones` / `WindVectors`: позиція, радіус, швидкість, напрямок |
| `aircraft[]` | клас, теги ролі, масштаб, `CalibrationSettings`, маса, розмах, параметри двигуна, **PID автопілота** (`RollPid`/`PitchPid`/`YawRatePid` повністю), сенсорна шина (endpoint, rate), перелік сенсорів з `enabled` |

Коли умови задає стенд, маркери зон вітру й завад у рівні приховуються, щоб не потрапляти в кадр.

PID внутрішнього контуру в маніфесті потрібні LLM, щоб відрізняти проблему алгоритму
користувача від налаштування автопілота.

### `UFlightTruthComponent` — топік `flight_truth`

CDO на `AAirplane` (`Components/FlightTruthComponent.h/.cpp`), `IUAVSensorInterface`, публікується
через наявний `USensorBusComponent`. `TG_PostPhysics` + тік-пререквізит на `UFlightDynamicsComponent`.
Увімкнення (`AAirplane::RefreshSensorSettings`): `bEnableSensorFlightTruth && (bSensorsActive ||
AutoTracker)` — автопілотований літак публікує truth незалежно від `SensorsMode`; окремого
чекбокса в меню немає (`UUAVSimulationSubsystem::bEnableSensorFlightTruth`, дефолт `true`).

Payload:

```json
{
  "sim_time": 12.34,
  "position_m": {"x": 0, "y": 0, "z": 0},
  "geo": {"latitude": 50.04, "longitude": 36.28, "altitude_m": 120.5},
  "velocity_enu_mps": {"east": 0, "north": 40, "up": 0.1},
  "heading_deg": 2.1, "course_deg": 1.8, "ground_speed_mps": 40.1, "vertical_speed_mps": 0.1,
  "velocity_mps": {"x": 0, "y": 0, "z": 0},
  "attitude_deg": {"roll": 0, "pitch": 2, "yaw": 90},
  "body_rates_dps": {"p": 0, "q": 0, "r": 0},
  "yaw_rate_world_dps": 0.0,
  "airspeed_mps": 40.2, "aoa_deg": 3.1, "sideslip_deg": 0.2, "load_factor_g": 1.0,
  "throttle": 0.7, "thrust_n": 410.0,
  "autopilot": {
    "active": true,
    "target": {"roll_deg": 0, "pitch_deg": 2, "yaw_rate_dps": 0, "thrust": 0.7},
    "pid_output": {"aileron": 0.01, "elevator": -0.05, "rudder": 0.0},
    "last_command_age_s": 0.05, "commands_received": 240
  },
  "environment": {"wind_mps": {"x": 0, "y": 0, "z": 0}, "wind_speed_mps": 0, "ew_intensity": 0}
}
```

`airspeed_mps`, `aoa_deg`, `sideslip_deg` рахуються за швидкістю відносно повітря (швидкість центра мас мінус вітер із турбулентністю),
`ground_speed_mps` — відносно землі. До 25.12.2026 перші три бралися відносно землі, тому сесії з вітром до і після цієї дати не порівнювати.

- `heading_deg`/`course_deg`/`velocity_enu_mps` рахуються через геореференс (ENU), тож не
  залежать від орієнтації рівня. `course_deg` є лише при `ground_speed_mps > 0.5`.
- `yaw_rate_world_dps` — той самий сигнал, який порівнює `YawRatePid` (світова Z).
- `autopilot.*` — нові геттери `UAttitudeControlComponent` (`GetTarget*`, `GetLast*Cmd`,
  `GetLastCommandWorldTime`, `GetReceivedCommandCount`, `IsAutopilotActive`).
- `load_factor_g` — `(a + g)·Up / g` з різниці швидкостей між тіками.

## Візуальна навігація за орієнтирами: `examples/visual_landmarks.py`

Адаптер алгоритму `visual_autopilote`: YOLO → зіставлення з картою орієнтирів → PnP → згладжування →
автопілот. Поза на старті відома алгоритму з `conditions.start` (`ctx.start_pose`); без неї політ не починається. Спільний код позиціювання — `visual_autopilote/landmark_pnp.py`. Конфіг —
`test_configs/visual_landmarks.yaml`. `controller_params`: `weights`, `camera_hfov_deg`, `waypoints`,
`waypoint_radius_m`, `autopilote_overrides`, `vision_overrides`.

Метрика `position_estimate` (`filtered`, `raw`) порівнює `ctx.log("est_lat" / "est_lon" / "est_alt_m")` з
ground truth: `horizontal_m`, `vertical_m`, `total_m` (rms, median, p95, max), `fix_fraction`, `longest_gap_s`.
Вона доступна будь-якому алгоритму, що логує ці змінні.

Очікувані рамки орієнтирів у кадрі алгоритм рахує сам (`landmark_pnp.PoseTracker`): прогноз пози з останнього
вдалого фіксу → проєкція карти → взаємно найближчі рамки → PnP. Топіки `cesium_objects` / `custom_objects`, пікселі
яких симулятор рахує зі справжнього положення камери, не використовуються; потрібен лише сенсор `camera`. Параметри:

- `cruise_speed_mps` — швидкість для прогнозу пози й межі відкидання фіксів; `null` — `initial_speed_mps` апарата з
  маніфесту (Cessna 60, Rascal 20 м/с).
- `landmark_map` — карта у форматі `map_objects.json` (типово `attitude_control/marker/map_objects.json`).
- `landmark_heights` — висоти основ орієнтирів, `{"elementId": метри над еліпсоїдом}`. `null` — для типової карти
  `visual_autopilote/landmark_heights.json`, для іншої карти земля вважається пласкою. Файл отримано проходом генератора
  датасету: промінь згори по кутах контуру до поверхні Cesium 3D Tiles. Нові орієнтири карти без висоти беруть її в найближчого.
- `ground_altitude_m` — нуль висот маршруту над еліпсоїдом. Висоти `waypoints` відлічуються від нього;
  `est_alt_m` і `raw_alt_m` у журналі — над еліпсоїдом, як у ground truth.
- `roll_compensation` — повертати кадр на власну оцінку крену перед детектором: нахилені будівлі він бачить гірше.

Після перерви понад `TRACK_WIDE_AFTER_S` новий збіг — лише гіпотеза: вона має протриматися `TRIAL_S`
(або `TRIAL_SURE_S`, якщо в кожному її фіксі зіставлено не менше `TRIAL_SURE_INLIERS` точок і `TRIAL_SURE_BOX_FRAC` рамок), а літак доти летить за
численням шляху від власних команд (не довше 60 с). Забудова повторюється, і без цього трекер чіпляється за схожі будівлі.

Поза, повітряна швидкість, вітер (схід, північ) і вертикальна поправка (кут атаки, більший у крені) — стан одного фільтра Калмана
(`PoseTracker`). Між фіксами він рахує рух за власними командами: крен і тангаж ідуть до команди із затримкою `COMMAND_DELAY_S` і
сталими часу `ROLL_TIME_CONSTANT_S`, `PITCH_TIME_CONSTANT_S` (підібрані для Cessna; для іншого апарата — `vision_overrides`). Кожен
фікс зважується за власною точністю PnP. Оцінка швидкості не змінюється швидше ніж на `SPEED_RATE_MAX`: стрибок — похибка слабких фіксів, а не рух. Фікс, що відхиляється від прогнозу більше ніж на `FIX_MAX_DEVIATION` СКВ, відкидається. Після довгої
втрати пошук починається з кількох поз, узятих із невизначеності фільтра. Вітер від симулятора алгоритм не отримує: у журналі
`est_wind_east_mps`, `est_wind_north_mps` — його власна оцінка. На прямій вітер і повітряну швидкість розділити не можна, їх розділяє розворот.

Наведення (`autopilote.py`): найкоротший із трьох маневрів — праворуч, ліворуч, спершу прямо. Ділянки, з яких видно мало
орієнтирів карти, коштують дорожче, а ті, з яких їх майже не видно (край карти), — удесятеро. `guidance`: `heading` — крен пропорційний відхиленню курсу від напрямку на ціль;
`lookahead` (`autopilote_lookahead.py`) — той самий план, але літак тримається випереджальної точки на сталій траєкторії. Обидва закони
враховують знесення оціненим вітром. Новий розворот планується із запасом радіуса `START_RADIUS_RESERVE`, розпочатий триває за менших вимог
(`CONTINUE_MARGIN_M`), щоб коливання оцінки швидкості не змінювали план посеред віражу. Швидкість у польоті — `SPEED_FACTOR` крейсерської: це зменшує радіус розвороту.

Зараховує алгоритм точку в межах `waypoint_credit_m` (80 м), а перевіряють її за `waypoint_radius_m` (100 м): запас
потрібен на похибку оцінки. Відрізки маршруту мають бути довші за радіус розвороту (Cessna ≈400 м), інакше літак виходить
петлями за зону орієнтирів; старий маршрут — у `*_route1.yaml`. Час сцени задавайте явно: сонце сходить близько 9–10 год
і сідає близько 21:30, «чисті умови» — `solar_time: 13`.

Точки маршруту алгоритм зараховує за власною оцінкою, тому успіх визначає метрика `route`: `confirmed` — у скількох
зарахованих точках літак був насправді, `all_confirmed` — 1, якщо в усіх. Критерій: `{metric: route.all_confirmed, min: 1}`.

Згладжування (`PoseSmoother`) — альфа-бета фільтр: прогноз за оціненою швидкістю, поправка в бік фіксу, відкидання
викидів відносно прогнозу. Початковий стан — точка старту й крейсерська швидкість. Допуск `pose_gate_m` = 60 м (похибка
фіксу) + половина крейсерської швидкості × час від останнього прийнятого фіксу. Після втрати, довшої за `TRACK_WIDE_AFTER_S`, він починає з нового фіксу (`resume`). Допуск `PoseTracker` — `TRACK_GATE_M` +
`TRACK_GATE_FRACTION` пройденого без фіксу шляху.
`examples/visual_initial/` — початкова версія алгоритму для дослідів з автоматичного покращення; її не виправляти.

`landmarks_visible` — скільки орієнтирів карти очікувалося в кадрі за власною оцінкою. `uav_fly_test.py` лишився на
старому способі (пікселі від симулятора).

### Контроль без зору: `examples/gps_route.py`

Той самий маршрут і ті самі закони наведення (`guidance`), але положення, курс і швидкість — із сенсора GPS
(`test_configs/gps_route.yaml`). Різниця результатів з `visual_landmarks.py` показує внесок візуального каналу.

## Серії тестів: `uavlab series`

`uavlab series series.yaml` проганяє матрицю «умови × зерна» і пише `runs.csv`, `summary.csv`, `summary.md`
(середнє ± СКВ, кількість успішних). Формат файлу — на початку `uavlab/series.py`. Перервана серія
продовжується тією самою командою. Недійсні прогони (немає сесії, відставання фізики, втрата зв'язку)
повторюються до `max_attempts` і до зведення не входять. Недійсний і прогін `tiles_unavailable`: сервер плиток відмовив
`wait_for_tiles.max_errors` разів (рядки журналу Unreal, `uavlab/tile_watch.py`), і в кадрі дірки. Так буває, коли Play
працює кілька годин; перезапустіть Play перед серією. Генерація датасету з тієї самої причини зупиняється з помилкою.
`start_jitter` зсуває старт за зерном, однаково для всіх умов: без нього повтори без збурень збігаються.
`shuffle_seed` перемішує умови в межах кожного зерна відтворюваним чином. Якщо алгоритм чи конфіг змінився після початку
серії, запуск відхиляється.

## Пауза довгих робіт: `uavlab pause`

`uavlab pause` ставить позначку, `--clear` знімає, `--status` показує. Поки вона є, нові роботи не починаються: серія
зупиняється після поточного польоту, навчання — після епохи, датасет — після частини, `improve` — після етапу, конвеєр —
після кроку. Процес завершується з окремим кодом і текстом «призупинено». Продовження: `uavlab pause --clear` і та сама
команда (для `improve` — `--resume`). Якщо Unreal не відповідає на `PING`, серія теж призупиняється й спробу не витрачає.

## Автоматичний експеримент: `uavlab dataset`, `train`, `pipeline`

- `uavlab dataset dataset.yaml` — генерує датасет в Unreal (потрібен режим Play). `params` — властивості
  `AYoloMarkerDatasetActor` у snake_case; після генерації повертаються налаштування меню. `parts` ділить ті самі ракурси
  на частини, `condition_sets` знімає їх за різних умов; спільний `data.yaml` посилається на всі частини.
- `uavlab train train.yaml` — навчає YOLO в окремому процесі. Перерване навчання продовжується.
- `uavlab evaluate evaluate.yaml` — оцінює всі ваги детектора на одному незалежному наборі: точність, повнота, mAP50,
  mAP50-95. Клас рамки не враховується.
- `uavlab pipeline pipeline.yaml` — датасет → навчання одного чи кількох детекторів → серії польотів. Завершені
  кроки під час повторного запуску пропускаються. У файлах серій `${train.<id>}` — шлях до навчених ваг.

Формати файлів — на початку `uavlab/dataset.py`, `train.py`, `pipeline.py`. Приклад — `test_configs/pipeline_visual.yaml`.

## Жива карта: `--map`

```powershell
uavlab run examples/waypoints_gps.py -c test_configs/waypoints_gps.yaml --map
```

Окреме вікно OpenStreetMap (`uavlab/livemap.py`, пакет `tkintermapview`: `pip install -e .[map]`):

- **літак** — синій маркер з висотою / швидкістю / курсом, стрілка курсу (250 м) і синій трек;
- **точки маршруту** з `controller_params.waypoints` (`[[lat, lon, alt], ...]`) з колами радіуса захоплення
  (`controller_params.waypoint_radius_m`) і лінією маршруту; колір за статусом — сірий (попереду),
  червоний (поточна ціль), зелений (взята). Прогрес — з `ctx.log("waypoints_reached")` або
  `ctx.log("waypoint_index")`;
- **зони РЕБ** з маніфесту — червоні кола;
- **маркери алгоритму**: `ctx.map_marker("estimate", lat, lon, label="PnP", color="orange")` (створює або
  переміщує маркер за ім'ям; кольори orange / purple / red / green / blue / gray), `ctx.map_remove(name)`;
- рядок стану: час симуляції, взяті точки, висота, швидкість, крен, `ctx.log("status")`; прапорець
  «Стежити за літаком».

Карта — **окремий процес** (multiprocessing): не гальмує цикл керування, закриття вікна не зупиняє тест;
стенд шле лише найсвіжіший стан (`viz.update_hz`, дефолт 5 Гц), іменовані маркери не губляться. Після тесту
вікно лишається відкритим із заголовком «завершено: <причина>»; `uavlab run` завершується, коли його закрити.
Позиція — з `flight_truth` (карта для людини), без нього — з сенсора `drone_geo_position`.

Тайли: `tile.openstreetmap.org` з власним User-Agent стенда — бібліотечний «TkinterMapView» OSM блокує
(замість тайлів картинка «Access blocked»), тому `_patch_tile_requests()` підставляє його в процесі карти
(сама бібліотека не змінюється). Потрібен інтернет. Свій сервер тайлів — `viz.tile_server`.

```yaml
viz:
  enabled: false              # або --map
  follow: true
  update_hz: 5
  waypoints_param: waypoints
  radius_param: waypoint_radius_m
  tile_server: null           # null — OpenStreetMap
  keep_open: true             # false (або --map-autoclose) — не чекати закриття вікна після тесту
```

`uavlab/__main__.py` має guard `if __name__ == "__main__"` — обов'язково: на Windows (spawn) процес карти
заново імпортує головний модуль.

`uavlab improve` карту за замовчуванням не відкриває (тести без нагляду). `uavlab improve ... --map` (або
`improve.map: true`, зберігається в `run_config.yaml`, тож діє і при `--resume`) відкриває її на кожному тесті
циклу й валідації. Цикл завжди запускає тести з `--map-autoclose` (`viz.keep_open: false`): вікно закривається
разом із процесом тесту, тож не блокує наступну версію.

## Синхронізація часу стенда і симулятора

**Проблема.** UE симулює за кадр не більше `min(MaxPhysicsDeltaTime, MaxSubsteps × MaxSubstepDeltaTime)`
секунд фізики (тут 16 × 0.0013 = **0.0208 с**, `FPhysSubstepTask::UpdateTime`). При ~11 FPS кадр триває
~0.09 с, тож фізика проходить лише ~22 % часу світу: `airspeed` 60 м/с, а позиція зміщується на ~13 м/с.
Усі секунди стенда (ліміти, `no_progress_s`, час реакції, критерії) розтягуються в ~4.5 раза — у прогоні
improve `20261108_124908` саме тому жодна версія не дотягла до WP1.

**Рішення — три рівні:**

1. **Фіксований крок часу Unreal** (`simulation.fixed_step_s`, дефолт `0.02`). `START`/`SET_FIXED_STEP`
   → `UTestSessionSubsystem::SetFixedStep()` → `FApp::SetUseFixedTimeStep(true)` + `SetFixedDeltaTime(dt)`:
   кожен кадр — рівно `dt` секунд світу незалежно від FPS. При `dt` ≤ ліміту фізики час світу (`sim_time`)
   = час фізики. Симуляція може йти повільніше (або швидше) за реальний час — це нормально: стенд живе
   в секундах симуляції. Режим глобальний для рушія, тому вимикається в `NotifySimulationStopped()` і
   `Deinitialize()` (меню й вільний політ — знову реальний час). Якщо `dt` > ліміту — попередження в лозі
   Unreal і стенда. Відповідь `START` містить `fixed_step_active`, `fixed_step_s`, `physics_cap_per_frame_s`;
   маніфест — те саме в `physics`.
2. **Стенд живе в часі симуляції.**
   - Крок алгоритму — за `sim_time` шини, а не за годинником ПК: `rate_hz` — кроків на секунду світу;
     `obs.dt` — секунди симуляції від попереднього кроку; `steps.csv` має `dt_sim` поряд із `dt_wall`.
   - **Годинник симуляції в коді алгоритму** (`simulation.sim_clock`, дефолт `true`, `uavlab/simclock.py`):
     у модулях з теки алгоритму та `record.extra_sources` глобальна назва `time` підміняється проксі, у
     якого `monotonic` / `perf_counter` / `time` (+ `*_ns`) повертають час симуляції, решта — справжній
     модуль. Так чужі алгоритми з `time.monotonic()` (фільтри, похідні, оцінка курсу за інтервал, як у
     `gps_autopilote/autopilote.py`) працюють коректно без змін. Не покривається `from time import monotonic`
     — там використовуйте `obs.t` / `obs.dt` / `uavlab.simclock.now()`. Стенд і сторонні бібліотеки не
     зачіпаються. `load_controller` реєструє модуль алгоритму в `sys.modules`.
3. **Контроль.** `flight_truth.time`: `frame_dt_s`, `physics_time_ratio` (EMA проєкції зміщення на швидкість,
   ÷ `DeltaTime`; ~1 — синхронно), `fixed_step`. Метрика `time_sync`: `physics_time_ratio_median/min`
   (для старих збірок — оцінка «шлях за GPS / ∫ шляхової швидкості»), `sim_seconds_per_wall_second`,
   `fixed_step`, `valid` (ratio ≥ `simulation.min_physics_time_ratio`, дефолт 0.9). Невалідний прогін дає
   аномалію `physics_time_lag`, Claude отримує пояснення в системному промпті, а `uavlab improve`
   вважає його **перериванням** (версія лишається `proposed`, `--resume` після виправлення), а не провалом.

```yaml
simulation:
  fixed_step_s: 0.02          # <= physics_cap_per_frame_s (0.0208); 0 / null — реальний час
  sim_clock: true
  min_physics_time_ratio: 0.9
```

## Запис сесії (`sessions/<id>/`)

| Файл | Вміст |
|------|-------|
| `manifest.json` | маніфест з Unreal |
| `config.yaml` | конфіг тесту |
| `controller_src/` | файл алгоритму + сусідні модулі, які він імпортує + `record.extra_sources`; `ENTRY` — ім'я головного файлу |
| `truth.csv` | `flight_truth` на **кожному** пакеті шини (сплощені колонки `geo.altitude_m`, `autopilot.target.roll_deg`…) |
| `steps.csv` | кожен крок алгоритму: `cmd.*`, `step_latency_ms`, `dt_wall`, `cmd_sent`, `cmd_held`, `log.*` (`ctx.log`) |
| `sensors.jsonl` | сирі JSON-payload'и інших сенсорів (≤ `sensors_max_hz`) |
| `events.jsonl` | події Unreal + стенда + `ctx.event` |
| `summary.json` | підсумок: причина зупинки, тривалість, лічильники |
| `metrics.json`, `plots/*.png`, `llm_input.md`, `report.json`, `report.html` | результати аналізу |

## Аналіз

### 1. Детерміновані метрики (`analysis/metrics.py`)

LLM погано рахує по сирих рядах — тому все числове рахується локально:

| Група | Метрики |
|-------|---------|
| `flight` | статистика висоти, швидкості, AoA, ковзання, крену/тангажу, перевантаження, вертикальної швидкості, газу, тяги; пройдена дистанція; частка часу з \|AoA\| > 15° |
| `attitude_tracking` | уставка алгоритму vs факт по крену/тангажу/швидкості рискання: RMS, зсув, max, p95, оцінка запізнення (крос-кореляція), реакція на ступінчасті зміни уставки (перерегулювання, час наростання, встановлення) |
| `oscillation` | домінантна частота 0.1–5 Гц і частка потужності піку (> ~0.3 — виражені автоколивання) для крену, тангажу, висоти, рискання і для кожної команди алгоритму |
| `saturation` | частка часу й найдовший інтервал насичення виходів PID і тяги |
| `controller_commands` | статистика, швидкість зміни, частота змін напрямку (chattering) |
| `controller_timing` | латентність `step()`, фактична частота, джитер, втрачені команди |
| `link` | «вік» команди на боці Unreal, частота шини, найбільший пропуск |
| `environment` | вітер, РЕБ, похибка крену всередині/поза зонами |
| `controller_logs` | статистика кожної змінної `ctx.log` (числові та категоріальні) |
| `anomalies` | часові вікна: велика похибка крену/тангажу, високий AoA, довге насичення, застарілі команди, пропуски телеметрії, зіткнення, винятки, перебування в зоні РЕБ |

### 2. Пакет для LLM (`analysis/pack.py`)

Текстові блоки в тегах: `test` (мета, параметри), `run_summary`, `manifest` (без службових
PID-полів), `metrics`, `events`, `timeseries_overview` (≤ 240 рядків ключових сигналів; сталі
колонки — одним значенням у заголовку), `anomaly_window_N` (≤ 4 вікна до 20 с, ≤ 5 Гц; аномалії, що
перекриваються, зливаються; пріоритет: зіткнення/винятки → AoA → зв'язок → насичення → похибка
трекінгу), `controller_log_overview` (числові `ctx.log` — ≤ 150 рядків; текстові — лише моменти
зміни категорії, числа всередині рядка не рахуються зміною), `controller_source` (≤ 60 тис. символів)
+ PNG-графіки як зображення. Загальний бюджет — `MAX_TOTAL_CHARS` = 100 тис. символів (~30 тис.
токенів): понад нього спершу відкидаються найменш важливі вікна, потім проріджується огляд; метрики,
маніфест і код не обрізаються. Копія того, що надсилається, — `llm_input.md`.

Сенсори в `obs.sensors` декодуються ліниво (`LazySensors`) — лише ті топіки, які алгоритм справді
читає; великі payload'и (custom_objects, lidar) не парсяться на кожному кроці.

### 3. Claude (`analysis/llm_claude.py`)

- Anthropic SDK, модель `claude-opus-5-5` (конфіг `analysis.model`), adaptive thinking,
  `effort` з конфігу, streaming.
- **Structured output** (`output_config.format`, JSON schema `REPORT_SCHEMA`): `summary`,
  `verdict` (`pass|marginal|fail|inconclusive`), `objective_assessment`, `strengths`,
  `issues[]` (`severity`, `category`, `evidence[]`, `root_cause_hypothesis`, **`attribution`**:
  алгоритм користувача / внутрішній PID / умови тесту / симулятор, `recommendation`,
  `code_suggestion`), `recommended_next_tests`, `confidence`, `caveats`.
- Системний промпт описує зв'язку «алгоритм → уставки → внутрішній PID» і вимагає
  посилатися на конкретні метрики/інтервали, розділяти джерела проблем, читати код
  алгоритму (одиниці, wrap-around курсу, насичення, обробка втрати сенсорів).
- Server-side `fallbacks: "default"` (beta `server-side-fallback-2026-07-01`): якщо класифікатор
  безпеки помилково відхилить запит (тематика РЕБ), API сам повторює його на резервній моделі.
- Помилка API не губить сесію: звіт будується з метриками, LLM-частина — `uavlab analyze`.

### 4. Звіт

`report.html` (світла/темна тема): вердикт, мета, сильні сторони, проблеми за severity з
доказами й правками коду, наступні тести, графіки, метрики, таблиця аномалій. Короткий
підсумок друкується в консоль.

## Автоматичне покращення: `uavlab improve`

Замкнений цикл «тест → аналіз → правка Claude → повторний тест» (`uavlab/improve/`):

```powershell
uavlab improve examples/step_response.py -c test_configs/step_response.yaml
uavlab improve my_algo.py -c my_test.yaml --max-iterations 8 --max-cost 3 --allow params,autopilot_pid --approve
uavlab apply improve\<run_id>        # перенести найкращу версію в оригінальні файли
```

1. **v0** — копія алгоритму (файл + сусідні модулі, які він імпортує + `record.extra_sources`) у
   `improve/<run_id>/v0/src/`, тест, аналіз.
2. **Критерії приймання** (`acceptance` у конфігу) — формальні пороги над `metrics.json`:
   `{metric: "attitude_tracking.roll_step_response.t90_s_max", max: 2.0}` / `min:`. Якщо їх немає, Claude
   один раз перетворює `objective` на критерії за списком наявних метрик; вони записуються в
   `acceptance.yaml` і **заморожуються** — агент не може їх змінити (як і мету, критерії зупинки й сам тест).
3. **Ітерація**: нова версія = копія **найкращої** → агент (Claude, tool use) вносить правки → тест в
   окремому процесі (`uavlab run`, чисті імпорти) → аналіз → оцінка. Версія лишається, лише якщо
   `(без провалу, к-сть пройдених критеріїв, −сумарне перевищення)` строго краще (поріг 2 % проти шуму);
   інакше вона відкидається, а агент бачить її в `iteration_history` / `last_attempt_reverted`.
   Провал незалежно від метрик: `crash`, `controller_exception`, `telemetry_lost`, `min_altitude`,
   `max_distance`, переривання.
4. Стоп: усі критерії пройдено · `max_iterations` · `max_cost_usd` · агент вважає, що покращувати нічого.
5. **Валідація** найкращої версії на `improve.validation_configs` (інші сценарії — проти підгонки під один тест).
6. `improve_report.html`: критерії v0 vs найкраща, кожна ітерація (гіпотеза, параметри, PID, diff коду,
   посилання на звіт аналізу), валідація, оцінка вартості. **Оригінали не змінюються** до `uavlab apply`.

**Інструменти агента** (`improve/agent.py`, strict tool schemas; набір — `improve.allow`):

| Інструмент | `allow` | Дія |
|------------|---------|-----|
| `read_file` | завжди | прочитати файл алгоритму версії (з номерами рядків) |
| `edit_code` | `code` | точна заміна `old_str → new_str` (рівно одне входження); відкат, якщо файл не компілюється; заборонені в доданих рядках `subprocess`, `os.system`, `eval`, `exec`, `socket`, `requests`… |
| `set_controller_params` | `params` | `controller_params` версії (`value_json` — JSON-літерал) |
| `set_autopilot_pid` | `autopilot_pid` | `autopilot_pid` версії → `pid_overrides` у `START` (лише на час тестів) |
| `submit_changes` | завжди | завершити ітерацію; перед прийняттям стенд перевіряє, що алгоритм імпортується в окремому процесі |

Контекст агента: мета, заморожені критерії, оцінка найкращої версії, її `controller_params`, ефективні PID з
маніфесту + множник гейн-шедулінгу, звіт аналізу, метрики, історія ітерацій, остання відкинута спроба з
diff, код головного файлу з номерами рядків.

`uavlab apply <run>` — код найкращої версії копіюється в оригінальні файли (резервна копія `*.bak-<час>`),
параметри — у `<конфіг>.improved.yaml` поруч з оригіналом (YAML-коментарі оригіналу не чіпаються), для PID
друкуються значення для Blueprint (`AttitudeControl` → `RollPid`/`PitchPid`/`YawRatePid`) — або залиште
`autopilot_pid` у конфігу.

### Підбір коефіцієнтів Optuna: `--method llm | optuna | hybrid`

`improve.method`: `llm` (за замовчуванням) — зміни вносить лише агент; `optuna` — лише підбір коефіцієнтів
TPE; `hybrid` — спершу підбір, а якщо він вичерпав `tuner.budget` або `tuner.patience` прогонів поспіль не
покращив результат — агент. Після прийнятої правки **коду** виконується короткий повторний підбір
(`tuner.retune_budget`) у межах ± 25 % діапазону навколо поточних значень. Кожна спроба — звичайна версія
`vN` з тими самими замороженими критеріями; `source` в історії показує, хто її створив.

Простір задається наперед: `improve.tuner.space: {"autopilot_pid.roll.kp": {low: 0.5, high: 4}, ...}` (або
`choices`). `improve.max_flights` — спільна межа прогонів для порівняння методів. На сценарії
`validation_configs` переносяться лише зміни відносно v0, тож маршрут нового сценарію лишається його власним.

### Продовження перерваного прогону: `--resume`

```powershell
uavlab improve --resume improve\<run_id>                       # з останнього завершеного кроку
uavlab improve --resume improve\<run_id> --max-iterations 10   # дати більше ітерацій / бюджету
```

Після кожного кроку стан пишеться атомарно в `improve/<run_id>/state.json` (версії з їхніми статусами,
найкраща, історія, заморожені критерії, витрати, фаза); повний конфіг прогону — `run_config.yaml`
(алгоритм і конфіг з `--resume` не вказуються, прапорці CLI перекривають лише секцію `improve`).
Відновлення за статусом версії:

| Де перервано | Статус | Що робить `--resume` |
|--------------|--------|----------------------|
| під час роботи агента (Ctrl+C, помилка API) | `created` | версію прибрано, лічильник ітерацій повернено, агент готує правки заново |
| правки готові, тест не завершився (Ctrl+C, Unreal не відповідає / впав) | `proposed` / `approved` | тест повторюється **без** повторного виклику агента (оплачені правки не губляться); з `--approve` — повторне підтвердження |
| тест завершено, аналіз/оцінка ні | `tested` | лише аналіз + оцінка, без нового тесту (якщо сесія не дописана — тест заново) |
| цикл завершено, валідація/звіт ні | фаза `validation` | доганяє непройдені сценарії валідації |
| прогін завершено | фаза `done` | якщо всі критерії пройдено — лише оновлює звіт; інакше продовжує цикл (з більшим `--max-iterations` / `--max-cost`) |

Тест без сесії (Unreal не відповідає) — це **переривання**, а не провал версії: версія лишається
непротестованою. Винятки самого алгоритму дають сесію зі `stop_reason=controller_exception` і рахуються
як провал версії. При перериванні друкується проміжний звіт і команда для продовження (код виходу 130 —
Ctrl+C, 2 — інше).

Конфіг (`improve:`): `max_iterations` (5), `max_cost_usd` (5.0, оцінка за токенами), `allow`
(`[params, code, autopilot_pid]`), `approve` (false — `--approve` показує diff і питає перед кожним тестом),
`model`, `effort`, `max_agent_turns` (20), `analyze_each_iteration` (true; false — дешевше, агент бачить лише
метрики), `validation_configs`, `pause_between_runs_s`, `runs_dir` (`improve`), `map` (false — `--map` вмикає
живу карту на кожному тесті циклу, див. [Жива карта](#жива-карта---map)).

Вартість: ітерація ≈ 1 тест + аналіз ($0.1–0.3) + агент ($0.05–0.3). Перевірено на мок-симуляторі:
з `Kp = 1`, кривою-множником 0.1 і `Ki = 0` агент за одну ітерацію вимкнув криву, підняв Kp і додав Ki
тангажу — 1/4 → 4/4 критеріїв, ≈ $0.14 (без LLM-аналізу ітерацій).

## Демонстраційний сценарій: `waypoints_gps` з навмисним погіршенням

Готовий сценарій, на якому видно, що дає `uavlab improve`: робочий GPS-автопілот навмисно погіршено
конфігом, і цикл має сам знайти й виправити проблему. Покращення наочне і в цифрах (критерії), і на живій
карті (петлі довкола точок → щільні розвороти).

### Склад

| Файл | Роль |
|------|------|
| `custom_objects_dataset/gps_autopilote/autopilote.py` | наявний GPS-автопілот (bang-bang наведення: відхилення курсу > 3° → крен `BANK_STEEP_DEG` у бік цілі, тяга 0.85; ≤ 3° — пропорційне донаведення). Спільний із `uav_fly_test.py` — **стенд його не змінює** |
| `flight_lab/examples/waypoints_gps.py` | адаптер `Observation → Autopilote.compute_command → Command`, перемикання точок за радіусом захоплення, `ctx.log("waypoints_reached")` для карти й метрик, підміна констант (нижче) |
| `flight_lab/test_configs/waypoints_gps.yaml` | маршрут із 3 точок (відрізки ~1.2 км, повороти −81°/+34°), погіршення, критерії приймання, налаштування `improve` |

### Механізм погіршення: `controller_params.autopilote_overrides`

```yaml
controller_params:
  autopilote_overrides:
    BANK_STEEP_DEG: 40.0            # було 50
    ALT_PITCH_GAIN_DEG_PER_M: 0.2   # було 0.5
```

`WaypointsGps.on_start()` перед створенням `Autopilote` робить `setattr(autopilote, NAME, value)` для кожного
запису. Це працює, бо `autopilote.py` читає модульні константи під час кожного виклику (як глобальні імена), а
не копіює їх у конструкторі. Властивості механізму:

- **файл автопілота не змінюється** — погіршення існує лише в конфігу тесту; прибрати блок → еталонна поведінка;
- невідоме ім'я константи → `ValueError` на старті (тест падає одразу, а не летить «тихо» з опискою);
- кожна підміна пишеться подією `autopilote_override` в `events.jsonl` — видно в аналізі, що саме діяло;
- агент `improve` бачить `autopilote_overrides` у `controller_params` найкращої версії й може змінити їх через
  `set_controller_params` (`value_json` — JSON-об'єкт) — найдешевший шлях виправлення; з `allow: code` —
  ще й правити копію `autopilote.py` у теці версії (файли з `record.extra_sources` копіюються у
  `vN/src/`, а `sys.path.append` у адаптері дає локальній копії пріоритет над оригіналом).

### Чому саме ці значення

Значення підібрано на кінематичній моделі логіки `autopilote.py` (точкова маса, крен — ланка 1-го порядку
τ = 1–2 с з обмеженням швидкості, `ψ̇ = g·tanφ / V`, швидкість залежить від тяги та втрат у віражі; старт —
як у симуляторі: 50.0395° N, 36.2738° E, 320 м, курс 90°, 60 м/с):

| `BANK_STEEP_DEG` | Модель: час маршруту | Поведінка |
|------------------|----------------------|-----------|
| 50 (еталон) | ~63–68 с | щільні розвороти (радіус ~370 м) |
| 40 | ~87–101 с | широкі розвороти (~530 м), проскакування точок |
| 38 | ~98–110 с | те саме, довше |
| ≤ 36 | — | наступна точка всередині кола розвороту → **кружляння** (`no_progress` через 90 с) |

Погіршення навмисно **помірне**: при ≤ 36° база провалює все (0 точок), і агентові нема з чим порівнювати
дрібні кроки; при 40° база проходить маршрут, але повільно — провалює рівно один критерій. Друга підміна
(`ALT_PITCH_GAIN_DEG_PER_M`) робить вихід на висоту точок млявим — це видно в графіках і звіті аналізу, хоча
окремого критерію на висоту немає.

У симуляторі погіршення спрацювало сильніше за модель (141.5 с проти ~100 с): внутрішній контур крену
повільний (фактичний крен 26–38° при команді 40°), і літак робить ширші петлі, ніж передбачає τ = 1–2 с.

### Критерії приймання (заморожені)

```yaml
acceptance:
  - {metric: controller_logs.waypoints_reached.max, min: 3}   # усі 3 точки взято
  - {metric: run.collisions, max: 0}
  - {metric: flight.roll_deg.max, max: 60}
  - {metric: flight.roll_deg.min, min: -60}
  - {metric: flight.aoa_deg.max, max: 15}                     # без виходу на зрив
  - {metric: run.sim_duration_s, max: 85}                     # щільні розвороти, без петель
```

Обмеження крену ±60° і кута атаки 15° не дають агентові «виграти» час ціною небезпечного польоту.
Ключовий — `run.sim_duration_s ≤ 85 с`: еталон (крен 50°) у моделі ~65–75 с, погіршена база — довше.
`objective` теж говорить «якнайшвидше, без зайвих петель» — це бачить і LLM-аналіз, і агент.
`stop`: `time_limit_s: 300`, `no_progress_s: 90` за `progress_key: waypoints_reached` — орбітування
зупиняється, не множачи телеметрію і токени.

### Запуск

Передумови: PIE запущено, у меню Unreal увімкнено сенсор `drone_geo_position`, задано
`$env:ANTHROPIC_API_KEY`, `pip install -e .[map]` (для карти). Перебудова Unreal не потрібна — усе
погіршення й механізм підміни — Python.

```powershell
cd Tools\TestingPlatform\flight_lab

# 1. (необов'язково) переконатися, що погіршена база справді повільна (> 85 с) — без витрат на LLM
uavlab run examples/waypoints_gps.py -c test_configs/waypoints_gps.yaml --map --no-llm

# 2. цикл покращення з живою картою на кожному тесті
uavlab improve examples/waypoints_gps.py -c test_configs/waypoints_gps.yaml --map

# 3. якщо перервано (Ctrl+C, Unreal, помилка) — продовжити; карта лишається ввімкненою (run_config.yaml)
uavlab improve --resume improve/<run_id>

# 4. перенести найкращу версію в оригінали (код — з .bak-копією; параметри — у waypoints_gps.improved.yaml)
uavlab apply improve/<run_id>
```

Калібрування, якщо крок 1 дав інший результат: тест укладається в 85 с → знизити поріг `run.sim_duration_s`
або `BANK_STEEP_DEG`; літак кружляє біля точки → підняти `BANK_STEEP_DEG` до 42–44°.

Увага щодо `uavlab apply`: найкраща версія змінює і копію `autopilote.py`, тож `apply` перепише спільний
`custom_objects_dataset/gps_autopilote/autopilote.py` (з резервною копією). Для демонстрації цього зазвичай
не потрібно — результат дивляться в `improve_report.html`.

### Результат еталонного прогону (`improve/20261108_144935_waypoints_gps`, 2026-11-08)

Модель агента `claude-opus-5-5`, `allow: [params, code, autopilot_pid]`, `max_iterations: 6`,
`max_cost_usd: 5`, `--map`. Стоп: **`all_criteria_passed` за 2 ітерації**, оцінка вартості **$2.52**
(LLM-аналіз v0/v1/v2 + два виклики агента; генерувати критерії не знадобилось — їх задано в конфігу).

| Критерій | v0 (погіршена база) | v2 (найкраща) |
|----------|---------------------|---------------|
| точок взято (`waypoints_reached.max` ≥ 3) | 3 ✓ | 3 ✓ |
| зіткнень (≤ 0) | 0 ✓ | 0 ✓ |
| крен max / min (±60°) | +37.6° / −40.0° ✓ | +52.8° / −49.7° ✓ |
| кут атаки max (≤ 15°) | 2.8° ✓ | 2.3° ✓ |
| **тривалість маршруту (≤ 85 с)** | **141.5 с ✗** | **69.4 с ✓** |
| підсумок | 5/6, перевищення 0.665 | **6/6**, перевищення 0 |

Маршрут удвічі швидший; на карті петлі довкола точок зникли.

**Ітерація 1 → v1 — відкинута** (`telemetry_lost`, жоден критерій не порахувався). Агент змінив усе одразу:
внутрішній PID крену через `set_autopilot_pid` (kp 1→3, ki 0→0.3, kd 1→1.5, `integral_clamp` 0.05),
`BANK_STEEP_DEG` 40→50, `ALT_ERROR_DEADBAND_M` → 0 (вимикає «тягнучий» тангаж 12.6° у розвороті) і в коді
замінив bang-bang наведення пропорційним (крен = 2·помилка курсу, ±50°, тяга 0.85). Сесія обірвалась втратою
телеметрії — найімовірніша причина, за висновком самого агента, агресивний runtime-PID. Стенд оцінив це як
провал (`hard_fail`), версію відкинув, агент побачив її в `last_attempt_reverted`.

**Ітерація 2 → v2 — нова найкраща.** Агент врахував провал v1: внутрішній PID **не чіпав**, усі зміни — у
зовнішньому контурі:

1. код `autopilote.py` (копія версії): bang-bang → пропорційне наведення (крен = 2·помилка курсу, обмеження
   ±`BANK_STEEP_DEG`), стала тяга 0.85;
2. код: замість `yaw_rate = 0` — координована швидкість рискання `0.8·g·tanφ / V` (V = 65 м/с): руль напрямку
   більше не протидіє повороту;
3. `autopilote_overrides`: `BANK_STEEP_DEG` 40→**55**, `ALT_ERROR_DEADBAND_M` → 0, `ELEVATOR_MAX_UP_DEG` 28→15,
   `ELEVATOR_MAX_DOWN_DEG` 23→10 (тангаж −10…+15°); `ALT_PITCH_GAIN_DEG_PER_M` лишився 0.2.

Гіпотеза агента (з `improve_report.html`): петлі — через великий радіус розвороту; фактичний крен був лише
26–38° (слабкий P-контур крену з лагом ~2.35 с), руль напрямку з уставкою 0 гальмував поворот, bang-bang
проскакував курс, а «тягнучий» тангаж переводив розворот у набір висоти. Команда 55° при слабкому контурі
дала фактичний крен ~50° — у межах критерію ±60°.

Висновки з прогону:

- агент **не просто відкотив** погіршення (`BANK_STEEP_DEG` 40→50), а знайшов глибші причини — повільний
  внутрішній контур, протидію руля, bang-bang — і компенсував їх у зовнішньому контурі; результат кращий за
  еталон моделі (69 с проти ~65–75 с);
- захист від регресій спрацював: невдала v1 (втрата телеметрії) не стала найкращою, а її досвід змінив
  стратегію v2;
- увесь прогін (3 тести, 3 LLM-аналізи, 2 виклики агента) — ~$2.5, тобто ~$0.8 на тест з аналізом;
  `--no-iteration-analysis` здешевлює, але агент тоді не бачить діагнозу аналізу.

## Перевірка без Unreal

`python -m unittest discover -s tests` у `flight_lab` — покроковий режим, адаптер візуальної навігації, цикл
покращення й серії на імітації рушія.

Мок-симулятор (4 ZMQ-канали) легко написати на ~100 рядках Python; стенд проганявся
на такому моку наскрізно: `start: auto` і `start: wait`, зупинка зі стенда (`time_limit`) і
з «Unreal» (`session_end`), приклад `waypoints_gps` з `use_truth: false` і `extra_sources`,
`uavlab analyze --no-llm`.

## Типові проблеми

| Симптом | Причина / рішення |
|---------|-------------------|
| `Unreal не відповідає на канал керування сесією` | PIE/гра не запущена, або порт 5557 зайнятий іншим екземпляром PIE (лог `TestSessionSubsystem: ZMQ bind failed`). Або `start: wait` — режим сумісності без маніфесту |
| `автопілот не активний` у відповіді START | режим без автопілота (`Free`, `PlaybackAndTrack`…) — використовуйте `AutoTrack` / `PlaybackAndAutoTrack` |
| `telemetry_lost` одразу після старту | на літаку немає `USensorBusComponent` (додається в Blueprint) або `SensorsMode = Target` у режимі без цілі |
| порожній `truth.csv` | `bEnableSensorFlightTruth = false` або літак без тегу `AutoTracker` при `SensorsMode = None` |
| LLM-аналіз не вдався | немає `ANTHROPIC_API_KEY` / пакета `anthropic`; повторіть `uavlab analyze sessions/<id>` |

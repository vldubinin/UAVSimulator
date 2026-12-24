# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

**Вся комунікація з користувачем має вестися українською мовою.** Це стосується всіх повідомлень, пояснень і відповідей у чаті — незалежно від мови, якою написаний код чи коментарі в ньому.

## Project Overview

Unreal Engine 5.7 UAV (Unmanned Aerial Vehicle) flight dynamics simulator. Written in C++ with a custom aerodynamics engine, computer vision pipeline (OpenCV), geospatial mapping (Cesium), a ZeroMQ sensor telemetry bus, ML training-data generators, and integration with external aerodynamic analysis tools (XFoil, SU2, OpenVSP).

**Розширена документація — у `Docs/`** (індекс: `Docs/README.md`). Вона детально
описує кожен модуль, компонент, формат ZMQ-повідомлення та взаємодію підсистем;
цей файл — стислий вступ. Тримати їх узгодженими.

## Build System

**Build via Visual Studio:**
- Open `UAVSimulator.sln`
- Build target: `UAVSimulator` / `Win64` / `Development Editor`

**Or via Unreal Editor:**
- Right-click `UAVSimulator.uproject` → Generate Visual Studio project files
- Then build from VS or use Unreal's Live Coding (Ctrl+Alt+F11)

**Module dependencies** (defined in `Source/UAVSimulator/UAVSimulator.Build.cs`):
- Public: Core, CoreUObject, Engine, InputCore, AirfoilImporter, RenderCore, RHI, OpenCVHelper, OpenCV, Niagara, UMG, ZeroMQ, ImageWrapper, Json
- Private: AssetTools, UnrealEd, PythonScriptPlugin, CesiumRuntime, Slate, SlateCore
- Code optimization is intentionally disabled (`OptimizeCode = CodeOptimization.Never`)

**Active plugins:** PythonScriptPlugin, EditorScriptingUtilities, RawInput, OpenCV, CesiumForUnreal, VisualStudioTools, custom `AirfoilImporter`, custom `Unreal5ZeroMQ` (`Plugins/Unreal5ZeroMQ`)

## Architecture

### Main Actor: AAirplane

`AAirplane` (`Actor/Airplane.h/cpp`) is the sole aircraft pawn. `PhysicalAirplane` has been deleted — do not reference it. The actor owns these CDO components:

- **`UFlightDynamicsComponent`** — all aerodynamics, physics forces, vortex wake, engine thrust
- **`UAttitudeControlComponent`** — ZMQ autopilot; also an `IPilotInputSource` (tier 100), see *Pilot Input*
- **`UPilotInputComponent`** — coordinator for all control input; the sole writer to `UFlightDynamicsComponent`'s control API, see *Pilot Input*
- **`UKeyboardPilotInputComponent`** / **`UGamepadPilotInputComponent`** — `IPilotInputSource` implementations (tier 0)
- **`UFlightTruthComponent`** — ground-truth sensor (`flight_truth`) for the flight-test bench, see *Flight Test Lab*

`UUAVCameraComponent` (onboard OpenCV camera) is *not* a CDO — it is created lazily in `RefreshConfigurations()` when the camera is enabled; it is a `UActorComponent`, not a `USceneComponent`, so it has no transform and cannot be attached to a scene hierarchy. `AAirplane::GetCameraOutputTexture()` exposes `UUAVCameraComponent::OutputTexture` for UI/sensor consumers.

Sensor components, `USensorBusComponent`, `UAeroVisualizerComponent`, the aerodynamic-surface hierarchy and `UKeyPointComponent` are *not* CDOs — they are added on the Blueprint subclass (e.g. `Content/Airplanes/Cessna_172`).

`AAirplane::CalibrationSettings` (`FAircraftCalibrationSettings`) — if `ExpectedWingSpanMeters > 0`, `BeginPlay` uniformly rescales the actor so the raw "design" wingspan (`UFlightDynamicsComponent::GetDesignWingSpanCm`) matches it; if `bApplyExpectedCenterOfMass`, `ApplyCenterOfMassCalibration()` then sets the mesh `COMNudge` so the physical CoM lands on `ExpectedCenterOfMass` (design-local cm). `TelemetryWidgetClass` (a `UAirplaneTelemetryWidget`) is instantiated only on the locally-controlled pawn; `CameraWidgetClass` when the camera is active for this role.

Runtime reconfiguration is split in two: `RefreshConfigurations()` (Niagara + camera + widgets, driven by `UUAVSimulationSubsystem::OnVisualSettingsChanged` / `OnCameraSettingsChanged`) and `RefreshSensorSettings()` (per-sensor `bSensorEnabled`, driven by `OnSensorSettingsChanged`). Role is resolved from actor tags `Player` / `Target` / `AutoTracker` against `EOnboardTargetMode` — `Drone` covers `Player` **and** `AutoTracker`.

### Pilot Input

All control input flows through one interface, mirroring the *Sensor Bus* pattern:

- **`IPilotInputSource`** (`Interfaces/PilotInputSource.h`) — the contract: `GetInputSourceId()`, `GetInputSourcePriority()`, `BindInput(UInputComponent*)`, `GetPilotCommand(FPilotCommand&)`, plus a `bInputSourceEnabled` gate. Modelled on `IUAVSensorInterface`.
- **`FPilotCommand`** (`Structure/PilotCommand.h`) — per-frame normalized intent: `Roll/Pitch/Yaw` [-1,1], `ThrottleRate` [-1,1] (incremental), `ThrottleAbsolute` (>=0 ⇒ source sets throttle directly), `bHasInput`.
- **`UPilotInputComponent`** (`Components/PilotInputComponent.h`) — the coordinator. Auto-discovers all `IPilotInputSource` components on the owner (or an explicit `InputSources` list), and each tick: collects commands from *enabled sources whose `bHasInput` is true*, keeps only the **highest active priority tier**, **sums** its axes with `clamp[-1,1]`, then is the **sole caller** of `UFlightDynamicsComponent::UpdateAileron/Elevator/Rudder/ThrottleControl`. Owns the throttle accumulator `Throttle01` (`ThrottleModel`/`ThrottleRampRate`). `bInvertPitch` (default true, aviation-standard) is applied **only to the human tier** (priority 0), never to autopilot. Gated by `ShouldDrive()` — locally-controlled `APawn` with a `UFlightDynamicsComponent`.
- **Sources**: `UKeyboardPilotInputComponent` (tier 0, binds `Kbd{Roll,Pitch,Yaw,Throttle}`, straight passthrough), `UGamepadPilotInputComponent` (tier 0, binds `Pad{Roll,Pitch,Yaw,Throttle}`, per-axis deadzone→expo→sensitivity), `UAttitudeControlComponent` (tier 100, ZMQ; exclusive whenever `ActivateAutopilot()` has run — its PID output is cached in `ComputeCommands()` and returned via `GetPilotCommand()`; it no longer writes the API itself).
- **Tick order** (per frame, set via prerequisites in `AAirplane::BeginPlay`): `AAirplane::Tick` → `UAttitudeControlComponent` (compute only) → `UPilotInputComponent` (combine + write) → `UFlightDynamicsComponent` (consume). Needed because `UFlightDynamicsComponent` zeroes `ControlState` at the end of its own tick (`FlightDynamicsComponent.cpp`).
- **Gamepad — RC Mode 2** (8BitDo SN30 Pro+ must be in **XInput** mode: hold START+X on power-on):

  | Axis | Keyboard | Gamepad (XInput) |
  |------|----------|------------------|
  | Roll | `A` / `D` | right stick X (`Gamepad_RightX`) |
  | Pitch | `Down` / `Up` | right stick Y (`Gamepad_RightY`) |
  | Yaw | `Left` / `Right` | left stick X (`Gamepad_LeftX`) |
  | Throttle (incremental) | `S` / `W` | left stick Y (`Gamepad_LeftY`) |

  Legacy input only — no EnhancedInput, no RawInput device config (`Config/DefaultInput.ini` axis names `Kbd*` / `Pad*`). `Gamepad_Special_Right` (Start) also opens the menu.

### Aerodynamic Surface Hierarchy

```
AAirplane (APawn)
└── UAerodynamicSurfaceSC[]          # wings, tail surfaces (USceneComponent)
    └── USubAerodynamicSurfaceSC[]   # span-wise segments
        └── UControlSurfaceSC        # ailerons, elevators, rudders
```

Each `USubAerodynamicSurfaceSC` reads its airfoil polar from a DataTable, computes AoA from the local airflow vector, looks up CL/CD, and applies force+torque via `FAerodynamicForce` (moment = `r × F` about the CoM). The profile's own Cm is **off by default** (`UAerodynamicSurfaceSC::bApplyProfilePitchingMoment`): the VSPAERO polars store `CMytot` about the leading edge, which already contains the lift moment, so using it raw double-counts it. When enabled, Cm is transferred to the CoP (`ProfileMomentReferencePercent`) and applied as `−Right · M` (in Unreal physics a torque along `+Right` pitches the nose **down**). Control surfaces (`EFlapType`: Aileron, Elevator, Rudder) can be deflected by pilot input.

**Actuator dynamics** — `UControlSurfaceSC` owns an `FActuatorDynamics` (`Entity/ActuatorDynamics.h`): `RateLimitedOnly` (default) / `FirstOrderLag` / `CriticallyDampedSecondOrder`. `USubAerodynamicSurfaceSC::CalculateForcesOnSubSurface` passes the *commanded* flap angle through `UControlSurfaceSC::Move(angle, DeltaTime)` and uses the returned **actual (lagged)** angle to look up the polar — so actuator lag affects the flight physics, not just the visual deflection.

**Vortex wake** is owned entirely by `UFlightDynamicsComponent`, not by the sub-surfaces (the old `CurrentWorldCoP` / `CurrentGamma` / `GetSubSurfacePositions()` / `GetAllVortexPositions()` API is gone). Each tick, per surface, it computes `Γ = F / (ρ · V · b)` (inverse Kutta-Joukowski), builds an elliptic span-wise circulation distribution, applies **induced-drag force** at each segment (`F = ρ · Γ · (dl × V_induced)`, where `V_induced` is a Biot-Savart sum over all wake lines — `GetInducedVelocity()`), and appends `FBoundVortex` / `FTrailingVortexNode` entries. Downstream consumers read `GetVortexWakeLines()` (flat `TArray<TArray<FTrailingVortexNode>>`), `GetLeftWingtipWorldPosition()`, `GetRightWingtipWorldPosition()`. See `Docs/02-FlightDynamics.md`.

### Actor Initialization

`AAirplane` initializes in two stages:
- **`OnConstruction`** (runs in-editor on placement or transform change): calls `FlightDynamics->UpdateEditorVisualization(Mesh)` to refresh in-editor surface overlays.
- **`BeginPlay`** (runtime, physics active): applies `CalibrationSettings` rescale, wires the per-frame tick order via prerequisites, subscribes to `UUAVSimulationSubsystem::OnVisualSettingsChanged` + `OnCameraSettingsChanged` (→ `RefreshConfigurations()`) and `OnSensorSettingsChanged` (→ `RefreshSensorSettings()`), then calls both once.

`AAirplane::RefreshConfigurations()` resolves the airplane's role from actor tags, then: toggles Niagara on each `UAerodynamicSurfaceSC` (`SetNiagaraActive()`); lazily creates + toggles `UUAVCameraComponent` (`SetCameraProcessingEnabled()`) against `Subsystem->OnboardCameraMode`; creates/destroys `CameraWidget` and `TelemetryWidget`. `RefreshSensorSettings()` sets `bSensorEnabled` on every sensor component against `Subsystem->SensorsMode` + the per-type flag. `RefreshConfigurations()` is also called from `PossessedBy()` (deferred possession).

Code that reads velocity or angular velocity must run in `BeginPlay` or later.

### FlightDynamicsComponent Public API

Getters backed by `UUAVPhysicsStateComponent` (updated at the top of each tick):
- `GetAirspeed()` / `GetAirspeedKmh()` — speed in m/s / km/h
- `GetAngleOfAttack()` — body-level AoA in degrees (velocity vs. actor forward)
- `GetLeftWingtipWorldPosition()` / `GetRightWingtipWorldPosition()` — world-space wingtip positions
- `GetVortexWakeLines()` — `const TArray<TArray<FTrailingVortexNode>>&`, the shed trailing-vortex wake (consumed by `UAeroVisualizerComponent`)
- `CurrentThrottle` (actual throttle after engine spool-up) / `CurrentThrustN` (actual engine thrust, N; `0` until the engine spools past 0.01) — read via `AAirplane::GetThrottle01()` / `GetThrustN()` for the HUD
- `GetControlState()` — current `FControlInputState`
- `GetDesignWingSpanCm()` — raw `|Offset.Y|` sum over the **main wing's** `SurfaceForm` (surface with the largest raw span — `GetComponents` order is not guaranteed, so never assume `Surfaces[0]`), **before** actor scale (used for `CalibrationSettings` auto-rescale)

(`UUAVPhysicsStateComponent` itself exposes `GetLinearVelocity` / `GetAngularVelocity` / `GetCenterOfMass` / `GetAirflowDirection`.)

These are only valid after `UFlightDynamicsComponent` has ticked in the current frame. Any component that reads them must call `AddTickPrerequisiteComponent(DynamicsComp)` in `BeginPlay`. `UpdateAileronControl/UpdateElevatorControl/UpdateRudderControl/UpdateThrottleControl` are written by exactly one component — `UPilotInputComponent` (see *Pilot Input*), which aggregates keyboard, gamepad, and the ZMQ autopilot and is a tick prerequisite of `UFlightDynamicsComponent`.

### VFX Architecture

**Activation control** is driven by `UUAVSimulationSubsystem` (a `UWorldSubsystem`) via three multicast delegates, each with a matching GameMode push method and a matching `AAirplane` refresh:
| Delegate | GameMode push | Subsystem fields | `AAirplane` handler |
|----------|---------------|------------------|---------------------|
| `OnVisualSettingsChanged` | `UpdateVisualSettings()` | `bEnableVisualsForPlayer/Target` | `RefreshConfigurations()` → `UAerodynamicSurfaceSC::SetNiagaraActive` |
| `OnCameraSettingsChanged` | `UpdateCameraSettings()` | `OnboardCameraMode` | `RefreshConfigurations()` → `UUAVCameraComponent::SetCameraProcessingEnabled` |
| `OnSensorSettingsChanged` | `UpdateSensorSettings()` | `SensorsMode` + 12 `bEnableSensor*` | `RefreshSensorSettings()` → per-sensor `bSensorEnabled` |
All three are pushed *after* all actors are spawned and possessed (`StartSimulation()`), so every airplane's `BeginPlay` has already subscribed.

**`UAeroVisualizerComponent`** (`SceneComponent/AeroVisualizer/AeroVisualizerComponent.h/cpp`) — `USceneComponent`, ticks in `TG_PostPhysics` with a prerequisite on `UFlightDynamicsComponent`:
1. **`BeginPlay`** — for each `UAerodynamicSurfaceSC` whose name contains `Wing` or `TailHorizontal`, spawns a `UNiagaraComponent` (`FlowVisualizerSystem`, `bAutoActivate = false`), sets `SurfaceSpan` / `ProbeHeight` float params from the surface's span.
2. **`TickComponent`** → `UpdateNiagaraWakeData()`: flattens `GetVortexWakeLines()` into `TArray<FVector> WakePositions` + `TArray<float> WakeGammas` (with an end-of-line sentinel node per line), pushed via `UNiagaraDataInterfaceArrayFunctionLibrary::SetNiagaraArrayVector/Float`.

All Niagara effects (`NS_VLMFlow` wake, `NS_Rain`, `NS_StreetLights`: purpose, User Parameter contracts, how they work, manual asset setup incl. the Biot-Savart Custom HLSL, pitfalls) — `Docs/12-Niagara.md`.

### Simulator Modes (AUAVSimulatorGameModeBase)

`GameMode::BeginPlay` only pushes config to the subsystem — **it spawns nothing**. Actors are spawned by `StartSimulation()` (BlueprintCallable, called from the menu's Start button); `StopSimulation()` destroys every `AAirplane` (each `CleanupWidgets()` first) and is called by `AUAVSimulatorPlayerController::OnQPressed` (Q / gamepad Start).

`ESimulatorMode` (`Entity/SimulatorMode.h`) controls `StartSimulation()` spawn behavior. `PlayerStart` gives the spawn transform; actors are `SpawnActorDeferred` + role tag + `FinishSpawning`:

| Mode | Spawns | Tags | Notes |
|------|--------|------|-------|
| `RecordTarget` | 1× `TrackerAirplaneClass` | `Player` | dynamic `UFlightRecorderComponent` + `StartRecording()`; sensor bus stays silent (`IsEnabledSensors` → false) |
| `PlaybackAndTrack` | target + tracker | target `Target`, tracker `Player` | target gets `UFlightPlaybackComponent` (offset `InitialRotation.Vector() * TargetSpawnOffsetDistance`); PC possesses tracker |
| `PlaybackAndAutoTrack` | target + tracker | target `Target`, tracker `AutoTracker` | as above + `tracker.AttitudeControl->CommandEndpoint = AttitudeCommandEndpoint; ActivateAutopilot()` |
| `AutoTrack` | tracker only at `PlayerStart` | `AutoTracker` | no target, no playback; autopilot activated (ZMQ attitude targets from outside); PC possesses |
| `Playback` | target only | `Target` | `UFlightPlaybackComponent`, no offset; PC possesses nobody |
| `Free` | 1× `TrackerAirplaneClass` | `Player` | free manual flight; PC possesses |

After spawning, `StartSimulation()` calls `UpdateCameraSettings()` + `UpdateVisualSettings()` + `UpdateSensorSettings()` so every airplane's `BeginPlay` has already subscribed before the first broadcast.

### Playback Subsystem

`UFlightPlaybackComponent::StartPlayback()` loads the scenario, enables its own tick, and disables competing systems on the target airplane in this order:
1. `UStaticMeshComponent::SetSimulatePhysics(false)` — stops the physics solver from fighting playback transforms
2. `UFlightDynamicsComponent::SetComponentTickEnabled(false)` + `SetActive(false)` — silences force application (this also stops the `UUAVPhysicsStateComponent` subobject, which ticks from within it)

`TickComponent` finds the bracketing recorded `FFlightFrame` pair for `CurrentPlaybackTime` and interpolates: `FMath::Lerp` for position, `FQuat::Slerp` for rotation, `+ PlaybackOffset`. Past `TotalFlightDuration` it snaps to the last frame and disables its tick.

### Physics State Cache

`UUAVPhysicsStateComponent` caches `LinearVelocity`, `AngularVelocity`, `CenterOfMassInWorld`, and `AirflowDirection` each tick. Call `Update()` once per tick before reading any getter. It is a subobject of `UFlightDynamicsComponent` and is updated at the top of its `TickComponent`.

### Force Calculation Pattern

`FAerodynamicForce` holds `PositionalForce` (lift + drag) and `RotationalForce` (torque + r × F). Dynamic pressure = `0.5 * ρ * V²`. Forces are computed in Newtons and converted to Unreal internal units (`kg·cm/s²`) via `NewtonsToKiloCentimeter` before being applied to the mesh.

### Sensor Bus (ZeroMQ telemetry)

A parallel, opt-in sensor system publishes UAV telemetry over ZeroMQ for external consumers (e.g. ground-control / ML tooling), independent of the aerodynamics/VFX systems above.

- **`IUAVSensorInterface`** (`Interfaces/UAVSensorInterface.h`) — the contract any sensor component implements: `GetSensorTopic()`, `GetLatestFrame(FSensorFrame&)`, plus a `bSensorEnabled` gate.
- **`FSensorFrame`** (`Structure/SensorFrame.h`) — wire struct: `Topic` (FString), `Payload` (`TArray<uint8>`, pre-serialized JSON/bytes), `Timestamp` (double).
- **`USensorBusComponent`** (`Components/SensorBusComponent.h`) — auto-discovers all `IUAVSensorInterface` components on its owning actor (or an explicit list), polls each at `BusRate` Hz, and publishes one ZMQ PUB multipart message (JSON envelope + N raw payload parts) on `Endpoint` (default `tcp://*:5555`).
- **Concrete sensors** (topic in parentheses): `AltimeterComponent` (`altimeter`, actor Z), `AttitudeIndicatorComponent` (`attitude_indicator`, roll/pitch/yaw + world-axis rates), `ImuComponent` (`imu`, gyro + accelerometer in aircraft axes), `CameraAltitudeComponent` (`camera_altitude`) / `CameraInclinationComponent` (`camera_inclination`) — read the camera `USceneCaptureComponent2D` transform, `LidarComponent` (`lidar`, spherical raycast sweep via `SensorUtilityLibrary::FindActors`), `BBoxDetectionComponent` (`bbox`) / `KeyPointDetectionComponent` (`keypoints`) — same ray-sweep, project OBB / `UKeyPointComponent` positions to screen space, `DronePositionComponent` (`drone_position`, world metres) / `GeoPositionDroneComponent` (`drone_geo_position`, lat/long/alt via `ACesiumGeoreference`), `CesiumSurroundingsScannerComponent` (`cesium_objects`) / `CustomSurroundingsScannerComponent` (`custom_objects`) — camera-FOV sweeps that project world objects onto the camera frame (see `Docs/05-SurroundingsScanners.md`), `CameraFrameComponent` (`camera`) / `SegmentationMaskCameraComponent` (`segmentation_mask`) — thin adapters over `UUAVCameraComponent`'s JPEG streams. Payload formats: `Docs/04-SensorBus.md`.
- **`AttitudeControlComponent`** is the inverse direction: a ZMQ PULL receiver on `CommandEndpoint` (default `tcp://*:5556`) that parses `SET_ATTITUDE_TARGET` JSON (`roll`/`pitch` in **radians**, `yaw_rate` rad/s, `thrust` [0,1]) and runs `FPidController` on roll-angle / pitch-angle / yaw-rate (with optional airspeed gain-scheduling). It requires a sibling `UFlightDynamicsComponent`. It does **not** write the control API — its PID output is cached in `ComputeCommands()` and handed to `UPilotInputComponent` via `IPilotInputSource::GetPilotCommand()` (tier 100, exclusive whenever `ActivateAutopilot()` has run, which also does the ZMQ `bind` and enables the tick). See *Pilot Input* and `Docs/03-PilotInput-and-Autopilot.md`.
- **`UKeyPointComponent`** (`SceneComponent/KeyPoint/KeyPointComponent.h`) is a plain `USceneComponent` with a `PointID` FString, hand-placed in Blueprint on the airframe to mark physical landmarks (nose, wingtip, etc.). It is *not* part of the aerodynamic surface hierarchy — it's consumed by `KeyPointDetectionComponent` (runtime) and `DroneKeyPointDatasetActor` (offline export).

`r.CustomDepth=3` (`Config/DefaultEngine.ini`) is enabled to support the segmentation-mask render pipeline.

### Flight Test Lab (virtual flight tests + LLM analysis)

User control algorithms (Python) are tested against the simulator and auto-analysed by Claude. Full doc: `Docs/14-Flight-Test-Lab.md`.

- **`UTestSessionSubsystem`** (`Subsystem/TestSessionSubsystem.h`, `UTickableWorldSubsystem`, Game/PIE only) — ZMQ **REP `tcp://*:5557`** (`PING`/`STATUS`/`GET_MANIFEST`/`START {mode, scenario_slot, pid_overrides}`/`STOP {reason}`/`SET_AUTOPILOT_PID {pid_overrides}`) + **PUB `tcp://*:5558`** (`session_start` with manifest, `session_end {reason: user | bench:<r>}`, `event kind=collision` from each airplane mesh's `OnComponentHit`). Polled with `ZMQ_DONTWAIT` every tick. `AUAVSimulatorGameModeBase::StartSimulation()` (spawn body now in private `StartSimulationImpl()`) calls `NotifySimulationStarted()` after spawning; `StopSimulation()` calls `NotifySimulationStopped()` before destroying airplanes — so menu Start/`Q` and bench START/STOP share one path. `AUAVSimulatorPlayerController::StartSimulationAndHideMenu()` / `StopSimulationAndShowMenu()` (the latter is what `OnQPressed` does).
- **Bench-controlled conditions** (`Subsystem/TestConditionsSubsystem`, all off by default; protocol and config keys in `Docs/14`): `SET_CONDITIONS`/`PREPARE`/`START {conditions}` set time of day, weather, wind, EW zones, start pose, Dryden turbulence (`Util/DrydenTurbulence`, frozen spatial field added in `UUAVSimulationSubsystem::GetWindVelocityAtLocation`) and sensor errors (`Util/SensorErrorModel`, applied inside each sensor component); the menu state is restored after the session. `PREPARE` also preloads Cesium tiles at the start pose. Tracker/target aircraft are selected separately (`Util/AircraftCatalog`); playback uses the recorded class unless `bOverrideRecordedTargetClass`.
- **Lockstep** (`START {lockstep:{latency_s, timeout_s}}`, needs `fixed_step_s`): `UAttitudeControlComponent::WaitForStepDone()` blocks the game thread until the bench acknowledges the last bus packet (`STEP_DONE` + `seq`); commands take effect at `obs_time + latency_s`. `UTestSessionSubsystem::PumpControlWhileWaiting()` keeps REP alive; stopping from inside the wait is deferred to the next tick (`RequestStop`). `UUAVCameraComponent::SetSimTimeCapture(true)` encodes synchronously.
- **Manifest** (`BuildManifest()`): mode, physics substepping, Cesium origin, **all menu `USaveGame` slots** via `FJsonObjectConverter` (hence `JsonUtilities` in Build.cs), applied sensor flags, EW zones / wind vectors, per-aircraft calibration/mass/wingspan/engine params/**full autopilot PIDs**/sensor list.
- **`UFlightTruthComponent`** — CDO on `AAirplane`, topic `flight_truth` via the existing sensor bus; enabled when `UUAVSimulationSubsystem::bEnableSensorFlightTruth && (role active for SensorsMode || AutoTracker)`. Reads `UAttitudeControlComponent`'s new telemetry getters (`GetTarget*`, `GetLast*Cmd`, `GetLastCommandWorldTime`, `GetReceivedCommandCount`, `IsAutopilotActive`) and `UFlightDynamicsComponent::GetMaxStaticThrust/GetEngineSpoolSpeed`.
- **Python bench** `Tools/TestingPlatform/flight_lab` (package `uavlab`, `pip install -e .`): user writes a `uavlab.Controller` subclass (`step(obs) -> Command` in degrees, optional `on_start/is_done/on_stop`, `ctx.log/ctx.event`); `uavlab run algo.py -c test.yaml` (`start: auto|wait`) records `sessions/<id>/` (truth.csv, steps.csv, events.jsonl, manifest, controller source), then `analysis/` computes deterministic metrics + plots and sends them to Claude (`claude-opus-5-5`, structured-output JSON report, server-side `fallbacks: "default"`) → `report.html`. Re-run analysis offline: `uavlab analyze sessions/<id>`. Live map: `uavlab run ... --map` (`uavlab/livemap.py`, tkintermapview in a separate process; aircraft + track, `controller_params.waypoints` with capture circles coloured by `ctx.log("waypoints_reached")`, EW zones, `ctx.map_marker(...)`; OSM tiles need the patched User-Agent; `uavlab/__main__.py` needs its `__main__` guard for multiprocessing spawn; `uavlab improve --map` / `improve.map` shows it on every loop test — the loop always passes `--map-autoclose` (`viz.keep_open: false`) so the window never blocks the next version). Demo scenario for `improve`: `test_configs/waypoints_gps.yaml` deliberately degrades the shared `gps_autopilote/autopilote.py` via `controller_params.autopilote_overrides` (module constants patched by `examples/waypoints_gps.py` at `on_start`, file untouched: `BANK_STEEP_DEG` 50→40, `ALT_PITCH_GAIN_DEG_PER_M` 0.5→0.2) with acceptance `run.sim_duration_s ≤ 85`; reference run 141.5 s (5/6) → 69.4 s (6/6) in 2 iterations, ~$2.5 — see `Docs/14-Flight-Test-Lab.md`.
- **Series** `uavlab series series.yaml` (`uavlab/series.py`): conditions × seeds matrix, resumable, `summary.md`. **Visual navigation** port: `examples/visual_landmarks.py` + `visual_autopilote/landmark_pnp.py`. `improve.method: llm | optuna | hybrid` (`uavlab/improve/tuner.py`). Bench tests: `python -m unittest discover -s tests`.
- **Auto-improve loop** `uavlab improve algo.py -c test.yaml` (`uavlab/improve/`): versioned copies under `improve/<run_id>/vN/`, each run as a separate `uavlab run` process; Claude tool-use agent (`read_file`, `edit_code`, `set_controller_params`, `set_autopilot_pid`, `submit_changes`; gated by `improve.allow`) edits only the new version; a version is kept only if it beats the best on **frozen** acceptance criteria (`acceptance:` thresholds over `metrics.json` paths, or generated once from `objective`). Originals change only via `uavlab apply <run>`. Resumable: state is saved atomically after every step (`improve/<run_id>/state.json` + `run_config.yaml`; version statuses `created → proposed → (approved) → tested → scored`); `uavlab improve --resume <run_dir>` drops versions interrupted mid-agent, re-tests `proposed` ones **without** re-calling the agent, only scores `tested` ones; a test with no session (Unreal unreachable) is an interruption, not a failed version. Time sync: UE simulates at most `min(MaxPhysicsDeltaTime, MaxSubsteps × MaxSubstepDeltaTime)` = 0.0208 s of physics per frame, so at low FPS physics lags world time (~0.22× at 11 FPS) — the bench therefore requests a fixed time step (`simulation.fixed_step_s`, default 0.02 → `START {fixed_step_s}` / `SET_FIXED_STEP` → `FApp::SetUseFixedTimeStep`, restored on stop/deinit), paces `step()` in sim time (`obs.dt`), substitutes sim time for `time.monotonic/time/perf_counter` in the algorithm's modules (`uavlab/simclock.py`), and checks `flight_truth.time.physics_time_ratio` → metric `time_sync.valid` (invalid run = improve interruption, not a failed version). Inner-PID changes go through `autopilot_pid` → `pid_overrides` in `START` / `SET_AUTOPILOT_PID` (runtime only; `FPidController::DisableGainSchedule()` / `GetScheduleMultiplier()`).

### ML Dataset Generation

Tool actors under `DatasetGen/`, driven from the menu's *Synthetic Data* section (`USyntheticDataSectionWidget`, paths persisted in `USyntheticDataSettingsSave`). Not part of the runtime simulation. See `Docs/09-Dataset-Generation.md`.

- **`ADroneDatasetGeneratorActor`** — orbits a `USceneCaptureComponent2D` over an azimuth/elevation sphere, renders with a show-only list (no post-process dependency), OpenCV (Otsu threshold, morph close/open, `approxPolyDP`) to extract a silhouette polygon per frame; writes JSON + optional debug PNGs. **Blocks the editor.**
- **`ADroneKeyPointDatasetActor`** — spawns the drone Blueprint, reads all `UKeyPointComponent` local positions, normalizes to [-1,1], exports JSON with a `scale_cm` factor.
- **`ASceneObjectDatasetActor`** — scans every actor in the world, exports world position + AABB size; skips `AAirplane`, classes in `ExcludedActorClassNames`, and actors with no `UStaticMeshComponent`.
- **`AYoloMarkerDatasetActor`** — map-marker analogue of the silhouette tool: orbits a capture around each marker from a `UCustomSurroundingsScannerComponent`-schema JSON source and writes a YOLO detection dataset (RGB frame + pixel bbox of every visible marker). **Not** a blocking loop — a `Tick` state machine; needs a running (Play) world for Cesium tile streaming. Forces every `ACesium3DTileset` into a seamless (`ForbidHoles`) capture state for the sweep. Aim jitter and the optional camera roll (`bRandomizeCameraRoll`, off by default) are functions of `RandomSeed` + shot index only, so runs with and without roll share viewpoints.

### Simulator Menu UI

`AUAVSimulatorPlayerController` (`UAVSimulatorPlayerController.h/cpp`) creates a `USimulatorMenuWidget` from `MenuWidgetClass` in `BeginPlay` (`GameAndUI` input mode); `Q` / `Gamepad_Special_Right` → `OnQPressed()`: remove camera widgets, `GameMode->StopSimulation()`, show menu on the `Scenario` section.

`USimulatorMenuWidget` (`UI/SimulatorMenuWidget.h/cpp`) is the top-level UMG menu: nav buttons (`BindWidget`) drive a `ContentSwitcher : UWidgetSwitcher`. `EMenuSection` (`Entity/MenuSection.h`): `Scenario`, `Sensors`, `Environment`, `SyntheticData`, `Global` (switcher child order matches). `OpenSection()` fires `OnSectionDeactivated`/`OnSectionActivated` on the panels; `ButtonStartSimulation` → `GameMode->StartSimulation()`. Each panel derives from abstract `USimulatorSectionWidget` (`OnSectionActivated`/`OnSectionDeactivated` `BlueprintNativeEvent`s):

| Section | `USaveGame` slot | Binds to |
|---------|------------------|----------|
| `UScenarioSectionWidget` | `ScenarioSettings` → `UScenarioSettingsSave` | GameMode mode / slot name / offset / camera & sensors `EOnboardTargetMode` |
| `USensorsSectionWidget` | `SensorSettings` → `USensorSettingsSave` | one `UCheckBox` per sensor (four are `OptionalWidget`) |
| `UEnvironmentSectionWidget` | `EnvironmentSettings` → `UEnvironmentSettingsSave` | Cesium `Georeference` / `SunSky` / `Tileset` + fallback sky/sun, stars (`MI_Stars`, procedural 3D-hash starfield in `M_Stars` — jittered in-cell star positions + integer hash to avoid moire circles at high density; see `Docs/13-Environment-Actors.md`) and clouds (`VolumetricCloud` MID) spin boxes, `ARainEffectManager` (`SpinBoxRainIntensity`), `AFogManager` (`SpinBoxFogIntensity` 0–100), `AStreetLightsManager` (`SpinBoxStreetLightsBrightness` 0–100 + `ComboBoxStreetLightsDataSource` Custom/Cesium), `AEnvironmentActorManager` map tool button |
| `USyntheticDataSectionWidget` | `SyntheticDataSettings` → `USyntheticDataSettingsSave` | the four `DatasetGen` actors |
| `UGlobalSectionWidget` | `GlobalSettings` → `UGlobalSettingsSave` | `SensorWarmupFrameCount` (warm-up logic not implemented yet) |

`UDronesSectionWidget` — Blueprint-only content, not in the switcher.

All UMG text in `Content/UI/**` is Ukrainian (technical IDs like `Топік: camera_tp` stay as-is); `ComboBoxString` option strings are added from C++ and are still English.

### Environment Actors (rain, fog, night street lights, EW zones, wind)

Level-placed managers driven by single fields of `UEnvironmentSectionWidget`, independent of `AAirplane` (details: `Docs/13-Environment-Actors.md`):
- **`AStreetLightsManager`** (`Actor/StreetLightsManager.h/.cpp`) — night street lights on the Cesium surface. No detection of its own: `Scan()` (every tick) reads scanner results from every `AAirplane`, chosen by `EStreetLightsDataSource` (`Entity/StreetLightsDataSource.h`, `SetDataSource()` — switching clears all tracked lights): **`Custom`** (default) → `UCustomSurroundingsScannerComponent::LatestScanResults` (ground-snapped `BBoxCornersWorldMeters` footprint; component is lazily added if the airplane has none); **`Cesium`** → `UCesiumSurroundingsScannerComponent::LatestScanResults` (only an already-present one — needs the onboard camera; metadata has no outline, so a **random-size rectangle** — `CesiumFootprintMin/MaxSizeMeters`, random yaw, seeded by `ObjectID` hash — is built around `HitLocationMeters`). `BuildLightsForObject()` reorders the 4 corners to the min-perimeter cycle (the scanner's `x_min→x_max→y_min→y_max` order can self-intersect → "bow-tie"), then places lights along the perimeter every `LightSpacingMeters` at `LightHeightMeters`. Tracked in `TrackedBuildingsMap` keyed by `ObjectID`; removal only if `MaxTrackingDistanceMeters > 0` (default 0 = never — every add/remove resets Niagara and lights blink). Rendering: one `UNiagaraComponent` (`NS_StreetLights`, GPU burst: `User.LightPositions` array + `User.TargetSpawnCount` + `User.Brightness`, particle lifetime 86400 s); `RebuildNiagaraArrays()` (throttled by `MinRebuildIntervalSeconds`) pushes the array, calls `Activate(true)`, and sets `SetSystemFixedBounds()` around all lights + `SetAllowScalability(false)` — without fixed bounds a GPU system is culled by a ±100 cm box around the actor even when lights are on screen. `SetBrightness()` 0–100 (`0` = off).
- **`ATimeOfDayManager`** (`Actor/TimeOfDayManager.h/.cpp`) — автоматичний плин часу доби: щотіку додає `DeltaTime × TimeSpeed / 3600` год до `ACesiumSunSky::SolarTime` (throttled `UpdateSun()` раз на `UpdateInterval`), розсилає `OnSolarTimeAdvanced`, на який підписаний `UEnvironmentSectionWidget` (оновлює `SpinBoxSolarTime` + місяць/зорі). `TimeSpeed` — у разів від реального (дефолт 60, `0` = стоїть), `SpinBoxTimeSpeed` (`OptionalWidget`), `UEnvironmentSettingsSave::TimeSpeed`. Дату не чіпає.
- **`AFogManager`** (`Actor/FogManager.h/.cpp`) — туман одним параметром `FogIntensity` [0,100] (`SetFogIntensity`; `0` = вимкнено, `100` = максимум, `SpinBoxFogIntensity` `OptionalWidget`, `UEnvironmentSettingsSave::FogIntensity`). Керує штатним `AExponentialHeightFog` (бере наявний у рівні або спавнить), тож туман видно і в бортовій камері; `FogDensity = MaxFogDensity × (I/100)²`. Лениво спавниться `GetFogManager()`.
- `ARainEffectManager` (`SetRainIntensity`), `AEnvironmentActorManager` → `AEWZoneActor` / `AWindActor` (see `Docs/13-Environment-Actors.md`).

HUD widgets (on the flown pawn only): `UAirplaneTelemetryWidget` (`SetAirplane()`; `NativeTick` formats the `BindWidgetOptional` `TextBlock`s `SpeedValueText` / `AltitudeValueText` / `ThrottleValueText` / `ThrustValueText` / `PitchValueText` / `RollValueText` of `WBP_AirplaneTelemetry` — km/h, m, %, N, °; altitude is the `ACesiumGeoreference` geodetic height; the widget names must not be duplicated as plain C++ `UPROPERTY`s or the UMG compiler fails), `UCameraViewWidget` (`SetAirplane()`; texture bound to `GetCameraOutputTexture()` in the UMG Blueprint).

### Aerodynamic Data Pipeline

**XFoil path** (fast, 2D panel method):
1. Design aircraft geometry in **OpenVSP** (`Tools/OpenVSP/`)
2. Generate polars with **XFoil** (`Tools/XFoil/`) via `AerodynamicPhysicalCalculationUtil::CalculatePolar`
3. Extrapolate to 360° AoA using **`Tools/Airfoil/airfoil.py`** (Viterna method via `airfoilprep`)

**SU2 path** (higher-fidelity CFD, primary for production polars):
1. Run `AerodynamicPhysicalCalculationUtil::RunSU2Calculation` from Unreal (calls `Tools/SU2/execute_su2_calculation.py` via PythonScriptPlugin)
2. `sweep.py` runs a full flap-angle polar sweep using SU2-v8.4.0; results cached in `Tools/SU2/logs/`
3. `su2_unreal_import.py` creates DataTable assets under `/Game/` automatically
4. Asset naming: dots in floats become dashes — e.g. `/Game/WingProfile/NACA_0009/DT_naca0009_0-75_-40-0_40-0`

**Common final step:** Import `.dat` files into Unreal via the custom **AirfoilImporter** plugin → becomes a `DataTable` of `FAerodynamicProfileRow` (CL/CD/Cm curves keyed by flap angle)

### Computer Vision
`UUAVCameraComponent` (in `Components/`) manages the onboard camera: owns `USceneCaptureComponent2D` (640×480, B8G8R8A8), runs OpenCV processing each frame (flip + text overlay), exposes `UTexture2D* OutputTexture` plus a `MaskRenderTarget`/`MaskPostProcessMaterial` pair for segmentation output. It is a `UActorComponent`, not a `USceneComponent` — it has no transform and cannot be placed in the scene hierarchy. `CameraFrameComponent` and `SegmentationMaskCameraComponent` wrap it to publish onto the sensor bus.

### Utility Class Responsibilities

| Class | Role |
|-------|------|
| `AerodynamicPhysicsLibrary` | Stateless aerodynamics math (BlueprintFunctionLibrary): AoA, lift, drag, torque, unit conversions |
| `AerodynamicPhysicalCalculationUtil` | Orchestrates polar generation: dispatches to XFoil (`CalculatePolar`) or SU2 (`RunSU2Calculation`) |
| `AerodynamicProfileLookup` | DataTable row lookup; row naming convention: `FLAP_{angle}_Deg` |
| `AerodynamicToolRunner` | Low-level I/O + external process execution (Python/XFoil/OpenVSP), polar file parsing |
| `AerodynamicUtil` | Airfoil geometry utilities: chord finding, profile scaling/normalization, 2D→3D conversion |
| `ControlInputMapper` | Maps normalized input [-1,1] to flap deflection angles; resolves per-`EFlapType` with mirror support |
| `CoordinateTransformUtil` | Local-to-world coordinate conversion for positions and `FChord` objects |
| `AerodynamicDebugRenderer` | Viewport visualizations: surface outlines, splines, flap hinges, force arrows, labels |
| `SensorUtilityLibrary` | Ray-sweep actor detection (`FindActors`) shared by Lidar/BBox/KeyPoint detection sensors |
| `TextUtil` | `RemoveAfterSymbol` strips the last occurrence of a delimiter and everything after it |

### Key Files

| File | Role |
|------|------|
| `Actor/Airplane.h/cpp` | Main aircraft pawn; owns `FlightDynamicsComponent`, `AttitudeControlComponent`, `PilotInputComponent` + keyboard/gamepad sources; `SetupPlayerInputComponent` fans out `BindInput` to every `IPilotInputSource`; `RefreshConfigurations()` / `RefreshSensorSettings()` toggle VFX / camera / sensors per role |
| `Components/FlightDynamicsComponent.h/cpp` | All aerodynamics, physics forces, vortex wake |
| `SceneComponent/AeroVisualizer/AeroVisualizerComponent.h/cpp` | Niagara wake-vortex VFX: spawns in BeginPlay, pushes wingtip position + AoA each tick |
| `Subsystem/UAVSimulationSubsystem.h/cpp` | World subsystem; holds VFX enable flags, broadcasts `OnVisualSettingsChanged` |
| `Components/UAVPhysicsStateComponent.h/cpp` | Per-tick physics state cache; call `Update()` before reading |
| `Components/FlightPlaybackComponent.h/cpp` | Interpolated playback of recorded `FFlightFrame` data; disables physics/dynamics on owner |
| `Components/FlightRecorderComponent.h/cpp` | Records flight frames to `UFlightScenarioSave` save game |
| `Components/UAVCameraComponent.h/cpp` | Onboard camera + OpenCV processing (`UActorComponent`, no scene transform) |
| `Components/SensorBusComponent.h` | Discovers `IUAVSensorInterface` components on the owner and publishes `FSensorFrame`s over ZMQ PUB |
| `Subsystem/TestSessionSubsystem.h/cpp` | Flight-test session bridge: REP :5557 (START/STOP/GET_MANIFEST/STATUS/PING), PUB :5558 (session_start/session_end/collision), scenario manifest builder |
| `Components/FlightTruthComponent.h/cpp` | Sensor `flight_truth`: ground truth + autopilot setpoint/PID output/command age + wind/EW for the flight-test bench |
| `Tools/TestingPlatform/flight_lab/` | Python package `uavlab`: test bench (`bench.py`), algorithm contract (`controller.py`), session recorder, metrics/plots/Claude analysis (`analysis/`), examples + test configs |
| `Components/AttitudeControlComponent.h/cpp` | ZMQ PULL command receiver (`tcp://*:5556`); `FPidController` per axis; `IPilotInputSource` tier 100 (feeds `UPilotInputComponent`, no longer writes the API directly) |
| `Entity/PidController.h/cpp` | `FPidController` USTRUCT — anti-windup, derivative filter, angular-error unwrap, gain-scheduling curve; used by `UAttitudeControlComponent` |
| `Entity/ActuatorDynamics.h/cpp` | `FActuatorDynamics` USTRUCT — control-surface transient (rate limit / first-order lag / 2nd-order); owned by `UControlSurfaceSC` |
| `Structure/AircraftCalibrationSettings.h` | `FAircraftCalibrationSettings` — `ExpectedWingSpanMeters` auto-rescale, applied in `AAirplane::BeginPlay` |
| `Components/GeoPositionDroneComponent.h/cpp` | Sensor: aircraft lat/long/alt via `ACesiumGeoreference` (`drone_geo_position`) |
| `Components/AttitudeIndicatorComponent.h/cpp` | Sensor: roll/pitch/yaw + body angular rates (`attitude_indicator`) |
| `Actor/FogManager.h/cpp` | Fog: `FogIntensity` 0–100 drives an `AExponentialHeightFog` (found in level or spawned); `SetFogIntensity()` |
| `Actor/StreetLightsManager.h/cpp` · `Entity/StreetLightsDataSource.h` · `Structure/StreetLightBuilding.h` | Night street lights: scanner-fed (Custom/Cesium data source), one Niagara component, `SetBrightness()` 0–100 |
| `Components/CesiumSurroundingsScannerComponent.h/cpp` | Sensor: camera-FOV sphere sweep over Cesium 3D Tiles, reads feature metadata, persistent `ObjectStorage`, projects onto camera frame (`cesium_objects`) |
| `Components/CustomSurroundingsScannerComponent.h/cpp` | Sensor: objects from a JSON list, snapped to the Cesium tile surface, projected onto the camera frame (`custom_objects`); both surroundings scanners have a `bDrawRayDebug` toggle for their yellow debug rays (`RayDebugColor`), separate from `bDrawScanArea` / `bDebugGroundTrace` |
| `Interfaces/UAVSensorInterface.h` | Contract implemented by all sensor components (Altimeter, Lidar, BBox/KeyPoint detection, camera adapters, etc.) |
| `Interfaces/PilotInputSource.h` + `Structure/PilotCommand.h` | `IPilotInputSource` contract + `FPilotCommand` frame — control-input analogue of `IUAVSensorInterface`/`FSensorFrame` |
| `Components/PilotInputComponent.h/cpp` | Coordinator: discovers `IPilotInputSource` components, combines by priority tier (sum+clamp), sole writer of `FlightDynamicsComponent`'s control API; owns throttle accumulator |
| `Components/KeyboardPilotInputComponent.h/cpp` · `Components/GamepadPilotInputComponent.h/cpp` | `IPilotInputSource` tier 0: keyboard (`Kbd*` axes, passthrough) / gamepad (`Pad*` axes, deadzone+expo+sensitivity; RC Mode 2; SN30 Pro+ XInput) |
| `DatasetGen/DroneDatasetGeneratorActor.h/cpp` | Editor tool: orbit-capture + OpenCV silhouette extraction for ML bounding-shape datasets |
| `DatasetGen/DroneKeyPointDatasetActor.h/cpp` | Editor tool: exports normalized `UKeyPointComponent` positions for ML keypoint datasets |
| `DatasetGen/SceneObjectDatasetActor.h/cpp` | Tool: exports world position + AABB of every scene actor (excludes `AAirplane`, mesh-less actors) |
| `DatasetGen/YoloMarkerDatasetActor.h/cpp` | Tool: `Tick` state machine, orbits a capture around each map marker, writes a YOLO detection dataset; forces `ForbidHoles` on Cesium tilesets for the sweep |
| `UAVSimulatorPlayerController.h/cpp` | Owns `USimulatorMenuWidget`; `Q` / gamepad Start → `StopSimulation()` + open menu |
| `UI/AirplaneTelemetryWidget.h/cpp` | HUD readout: `SetAirplane()`; `NativeTick` fills speed / altitude (Georeference) / throttle / thrust / pitch / roll text blocks; `BlueprintPure` getters for each |
| `UI/Sections/*SectionWidget.h/cpp` | Menu panels (`Scenario`/`Sensors`/`Environment`/`SyntheticData`/`Global`), each persisting to its own `USaveGame` slot; base class `USimulatorSectionWidget` |
| `Save/*SettingsSave.h` · `Save/GlobalSettingsSave.h` | `USaveGame` classes for menu-section persistence |
| `UI/SimulatorMenuWidget.h/cpp` | Top-level UMG menu; switches between `Scenario`/`Sensors`/`Environment`/`SyntheticData`/`Global` section widgets |
| `SceneComponent/AerodynamicSurface/AerodynamicSurfaceSC.h/cpp` | Per-surface force aggregation; builds and owns `USubAerodynamicSurfaceSC` children |
| `SceneComponent/SubAerodynamicSurface/SubAerodynamicSurfaceSC.h/cpp` | Per-segment forces + DataTable lookup; routes the commanded flap angle through `UControlSurfaceSC::Move` (actuator lag) before the polar lookup |
| `SceneComponent/ControlSurface/ControlSurfaceSC.h/cpp` | Deflectable control surface; `Move()` advances an `FActuatorDynamics` and rotates the component about `EAxisType`, over its captured rest rotation |
| `SceneComponent/KeyPoint/KeyPointComponent.h/cpp` | Hand-placed landmark marker (`PointID`) on the airframe, used by detection sensor + dataset export |
| `UAVSimulatorGameModeBase.h/cpp` | Simulator mode dispatch: `RecordTarget` vs `PlaybackAndTrack` |
| `Structure/AerodynamicSurfaceStructure.h` | `FAerodynamicSurfaceStructure` USTRUCT: chord size, offsets, flap range, DataTable ref, `EFlapType` |
| `Structure/SensorFrame.h` | `FSensorFrame` wire struct (Topic/Payload/Timestamp) used by the sensor bus |
| `Entity/VortexEntities.h` | `FBoundVortex` and `FTrailingVortexNode` structs for vortex wake |
| `Plugins/AirfoilImporter/` | Custom editor plugin: `.dat` → DataTable factory |
| `Plugins/Unreal5ZeroMQ/` | Custom plugin wrapping libzmq for the sensor bus / attitude-control link |

## Physics Configuration

`Config/DefaultEngine.ini` enables physics substepping:
- Max substeps: 16
- Max substep delta time: 0.0013 s (≈769 Hz)

Simulation speed can be scaled at runtime via `DebugSimulatorSpeed` on `UFlightDynamicsComponent`.

## Notes

- UI-facing property names and some comments are in **Ukrainian** (the development team's language).
- `Tools/Airfoil/airfoil.py` requires `airfoilprep` Python package; `Tools/PyInstall/` and `Tools/OpenVSP/install_to_py.bat` handle dependency setup.
- SU2 hardcoded defaults (set in `RunSU2Calculation`): CoreNumber=4, HingeLocation=0.75, FlapStep=1.0, RmsQuality=-4, Resume=true.
- `AerodynamicToolRunner` enforces a **45-character max on temp directory paths** — XFoil and SU2 binaries fail silently on longer Windows paths.
- Standalone SU2 (no Unreal required): `Tools/SU2/run_unrealless.bat` wraps `unrealless_run.py` / `unrealless_run_list.py`.
- The large file `Saved/Cesium/...` (SQLite cache ~305 MB) is geospatial tile cache — do not commit.
- `APawn` does not initialize a `RootComponent` by default. When adding `USceneComponent` subobjects to `AAirplane` or any `APawn` subclass, always create an explicit root first (`CreateDefaultSubobject<USceneComponent>(TEXT("DefaultRoot"))`, assign to `RootComponent`) before calling `SetupAttachment`.
- `GEngine->AddOnScreenDebugMessage` requires the `Key` argument to be explicitly cast to `uint64` to avoid overload ambiguity in UE5: use `(uint64)GetOwner()->GetUniqueID()` or `(uint64)-1`.
- `r.CustomDepth=3` is set for the segmentation-mask camera pipeline — do not revert it while `SegmentationMaskCameraComponent` is in use.

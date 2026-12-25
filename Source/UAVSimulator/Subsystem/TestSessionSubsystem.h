#pragma once

#include "CoreMinimal.h"
#include "Subsystems/WorldSubsystem.h"
#include "Dom/JsonObject.h"
#include "TestSessionSubsystem.generated.h"

struct FTestSessionZmqState;
class UPrimitiveComponent;
class UClass;
class AUAVSimulatorGameModeBase;

/**
 * Сесія віртуальних льотних випробувань — міст між симулятором і Python-стендом
 * (Tools/TestingPlatform/flight_lab, пакет `uavlab`). Детально — Docs/14-Flight-Test-Lab.md.
 *
 * Два ZMQ-канали (окремо від сенсорної шини :5555 і команд автопілота :5556):
 *
 *  - REP `ControlEndpoint` (tcp://*:5557) — JSON-запит / JSON-відповідь `{"ok": bool, ...}`:
 *      {"command":"PING"}                         → {"ok":true,"protocol":1}
 *      {"command":"STATUS"}                       → {"ok":true,"running":..,"session_id":..,"sim_time":..,"mode":..}
 *      {"command":"GET_MANIFEST"}                 → {"ok":true,"manifest":{...}}
 *      {"command":"START","mode":"AutoTrack"}     → старт симуляції (mode/scenario_slot опційні)
 *      {"command":"STOP","reason":"time_limit"}   → зупинка + повернення в меню
 *      {"command":"SET_AUTOPILOT_PID","pid_overrides":{"roll":{"kp":3}}} → PID автопілота на льоту
 *    START теж приймає "pid_overrides" — застосовуються ДО побудови маніфесту сесії. Зміни PID діють
 *    лише на час сесії (Blueprint не змінюється). Поля осі: kp, ki, kd, integral_clamp,
 *    derivative_filter_s, invert_output (bool), gain_schedule ("keep" | "disable").
 *    START також приймає (усе опційне, діє лише на цю сесію): "conditions", "tracker_class",
 *    "target_class", "override_recorded_target_class", "target_spawn_offset_m",
 *    "record_slot" — лише AutoTrack: записати політ апарата як траєкторію цілі в НОВИЙ слот,
 *    "lockstep":{"latency_s":0.1,"timeout_s":60} — покроковий режим (потребує fixed_step_s).
 *      {"command":"LIST_AIRCRAFT"}                → {"ok":true,"aircraft":["Cessna_172",...]}
 *      {"command":"START_DATASET","output_dir":"C:/..","params":{...}} / {"command":"DATASET_STATUS"} /
 *         {"command":"CANCEL_DATASET"} → генерація датасету (AYoloMarkerDatasetActor); під час неї польоту немає
 *      {"command":"SET_CONDITIONS","conditions":{...}} / {"command":"RESET_CONDITIONS"} → умови середовища
 *      {"command":"PREPARE","mode":..,"scenario_slot":..,"conditions":{...}} → умови + завантаження тайлів
 *         у точці старту; готовність — STATUS → "tiles":{"ready":bool,"progress":0..100}; далі START
 *      {"command":"SET_FIXED_STEP","fixed_step_s":0.02} → режим фіксованого кроку часу (0 — вимкнути)
 *    START теж приймає "fixed_step_s". Фіксований крок (FApp::SetUseFixedTimeStep) робить кожен кадр
 *    рівно dt секунд світового часу незалежно від FPS: якщо dt <= фізичного ліміту кадру
 *    (MaxSubsteps × MaxSubstepDeltaTime, MaxPhysicsDeltaTime), фізика симулює весь dt — тож час світу
 *    (GetTimeSeconds, `sim_time` стенда) дорівнює часу фізики. Симуляція може йти повільніше чи швидше
 *    за реальний час, але секунди стенда стають «фізичними». Діє лише на час сесії.
 *
 *  - PUB `EventsEndpoint` (tcp://*:5558) — односкладові JSON-події:
 *      {"type":"session_start","session_id":..,"sim_time":..,"manifest":{...}}
 *      {"type":"session_end","session_id":..,"reason":"user|bench:<reason>",..,"duration_s":..}
 *      {"type":"event","kind":"collision",..}
 *
 * Старт/стоп можливі з обох боків: меню Unreal (Start / Q) теж проходить через
 * AUAVSimulatorGameModeBase::StartSimulation/StopSimulation, які викликають
 * NotifySimulationStarted/Stopped — тож стенд дізнається про них з подій.
 *
 * Сокети опитуються щотіку з ZMQ_DONTWAIT — ігровий потік ніколи не блокується.
 * Існує лише в Game/PIE світах.
 */
UCLASS()
class UAVSIMULATOR_API UTestSessionSubsystem : public UTickableWorldSubsystem
{
	GENERATED_BODY()

public:
	// ── UWorldSubsystem / FTickableGameObject ────────────────────────────────
	virtual void OnWorldBeginPlay(UWorld& InWorld) override;
	virtual void Deinitialize() override;
	virtual void Tick(float DeltaTime) override;
	virtual TStatId GetStatId() const override;

	/** ZMQ REP — команди від стенда. */
	FString ControlEndpoint = TEXT("tcp://*:5557");

	/** ZMQ PUB — події сесії для стенда. */
	FString EventsEndpoint = TEXT("tcp://*:5558");

	/** Мінімальний інтервал між подіями collision (фізика генерує hit щосабстепу під час ковзання). */
	float CollisionEventCooldownSeconds = 0.5f;

	/** Викликається з AUAVSimulatorGameModeBase::StartSimulation() ПІСЛЯ спавну й опанування акторів. */
	void NotifySimulationStarted();

	/** Викликається з AUAVSimulatorGameModeBase::StopSimulation() ДО знищення акторів. */
	void NotifySimulationStopped();

	/** Причина наступної зупинки (для session_end). Без виклику — "user" (Q / Start на геймпаді). */
	void SetPendingStopReason(const FString& Reason) { PendingStopReason = Reason; }

	/** Зупинити сесію на початку наступного тіку. Безпечно з тіку актора чи компонента. */
	void RequestStop(const FString& Reason) { DeferredStopReason = Reason; }

	/** Відповідає на запити стенда, поки ігровий потік чекає на алгоритм у покроковому режимі.
	 *  STOP у цьому стані знімає очікування, а сама зупинка виконується наступним тіком. */
	void PumpControlWhileWaiting();

	bool IsSessionRunning() const { return bSessionRunning; }
	const FString& GetSessionId() const { return SessionId; }

	/** Вмикає (Seconds > 0) або вимикає (0) фіксований крок часу; попередній режим відновлюється при вимкненні. */
	void SetFixedStep(double Seconds);

	/** Скільки секунд фізики UE симулює максимум за кадр (min(MaxPhysicsDeltaTime, MaxSubsteps × MaxSubstepDeltaTime)). */
	static double GetPhysicsCapPerFrame();

	/** Повний опис умов тесту: режим, місце, оточення, сенсори, літаки, PID автопілота, фізика. */
	TSharedRef<FJsonObject> BuildManifest() const;

protected:
	virtual bool DoesSupportWorldType(const EWorldType::Type WorldType) const override;

private:
	void PollControl();
	FString HandleRequest(const FString& RequestJson);
	void PublishEvent(const TSharedRef<FJsonObject>& Event);
	void BindCollisionEvents();

	/** mode / scenario_slot із запиту START або PREPARE. */
	bool ApplyScenarioFields(AUAVSimulatorGameModeBase& GM, const FJsonObject& Req, FString& OutError);

	/** Літаки й відстань до цілі зі START — лише на одну сесію (RestoreSessionOverrides). */
	bool ApplySessionOverrides(AUAVSimulatorGameModeBase& GM, const FJsonObject& Req, FString& OutError);
	void RestoreSessionOverrides();

	/** Вибір меню, який START тимчасово замінив. */
	struct FSessionOverridesBackup
	{
		TWeakObjectPtr<UClass> Tracker;
		TWeakObjectPtr<UClass> Target;
		bool  bOverrideRecorded = false;
		float TargetOffset      = 0.0f;
	};
	TOptional<FSessionOverridesBackup> SessionOverridesBackup;

	/** Умови прийшли зі START/PREPARE — після сесії повернути налаштування меню. */
	bool bRestoreConditionsOnStop = false;

	/** Застосовує {"roll":{...},"pitch":{...},"yaw_rate":{...}} до всіх активних автопілотів. Повертає к-сть літаків. */
	int32 ApplyPidOverrides(const TSharedPtr<FJsonObject>& Overrides, FString& OutError);

	UFUNCTION()
	void HandleAirplaneHit(UPrimitiveComponent* HitComponent, AActor* OtherActor,
	                       UPrimitiveComponent* OtherComp, FVector NormalImpulse, const FHitResult& Hit);

	FTestSessionZmqState* ZmqState = nullptr;

	bool    bSessionRunning   = false;
	FString SessionId;
	FString PendingStopReason;
	double  SessionStartSimTime = 0.0;
	double  LastCollisionEventTime = -1.0e9;
	TSharedPtr<FJsonObject> SessionManifest;

	/** pid_overrides з команди START — застосовуються в NotifySimulationStarted до побудови маніфесту. */
	TSharedPtr<FJsonObject> PendingPidOverrides;

	/** lockstep з команди START; застосовується до автопілотів у NotifySimulationStarted. */
	TSharedPtr<FJsonObject> PendingLockstep;

	FString DeferredStopReason;
	bool    bPumpingWhileWaiting = false;

	/** Зупинка сесії тим самим шляхом, що й Q у меню. */
	void StopNow(const FString& Reason);

	/** fixed_step_s з команди START (0 — не змінювати режим часу). */
	double PendingFixedStep = 0.0;

	bool   bFixedStepActive      = false;
	bool   bPrevUseFixedTimeStep = false;
	double PrevFixedDeltaTime    = 0.0;
};

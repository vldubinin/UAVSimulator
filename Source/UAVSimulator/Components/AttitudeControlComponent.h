#pragma once

#include "CoreMinimal.h"
#include "Components/ActorComponent.h"
#include "UAVSimulator/Entity/PidController.h"
#include "UAVSimulator/Interfaces/PilotInputSource.h"
#include "AttitudeControlComponent.generated.h"

struct FZmqPullState;
class UFlightDynamicsComponent;
class USensorBusComponent;
class FJsonObject;

/**
 * Приймає команди по орієнтації від зовнішнього алгоритму через ZMQ PULL-сокет
 * і перетворює їх на відхилення керуючих поверхонь за допомогою пропорційного регулятора.
 *
 * Формат повідомлення (JSON, UTF-8, звичайний send — не multipart):
 *   {"command_type":"SET_ATTITUDE_TARGET","roll":0.0,"pitch":0.0,"yaw_rate":0.0,"thrust":0.5}
 *
 * Покроковий режим (EnableLockstep): після обробки кожного пакета шини алгоритм надсилає в
 * цей самий сокет {"command_type":"STEP_DONE","seq":<seq пакета>}, а команда додатково несе
 * "obs_time" — час даних, за якими її обчислено.
 *
 * Сторона алгоритму: zmq.PUSH → connect("tcp://localhost:5556")
 * Сторона Unreal:    zmq.PULL ← bind("tcp://*:5556")
 */
UCLASS(ClassGroup = (UAV), meta = (BlueprintSpawnableComponent))
class UAVSIMULATOR_API UAttitudeControlComponent : public UActorComponent, public IPilotInputSource
{
	GENERATED_BODY()

public:
	UAttitudeControlComponent();

	// ── IPilotInputSource ────────────────────────────────────────────────────────
	// Автопілот — джерело найвищого (ексклюзивного) тиру: доки активований, повністю
	// перебиває клавіатуру/джойстик. Запис у FlightDynamics робить координатор
	// (UPilotInputComponent), цей компонент лише ОБЧИСЛЮЄ команди в ComputeCommands().
	virtual FName GetInputSourceId() const override { return FName(TEXT("autopilot")); }
	virtual int32 GetInputSourcePriority() const override { return 100; }
	virtual void BindInput(class UInputComponent* /*InputComponent*/) override {}
	virtual bool GetPilotCommand(FPilotCommand& OutCommand) override;

	/** ZMQ PULL endpoint. Алгоритм підключається через zmq.PUSH. Приклад: "tcp://*:5556" */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Control")
	FString CommandEndpoint = TEXT("tcp://*:5556");

	/**
	 * Компонент присутній на кожному AAirplane (як CDO), але за замовчуванням неактивний —
	 * не тікає і не займає ZMQ-порт (усі літаки мають однаковий CommandEndpoint за замовчуванням,
	 * тож біндити його на кожному екземплярі одразу в BeginPlay було б помилкою). Викликається
	 * власником (напр. GameMode для Tracker-літака в PlaybackAndAutoTrack) щоб реально увімкнути
	 * автопілот на КОНКРЕТНОМУ екземплярі.
	 */
	void ActivateAutopilot();

	/**
	 * Покроковий режим: симуляція не рухається далі, доки алгоритм не підтвердить обробку
	 * останнього пакета шини. Команда діє не раніше ніж через LatencySeconds часу симуляції від
	 * часу своїх даних (і не раніше наступного кадру), тож затримка алгоритму задана явно й не
	 * залежить від швидкості комп'ютера. TimeoutSeconds — реальний час очікування, після якого
	 * сесія завершується з причиною lockstep_timeout. false — на літаку немає активної шини.
	 */
	bool EnableLockstep(float LatencySeconds, float TimeoutSeconds);

	bool  IsLockstepEnabled() const { return bLockstep; }
	float GetLockstepLatency() const { return LockstepLatency; }

	/** Вихід із покрокового режиму; очікування, що триває, завершується одразу. */
	void ReleaseLockstep() { bLockstep = false; }

	/** PID: похибка кута крену (рад) → сигнал елеронів [-1, 1] */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Control|PID")
	FPidController RollPid;

	/** PID: похибка кута тангажу (рад) → сигнал руля висоти [-1, 1] */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Control|PID")
	FPidController PitchPid;

	/** PID: похибка швидкості рискання (рад/с) → сигнал руля напрямку [-1, 1] */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Control|PID")
	FPidController YawRatePid;

	/** Логувати в консоль уставку/поточний кут і вихід кожного PID щотіку. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Control")
	bool bLogAttitudeDebug = false;

	// ── Стан для телеметрії (UFlightTruthComponent / UTestSessionSubsystem) ──────
	/** true після успішного ActivateAutopilot() (ZMQ прив'язано, тік увімкнено). */
	bool IsAutopilotActive() const { return ZmqState != nullptr; }

	/** Остання прийнята уставка: roll/pitch — рад, yaw_rate — рад/с, thrust — [0,1]. */
	float GetTargetRoll()    const { return TargetRoll; }
	float GetTargetPitch()   const { return TargetPitch; }
	float GetTargetYawRate() const { return TargetYawRate; }
	float GetTargetThrust()  const { return TargetThrust; }

	/** Останній вихід PID (нормовані команди [-1,1]), що віддається координатору. */
	float GetLastAileronCmd()  const { return LastAileron; }
	float GetLastElevatorCmd() const { return LastElevator; }
	float GetLastRudderCmd()   const { return LastRudder; }

	/** Світовий час (с) прийому останньої команди SET_ATTITUDE_TARGET; < 0 — команд ще не було. */
	double GetLastCommandWorldTime() const { return LastCommandWorldTime; }

	/** Скільки команд SET_ATTITUDE_TARGET прийнято з моменту активації. */
	int32 GetReceivedCommandCount() const { return ReceivedCommandCount; }

protected:
	virtual void BeginPlay() override;
	virtual void EndPlay(const EEndPlayReason::Type EndPlayReason) override;
	virtual void TickComponent(float DeltaTime, ELevelTick TickType,
	                           FActorComponentTickFunction* ThisTickFunction) override;

private:
	void PollCommands();
	void HandleMessage(const FString& Json);
	void ApplySetpoint(const FJsonObject& Command);
	/** Блокує ігровий потік, доки не прийде STEP_DONE для останнього пакета шини. */
	void WaitForStepDone();
	/** Застосовує відкладені команди, час дії яких настав. */
	void ApplyDueCommands();
	/** Запускає PID за прийнятою уставкою і кешує результат у Last* (запис робить координатор). */
	void ComputeCommands(float DeltaTime);

	FZmqPullState*           ZmqState      = nullptr;
	UFlightDynamicsComponent* FlightDynamics = nullptr;

	float TargetRoll    = 0.f;
	float TargetPitch   = 0.f;
	float TargetYawRate = 0.f;
	float TargetThrust  = 0.f;

	// Останні обчислені команди — віддаються координатору через GetPilotCommand().
	float LastAileron  = 0.f;
	float LastElevator = 0.f;
	float LastRudder   = 0.f;
	float LastThrust   = 0.f;

	bool  bLockstep       = false;
	float LockstepLatency = 0.f;
	float LockstepTimeout = 60.f;
	int64 AckedSeq        = 0;
	TWeakObjectPtr<USensorBusComponent> LockstepBus;
	/** Команди покрокового режиму: (час симуляції, з якого діє; вміст). */
	TArray<TPair<double, TSharedPtr<FJsonObject>>> DelayedCommands;

	double LastCommandWorldTime = -1.0;
	int32  ReceivedCommandCount = 0;
};

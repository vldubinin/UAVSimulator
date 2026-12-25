// Заповніть примітку про авторські права на сторінці Description в Project Settings.

#pragma once

#include "CoreMinimal.h"
#include "Components/ActorComponent.h"
#include "UAVSimulator/SceneComponent/AerodynamicSurface/AerodynamicSurfaceSC.h"
#include "UAVSimulator/SceneComponent/ControlSurface/ControlSurfaceSC.h"
#include "UAVSimulator/Util/AerodynamicPhysicalCalculationUtil.h"
#include "UAVSimulator/Entity/AerodynamicForce.h"
#include "UAVSimulator/Entity/ControlInputState.h"
#include "UAVSimulator/Entity/VortexEntities.h"
#include "UAVSimulator/Components/UAVPhysicsStateComponent.h"

#include "FlightDynamicsComponent.generated.h"

class UCurveFloat;

UCLASS(ClassGroup=(Custom), meta=(BlueprintSpawnableComponent))
class UAVSIMULATOR_API UFlightDynamicsComponent : public UActorComponent
{
	GENERATED_BODY()

public:
	UFlightDynamicsComponent();

protected:
	virtual void BeginPlay() override;

	UPROPERTY(EditDefaultsOnly, Category = "Engine")
	float MaxStaticThrust = 1500000.f;

	UPROPERTY(EditDefaultsOnly, Category = "Engine")
	float EngineSpoolSpeed = 1.5f;

	UPROPERTY(EditDefaultsOnly, Category = "Engine")
	UCurveFloat* ThrustVsAirspeedCurve = nullptr;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Engine")
	FVector EngineThrustOffsetLocal = FVector(0.f, 0.f, 0.f);

public:
	virtual void TickComponent(float DeltaTime, ELevelTick TickType, FActorComponentTickFunction* ThisTickFunction) override;

	/** Відтворює стару логіку OnConstruction для візуалізації в редакторі: збирає поверхні, ініціалізує центр мас, малює маркери точки тяги. */
	void UpdateEditorVisualization(class UStaticMeshComponent* Mesh);

	FControlInputState GetControlState() const { return ControlState; }

	float GetAngleOfAttack() const;
	FVector GetLeftWingtipWorldPosition() const;
	/** @return Світова позиція правого кінця головного крила (див. FindMainWingIndex). */
	FVector GetRightWingtipWorldPosition() const { return CurrentRightWingtipWorldPos; }

	/**
	 * @return Розмах головного крила (поверхня з найбільшим розмахом, див. FindMainWingIndex) за сирими даними SurfaceForm (Offset.Y), в см,
	 * БЕЗ урахування поточного масштабу актора — "дизайнерський" розмір із конфігурації.
	 * Використовується для авто-калібрування масштабу актора при спавні, див. AAirplane::BeginPlay.
	 */
	float GetDesignWingSpanCm() const;

	/** Параметри двигуна (EditDefaultsOnly) — лише для читання, напр. маніфест UTestSessionSubsystem. */
	float GetMaxStaticThrust() const { return MaxStaticThrust; }   // кг·см/с²
	float GetEngineSpoolSpeed() const { return EngineSpoolSpeed; }

	/** @return Швидкість центра мас відносно повітря (з урахуванням вітру й турбулентності), світові осі, см/с. */
	FVector GetAirVelocity() const;
	/** @return Повітряна швидкість, м/с. */
	float GetAirspeed() const { return GetAirVelocity().Size() / 100.0f; }
	/** @return Та сама швидкість у км/год — зручно для порівняння з крейсерською. */
	float GetAirspeedKmh() const { return GetAirspeed() * 3.6f; }
	const TArray<TArray<FTrailingVortexNode>>& GetVortexWakeLines() const { return VortexWakeLines; }

	UFUNCTION(BlueprintCallable, CallInEditor, meta = (DisplayName = "Розрахувати поляри для ЛА"), Category = "Автоматизація")
	void GenerateAerodynamicPhysicalConfigutation();

	/** Рахувати кожну поверхню цілком і брати частку сили кожної секції; кути руля — з кроком і інтерполяцією.
	 *  Вимкнено — попередній розрахунок, кожна секція як окреме крило. */
	UPROPERTY(EditAnywhere, Category = "Автоматизація", meta = (DisplayName = "Рахувати поверхню цілком (швидко)"))
	bool bFastPolarCalculation = false;

	/** Число Рейнольдса за середньою хордою поверхні. */
	UPROPERTY(EditAnywhere, Category = "Автоматизація", meta = (DisplayName = "Число Рейнольдса", ClampMin = 10000.0, EditCondition = "bFastPolarCalculation"))
	float PolarReynolds = 500000.0f;

	/** Крок кута руля, який рахується напряму; решту градусів заповнює інтерполяція. */
	UPROPERTY(EditAnywhere, Category = "Автоматизація", meta = (DisplayName = "Крок кута руля, °", ClampMin = 1, ClampMax = 10, EditCondition = "bFastPolarCalculation"))
	int32 PolarFlapStepDeg = 5;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation Settings",
		meta = (ToolTip = "Значення '1' відповідає звичайній швидкості.", DisplayName = "Швидкість роботи симуляції"))
	float DebugSimulatorSpeed = 1.0f;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation Settings",
		meta = (ToolTip = "Увімкнути/вимкнути малювання векторів сил та моментів (Debug Arrows)"))
	bool bVisualizeForces = false;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation Settings",
		meta = (ToolTip = "Друкувати в лог справжню швидкість, тягу та баланс сил кожні 0.5 с (LogUAV)"))
	bool bLogFlightDebug = true;

	/** Своя для кожного літака: задається в його Blueprint. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Старт",
		meta = (DisplayName = "Стартова швидкість (м/с)", ClampMin = "0.0", ToolTip = "Швидкість уперед, з якою літак починає політ. 0 — старт із місця."))
	float InitialSpeedMs = 0.0f;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Engine")
	float TargetThrottle = 0.0f;

	UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Engine")
	float CurrentThrottle = 0.0f;

	/** Фактична тяга двигуна цього тіку (Н) — MaxStaticThrust * CurrentThrottle * ThrustVsAirspeedCurve(V). 0, поки двигун не розкручений (CurrentThrottle <= 0.01). */
	UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Engine")
	float CurrentThrustN = 0.0f;

	UFUNCTION(BlueprintCallable, meta = (DisplayName = "UpdateAileronControl"), Category = "Control")
	void UpdateAileronControl(float LeftAileronAngle, float RightAileronAngle);

	UFUNCTION(BlueprintCallable, meta = (DisplayName = "UpdateElevatorControl"), Category = "Control")
	void UpdateElevatorControl(float LeftElevatorAngle, float RightElevatorAngle);

	UFUNCTION(BlueprintCallable, meta = (DisplayName = "UpdateRudderControl"), Category = "Control")
	void UpdateRudderControl(float RudderAngle);

	UFUNCTION(BlueprintCallable, meta = (DisplayName = "UpdateThrottleControl"), Category = "Control")
	void UpdateThrottleControl(float Throttle);

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "VLM",
		meta = (ToolTip = "Максимальна кількість вузлів в одній лінії вихорового сліду."))
	int32 MaxWakeLength = 100;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "VLM",
		meta = (ToolTip = "Мінімальна відстань (см) між вузлами сліду."))
	float MinWakeDistance = 50.0f;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "VLM",
		meta = (ToolTip = "Щільність повітря в кг/м³ для розрахунку циркуляції Γ."))
	float AirDensity = 1.225f;

private:
	UPROPERTY()
	UUAVPhysicsStateComponent* PhysicsState;

	TArray<UAerodynamicSurfaceSC*> Surfaces;
	TArray<UControlSurfaceSC*>     ControlSurfaces;

	FControlInputState ControlState;

	/** Приєднані вихрові нитки, що перебудовуються щотіку з активних поверхонь. */
	TArray<FBoundVortex> CurrentBoundVortices;

	/** Світові позиції кінців головного крила (FindMainWingIndex), оновлюються кожен тік поруч із CurrentBoundVortices. */
	FVector CurrentLeftWingtipWorldPos  = FVector::ZeroVector;
	FVector CurrentRightWingtipWorldPos = FVector::ZeroVector;

	/** Сирий (без масштабу) розмах поверхні за SurfaceForm, см; ×2 для симетричної. */
	static float GetRawSurfaceSpanCm(const UAerodynamicSurfaceSC* Surface);

	/**
	 * @return Індекс головного крила в Surfaces — поверхні з найбільшим сирим розмахом, або INDEX_NONE.
	 * Порядок GetComponents не гарантований, тож Surfaces[0] може виявитися хвостом
	 * (саме так Cessna масштабувалась у ~3.2 раза: калібрування брало розмах стабілізатора).
	 */
	int32 FindMainWingIndex() const;

	/**
	 * Лінії сліду хвостових вихорів, що сходять з кожної поверхні.
	 * Зовнішній індекс = лінія сліду (2 на поверхню: корінь + кінцівка); внутрішній = послідовні вузли.
	 */
	TArray<TArray<FTrailingVortexNode>> VortexWakeLines;

	void UpdateVortexWake();
	FVector GetInducedVelocity(const FVector& TargetPosCm) const;

	/** Акумулятор часу для дроселювання діагностичного логу (див. bLogFlightDebug). */
	float DebugLogAccumulator = 0.0f;
};

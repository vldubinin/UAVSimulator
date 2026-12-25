// Copyright Epic Games, Inc. All Rights Reserved.

#pragma once

#include "CoreMinimal.h"
#include "GameFramework/GameModeBase.h"
#include "UAVSimulator/Entity/SimulatorMode.h"
#include "UAVSimulator/Entity/OnboardTargetMode.h"
#include "UAVSimulatorGameModeBase.generated.h"

class AAirplane;
class UFlightScenarioSave;

UCLASS()
class UAVSIMULATOR_API AUAVSimulatorGameModeBase : public AGameModeBase
{
	GENERATED_BODY()

public:
	virtual void BeginPlay() override;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulator")
	ESimulatorMode CurrentSimulatorMode = ESimulatorMode::RecordTarget;

	/** Літак цілі в режимах відтворення, якщо він не береться зі сценарію (bOverrideRecordedTargetClass). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulator")
	TSubclassOf<AAirplane> TargetAirplaneClass;

	/** Головний літак: апарат, що випробовується, а в RecordTarget і Free — літак, яким керує пілот. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulator")
	TSubclassOf<AAirplane> TrackerAirplaneClass;

	/** Режими відтворення: false (за замовчуванням) — ціль має той клас літака, яким траєкторію
	 *  записано; true — свідома заміна на TargetAirplaneClass. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulator")
	bool bOverrideRecordedTargetClass = false;

	/** Клас цілі явно задав стенд: якщо записаний у сценарії інший, старт — помилка, а не тиха заміна. */
	bool bTargetClassRequestedByBench = false;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulator")
	FString ScenarioSlotName = TEXT("TargetScenario_1");

	/** AutoTrack зі стенда: слот, куди записати політ апарата як траєкторію цілі. Порожньо — не записувати. */
	FString RecordSlotName;

	/** Дистанція в см, на яку відтворювана траєкторія цілі зміщується вперед від стартової позиції трекера. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulator")
	float TargetSpawnOffsetDistance = 5000.0f;

	/** ZMQ PULL-адреса для команд атитюду в режимах PlaybackAndAutoTrack / AutoTrack. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulator")
	FString AttitudeCommandEndpoint = TEXT("tcp://*:5556");

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation|VFX")
	bool bEnableVisualsForPlayer = true;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation|VFX")
	bool bEnableVisualsForTarget = false;

	/** Надсилає поточні значення прапорців у UUAVSimulationSubsystem і розсилає їх усім літакам. */
	UFUNCTION(BlueprintCallable, Category = "Simulation|VFX")
	void UpdateVisualSettings();

	/** Для якої ролі літака активна бортова камера; не залежить від CurrentSimulatorMode. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation|Camera")
	EOnboardTargetMode OnboardCameraMode = EOnboardTargetMode::Drone;

	/** Надсилає поточні значення прапорців у UUAVSimulationSubsystem і розсилає їх усім літакам. */
	UFUNCTION(BlueprintCallable, Category = "Simulation|Camera")
	void UpdateCameraSettings();

	/** Для якої ролі літака активна шина сенсорів; не залежить від CurrentSimulatorMode. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation|Sensors")
	EOnboardTargetMode SensorsMode = EOnboardTargetMode::Drone;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation|Sensors")
	bool bEnableSensorAltimeter = false;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation|Sensors")
	bool bEnableSensorAttitudeIndicator = false;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation|Sensors")
	bool bEnableSensorCameraInclination = false;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation|Sensors")
	bool bEnableSensorLidar = false;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation|Sensors")
	bool bEnableSensorCameraFrame = false;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation|Sensors")
	bool bEnableSensorCameraAltitude = false;
		
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation|Sensors")
	bool bEnableSensorSegmentationMask = false;
		
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation|Sensors")
	bool bEnableSensorBBoxDetection = false;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation|Sensors")
	bool bEnableSensorPosition = false;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation|Sensors")
	bool bEnableSensorGeoPosition = false;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation|Sensors")
	bool bEnableSensorCesiumSurroundings = false;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation|Sensors")
	bool bEnableSensorCustomSurroundings = false;

	/** Надсилає прапорці увімкнення сенсорів у UUAVSimulationSubsystem і розсилає їх усім літакам. */
	UFUNCTION(BlueprintCallable, Category = "Simulation|Sensors")
	void UpdateSensorSettings();

	/** Читає всі AEWZoneActor з рівня (World Position + Radius) і надсилає їх у
	 *  UUAVSimulationSubsystem. Перешкоди активні автоматично для будь-якого літака в
	 *  радіусі дії хоча б однієї зони — окремого глобального вмикача немає. */
	UFUNCTION(BlueprintCallable, Category = "Simulation|EW")
	void UpdateEWSettings();

	/** Читає всі AWindActor з рівня і надсилає їх у UUAVSimulationSubsystem. Кожен вектор
	 *  сам рахує свій внесок у будь-яку світову точку — окремого глобального вмикача немає. */
	UFUNCTION(BlueprintCallable, Category = "Simulation|Wind")
	void UpdateWindSettings();

	/**
	 * Кількість кадрів, протягом яких сенсори мають "прогріватися" перед публікацією. Поки що
	 * лише налаштування тут — сама логіка прогріву ще не реалізована.
	 */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Simulation|Global")
	int32 SensorWarmupFrameCount = 0;

	/** Спавнить актори та запускає симуляцію. Має викликатись явно (наприклад, з UI). */
	UFUNCTION(BlueprintCallable, Category = "Simulator")
	void StartSimulation();

	/** Знищує всі заспавнені літаки та скидає стан симуляції. */
	UFUNCTION(BlueprintCallable, Category = "Simulator")
	void StopSimulation();

	UPROPERTY(BlueprintReadOnly, Category = "Simulator")
	bool bSimulationStarted = false;

	/** Чому останній StartSimulation() не стартував; порожньо — стартував. */
	const FString& GetLastStartError() const { return LastStartError; }

	/** Клас літака, записаний у сценарії поточної сесії (порожньо — не відтворення або старий запис). */
	const FString& GetRecordedTargetClassPath() const { return RecordedTargetClassPath; }

	/** Режими, у яких за записаною траєкторією летить ціль. */
	bool IsPlaybackMode() const;

	/** Звідки стартує апарат у поточному режимі: перший кадр запису (режими відтворення),
	 *  точка старту з умов стенда або PlayerStart. false — сценарій не завантажився. */
	bool GetPlannedStartTransform(FTransform& OutTransform, FString& OutError) const;

private:
	/** Спавн/опанування акторів для CurrentSimulatorMode. false — старт неможливий (LastStartError),
	 *  причому жодного актора ще не заспавнено. */
	bool StartSimulationImpl();

	bool FailStart(const FString& Reason);

	UFlightScenarioSave* LoadScenario(FString& OutError) const;

	/** Клас цілі для відтворення: записаний у сценарії або заміна (bOverrideRecordedTargetClass). */
	TSubclassOf<AAirplane> ResolvePlaybackTargetClass(const UFlightScenarioSave& Scenario, FString& OutError) const;

	FString LastStartError;
	FString RecordedTargetClassPath;
};

#pragma once

#include "CoreMinimal.h"
#include "Subsystems/WorldSubsystem.h"
#include "Dom/JsonObject.h"
#include "UAVSimulator/Structure/EWZoneConfiguration.h"
#include "UAVSimulator/Structure/WindVectorConfiguration.h"
#include "UAVSimulator/Util/DrydenTurbulence.h"
#include "UAVSimulator/Util/SensorErrorModel.h"
#include "TestConditionsSubsystem.generated.h"

class ACesiumCameraManager;

/**
 * Умови прогону, які стенд льотних випробувань задає програмно: час доби, хмари, дощ, туман,
 * вуличні вогні, вітрові зони, турбулентність, зони РЕБ, похибки сенсорів, увімкнені сенсори, точка старту. Діє поверх налаштувань меню: перед
 * першою зміною запам'ятовує поточний стан світу, RestoreConditions() повертає його. Слоти
 * збереження меню й env_actors.json не змінюються.
 *
 * Також прогріває тайли Cesium у точці старту ДО спавну літака (BeginTileWarmup), щоб перші
 * секунди польоту не минали над недовантаженою місцевістю.
 *
 * Команди протоколу (SET_CONDITIONS / RESET_CONDITIONS / PREPARE / START) — у
 * UTestSessionSubsystem; формат — Docs/14-Flight-Test-Lab.md.
 */
UCLASS()
class UAVSIMULATOR_API UTestConditionsSubsystem : public UTickableWorldSubsystem
{
	GENERATED_BODY()

public:
	virtual void Tick(float DeltaTime) override;
	virtual void Deinitialize() override;
	virtual TStatId GetStatId() const override;

	/** Спершу перевіряє весь опис і лише тоді застосовує; при помилці світ не змінюється.
	 *  Невідомий ключ — помилка, щоб одрук у конфігу не перетворився на прогін не в тих умовах. */
	bool ApplyConditions(const TSharedPtr<FJsonObject>& Conditions, FString& OutError);

	/** Повертає стан світу, що був до першого ApplyConditions. Без активних умов нічого не робить. */
	void RestoreConditions();

	bool AreConditionsActive() const { return Baseline.IsSet(); }

	/** Точка старту з умов ("start"); не задана — старт із PlayerStart. */
	const TOptional<FTransform>& GetStartOverride() const { return StartOverride; }

	/** Фактичний стан середовища, прочитаний зі світу (а не зі слотів меню). */
	TSharedRef<FJsonObject> DescribeActual() const;

	/** Реєструє в Cesium камери в майбутній точці старту, щоб тайли завантажились завчасно. */
	void BeginTileWarmup(const FTransform& StartPose);

	/** Прибирає камери прогріву через DelaySeconds (бортова камера вже встигне зареєструватись). */
	void EndTileWarmup(float DelaySeconds = 0.0f);

	bool  IsTileWarmupActive() const { return bWarmupActive; }
	bool  AreTilesReady() const { return ReadyStreak >= RequiredReadyTicks; }
	float GetTileLoadProgress() const;

protected:
	virtual bool DoesSupportWorldType(const EWorldType::Type WorldType) const override;

private:
	struct FEnvironmentState
	{
		TOptional<double> SolarTime;
		TOptional<double> TimeSpeed;
		TOptional<double> CloudsCoverage;
		TOptional<double> CloudsDensity;
		TOptional<double> CloudsSpeed;
		TOptional<double> Rain;
		TOptional<double> Fog;
		TOptional<double> StreetLights;
		TOptional<TArray<FEWZoneConfiguration>>     EWZones;
		TOptional<TArray<FWindVectorConfiguration>> Wind;
		TOptional<FDrydenTurbulence>                Turbulence;
		TOptional<FSensorErrorSettings>             SensorErrors;
		/** Увімкнені сенсори за назвою топіка; решта лишається, як у меню. */
		TMap<FString, bool>                         Sensors;
	};

	FEnvironmentState ReadState() const;
	void ApplyState(const FEnvironmentState& State);
	bool ParseConditions(const FJsonObject& Json, FEnvironmentState& OutState, TOptional<FTransform>& OutStart, FString& OutError) const;

	TOptional<FEnvironmentState> Baseline;
	TOptional<FTransform>        StartOverride;

	// — Прогрів тайлів —
	static constexpr int32 RequiredReadyTicks = 15;
	bool  bWarmupActive = false;
	int32 ReadyStreak   = 0;
	float WarmupReleaseIn = -1.0f;
	TArray<int32> WarmupCameraIds;
	TWeakObjectPtr<ACesiumCameraManager> CameraManager;
};

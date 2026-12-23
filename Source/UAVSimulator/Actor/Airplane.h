// Fill out your copyright notice in the Description page of Project Settings.

#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Pawn.h"
#include "UAVSimulator/Components/UAVCameraComponent.h"
#include "UAVSimulator/Components/FlightDynamicsComponent.h"
#include "UAVSimulator/Components/AttitudeControlComponent.h"
#include "UAVSimulator/Components/PilotInputComponent.h"
#include "UAVSimulator/Components/KeyboardPilotInputComponent.h"
#include "UAVSimulator/Components/GamepadPilotInputComponent.h"
#include "UAVSimulator/Components/FlightTruthComponent.h"
#include "UAVSimulator/Components/ImuComponent.h"
#include "UAVSimulator/Structure/AircraftCalibrationSettings.h"

#include "Airplane.generated.h"

class UUserWidget;

UCLASS()
class UAVSIMULATOR_API AAirplane : public APawn
{
	GENERATED_BODY()

public:
	AAirplane();

protected:
	virtual void OnConstruction(const FTransform& Transform) override;
	virtual void BeginPlay() override;
	virtual void EndPlay(const EEndPlayReason::Type EndPlayReason) override;
	virtual void PossessedBy(AController* NewController) override;
	virtual void SetupPlayerInputComponent(class UInputComponent* PlayerInputComponent) override;

public:
	virtual void Tick(float DeltaTime) override;

	UFUNCTION(BlueprintPure, Category = "Computer Vision")
	UTexture2D* GetCameraOutputTexture() const;

	/**
	 * Справжня повітряна швидкість — модуль швидкості фізичного тіла фюзеляжу (той самий
	 * показник, що друкує FlightDynamics у лог). НЕ використовуй Actor->GetVelocity() для
	 * телеметрії: корінь актора (DefaultSceneRoot) не симулює фізику й дає хибне значення.
	 */
	UFUNCTION(BlueprintPure, Category = "Telemetry")
	float GetAirspeedMs() const;

	/** Та сама швидкість у км/год (для звірки з крейсерською ~210). */
	UFUNCTION(BlueprintPure, Category = "Telemetry")
	float GetAirspeedKmh() const;

	/** Фактичне положення дроселя (газу) двигуна [0,1] — після інерції розкручування, не команда пілота. */
	UFUNCTION(BlueprintPure, Category = "Telemetry")
	float GetThrottle01() const;

	/** Фактична тяга двигуна, Н. */
	UFUNCTION(BlueprintPure, Category = "Telemetry")
	float GetThrustN() const;

	void RefreshConfigurations();
	void RefreshSensorSettings();
	void CleanupWidgets();

	/** Ставить фізичний CoM меша в CalibrationSettings.ExpectedCenterOfMass (якщо bApplyExpectedCenterOfMass). Викликається з BeginPlay після масштабування. */
	void ApplyCenterOfMassCalibration();

	/** Клас віджета, який інстанціюється, коли камера активна для цього літака. Задається в Blueprint. */
	UPROPERTY(EditDefaultsOnly, BlueprintReadOnly, Category = "Computer Vision")
	TSubclassOf<UUserWidget> CameraWidgetClass;

	/** Клас віджета, який інстанціюється на HUD локально керованого пешки (напр. WBP_AirplaneTelemetry). Задається в Blueprint. */
	UPROPERTY(EditDefaultsOnly, BlueprintReadOnly, Category = "Telemetry")
	TSubclassOf<UUserWidget> TelemetryWidgetClass;

	/** Калібрування розміру/маси відносно реального прототипу. Застосовується один раз в BeginPlay. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Калібрування літака")
	FAircraftCalibrationSettings CalibrationSettings;

private:
	UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Computer Vision", meta = (AllowPrivateAccess = "true"))
	UUAVCameraComponent* CameraComp = nullptr;

	UPROPERTY()
	UUserWidget* CameraWidget = nullptr;

	UPROPERTY()
	UUserWidget* TelemetryWidget = nullptr;

	UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Flight", meta = (AllowPrivateAccess = "true"))
	UFlightDynamicsComponent* FlightDynamics;

	/**
	 * Присутній на кожному літаку (як FlightDynamics), але неактивний, доки хтось явно не
	 * викличе ActivateAutopilot() (напр. GameMode для Tracker-літака в PlaybackAndAutoTrack).
	 * Кожен Blueprint-нащадок AAirplane отримує власну, збережувану конфігурацію
	 * RollPid/PitchPid/YawRatePid у цій самій Details-панелі. Реалізує IPilotInputSource (tier 100).
	 */
	UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Autopilot", meta = (AllowPrivateAccess = "true"))
	UAttitudeControlComponent* AttitudeControl;

	/** Координатор керування пілота: дискаверить джерела вводу, зводить, пише у FlightDynamics. */
	UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Pilot Input", meta = (AllowPrivateAccess = "true"))
	UPilotInputComponent* PilotInput;

	/** Джерело вводу: клавіатура (IPilotInputSource, tier 0). */
	UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Pilot Input", meta = (AllowPrivateAccess = "true"))
	UKeyboardPilotInputComponent* KeyboardInput;

	/** Джерело вводу: джойстик / геймпад (IPilotInputSource, tier 0). */
	UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Pilot Input", meta = (AllowPrivateAccess = "true"))
	UGamepadPilotInputComponent* GamepadInput;

	/** Ground truth стану польоту (топік "flight_truth") для стенда льотних випробувань. */
	UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Telemetry", meta = (AllowPrivateAccess = "true"))
	UFlightTruthComponent* FlightTruth;

	/** Гіроскоп і акселерометр в осях літака (топік "imu"). */
	UPROPERTY(VisibleAnywhere, Category = "Sensors")
	UImuComponent* Imu;
};

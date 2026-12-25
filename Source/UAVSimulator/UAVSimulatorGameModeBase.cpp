// Copyright Epic Games, Inc. All Rights Reserved.

#include "UAVSimulatorGameModeBase.h"
#include "UAVSimulator/Actor/Airplane.h"
#include "UAVSimulator/Actor/EWZoneActor.h"
#include "UAVSimulator/Actor/WindActor.h"
#include "UAVSimulator/Components/FlightRecorderComponent.h"
#include "UAVSimulator/Components/FlightPlaybackComponent.h"
#include "UAVSimulator/Components/AttitudeControlComponent.h"
#include "UAVSimulator/Save/FlightScenarioSave.h"
#include "UAVSimulator/Subsystem/UAVSimulationSubsystem.h"
#include "UAVSimulator/Subsystem/TestSessionSubsystem.h"
#include "UAVSimulator/Subsystem/TestConditionsSubsystem.h"
#include "UAVSimulator/UAVSimulator.h"
#include "Kismet/GameplayStatics.h"
#include "GameFramework/PlayerStart.h"
#include "Engine/Engine.h"

void AUAVSimulatorGameModeBase::UpdateVisualSettings()
{
	if (UUAVSimulationSubsystem* Subsystem = GetWorld()->GetSubsystem<UUAVSimulationSubsystem>())
	{
		Subsystem->SetVisualSettings(bEnableVisualsForPlayer, bEnableVisualsForTarget);
	}
}

void AUAVSimulatorGameModeBase::UpdateCameraSettings()
{
	if (UUAVSimulationSubsystem* Subsystem = GetWorld()->GetSubsystem<UUAVSimulationSubsystem>())
	{
		Subsystem->SetOnboardCameraMode(OnboardCameraMode);
	}
}

void AUAVSimulatorGameModeBase::UpdateSensorSettings()
{
	if (UUAVSimulationSubsystem* Subsystem = GetWorld()->GetSubsystem<UUAVSimulationSubsystem>())
	{
		Subsystem->SetSensorSettings(SensorsMode, bEnableSensorAltimeter, bEnableSensorAttitudeIndicator, bEnableSensorCameraInclination, bEnableSensorLidar, bEnableSensorCameraFrame, bEnableSensorCameraAltitude, bEnableSensorSegmentationMask, bEnableSensorBBoxDetection, bEnableSensorPosition, bEnableSensorGeoPosition, bEnableSensorCesiumSurroundings, bEnableSensorCustomSurroundings);
	}
}

void AUAVSimulatorGameModeBase::UpdateEWSettings()
{
	UUAVSimulationSubsystem* Subsystem = GetWorld()->GetSubsystem<UUAVSimulationSubsystem>();
	if (!Subsystem) return;

	TArray<AActor*> Zones;
	UGameplayStatics::GetAllActorsOfClass(GetWorld(), AEWZoneActor::StaticClass(), Zones);

	TArray<TWeakObjectPtr<AEWZoneActor>> ZonePtrs;
	ZonePtrs.Reserve(Zones.Num());
	for (AActor* ZoneActor : Zones)
	{
		if (AEWZoneActor* Zone = Cast<AEWZoneActor>(ZoneActor))
			ZonePtrs.Add(Zone);
	}

	Subsystem->SetEWSettings(ZonePtrs);
}

void AUAVSimulatorGameModeBase::UpdateWindSettings()
{
	UUAVSimulationSubsystem* Subsystem = GetWorld()->GetSubsystem<UUAVSimulationSubsystem>();
	if (!Subsystem) return;

	TArray<AActor*> Vectors;
	UGameplayStatics::GetAllActorsOfClass(GetWorld(), AWindActor::StaticClass(), Vectors);

	TArray<TWeakObjectPtr<AWindActor>> VectorPtrs;
	VectorPtrs.Reserve(Vectors.Num());
	for (AActor* VectorActor : Vectors)
	{
		if (AWindActor* Wind = Cast<AWindActor>(VectorActor))
			VectorPtrs.Add(Wind);
	}

	Subsystem->SetWindSettings(VectorPtrs);
}

void AUAVSimulatorGameModeBase::StopSimulation()
{
	if (!bSimulationStarted) return;
	bSimulationStarted = false;

	// session_end для стенда льотних випробувань — ДО знищення літаків.
	if (UTestSessionSubsystem* TestSession = GetWorld()->GetSubsystem<UTestSessionSubsystem>())
	{
		TestSession->NotifySimulationStopped();
	}

	TArray<AActor*> Airplanes;
	UGameplayStatics::GetAllActorsOfClass(GetWorld(), AAirplane::StaticClass(), Airplanes);
	for (AActor* Actor : Airplanes)
	{
		if (AAirplane* Airplane = Cast<AAirplane>(Actor))
		{
			Airplane->CleanupWidgets();
		}
		Actor->Destroy();
	}
}

void AUAVSimulatorGameModeBase::BeginPlay()
{
	Super::BeginPlay();

	// Надсилаємо прапорці, щоб підсистема була готова ще до виклику StartSimulation() з UI.
	if (UUAVSimulationSubsystem* Subsystem = GetWorld()->GetSubsystem<UUAVSimulationSubsystem>())
	{
		Subsystem->CurrentSimulatorMode    = CurrentSimulatorMode;
		Subsystem->bEnableVisualsForPlayer = bEnableVisualsForPlayer;
		Subsystem->bEnableVisualsForTarget = bEnableVisualsForTarget;
		Subsystem->OnboardCameraMode                = OnboardCameraMode;
		Subsystem->SensorsMode                      = SensorsMode;
		Subsystem->bEnableSensorAltimeter          = bEnableSensorAltimeter;
		Subsystem->bEnableSensorAttitudeIndicator  = bEnableSensorAttitudeIndicator;
		Subsystem->bEnableSensorCameraInclination  = bEnableSensorCameraInclination;
		Subsystem->bEnableSensorLidar              = bEnableSensorLidar;
		Subsystem->bEnableSensorCameraFrame = bEnableSensorCameraFrame;
		Subsystem->bEnableSensorCameraAltitude = bEnableSensorCameraAltitude;
		Subsystem->bEnableSensorSegmentationMask = bEnableSensorSegmentationMask;
		Subsystem->bEnableSensorBBoxDetection = bEnableSensorBBoxDetection;
		Subsystem->bEnableSensorPosition = bEnableSensorPosition;
		Subsystem->bEnableSensorGeoPosition = bEnableSensorGeoPosition;
		Subsystem->bEnableSensorCesiumSurroundings = bEnableSensorCesiumSurroundings;
		Subsystem->bEnableSensorCustomSurroundings = bEnableSensorCustomSurroundings;
	}

	// Розташування/радіус беруться з AEWZoneActor у рівні — читаємо його тут же.
	UpdateEWSettings();
	UpdateWindSettings();
}

void AUAVSimulatorGameModeBase::StartSimulation()
{
	if (bSimulationStarted) return;

	LastStartError.Reset();
	RecordedTargetClassPath.Reset();
	bSimulationStarted = StartSimulationImpl();

	// session_start для стенда льотних випробувань — ПІСЛЯ спавну, щоб маніфест містив літаки.
	if (bSimulationStarted)
	{
		if (UTestSessionSubsystem* TestSession = GetWorld()->GetSubsystem<UTestSessionSubsystem>())
		{
			TestSession->NotifySimulationStarted();
		}
	}
}

bool AUAVSimulatorGameModeBase::FailStart(const FString& Reason)
{
	LastStartError = Reason;
	UE_LOG(LogUAV, Error, TEXT("StartSimulation: %s"), *Reason);
	if (GEngine)
	{
		GEngine->AddOnScreenDebugMessage(INDEX_NONE, 10.0f, FColor::Red, Reason);
	}
	return false;
}

bool AUAVSimulatorGameModeBase::IsPlaybackMode() const
{
	return CurrentSimulatorMode == ESimulatorMode::Playback
		|| CurrentSimulatorMode == ESimulatorMode::PlaybackAndTrack
		|| CurrentSimulatorMode == ESimulatorMode::PlaybackAndAutoTrack;
}

UFlightScenarioSave* AUAVSimulatorGameModeBase::LoadScenario(FString& OutError) const
{
	UFlightScenarioSave* Scenario = Cast<UFlightScenarioSave>(
		UGameplayStatics::LoadGameFromSlot(ScenarioSlotName, /*UserIndex=*/0));
	if (!Scenario || Scenario->FlightFrames.Num() == 0)
	{
		OutError = FString::Printf(TEXT("recorded trajectory '%s' is missing or empty"), *ScenarioSlotName);
		return nullptr;
	}
	return Scenario;
}

TSubclassOf<AAirplane> AUAVSimulatorGameModeBase::ResolvePlaybackTargetClass(const UFlightScenarioSave& Scenario, FString& OutError) const
{
	const FString& Recorded = Scenario.AirplaneClassPath;
	if (!bOverrideRecordedTargetClass && !Recorded.IsEmpty())
	{
		// Записаний клас міг зникнути з проєкту. Мовчазна заміна зіпсувала б прогін, тому це помилка.
		TSubclassOf<AAirplane> RecordedClass = LoadClass<AAirplane>(nullptr, *Recorded);
		if (!RecordedClass)
		{
			OutError = FString::Printf(TEXT("aircraft '%s' recorded in '%s' is not in the project"), *Recorded, *ScenarioSlotName);
		}
		else if (bTargetClassRequestedByBench && RecordedClass != TargetAirplaneClass)
		{
			OutError = FString::Printf(TEXT("'%s' was recorded with %s, but target_class is %s; set override_recorded_target_class to replace it"),
				*ScenarioSlotName, *RecordedClass->GetName(), *GetNameSafe(TargetAirplaneClass.Get()));
			return nullptr;
		}
		return RecordedClass;
	}

	if (!bOverrideRecordedTargetClass)
	{
		UE_LOG(LogUAV, Warning, TEXT("StartSimulation: у записі '%s' немає класу літака — беру вибраний для цілі"), *ScenarioSlotName);
	}
	if (!TargetAirplaneClass)
	{
		OutError = TEXT("target aircraft is not selected");
	}
	return TargetAirplaneClass;
}

bool AUAVSimulatorGameModeBase::GetPlannedStartTransform(FTransform& OutTransform, FString& OutError) const
{
	if (IsPlaybackMode())
	{
		const UFlightScenarioSave* Scenario = LoadScenario(OutError);
		if (!Scenario) return false;
		const FFlightFrame& First = Scenario->FlightFrames[0];
		OutTransform = FTransform(First.Rotation, First.Location);
		return true;
	}

	if (const UTestConditionsSubsystem* Conditions = GetWorld()->GetSubsystem<UTestConditionsSubsystem>())
	{
		if (Conditions->GetStartOverride().IsSet())
		{
			OutTransform = Conditions->GetStartOverride().GetValue();
			return true;
		}
	}

	const AActor* PlayerStartActor = UGameplayStatics::GetActorOfClass(GetWorld(), APlayerStart::StaticClass());
	OutTransform = PlayerStartActor ? PlayerStartActor->GetActorTransform() : FTransform::Identity;
	return true;
}

bool AUAVSimulatorGameModeBase::StartSimulationImpl()
{
	const bool bPlayback   = IsPlaybackMode();
	const bool bAutopilot  = CurrentSimulatorMode == ESimulatorMode::AutoTrack
	                      || CurrentSimulatorMode == ESimulatorMode::PlaybackAndAutoTrack;
	const bool bHasTracker = bAutopilot || CurrentSimulatorMode == ESimulatorMode::PlaybackAndTrack;

	// — Усі перевірки до спавну: невдалий старт не лишає акторів ————————————————
	FString Error;
	FTransform StartTransform;
	if (!GetPlannedStartTransform(StartTransform, Error))
	{
		return FailStart(Error);
	}
	// Головний літак: апарат, що випробовується, або літак пілота в RecordTarget / Free.
	if ((bHasTracker || !bPlayback) && !TrackerAirplaneClass)
	{
		return FailStart(TEXT("main aircraft is not selected"));
	}

	TSubclassOf<AAirplane> TargetClass;
	if (bPlayback)
	{
		const UFlightScenarioSave* Scenario = LoadScenario(Error);
		if (!Scenario) return FailStart(Error);
		RecordedTargetClassPath = Scenario->AirplaneClassPath;
		TargetClass = ResolvePlaybackTargetClass(*Scenario, Error);
		if (!TargetClass) return FailStart(Error);
	}

	// Повторно надсилаємо поточні налаштування (могли бути змінені через UI перед стартом).
	if (UUAVSimulationSubsystem* Subsystem = GetWorld()->GetSubsystem<UUAVSimulationSubsystem>())
	{
		Subsystem->CurrentSimulatorMode    = CurrentSimulatorMode;
		Subsystem->bEnableVisualsForPlayer = bEnableVisualsForPlayer;
		Subsystem->bEnableVisualsForTarget = bEnableVisualsForTarget;
		Subsystem->OnboardCameraMode                = OnboardCameraMode;
		Subsystem->SensorsMode                      = SensorsMode;
		Subsystem->bEnableSensorAltimeter          = bEnableSensorAltimeter;
		Subsystem->bEnableSensorAttitudeIndicator  = bEnableSensorAttitudeIndicator;
		Subsystem->bEnableSensorCameraInclination  = bEnableSensorCameraInclination;
		Subsystem->bEnableSensorLidar              = bEnableSensorLidar;
		Subsystem->bEnableSensorCameraFrame = bEnableSensorCameraFrame;
		Subsystem->bEnableSensorCameraAltitude = bEnableSensorCameraAltitude;
		Subsystem->bEnableSensorSegmentationMask = bEnableSensorSegmentationMask;
		Subsystem->bEnableSensorBBoxDetection = bEnableSensorBBoxDetection;
		Subsystem->bEnableSensorPosition = bEnableSensorPosition;
		Subsystem->bEnableSensorGeoPosition = bEnableSensorGeoPosition;
		Subsystem->bEnableSensorCesiumSurroundings = bEnableSensorCesiumSurroundings;
		Subsystem->bEnableSensorCustomSurroundings = bEnableSensorCustomSurroundings;
	}

	const auto BeginSpawn = [this](TSubclassOf<AAirplane> Class, const FTransform& Transform, const TCHAR* Tag)
	{
		AAirplane* Airplane = GetWorld()->SpawnActorDeferred<AAirplane>(
			Class, Transform, nullptr, nullptr, ESpawnActorCollisionHandlingMethod::AlwaysSpawn);
		if (Airplane) Airplane->Tags.Add(FName(Tag));
		return Airplane;
	};

	// Відтворювану ціль зміщуємо вперед лише тоді, коли позаду летить трекер.
	const FVector TargetOffset = bPlayback && bHasTracker
		? StartTransform.Rotator().Vector() * TargetSpawnOffsetDistance
		: FVector::ZeroVector;
	const FTransform TargetTransform(StartTransform.GetRotation(), StartTransform.GetLocation() + TargetOffset);

	AAirplane* Tracker = bHasTracker
		? BeginSpawn(TrackerAirplaneClass, StartTransform, bAutopilot ? TEXT("AutoTracker") : TEXT("Player"))
		: nullptr;
	AAirplane* Target = bPlayback
		? BeginSpawn(TargetClass, TargetTransform, TEXT("Target"))
		: nullptr;
	// RecordTarget / Free: єдиний літак, керований пілотом.
	AAirplane* Pilot = !bPlayback && !bHasTracker
		? BeginSpawn(TrackerAirplaneClass, StartTransform, TEXT("Player"))
		: nullptr;

	if (Tracker) Tracker->FinishSpawning(StartTransform);
	if (Target)  Target->FinishSpawning(TargetTransform);
	if (Pilot)   Pilot->FinishSpawning(StartTransform);

	if (Target)
	{
		UFlightPlaybackComponent* Playback = NewObject<UFlightPlaybackComponent>(Target);
		Playback->SaveSlotName   = ScenarioSlotName;
		Playback->PlaybackOffset = TargetOffset;
		Playback->RegisterComponent();
		Playback->StartPlayback();
	}

	if (Tracker && bAutopilot)
	{
		// AttitudeControl присутній на КОЖНОМУ AAirplane (CDO), але неактивний за
		// замовчуванням — тут вмикаємо його саме для трекера. Конфігурація PID
		// (Kp/Ki/Kd тощо) береться з Details-панелі Blueprint-класу літака, тож у
		// кожного літака вона своя.
		if (UAttitudeControlComponent* AttCtrl = Tracker->FindComponentByClass<UAttitudeControlComponent>())
		{
			AttCtrl->CommandEndpoint = AttitudeCommandEndpoint;
			AttCtrl->ActivateAutopilot();
		}
	}

	const bool bBenchRecord = Tracker && CurrentSimulatorMode == ESimulatorMode::AutoTrack && !RecordSlotName.IsEmpty();
	if (bBenchRecord || (Pilot && CurrentSimulatorMode == ESimulatorMode::RecordTarget))
	{
		UFlightRecorderComponent* Recorder = NewObject<UFlightRecorderComponent>(bBenchRecord ? Tracker : Pilot);
		Recorder->SaveSlotName = bBenchRecord ? RecordSlotName : ScenarioSlotName;
		Recorder->RegisterComponent();
		Recorder->StartRecording();
	}

	// RecordTarget: опанування тут не виконується — так само було й до появи вибору літака.
	AAirplane* ToPossess = Tracker ? Tracker
		: (CurrentSimulatorMode == ESimulatorMode::Free ? Pilot : nullptr);
	if (ToPossess)
	{
		if (APlayerController* PC = GetWorld()->GetFirstPlayerController())
		{
			PC->Possess(ToPossess);
		}
	}

	// Розсилаємо ПІСЛЯ того, як усі актори заспавнені та опановані.
	UpdateCameraSettings();
	UpdateVisualSettings();
	UpdateSensorSettings();
	UpdateEWSettings();
	UpdateWindSettings();
	return true;
}

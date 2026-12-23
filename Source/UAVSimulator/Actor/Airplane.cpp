// Fill out your copyright notice in the Description page of Project Settings.

#include "Airplane.h"
#include "UAVSimulator/UAVSimulator.h"
#include "Components/StaticMeshComponent.h"
#include "Components/InputComponent.h"
#include "Blueprint/UserWidget.h"
#include "GameFramework/PlayerController.h"
#include "UAVSimulator/Interfaces/PilotInputSource.h"
#include "UAVSimulator/Subsystem/UAVSimulationSubsystem.h"
#include "UAVSimulator/SceneComponent/AerodynamicSurface/AerodynamicSurfaceSC.h"
#include "UAVSimulator/UAVSimulatorPlayerController.h"
#include "UAVSimulator/UI/CameraViewWidget.h"
#include "UAVSimulator/UI/AirplaneTelemetryWidget.h"
#include "UAVSimulator/Components/CameraAltitudeComponent.h"
#include "UAVSimulator/Components/CameraFrameComponent.h"
#include "UAVSimulator/Components/SegmentationMaskCameraComponent.h"
#include "UAVSimulator/Components/BBoxDetectionComponent.h"
#include "UAVSimulator/Components/AltimeterComponent.h"
#include "UAVSimulator/Components/AttitudeIndicatorComponent.h"
#include "UAVSimulator/Components/CameraInclinationComponent.h"
#include "UAVSimulator/Components/LidarComponent.h"
#include "UAVSimulator/Components/DronePositionComponent.h"
#include "UAVSimulator/Components/GeoPositionDroneComponent.h"
#include "UAVSimulator/Components/CesiumSurroundingsScannerComponent.h"
#include "UAVSimulator/Components/CustomSurroundingsScannerComponent.h"

namespace
{
	/** Визначає, чи активний обраний EOnboardTargetMode для тегів ролі даного літака. AutoTracker рахується як Drone. */
	bool IsRoleActiveForOnboardMode(EOnboardTargetMode Mode, bool bIsPlayer, bool bIsTarget, bool bIsAutoTracker)
	{
		switch (Mode)
		{
		case EOnboardTargetMode::Drone:  return bIsPlayer || bIsAutoTracker;
		case EOnboardTargetMode::Target: return bIsTarget;
		case EOnboardTargetMode::None:   return false;
		}
		return false;
	}
}

AAirplane::AAirplane()
{
	PrimaryActorTick.bCanEverTick = true;

	FlightDynamics  = CreateDefaultSubobject<UFlightDynamicsComponent>(TEXT("FlightDynamics"));
	AttitudeControl = CreateDefaultSubobject<UAttitudeControlComponent>(TEXT("AttitudeControl"));

	// Керування пілота: координатор + джерела вводу (кожне реалізує IPilotInputSource).
	PilotInput    = CreateDefaultSubobject<UPilotInputComponent>(TEXT("PilotInput"));
	KeyboardInput = CreateDefaultSubobject<UKeyboardPilotInputComponent>(TEXT("KeyboardInput"));
	GamepadInput  = CreateDefaultSubobject<UGamepadPilotInputComponent>(TEXT("GamepadInput"));

	// Ground truth для стенда льотних випробувань — UActorComponent, тож кореня не потребує.
	FlightTruth = CreateDefaultSubobject<UFlightTruthComponent>(TEXT("FlightTruth"));
	Imu         = CreateDefaultSubobject<UImuComponent>(TEXT("Imu"));

	// CameraComp не є CDO — створюється динамічно в RefreshConfigurations, коли камера увімкнена.
}

void AAirplane::OnConstruction(const FTransform& Transform)
{
	Super::OnConstruction(Transform);
	UStaticMeshComponent* Mesh = FindComponentByClass<UStaticMeshComponent>();
	FlightDynamics->UpdateEditorVisualization(Mesh);
}

void AAirplane::BeginPlay()
{
	Super::BeginPlay();

	// Авто-калібрування масштабу актора за очікуваним розмахом крил реального прототипу.
	// Surfaces вже заповнені на цей момент (OnConstruction відпрацював до BeginPlay).
	if (FlightDynamics && CalibrationSettings.ExpectedWingSpanMeters > 0.0f)
	{
		const float DesignSpanCm = FlightDynamics->GetDesignWingSpanCm();
		if (DesignSpanCm > KINDA_SMALL_NUMBER)
		{
			const float TargetSpanCm = CalibrationSettings.ExpectedWingSpanMeters * 100.0f;
			SetActorScale3D(FVector(TargetSpanCm / DesignSpanCm));
		}
	}

	// Після масштабування — бо SetActorScale3D перераховує масові характеристики.
	ApplyCenterOfMassCalibration();

	// Порядок за кадр для керування:
	//   AAirplane::Tick -> UAttitudeControlComponent (ZMQ+PID, лише обчислення)
	//                   -> UPilotInputComponent (зведення + ЄДИНИЙ запис у FlightDynamics)
	//                   -> UFlightDynamicsComponent (споживання; обнуляє ControlState наприкінці тіку)
	if (PilotInput)
	{
		PilotInput->AddTickPrerequisiteActor(this);
		if (AttitudeControl) PilotInput->AddTickPrerequisiteComponent(AttitudeControl);
	}
	if (PilotInput && FlightDynamics)
	{
		FlightDynamics->AddTickPrerequisiteComponent(PilotInput);
	}

	if (UUAVSimulationSubsystem* Subsystem = GetWorld()->GetSubsystem<UUAVSimulationSubsystem>())
	{
		Subsystem->OnVisualSettingsChanged.AddUObject(this, &AAirplane::RefreshConfigurations);
		Subsystem->OnCameraSettingsChanged.AddUObject(this, &AAirplane::RefreshConfigurations);
		Subsystem->OnSensorSettingsChanged.AddUObject(this, &AAirplane::RefreshSensorSettings);
		RefreshConfigurations();
		RefreshSensorSettings();
	}
}

void AAirplane::ApplyCenterOfMassCalibration()
{
	if (!CalibrationSettings.bApplyExpectedCenterOfMass) return;

	UStaticMeshComponent* Mesh = FindComponentByClass<UStaticMeshComponent>();
	if (!Mesh || !Mesh->IsSimulatingPhysics()) return;

	const FTransform& MeshXf  = Mesh->GetComponentTransform();
	const FVector TargetWorld = GetActorTransform().TransformPosition(CalibrationSettings.ExpectedCenterOfMass);

	// 1) Базовий CoM меша без зсуву.
	Mesh->SetCenterOfMass(FVector::ZeroVector);
	const FVector BaseWorld = Mesh->GetCenterOfMass();

	// 2) Потрібний зсув у локальних осях меша (без масштабу).
	const FVector Nudge = MeshXf.InverseTransformVectorNoScale(TargetWorld - BaseWorld);
	Mesh->SetCenterOfMass(Nudge);

	// 3) Перевірка: залежно від версії рушія nudge може трактуватися з урахуванням масштабу компонента.
	//    Зв'язок лінійний, тож одна корекція за фактичним коефіцієнтом дає точне попадання.
	const FVector GotDelta = MeshXf.InverseTransformVectorNoScale(Mesh->GetCenterOfMass() - BaseWorld);
	const float   Ratio    = Nudge.IsNearlyZero() ? 1.f : GotDelta.Size() / Nudge.Size();
	if (Ratio > KINDA_SMALL_NUMBER && !FMath::IsNearlyEqual(Ratio, 1.f, 0.01f))
	{
		Mesh->SetCenterOfMass(Nudge / Ratio);
	}

	const FVector FinalLocal = GetActorTransform().InverseTransformPosition(Mesh->GetCenterOfMass());
	UE_LOG(LogUAV, Log, TEXT("AAirplane::ApplyCenterOfMassCalibration %s: ціль=%s, отримано=%s (локально, см), COMNudge=%s"),
		*GetName(), *CalibrationSettings.ExpectedCenterOfMass.ToString(), *FinalLocal.ToString(),
		*Mesh->GetBodyInstance()->COMNudge.ToString());
}

void AAirplane::CleanupWidgets()
{
	if (CameraWidget)
	{
		CameraWidget->RemoveFromParent();
		CameraWidget = nullptr;
	}

	if (TelemetryWidget)
	{
		TelemetryWidget->RemoveFromParent();
		TelemetryWidget = nullptr;
	}
}

void AAirplane::EndPlay(const EEndPlayReason::Type EndPlayReason)
{
	CleanupWidgets();
	Super::EndPlay(EndPlayReason);
}

void AAirplane::PossessedBy(AController* NewController)
{
	Super::PossessedBy(NewController);
	RefreshConfigurations();
}

void AAirplane::SetupPlayerInputComponent(UInputComponent* PlayerInputComponent)
{
	Super::SetupPlayerInputComponent(PlayerInputComponent);

	UE_LOG(LogUAV, Log, TEXT("AAirplane::SetupPlayerInputComponent на %s — InputComponent %s"),
		*GetName(), PlayerInputComponent ? TEXT("валідний") : TEXT("NULL"));

	// Кожне джерело вводу прив'язує власні осі/клавіші. Актор лишається агностичним
	// до конкретних пристроїв — так само, як SensorBusComponent агностичний до сенсорів.
	int32 SourceCount = 0;
	for (UActorComponent* Comp : GetComponents())
	{
		if (Comp && Comp->Implements<UPilotInputSource>())
		{
			if (IPilotInputSource* Source = Cast<IPilotInputSource>(Comp))
			{
				UE_LOG(LogUAV, Log, TEXT("  BindInput -> джерело '%s'"), *Source->GetInputSourceId().ToString());
				Source->BindInput(PlayerInputComponent);
				++SourceCount;
			}
		}
	}
	UE_LOG(LogUAV, Log, TEXT("AAirplane::SetupPlayerInputComponent — прив'язано джерел: %d"), SourceCount);
}

void AAirplane::RefreshConfigurations()
{
	UUAVSimulationSubsystem* Subsystem = GetWorld()->GetSubsystem<UUAVSimulationSubsystem>();
	if (!Subsystem) return;

	const bool bIsPlayer      = ActorHasTag(FName("Player"));
	const bool bIsTarget      = ActorHasTag(FName("Target"));
	const bool bIsAutoTracker = ActorHasTag(FName("AutoTracker"));

	const bool bNiagaraActive = (bIsPlayer      && Subsystem->bEnableVisualsForPlayer)
	                  || (bIsTarget      && Subsystem->bEnableVisualsForTarget)
	                  || (bIsAutoTracker && Subsystem->bEnableVisualsForPlayer);

	const bool bCameraActive = IsRoleActiveForOnboardMode(Subsystem->OnboardCameraMode, bIsPlayer, bIsTarget, bIsAutoTracker);

	TArray<UAerodynamicSurfaceSC*> Surfaces;
	GetComponents<UAerodynamicSurfaceSC>(Surfaces);
	for (UAerodynamicSurfaceSC* Surface : Surfaces)
	{
		Surface->SetNiagaraActive(bNiagaraActive);
	}

	// Створюємо компонент камери лише тоді, коли він справді потрібен.
	if (bCameraActive && !CameraComp)
	{
		CameraComp = NewObject<UUAVCameraComponent>(this, TEXT("CameraComp"));
		CameraComp->RegisterComponent();
	}

	if (CameraComp)
	{
		CameraComp->SetCameraProcessingEnabled(bCameraActive);
		CameraComp->ApplyExposureSettings(
			Subsystem->bCameraManualExposure,
			Subsystem->CameraISO,
			Subsystem->CameraShutterSpeed,
			Subsystem->CameraApertureFStop,
			Subsystem->CameraExposureBias);
	}

	if (bCameraActive && CameraWidgetClass && !CameraWidget)
	{
		// Для локально керованої пешки використовуємо її власний PC; для цілі — перший PC світу,
		// щоб гравець-переслідувач бачив відео з камери цілі на своєму HUD.
		APlayerController* PC = IsLocallyControlled()
			? Cast<APlayerController>(GetController())
			: GetWorld()->GetFirstPlayerController();

		if (PC)
		{
			CameraWidget = CreateWidget<UUserWidget>(PC, CameraWidgetClass);
			if (CameraWidget)
			{
				if (UCameraViewWidget* CameraViewWidget = Cast<UCameraViewWidget>(CameraWidget))
				{
					CameraViewWidget->SetAirplane(this);
				}
				CameraWidget->AddToViewport();
				if (AUAVSimulatorPlayerController* UAVPC = Cast<AUAVSimulatorPlayerController>(PC))
				{
					UAVPC->RegisterCameraWidget(CameraWidget);
				}
			}
		}
	}
	else if (!bCameraActive && CameraWidget)
	{
		CameraWidget->RemoveFromParent();
		CameraWidget = nullptr;
	}

	// Телеметричний HUD завжди належить лише пешці, якою керують саме зараз — на відміну від
	// віджета камери, він ніколи не показується для цілі/переслідувача на чужому PC.
	if (TelemetryWidgetClass && !TelemetryWidget && IsLocallyControlled())
	{
		if (APlayerController* PC = Cast<APlayerController>(GetController()))
		{
			TelemetryWidget = CreateWidget<UUserWidget>(PC, TelemetryWidgetClass);
			if (TelemetryWidget)
			{
				if (UAirplaneTelemetryWidget* TelemetryView = Cast<UAirplaneTelemetryWidget>(TelemetryWidget))
				{
					TelemetryView->SetAirplane(this);
				}
				TelemetryWidget->AddToViewport();
			}
		}
	}
	else if (!IsLocallyControlled() && TelemetryWidget)
	{
		TelemetryWidget->RemoveFromParent();
		TelemetryWidget = nullptr;
	}
}

void AAirplane::Tick(float DeltaTime)
{
	Super::Tick(DeltaTime);

	if (FlightDynamics)
	{
		UE_LOG(LogUAV, Log, TEXT("[SpeedDebug] Airspeed=%.3f m/s (GetAirspeedMs()=%.3f, GetAirspeedKmh()=%.3f) Position=%s"),
			FlightDynamics->GetAirspeed(),
			GetAirspeedMs(),
			GetAirspeedKmh(),
			*GetActorLocation().ToString());
	}
}

void AAirplane::RefreshSensorSettings()
{
	UUAVSimulationSubsystem* Subsystem = GetWorld()->GetSubsystem<UUAVSimulationSubsystem>();
	if (!Subsystem) return;

	const bool bIsPlayer      = ActorHasTag(FName("Player"));
	const bool bIsTarget      = ActorHasTag(FName("Target"));
	const bool bIsAutoTracker = ActorHasTag(FName("AutoTracker"));
	const bool bSensorsActive = IsRoleActiveForOnboardMode(Subsystem->SensorsMode, bIsPlayer, bIsTarget, bIsAutoTracker);

	if (UAltimeterComponent* C = FindComponentByClass<UAltimeterComponent>())
		C->bSensorEnabled = bSensorsActive && Subsystem->bEnableSensorAltimeter;

	if (UAttitudeIndicatorComponent* C = FindComponentByClass<UAttitudeIndicatorComponent>())
		C->bSensorEnabled = bSensorsActive && Subsystem->bEnableSensorAttitudeIndicator;

	if (Imu)
		Imu->bSensorEnabled = bSensorsActive && Subsystem->bEnableSensorAttitudeIndicator;

	if (UCameraInclinationComponent* C = FindComponentByClass<UCameraInclinationComponent>())
		C->bSensorEnabled = bSensorsActive && Subsystem->bEnableSensorCameraInclination;

	if (ULidarComponent* C = FindComponentByClass<ULidarComponent>())
		C->bSensorEnabled = bSensorsActive && Subsystem->bEnableSensorLidar;

	if (UCameraFrameComponent* C = FindComponentByClass<UCameraFrameComponent>())
		C->bSensorEnabled = bSensorsActive && Subsystem->bEnableSensorCameraFrame;

	if (UCameraAltitudeComponent* C = FindComponentByClass<UCameraAltitudeComponent>())
		C->bSensorEnabled = bSensorsActive && Subsystem->bEnableSensorCameraAltitude;

	if (USegmentationMaskCameraComponent* C = FindComponentByClass<USegmentationMaskCameraComponent>())
		C->bSensorEnabled = bSensorsActive && Subsystem->bEnableSensorSegmentationMask;

	if (UBBoxDetectionComponent* C = FindComponentByClass<UBBoxDetectionComponent>())
		C->bSensorEnabled = bSensorsActive && Subsystem->bEnableSensorBBoxDetection;

	if (UDronePositionComponent* C = FindComponentByClass<UDronePositionComponent>())
		C->bSensorEnabled = bSensorsActive && Subsystem->bEnableSensorPosition;

	if (UGeoPositionDroneComponent* C = FindComponentByClass<UGeoPositionDroneComponent>())
		C->bSensorEnabled = bSensorsActive && Subsystem->bEnableSensorGeoPosition;

	if (UCesiumSurroundingsScannerComponent* C = FindComponentByClass<UCesiumSurroundingsScannerComponent>())
		C->bSensorEnabled = bSensorsActive && Subsystem->bEnableSensorCesiumSurroundings;

	if (UCustomSurroundingsScannerComponent* C = FindComponentByClass<UCustomSurroundingsScannerComponent>())
		C->bSensorEnabled = bSensorsActive && Subsystem->bEnableSensorCustomSurroundings;

	// Автопілотований літак — об'єкт випробувань стенда: truth потрібен йому незалежно від SensorsMode.
	if (FlightTruth)
		FlightTruth->bSensorEnabled = Subsystem->bEnableSensorFlightTruth && (bSensorsActive || bIsAutoTracker);
}

UTexture2D* AAirplane::GetCameraOutputTexture() const
{
	return CameraComp ? CameraComp->OutputTexture : nullptr;
}

float AAirplane::GetAirspeedMs() const
{
	return FlightDynamics ? FlightDynamics->GetAirspeed() : 0.0f;
}

float AAirplane::GetAirspeedKmh() const
{
	return GetAirspeedMs() * 3.6f;
}

float AAirplane::GetThrottle01() const
{
	return FlightDynamics ? FlightDynamics->CurrentThrottle : 0.0f;
}

float AAirplane::GetThrustN() const
{
	return FlightDynamics ? FlightDynamics->CurrentThrustN : 0.0f;
}

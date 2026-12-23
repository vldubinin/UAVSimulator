#include "SyntheticDataSectionWidget.h"
#include "UAVSimulator/DatasetGen/DroneDatasetGeneratorActor.h"
#include "UAVSimulator/DatasetGen/DroneKeyPointDatasetActor.h"
#include "UAVSimulator/DatasetGen/SceneObjectDatasetActor.h"
#include "UAVSimulator/DatasetGen/YoloMarkerDatasetActor.h"
#include "UAVSimulator/UAVSimulatorGameModeBase.h"
#include "Components/Button.h"
#include "Components/CheckBox.h"
#include "Components/EditableTextBox.h"
#include "Components/SpinBox.h"
#include "Kismet/GameplayStatics.h"
#include "Misc/Paths.h"
#include "UAVSimulator/Save/SyntheticDataSettingsSave.h"

const FString USyntheticDataSectionWidget::SyntheticDataSaveSlotName = TEXT("SyntheticDataSettings");

void USyntheticDataSectionWidget::NativeConstruct()
{
	Super::NativeConstruct();

	LoadAndApplySavedSettings();
	SyncFromActors();

	SegmentationMaskCB->OnCheckStateChanged.AddDynamic(this, &USyntheticDataSectionWidget::OnSegmentationMaskChanged);
	BBoxDetectionCB->OnCheckStateChanged.AddDynamic(this, &USyntheticDataSectionWidget::OnBBoxDetectionChanged);
	RunSphericalContourBtn->OnClicked.AddDynamic(this, &USyntheticDataSectionWidget::OnRunSphericalContourClicked);
	RunKPointDetectionBtn->OnClicked.AddDynamic(this, &USyntheticDataSectionWidget::OnRunKPointDetectionClicked);
	RunSceneObjectExportBtn->OnClicked.AddDynamic(this, &USyntheticDataSectionWidget::OnRunSceneObjectExportClicked);
	SphericalContourFilePathTextBox->OnTextCommitted.AddDynamic(this, &USyntheticDataSectionWidget::OnSphericalContourPathCommitted);
	KPointDetectionBtnTextBox->OnTextCommitted.AddDynamic(this, &USyntheticDataSectionWidget::OnKPointDetectionPathCommitted);
	SceneObjectExportPathTextBox->OnTextCommitted.AddDynamic(this, &USyntheticDataSectionWidget::OnSceneObjectExportPathCommitted);

	if (RunMarkerDatasetBtn)
		RunMarkerDatasetBtn->OnClicked.AddDynamic(this, &USyntheticDataSectionWidget::OnRunMarkerDatasetClicked);
	if (MarkerDatasetPathTextBox)
		MarkerDatasetPathTextBox->OnTextCommitted.AddDynamic(this, &USyntheticDataSectionWidget::OnMarkerDatasetPathCommitted);
	if (CheckBoxMarkerCameraRoll)
		CheckBoxMarkerCameraRoll->OnCheckStateChanged.AddDynamic(this, &USyntheticDataSectionWidget::OnMarkerCameraRollToggled);
	if (SpinBoxMarkerCameraRoll)
		SpinBoxMarkerCameraRoll->OnValueCommitted.AddDynamic(this, &USyntheticDataSectionWidget::OnMarkerCameraRollCommitted);
}

void USyntheticDataSectionWidget::OnSectionActivated_Implementation()
{
	SyncFromActors();
}

void USyntheticDataSectionWidget::SyncFromActors()
{
	if (ADroneDatasetGeneratorActor* Actor = GetDatasetActor())
	{
		// Показуємо базову теку (прибираємо ім'я файлу, щоб відобразити лише директорію)
		const FString BasePath = FPaths::GetPath(Actor->OutputJsonPath);
		SphericalContourFilePathTextBox->SetText(FText::FromString(BasePath));
	}

	if (ADroneKeyPointDatasetActor* Actor = GetKeyPointActor())
	{
		KPointDetectionBtnTextBox->SetText(FText::FromString(Actor->OutputJsonPath));
	}

	if (ASceneObjectDatasetActor* Actor = GetSceneObjectActor())
	{
		SceneObjectExportPathTextBox->SetText(FText::FromString(Actor->OutputJsonPath));
	}

	if (AYoloMarkerDatasetActor* Actor = GetMarkerDatasetActor())
	{
		if (MarkerDatasetPathTextBox)
			MarkerDatasetPathTextBox->SetText(FText::FromString(Actor->OutputRootDir));
		if (CheckBoxMarkerCameraRoll)
			CheckBoxMarkerCameraRoll->SetIsChecked(Actor->bRandomizeCameraRoll);
		if (SpinBoxMarkerCameraRoll)
			SpinBoxMarkerCameraRoll->SetValue(Actor->MaxCameraRollDeg);
	}
}

void USyntheticDataSectionWidget::OnRunSphericalContourClicked()
{
	if (ADroneDatasetGeneratorActor* Actor = GetDatasetActor())
	{
		Actor->GenerateDataset();
	}
}

void USyntheticDataSectionWidget::OnRunKPointDetectionClicked()
{
	if (ADroneKeyPointDatasetActor* Actor = GetKeyPointActor())
	{
		Actor->ExportKeyPoints();
	}
}

void USyntheticDataSectionWidget::OnRunSceneObjectExportClicked()
{
	if (ASceneObjectDatasetActor* Actor = GetSceneObjectActor())
	{
		Actor->ExportSceneObjects();
	}
}

void USyntheticDataSectionWidget::OnRunMarkerDatasetClicked()
{
	if (AYoloMarkerDatasetActor* Actor = GetMarkerDatasetActor())
	{
		Actor->GenerateDataset();
	}
}

void USyntheticDataSectionWidget::OnMarkerDatasetPathCommitted(const FText& Text, ETextCommit::Type /*CommitType*/)
{
	if (AYoloMarkerDatasetActor* Actor = GetMarkerDatasetActor())
	{
		Actor->OutputRootDir = Text.ToString();
	}
	SaveCurrentSettings();
}

void USyntheticDataSectionWidget::OnMarkerCameraRollToggled(bool bIsChecked)
{
	if (AYoloMarkerDatasetActor* Actor = GetMarkerDatasetActor())
		Actor->bRandomizeCameraRoll = bIsChecked;
	SaveCurrentSettings();
}

void USyntheticDataSectionWidget::OnMarkerCameraRollCommitted(float Value, ETextCommit::Type /*CommitType*/)
{
	if (AYoloMarkerDatasetActor* Actor = GetMarkerDatasetActor())
		Actor->MaxCameraRollDeg = FMath::Clamp(Value, 0.0f, 90.0f);
	SaveCurrentSettings();
}

void USyntheticDataSectionWidget::OnSphericalContourPathCommitted(const FText& Text, ETextCommit::Type /*CommitType*/)
{
	ADroneDatasetGeneratorActor* Actor = GetDatasetActor();
	if (!Actor) return;

	const FString BasePath = Text.ToString();
	Actor->OutputJsonPath = FPaths::Combine(BasePath, TEXT("template.json"));
	Actor->OutputImageDir = FPaths::Combine(BasePath, TEXT("images"));
	SaveCurrentSettings();
}

void USyntheticDataSectionWidget::OnKPointDetectionPathCommitted(const FText& Text, ETextCommit::Type /*CommitType*/)
{
	if (ADroneKeyPointDatasetActor* Actor = GetKeyPointActor())
	{
		Actor->OutputJsonPath = Text.ToString();
	}
	SaveCurrentSettings();
}

void USyntheticDataSectionWidget::OnSceneObjectExportPathCommitted(const FText& Text, ETextCommit::Type /*CommitType*/)
{
	if (ASceneObjectDatasetActor* Actor = GetSceneObjectActor())
	{
		Actor->OutputJsonPath = Text.ToString();
	}
	SaveCurrentSettings();
}

ADroneDatasetGeneratorActor* USyntheticDataSectionWidget::GetDatasetActor() const
{
	if (UWorld* World = GetWorld())
	{
		return Cast<ADroneDatasetGeneratorActor>(
			UGameplayStatics::GetActorOfClass(World, ADroneDatasetGeneratorActor::StaticClass()));
	}
	return nullptr;
}

ADroneKeyPointDatasetActor* USyntheticDataSectionWidget::GetKeyPointActor() const
{
	if (UWorld* World = GetWorld())
	{
		return Cast<ADroneKeyPointDatasetActor>(
			UGameplayStatics::GetActorOfClass(World, ADroneKeyPointDatasetActor::StaticClass()));
	}
	return nullptr;
}

ASceneObjectDatasetActor* USyntheticDataSectionWidget::GetSceneObjectActor() const
{
	if (UWorld* World = GetWorld())
	{
		return Cast<ASceneObjectDatasetActor>(UGameplayStatics::GetActorOfClass(World, ASceneObjectDatasetActor::StaticClass()));
	}
	return nullptr;
}

AYoloMarkerDatasetActor* USyntheticDataSectionWidget::GetMarkerDatasetActor() const
{
	if (UWorld* World = GetWorld())
	{
		return Cast<AYoloMarkerDatasetActor>(
			UGameplayStatics::GetActorOfClass(World, AYoloMarkerDatasetActor::StaticClass()));
	}
	return nullptr;
}

AUAVSimulatorGameModeBase* USyntheticDataSectionWidget::GetGameMode() const
{
	if (UWorld* World = GetWorld())
	{
		return Cast<AUAVSimulatorGameModeBase>(World->GetAuthGameMode());
	}
	return nullptr;
}


void USyntheticDataSectionWidget::OnSegmentationMaskChanged(bool bIsChecked)
{
	if (AUAVSimulatorGameModeBase* GM = GetGameMode())
		GM->bEnableSensorSegmentationMask = bIsChecked;
	SaveCurrentSettings();
}


void USyntheticDataSectionWidget::OnBBoxDetectionChanged(bool bIsChecked)
{
	if (AUAVSimulatorGameModeBase* GM = GetGameMode())
		GM->bEnableSensorBBoxDetection = bIsChecked;
	SaveCurrentSettings();
}

void USyntheticDataSectionWidget::LoadAndApplySavedSettings()
{
	USyntheticDataSettingsSave* Save = Cast<USyntheticDataSettingsSave>(
		UGameplayStatics::LoadGameFromSlot(SyntheticDataSaveSlotName, /*UserIndex=*/0));
	if (!Save)
		return;

	if (ADroneDatasetGeneratorActor* Actor = GetDatasetActor())
	{
		if (!Save->SphericalContourBasePath.IsEmpty())
		{
			Actor->OutputJsonPath = FPaths::Combine(Save->SphericalContourBasePath, TEXT("template.json"));
			Actor->OutputImageDir = FPaths::Combine(Save->SphericalContourBasePath, TEXT("images"));
		}
	}

	if (ADroneKeyPointDatasetActor* Actor = GetKeyPointActor())
	{
		if (!Save->KeyPointOutputJsonPath.IsEmpty())
			Actor->OutputJsonPath = Save->KeyPointOutputJsonPath;
	}

	if (ASceneObjectDatasetActor* Actor = GetSceneObjectActor())
	{
		if (!Save->SceneObjectOutputJsonPath.IsEmpty())
			Actor->OutputJsonPath = Save->SceneObjectOutputJsonPath;
	}

	if (AYoloMarkerDatasetActor* Actor = GetMarkerDatasetActor())
	{
		if (!Save->MarkerDatasetBasePath.IsEmpty())
			Actor->OutputRootDir = Save->MarkerDatasetBasePath;
		Actor->bRandomizeCameraRoll = Save->bMarkerRandomizeCameraRoll;
		Actor->MaxCameraRollDeg     = Save->MarkerMaxCameraRollDeg;
	}

	if (AUAVSimulatorGameModeBase* GM = GetGameMode())
	{
		GM->bEnableSensorSegmentationMask = Save->bEnableSensorSegmentationMask;
		GM->bEnableSensorBBoxDetection    = Save->bEnableSensorBBoxDetection;
	}
}

void USyntheticDataSectionWidget::SaveCurrentSettings()
{
	USyntheticDataSettingsSave* Save = Cast<USyntheticDataSettingsSave>(
		UGameplayStatics::CreateSaveGameObject(USyntheticDataSettingsSave::StaticClass()));

	if (ADroneDatasetGeneratorActor* Actor = GetDatasetActor())
	{
		Save->SphericalContourBasePath = FPaths::GetPath(Actor->OutputJsonPath);
	}

	if (ADroneKeyPointDatasetActor* Actor = GetKeyPointActor())
	{
		Save->KeyPointOutputJsonPath = Actor->OutputJsonPath;
	}

	if (ASceneObjectDatasetActor* Actor = GetSceneObjectActor())
	{
		Save->SceneObjectOutputJsonPath = Actor->OutputJsonPath;
	}

	if (AYoloMarkerDatasetActor* Actor = GetMarkerDatasetActor())
	{
		Save->MarkerDatasetBasePath      = Actor->OutputRootDir;
		Save->bMarkerRandomizeCameraRoll = Actor->bRandomizeCameraRoll;
		Save->MarkerMaxCameraRollDeg     = Actor->MaxCameraRollDeg;
	}

	if (AUAVSimulatorGameModeBase* GM = GetGameMode())
	{
		Save->bEnableSensorSegmentationMask = GM->bEnableSensorSegmentationMask;
		Save->bEnableSensorBBoxDetection    = GM->bEnableSensorBBoxDetection;
	}

	UGameplayStatics::SaveGameToSlot(Save, SyntheticDataSaveSlotName, /*UserIndex=*/0);
}
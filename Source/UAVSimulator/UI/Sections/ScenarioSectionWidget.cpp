#include "ScenarioSectionWidget.h"
#include "UAVSimulator/UAVSimulatorGameModeBase.h"
#include "UAVSimulator/Actor/Airplane.h"
#include "UAVSimulator/Util/AircraftCatalog.h"
#include "Components/CheckBox.h"
#include "Components/ComboBoxString.h"
#include "Components/EditableText.h"
#include "Components/SpinBox.h"
#include "Components/TextBlock.h"
#include "Components/Widget.h"
#include "Kismet/GameplayStatics.h"
#include "UAVSimulator/Save/ScenarioSettingsSave.h"

const FString UScenarioSectionWidget::ScenarioSaveSlotName = TEXT("ScenarioSettings");

void UScenarioSectionWidget::NativeConstruct()
{
	Super::NativeConstruct();

	PopulateModeComboBox();
	PopulateOnboardModeComboBoxes();
	PopulateAircraftComboBoxes();
	LoadAndApplySavedSettings();
	SyncFromGameMode();

	ComboBoxMode->OnSelectionChanged.AddDynamic(this, &UScenarioSectionWidget::OnModeSelectionChanged);
	EditableTextTrajectoryName->OnTextCommitted.AddDynamic(this, &UScenarioSectionWidget::OnTrajectoryNameCommitted);
	SpinBoxOffsetDistance->OnValueChanged.AddDynamic(this, &UScenarioSectionWidget::OnOffsetDistanceChanged);
	ComboBoxOnboardCameraMode->OnSelectionChanged.AddDynamic(this, &UScenarioSectionWidget::OnOnboardCameraModeSelectionChanged);
	ComboBoxSensorsMode->OnSelectionChanged.AddDynamic(this, &UScenarioSectionWidget::OnSensorsModeSelectionChanged);
	if (ComboBoxTrackerAircraft)
		ComboBoxTrackerAircraft->OnSelectionChanged.AddDynamic(this, &UScenarioSectionWidget::OnTrackerAircraftSelectionChanged);
	if (ComboBoxTargetAircraft)
		ComboBoxTargetAircraft->OnSelectionChanged.AddDynamic(this, &UScenarioSectionWidget::OnTargetAircraftSelectionChanged);
	if (CheckBoxOverrideRecordedTarget)
		CheckBoxOverrideRecordedTarget->OnCheckStateChanged.AddDynamic(this, &UScenarioSectionWidget::OnOverrideRecordedTargetChanged);
}

void UScenarioSectionWidget::PopulateAircraftComboBoxes()
{
	const TArray<FAircraftCatalogEntry> Aircraft = AircraftCatalog::GetAll();
	for (UComboBoxString* ComboBox : { ComboBoxTrackerAircraft.Get(), ComboBoxTargetAircraft.Get() })
	{
		if (!ComboBox) continue;
		ComboBox->ClearOptions();
		for (const FAircraftCatalogEntry& Entry : Aircraft)
			ComboBox->AddOption(Entry.Name);
	}
}

void UScenarioSectionWidget::PopulateOnboardModeComboBoxes()
{
	for (UComboBoxString* ComboBox : { ComboBoxOnboardCameraMode, ComboBoxSensorsMode })
	{
		ComboBox->ClearOptions();
		ComboBox->AddOption(OnboardTargetModeToString(EOnboardTargetMode::Drone));
		ComboBox->AddOption(OnboardTargetModeToString(EOnboardTargetMode::Target));
		ComboBox->AddOption(OnboardTargetModeToString(EOnboardTargetMode::None));
	}
}

void UScenarioSectionWidget::PopulateModeComboBox()
{
	ComboBoxMode->ClearOptions();
	ComboBoxMode->AddOption(ModeToString(ESimulatorMode::RecordTarget));
	ComboBoxMode->AddOption(ModeToString(ESimulatorMode::PlaybackAndTrack));
	ComboBoxMode->AddOption(ModeToString(ESimulatorMode::PlaybackAndAutoTrack));
	ComboBoxMode->AddOption(ModeToString(ESimulatorMode::AutoTrack));
	ComboBoxMode->AddOption(ModeToString(ESimulatorMode::Playback));
	ComboBoxMode->AddOption(ModeToString(ESimulatorMode::Free));
}

void UScenarioSectionWidget::SyncFromGameMode()
{
	AUAVSimulatorGameModeBase* GM = GetGameMode();
	if (!GM) return;

	ComboBoxMode->SetSelectedOption(ModeToString(GM->CurrentSimulatorMode));
	EditableTextTrajectoryName->SetText(FText::FromString(GM->ScenarioSlotName));
	SpinBoxOffsetDistance->SetValue(GM->TargetSpawnOffsetDistance);
	RefreshOffsetVisibility(GM->CurrentSimulatorMode);
	RefreshTrajectoryNameVisibility(GM->CurrentSimulatorMode);
	ComboBoxOnboardCameraMode->SetSelectedOption(OnboardTargetModeToString(GM->OnboardCameraMode));
	ComboBoxSensorsMode->SetSelectedOption(OnboardTargetModeToString(GM->SensorsMode));
	if (ComboBoxTrackerAircraft)
		ComboBoxTrackerAircraft->SetSelectedOption(AircraftCatalog::GetName(GM->TrackerAirplaneClass));
	if (ComboBoxTargetAircraft)
		ComboBoxTargetAircraft->SetSelectedOption(AircraftCatalog::GetName(GM->TargetAirplaneClass));
	if (CheckBoxOverrideRecordedTarget)
		CheckBoxOverrideRecordedTarget->SetIsChecked(GM->bOverrideRecordedTargetClass);
}

void UScenarioSectionWidget::RefreshOffsetVisibility(ESimulatorMode Mode)
{
	const bool bVisible = Mode == ESimulatorMode::PlaybackAndTrack || Mode == ESimulatorMode::Playback;
	PanelOffsetDistance->SetVisibility(bVisible ? ESlateVisibility::Visible : ESlateVisibility::Collapsed);
	TargetOffsetDistanceText->SetVisibility(bVisible ? ESlateVisibility::Visible : ESlateVisibility::Collapsed);
}

void UScenarioSectionWidget::RefreshTrajectoryNameVisibility(ESimulatorMode Mode)
{
	// Назва траєкторії не потрібна у режимах Free та Auto Track.
	const bool bVisible = Mode != ESimulatorMode::Free && Mode != ESimulatorMode::AutoTrack;
	EditableTextTrajectoryName->SetVisibility(bVisible ? ESlateVisibility::Visible : ESlateVisibility::Collapsed);
	TrajectoryName->SetVisibility(bVisible ? ESlateVisibility::Visible : ESlateVisibility::Collapsed);
}

void UScenarioSectionWidget::OnModeSelectionChanged(FString SelectedItem, ESelectInfo::Type /*SelectionType*/)
{
	AUAVSimulatorGameModeBase* GM = GetGameMode();
	if (!GM) return;

	const ESimulatorMode NewMode = StringToMode(SelectedItem);
	GM->CurrentSimulatorMode = NewMode;
	RefreshOffsetVisibility(NewMode);
	RefreshTrajectoryNameVisibility(NewMode);
	SaveCurrentSettings();
}

void UScenarioSectionWidget::OnTrajectoryNameCommitted(const FText& Text, ETextCommit::Type /*CommitType*/)
{
	if (AUAVSimulatorGameModeBase* GM = GetGameMode())
	{
		GM->ScenarioSlotName = Text.ToString();
	}
	SaveCurrentSettings();
}

void UScenarioSectionWidget::OnOffsetDistanceChanged(float Value)
{
	if (AUAVSimulatorGameModeBase* GM = GetGameMode())
	{
		GM->TargetSpawnOffsetDistance = Value;
	}
	SaveCurrentSettings();
}

void UScenarioSectionWidget::OnOnboardCameraModeSelectionChanged(FString SelectedItem, ESelectInfo::Type /*SelectionType*/)
{
	if (AUAVSimulatorGameModeBase* GM = GetGameMode())
	{
		GM->OnboardCameraMode = StringToOnboardTargetMode(SelectedItem);
	}
	SaveCurrentSettings();
}

void UScenarioSectionWidget::OnSensorsModeSelectionChanged(FString SelectedItem, ESelectInfo::Type /*SelectionType*/)
{
	if (AUAVSimulatorGameModeBase* GM = GetGameMode())
	{
		GM->SensorsMode = StringToOnboardTargetMode(SelectedItem);
	}
	SaveCurrentSettings();
}

void UScenarioSectionWidget::OnTrackerAircraftSelectionChanged(FString SelectedItem, ESelectInfo::Type SelectionType)
{
	if (SelectionType == ESelectInfo::Direct) return; // програмна синхронізація, а не вибір користувача
	AUAVSimulatorGameModeBase* GM = GetGameMode();
	const TSubclassOf<AAirplane> Selected = AircraftCatalog::Resolve(SelectedItem);
	if (!GM || !Selected) return;
	GM->TrackerAirplaneClass = Selected;
	SaveCurrentSettings();
}

void UScenarioSectionWidget::OnTargetAircraftSelectionChanged(FString SelectedItem, ESelectInfo::Type SelectionType)
{
	if (SelectionType == ESelectInfo::Direct) return;
	AUAVSimulatorGameModeBase* GM = GetGameMode();
	const TSubclassOf<AAirplane> Selected = AircraftCatalog::Resolve(SelectedItem);
	if (!GM || !Selected) return;
	GM->TargetAirplaneClass = Selected;
	SaveCurrentSettings();
}

void UScenarioSectionWidget::OnOverrideRecordedTargetChanged(bool bIsChecked)
{
	if (AUAVSimulatorGameModeBase* GM = GetGameMode())
	{
		GM->bOverrideRecordedTargetClass = bIsChecked;
	}
	SaveCurrentSettings();
}

void UScenarioSectionWidget::OnSectionActivated_Implementation()
{
	SyncFromGameMode();
}

void UScenarioSectionWidget::LoadAndApplySavedSettings()
{
	UScenarioSettingsSave* Save = Cast<UScenarioSettingsSave>(
		UGameplayStatics::LoadGameFromSlot(ScenarioSaveSlotName, /*UserIndex=*/0));
	if (!Save)
		return;

	AUAVSimulatorGameModeBase* GM = GetGameMode();
	if (!GM)
		return;

	GM->CurrentSimulatorMode      = Save->CurrentSimulatorMode;
	GM->ScenarioSlotName          = Save->ScenarioSlotName;
	GM->TargetSpawnOffsetDistance = Save->TargetSpawnOffsetDistance;
	GM->OnboardCameraMode         = Save->OnboardCameraMode;
	GM->SensorsMode               = Save->SensorsMode;
	GM->bOverrideRecordedTargetClass = Save->bOverrideRecordedTargetClass;
	// Збережений літак міг зникнути з проєкту — тоді лишається клас із Blueprint GameMode.
	if (const TSubclassOf<AAirplane> Tracker = AircraftCatalog::Resolve(Save->TrackerAirplaneClassPath))
		GM->TrackerAirplaneClass = Tracker;
	if (const TSubclassOf<AAirplane> Target = AircraftCatalog::Resolve(Save->TargetAirplaneClassPath))
		GM->TargetAirplaneClass = Target;
}

void UScenarioSectionWidget::SaveCurrentSettings()
{
	AUAVSimulatorGameModeBase* GM = GetGameMode();
	if (!GM)
		return;

	UScenarioSettingsSave* Save = Cast<UScenarioSettingsSave>(
		UGameplayStatics::CreateSaveGameObject(UScenarioSettingsSave::StaticClass()));

	Save->CurrentSimulatorMode      = GM->CurrentSimulatorMode;
	Save->ScenarioSlotName          = GM->ScenarioSlotName;
	Save->TargetSpawnOffsetDistance = GM->TargetSpawnOffsetDistance;
	Save->OnboardCameraMode         = GM->OnboardCameraMode;
	Save->SensorsMode               = GM->SensorsMode;
	Save->TrackerAirplaneClassPath  = GetPathNameSafe(GM->TrackerAirplaneClass);
	Save->TargetAirplaneClassPath   = GetPathNameSafe(GM->TargetAirplaneClass);
	Save->bOverrideRecordedTargetClass = GM->bOverrideRecordedTargetClass;

	UGameplayStatics::SaveGameToSlot(Save, ScenarioSaveSlotName, /*UserIndex=*/0);
}

AUAVSimulatorGameModeBase* UScenarioSectionWidget::GetGameMode() const
{
	if (UWorld* World = GetWorld())
	{
		return Cast<AUAVSimulatorGameModeBase>(World->GetAuthGameMode());
	}
	return nullptr;
}

FString UScenarioSectionWidget::ModeToString(ESimulatorMode Mode)
{
	switch (Mode)
	{
	case ESimulatorMode::RecordTarget:     return TEXT("Record Target");
	case ESimulatorMode::PlaybackAndTrack: return TEXT("Playback and Track");
	case ESimulatorMode::Playback:         return TEXT("Playback");
	case ESimulatorMode::PlaybackAndAutoTrack:         return TEXT("Playback and Auto Track");
	case ESimulatorMode::AutoTrack:        return TEXT("Auto Track");
	case ESimulatorMode::Free:              return TEXT("Free");
	}
	return TEXT("Record Target");
}

ESimulatorMode UScenarioSectionWidget::StringToMode(const FString& Str)
{
	if (Str == TEXT("Playback and Track")) return ESimulatorMode::PlaybackAndTrack;
	if (Str == TEXT("Playback"))           return ESimulatorMode::Playback;
	if (Str == TEXT("Playback and Auto Track"))           return ESimulatorMode::PlaybackAndAutoTrack;
	if (Str == TEXT("Auto Track"))         return ESimulatorMode::AutoTrack;
	if (Str == TEXT("Free"))               return ESimulatorMode::Free;
	return ESimulatorMode::RecordTarget;
}

FString UScenarioSectionWidget::OnboardTargetModeToString(EOnboardTargetMode Mode)
{
	switch (Mode)
	{
	case EOnboardTargetMode::Drone:  return TEXT("Drone");
	case EOnboardTargetMode::Target: return TEXT("Target");
	case EOnboardTargetMode::None:   return TEXT("None");
	}
	return TEXT("Drone");
}

EOnboardTargetMode UScenarioSectionWidget::StringToOnboardTargetMode(const FString& Str)
{
	if (Str == TEXT("Target")) return EOnboardTargetMode::Target;
	if (Str == TEXT("None"))   return EOnboardTargetMode::None;
	return EOnboardTargetMode::Drone;
}

#include "ScenarioSectionWidget.h"
#include "UAVSimulator/UAVSimulatorGameModeBase.h"
#include "UAVSimulator/Actor/Airplane.h"
#include "UAVSimulator/Util/AircraftCatalog.h"
#include "Components/ComboBoxString.h"
#include "Components/EditableText.h"
#include "Components/SpinBox.h"
#include "Components/TextBlock.h"
#include "Components/Widget.h"
#include "Kismet/GameplayStatics.h"
#include "UAVSimulator/Save/ScenarioSettingsSave.h"

const FString UScenarioSectionWidget::ScenarioSaveSlotName = TEXT("ScenarioSettings");
const FString UScenarioSectionWidget::TargetFromScenarioOption = TEXT("Зі сценарію");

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
}

void UScenarioSectionWidget::PopulateAircraftComboBoxes()
{
	const TArray<FAircraftCatalogEntry> Aircraft = AircraftCatalog::GetAll();
	for (UComboBoxString* ComboBox : { ComboBoxTrackerAircraft.Get(), ComboBoxTargetAircraft.Get() })
	{
		if (!ComboBox) continue;
		ComboBox->ClearOptions();
		if (ComboBox == ComboBoxTargetAircraft)
			ComboBox->AddOption(TargetFromScenarioOption);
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
	RefreshTargetAircraftVisibility();
	ComboBoxOnboardCameraMode->SetSelectedOption(OnboardTargetModeToString(GM->OnboardCameraMode));
	ComboBoxSensorsMode->SetSelectedOption(OnboardTargetModeToString(GM->SensorsMode));
	if (ComboBoxTrackerAircraft)
		ComboBoxTrackerAircraft->SetSelectedOption(AircraftCatalog::GetName(GM->TrackerAirplaneClass));
	if (ComboBoxTargetAircraft)
		ComboBoxTargetAircraft->SetSelectedOption(GM->bOverrideRecordedTargetClass
			? AircraftCatalog::GetName(GM->TargetAirplaneClass) : TargetFromScenarioOption);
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

void UScenarioSectionWidget::RefreshTargetAircraftVisibility()
{
	const AUAVSimulatorGameModeBase* GM = GetGameMode();
	const bool bVisible = GM && GM->IsPlaybackMode(); // ціль є лише в режимах відтворення
	for (UWidget* Widget : { L_TargetAircraft_Box.Get(), R_TargetAircraft_Box.Get() })
	{
		if (Widget) Widget->SetVisibility(bVisible ? ESlateVisibility::Visible : ESlateVisibility::Collapsed);
	}
}

void UScenarioSectionWidget::OnModeSelectionChanged(FString SelectedItem, ESelectInfo::Type /*SelectionType*/)
{
	AUAVSimulatorGameModeBase* GM = GetGameMode();
	if (!GM) return;

	const ESimulatorMode NewMode = StringToMode(SelectedItem);
	GM->CurrentSimulatorMode = NewMode;
	RefreshOffsetVisibility(NewMode);
	RefreshTrajectoryNameVisibility(NewMode);
	RefreshTargetAircraftVisibility();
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
	if (!GM) return;
	if (SelectedItem == TargetFromScenarioOption)
	{
		GM->bOverrideRecordedTargetClass = false;
	}
	else
	{
		const TSubclassOf<AAirplane> Selected = AircraftCatalog::Resolve(SelectedItem);
		if (!Selected) return;
		GM->TargetAirplaneClass = Selected;
		GM->bOverrideRecordedTargetClass = true;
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
	case ESimulatorMode::RecordTarget:         return TEXT("Запис траєкторії");
	case ESimulatorMode::PlaybackAndTrack:     return TEXT("Відтворення та супровід");
	case ESimulatorMode::PlaybackAndAutoTrack: return TEXT("Відтворення та автопілот");
	case ESimulatorMode::AutoTrack:            return TEXT("Автопілот");
	case ESimulatorMode::Playback:             return TEXT("Відтворення");
	case ESimulatorMode::Free:                 return TEXT("Вільний політ");
	}
	return ModeToString(ESimulatorMode::RecordTarget);
}

ESimulatorMode UScenarioSectionWidget::StringToMode(const FString& Str)
{
	// Тексти пунктів задано лише в ModeToString, тож напис і режим не розійдуться.
	for (const ESimulatorMode Mode : { ESimulatorMode::PlaybackAndTrack, ESimulatorMode::PlaybackAndAutoTrack,
		ESimulatorMode::AutoTrack, ESimulatorMode::Playback, ESimulatorMode::Free })
	{
		if (Str == ModeToString(Mode)) return Mode;
	}
	return ESimulatorMode::RecordTarget;
}

FString UScenarioSectionWidget::OnboardTargetModeToString(EOnboardTargetMode Mode)
{
	switch (Mode)
	{
	case EOnboardTargetMode::Drone:  return TEXT("Літак головний");
	case EOnboardTargetMode::Target: return TEXT("Літак ціль");
	case EOnboardTargetMode::None:   return TEXT("Вимкнено");
	}
	return OnboardTargetModeToString(EOnboardTargetMode::Drone);
}

EOnboardTargetMode UScenarioSectionWidget::StringToOnboardTargetMode(const FString& Str)
{
	for (const EOnboardTargetMode Mode : { EOnboardTargetMode::Target, EOnboardTargetMode::None })
	{
		if (Str == OnboardTargetModeToString(Mode)) return Mode;
	}
	return EOnboardTargetMode::Drone;
}

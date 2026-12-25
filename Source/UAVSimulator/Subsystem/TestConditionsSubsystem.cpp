#include "TestConditionsSubsystem.h"

#include "UAVSimulator/UAVSimulator.h"
#include "UAVSimulator/UAVSimulatorGameModeBase.h"
#include "UAVSimulator/Actor/EnvironmentActorManager.h"
#include "UAVSimulator/Actor/EWZoneActor.h"
#include "UAVSimulator/Actor/FogManager.h"
#include "UAVSimulator/Actor/RainEffectManager.h"
#include "UAVSimulator/Actor/StreetLightsManager.h"
#include "UAVSimulator/Actor/TimeOfDayManager.h"
#include "UAVSimulator/Subsystem/UAVSimulationSubsystem.h"
#include "UAVSimulator/Actor/WindActor.h"

#include "Cesium3DTileset.h"
#include "CesiumCamera.h"
#include "CesiumCameraManager.h"
#include "CesiumGeoreference.h"
#include "CesiumSunSky.h"
#include "Components/VolumetricCloudComponent.h"
#include "EngineUtils.h"
#include "JsonObjectConverter.h"
#include "Kismet/GameplayStatics.h"
#include "Materials/MaterialInstanceDynamic.h"

namespace
{
	const FName CloudCoverageParam(TEXT("Cloud_GlobalCoverage"));
	const FName CloudDensityParam(TEXT("Cloud_GlobalDensity"));
	const FName CloudWindParam(TEXT("Layout_WindControls"));

	/** Сенсори, які можна вмикати умовами: топік -> прапорець меню (він головний: StartSimulation копіює його в підсистему). */
	const TMap<FString, bool AUAVSimulatorGameModeBase::*>& SensorFlags()
	{
		static const TMap<FString, bool AUAVSimulatorGameModeBase::*> Flags = {
			{ TEXT("altimeter"),          &AUAVSimulatorGameModeBase::bEnableSensorAltimeter },
			{ TEXT("attitude_indicator"), &AUAVSimulatorGameModeBase::bEnableSensorAttitudeIndicator },
			{ TEXT("camera"),             &AUAVSimulatorGameModeBase::bEnableSensorCameraFrame },
			{ TEXT("drone_geo_position"), &AUAVSimulatorGameModeBase::bEnableSensorGeoPosition },
		};
		return Flags;
	}

	template <typename TActor>
	TActor* FindActor(const UWorld* World)
	{
		return Cast<TActor>(UGameplayStatics::GetActorOfClass(World, TActor::StaticClass()));
	}

	/** Менеджери середовища можуть бути відсутні в рівні — тоді створюємо, як і меню. */
	template <typename TActor>
	TActor* FindOrSpawnActor(UWorld* World)
	{
		TActor* Actor = FindActor<TActor>(World);
		return Actor ? Actor : World->SpawnActor<TActor>();
	}

	UVolumetricCloudComponent* FindCloudComponent(const UWorld* World)
	{
		const AVolumetricCloud* Cloud = FindActor<AVolumetricCloud>(World);
		return Cloud ? Cloud->FindComponentByClass<UVolumetricCloudComponent>() : nullptr;
	}

	/** Матеріал хмар — динамічний екземпляр, той самий, який використовує меню. */
	UMaterialInstanceDynamic* GetOrCreateCloudMaterial(UVolumetricCloudComponent* Cloud)
	{
		UMaterialInstanceDynamic* MID = Cast<UMaterialInstanceDynamic>(Cloud->GetMaterial());
		if (!MID && Cloud->GetMaterial())
		{
			MID = UMaterialInstanceDynamic::Create(Cloud->GetMaterial(), Cloud);
			Cloud->SetMaterial(MID);
		}
		return MID;
	}

	bool CheckKeys(const FJsonObject& Json, const TSet<FString>& Allowed, const TCHAR* Where, FString& OutError)
	{
		for (const auto& Pair : Json.Values)
		{
			const FString Key(*Pair.Key);
			if (!Allowed.Contains(Key))
			{
				OutError = FString::Printf(TEXT("unknown key '%s' in %s"), *Key, Where);
				return false;
			}
		}
		return true;
	}

	/** Необов'язкове число в [Min, Max]. false — ключ є, але значення хибне. */
	bool ReadNumber(const FJsonObject& Json, const TCHAR* Key, double Min, double Max, TOptional<double>& Out, FString& OutError)
	{
		if (!Json.HasField(Key)) return true;
		double Value = 0.0;
		if (!Json.TryGetNumberField(Key, Value) || !FMath::IsFinite(Value) || Value < Min || Value > Max)
		{
			OutError = FString::Printf(TEXT("'%s' must be a number in [%g, %g]"), Key, Min, Max);
			return false;
		}
		Out = Value;
		return true;
	}

	bool ReadRequired(const FJsonObject& Json, const TCHAR* Key, double Min, double Max, double& Out, FString& OutError)
	{
		TOptional<double> Value;
		if (!ReadNumber(Json, Key, Min, Max, Value, OutError)) return false;
		if (!Value.IsSet())
		{
			OutError = FString::Printf(TEXT("'%s' is required"), Key);
			return false;
		}
		Out = Value.GetValue();
		return true;
	}

	/** Масив об'єктів; ParseItem отримує кожен елемент. */
	template <typename TItem, typename TParse>
	bool ReadArray(const FJsonObject& Json, const TCHAR* Key, TOptional<TArray<TItem>>& Out, FString& OutError, TParse ParseItem)
	{
		if (!Json.HasField(Key)) return true;
		const TArray<TSharedPtr<FJsonValue>>* Values = nullptr;
		if (!Json.TryGetArrayField(Key, Values))
		{
			OutError = FString::Printf(TEXT("'%s' must be an array"), Key);
			return false;
		}
		TArray<TItem> Items;
		for (const TSharedPtr<FJsonValue>& Value : *Values)
		{
			const TSharedPtr<FJsonObject>* Obj = nullptr;
			TItem Item;
			if (!Value.IsValid() || !Value->TryGetObject(Obj))
			{
				OutError = FString::Printf(TEXT("'%s' must contain objects"), Key);
				return false;
			}
			if (!ParseItem(**Obj, Item)) return false;
			Items.Add(Item);
		}
		Out = MoveTemp(Items);
		return true;
	}

	template <typename TItem>
	TArray<TSharedPtr<FJsonValue>> StructsToJson(const TArray<TItem>& Items)
	{
		TArray<TSharedPtr<FJsonValue>> Out;
		for (const TItem& Item : Items)
		{
			TSharedRef<FJsonObject> Obj = MakeShared<FJsonObject>();
			FJsonObjectConverter::UStructToJsonObject(TItem::StaticStruct(), &Item, Obj);
			Out.Add(MakeShared<FJsonValueObject>(Obj));
		}
		return Out;
	}

	constexpr double MaxAltitudeM = 20000.0;

	bool ReadSeed(const FJsonObject& Json, int32& Out, FString& OutError)
	{
		TOptional<double> Seed;
		if (!ReadNumber(Json, TEXT("seed"), 0.0, MAX_int32, Seed, OutError)) return false;
		if (Seed.IsSet()) Out = static_cast<int32>(Seed.GetValue());
		return true;
	}

	/** Поле опису похибок: група сенсора, ключ, верхня межа, місце в налаштуваннях. */
	struct FSensorErrorField
	{
		const TCHAR* Group;
		const TCHAR* Key;
		double Max;
		double FSensorErrorSettings::* Member;
	};

	const FSensorErrorField SensorErrorFields[] = {
		{ TEXT("gps"), TEXT("horizontal_m"),      1000.0,   &FSensorErrorSettings::GpsHorizontalM },
		{ TEXT("gps"), TEXT("vertical_m"),        1000.0,   &FSensorErrorSettings::GpsVerticalM },
		{ TEXT("gps"), TEXT("correlation_s"),     100000.0, &FSensorErrorSettings::GpsCorrelationS },
		{ TEXT("gps"), TEXT("ew_shift_m"),        100000.0, &FSensorErrorSettings::GpsEwShiftM },
		{ TEXT("gps"), TEXT("ew_loss_intensity"), 1.0,      &FSensorErrorSettings::GpsEwLossIntensity },
		{ TEXT("altimeter"), TEXT("noise_m"),     1000.0,   &FSensorErrorSettings::AltimeterNoiseM },
		{ TEXT("altimeter"), TEXT("bias_m"),      1000.0,   &FSensorErrorSettings::AltimeterBiasM },
		{ TEXT("attitude"), TEXT("noise_deg"),    90.0,     &FSensorErrorSettings::AttitudeNoiseDeg },
		{ TEXT("attitude"), TEXT("bias_deg"),     90.0,     &FSensorErrorSettings::AttitudeBiasDeg },
		{ TEXT("gyro"), TEXT("noise_dps"),        1000.0,   &FSensorErrorSettings::GyroNoiseDps },
		{ TEXT("gyro"), TEXT("bias_dps"),         1000.0,   &FSensorErrorSettings::GyroBiasDps },
		{ TEXT("accelerometer"), TEXT("noise_mps2"), 100.0, &FSensorErrorSettings::AccelNoiseMps2 },
		{ TEXT("accelerometer"), TEXT("bias_mps2"),  100.0, &FSensorErrorSettings::AccelBiasMps2 },
	};

	bool ParseSensorErrors(const FJsonObject& Json, FSensorErrorSettings& Out, FString& OutError)
	{
		TSet<FString> Groups = { TEXT("seed") };
		for (const FSensorErrorField& Field : SensorErrorFields) Groups.Add(Field.Group);
		if (!CheckKeys(Json, Groups, TEXT("sensor_errors"), OutError) || !ReadSeed(Json, Out.Seed, OutError)) return false;

		for (const FString& Group : Groups)
		{
			if (Group == TEXT("seed") || !Json.HasField(Group)) continue;
			const TSharedPtr<FJsonObject>* Obj = nullptr;
			if (!Json.TryGetObjectField(Group, Obj))
			{
				OutError = FString::Printf(TEXT("sensor_errors: '%s' must be an object"), *Group);
				return false;
			}
			TSet<FString> Keys;
			for (const FSensorErrorField& Field : SensorErrorFields)
			{
				if (Group != Field.Group) continue;
				Keys.Add(Field.Key);
				TOptional<double> Value;
				if (!ReadNumber(**Obj, Field.Key, 0.0, Field.Max, Value, OutError)) return false;
				if (Value.IsSet()) Out.*Field.Member = Value.GetValue();
			}
			if (!CheckKeys(**Obj, Keys, *Group, OutError)) return false;
		}
		return true;
	}

	TSharedRef<FJsonObject> SensorErrorsToJson(const FSensorErrorSettings& Settings)
	{
		TSharedRef<FJsonObject> Out = MakeShared<FJsonObject>();
		Out->SetNumberField(TEXT("seed"), Settings.Seed);
		for (const FSensorErrorField& Field : SensorErrorFields)
		{
			const TSharedPtr<FJsonObject>* Existing = nullptr;
			TSharedPtr<FJsonObject> Group = Out->TryGetObjectField(Field.Group, Existing) ? *Existing : MakeShared<FJsonObject>();
			Group->SetNumberField(Field.Key, Settings.*Field.Member);
			Out->SetObjectField(Field.Group, Group);
		}
		return Out;
	}

	bool ParseTurbulence(const FJsonObject& Json, FDrydenTurbulence& Out, FString& OutError)
	{
		if (!CheckKeys(Json, { TEXT("level"), TEXT("sigma_mps"), TEXT("length_scale_m"), TEXT("height_agl_m"), TEXT("seed") }, TEXT("turbulence"), OutError)
			|| !ReadSeed(Json, Out.Seed, OutError)) return false;

		FString Level;
		if (Json.HasField(TEXT("level")) == Json.HasField(TEXT("sigma_mps")))
		{
			OutError = TEXT("turbulence: set exactly one of 'level' and 'sigma_mps'");
			return false;
		}
		if (Json.HasField(TEXT("level"))
			&& (!Json.TryGetStringField(TEXT("level"), Level) || !FDrydenTurbulence::SigmaForLevel(Level, Out.SigmaMps)))
		{
			OutError = TEXT("turbulence: 'level' must be none | light | moderate");
			return false;
		}
		if (Json.HasField(TEXT("length_scale_m")) && Json.HasField(TEXT("height_agl_m")))
		{
			OutError = TEXT("turbulence: 'height_agl_m' defines the length scales, do not set 'length_scale_m'");
			return false;
		}
		TOptional<double> Sigma, Length, Height;
		if (!ReadNumber(Json, TEXT("sigma_mps"), 0.0, 20.0, Sigma, OutError)
			|| !ReadNumber(Json, TEXT("length_scale_m"), 10.0, 5000.0, Length, OutError)
			|| !ReadNumber(Json, TEXT("height_agl_m"), 3.048, 304.8, Height, OutError)) return false;
		Out.SigmaMps     = Sigma.Get(Out.SigmaMps);
		Out.LengthScaleM = Length.Get(Out.LengthScaleM);
		Out.HeightAglM   = Height.Get(0.0);
		return true;
	}
}

bool UTestConditionsSubsystem::DoesSupportWorldType(const EWorldType::Type WorldType) const
{
	return WorldType == EWorldType::Game || WorldType == EWorldType::PIE;
}

TStatId UTestConditionsSubsystem::GetStatId() const
{
	RETURN_QUICK_DECLARE_CYCLE_STAT(UTestConditionsSubsystem, STATGROUP_Tickables);
}

void UTestConditionsSubsystem::Deinitialize()
{
	EndTileWarmup();
	Super::Deinitialize();
}

// ─────────────────────────────────────────────────────────────────────────────
// Читання й застосування стану
// ─────────────────────────────────────────────────────────────────────────────

UTestConditionsSubsystem::FEnvironmentState UTestConditionsSubsystem::ReadState() const
{
	const UWorld* World = GetWorld();
	FEnvironmentState S;

	if (const ACesiumSunSky* SunSky = FindActor<ACesiumSunSky>(World))               S.SolarTime = SunSky->SolarTime;
	if (const ATimeOfDayManager* Time = FindActor<ATimeOfDayManager>(World))         S.TimeSpeed = Time->GetTimeSpeed();
	if (const ARainEffectManager* Rain = FindActor<ARainEffectManager>(World))       S.Rain = Rain->GetRainIntensity();
	if (const AFogManager* Fog = FindActor<AFogManager>(World))                      S.Fog = Fog->GetFogIntensity();
	if (const AStreetLightsManager* Lights = FindActor<AStreetLightsManager>(World)) S.StreetLights = Lights->GetBrightness();

	if (const AEnvironmentActorManager* Env = FindActor<AEnvironmentActorManager>(World))
	{
		S.EWZones = Env->EWConfigurations;
		S.Wind    = Env->WindConfigurations;
	}
	if (const UUAVSimulationSubsystem* Sim = World->GetSubsystem<UUAVSimulationSubsystem>())
	{
		S.Turbulence   = Sim->GetTurbulence();
		S.SensorErrors = Sim->SensorErrors;
	}
	if (const AUAVSimulatorGameModeBase* GM = World->GetAuthGameMode<AUAVSimulatorGameModeBase>())
	{
		for (const auto& Flag : SensorFlags()) S.Sensors.Add(Flag.Key, GM->*Flag.Value);
	}

	if (const UVolumetricCloudComponent* Cloud = FindCloudComponent(World))
	{
		if (const UMaterialInterface* Material = Cloud->GetMaterial())
		{
			float Value = 0.0f;
			FLinearColor Wind;
			if (Material->GetScalarParameterValue(CloudCoverageParam, Value)) S.CloudsCoverage = Value;
			if (Material->GetScalarParameterValue(CloudDensityParam, Value))  S.CloudsDensity  = Value;
			if (Material->GetVectorParameterValue(CloudWindParam, Wind))      S.CloudsSpeed    = Wind.B / 0.5;
		}
	}
	return S;
}

void UTestConditionsSubsystem::ApplyState(const FEnvironmentState& S)
{
	UWorld* World = GetWorld();

	if (S.TimeSpeed.IsSet())
	{
		FindOrSpawnActor<ATimeOfDayManager>(World)->SetTimeSpeed(S.TimeSpeed.GetValue());
	}
	if (S.SolarTime.IsSet())
	{
		if (ACesiumSunSky* SunSky = FindActor<ACesiumSunSky>(World))
		{
			SunSky->SolarTime = S.SolarTime.GetValue();
			SunSky->UpdateSun();
			// Меню підписане на цю подію: воно перераховує місяць і зорі під новий час.
			FindOrSpawnActor<ATimeOfDayManager>(World)->OnSolarTimeAdvanced.Broadcast(SunSky->SolarTime);
		}
	}
	if (S.Rain.IsSet())         FindOrSpawnActor<ARainEffectManager>(World)->SetRainIntensity(S.Rain.GetValue());
	if (S.Fog.IsSet())          FindOrSpawnActor<AFogManager>(World)->SetFogIntensity(S.Fog.GetValue());
	if (S.StreetLights.IsSet()) FindOrSpawnActor<AStreetLightsManager>(World)->SetBrightness(S.StreetLights.GetValue());

	if (S.CloudsCoverage.IsSet() || S.CloudsDensity.IsSet() || S.CloudsSpeed.IsSet())
	{
		if (UVolumetricCloudComponent* Cloud = FindCloudComponent(World))
		{
			if (UMaterialInstanceDynamic* MID = GetOrCreateCloudMaterial(Cloud))
			{
				if (S.CloudsCoverage.IsSet()) MID->SetScalarParameterValue(CloudCoverageParam, S.CloudsCoverage.GetValue());
				if (S.CloudsDensity.IsSet())  MID->SetScalarParameterValue(CloudDensityParam, S.CloudsDensity.GetValue());
				if (S.CloudsSpeed.IsSet())
				{
					// Те саме співвідношення, що в UEnvironmentSectionWidget::ApplyCloudsSettingsFromWidgets.
					const float Speed = S.CloudsSpeed.GetValue();
					MID->SetVectorParameterValue(CloudWindParam, FLinearColor(1.0f, 1.0f, 0.5f * Speed, 0.333f * Speed));
				}
			}
		}
	}

	if (UUAVSimulationSubsystem* Sim = World->GetSubsystem<UUAVSimulationSubsystem>())
	{
		if (S.Turbulence.IsSet())   Sim->SetTurbulence(S.Turbulence.GetValue());
		if (S.SensorErrors.IsSet()) Sim->SensorErrors = S.SensorErrors.GetValue();
	}

	if (AUAVSimulatorGameModeBase* GM = S.Sensors.Num() ? World->GetAuthGameMode<AUAVSimulatorGameModeBase>() : nullptr)
	{
		for (const auto& Sensor : S.Sensors) GM->*SensorFlags()[Sensor.Key] = Sensor.Value;
		GM->UpdateSensorSettings();
	}

	if (S.EWZones.IsSet() || S.Wind.IsSet())
	{
		if (AEnvironmentActorManager* Env = FindActor<AEnvironmentActorManager>(World))
		{
			if (S.EWZones.IsSet())
			{
				Env->EWConfigurations = S.EWZones.GetValue();
				Env->RefreshEWZones();
			}
			if (S.Wind.IsSet())
			{
				Env->WindConfigurations = S.Wind.GetValue();
				Env->RefreshWindVectors();
			}
			// Маркери зон в умовах стенда ховаємо: літак усередині великої зони, і непрозорий куб закриває
			// основну камеру. На самі вітер і завади не впливає; RestoreConditions скидає Baseline до застосування.
			if (Baseline.IsSet())
			{
				for (TActorIterator<AWindActor> It(World); It; ++It)   It->SetActorHiddenInGame(true);
				for (TActorIterator<AEWZoneActor> It(World); It; ++It) It->SetActorHiddenInGame(true);
			}
		}
		if (AUAVSimulatorGameModeBase* GM = World->GetAuthGameMode<AUAVSimulatorGameModeBase>())
		{
			GM->UpdateEWSettings();
			GM->UpdateWindSettings();
		}
	}
}

// ─────────────────────────────────────────────────────────────────────────────
// Розбір опису умов
// ─────────────────────────────────────────────────────────────────────────────

bool UTestConditionsSubsystem::ParseConditions(const FJsonObject& Json, FEnvironmentState& S,
	TOptional<FTransform>& OutStart, FString& E) const
{
	const UWorld* World = GetWorld();

	if (!CheckKeys(Json, { TEXT("solar_time"), TEXT("time_speed"), TEXT("clouds"), TEXT("rain_intensity"),
		TEXT("fog_intensity"), TEXT("street_lights_brightness"), TEXT("wind"), TEXT("ew_zones"), TEXT("start"),
		TEXT("turbulence"), TEXT("sensor_errors"), TEXT("sensors") },
		TEXT("conditions"), E)) return false;

	if (!ReadNumber(Json, TEXT("solar_time"), 0.0, 24.0, S.SolarTime, E)) return false;
	if (!ReadNumber(Json, TEXT("time_speed"), 0.0, 100000.0, S.TimeSpeed, E)) return false;
	if (!ReadNumber(Json, TEXT("rain_intensity"), 0.0, 1000.0, S.Rain, E)) return false;
	if (!ReadNumber(Json, TEXT("fog_intensity"), 0.0, 100.0, S.Fog, E)) return false;
	if (!ReadNumber(Json, TEXT("street_lights_brightness"), 0.0, 100.0, S.StreetLights, E)) return false;

	if (S.SolarTime.IsSet())
	{
		const ACesiumSunSky* SunSky = FindActor<ACesiumSunSky>(World);
		if (!SunSky || SunSky->IsHidden())
		{
			E = TEXT("solar_time: CesiumSunSky is missing or hidden (terrain surface is switched off in the menu)");
			return false;
		}
	}
	if (S.Rain.Get(0.0) > 0.0)
	{
		const ARainEffectManager* Rain = FindActor<ARainEffectManager>(World);
		if (!Rain || !Rain->RainSystem)
		{
			E = TEXT("rain_intensity: no RainEffectManager with RainSystem in the level");
			return false;
		}
	}

	if (Json.HasField(TEXT("clouds")))
	{
		const TSharedPtr<FJsonObject>* Clouds = nullptr;
		if (!Json.TryGetObjectField(TEXT("clouds"), Clouds))
		{
			E = TEXT("'clouds' must be an object");
			return false;
		}
		if (!CheckKeys(**Clouds, { TEXT("coverage"), TEXT("density"), TEXT("speed") }, TEXT("clouds"), E)) return false;
		if (!ReadNumber(**Clouds, TEXT("coverage"), -10.0, 10.0, S.CloudsCoverage, E)) return false;
		if (!ReadNumber(**Clouds, TEXT("density"), 0.0, 10.0, S.CloudsDensity, E)) return false;
		if (!ReadNumber(**Clouds, TEXT("speed"), 0.0, 1000.0, S.CloudsSpeed, E)) return false;
		if (!FindCloudComponent(World))
		{
			E = TEXT("clouds: no VolumetricCloud in the level");
			return false;
		}
	}

	// Ключі — ті самі, що в env_actors.json (Tools/ProjectTools/configurate_env_actors.py).
	if (!ReadArray<FEWZoneConfiguration>(Json, TEXT("ew_zones"), S.EWZones, E,
		[&E](const FJsonObject& O, FEWZoneConfiguration& Z)
		{
			double Radius = 0.0;
			const bool bOk = CheckKeys(O, { TEXT("latitude"), TEXT("longitude"), TEXT("height"), TEXT("radius") }, TEXT("ew_zones"), E)
				&& ReadRequired(O, TEXT("latitude"), -90.0, 90.0, Z.Latitude, E)
				&& ReadRequired(O, TEXT("longitude"), -180.0, 180.0, Z.Longitude, E)
				&& ReadRequired(O, TEXT("height"), -1000.0, MaxAltitudeM, Z.Height, E)
				&& ReadRequired(O, TEXT("radius"), 0.0, 1.0e6, Radius, E);
			Z.Radius = static_cast<float>(Radius);
			return bOk;
		})) return false;

	if (!ReadArray<FWindVectorConfiguration>(Json, TEXT("wind"), S.Wind, E,
		[&E](const FJsonObject& O, FWindVectorConfiguration& W)
		{
			double Speed = 0.0, Radius = 0.0;
			const bool bOk = CheckKeys(O, { TEXT("start_latitude"), TEXT("start_longitude"), TEXT("start_height"),
					TEXT("end_latitude"), TEXT("end_longitude"), TEXT("end_height"), TEXT("speed"), TEXT("radius") }, TEXT("wind"), E)
				&& ReadRequired(O, TEXT("start_latitude"), -90.0, 90.0, W.StartLatitude, E)
				&& ReadRequired(O, TEXT("start_longitude"), -180.0, 180.0, W.StartLongitude, E)
				&& ReadRequired(O, TEXT("start_height"), -1000.0, MaxAltitudeM, W.StartHeight, E)
				&& ReadRequired(O, TEXT("end_latitude"), -90.0, 90.0, W.EndLatitude, E)
				&& ReadRequired(O, TEXT("end_longitude"), -180.0, 180.0, W.EndLongitude, E)
				&& ReadRequired(O, TEXT("end_height"), -1000.0, MaxAltitudeM, W.EndHeight, E)
				&& ReadRequired(O, TEXT("speed"), 0.0, 200.0, Speed, E)
				&& ReadRequired(O, TEXT("radius"), 0.0, 1.0e6, Radius, E);
			W.Speed  = static_cast<float>(Speed);
			W.Radius = static_cast<float>(Radius);
			return bOk;
		})) return false;

	if (S.EWZones.IsSet() || S.Wind.IsSet())
	{
		const AEnvironmentActorManager* Env = FindActor<AEnvironmentActorManager>(World);
		if (!Env || (S.EWZones.IsSet() && S.EWZones->Num() > 0 && !Env->EWZoneActorClass)
		         || (S.Wind.IsSet() && S.Wind->Num() > 0 && !Env->WindActorClass))
		{
			E = TEXT("wind/ew_zones: no EnvironmentActorManager with EWZoneActorClass/WindActorClass in the level");
			return false;
		}
	}

	const TSharedPtr<FJsonObject>* Turbulence = nullptr;
	const TSharedPtr<FJsonObject>* SensorErrors = nullptr;
	if ((Json.HasField(TEXT("turbulence")) && !Json.TryGetObjectField(TEXT("turbulence"), Turbulence))
		|| (Json.HasField(TEXT("sensor_errors")) && !Json.TryGetObjectField(TEXT("sensor_errors"), SensorErrors)))
	{
		E = TEXT("'turbulence' and 'sensor_errors' must be objects");
		return false;
	}
	if (Turbulence)
	{
		FDrydenTurbulence Parsed;
		if (!ParseTurbulence(**Turbulence, Parsed, E)) return false;
		S.Turbulence = Parsed;
	}
	if (SensorErrors)
	{
		FSensorErrorSettings Parsed;
		if (!ParseSensorErrors(**SensorErrors, Parsed, E)) return false;
		S.SensorErrors = Parsed;
	}

	if (Json.HasField(TEXT("sensors")))
	{
		const TSharedPtr<FJsonObject>* Sensors = nullptr;
		TArray<FString> Names;
		SensorFlags().GetKeys(Names);
		if (!Json.TryGetObjectField(TEXT("sensors"), Sensors))
		{
			E = TEXT("'sensors' must be an object {topic: true|false}");
			return false;
		}
		if (!CheckKeys(**Sensors, TSet<FString>(Names), TEXT("sensors"), E)) return false;
		for (const FString& Name : Names)
		{
			bool bEnabled = false;
			if (!(*Sensors)->HasField(Name)) continue;
			if (!(*Sensors)->TryGetBoolField(Name, bEnabled))
			{
				E = FString::Printf(TEXT("sensors.%s must be true or false"), *Name);
				return false;
			}
			S.Sensors.Add(Name, bEnabled);
		}
	}

	if (Json.HasField(TEXT("start")))
	{
		const TSharedPtr<FJsonObject>* Start = nullptr;
		const ACesiumGeoreference* Geo = ACesiumGeoreference::GetDefaultGeoreference(World);
		if (!Json.TryGetObjectField(TEXT("start"), Start) || !Geo)
		{
			E = TEXT("'start' must be an object (and the level must have a CesiumGeoreference)");
			return false;
		}
		double Lat = 0.0, Lon = 0.0, Alt = 0.0, Heading = 0.0;
		if (!CheckKeys(**Start, { TEXT("latitude"), TEXT("longitude"), TEXT("altitude"), TEXT("heading_deg") }, TEXT("start"), E)
			|| !ReadRequired(**Start, TEXT("latitude"), -90.0, 90.0, Lat, E)
			|| !ReadRequired(**Start, TEXT("longitude"), -180.0, 180.0, Lon, E)
			|| !ReadRequired(**Start, TEXT("altitude"), -1000.0, MaxAltitudeM, Alt, E)
			|| !ReadRequired(**Start, TEXT("heading_deg"), -360.0, 360.0, Heading, E)) return false;

		const FVector Location = Geo->TransformLongitudeLatitudeHeightPositionToUnreal(FVector(Lon, Lat, Alt));
		// Курс рахується від півночі за годинниковою; у системі East-South-Up нуль yaw — схід.
		const FRotator Rotation = Geo->TransformEastSouthUpRotatorToUnreal(FRotator(0.0, Heading - 90.0, 0.0), Location);
		OutStart = FTransform(Rotation, Location);
	}
	return true;
}

bool UTestConditionsSubsystem::ApplyConditions(const TSharedPtr<FJsonObject>& Conditions, FString& OutError)
{
	if (!Conditions.IsValid())
	{
		OutError = TEXT("conditions object is required");
		return false;
	}

	FEnvironmentState     Requested;
	TOptional<FTransform> Start;
	if (!ParseConditions(*Conditions, Requested, Start, OutError))
	{
		return false;
	}

	if (!Baseline.IsSet())
	{
		Baseline = ReadState();
	}
	ApplyState(Requested);
	if (Start.IsSet())
	{
		StartOverride = Start;
	}
	UE_LOG(LogUAV, Log, TEXT("TestConditionsSubsystem: умови прогону застосовано"));
	return true;
}

void UTestConditionsSubsystem::RestoreConditions()
{
	if (!Baseline.IsSet()) return;
	const FEnvironmentState Saved = Baseline.GetValue();
	Baseline.Reset();
	StartOverride.Reset();
	ApplyState(Saved);
	UE_LOG(LogUAV, Log, TEXT("TestConditionsSubsystem: налаштування меню відновлено"));
}

TSharedRef<FJsonObject> UTestConditionsSubsystem::DescribeActual() const
{
	const FEnvironmentState S = ReadState();
	TSharedRef<FJsonObject> Out = MakeShared<FJsonObject>();
	const auto Put = [](const TSharedRef<FJsonObject>& Obj, const TCHAR* Key, const TOptional<double>& Value)
	{
		if (Value.IsSet()) Obj->SetNumberField(Key, Value.GetValue());
	};
	Out->SetBoolField(TEXT("set_by_bench"), AreConditionsActive());
	Put(Out, TEXT("solar_time"), S.SolarTime);
	Put(Out, TEXT("time_speed"), S.TimeSpeed);
	Put(Out, TEXT("rain_intensity"), S.Rain);
	Put(Out, TEXT("fog_intensity"), S.Fog);
	Put(Out, TEXT("street_lights_brightness"), S.StreetLights);

	TSharedRef<FJsonObject> Clouds = MakeShared<FJsonObject>();
	Put(Clouds, TEXT("coverage"), S.CloudsCoverage);
	Put(Clouds, TEXT("density"), S.CloudsDensity);
	Put(Clouds, TEXT("speed"), S.CloudsSpeed);
	Out->SetObjectField(TEXT("clouds"), Clouds);

	if (S.EWZones.IsSet()) Out->SetArrayField(TEXT("ew_zones"), StructsToJson(S.EWZones.GetValue()));
	if (S.Wind.IsSet())    Out->SetArrayField(TEXT("wind"), StructsToJson(S.Wind.GetValue()));
	if (S.Turbulence.IsSet())
	{
		TSharedRef<FJsonObject> Turbulence = MakeShared<FJsonObject>();
		Turbulence->SetNumberField(TEXT("sigma_mps"), S.Turbulence->SigmaMps);
		Turbulence->SetNumberField(TEXT("length_scale_m"), S.Turbulence->LengthScaleM);
		if (S.Turbulence->HeightAglM > 0.0)
		{
			double SigmaH, LengthH;
			FDrydenTurbulence::LowAltitudeHorizontal(S.Turbulence->HeightAglM, S.Turbulence->SigmaMps, SigmaH, LengthH);
			Turbulence->SetNumberField(TEXT("height_agl_m"), S.Turbulence->HeightAglM);
			Turbulence->SetNumberField(TEXT("sigma_horizontal_mps"), SigmaH);
			Turbulence->SetNumberField(TEXT("length_horizontal_m"), LengthH);
			Turbulence->SetNumberField(TEXT("length_scale_m"), S.Turbulence->HeightAglM);
		}
		Turbulence->SetNumberField(TEXT("seed"), S.Turbulence->Seed);
		Out->SetObjectField(TEXT("turbulence"), Turbulence);
	}
	if (S.SensorErrors.IsSet()) Out->SetObjectField(TEXT("sensor_errors"), SensorErrorsToJson(S.SensorErrors.GetValue()));
	return Out;
}

// ─────────────────────────────────────────────────────────────────────────────
// Прогрів тайлів у точці старту
// ─────────────────────────────────────────────────────────────────────────────

void UTestConditionsSubsystem::BeginTileWarmup(const FTransform& StartPose)
{
	EndTileWarmup();
	bWarmupActive = true;
	ReadyStreak   = 0;

	CameraManager = ACesiumCameraManager::GetDefaultCameraManager(this);
	if (!CameraManager.IsValid()) return;

	// Два погляди вперед: пологий (горизонт) і крутий (місцевість під траєкторією).
	for (const double Pitch : { -10.0, -50.0 })
	{
		const FQuat View = StartPose.GetRotation() * FRotator(Pitch, 0.0, 0.0).Quaternion();
		WarmupCameraIds.Add(CameraManager->AddCamera(
			FCesiumCamera(FVector2D(1280.0, 720.0), StartPose.GetLocation(), View.Rotator(), 100.0)));
	}
}

void UTestConditionsSubsystem::EndTileWarmup(float DelaySeconds)
{
	if (DelaySeconds > 0.0f && bWarmupActive)
	{
		WarmupReleaseIn = DelaySeconds;
		return;
	}
	if (CameraManager.IsValid())
	{
		for (const int32 Id : WarmupCameraIds) CameraManager->RemoveCamera(Id);
	}
	WarmupCameraIds.Reset();
	bWarmupActive   = false;
	ReadyStreak     = 0;
	WarmupReleaseIn = -1.0f;
}

float UTestConditionsSubsystem::GetTileLoadProgress() const
{
	float Progress = 100.0f;
	for (TActorIterator<ACesium3DTileset> It(GetWorld()); It; ++It)
	{
		if (!It->IsHidden()) Progress = FMath::Min(Progress, It->GetLoadProgress());
	}
	return Progress;
}

void UTestConditionsSubsystem::Tick(float DeltaTime)
{
	Super::Tick(DeltaTime);
	if (!bWarmupActive) return;

	// Одразу після реєстрації камери прогрес ще старий (100 %), тому вимагаємо серії готових тіків.
	ReadyStreak = GetTileLoadProgress() >= 99.9f ? ReadyStreak + 1 : 0;

	if (WarmupReleaseIn > 0.0f)
	{
		WarmupReleaseIn -= DeltaTime;
		if (WarmupReleaseIn <= 0.0f) EndTileWarmup();
	}
}

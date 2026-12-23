#include "AerodynamicPhysicalCalculationUtil.h"
#include "UAVSimulator/UAVSimulator.h"
#include "UAVSimulator/Util/AerodynamicToolRunner.h"
#include "UAVSimulator/Util/TextUtil.h"
#include "UAVSimulator/Structure/AerodynamicSurfaceStructure.h"
#include "Misc/Paths.h"
#include "Misc/FileHelper.h"
#include "Misc/PackageName.h"
#include "HAL/PlatformFileManager.h"
#include "HAL/PlatformProcess.h"
#include "Engine/DataTable.h"
#include "Misc/Crc.h"
#include "Misc/SecureHash.h"
#include "Serialization/JsonWriter.h"
#include "Serialization/JsonSerializer.h"
#include "Dom/JsonObject.h"

void AerodynamicPhysicalCalculationUtil::GenerateAerodynamicPhysicalConfigutation(TArray<UAerodynamicSurfaceSC*> Surfaces)
{
	for (UAerodynamicSurfaceSC* Surface : Surfaces)
	{
		FString PathToProfileFile = FindPathToProfile(Surface);
		Surface->Profile->GetPackage();
		TArray<FAerodynamicSurfaceStructure>& SubSurfaces = Surface->SurfaceForm;

		for (int32 i = 0; i < SubSurfaces.Num() - 1 && SubSurfaces.Num() > 1; i++)
		{
			FAerodynamicSurfaceStructure& RootSurface = SubSurfaces[i];
			FAerodynamicSurfaceStructure& TipSurface = SubSurfaces[i + 1];

			float HingeLocation = ((RootSurface.StartFlapPosition + RootSurface.EndFlapPosition) / 2) * 0.01;
			FString AssetPath = BuildAssetPathForVSpaero(PathToProfileFile, (int32)RootSurface.ChordSize, (int32)TipSurface.ChordSize, (int32)TipSurface.Offset.Y, RootSurface.MinFlapAngle, RootSurface.MaxFlapAngle, 0, HingeLocation);

			if (!DoesAssetExist(AssetPath)) {
				CalculatePolar(PathToProfileFile,
					(int32)RootSurface.ChordSize,
					(int32)TipSurface.ChordSize,
					(int32)TipSurface.Offset.Y,
					RootSurface.MinFlapAngle,
					RootSurface.MaxFlapAngle,
					0 /* Sweep */,
					HingeLocation,
					*Surface->GetName(),
					i);
			}
			// DoesAssetExist використовує FPackageName::DoesPackageExist (дисковий кеш) і може не
			// побачити ассет, створений Python у цьому ж кадрі. LoadObject всередині
			// AttachAssetToSurface використовує StaticFindObject, який знаходить об'єкти в пам'яті одразу.
			Surface->Modify();
			AttachAssetToSurface(RootSurface, AssetPath);
		}
	}
}

void AerodynamicPhysicalCalculationUtil::GenerateSurfacePolars(
	const TArray<UAerodynamicSurfaceSC*>& Surfaces, float Reynolds, int32 FlapStepDeg)
{
	const auto ToText = [](const TSharedRef<FJsonObject>& Object)
	{
		FString Text;
		FJsonSerializer::Serialize(Object, TJsonWriterFactory<>::Create(&Text));
		return Text;
	};

	for (UAerodynamicSurfaceSC* Surface : Surfaces)
	{
		if (!Surface || !Surface->Profile || Surface->SurfaceForm.Num() < 2)
			continue;

		const FString Airfoil = FindPathToProfile(Surface);
		if (Airfoil.IsEmpty())
		{
			UE_LOG(LogUAV, Error, TEXT("Поляри %s: поруч із профілем має бути рівно один файл .dat"), *Surface->GetName());
			continue;
		}

		TArray<FAerodynamicSurfaceStructure>& Form = Surface->SurfaceForm;
		TArray<TSharedPtr<FJsonValue>> Sections;
		for (int32 i = 0; i < Form.Num() - 1; i++)
		{
			const TSharedRef<FJsonObject> Section = MakeShared<FJsonObject>();
			Section->SetNumberField(TEXT("root_chord"), Form[i].ChordSize);
			Section->SetNumberField(TEXT("tip_chord"),  Form[i + 1].ChordSize);
			Section->SetNumberField(TEXT("span"),       Form[i + 1].Offset.Y);
			Section->SetNumberField(TEXT("offset_x"),   Form[i + 1].Offset.X);
			Section->SetNumberField(TEXT("min_flap"),   Form[i].MinFlapAngle);
			Section->SetNumberField(TEXT("max_flap"),   Form[i].MaxFlapAngle);
			Section->SetNumberField(TEXT("hinge"),      (Form[i].StartFlapPosition + Form[i].EndFlapPosition) / 200.0);
			Section->SetStringField(TEXT("flap_type"),  StaticEnum<EFlapType>()->GetNameStringByValue((int64)Form[i].FlapType));
			Sections.Add(MakeShared<FJsonValueObject>(Section));
		}

		const TSharedRef<FJsonObject> Spec = MakeShared<FJsonObject>();
		Spec->SetNumberField(TEXT("version"),      1);  // збільшити, якщо змінюється метод розрахунку
		Spec->SetStringField(TEXT("airfoil_hash"), LexToString(FMD5Hash::HashFile(*Airfoil)));
		Spec->SetBoolField(TEXT("mirror"),         Surface->Mirror);
		Spec->SetNumberField(TEXT("reynolds"),     Reynolds);
		Spec->SetNumberField(TEXT("flap_step"),    FlapStepDeg);
		Spec->SetArrayField(TEXT("sections"),      Sections);

		// Контрольна сума — до шляху й назви: від них результат не залежить.
		const FString Id = FString::Printf(TEXT("%s_%08x"), *FPaths::GetBaseFilename(Airfoil), FCrc::StrCrc32(*ToText(Spec)));
		TArray<FString> Assets;
		TArray<TSharedPtr<FJsonValue>> AssetValues;
		bool bAllExist = true;
		for (int32 i = 0; i < Sections.Num(); i++)
		{
			const FString Asset = FString::Printf(TEXT("/Game/DataTables/DT_SurfacePolar_%s_sec_%d"), *Id, i);
			bAllExist &= DoesAssetExist(Asset);
			Assets.Add(Asset);
			AssetValues.Add(MakeShared<FJsonValueString>(Asset));
		}

		if (!bAllExist)
		{
			Spec->SetStringField(TEXT("name"),    Surface->GetName());
			Spec->SetStringField(TEXT("airfoil"), Airfoil);
			Spec->SetArrayField(TEXT("assets"),   AssetValues);

			const FString SpecPath = FPaths::ConvertRelativePathToFull(FPaths::ProjectSavedDir() / TEXT("PolarCache") / Id + TEXT(".json"));
			if (!FFileHelper::SaveStringToFile(ToText(Spec), *SpecPath, FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM))
			{
				UE_LOG(LogUAV, Error, TEXT("Поляри %s: не вдалося записати %s"), *Surface->GetName(), *SpecPath);
				continue;
			}
			AerodynamicToolRunner::RunPythonScript(FString::Printf(TEXT("\"%s\" \"%s\""),
				*(FPaths::ProjectDir() + TEXT("Tools/OpenVSP/surface_polars.py")), *SpecPath));
		}

		Surface->Modify();
		for (int32 i = 0; i < Assets.Num(); i++)
		{
			if (!AttachAssetToSurface(Form[i], Assets[i]))
				UE_LOG(LogUAV, Error, TEXT("Поляри %s: немає таблиці %s, лишилася попередня"), *Surface->GetName(), *Assets[i]);
		}
	}
}

void AerodynamicPhysicalCalculationUtil::CalculatePolar(
	FString PathToProfile,
	int32 RootChord, int32 TipChord, int32 Span,
	int32 DeflectionAngleStart, int32 DeflectionAngleEnd,
	int32 Sweep, float HingeLocation, FString SurfaceName, int32 SubSurfaceIndex)
{
	const FString ScriptPath = FPaths::ProjectDir() + TEXT("Tools/OpenVSP/openvsp_vspaero.py");

	const FString Command = FString::Printf(
		TEXT("\"%s\" \"%d\" \"%d\" \"%d\" \"%d\" \"%d\" \"%d\" \"%f\" \"%s\" \"%d\" \"%s\""),
		*ScriptPath,
		RootChord, TipChord, Span,
		DeflectionAngleStart, DeflectionAngleEnd,
		Sweep,
		HingeLocation,
		*SurfaceName,
		SubSurfaceIndex,
		*PathToProfile);

	AerodynamicToolRunner::RunPythonScript(Command);
}

FString AerodynamicPhysicalCalculationUtil::BuildAssetPathForVSpaero(const FString& ProfilePath, float RootChord, float TipChord, float Span, float DeflectionAngleStartVal, float DeflectionAngleEndVal, float Sweep, float FlapDepth)
{
	FString NormPath = ProfilePath;
	FPaths::NormalizeFilename(NormPath);
	const FString AirfoilName = FPaths::GetBaseFilename(NormPath);

	const FString Name = FString::Printf(
		TEXT("DT_Polar_%s_rtCh_%s_tCh_%s_sp_%s_startDa_%s_endDa_%s_sw_%s_fDep_%s"),
		*AirfoilName,
		*FormatFloatForAsset(RootChord),
		*FormatFloatForAsset(TipChord),
		*FormatFloatForAsset(Span),
		*FormatFloatForAsset(DeflectionAngleStartVal),
		*FormatFloatForAsset(DeflectionAngleEndVal),
		*FormatFloatForAsset(Sweep),
		*FormatFloatForAsset(FlapDepth)
	);

	return FString::Printf(TEXT("/Game/DataTables/%s"), *Name);
}

FString AerodynamicPhysicalCalculationUtil::FormatFloatForAsset(float Value)
{
	FString Str = FString::Printf(TEXT("%.3f"), Value);

	while (Str.EndsWith(TEXT("0")))
	{
		Str.RemoveFromEnd(TEXT("0"));
	}

	if (Str.EndsWith(TEXT(".")))
	{
		Str.RemoveFromEnd(TEXT("."));
	}

	Str = Str.Replace(TEXT("."), TEXT("_"));
	Str = Str.Replace(TEXT("-"), TEXT("_"));

	return Str;
}

void AerodynamicPhysicalCalculationUtil::RunSU2Calculation(
	FString ProfilePath, FString SurfaceName, float HingeLocation, float MinFlap, float MaxFlap)
{
	// Жорстко задана конфігурація SU2-обходу
	const int32  CoreNumber    = 4;
	const float  FlapStep      = 1.0f;
	const int32  RmsQuality    = -6;
	const TCHAR* Resume        = TEXT("true");

	const FString ScriptPath = FPaths::ProjectDir() + TEXT("Tools/SU2/execute_su2_calculation.py");

	// Порядок argv, який очікує execute_su2_calculation.py:
	//   <profile_path> <surface_name> <cores> <hinge> <min_flap> <max_flap> <flap_step> <rms_quality> <resume>
	const FString Command = FString::Printf(
		TEXT("\"%s\" \"%s\" \"%s\" \"%d\" \"%g\" \"%g\" \"%g\" \"%g\" \"%d\" \"%s\""),
		*ScriptPath,
		*ProfilePath,
		*SurfaceName,
		CoreNumber,
		HingeLocation,
		MinFlap,
		MaxFlap,
		FlapStep,
		RmsQuality,
		Resume);

	AerodynamicToolRunner::RunPythonScript(Command);
}

// ---------------------------------------------------------------------------
// Приватна допоміжна функція — відповідає Python-виразу str(float).replace(".", "-")
// FString::SanitizeFloat прибирає кінцеві нулі, тож 0.0f -> "0" (без крапки).
// Python завжди виводить крапку для float: str(0.0) == "0.0". Відтворюємо цю поведінку.
// ---------------------------------------------------------------------------
static FString FmtFloat(float V)
{
	FString S = FString::SanitizeFloat(V);
	if (!S.Contains(TEXT(".")))
		S += TEXT(".0");
	S.ReplaceInline(TEXT("."), TEXT("-"));
	return S;
}

FString AerodynamicPhysicalCalculationUtil::BuildAssetPath(
	const FString& ProfilePath, float HingeLocation, float MinFlap, float MaxFlap)
{
	FString NormPath = ProfilePath;
	FPaths::NormalizeFilename(NormPath);

	// Робимо шлях відносним директорії Content, щоб отримати папку ассету
	FString RelPath = NormPath;
	FString ContentDir = FPaths::ProjectContentDir();
	FPaths::NormalizeFilename(ContentDir);
	FPaths::MakePathRelativeTo(RelPath, *ContentDir);

	// наприклад "WingProfile/NACA_0009"
	const FString Folder = FPaths::GetPath(RelPath);
	// наприклад "naca0009"
	const FString Stem = FPaths::GetBaseFilename(NormPath);

	const FString Name = FString::Printf(TEXT("DT_%s_%s_%s_%s"),
		*Stem,
		*FmtFloat(HingeLocation),
		*FmtFloat(MinFlap),
		*FmtFloat(MaxFlap));

	return FString::Printf(TEXT("/Game/%s/%s"), *Folder, *Name);
}

bool AerodynamicPhysicalCalculationUtil::DoesAssetExist(const FString& AssetPath)
{
	return FPackageName::DoesPackageExist(AssetPath);
}

bool AerodynamicPhysicalCalculationUtil::AttachAssetToSurface(
	FAerodynamicSurfaceStructure& Structure, const FString& AssetPath)
{
	UDataTable* Table = LoadObject<UDataTable>(nullptr, *AssetPath);
	if (!Table)
	{
		return false;
	}
	Structure.AerodynamicTable = Table;
	return true;
}

FString AerodynamicPhysicalCalculationUtil::FindPathToProfile(UAerodynamicSurfaceSC* Surface)
{
	// Перетворюємо Unreal-шлях "/Game/..." на реальний шлях у файловій системі
	FString ProfilePath = Surface->Profile->GetPathName();
	ProfilePath.RemoveFromStart("/Game/");
	ProfilePath = TextUtil::RemoveAfterSymbol(ProfilePath, '/');  // Залишаємо лише директорію
	ProfilePath = FPaths::ProjectContentDir() + ProfilePath;

	// Шукаємо .dat файл у директорії; очікуємо рівно один файл
	TArray<FString> FoundFiles;
	IFileManager::Get().FindFiles(FoundFiles, *ProfilePath, TEXT("*.dat"));

	if (FoundFiles.Num() != 1)
	{
		return FString();
	}

	FString RelativePath = FPaths::Combine(ProfilePath, FoundFiles[0]);
	return IFileManager::Get().ConvertToAbsolutePathForExternalAppForRead(*RelativePath);
}

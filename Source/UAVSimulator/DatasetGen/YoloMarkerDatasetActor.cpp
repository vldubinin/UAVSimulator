#include "YoloMarkerDatasetActor.h"
#include "JsonObjectConverter.h"
#include "UAVSimulator/UAVSimulator.h"

#include "CesiumGeoreference.h"
#include "Cesium3DTileset.h"
#include "CesiumCameraManager.h"
#include "CesiumCamera.h"

#include "IImageWrapper.h"
#include "IImageWrapperModule.h"
#include "Modules/ModuleManager.h"

#include "Components/SceneCaptureComponent2D.h"
#include "Engine/TextureRenderTarget2D.h"
#include "Engine/World.h"
#include "Engine/HitResult.h"
#include "CollisionQueryParams.h"
#include "Kismet/GameplayStatics.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "HAL/FileManager.h"
#include "Dom/JsonObject.h"
#include "Dom/JsonValue.h"
#include "Serialization/JsonSerializer.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonWriter.h"

#include "PreOpenCVHeaders.h"
#include "OpenCVHelper.h"
#include <opencv2/imgproc.hpp>
#include <opencv2/imgcodecs.hpp>
#include <opencv2/core.hpp>
#include "PostOpenCVHeaders.h"

// Назви чотирьох кутів "bbox" у порядку обходу — ідентично до
// UCustomSurroundingsScannerComponent::LoadObjects, щоб чотирикутник основи збігався.
// Відстань по горизонталі, у межах якої маркери прив'язуються до землі перед знімком (2 км).
static constexpr double SnapBeforeCaptureCm = 200000.0;

static const TCHAR* GCornerNames[] = { TEXT("x_min"), TEXT("x_max"), TEXT("y_min"), TEXT("y_max") };

// ─────────────────────────────────────────────────────────────────────────────
// Конструювання
// ─────────────────────────────────────────────────────────────────────────────

AYoloMarkerDatasetActor::AYoloMarkerDatasetActor()
{
	PrimaryActorTick.bCanEverTick          = true;
	PrimaryActorTick.bStartWithTickEnabled = false;

	RootComponent = CreateDefaultSubobject<USceneComponent>(TEXT("Root"));

	CaptureComp = CreateDefaultSubobject<USceneCaptureComponent2D>(TEXT("YoloMarkerCapture"));
	CaptureComp->SetupAttachment(RootComponent);
	CaptureComp->bCaptureEveryFrame           = false;
	CaptureComp->bCaptureOnMovement           = false;
	CaptureComp->bAlwaysPersistRenderingState = true;
	CaptureComp->CaptureSource                = ESceneCaptureSource::SCS_FinalColorLDR;
	CaptureComp->ShowFlags.SetPostProcessing(true);

	OrbitRadiiMeters      = { 200.0f, 400.0f };
	OutputRootDir         = FPaths::ProjectSavedDir() / TEXT("YoloMarkerDataset");
	ObjectsSourceFilePath = FPaths::ProjectDir() / TEXT("Tools/TestingPlatform/attitude_control/marker/map_objects.json");
}

// ─────────────────────────────────────────────────────────────────────────────
// Публічні точки входу
// ─────────────────────────────────────────────────────────────────────────────

void AYoloMarkerDatasetActor::GenerateDataset()
{
	if (bRunning)
	{
		LastStartError = TEXT("генерація вже триває");
		UE_LOG(LogUAV, Warning, TEXT("YoloMarkerDataset: %s"), *LastStartError);
		return;
	}

	UWorld* World = GetWorld();
	if (!World)
		return;

	// Поза Play актор не тікає: прохід не почався б, але налаштування тайлів на карті вже були б змінені.
	if (!World->IsGameWorld())
	{
		LastStartError = TEXT("генерація працює лише під час Play");
		UE_LOG(LogUAV, Warning, TEXT("YoloMarkerDataset: %s"), *LastStartError);
		return;
	}

	Georeference = ACesiumGeoreference::GetDefaultGeoreference(this);
	if (!Georeference)
	{
		LastStartError = TEXT("не знайдено ACesiumGeoreference — запускай у Play-світі");
		UE_LOG(LogUAV, Warning, TEXT("YoloMarkerDataset: %s"), *LastStartError);
		return;
	}

	TArray<AActor*> Tilesets;
	UGameplayStatics::GetAllActorsOfClass(World, ACesium3DTileset::StaticClass(), Tilesets);
	SweepTilesets.Reset();
	for (AActor* A : Tilesets)
		if (ACesium3DTileset* T = Cast<ACesium3DTileset>(A))
			SweepTilesets.Add(T);
	Tileset = SweepTilesets.Num() > 0 ? SweepTilesets[0].Get() : nullptr;

	// Cesium підбирає тайли лише за камерами гравця/редактора та окремими акторами
	// ASceneCapture2D — ніколи за компонентом захоплення, вкладеним в актора. Реєструємо
	// нашу позу захоплення в менеджері камер, щоб тайли під кожним пострілом стрімилися.
	CesiumCameraManager = ACesiumCameraManager::GetDefaultCameraManager(this);

	if (!LoadObjects() || Objects.Num() == 0)
	{
		LastStartError = TEXT("не завантажено жодного маркера");
		UE_LOG(LogUAV, Warning, TEXT("YoloMarkerDataset: %s"), *LastStartError);
		return;
	}

	BuildClassMap();
	BuildShots();
	if (Shots.Num() == 0)
	{
		LastStartError = TEXT("список пострілів порожній — перевір параметри Sweep");
		UE_LOG(LogUAV, Warning, TEXT("YoloMarkerDataset: %s"), *LastStartError);
		return;
	}

	if (OutputRootDir.IsEmpty())
		OutputRootDir = FPaths::ProjectSavedDir() / TEXT("YoloMarkerDataset");

	ImagesTrainDir = OutputRootDir / TEXT("images/train");
	ImagesValDir   = OutputRootDir / TEXT("images/val");
	LabelsTrainDir = OutputRootDir / TEXT("labels/train");
	LabelsValDir   = OutputRootDir / TEXT("labels/val");
	DebugDir       = OutputRootDir / TEXT("debug");

	IFileManager& FM = IFileManager::Get();
	FM.MakeDirectory(*ImagesTrainDir, /*Tree=*/true);
	FM.MakeDirectory(*ImagesValDir,   /*Tree=*/true);
	FM.MakeDirectory(*LabelsTrainDir, /*Tree=*/true);
	FM.MakeDirectory(*LabelsValDir,   /*Tree=*/true);
	if (bSaveDebugImages)
		FM.MakeDirectory(*DebugDir, /*Tree=*/true);

	GeoPositionLines.Reset();

	RenderTarget = NewObject<UTextureRenderTarget2D>(this, TEXT("YoloMarkerRT"));
	RenderTarget->InitCustomFormat(RenderWidth, RenderHeight, PF_B8G8R8A8, false);
	RenderTarget->UpdateResourceImmediate(true);

	CaptureComp->FOVAngle      = CameraFOV;
	CaptureComp->TextureTarget = RenderTarget;

	ShotCursor         = 0;
	SettleCounter      = 0;
	ReadyStreak        = 0;
	SavedFrameCount    = 0;
	AttemptedShotCount = 0;
	ManifestFrames.Reset();
	ValEveryN = FMath::Max(2, FMath::RoundToInt(1.0f / FMath::Clamp(ValSplit, 0.02f, 0.9f)));

	GroundResolveAttempts.Init(0, Objects.Num());
	GroundResolveCursor = 0;

	BeginTilesetCaptureMode();

	bRunning = true;
	LastState = TEXT("running");
	LastOutputDir = OutputRootDir;
	SetActorTickEnabled(true);

	UE_LOG(LogUAV, Log, TEXT("YoloMarkerDataset: старт — %d маркерів, %d пострілів, вихід → %s"),
		Objects.Num(), Shots.Num(), *OutputRootDir);
}

void AYoloMarkerDatasetActor::CancelGeneration()
{
	if (!bRunning)
		return;

	UE_LOG(LogUAV, Warning, TEXT("YoloMarkerDataset: скасовано на постріл %d/%d"), ShotCursor, Shots.Num());
	FinishGeneration(/*bCancelled=*/true);
}

// ─────────────────────────────────────────────────────────────────────────────
// Tick — один постріл за кадр: розташувати → стабілізувати → захопити → зберегти → далі.
// ─────────────────────────────────────────────────────────────────────────────

void AYoloMarkerDatasetActor::Tick(float DeltaSeconds)
{
	Super::Tick(DeltaSeconds);

	if (bRunning)
		ProcessCurrentShot();
}

void AYoloMarkerDatasetActor::ProcessCurrentShot()
{
	if (!Shots.IsValidIndex(ShotCursor))
	{
		FinishGeneration(/*bCancelled=*/false);
		return;
	}

	const FShot& Shot = Shots[ShotCursor];
	FCustomSurroundingObject& Target = Objects[Shot.MarkerIdx];

	// Прив'язуємо маркери до поверхні тайлу, щоб їхні основи не залишалися на рівні
	// еліпсоїда (під землею) — це давало б хибні box на екрані. Для власної цілі
	// пострілу спроба виконується завжди — постріл, ціль якого так і не розв'язалася,
	// нічого не зберігає. Усі інші маркери прив'язуються лише кількома за тік, по
	// колу (round-robin), і відкидаються після MaxGroundResolveAttempts невдач; стара
	// реалізація перетрасовувала *кожен* нерозв'язаний маркер (по 4 складні трасування
	// кожен) на *кожному* тіку, через що одна поза коштувала ~40 с.
	if (bSnapMarkersToTileSurface)
	{
		if (GroundResolveAttempts.Num() != Objects.Num())
			GroundResolveAttempts.Init(0, Objects.Num());

		if (Objects.IsValidIndex(Shot.MarkerIdx) && !Objects[Shot.MarkerIdx].bGroundHeightResolved)
		{
			ResolveGroundHeights(Objects[Shot.MarkerIdx]);
			++GroundResolveAttempts[Shot.MarkerIdx];
		}

		const int32 Budget  = FMath::Max(MaxGroundResolvesPerTick, 1);
		const int32 AttemptCap = FMath::Max(MaxGroundResolveAttempts, 1);
		int32 Resolved = 0;
		for (int32 Step = 0; Step < Objects.Num() && Resolved < Budget; ++Step)
		{
			const int32 Idx = (GroundResolveCursor + Step) % Objects.Num();
			if (Idx == Shot.MarkerIdx ||
				Objects[Idx].bGroundHeightResolved ||
				GroundResolveAttempts[Idx] >= AttemptCap)
				continue;

			ResolveGroundHeights(Objects[Idx]);
			++GroundResolveAttempts[Idx];
			++Resolved;
		}
		GroundResolveCursor = Objects.Num() > 0 ? (GroundResolveCursor + 1) % Objects.Num() : 0;
	}

	PlaceCameraForShot(Target, Shot);

	// Передаємо нову позу в Cesium кожен тік (включно з періодом стабілізації), щоб
	// тайли під нею активно стрімилися/деталізувалися, а не залежали від іншої камери.
	SyncCesiumCaptureCamera();

	// Чекаємо, поки набір тайлів не повідомить про завершення завантаження для цього
	// вигляду — фіксованої кількості кадрів недостатньо, стрімінг тайлів асинхронний
	// і залежить від пози. Тримаємо мінімальну затримку, вимагаємо стабільності стану
	// готовності і обмежуємо загальний час очікування.
	++SettleCounter;

	const float  Progress   = MinTilesetLoadProgress();
	const bool   bTilesReady = Progress >= TileLoadProgressTarget;
	ReadyStreak = bTilesReady ? ReadyStreak + 1 : 0;

	const bool bMinDone  = SettleCounter >= FMath::Max(SettleFrames, 1);
	const bool bStable   = ReadyStreak   >= FMath::Max(TileReadyHoldFrames, 1);
	const bool bTimeout  = SettleCounter >= FMath::Max(MaxSettleFrames, SettleFrames);

	if (!bTimeout && !(bMinDone && bStable))
		return;

	if (bTimeout && !(bMinDone && bStable))
		UE_LOG(LogUAV, Warning,
			TEXT("YoloMarkerDataset: постріл %d — тайли не догрузились за %d кадрів (progress %.1f%%), знімаю як є"),
			ShotCursor, SettleCounter, Progress);

	// Тайли в кадрі вже завантажено: прив'язати до землі всі близькі маркери, інакше видима будівля лишиться без рамки.
	if (bSnapMarkersToTileSurface)
	{
		const FVector CamCm = CaptureComp->GetComponentLocation();
		for (FCustomSurroundingObject& Object : Objects)
			if (!Object.bGroundHeightResolved && FVector::Dist2D(CamCm, Object.WorldLocationMeters * 100.0) < SnapBeforeCaptureCm)
				ResolveGroundHeights(Object);
	}

	CaptureComp->CaptureScene();

	TArray<FColor> Pixels;
	if (FTextureRenderTargetResource* Res = RenderTarget->GameThread_GetRenderTargetResource())
		Res->ReadPixels(Pixels); // синхронно очікує рендер-тред (flush)

	if (Pixels.Num() == RenderWidth * RenderHeight)
	{
		TArray<FLabel> Labels;
		bool bTargetSeen = false;
		const FVector CamCm = CaptureComp->GetComponentLocation();
		for (const FCustomSurroundingObject& Object : Objects)
		{
			// Ще немає надійної висоти від землі → основа все ще на рівні еліпсоїда;
			// проєкція дала б box у неправильному місці. Пропускаємо, доки не розв'яжеться.
			if (bSnapMarkersToTileSurface && !Object.bGroundHeightResolved)
				continue;

			if (MaxLabelDistanceMeters > 0.0f &&
				FVector::Distance(CamCm, Object.WorldLocationMeters * 100.0) > MaxLabelDistanceMeters * 100.0)
				continue;

			if (bRequireLineOfSight && !IsMarkerVisibleFromCamera(Object))
				continue;

			FLabel Label;
			if (ComputeMarkerLabel(Object, Label))
			{
				if (Object.ObjectID == Target.ObjectID)
					bTargetSeen = true;
				Labels.Add(MoveTemp(Label));
			}
		}

		++AttemptedShotCount;

		const bool bAccept = Labels.Num() > 0 && (!bRequireTargetVisible || bTargetSeen);
		if (bAccept)
			SaveFrame(Pixels, Labels, Shot, Target.ObjectID);
	}

	++ShotCursor;
	SettleCounter = 0;
	ReadyStreak   = 0;

	if ((ShotCursor % 50) == 0 || ShotCursor == Shots.Num())
		UE_LOG(LogUAV, Log, TEXT("YoloMarkerDataset: %d/%d пострілів, збережено %d кадрів"),
			ShotCursor, Shots.Num(), SavedFrameCount);
}

// ─────────────────────────────────────────────────────────────────────────────
// Завантаження маркерів — та сама JSON-схема і порядок обходу, що й у UCustomSurroundingsScannerComponent.
// ─────────────────────────────────────────────────────────────────────────────

bool AYoloMarkerDatasetActor::LoadObjects()
{
	Objects.Reset();

	// Визначаємо файл-джерело маркерів: спочатку налаштований шлях, потім відомі
	// резервні розташування. Файл перенесли до підтеки marker/, тож рівень, що досі
	// зберігає старий серіалізований ObjectsSourceFilePath, все одно продовжує працювати.
	TArray<FString> Candidates;
	if (!ObjectsSourceFilePath.IsEmpty())
		Candidates.Add(ObjectsSourceFilePath);
	Candidates.Add(FPaths::ProjectDir() / TEXT("Tools/TestingPlatform/attitude_control/marker/map_objects.json"));
	Candidates.Add(FPaths::ProjectDir() / TEXT("Tools/TestingPlatform/attitude_control/map_objects.json"));

	FString Json;
	FString ResolvedPath;
	for (const FString& Candidate : Candidates)
	{
		if (FPaths::FileExists(Candidate) &&
			FFileHelper::LoadFileToString(Json, *Candidate) && !Json.IsEmpty())
		{
			ResolvedPath = Candidate;
			break;
		}
	}

	if (!ResolvedPath.IsEmpty())
	{
		UE_LOG(LogUAV, Log, TEXT("YoloMarkerDataset: маркери з файлу %s"), *ResolvedPath);
	}
	else
	{
		Json = ObjectsJsonInline;
		if (Json.IsEmpty())
		{
			UE_LOG(LogUAV, Warning,
				TEXT("YoloMarkerDataset: файл маркерів не знайдено (перевірено %d шлях(и), перший — %s), і ObjectsJsonInline порожній"),
				Candidates.Num(), Candidates.Num() > 0 ? *Candidates[0] : TEXT("<немає>"));
			return false;
		}
		UE_LOG(LogUAV, Log, TEXT("YoloMarkerDataset: маркери з ObjectsJsonInline (%d символів)"), Json.Len());
	}

	// Приймаємо або простий масив верхнього рівня, або обгортку
	// { "objects": [...] } / { "markers": [...] }.
	TArray<TSharedPtr<FJsonValue>> ParsedArray;
	{
		TSharedRef<TJsonReader<>> ArrayReader = TJsonReaderFactory<>::Create(Json);
		if (!FJsonSerializer::Deserialize(ArrayReader, ParsedArray) || ParsedArray.Num() == 0)
		{
			TSharedRef<TJsonReader<>> ObjectReader = TJsonReaderFactory<>::Create(Json);
			TSharedPtr<FJsonObject> RootObject;
			if (FJsonSerializer::Deserialize(ObjectReader, RootObject) && RootObject.IsValid())
			{
				const TArray<TSharedPtr<FJsonValue>>* Inner = nullptr;
				if (RootObject->TryGetArrayField(TEXT("objects"), Inner) ||
					RootObject->TryGetArrayField(TEXT("markers"), Inner))
				{
					ParsedArray = *Inner;
				}
			}
		}
	}

	if (ParsedArray.Num() == 0)
	{
		UE_LOG(LogUAV, Warning,
			TEXT("YoloMarkerDataset: не вдалося розпарсити JSON маркерів (%d символів, початок: %s)"),
			Json.Len(), *Json.Left(120));
		return false;
	}

	for (const TSharedPtr<FJsonValue>& Value : ParsedArray)
	{
		const TSharedPtr<FJsonObject>* JsonObject;
		if (!Value->TryGetObject(JsonObject))
			continue;

		FCustomSurroundingObject Entry;
		(*JsonObject)->TryGetStringField(TEXT("elementId"), Entry.ObjectID);
		(*JsonObject)->TryGetStringField(TEXT("type"), Entry.ObjectType);
		(*JsonObject)->TryGetNumberField(TEXT("altitude"), Entry.AltitudeMeters);

		if (Entry.ObjectID.IsEmpty())
			continue;
		if (!OnlyMarkerId.IsEmpty() && Entry.ObjectID != OnlyMarkerId)
			continue;

		const TSharedPtr<FJsonObject>* BBoxObject = nullptr;
		if (!(*JsonObject)->TryGetObjectField(TEXT("bbox"), BBoxObject) || !BBoxObject->IsValid())
			continue;

		double SumLat = 0.0;
		double SumLong = 0.0;
		int32  CornerCount = 0;
		Entry.BBoxCornersWorldMeters.Reset((int32)UE_ARRAY_COUNT(GCornerNames));

		for (const TCHAR* CornerName : GCornerNames)
		{
			const TSharedPtr<FJsonObject>* CornerObject = nullptr;
			if (!(*BBoxObject)->TryGetObjectField(CornerName, CornerObject) || !CornerObject->IsValid())
				continue;

			double CornerLat = 0.0;
			double CornerLong = 0.0;
			(*CornerObject)->TryGetNumberField(TEXT("latitude"), CornerLat);
			(*CornerObject)->TryGetNumberField(TEXT("longitude"), CornerLong);

			Entry.BBoxCornersWorldMeters.Add(GeoToWorldMeters(CornerLat, CornerLong, 0.0));
			SumLat  += CornerLat;
			SumLong += CornerLong;
			++CornerCount;
		}

		if (CornerCount == 0)
			continue;

		Entry.Latitude  = SumLat / CornerCount;
		Entry.Longitude = SumLong / CornerCount;

		FVector CentreWorldMeters = FVector::ZeroVector;
		for (const FVector& Corner : Entry.BBoxCornersWorldMeters)
			CentreWorldMeters += Corner;
		Entry.WorldLocationMeters = CentreWorldMeters / CornerCount;

		Objects.Add(MoveTemp(Entry));

		if (MaxMarkers > 0 && Objects.Num() >= MaxMarkers)
			break;
	}

	return Objects.Num() > 0;
}

void AYoloMarkerDatasetActor::BuildClassMap()
{
	ClassMap.Reset();
	ClassNames.Reset();

	TArray<FString> Types;
	for (const FCustomSurroundingObject& Object : Objects)
	{
		const FString Type = Object.ObjectType.IsEmpty() ? TEXT("object") : Object.ObjectType;
		Types.AddUnique(Type);
	}
	Types.Sort();

	for (int32 i = 0; i < Types.Num(); ++i)
	{
		ClassMap.Add(Types[i], i);
		ClassNames.Add(Types[i]);
	}
}

void AYoloMarkerDatasetActor::BuildShots()
{
	Shots.Reset();

	TArray<float> Radii = OrbitRadiiMeters;
	if (Radii.Num() == 0)
		Radii.Add(300.0f);

	const float ElMax = FMath::Max(ElevationMinDeg, ElevationMaxDeg);
	int32 SweepIndex = 0;

	for (int32 MarkerIdx = 0; MarkerIdx < Objects.Num(); ++MarkerIdx)
	{
		for (float Radius : Radii)
		{
			for (float El = ElevationMinDeg; El <= ElMax + KINDA_SMALL_NUMBER; El += ElevationStep)
			{
				for (float Az = 0.0f; Az < 360.0f - KINDA_SMALL_NUMBER; Az += AzimuthStep)
				{
					const int32 Index = SweepIndex++;
					const FRandomStream PartRng(static_cast<int32>(HashCombine(GetTypeHash(RandomSeed ^ 0x50415254), GetTypeHash(Index))));
					if (PartCount > 1 && FMath::Min(static_cast<int32>(PartRng.GetFraction() * PartCount), PartCount - 1) != PartIndex)
						continue;
					Shots.Add({ MarkerIdx, Radius, Az, El, Index });
				}
			}
		}
	}
}

// ─────────────────────────────────────────────────────────────────────────────
// Geo → world та прив'язка до землі — скопійовано з UCustomSurroundingsScannerComponent,
// щоб маркери опинялися точно там же, де їх розташував би сканер під час рантайму.
// ─────────────────────────────────────────────────────────────────────────────

FVector AYoloMarkerDatasetActor::GeoToWorldMeters(double LatitudeDeg, double LongitudeDeg, double HeightMeters) const
{
	if (!Georeference)
		return FVector::ZeroVector;

	const FVector LongitudeLatitudeHeight(LongitudeDeg, LatitudeDeg, HeightMeters);
	const FVector UnrealPositionCm = Georeference->GetActorTransform().TransformPosition(
		Georeference->TransformLongitudeLatitudeHeightPositionToUnreal(LongitudeLatitudeHeight));
	return UnrealPositionCm * 0.01;
}

FVector AYoloMarkerDatasetActor::WorldMetersToGeographic(const FVector& WorldMeters) const
{
	if (!Georeference)
		return FVector::ZeroVector;

	const FVector LocalUnrealCm =
		Georeference->GetActorTransform().InverseTransformPosition(WorldMeters * 100.0);
	// Повертає (довгота°, широта°, висота над еліпсоїдом у м).
	return Georeference->TransformUnrealPositionToLongitudeLatitudeHeight(LocalUnrealCm);
}

FVector AYoloMarkerDatasetActor::GeographicUpMeters(double LatitudeDeg, double LongitudeDeg) const
{
	if (!Georeference)
		return FVector::UpVector;

	const FVector Low  = GeoToWorldMeters(LatitudeDeg, LongitudeDeg, 0.0);
	const FVector High = GeoToWorldMeters(LatitudeDeg, LongitudeDeg, 1000.0);
	const FVector Up   = (High - Low).GetSafeNormal();
	return Up.IsNearlyZero() ? FVector::UpVector : Up;
}

void AYoloMarkerDatasetActor::ResolveGroundHeights(FCustomSurroundingObject& Object) const
{
	UWorld* World = GetWorld();
	const int32 CornerCount = Object.BBoxCornersWorldMeters.Num();
	if (!World || CornerCount == 0)
		return;

	const FVector UpMeters = GeographicUpMeters(Object.Latitude, Object.Longitude);
	const FVector UpDir    = UpMeters.GetSafeNormal();
	if (UpDir.IsNearlyZero())
		return;

	const double SpanCm = FMath::Max(GroundTraceSpanMeters, 1.0f) * 100.0;

	int32 HitCount = 0;
	for (FVector& Corner : Object.BBoxCornersWorldMeters)
	{
		const FVector FromCm = Corner * 100.0;
		const FVector Start  = FromCm + UpDir * SpanCm;
		const FVector End    = FromCm - UpDir * SpanCm;

		FCollisionQueryParams Params(TEXT("YoloMarkerGroundTrace"), /*bTraceComplex=*/true, this);

		TArray<FHitResult> Hits;
		World->LineTraceMultiByChannel(Hits, Start, End, GroundTraceChannel, Params);

		const FHitResult* Accepted = nullptr;
		for (const FHitResult& Hit : Hits)
		{
			const AActor* HitActor = Hit.GetActor();
			// Приймаємо будь-яке влучання в Cesium3DTileset; якщо на сцені їх немає — будь-яку блокуючу геометрію.
			if (Tileset && (!HitActor || !HitActor->IsA<ACesium3DTileset>()))
				continue;
			Accepted = &Hit;
			break;
		}

		if (Accepted)
		{
			Corner = Accepted->ImpactPoint * 0.01;
			++HitCount;
		}
	}

	FVector CentreSum = FVector::ZeroVector;
	for (const FVector& Corner : Object.BBoxCornersWorldMeters)
		CentreSum += Corner;
	Object.WorldLocationMeters = CentreSum / CornerCount;

	Object.bGroundHeightResolved = (HitCount == CornerCount);
}

// ─────────────────────────────────────────────────────────────────────────────
// Розташування камери — обхід у локальній системі координат ENU маркера, щоб
// азимут/висота мали географічний сенс незалежно від обертання georeference.
// ─────────────────────────────────────────────────────────────────────────────

void AYoloMarkerDatasetActor::PlaceCameraForShot(const FCustomSurroundingObject& Target, const FShot& Shot)
{
	const FVector TargetCm = Target.WorldLocationMeters * 100.0;

	const FVector Up = GeographicUpMeters(Target.Latitude, Target.Longitude);

	FVector East = FVector::CrossProduct(Up, FVector::ForwardVector);
	if (East.IsNearlyZero())
		East = FVector::CrossProduct(Up, FVector::RightVector);
	East = East.GetSafeNormal();

	const FVector North = FVector::CrossProduct(East, Up).GetSafeNormal();

	const float AzRad = FMath::DegreesToRadians(Shot.AzimuthDeg);
	const float ElRad = FMath::DegreesToRadians(Shot.ElevationDeg);

	const FVector Dir = (FMath::Cos(ElRad) * (FMath::Cos(AzRad) * North + FMath::Sin(AzRad) * East)
	                     + FMath::Sin(ElRad) * Up).GetSafeNormal();

	// Обходимо купол, піднятий на фіксовану висоту над маркером (піднесена півсфера),
	// а потім піднімаємо позу ще вище, якщо вона все одно занурювалась би/торкалася тайлу Cesium.
	const FVector DomeCentreCm = TargetCm + Up * (FMath::Max(DomeLiftMeters, 0.0f) * 100.0);
	FVector CamPos = DomeCentreCm + Dir * (Shot.RadiusMeters * 100.0);
	CamPos = LiftAboveTileSurface(CamPos, Up);

	FRotator LookRot = (TargetCm - CamPos).GetSafeNormal().Rotation();

	// Метод викликається щотіку, доки вантажаться тайли, тож потік випадкових чисел
	// створюється заново з (зерно, номер пострілу): поза стабільна протягом пострілу і
	// відтворювана між прогонами. Крен має окремий потік, щоб не зсувати курс/тангаж.
	if (AimJitterDeg > KINDA_SMALL_NUMBER)
	{
		const FRandomStream AimRng(static_cast<int32>(HashCombine(GetTypeHash(RandomSeed), GetTypeHash(Shot.Index))));
		LookRot.Yaw   += AimRng.FRandRange(-AimJitterDeg, AimJitterDeg);
		LookRot.Pitch += AimRng.FRandRange(-AimJitterDeg, AimJitterDeg);
	}
	if (bRandomizeCameraRoll && MaxCameraRollDeg > KINDA_SMALL_NUMBER)
	{
		const FRandomStream RollRng(static_cast<int32>(HashCombine(GetTypeHash(RandomSeed ^ 0x5F3759DF), GetTypeHash(Shot.Index))));
		LookRot.Roll = RollRng.FRandRange(-MaxCameraRollDeg, MaxCameraRollDeg);
	}

	CaptureComp->SetWorldLocationAndRotation(CamPos, LookRot);
}

// Вертикальне трасування (вздовж локальної вертикалі) крізь позицію камери; якщо
// поверхня тайлу Cesium ближча за CameraGroundClearanceMeters — або взагалі над
// камерою, тобто камера "заспавнилася" під землею — повертає позицію, що лежить
// точно на цьому зазорі над найвищою такою поверхнею.
FVector AYoloMarkerDatasetActor::LiftAboveTileSurface(const FVector& CamPosCm, const FVector& UpDir) const
{
	UWorld* World = GetWorld();
	if (!World || CameraGroundClearanceMeters <= 0.0f || UpDir.IsNearlyZero())
		return CamPosCm;

	const double SpanCm      = FMath::Max(GroundTraceSpanMeters, 1.0f) * 100.0;
	const double ClearanceCm = CameraGroundClearanceMeters * 100.0;

	const FVector Start = CamPosCm + UpDir * SpanCm;
	const FVector End   = CamPosCm - UpDir * SpanCm;

	FCollisionQueryParams Params(TEXT("YoloMarkerCameraClearance"), /*bTraceComplex=*/true, this);
	TArray<FHitResult> Hits;
	World->LineTraceMultiByChannel(Hits, Start, End, GroundTraceChannel, Params);

	const FHitResult* Highest = nullptr;
	for (const FHitResult& Hit : Hits)
	{
		const AActor* HitActor = Hit.GetActor();
		// Приймаємо будь-яке влучання в Cesium3DTileset; якщо на сцені їх немає — будь-яку блокуючу геометрію.
		if (Tileset && (!HitActor || !HitActor->IsA<ACesium3DTileset>()))
			continue;
		if (!Highest || FVector::DotProduct(Hit.ImpactPoint - Highest->ImpactPoint, UpDir) > 0.0)
			Highest = &Hit;
	}
	if (!Highest)
		return CamPosCm;

	if (FVector::DotProduct(CamPosCm - Highest->ImpactPoint, UpDir) >= ClearanceCm)
		return CamPosCm;

	return Highest->ImpactPoint + UpDir * ClearanceCm;
}

// ─────────────────────────────────────────────────────────────────────────────
// Проєкція — налаштування матриці вигляду/проєкції ідентичне до
// UCustomSurroundingsScannerComponent::ProjectWorldToScreenUnclamped. Приймає метри.
// Повертає false лише коли точка позаду камери.
// ─────────────────────────────────────────────────────────────────────────────

bool AYoloMarkerDatasetActor::ProjectMetersToPixels(const FVector& WorldMeters, FVector2D& OutPixels) const
{
	if (!CaptureComp || RenderWidth <= 0 || RenderHeight <= 0)
		return false;

	const FVector WorldPositionCm = WorldMeters * 100.0;
	const float AspectRatio = static_cast<float>(RenderWidth) / static_cast<float>(RenderHeight);

	const FTransform CaptureTransform = CaptureComp->GetComponentTransform();
	const FVector    ViewLocation     = CaptureTransform.GetLocation();
	const FRotator   ViewRotation     = CaptureTransform.GetRotation().Rotator();

	FMatrix ViewRotationMatrix = FInverseRotationMatrix(ViewRotation);
	FMatrix ViewMatrix = FTranslationMatrix(-ViewLocation) * ViewRotationMatrix *
		FMatrix(
			FPlane(0, 0, 1, 0),
			FPlane(1, 0, 0, 0),
			FPlane(0, 1, 0, 0),
			FPlane(0, 0, 0, 1)
		);

	FMatrix ProjectionMatrix;
	if (CaptureComp->bUseCustomProjectionMatrix)
	{
		ProjectionMatrix = CaptureComp->CustomProjectionMatrix;
	}
	else if (CaptureComp->ProjectionType == ECameraProjectionMode::Perspective)
	{
		const float FOV = CaptureComp->FOVAngle * (float)PI / 360.0f;
		ProjectionMatrix = FReversedZPerspectiveMatrix(FOV, AspectRatio, 1.0f, GNearClippingPlane);
	}
	else
	{
		const float OrthoWidth  = CaptureComp->OrthoWidth / 2.0f;
		const float OrthoHeight = OrthoWidth / AspectRatio;
		ProjectionMatrix = FReversedZOrthoMatrix(OrthoWidth, OrthoHeight, 0.5f / OrthoWidth, GNearClippingPlane);
	}

	const FMatrix  ViewProjectionMatrix = ViewMatrix * ProjectionMatrix;
	const FVector4 Projected            = ViewProjectionMatrix.TransformFVector4(FVector4(WorldPositionCm, 1.f));

	if (Projected.W <= 0.0f)
	{
		OutPixels = FVector2D::ZeroVector;
		return false;
	}

	const float RHW     = 1.0f / Projected.W;
	const float ScreenX = (Projected.X * RHW + 1.0f) * (RenderWidth * 0.5f);
	const float ScreenY = (1.0f - Projected.Y * RHW) * (RenderHeight * 0.5f);

	OutPixels = FVector2D(ScreenX, ScreenY);
	return true;
}

// ─────────────────────────────────────────────────────────────────────────────
// Маркер → піксельний bounding box. Проєктує 4 кути основи (плюс 4 підняті кути,
// якщо MarkerHeightMeters > 0), будує вирівняні по осях межі, обрізає по кадру
// й застосовує фільтри розміру/видимості.
// ─────────────────────────────────────────────────────────────────────────────

bool AYoloMarkerDatasetActor::ComputeMarkerLabel(const FCustomSurroundingObject& Object, FLabel& OutLabel) const
{
	if (Object.BBoxCornersWorldMeters.Num() < 3)
		return false;

	TArray<FVector, TInlineAllocator<8>> Points;
	for (const FVector& Corner : Object.BBoxCornersWorldMeters)
		Points.Add(Corner);

	if (MarkerHeightMeters > KINDA_SMALL_NUMBER)
	{
		const FVector Up = GeographicUpMeters(Object.Latitude, Object.Longitude) * MarkerHeightMeters;
		for (const FVector& Corner : Object.BBoxCornersWorldMeters)
			Points.Add(Corner + Up);
	}

	FVector2D Min(TNumericLimits<float>::Max(), TNumericLimits<float>::Max());
	FVector2D Max(-TNumericLimits<float>::Max(), -TNumericLimits<float>::Max());
	int32 InFront = 0;

	for (const FVector& Point : Points)
	{
		FVector2D Px;
		if (!ProjectMetersToPixels(Point, Px))
			continue;

		++InFront;
		Min.X = FMath::Min(Min.X, Px.X);
		Min.Y = FMath::Min(Min.Y, Px.Y);
		Max.X = FMath::Max(Max.X, Px.X);
		Max.Y = FMath::Max(Max.Y, Px.Y);
	}

	if (InFront < 3)
		return false;

	const float FullW = Max.X - Min.X;
	const float FullH = Max.Y - Min.Y;
	if (FullW <= 0.0f || FullH <= 0.0f)
		return false;

	const float ClipX0 = FMath::Clamp(Min.X, 0.0f, static_cast<float>(RenderWidth));
	const float ClipY0 = FMath::Clamp(Min.Y, 0.0f, static_cast<float>(RenderHeight));
	const float ClipX1 = FMath::Clamp(Max.X, 0.0f, static_cast<float>(RenderWidth));
	const float ClipY1 = FMath::Clamp(Max.Y, 0.0f, static_cast<float>(RenderHeight));

	const float ClipW = ClipX1 - ClipX0;
	const float ClipH = ClipY1 - ClipY0;
	if (ClipW <= 0.0f || ClipH <= 0.0f)
		return false;

	const float VisibleFraction = (ClipW * ClipH) / (FullW * FullH);
	if (VisibleFraction < MinVisibleFraction)
		return false;
	if (ClipW < MinBBoxPixels || ClipH < MinBBoxPixels)
		return false;

	const FString Type = Object.ObjectType.IsEmpty() ? TEXT("object") : Object.ObjectType;
	const int32*  Found = ClassMap.Find(Type);

	OutLabel.ClassId         = Found ? *Found : 0;
	OutLabel.Id              = Object.ObjectID;
	OutLabel.Type            = Type;
	OutLabel.X               = ClipX0;
	OutLabel.Y               = ClipY0;
	OutLabel.W               = ClipW;
	OutLabel.H               = ClipH;
	OutLabel.VisibleFraction = VisibleFraction;

	// Просторові координати центру маркера (прив'язаного до землі), щоб детекцію
	// можна було прив'язати до реального місця: світові Unreal, географічні та
	// відносно камери.
	const FVector CentreWorldM = Object.WorldLocationMeters;
	OutLabel.CentreWorldM  = CentreWorldM;
	OutLabel.CentreGeo     = WorldMetersToGeographic(CentreWorldM);
	if (CaptureComp)
	{
		OutLabel.CentreCameraM =
			CaptureComp->GetComponentTransform().InverseTransformPosition(CentreWorldM * 100.0) * 0.01;
		OutLabel.RangeM = FVector::Distance(CaptureComp->GetComponentLocation() * 0.01, CentreWorldM);
	}
	else
	{
		OutLabel.CentreCameraM = FVector::ZeroVector;
		OutLabel.RangeM = 0.0;
	}
	return true;
}

// ─────────────────────────────────────────────────────────────────────────────
// Перевірка лінії видимості — сама лише проєкція позначає боксом кожен маркер
// усередині фрустума, включно з тими, що приховані за рельєфом чи будівлями.
// Трасуємо промінь від камери до центру основи + кутів; маркер вважається
// видимим, якщо БУДЬ-ЯКИЙ промінь досягає його точки, не влучивши спершу в
// геометрію (з невеликим допуском для точок, розташованих впритул до землі).
// ─────────────────────────────────────────────────────────────────────────────

bool AYoloMarkerDatasetActor::IsMarkerVisibleFromCamera(const FCustomSurroundingObject& Object) const
{
	UWorld* World = GetWorld();
	if (!World || !CaptureComp)
		return true; // нема з чим порівнювати — не фільтруємо

	const FVector CamCm  = CaptureComp->GetComponentLocation();
	const FVector UpDir  = GeographicUpMeters(Object.Latitude, Object.Longitude).GetSafeNormal();
	const double  LiftCm = 50.0;                                   // підняти на 0.5 м над поверхнею
	const double  TolCm  = FMath::Max(LineOfSightToleranceMeters, 0.0f) * 100.0;

	TArray<FVector, TInlineAllocator<12>> Points;
	Points.Add(Object.WorldLocationMeters * 100.0);
	for (const FVector& Corner : Object.BBoxCornersWorldMeters)
		Points.Add(Corner * 100.0);
	if (MarkerHeightMeters > KINDA_SMALL_NUMBER)
	{
		const FVector Raise = UpDir * (MarkerHeightMeters * 100.0);
		Points.Add(Object.WorldLocationMeters * 100.0 + Raise);
		for (const FVector& Corner : Object.BBoxCornersWorldMeters)
			Points.Add(Corner * 100.0 + Raise);
	}

	for (const FVector& Raw : Points)
	{
		const FVector Pt     = Raw + UpDir * LiftCm;
		const double  DistCm = FVector::Distance(CamCm, Pt);
		if (DistCm <= KINDA_SMALL_NUMBER)
			return true;

		FCollisionQueryParams Params(TEXT("YoloMarkerLineOfSight"), /*bTraceComplex=*/true, this);
		FHitResult Hit;
		if (!World->LineTraceSingleByChannel(Hit, CamCm, Pt, GroundTraceChannel, Params))
			return true; // промінь без перешкод

		if (FVector::Distance(CamCm, Hit.ImpactPoint) >= DistCm - TolCm)
			return true; // перешкода на рівні маркера або за ним
	}

	return false;
}

// ─────────────────────────────────────────────────────────────────────────────
// Вивід кадру — PNG + YOLO .txt (+ опційний анотований debug PNG) + рядок маніфесту.
// ─────────────────────────────────────────────────────────────────────────────

bool AYoloMarkerDatasetActor::SaveFrame(const TArray<FColor>& Pixels, const TArray<FLabel>& Labels,
                                        const FShot& Shot, const FString& TargetId)
{
	const bool bVal = ValSplit > 0.0f && (SavedFrameCount % ValEveryN) == 0;
	const FString Split    = bVal ? TEXT("val") : TEXT("train");
	const FString BaseName = FString::Printf(TEXT("frame_%06d"), SavedFrameCount);

	const FString ImageExt  = bSaveAsJpeg ? TEXT(".jpg") : TEXT(".png");
	const FString ImageName = BaseName + ImageExt;
	const FString LabelDir  = bVal ? LabelsValDir : LabelsTrainDir;
	const FString ImagePath = (bVal ? ImagesValDir : ImagesTrainDir) / ImageName;
	const FString LabelPath = LabelDir / (BaseName + TEXT(".txt"));
	const FString MetaPath  = LabelDir / (BaseName + TEXT(".meta.json"));

	// Кодуємо через ImageWrapper, а не cv::imwrite — вбудований у рушій OpenCV не має
	// кодека JPEG (саме тому UUAVCameraComponent теж використовує ImageWrapper). Pixels — BGRA8.
	{
		IImageWrapperModule& IWM =
			FModuleManager::LoadModuleChecked<IImageWrapperModule>(FName("ImageWrapper"));
		const TSharedPtr<IImageWrapper> Wrapper =
			IWM.CreateImageWrapper(bSaveAsJpeg ? EImageFormat::JPEG : EImageFormat::PNG);

		if (!Wrapper.IsValid() ||
			!Wrapper->SetRaw(Pixels.GetData(), (int64)Pixels.Num() * sizeof(FColor),
				RenderWidth, RenderHeight, ERGBFormat::BGRA, 8))
		{
			UE_LOG(LogUAV, Warning, TEXT("YoloMarkerDataset: не вдалося закодувати %s"), *ImagePath);
			return false;
		}

		const TArray64<uint8>& Encoded = Wrapper->GetCompressed(bSaveAsJpeg ? 92 : 0);
		TArray<uint8> Payload;
		Payload.Append(Encoded.GetData(), (int32)Encoded.Num());
		if (!FFileHelper::SaveArrayToFile(Payload, *ImagePath))
		{
			UE_LOG(LogUAV, Warning, TEXT("YoloMarkerDataset: не вдалося записати %s"), *ImagePath);
			return false;
		}
	}

	// Зберігається лише для опційного анотованого debug-зображення нижче (малюється й записується через OpenCV).
	cv::Mat BGR;
	if (bSaveDebugImages)
	{
		cv::Mat BGRA(RenderHeight, RenderWidth, CV_8UC4,
			const_cast<void*>(static_cast<const void*>(Pixels.GetData())));
		cv::cvtColor(BGRA, BGR, cv::COLOR_BGRA2BGR);
	}

	// ── Файл мітки YOLO: "<class> <cx> <cy> <w> <h>", нормалізовано до [0,1] ──────
	FString LabelText;
	for (const FLabel& Label : Labels)
	{
		const float Cx = (Label.X + Label.W * 0.5f) / RenderWidth;
		const float Cy = (Label.Y + Label.H * 0.5f) / RenderHeight;
		const float W  = Label.W / RenderWidth;
		const float H  = Label.H / RenderHeight;
		LabelText += FString::Printf(TEXT("%d %.6f %.6f %.6f %.6f\n"), Label.ClassId, Cx, Cy, W, H);
	}
	FFileHelper::SaveStringToFile(LabelText, *LabelPath, FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);

	// ── Файл .meta.json для кадру (той самий порядок об'єктів, що й у .txt вище) —
	//    відповідає схемі custom_objects_dataset, тож пайплайн позиціонування читає його як є ──
	{
		TSharedRef<FJsonObject> Meta = MakeShared<FJsonObject>();
		Meta->SetStringField(TEXT("image"), ImageName);

		TArray<TSharedPtr<FJsonValue>> MetaObjs;
		for (const FLabel& Label : Labels)
		{
			TSharedRef<FJsonObject> O = MakeShared<FJsonObject>();
			O->SetStringField(TEXT("id"),    Label.Id);
			O->SetStringField(TEXT("type"),  Label.Type);
			O->SetNumberField(TEXT("class"), Label.ClassId);

			TArray<TSharedPtr<FJsonValue>> Px;  // [x1, y1, x2, y2] у пікселях (обрізаний box, == рядок у .txt)
			Px.Add(MakeShared<FJsonValueNumber>(Label.X));
			Px.Add(MakeShared<FJsonValueNumber>(Label.Y));
			Px.Add(MakeShared<FJsonValueNumber>(Label.X + Label.W));
			Px.Add(MakeShared<FJsonValueNumber>(Label.Y + Label.H));
			O->SetArrayField(TEXT("bbox_px"), Px);

			O->SetNumberField(TEXT("latitude"),  Label.CentreGeo.Y);
			O->SetNumberField(TEXT("longitude"), Label.CentreGeo.X);
			O->SetNumberField(TEXT("altitude"),  Label.CentreGeo.Z);
			MetaObjs.Add(MakeShared<FJsonValueObject>(O));
		}
		Meta->SetArrayField(TEXT("objects"), MetaObjs);

		FString MetaOut;
		TSharedRef<TJsonWriter<>> MetaWriter = TJsonWriterFactory<>::Create(&MetaOut);
		FJsonSerializer::Serialize(Meta, MetaWriter);
		FFileHelper::SaveStringToFile(MetaOut, *MetaPath, FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);
	}

	// ── Гео-позиція камери для цього кадру → exp_geo_position.txt у момент запису ──
	if (CaptureComp)
	{
		const FVector CamWorldM = CaptureComp->GetComponentLocation() * 0.01;
		const FVector CamGeo    = WorldMetersToGeographic(CamWorldM);  // (довгота, широта, висота)
		GeoPositionLines.Add(FString::Printf(TEXT("%s %.10f %.10f %.4f"),
			*BaseName, CamGeo.Y, CamGeo.X, CamGeo.Z));
	}

	// ── Опційне анотоване debug-зображення ──────────────────────────────────────
	if (bSaveDebugImages)
	{
		cv::Mat Dbg = BGR.clone();
		for (const FLabel& Label : Labels)
		{
			const cv::Rect Box(FMath::RoundToInt(Label.X), FMath::RoundToInt(Label.Y),
			                   FMath::RoundToInt(Label.W), FMath::RoundToInt(Label.H));
			const bool bIsTarget = Label.Id == TargetId;
			const cv::Scalar Colour = bIsTarget ? cv::Scalar(0, 200, 255) : cv::Scalar(0, 220, 0);
			cv::rectangle(Dbg, Box, Colour, bIsTarget ? 3 : 2, cv::LINE_AA);

			const std::string Text = TCHAR_TO_UTF8(*FString::Printf(TEXT("%s"), *Label.Id));
			cv::putText(Dbg, Text, cv::Point(Box.x + 2, FMath::Max(12, Box.y - 4)),
				cv::FONT_HERSHEY_SIMPLEX, 0.45, cv::Scalar(0, 0, 0), 3, cv::LINE_AA);
			cv::putText(Dbg, Text, cv::Point(Box.x + 2, FMath::Max(12, Box.y - 4)),
				cv::FONT_HERSHEY_SIMPLEX, 0.45, Colour, 1, cv::LINE_AA);
		}
		const std::string Head = TCHAR_TO_UTF8(*FString::Printf(
			TEXT("target=%s  r=%.0fm  az=%.0f  el=%.0f"), *TargetId, Shot.RadiusMeters, Shot.AzimuthDeg, Shot.ElevationDeg));
		cv::putText(Dbg, Head, cv::Point(8, 20), cv::FONT_HERSHEY_SIMPLEX, 0.5, cv::Scalar(0, 0, 0), 3, cv::LINE_AA);
		cv::putText(Dbg, Head, cv::Point(8, 20), cv::FONT_HERSHEY_SIMPLEX, 0.5, cv::Scalar(255, 255, 255), 1, cv::LINE_AA);

		cv::imwrite(TCHAR_TO_UTF8(*(DebugDir / (BaseName + TEXT(".png")))), Dbg);
	}

	// ── Рядок маніфесту ────────────────────────────────────────────────────────
	auto Vec3 = [](const FVector& V) -> TSharedPtr<FJsonValue>
	{
		TArray<TSharedPtr<FJsonValue>> A;
		A.Add(MakeShared<FJsonValueNumber>(V.X));
		A.Add(MakeShared<FJsonValueNumber>(V.Y));
		A.Add(MakeShared<FJsonValueNumber>(V.Z));
		return MakeShared<FJsonValueArray>(A);
	};

	TSharedRef<FJsonObject> FrameObj = MakeShared<FJsonObject>();
	FrameObj->SetStringField(TEXT("image"),         Split / ImageName);
	FrameObj->SetStringField(TEXT("split"),         Split);
	FrameObj->SetStringField(TEXT("target_id"),     TargetId);
	FrameObj->SetNumberField(TEXT("radius_m"),      Shot.RadiusMeters);
	FrameObj->SetNumberField(TEXT("azimuth_deg"),   Shot.AzimuthDeg);
	FrameObj->SetNumberField(TEXT("elevation_deg"), Shot.ElevationDeg);

	// Поза камери, з якої відрендерено цей кадр, — достатньо, щоб перетворити будь-
	// який піксель назад у світовий промінь і, разом із координатами об'єктів нижче,
	// відновити позицію маркера.
	if (CaptureComp)
	{
		const FTransform CamXf = CaptureComp->GetComponentTransform();
		const FVector    CamWorldM = CamXf.GetLocation() * 0.01;
		const FRotator   CamRot    = CamXf.Rotator();
		TSharedRef<FJsonObject> CamJson = MakeShared<FJsonObject>();
		CamJson->SetField(TEXT("world_m"), Vec3(CamWorldM));
		CamJson->SetField(TEXT("geographic_lon_lat_h"), Vec3(WorldMetersToGeographic(CamWorldM)));
		TArray<TSharedPtr<FJsonValue>> Pyr;
		Pyr.Add(MakeShared<FJsonValueNumber>(CamRot.Pitch));
		Pyr.Add(MakeShared<FJsonValueNumber>(CamRot.Yaw));
		Pyr.Add(MakeShared<FJsonValueNumber>(CamRot.Roll));
		CamJson->SetArrayField(TEXT("rotation_pyr_deg"), Pyr);
		CamJson->SetNumberField(TEXT("h_fov_deg"), CaptureComp->FOVAngle);
		FrameObj->SetObjectField(TEXT("camera"), CamJson);
	}

	TArray<TSharedPtr<FJsonValue>> ObjectsJson;
	for (const FLabel& Label : Labels)
	{
		TSharedRef<FJsonObject> ObjJson = MakeShared<FJsonObject>();
		ObjJson->SetStringField(TEXT("id"),       Label.Id);
		ObjJson->SetStringField(TEXT("type"),     Label.Type);
		ObjJson->SetNumberField(TEXT("class_id"), Label.ClassId);

		TArray<TSharedPtr<FJsonValue>> BoxPx;
		BoxPx.Add(MakeShared<FJsonValueNumber>(Label.X));
		BoxPx.Add(MakeShared<FJsonValueNumber>(Label.Y));
		BoxPx.Add(MakeShared<FJsonValueNumber>(Label.W));
		BoxPx.Add(MakeShared<FJsonValueNumber>(Label.H));
		ObjJson->SetArrayField(TEXT("bbox_px"), BoxPx);

		TArray<TSharedPtr<FJsonValue>> BoxYolo;
		BoxYolo.Add(MakeShared<FJsonValueNumber>((Label.X + Label.W * 0.5f) / RenderWidth));
		BoxYolo.Add(MakeShared<FJsonValueNumber>((Label.Y + Label.H * 0.5f) / RenderHeight));
		BoxYolo.Add(MakeShared<FJsonValueNumber>(Label.W / RenderWidth));
		BoxYolo.Add(MakeShared<FJsonValueNumber>(Label.H / RenderHeight));
		ObjJson->SetArrayField(TEXT("bbox_yolo"), BoxYolo);

		ObjJson->SetNumberField(TEXT("visible_fraction"), Label.VisibleFraction);

		// Просторові координати центру маркера (прив'язаного до землі).
		ObjJson->SetField(TEXT("centre_world_m"), Vec3(Label.CentreWorldM));
		TSharedRef<FJsonObject> GeoJson = MakeShared<FJsonObject>();
		GeoJson->SetNumberField(TEXT("latitude"),  Label.CentreGeo.Y);
		GeoJson->SetNumberField(TEXT("longitude"), Label.CentreGeo.X);
		GeoJson->SetNumberField(TEXT("height_m"),  Label.CentreGeo.Z);
		ObjJson->SetObjectField(TEXT("centre_geographic"), GeoJson);
		ObjJson->SetField(TEXT("centre_camera_m"), Vec3(Label.CentreCameraM)); // X вперед, Y вправо, Z вгору
		ObjJson->SetNumberField(TEXT("range_m"), Label.RangeM);

		ObjectsJson.Add(MakeShared<FJsonValueObject>(ObjJson));
	}
	FrameObj->SetArrayField(TEXT("objects"), ObjectsJson);
	ManifestFrames.Add(MakeShared<FJsonValueObject>(FrameObj));

	++SavedFrameCount;
	return true;
}

void AYoloMarkerDatasetActor::WriteDatasetYaml() const
{
	FString Yaml;
	Yaml += FString::Printf(TEXT("path: %s\n"), *FPaths::ConvertRelativePathToFull(OutputRootDir).Replace(TEXT("\\"), TEXT("/")));
	Yaml += TEXT("train: images/train\n");
	Yaml += TEXT("val: images/val\n");
	Yaml += FString::Printf(TEXT("nc: %d\n"), ClassNames.Num());
	Yaml += TEXT("names:\n");
	for (int32 i = 0; i < ClassNames.Num(); ++i)
		Yaml += FString::Printf(TEXT("  %d: %s\n"), i, *ClassNames[i]);

	Yaml += TEXT("\n");
	Yaml += TEXT("# YOLO detector trains on images/ + labels/*.txt only.\n");
	Yaml += TEXT("# labels/<split>/<stem>.meta.json — per-object id/type/class + pixel bbox + lat/long/alt,\n");
	Yaml += TEXT("#   same order as the .txt lines:\n");
	Yaml += TEXT("#   {\"image\": \"<stem>.jpg\", \"objects\": [{\"id\":..,\"type\":..,\"class\":..,\n");
	Yaml += TEXT("#     \"bbox_px\":[x1,y1,x2,y2],\"latitude\":..,\"longitude\":..,\"altitude\":..}, ...]}\n");
	Yaml += TEXT("# virtual_map.json      — markerId -> {latitude, longitude} for every marker.\n");
	Yaml += TEXT("# exp_geo_position.txt  — '<stem> <lat> <lon> <alt_m>' camera position per frame.\n");
	Yaml += TEXT("# dataset.json          — richer per-frame camera pose + per-object world/camera coords.\n");

	FFileHelper::SaveStringToFile(Yaml, *(OutputRootDir / TEXT("data.yaml")), FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);
}

void AYoloMarkerDatasetActor::WriteManifest() const
{
	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetStringField(TEXT("dataset"),          TEXT("yolo-marker-detection"));
	Root->SetNumberField(TEXT("image_width"),      RenderWidth);
	Root->SetNumberField(TEXT("image_height"),     RenderHeight);
	Root->SetNumberField(TEXT("saved_frames"),     SavedFrameCount);
	Root->SetNumberField(TEXT("attempted_shots"),  AttemptedShotCount);
	Root->SetNumberField(TEXT("planned_shots"),    Shots.Num());
	Root->SetNumberField(TEXT("marker_count"),     Objects.Num());
	Root->SetNumberField(TEXT("random_seed"),      RandomSeed);
	Root->SetNumberField(TEXT("aim_jitter_deg"),   AimJitterDeg);
	Root->SetBoolField(TEXT("camera_roll_enabled"), bRandomizeCameraRoll);
	Root->SetNumberField(TEXT("max_camera_roll_deg"), bRandomizeCameraRoll ? MaxCameraRollDeg : 0.0f);

	TArray<TSharedPtr<FJsonValue>> ClassesJson;
	for (int32 i = 0; i < ClassNames.Num(); ++i)
	{
		TSharedRef<FJsonObject> C = MakeShared<FJsonObject>();
		C->SetNumberField(TEXT("id"), i);
		C->SetStringField(TEXT("name"), ClassNames[i]);
		ClassesJson.Add(MakeShared<FJsonValueObject>(C));
	}
	Root->SetArrayField(TEXT("classes"), ClassesJson);

	// Пояснення, як читати просторові координати, що супроводжують кожну мітку.
	TSharedRef<FJsonObject> CoordsDoc = MakeShared<FJsonObject>();
	CoordsDoc->SetStringField(TEXT("meta_json"),   TEXT("labels/<split>/<stem>.meta.json: per object id/type/class, bbox_px [x1,y1,x2,y2], latitude, longitude, altitude — object order matches the YOLO .txt"));
	CoordsDoc->SetStringField(TEXT("virtual_map"), TEXT("virtual_map.json: markerId -> {latitude, longitude} for every marker"));
	CoordsDoc->SetStringField(TEXT("geo_position"),TEXT("exp_geo_position.txt: '<stem> <lat> <lon> <alt_m>' — camera position per saved frame"));
	CoordsDoc->SetStringField(TEXT("world_m"),     TEXT("centre_world_m: Unreal world space, metres (X fwd, Y right, Z up)"));
	CoordsDoc->SetStringField(TEXT("camera_m"),    TEXT("centre_camera_m: marker centre in the frame's camera frame, metres (X fwd, Y right, Z up)"));
	CoordsDoc->SetStringField(TEXT("range_m"),     TEXT("straight-line camera -> marker centre distance, metres"));
	Root->SetObjectField(TEXT("coordinate_reference"), CoordsDoc);

	Root->SetArrayField(TEXT("frames"), ManifestFrames);

	FString Output;
	TSharedRef<TJsonWriter<>> Writer = TJsonWriterFactory<>::Create(&Output);
	FJsonSerializer::Serialize(Root, Writer);
	FFileHelper::SaveStringToFile(Output, *(OutputRootDir / TEXT("dataset.json")), FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);
}

void AYoloMarkerDatasetActor::WriteReferenceFiles() const
{
	// classes.json : назва -> id класу
	{
		TSharedRef<FJsonObject> C = MakeShared<FJsonObject>();
		for (int32 i = 0; i < ClassNames.Num(); ++i)
			C->SetNumberField(ClassNames[i], i);
		FString Out;
		TSharedRef<TJsonWriter<>> W = TJsonWriterFactory<>::Create(&Out);
		FJsonSerializer::Serialize(C, W);
		FFileHelper::SaveStringToFile(Out, *(OutputRootDir / TEXT("classes.json")), FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);
	}

	// virtual_map.json : markerId -> { latitude, longitude } (для кожного маркера — центр,
	// прив'язаний до землі, там де це розв'язано, інакше — вихідні lat/lon маркера з карти)
	{
		TSharedRef<FJsonObject> Map = MakeShared<FJsonObject>();
		for (const FCustomSurroundingObject& Obj : Objects)
		{
			if (Obj.ObjectID.IsEmpty())
				continue;
			double Lat = Obj.Latitude;
			double Lon = Obj.Longitude;
			if (Obj.bGroundHeightResolved)
			{
				const FVector Geo = WorldMetersToGeographic(Obj.WorldLocationMeters); // (довгота, широта, висота)
				Lat = Geo.Y;
				Lon = Geo.X;
			}
			TSharedRef<FJsonObject> Entry = MakeShared<FJsonObject>();
			Entry->SetNumberField(TEXT("latitude"),  Lat);
			Entry->SetNumberField(TEXT("longitude"), Lon);
			Map->SetObjectField(Obj.ObjectID, Entry);
		}
		FString Out;
		TSharedRef<TJsonWriter<>> W = TJsonWriterFactory<>::Create(&Out);
		FJsonSerializer::Serialize(Map, W);
		FFileHelper::SaveStringToFile(Out, *(OutputRootDir / TEXT("virtual_map.json")), FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);
	}

	// exp_geo_position.txt : "<frame_stem> <lat> <lon> <alt_m>" на кожен збережений кадр
	FFileHelper::SaveStringToFile(
		FString::Join(GeoPositionLines, TEXT("\n")),
		*(OutputRootDir / TEXT("exp_geo_position.txt")), FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);
}

void AYoloMarkerDatasetActor::FinishGeneration(bool bCancelled)
{
	WriteDatasetYaml();
	WriteManifest();
	WriteReferenceFiles();

	bRunning = false;
	SetActorTickEnabled(false);
	UnregisterCesiumCaptureCamera();
	EndTilesetCaptureMode();
	CaptureComp->TextureTarget = nullptr;
	RenderTarget = nullptr;

	UE_LOG(LogUAV, Log, TEXT("YoloMarkerDataset: %s — збережено %d кадрів з %d спроб (%d заплановано) → %s"),
		bCancelled ? TEXT("СКАСОВАНО") : TEXT("ГОТОВО"),
		SavedFrameCount, AttemptedShotCount, Shots.Num(), *OutputRootDir);

	LastState = bCancelled ? TEXT("cancelled") : TEXT("done");
	RestoreBenchParams();
}

// ─────────────────────────────────────────────────────────────────────────────
// Запуск зі стенда (UTestSessionSubsystem: START_DATASET / DATASET_STATUS / CANCEL_DATASET)
// ─────────────────────────────────────────────────────────────────────────────

bool AYoloMarkerDatasetActor::StartFromBench(const FJsonObject& Params, const FString& OutputDir, FString& OutError)
{
	if (bRunning)
	{
		OutError = TEXT("dataset generation is already running");
		return false;
	}

	const auto Normalize = [](const FString& Name) { return Name.Replace(TEXT("_"), TEXT("")).ToLower(); };
	TMap<FString, FProperty*> Known;
	for (TFieldIterator<FProperty> It(StaticClass(), EFieldIteratorFlags::ExcludeSuper); It; ++It)
	{
		if (!It->HasAnyPropertyFlags(CPF_Edit)) continue;
		FString Name = It->GetName();
		if (It->IsA<FBoolProperty>()) Name.RemoveFromStart(TEXT("b"), ESearchCase::CaseSensitive);
		Known.Add(Normalize(Name), *It);
	}

	const auto Set = [this, &OutError](FProperty* Property, const TSharedPtr<FJsonValue>& Value, const FString& Name)
	{
		void* Address = Property->ContainerPtrToValuePtr<void>(this);
		if (!BenchBackup.Contains(Property))
			BenchBackup.Add(Property, FJsonObjectConverter::UPropertyToJsonValue(Property, Address));
		if (Value.IsValid() && !Value->IsNull() && FJsonObjectConverter::JsonValueToUProperty(Value, Property, Address)) return true;
		OutError = FString::Printf(TEXT("params.%s: invalid value"), *Name);
		return false;
	};

	bool bOk = true;
	for (const auto& Pair : Params.Values)
	{
		const FString Name(*Pair.Key);
		FProperty* const* Property = Known.Find(Normalize(Name));
		if (!Property || (*Property)->GetFName() == GET_MEMBER_NAME_CHECKED(AYoloMarkerDatasetActor, OutputRootDir))
		{
			OutError = FString::Printf(TEXT("params: unknown key '%s'"), *Name);
			bOk = false;
		}
		else
		{
			bOk = Set(*Property, Pair.Value, Name);
		}
		if (!bOk) break;
	}

	// Межі з Details-панелі діють лише в редакторі, тож критичні перевіряємо тут.
	if (bOk && (RenderWidth < 32 || RenderHeight < 32 || RenderWidth > 8192 || RenderHeight > 8192 ||
		CameraFOV < 10.0f || CameraFOV > 150.0f || AzimuthStep < 1.0f || ElevationStep < 1.0f ||
		OrbitRadiiMeters.Num() == 0 || OrbitRadiiMeters.ContainsByPredicate([](float R) { return R <= 0.0f; })))
	{
		OutError = TEXT("params: render size must be 32..8192, camera_fov 10..150, steps >= 1, orbit_radii_meters > 0");
		bOk = false;
	}
	if (bOk && (PartCount < 1 || PartIndex < 0 || PartIndex >= PartCount))
	{
		OutError = TEXT("params: part_index must be 0..part_count-1");
		bOk = false;
	}
	// Явно вказаний файл об'єктів не підміняємо резервним.
	if (bOk && Params.HasField(TEXT("objects_source_file_path")) && !FPaths::FileExists(ObjectsSourceFilePath))
	{
		OutError = FString::Printf(TEXT("objects file not found: %s"), *ObjectsSourceFilePath);
		bOk = false;
	}

	if (bOk)
	{
		FProperty* OutputProperty = Known.FindChecked(Normalize(TEXT("OutputRootDir")));
		Set(OutputProperty, MakeShared<FJsonValueString>(OutputDir), TEXT("output_dir"));
		LastStartError.Reset();
		GenerateDataset();
		if (!bRunning)
		{
			OutError = LastStartError.IsEmpty() ? TEXT("dataset generation did not start") : LastStartError;
			bOk = false;
		}
	}
	if (!bOk) RestoreBenchParams();
	return bOk;
}

void AYoloMarkerDatasetActor::RestoreBenchParams()
{
	for (const TPair<FProperty*, TSharedPtr<FJsonValue>>& Pair : BenchBackup)
	{
		FJsonObjectConverter::JsonValueToUProperty(Pair.Value, Pair.Key, Pair.Key->ContainerPtrToValuePtr<void>(this));
	}
	BenchBackup.Reset();
}

TSharedRef<FJsonObject> AYoloMarkerDatasetActor::DescribeProgress() const
{
	TSharedRef<FJsonObject> R = MakeShared<FJsonObject>();
	R->SetStringField(TEXT("state"), LastState);
	R->SetNumberField(TEXT("shot"), ShotCursor);
	R->SetNumberField(TEXT("shots_total"), Shots.Num());
	R->SetNumberField(TEXT("saved"), SavedFrameCount);
	R->SetStringField(TEXT("output_dir"), LastOutputDir);
	return R;
}

// ─────────────────────────────────────────────────────────────────────────────
// Реєстрація камери в Cesium — чому це потрібно, дивись у GenerateDataset().
// Дзеркалить умови ACesium3DTileset::GetSceneCaptures (перспективна проєкція, RT
// з розміром, валідний FOV) та API ACesiumCameraManager зі стабільним id, який
// використовує бортова камера AAirplane.
// ─────────────────────────────────────────────────────────────────────────────

void AYoloMarkerDatasetActor::SyncCesiumCaptureCamera()
{
	if (!CaptureComp || !RenderTarget ||
		CaptureComp->ProjectionType != ECameraProjectionMode::Perspective ||
		CaptureComp->FOVAngle <= 0.f ||
		RenderTarget->SizeX < 1 || RenderTarget->SizeY < 1)
		return;

	if (!CesiumCameraManager.IsValid())
		CesiumCameraManager = ACesiumCameraManager::GetDefaultCameraManager(this);
	ACesiumCameraManager* Mgr = CesiumCameraManager.Get();
	if (!Mgr)
		return;

	// FOVAngle — горизонтальні градуси. Реєструємо ШИРШИЙ фрустум, ніж рендеримо
	// (× CesiumFrustumMargin, з обмеженням у 170°), щоб Cesium також вантажив/деталізував
	// тайли одразу за межею кадру — інакше ці крайові тайли відстають на кадр-два й
	// виглядають як прогалини.
	const float RegisterFov = FMath::Min(CaptureComp->FOVAngle * FMath::Max(CesiumFrustumMargin, 1.0f), 170.0f);
	const FCesiumCamera Cam(
		FVector2D(RenderTarget->SizeX, RenderTarget->SizeY),
		CaptureComp->GetComponentLocation(),
		CaptureComp->GetComponentRotation(),
		RegisterFov);

	if (CesiumCameraId == INDEX_NONE)
		CesiumCameraId = Mgr->AddCamera(Cam);
	else if (!Mgr->UpdateCamera(CesiumCameraId, Cam))
		CesiumCameraId = Mgr->AddCamera(Cam); // менеджер перестворено / id втрачено — додаємо знову
}

void AYoloMarkerDatasetActor::UnregisterCesiumCaptureCamera()
{
	if (CesiumCameraId == INDEX_NONE)
		return;
	if (ACesiumCameraManager* Mgr = CesiumCameraManager.Get())
		Mgr->RemoveCamera(CesiumCameraId);
	CesiumCameraId = INDEX_NONE;
}

// updateTilesetOptionsFromProperties() копіює ці поля в нативні опції набору тайлів
// кожен тік, тож пряме присвоєння набуває чинності вже наступного кадру — без оновлення вручну.
void AYoloMarkerDatasetActor::BeginTilesetCaptureMode()
{
	SavedTilesetCulling.Reset();
	for (const TObjectPtr<ACesium3DTileset>& T : SweepTilesets)
	{
		if (!T)
		{
			SavedTilesetCulling.Add({ false, false, true, false, 64.0 });
			continue;
		}

		SavedTilesetCulling.Add({
			T->ForbidHoles,
			T->EnableFogCulling,
			T->EnableFrustumCulling,
			T->EnforceCulledScreenSpaceError,
			T->CulledScreenSpaceError });

		T->ForbidHoles                   = true;   // деталізація "вниз" до завантаженого батька, ніколи чорна прогалина
		T->EnableFogCulling              = false;  // залишає тайли горизонту/краю кадру в робочому наборі
		T->EnableFrustumCulling          = false;  // тайли поза фрустумом лишаються вибраними — без прогалин від відсікання
		T->EnforceCulledScreenSpaceError = true;   // ...але лише як груба "оболонка", щоб вартість була обмеженою
		T->CulledScreenSpaceError        = FMath::Max(CulledTileScreenSpaceError, 1.0);

		// Детермінований офлайн-вибір тайлів: GetLoadProgress() дійсно сходиться до
		// 100 для статичної пози, замість того щоб коливатися в межах 96-99 під час
		// асинхронного стрімінгу, тож кожен постріл швидко проходить поріг "готовності"
		// замість того, щоб чекати до MaxSettleFrames.
		T->PlayMovieSequencer();
	}
}

void AYoloMarkerDatasetActor::EndTilesetCaptureMode()
{
	for (int32 i = 0; i < SweepTilesets.Num(); ++i)
	{
		ACesium3DTileset* T = SweepTilesets[i].Get();
		if (!T || !SavedTilesetCulling.IsValidIndex(i))
			continue;
		T->StopMovieSequencer();
		T->ForbidHoles                   = SavedTilesetCulling[i].ForbidHoles;
		T->EnableFogCulling              = SavedTilesetCulling[i].FogCulling;
		T->EnableFrustumCulling          = SavedTilesetCulling[i].FrustumCulling;
		T->EnforceCulledScreenSpaceError = SavedTilesetCulling[i].EnforceCulledSSE;
		T->CulledScreenSpaceError        = SavedTilesetCulling[i].CulledSSE;
	}
	SavedTilesetCulling.Reset();
	SweepTilesets.Reset();
}

float AYoloMarkerDatasetActor::MinTilesetLoadProgress() const
{
	float MinProgress = 100.0f;
	bool  bAny = false;
	for (const TObjectPtr<ACesium3DTileset>& T : SweepTilesets)
	{
		if (!T)
			continue;
		bAny = true;
		MinProgress = FMath::Min(MinProgress, T->GetLoadProgress());
	}
	return bAny ? MinProgress : 100.0f;
}

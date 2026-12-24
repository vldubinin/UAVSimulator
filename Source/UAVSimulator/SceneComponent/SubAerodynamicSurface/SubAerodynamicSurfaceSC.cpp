// Заповніть примітку про авторські права на сторінці Description в Project Settings.

#include "SubAerodynamicSurfaceSC.h"
#include "UAVSimulator/UAVSimulator.h"
#include "UAVSimulator/Util/AerodynamicPhysicsLibrary.h"
#include "UAVSimulator/Util/AerodynamicProfileLookup.h"
#include "UAVSimulator/Util/AerodynamicDebugRenderer.h"
#include "UAVSimulator/Util/ControlInputMapper.h"
#include "UAVSimulator/Util/AerodynamicUtil.h"
#include "UAVSimulator/Subsystem/UAVSimulationSubsystem.h"
#include "DrawDebugHelpers.h"

USubAerodynamicSurfaceSC::USubAerodynamicSurfaceSC()
{
	PrimaryComponentTick.bCanEverTick = true;

	Start3DProfile = TArray<FVector>();
	End3DProfile   = TArray<FVector>();
	StartChord     = FChord();
	EndChord       = FChord();
	CenterOfPressure         = FVector();
	SurfaceArea              = 0.f;
	DistanceToCenterOfMass   = 0.f;
}

void USubAerodynamicSurfaceSC::InitComponent(
	TArray<FVector> InStart3DProfile, TArray<FVector> InEnd3DProfile,
	FName SurfaceName, float CenterOfPressureOffset, FVector GlobalSurfaceCenterOfMass,
	float InMinFlapAngle, float InMaxFlapAngle,
	float InStartFlapPosition, float InEndFlapPosition,
	UDataTable* ProfileAerodynamicTable, bool IsMirrorSurface,
	EFlapType SurfaceFlapType, UControlSurfaceSC* ControlSurfaceSC)
{
	Start3DProfile = InStart3DProfile;
	End3DProfile   = InEnd3DProfile;

	// Хорди визначаються за екстремумами X профілю (передня і задня кромки)
	StartChord = AerodynamicUtil::FindChord(Start3DProfile);
	EndChord   = AerodynamicUtil::FindChord(End3DProfile);

	// AerodynamicTable може бути nullptr — в такому випадку сили розраховуватимуться як нуль
	AerodynamicTable = ProfileAerodynamicTable;

	// Центр тиску — точка прикладання аеродинамічних сил (локальний простір)
	CenterOfPressure = UAerodynamicPhysicsLibrary::FindCenterOfPressure(StartChord, EndChord, CenterOfPressureOffset);
	CenterOfPressurePercent = FMath::Clamp(CenterOfPressureOffset, 0.f, 100.f);
	// Площа чотирикутної секції поверхні (в cm²)
	SurfaceArea      = UAerodynamicPhysicsLibrary::CalculateQuadSurfaceArea(StartChord, EndChord);

	// Відстань від центру тиску до центру мас потрібна для розрахунку моменту
	const FTransform& Transform = GetComponentTransform();
	FVector WorldCoP = Transform.TransformPosition(CenterOfPressure);
	DistanceToCenterOfMass = FVector::Dist(GlobalSurfaceCenterOfMass, WorldCoP);

	MinFlapAngle      = InMinFlapAngle;
	MaxFlapAngle      = InMaxFlapAngle;
	StartFlapPosition = InStartFlapPosition;
	EndFlapPosition   = InEndFlapPosition;

	IsMirror       = IsMirrorSurface;
	FlapType       = SurfaceFlapType;
	ControlSurface = ControlSurfaceSC;

	// Відображення геометрії поверхні у редакторі (незалежно від наявності AerodynamicTable)
	AerodynamicDebugRenderer::DrawSurface(this, StartChord, EndChord, Start3DProfile, End3DProfile, SurfaceName);
	AerodynamicDebugRenderer::DrawFlap(this, StartChord, EndChord, StartFlapPosition, EndFlapPosition, MinFlapAngle, MaxFlapAngle, SurfaceName);
	AerodynamicDebugRenderer::DrawCrosshairs(this, CenterOfPressure, SurfaceName);
	if (!bShowLabels) return;

	// Мітка площі поверхні
	AerodynamicDebugRenderer::DrawLabel(this,
		FString::Printf(TEXT("Area: %f sm²"), SurfaceArea),
		CenterOfPressure, FVector(0.f, 0.f, 50.f), FRotator(90.f, 180.f, 0.f), FColor::Red,
		FName(FString::Printf(TEXT("Area_%s"), *SurfaceName.ToString())));
	// Мітка відстані до центру мас
	AerodynamicDebugRenderer::DrawLabel(this,
		FString::Printf(TEXT("Dist to CoM: %f"), DistanceToCenterOfMass),
		CenterOfPressure, FVector(-20.f, 0.f, 50.f), FRotator(90.f, 180.f, 0.f), FColor::Red,
		FName(FString::Printf(TEXT("Distance_%s"), *SurfaceName.ToString())));
}

void USubAerodynamicSurfaceSC::SetPitchingMomentSettings(bool bApply, float ReferencePercent)
{
	bApplyProfilePitchingMoment   = bApply;
	ProfileMomentReferencePercent = FMath::Clamp(ReferencePercent, 0.f, 100.f);
}

FAerodynamicForce USubAerodynamicSurfaceSC::CalculateForcesOnSubSurface(
	FVector LinearVelocity, FVector AngularVelocity,
	FVector GlobalCenterOfMassInWorld, FVector AirflowDirection,
	FControlInputState ControlState, bool bVisualizeForces, float DeltaTime)
{
	const FTransform& Transform = GetComponentTransform();

	// Переводимо збережені локальні хорди у світовий простір для поточного кадру
	FChord StartChordInWorld = FChord(
		Transform.TransformPosition(StartChord.StartPoint),
		Transform.TransformPosition(StartChord.EndPoint));
	FChord EndChordInWorld = FChord(
		Transform.TransformPosition(EndChord.StartPoint),
		Transform.TransformPosition(EndChord.EndPoint));

	FVector CenterOfPressureInWorld = Transform.TransformPosition(CenterOfPressure);

	// Середній напрямок хорди: усереднення напрямків двох крайніх хорд секції
	FVector StartChordDirection = (StartChordInWorld.StartPoint - StartChordInWorld.EndPoint).GetSafeNormal();
	FVector EndChordDirection   = (EndChordInWorld.StartPoint   - EndChordInWorld.EndPoint).GetSafeNormal();
	FVector AverageChordDirection = (StartChordDirection + EndChordDirection).GetSafeNormal();

	float AverageChordLength = UAerodynamicPhysicsLibrary::CalculateAverageChordLength(StartChordInWorld, EndChordInWorld);

	// Вектор відносного положення центру тиску від центру мас (для розрахунку моменту)
	FVector RelativePosition    = CenterOfPressureInWorld - GlobalCenterOfMassInWorld;
	// Швидкість від обертального руху секції відносно центру мас (ω × r)
	FVector RotationalVelocity  = FVector::CrossProduct(AngularVelocity, RelativePosition);

	// Вітер у точці центру тиску цього сегмента — своя точка для кожного сегмента, тож
	// крило в пориві й фюзеляж поза ним отримують коректно різний внесок.
	FVector Wind = FVector::ZeroVector;
	if (UUAVSimulationSubsystem* Subsystem = GetWorld()->GetSubsystem<UUAVSimulationSubsystem>())
		Wind = Subsystem->GetWindVelocityAtLocation(CenterOfPressureInWorld);

	// Результуюча швидкість повітря відносно поверхні = -V_linear + Wind - V_rotational
	FVector WorldAirVelocity    = -LinearVelocity + Wind - RotationalVelocity;

	// SurfaceArea рахується в локальних (незмасштабованих) координатах — переводимо у світові,
	// щоб площа масштабувалась разом з актором (CalibrationSettings), як і плечі сил.
	// Локальна X — хорда, локальна Y — розмах.
	const FVector WorldScale = GetComponentScale();
	const float   WorldArea  = SurfaceArea * FMath::Abs(WorldScale.X * WorldScale.Y);

	float Speed           = UAerodynamicPhysicsLibrary::VelocityToMetersPerSecond(WorldAirVelocity);
	float AoA             = UAerodynamicPhysicsLibrary::CalculateAngleOfAttack(WorldAirVelocity, AverageChordDirection, GetUpVector());
	float DynamicPressure = 0.5f * AirDensity * (Speed * Speed);  // q = 0.5 * ρ * V² (Па)

	// Визначаємо командний кут відхилення закрилка (без завчасного округлення — привід працює з плавним значенням)
	float CommandedAngle = ControlInputMapper::ResolveFlapAngle(FlapType, IsMirror, MinFlapAngle, MaxFlapAngle, ControlState);

	// Просуваємо привід у бік командного кута (перехідний процес) і отримуємо фактичний кут поверхні.
	// Саме фактичний, а не командний кут визначає аеродинамічну силу — інакше лаг приводу був би
	// лише косметичною анімацією, не впливаючи на фізику польоту.
	float PhysicalAngle = CommandedAngle;
	if (ControlSurface)
	{
		PhysicalAngle = ControlSurface->Move(CommandedAngle, DeltaTime);
	}
	// Захист від перерегулювання приводу: AerodynamicProfileLookup::FindProfile мовчки повертає
	// nullptr (силу 0) якщо кут виходить за межі рядків таблиці.
	PhysicalAngle = FMath::Clamp(PhysicalAngle, MinFlapAngle, MaxFlapAngle);

	// Таблиця має рядки лише для цілих кутів. Між сусідніми рядками сили інтерполюються лінійно,
	// інакше плавний рух керма змінював би їх стрибками на кожному градусі.
	// Profile == nullptr, якщо таблиця не задана.
	const int32 LowerFlapAngle = FMath::FloorToInt(PhysicalAngle);
	const float FlapFraction   = PhysicalAngle - LowerFlapAngle;
	FAerodynamicProfileRow* Profile     = AerodynamicProfileLookup::FindProfile(AerodynamicTable, LowerFlapAngle);
	FAerodynamicProfileRow* NextProfile = FlapFraction > KINDA_SMALL_NUMBER
		? AerodynamicProfileLookup::FindProfile(AerodynamicTable, LowerFlapAngle + 1)
		: nullptr;
	const auto Interpolate = [Profile, NextProfile, FlapFraction](auto&& Calculate)
	{
		const float Lower = Calculate(Profile);
		return NextProfile ? FMath::Lerp(Lower, Calculate(NextProfile), FlapFraction) : Lower;
	};

	// Розраховуємо сили в Ньютонах, конвертуємо у внутрішні одиниці Unreal (kg·cm/s²)
	float LiftPower   = Interpolate([&](FAerodynamicProfileRow* Row) { return UAerodynamicPhysicsLibrary::CalculateLift(AoA, DynamicPressure, WorldArea, Row); });
	float DragPower   = Interpolate([&](FAerodynamicProfileRow* Row) { return UAerodynamicPhysicsLibrary::CalculateDrag(AoA, DynamicPressure, WorldArea, Row); });

	// Тангажний момент (Н·м, + = кабрування в аеродинамічній конвенції).
	// Cm у таблиці задано відносно ProfileMomentReferencePercent хорди, а сила прикладається в центрі тиску
	// (її момент уже враховано через r × F) — тож переносимо Cm у центр тиску:
	//   Cm_cp = Cm_ref + Cl · (x_cp − x_ref) / c
	// Без цього момент підйомної сили враховувався б двічі.
	float TorquePower = 0.f;
	if (bApplyProfilePitchingMoment && Profile)
	{
		const float RefMomentNm = Interpolate([&](FAerodynamicProfileRow* Row) { return UAerodynamicPhysicsLibrary::CalculateTorque(AoA, DynamicPressure, WorldArea, AverageChordLength, Row); });
		const float LiftMomentTransferNm = LiftPower * AverageChordLength
			* (CenterOfPressurePercent - ProfileMomentReferencePercent) / 100.f;
		TorquePower = RefMomentNm + LiftMomentTransferNm;
	}

	// Підйомна сила — перпендикулярна до потоку і до осі розмаху
	FVector LiftForce  = UAerodynamicPhysicsLibrary::CalculateLiftDirection(WorldAirVelocity, GetRightVector())
		* UAerodynamicPhysicsLibrary::NewtonsToKiloCentimeter(LiftPower);
	// Сила опору — протилежна до напрямку руху
	FVector DragForce  = WorldAirVelocity.GetSafeNormal()
		* UAerodynamicPhysicsLibrary::NewtonsToKiloCentimeter(DragPower);
	// Тангажний момент навколо осі розмаху (конвертація Н·м → kg·cm²/s² через 10000).
	// ЗНАК: у фізиці Unreal момент уздовж +Right (для крила +Y) опускає ніс — це видно з r × F, де підйомна
	// сила позаду CoM дає +Y і пікірування. Аеродинамічний Cm > 0 означає кабрування (збільшення AoA),
	// тому вектор моменту = −Right · Cm. (Раніше тут був +Right, і від'ємний Cm профілю кабрував літак.)
	FVector TorqueForce = -GetRightVector() * (TorquePower * 10000.0f);

	FAerodynamicForce Result = FAerodynamicForce(LiftForce, DragForce, TorqueForce, RelativePosition);

	// Відображення вектора результуючої сили під час гри (зелена стрілка)
	FVector EndLocation = CenterOfPressureInWorld + Result.PositionalForce;
	FVector MidPoint = FMath::Lerp(CenterOfPressureInWorld, EndLocation, 0.5f);
	
	if (bVisualizeForces) {
		DrawDebugDirectionalArrow(GetWorld(), CenterOfPressureInWorld, MidPoint, 25.0f, FColor::Green, false, -1.f, 0, 5.0f);

		// Блакитна стрілка вітру в цій самій точці — дозволяє перевірити ефект на око,
		// без реального польоту (напрямок/загасання біля межі AWindActor).
		if (!Wind.IsNearlyZero())
		{
			AerodynamicDebugRenderer::DrawForceArrow(GetWorld(), CenterOfPressureInWorld, Wind,
				FColor::Cyan, 0.05f, 25.0f, 3.0f, -1.f);
		}
	}
	return Result;
}

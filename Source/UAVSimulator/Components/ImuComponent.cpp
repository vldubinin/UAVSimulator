#include "ImuComponent.h"

#include "Components/StaticMeshComponent.h"
#include "Dom/JsonObject.h"
#include "GameFramework/Actor.h"
#include "Serialization/JsonSerializer.h"
#include "Serialization/JsonWriter.h"
#include "UAVSimulator/Subsystem/UAVSimulationSubsystem.h"

UImuComponent::UImuComponent()
{
	PrimaryComponentTick.bCanEverTick = true;
	PrimaryComponentTick.TickGroup    = TG_PostPhysics;
}

void UImuComponent::BeginPlay()
{
	Super::BeginPlay();
	Mesh = GetOwner() ? GetOwner()->FindComponentByClass<UStaticMeshComponent>() : nullptr;
}

void UImuComponent::TickComponent(float DeltaTime, ELevelTick TickType, FActorComponentTickFunction* ThisTickFunction)
{
	Super::TickComponent(DeltaTime, TickType, ThisTickFunction);
	if (!bSensorEnabled || !Mesh || DeltaTime <= KINDA_SMALL_NUMBER) return;

	const FTransform Body = GetOwner()->GetActorTransform();
	const FVector VelocityCmS = Mesh->GetPhysicsLinearVelocity();
	const FVector Omega = Body.InverseTransformVectorNoScale(Mesh->GetPhysicsAngularVelocityInDegrees());

	if (bHasPrevVelocity)
	{
		const FVector AccelWorld = (VelocityCmS - PrevVelocityCmS) / DeltaTime - FVector(0.0, 0.0, GetWorld()->GetGravityZ());
		const FVector F = Body.InverseTransformVectorNoScale(AccelWorld) / 100.0;

		const UUAVSimulationSubsystem* Subsystem = GetWorld()->GetSubsystem<UUAVSimulationSubsystem>();
		const FSensorErrorSettings Errors = Subsystem ? Subsystem->SensorErrors : FSensorErrorSettings();
		GyroErrors.Prepare(Errors.Seed, TEXT("gyro"));
		AccelErrors.Prepare(Errors.Seed, TEXT("accelerometer"));

		// Осі Unreal: X — вперед, Y — праворуч, Z — вгору; додатні Roll і Pitch — обертання
		// навколо X та Y у від'ємному напрямку (FRotator::Quaternion).
		GyroDps   = FVector(-Omega.X, -Omega.Y, Omega.Z) + GyroErrors.NoiseAndBias(Errors.GyroNoiseDps, Errors.GyroBiasDps);
		AccelMps2 = FVector(F.X, F.Y, -F.Z) + AccelErrors.NoiseAndBias(Errors.AccelNoiseMps2, Errors.AccelBiasMps2);
		LatestTimestamp = GetWorld()->GetTimeSeconds();
		bHasData = true;
	}
	PrevVelocityCmS  = VelocityCmS;
	bHasPrevVelocity = true;
}

bool UImuComponent::GetLatestFrame(FSensorFrame& OutFrame)
{
	if (!bHasData || !bSensorEnabled) return false;

	TSharedRef<FJsonObject> Gyro = MakeShared<FJsonObject>();
	Gyro->SetNumberField(TEXT("p"), GyroDps.X);
	Gyro->SetNumberField(TEXT("q"), GyroDps.Y);
	Gyro->SetNumberField(TEXT("r"), GyroDps.Z);
	TSharedRef<FJsonObject> Accel = MakeShared<FJsonObject>();
	Accel->SetNumberField(TEXT("x"), AccelMps2.X);
	Accel->SetNumberField(TEXT("y"), AccelMps2.Y);
	Accel->SetNumberField(TEXT("z"), AccelMps2.Z);
	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetObjectField(TEXT("gyro_dps"), Gyro);
	Root->SetObjectField(TEXT("accel_mps2"), Accel);

	FString Json;
	TSharedRef<TJsonWriter<>> Writer = TJsonWriterFactory<>::Create(&Json);
	FJsonSerializer::Serialize(Root, Writer);
	const FTCHARToUTF8 Utf8(*Json);
	OutFrame.Topic     = GetSensorTopic();
	OutFrame.Timestamp = LatestTimestamp;
	OutFrame.Payload.Reset();
	OutFrame.Payload.Append(reinterpret_cast<const uint8*>(Utf8.Get()), Utf8.Length());
	return true;
}

#pragma once

#include "CoreMinimal.h"
#include "Components/ActorComponent.h"
#include "UAVSimulator/Interfaces/UAVSensorInterface.h"
#include "UAVSimulator/Util/SensorErrorModel.h"
#include "ImuComponent.generated.h"

class UStaticMeshComponent;

/**
 * Інерціальний модуль: гіроскоп і акселерометр. Топік "imu":
 *   {"gyro_dps": {"p","q","r"}, "accel_mps2": {"x","y","z"}}
 *
 * Осі — авіаційні, зв'язані з літаком: x — вперед, y — праворуч, z — вниз. p > 0 — крен на праве
 * крило, q > 0 — ніс угору, r > 0 — ніс праворуч (знаки збігаються зі зростанням roll/pitch/yaw).
 * Акселерометр показує питому силу (a − g): у горизонтальному польоті z ≈ −9.81.
 * Прискорення — різниця швидкостей за кадр. Похибки — FSensorErrorSettings.
 *
 * Вмикається разом із датчиком просторового положення (bEnableSensorAttitudeIndicator).
 */
UCLASS(ClassGroup = (UAV), meta = (BlueprintSpawnableComponent))
class UAVSIMULATOR_API UImuComponent : public UActorComponent, public IUAVSensorInterface
{
	GENERATED_BODY()

public:
	UImuComponent();

	virtual void TickComponent(float DeltaTime, ELevelTick TickType, FActorComponentTickFunction* ThisTickFunction) override;

	virtual FString GetSensorTopic() const override { return TEXT("imu"); }
	virtual bool GetLatestFrame(FSensorFrame& OutFrame) override;

protected:
	virtual void BeginPlay() override;

private:
	UPROPERTY()
	TObjectPtr<UStaticMeshComponent> Mesh = nullptr;

	FSensorErrorSource GyroErrors;
	FSensorErrorSource AccelErrors;

	FVector PrevVelocityCmS = FVector::ZeroVector;
	bool    bHasPrevVelocity = false;

	FVector GyroDps   = FVector::ZeroVector;
	FVector AccelMps2 = FVector::ZeroVector;
	double  LatestTimestamp = 0.0;
	bool    bHasData = false;
};

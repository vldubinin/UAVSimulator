#include "SensorErrorModel.h"

void FSensorErrorSource::Prepare(int32 Seed, const TCHAR* Channel)
{
	if (PreparedSeed.IsSet() && PreparedSeed.GetValue() == Seed) return;
	PreparedSeed = Seed;
	Rng.Initialize(static_cast<int32>(HashCombine(GetTypeHash(Seed), FCrc::StrCrc32(Channel))));
	UnitBias  = Gaussian3();
	UnitState = Gaussian3(); // стаціонарний початковий стан
	const double Angle = 2.0 * UE_DOUBLE_PI * Rng.GetFraction();
	FixedDirection = FVector(FMath::Cos(Angle), FMath::Sin(Angle), 0.0);
}

FVector FSensorErrorSource::Gaussian3()
{
	const auto Gaussian = [this]()
	{
		const double U1 = FMath::Max<double>(1.0 - Rng.GetFraction(), 1.0e-9);
		const double U2 = Rng.GetFraction();
		return FMath::Sqrt(-2.0 * FMath::Loge(U1)) * FMath::Cos(2.0 * UE_DOUBLE_PI * U2);
	};
	const double X = Gaussian(), Y = Gaussian(), Z = Gaussian();
	return FVector(X, Y, Z);
}

FVector FSensorErrorSource::NoiseAndBias(double NoiseStd, double BiasStd)
{
	return Gaussian3() * NoiseStd + UnitBias * BiasStd;
}

FVector FSensorErrorSource::Correlated(const FVector& Std, double TauS, double DeltaTime)
{
	const double Phi = TauS > 0.0 ? FMath::Exp(-DeltaTime / TauS) : 0.0;
	UnitState = UnitState * Phi + Gaussian3() * FMath::Sqrt(1.0 - Phi * Phi);
	return UnitState * Std;
}

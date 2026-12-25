#include "DrydenTurbulence.h"

namespace
{
	constexpr int32  NumModes  = 300;
	constexpr double MinLK     = 0.02;   // межі смуги, безрозмірна частота L·k
	constexpr double MaxLK     = 500.0;
	constexpr double KnotToMps = 0.514444;
	constexpr double FootM     = 0.3048;
}

bool FDrydenTurbulence::SigmaForLevel(const FString& Level, double& OutSigmaMps)
{
	if (Level == TEXT("none"))          OutSigmaMps = 0.0;
	else if (Level == TEXT("light"))    OutSigmaMps = 0.1 * 15.0 * KnotToMps;
	else if (Level == TEXT("moderate")) OutSigmaMps = 0.1 * 30.0 * KnotToMps;
	else return false;
	return true;
}

void FDrydenTurbulence::LowAltitudeHorizontal(double HeightAglM, double SigmaW, double& OutSigma, double& OutLengthM)
{
	const double HeightFt = FMath::Clamp(HeightAglM / FootM, 10.0, 1000.0);
	const double Base = 0.177 + 0.000823 * HeightFt;
	OutSigma   = SigmaW / FMath::Pow(Base, 0.4);
	OutLengthM = HeightFt * FootM / FMath::Pow(Base, 1.2);
}

void FDrydenTurbulence::Rebuild()
{
	Modes.Reset();
	VerticalModes.Reset();
	if (HeightAglM <= 0.0)
	{
		Modes = BuildField(SigmaMps, LengthScaleM, Seed);
		return;
	}
	double SigmaH, LengthH;
	LowAltitudeHorizontal(HeightAglM, SigmaMps, SigmaH, LengthH);
	Modes         = BuildField(SigmaH, LengthH, Seed);
	VerticalModes = BuildField(SigmaMps, FMath::Clamp(HeightAglM, 10.0 * FootM, 1000.0 * FootM), Seed ^ 0x57475553);
}

TArray<FDrydenTurbulence::FMode> FDrydenTurbulence::BuildField(double Sigma, double Length, int32 FieldSeed)
{
	TArray<FMode> Field;
	if (Sigma <= 0.0 || Length <= 0.0) return Field;

	FRandomStream Rng(static_cast<int32>(HashCombine(GetTypeHash(FieldSeed), GetTypeHash(0x44525944))));
	const auto Uniform = [&Rng]() { return static_cast<double>(Rng.GetFraction()); };

	// Стратифікація косинуса полярного кута: напрямки хвиль рівномірно вкривають сферу.
	TArray<int32> Strata;
	for (int32 i = 0; i < NumModes; ++i) Strata.Add(i);
	for (int32 i = NumModes - 1; i > 0; --i) Strata.Swap(i, Rng.RandRange(0, i));

	const double LogMin = FMath::Loge(MinLK), LogStep = (FMath::Loge(MaxLK) - LogMin) / NumModes;
	double Energy = 0.0;
	for (int32 i = 0; i < NumModes; ++i)
	{
		const double X  = FMath::Exp(LogMin + (i + Uniform()) * LogStep); // L·k
		const double Dk = (FMath::Exp(LogMin + (i + 1) * LogStep) - FMath::Exp(LogMin + i * LogStep)) / Length;
		const double E  = 8.0 * Sigma * Sigma * Length / UE_DOUBLE_PI * FMath::Pow(X, 4.0) / FMath::Pow(1.0 + X * X, 3.0);

		const double Z     = 1.0 - 2.0 * (Strata[i] + Uniform()) / NumModes;
		const double Theta = 2.0 * UE_DOUBLE_PI * Uniform();
		const double R     = FMath::Sqrt(FMath::Max(0.0, 1.0 - Z * Z));
		const FVector Direction(R * FMath::Cos(Theta), R * FMath::Sin(Theta), Z);

		// Амплітуда перпендикулярна до напрямку хвилі: дивергенція поля дорівнює нулю.
		FVector Axis1, Axis2;
		Direction.FindBestAxisVectors(Axis1, Axis2);
		const double Psi = 2.0 * UE_DOUBLE_PI * Uniform();

		FMode Mode;
		Mode.WaveVector = Direction * (X / Length);
		Mode.Amplitude  = (Axis1 * FMath::Cos(Psi) + Axis2 * FMath::Sin(Psi)) * (2.0 * FMath::Sqrt(E * Dk));
		Mode.Phase      = 2.0 * UE_DOUBLE_PI * Uniform();
		Energy += Mode.Amplitude.SizeSquared() * 0.5;
		Field.Add(Mode);
	}

	// Повна дисперсія трьох складових точно дорівнює 3σ² попри скінченну кількість мод.
	const double Scale = Sigma * FMath::Sqrt(3.0 / Energy);
	for (FMode& Mode : Field) Mode.Amplitude *= Scale;
	return Field;
}

FVector FDrydenTurbulence::Sample(const FVector& WorldLocationCm) const
{
	const FVector LocationM = WorldLocationCm / 100.0;
	FVector Gust = SampleField(Modes, LocationM);
	if (VerticalModes.Num() > 0) Gust.Z = SampleField(VerticalModes, LocationM).Z;
	return Gust * 100.0;
}

FVector FDrydenTurbulence::SampleField(const TArray<FMode>& Field, const FVector& LocationM)
{
	FVector Gust = FVector::ZeroVector;
	for (const FMode& Mode : Field)
	{
		Gust += Mode.Amplitude * FMath::Cos(FVector::DotProduct(Mode.WaveVector, LocationM) + Mode.Phase);
	}
	return Gust;
}

#include "DrydenTurbulence.h"

namespace
{
	constexpr int32  NumModes  = 300;
	constexpr double MinLK     = 0.02;   // межі смуги, безрозмірна частота L·k
	constexpr double MaxLK     = 500.0;
	constexpr double KnotToMps = 0.514444;
}

bool FDrydenTurbulence::SigmaForLevel(const FString& Level, double& OutSigmaMps)
{
	if (Level == TEXT("none"))          OutSigmaMps = 0.0;
	else if (Level == TEXT("light"))    OutSigmaMps = 0.1 * 15.0 * KnotToMps;
	else if (Level == TEXT("moderate")) OutSigmaMps = 0.1 * 30.0 * KnotToMps;
	else return false;
	return true;
}

void FDrydenTurbulence::Rebuild()
{
	Modes.Reset();
	if (SigmaMps <= 0.0 || LengthScaleM <= 0.0) return;

	FRandomStream Rng(static_cast<int32>(HashCombine(GetTypeHash(Seed), GetTypeHash(0x44525944))));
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
		const double Dk = (FMath::Exp(LogMin + (i + 1) * LogStep) - FMath::Exp(LogMin + i * LogStep)) / LengthScaleM;
		const double E  = 8.0 * SigmaMps * SigmaMps * LengthScaleM / UE_DOUBLE_PI * FMath::Pow(X, 4.0) / FMath::Pow(1.0 + X * X, 3.0);

		const double Z     = 1.0 - 2.0 * (Strata[i] + Uniform()) / NumModes;
		const double Theta = 2.0 * UE_DOUBLE_PI * Uniform();
		const double R     = FMath::Sqrt(FMath::Max(0.0, 1.0 - Z * Z));
		const FVector Direction(R * FMath::Cos(Theta), R * FMath::Sin(Theta), Z);

		// Амплітуда перпендикулярна до напрямку хвилі: дивергенція поля дорівнює нулю.
		FVector Axis1, Axis2;
		Direction.FindBestAxisVectors(Axis1, Axis2);
		const double Psi = 2.0 * UE_DOUBLE_PI * Uniform();

		FMode Mode;
		Mode.WaveVector = Direction * (X / LengthScaleM);
		Mode.Amplitude  = (Axis1 * FMath::Cos(Psi) + Axis2 * FMath::Sin(Psi)) * (2.0 * FMath::Sqrt(E * Dk));
		Mode.Phase      = 2.0 * UE_DOUBLE_PI * Uniform();
		Energy += Mode.Amplitude.SizeSquared() * 0.5;
		Modes.Add(Mode);
	}

	// Повна дисперсія трьох складових точно дорівнює 3σ² попри скінченну кількість мод.
	const double Scale = SigmaMps * FMath::Sqrt(3.0 / Energy);
	for (FMode& Mode : Modes) Mode.Amplitude *= Scale;
}

FVector FDrydenTurbulence::Sample(const FVector& WorldLocationCm) const
{
	const FVector LocationM = WorldLocationCm / 100.0;
	FVector Gust = FVector::ZeroVector;
	for (const FMode& Mode : Modes)
	{
		Gust += Mode.Amplitude * FMath::Cos(FVector::DotProduct(Mode.WaveVector, LocationM) + Mode.Phase);
	}
	return Gust * 100.0;
}

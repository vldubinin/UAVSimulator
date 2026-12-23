#pragma once

#include "CoreMinimal.h"

/**
 * Параметри похибок бортових сенсорів. Усі нулі (за замовчуванням) — сенсори ідеальні.
 *   Noise — СКВ білого шуму на кожному відліку;
 *   Bias  — СКВ сталого зсуву: сам зсув обирається один раз на політ за зерном.
 */
struct FSensorErrorSettings
{
	int32 Seed = 1;

	// GPS: корельована похибка положення (процес Гаусса — Маркова) по кожній осі.
	double GpsHorizontalM  = 0.0;
	double GpsVerticalM    = 0.0;
	double GpsCorrelationS = 60.0;
	/** Зсув координат у центрі зони РЕБ, м; спадає пропорційно до інтенсивності. Напрямок — за зерном. */
	double GpsEwShiftM     = 0.0;
	/** Інтенсивність РЕБ [0,1], від якої GPS не видає даних. 0 — втрати сигналу немає. */
	double GpsEwLossIntensity = 0.0;

	double AltimeterNoiseM = 0.0,  AltimeterBiasM = 0.0;
	double AttitudeNoiseDeg = 0.0, AttitudeBiasDeg = 0.0;
	double GyroNoiseDps = 0.0,     GyroBiasDps = 0.0;
	double AccelNoiseMps2 = 0.0,   AccelBiasMps2 = 0.0;
};

/** Генератор похибок одного сенсора: власна послідовність, що залежить лише від зерна й назви. */
class UAVSIMULATOR_API FSensorErrorSource
{
public:
	/** Готує генератор, якщо зерно змінилось або він ще не ініціалізований. */
	void Prepare(int32 Seed, const TCHAR* Channel);

	/** Білий шум + сталий зсув для трьох осей. */
	FVector NoiseAndBias(double NoiseStd, double BiasStd);

	/** Корельована похибка з СКВ Std (по осях) і часом кореляції TauS. */
	FVector Correlated(const FVector& Std, double TauS, double DeltaTime);

	/** Одиничний горизонтальний напрямок, сталий на політ. */
	const FVector& GetFixedHorizontalDirection() const { return FixedDirection; }

private:
	FVector Gaussian3();

	TOptional<int32> PreparedSeed;
	FRandomStream    Rng;
	FVector UnitBias       = FVector::ZeroVector;
	FVector UnitState      = FVector::ZeroVector;
	FVector FixedDirection = FVector::ForwardVector;
};

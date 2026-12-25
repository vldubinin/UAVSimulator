#pragma once

#include "CoreMinimal.h"

/**
 * Неперервна атмосферна турбулентність за моделлю Драйдена (MIL-F-8785C).
 *
 * Поле швидкості «заморожене» в просторі (гіпотеза Тейлора): порив залежить лише від точки та
 * зерна, а часові зміни виникають через рух літака крізь поле. Тому два прогони з одним зерном
 * мають однакові пориви за будь-якого кроку часу, а різні частини крила — різні пориви, отже
 * моменти крену, тангажа й рискання від неоднорідності потоку виникають самі.
 *
 * Поле — сума NumModes поперечних хвиль (нестислива течія) з ізотропним спектром енергії
 *   E(k) = 8σ²L/π · (Lk)⁴ / (1 + (Lk)²)³,
 * якому відповідають одновимірні спектри Драйдена (частота Ω, рад/м):
 *   Φu = 2σ²L/π · 1/(1 + (LΩ)²),   Φv = Φw = σ²L/π · (1 + 3(LΩ)²)/(1 + (LΩ)²)².
 *
 * Без HeightAglM поле ізотропне (Lu = Lv = Lw, σu = σv = σw): модель від висоти 1000 ft (≈ 305 м) над місцевістю.
 *
 * HeightAglM > 0 — модель малих висот MIL-F-8785C (10–1000 ft), h у футах:
 *   Lw = h,  Lu = Lv = h / (0.177 + 0.000823h)^1.2,  σw = 0.1·W20,  σu = σv = σw / (0.177 + 0.000823h)^0.4.
 * Горизонтальні складові беруться з ізотропного поля (σu, Lu), вертикальна — з незалежного поля (σw, Lw), тож
 * одновимірні спектри вздовж горизонтального польоту збігаються зі стандартом. Висота стала для всього польоту.
 */
struct UAVSIMULATOR_API FDrydenTurbulence
{
	/** СКВ кожної складової, м/с. 0 — турбулентності немає. */
	double SigmaMps = 0.0;
	/** Масштаб турбулентності L, м (1000 ft на висоті 1000 ft). З HeightAglM не використовується. */
	double LengthScaleM = 304.8;
	/** Висота польоту над місцевістю для моделі малих висот, м; 0 — ізотропна модель. SigmaMps тоді — це σw. */
	double HeightAglM = 0.0;
	int32  Seed = 1;

	/** Будує поле за поточними параметрами. */
	void Rebuild();

	/** Швидкість пориву у світовій точці: вхід — см, вихід — см/с. */
	FVector Sample(const FVector& WorldLocationCm) const;

	/** Рівні стандарту: "none", "light" (W20 = 15 вузлів), "moderate" (30 вузлів); σ = 0.1·W20. */
	static bool SigmaForLevel(const FString& Level, double& OutSigmaMps);

	/** Горизонтальні σu = σv, м/с, та Lu = Lv, м, моделі малих висот. */
	static void LowAltitudeHorizontal(double HeightAglM, double SigmaW, double& OutSigma, double& OutLengthM);

private:
	struct FMode
	{
		FVector WaveVector; // рад/м
		FVector Amplitude;  // м/с
		double  Phase = 0.0;
	};
	TArray<FMode> Modes;         // усі складові або, з HeightAglM, лише горизонтальні
	TArray<FMode> VerticalModes; // лише з HeightAglM

	static TArray<FMode> BuildField(double Sigma, double Length, int32 FieldSeed);
	static FVector SampleField(const TArray<FMode>& Field, const FVector& LocationM);
};

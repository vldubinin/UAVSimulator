#pragma once

#include "CoreMinimal.h"
#include "Templates/SubclassOf.h"

class AAirplane;

/** Літак, доступний для вибору: коротке ім'я ("Cessna_172") і шлях класу. */
struct FAircraftCatalogEntry
{
	FString Name;
	FString ClassPath;
};

/**
 * Перелік усіх Blueprint-класів, похідних від AAirplane, у папці Content/Airplanes. Джерело — реєстр
 * асетів, тож новий літак з'являється у списках меню і в протоколі стенда без правок коду.
 */
namespace AircraftCatalog
{
	/** Усі доступні літаки, за абеткою. Самі класи не завантажуються. */
	UAVSIMULATOR_API TArray<FAircraftCatalogEntry> GetAll();

	/** Знаходить і завантажує клас за коротким ім'ям або повним шляхом; nullptr, якщо такого нема. */
	UAVSIMULATOR_API TSubclassOf<AAirplane> Resolve(const FString& NameOrPath);

	/** Коротке ім'я класу (без суфікса _C); порожній рядок для nullptr. */
	UAVSIMULATOR_API FString GetName(const UClass* AirplaneClass);
}

#include "AircraftCatalog.h"
#include "UAVSimulator/Actor/Airplane.h"
#include "AssetRegistry/AssetRegistryModule.h"

namespace
{
	FString StripClassSuffix(FString Name)
	{
		Name.RemoveFromEnd(TEXT("_C"));
		return Name;
	}
}

TArray<FAircraftCatalogEntry> AircraftCatalog::GetAll()
{
	const IAssetRegistry& Registry =
		FModuleManager::LoadModuleChecked<FAssetRegistryModule>(TEXT("AssetRegistry")).Get();

	TSet<FTopLevelAssetPath> Derived;
	Registry.GetDerivedClassNames({ AAirplane::StaticClass()->GetClassPathName() }, {}, Derived);

	TArray<FAircraftCatalogEntry> Out;
	for (const FTopLevelAssetPath& Path : Derived)
	{
		const FString ClassName = Path.GetAssetName().ToString();
		// Лише Blueprint-асети; SKEL_/REINST_ — службові класи редактора.
		if (!Path.GetPackageName().ToString().StartsWith(TEXT("/Game/Airplanes/")) ||
			ClassName.StartsWith(TEXT("SKEL_")) || ClassName.StartsWith(TEXT("REINST_")))
		{
			continue;
		}
		Out.Add({ StripClassSuffix(ClassName), Path.ToString() });
	}
	Out.Sort([](const FAircraftCatalogEntry& A, const FAircraftCatalogEntry& B) { return A.Name < B.Name; });
	return Out;
}

TSubclassOf<AAirplane> AircraftCatalog::Resolve(const FString& NameOrPath)
{
	if (NameOrPath.IsEmpty())
	{
		return nullptr;
	}
	if (NameOrPath.StartsWith(TEXT("/")))
	{
		return LoadClass<AAirplane>(nullptr, *NameOrPath, nullptr, LOAD_NoWarn);
	}
	for (const FAircraftCatalogEntry& Entry : GetAll())
	{
		if (Entry.Name.Equals(NameOrPath, ESearchCase::IgnoreCase))
		{
			return LoadClass<AAirplane>(nullptr, *Entry.ClassPath);
		}
	}
	return nullptr;
}

FString AircraftCatalog::GetName(const UClass* AirplaneClass)
{
	return AirplaneClass ? StripClassSuffix(AirplaneClass->GetName()) : FString();
}

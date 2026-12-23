// Copyright Epic Games, Inc. All Rights Reserved.

using UnrealBuildTool;

public class UAVSimulator : ModuleRules
{
	public UAVSimulator(ReadOnlyTargetRules Target) : base(Target)
	{
		PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;

        OptimizeCode = CodeOptimization.Never;

        PublicDependencyModuleNames.AddRange(new string[] {
			"Core", "CoreUObject", "Engine", "InputCore", "AirfoilImporter",
            "RenderCore", "RHI", "OpenCVHelper", "OpenCV", "Niagara", "UMG", "ZeroMQ", "ImageWrapper", "Json", "JsonUtilities", "AssetRegistry"
        });

		PrivateDependencyModuleNames.AddRange(new string[] { "AssetTools", "UnrealEd", "PythonScriptPlugin", "CesiumRuntime" });

		PrivateDependencyModuleNames.AddRange(new string[] { "Slate", "SlateCore" });
		
		// Uncomment if you are using online features
		// PrivateDependencyModuleNames.Add("OnlineSubsystem");

		// To include OnlineSubsystemSteam, add it to the plugins section in your uproject file with the Enabled attribute set to true
	}
}

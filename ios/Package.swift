// swift-tools-version: 6.0
import PackageDescription

// Run the production wire, persistence and presentation-model tests on macOS
// without an iOS simulator. Xcode remains the app's build entry point.
let package = Package(
    name: "LifeLogCore",
    platforms: [.macOS(.v14)],
    products: [.library(name: "LifeLogCore", targets: ["LifeLogCore"])],
    targets: [
        .target(name: "LifeLogCore", path: "LifeLog", exclude: [
            "AdditionalCollectors.swift", "AppIntents.swift", "AppModel.swift", "AudioRecorder.swift",
            "BackgroundUploadManager.swift", "Collectors.swift", "LifeLogApp.swift", "SyncEngine.swift",
            "Views.swift", "ExperienceViews.swift", "AssistantExperience.swift", "CaptureExperience.swift",
            "SettingsExperience.swift", "MemoryDetailView.swift", "SpokenAsk.swift",
            "Info.plist", "LifeLog.entitlements"
        ], sources: ["Models.swift", "ExperienceModels.swift", "APIClient.swift", "ExperienceStore.swift",
                    "LocalVault.swift", "KeychainStore.swift", "PrivacyEngine.swift", "FrontDoor.swift",
                    "PendingNotificationActions.swift"]),
        .testTarget(name: "LifeLogCoreTests", dependencies: ["LifeLogCore"], path: "CoreTests")
    ], swiftLanguageModes: [.v5]
)

import SwiftUI

@main
struct LifeLogApp: App {
    @UIApplicationDelegateAdaptor(LifeLogAppDelegate.self) private var appDelegate
    @StateObject private var model: AppModel
    /// MainActor-isolated (Swift 6): every reader is already on MainActor.
    @MainActor static weak var sharedModel: AppModel?
    @Environment(\.scenePhase) private var scenePhase

    init() {
        let value = AppModel()
        _model = StateObject(wrappedValue: value)
        // App init runs on the main thread; say so for Swift 6 checking.
        MainActor.assumeIsolated { Self.sharedModel = value }
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(model)
                .environmentObject(model.configurationStore)
                .environmentObject(model.experience)
                .task { model.start() }
                .onChange(of: scenePhase) { _, phase in model.handleScenePhase(phase) }
        }
    }
}

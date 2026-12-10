import SwiftUI

struct SettingsView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var life: LifeLogExperience
    @EnvironmentObject private var store: ConfigurationStore
    @Environment(\.dismiss) private var dismiss
    @State private var connection = false
    @State private var privacy = false
    @State private var queue = false
    @State private var school = false
    @State private var signingOut = false
    var body: some View {
        NavigationStack {
            Form {
                Section("Your LifeLog") {
                    if life.signedIn {
                        Label(store.configuration.accountName.isEmpty ? "Connected account" : store.configuration.accountName, systemImage: "person.crop.circle")
                        Text(store.configuration.serverURL).font(.caption).foregroundStyle(.secondary)
                        Button("Reconnect account") { connection = true }
                    } else {
                        Text("Your captures are safe locally. Connect to bring in shared memories and processing.").font(.subheadline).foregroundStyle(.secondary)
                        Button("Connect LifeLog") { connection = true }
                    }
                }
                Section("Your experience") {
                    NavigationLink { LifeAreasView() } label: { Label("Life Areas", systemImage: "square.grid.2x2") }
                    NavigationLink { SourcesView() } label: { Label("Sources & automatic collection", systemImage: "antenna.radiowaves.left.and.right") }
                    Button { privacy = true } label: { Label("Privacy & exclusions", systemImage: "hand.raised") }
                    Button { queue = true } label: { Label("Uploads & local storage", systemImage: "externaldrive") }
                    Toggle("Upload using mobile data", isOn: $store.configuration.uploadOnCellular)
                }
                if let day = life.day {
                    Section("Processing today") {
                        LabeledContent(day.usage.costComplete ? "Recorded AI cost" : "Known cost subtotal", value: String(format: "C$%.4f", day.usage.knownOrEstimatedCAD))
                        Text("Costs use processing time; coverage below refers to when evidence occurred. CAD uses the server's configured conversion rate.")
                            .font(.caption).foregroundStyle(.secondary)
                        if !day.usage.costComplete { Text("Some request costs are unavailable. This is an incomplete subtotal.").font(.caption).foregroundStyle(.orange) }
                        ForEach(day.coverage.keys.sorted(), id: \.self) { key in
                            LabeledContent(key.replacingOccurrences(of: "_", with: " ").capitalized, value: String(day.coverage[key] ?? 0))
                        }
                        Text("Successful processing doesn't establish complete understanding.").font(.caption).foregroundStyle(.secondary)
                    }
                }
                Section("Optional workflows") {
                    Button { school = true } label: { Label("School", systemImage: "graduationcap") }
                    Text("School is one optional Life Area. Its capture, memory and commitments are shared with LifeLog.")
                        .font(.caption).foregroundStyle(.secondary)
                }
                Section {
                    NavigationLink("Advanced connection settings") { AdvancedConnectionView() }
                    if life.signedIn { Button("Sign out", role: .destructive) { signingOut = true } }
                }
            }.lifeLogPage("Settings")
                .toolbar { Button("Done") { dismiss() } }
                .sheet(isPresented: $connection) { ConnectLifeLogView() }
                .sheet(isPresented: $privacy) { PrivacyView() }
                .sheet(isPresented: $queue) { QueueView() }
                .sheet(isPresented: $school) { SchoolMobileView().preferredColorScheme(.dark).presentationDragIndicator(.visible) }
                .confirmationDialog("Sign out of LifeLog?", isPresented: $signingOut, titleVisibility: .visible) {
                    Button("Sign out", role: .destructive) { Task { await model.pauseAutomaticCollection(); life.signOut(); await model.refreshSnapshot() } }
                } message: { Text("Local originals remain encrypted. Sign back into the same account to resume uploads. Automatic collection will pause.") }
        }
    }
}

struct ConnectLifeLogView: View {
    @EnvironmentObject private var life: LifeLogExperience
    @Environment(\.dismiss) private var dismiss
    @State private var server = ""
    @State private var username = ""
    @State private var password = ""
    @State private var connecting = false
    @State private var error: String?
    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Text("Make yourself at home.").font(.title.bold())
                    Text("Connect to your self-hosted LifeLog. Your password is used for sign-in and isn't stored on this iPhone.")
                        .font(.subheadline).foregroundStyle(.secondary)
                }
                Section("Your server") {
                    TextField("https://lifelog.example.com", text: $server)
                        #if os(iOS)
                        .textInputAutocapitalization(.never).keyboardType(.URL).autocorrectionDisabled()
                        #endif
                    if server.lowercased().hasPrefix("http://") {
                        Text("This address uses an unencrypted connection. Use HTTPS for a remote server; local HTTP must be allowed by this app's network settings.")
                            .font(.caption).foregroundStyle(.orange)
                    }
                }
                Section("Your account") {
                    TextField("Username", text: $username)
                        #if os(iOS)
                        .textInputAutocapitalization(.never).autocorrectionDisabled().textContentType(.username)
                        #endif
                    SecureField("Password", text: $password)
                        #if os(iOS)
                        .textContentType(.password)
                        #endif
                }
                if let error { Section { Text(error).foregroundStyle(.orange) } }
                Section {
                    Button { Task { await connect() } } label: {
                        HStack { Text(connecting ? "Connecting…" : "Connect LifeLog"); Spacer(); if connecting { ProgressView() } }
                    }.disabled(connecting || username.isEmpty || password.isEmpty || server.isEmpty)
                }
            }.lifeLogPage("Connect LifeLog")
                .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } } }
                .task { server = life.store.configuration.serverURL; username = life.store.configuration.accountName }
                .interactiveDismissDisabled(connecting)
        }
    }
    private func connect() async {
        connecting = true; error = nil
        defer { connecting = false; password = "" }
        do {
            try await life.signIn(server: server, username: username, password: password)
            await life.refresh(); dismiss()
        } catch { self.error = error.localizedDescription }
    }
}

struct SourcesView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var store: ConfigurationStore
    @State private var changing: String?
    var body: some View {
        Form {
            Section {
                Text("Choose what LifeLog can collect. Each source has its own permission; recording and photos are always started by you.")
                    .font(.subheadline).foregroundStyle(.secondary)
                if store.configuration.deviceAPIKey.isEmpty {
                    Text("Automatic device signals need a paired device key. Manual captures work with account sign-in.")
                        .font(.subheadline).foregroundStyle(.secondary)
                    NavigationLink("Pair this iPhone") { AdvancedConnectionView() }
                }
            }
            Section("Automatic collection") {
                Toggle("Allow automatic collection", isOn: Binding(
                    get: { store.configuration.automaticCollectionEnabled },
                    set: { value in Task { if value { await model.enableAutomaticCollection() } else { await model.pauseAutomaticCollection() } } }))
                    .disabled(store.configuration.deviceAPIKey.isEmpty)
                ForEach(model.capabilities.filter { model.canToggleCapability($0.id) }) { item in
                    HStack(alignment: .top, spacing: 12) {
                        Image(systemName: item.symbol).foregroundStyle(.teal).frame(width: 24).padding(.top, 4)
                        VStack(alignment: .leading, spacing: 5) {
                            Text(item.name).font(.headline)
                            Text(item.detail).font(.caption).foregroundStyle(.secondary)
                            Text(status(item)).font(.caption.weight(.medium)).foregroundStyle(item.state == .collecting ? Color.teal : .secondary)
                        }
                        Spacer()
                        Toggle(item.name, isOn: Binding(get: { model.isCapabilityEnabled(item.id) }, set: { _ in
                            changing = item.id
                            Task { await model.toggleCapability(item.id); changing = nil }
                        })).labelsHidden().disabled(changing != nil || store.configuration.deviceAPIKey.isEmpty || !store.configuration.automaticCollectionEnabled)
                    }.padding(.vertical, 5)
                }
            }
            Section("Location detail") {
                Toggle("Precise background trails", isOn: $store.configuration.preciseLocationMode)
                Text("Visits and significant changes use less power. Precise trails use more battery and remain subject to iOS background limits.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section {
                Text("iOS decides when background updates can run. Enabling a source doesn't guarantee continuous coverage. LifeLog does not scan or sync your photo library.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }.lifeLogPage("Sources")
            .onChange(of: store.configuration.preciseLocationMode) { _, precise in
                if store.configuration.automaticCollectionEnabled && model.isCapabilityEnabled("location") { model.location.start(precise: precise) }
            }
    }
    private func status(_ item: CapabilityStatus) -> String {
        guard store.configuration.automaticCollectionEnabled, model.isCapabilityEnabled(item.id) else { return "Off" }
        if item.state == .available { return "Enabled · waiting for updates" }
        return item.state.rawValue
    }
}

struct AdvancedConnectionView: View {
    @EnvironmentObject private var life: LifeLogExperience
    @EnvironmentObject private var store: ConfigurationStore
    @State private var key = ""
    @State private var validating = false
    @State private var error: String?
    var body: some View {
        Form {
            Section("Device pairing") {
                Text("Automatic sensors use a device key issued by your server administrator. Use a key belonging to the same account you signed into.")
                    .font(.subheadline).foregroundStyle(.secondary)
                SecureField("Device API key", text: $key)
                Button(validating ? "Checking device…" : "Pair this iPhone") { Task {
                    validating = true; defer { validating = false }
                    do {
                        var candidate = store.configuration
                        candidate.deviceAPIKey = key.trimmingCharacters(in: .whitespacesAndNewlines)
                        try await LifeLogAPI(configuration: candidate).validateDeviceKey()
                        store.configuration = candidate; error = nil; await life.refresh()
                    } catch { self.error = error.localizedDescription }
                } }.disabled(validating || key.isEmpty || !life.signedIn)
                if let error { Text(error).font(.caption).foregroundStyle(.orange) }
                Text("This enables device transport. Each sensor still needs to be enabled separately.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("Connection") {
                Text(store.configuration.serverURL).textSelection(.enabled)
                Text("Sign in through Settings to change server or account. Tokens are stored in the iPhone Keychain.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }.lifeLogPage("Device pairing").task { key = store.configuration.deviceAPIKey }
    }
}

struct LifeAreasView: View {
    @EnvironmentObject private var life: LifeLogExperience
    @State private var name = ""
    @State private var creating = false
    @State private var error: String?
    var body: some View {
        List {
            Section {
                Text("Lenses over one shared memory. A memory can belong to more than one area; access rules still apply.")
                    .font(.subheadline).foregroundStyle(.secondary)
            }
            ForEach(life.areas) { area in NavigationLink { LifeAreaMemoryView(area: area) } label: { Text(area.name) } }
            if let error { Text(error).foregroundStyle(.orange) }
            if life.signedIn {
                Section("Add an area") {
                    TextField("Work, projects, relationships…", text: $name)
                    Button("Add Life Area") { Task { await create() } }.disabled(creating || name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            } else { Text("Sign in to manage Life Areas.").foregroundStyle(.secondary) }
        }.lifeLogPage("Life Areas").refreshable { await life.refresh() }
    }
    private func create() async {
        creating = true; defer { creating = false }
        do { try await life.api.createLifeArea(name.trimmingCharacters(in: .whitespacesAndNewlines)); name = ""; error = nil; await life.refresh() }
        catch { self.error = error.localizedDescription }
    }
}

struct LifeAreaMemoryView: View {
    let area: LifeAreaLens
    @State private var day = Date.now
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                if let description = area.description { Text(description).foregroundStyle(.secondary) }
                DatePicker("Day", selection: $day, displayedComponents: .date)
                DayTimelineView(day: day, area: area.id)
            }.padding(20)
        }.lifeLogPage(area.name)
    }
}

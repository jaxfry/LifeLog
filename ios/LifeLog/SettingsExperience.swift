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
    @State private var exportingAccount = false
    @State private var exportedAccount: ExportedCapture?
    @State private var exportError: String?
    @State private var preset: DeadlinePreset?
    @State private var savingPreset = false
    @State private var presetError: String?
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
                    NavigationLink { AboutMeView() } label: { Label("About Me", systemImage: "heart") }
                    NavigationLink { LifeAreasView() } label: { Label("Life Areas", systemImage: "square.grid.2x2") }
                    NavigationLink { SourcesView() } label: { Label("Automatic collection", systemImage: "antenna.radiowaves.left.and.right") }
                    Button { privacy = true } label: { Label("Privacy", systemImage: "hand.raised") }
                    Button { queue = true } label: { Label("Uploads & local storage", systemImage: "externaldrive") }
                    if life.signedIn {
                        Button {
                            Task { await exportAllData() }
                        } label: {
                            Label(exportingAccount ? "Preparing backup…" : "Download everything (.zip)", systemImage: "arrow.down.doc")
                        }.disabled(exportingAccount)
                        if let exportError { Text(exportError).font(.caption).foregroundStyle(.orange) }
                    }
                    Toggle("Upload using mobile data", isOn: $store.configuration.uploadOnCellular)
                }
                if life.signedIn {
                    Section {
                        Menu {
                            ForEach(DeadlinePreset.allCases) { option in
                                Button(option.label) {
                                    Task {
                                        savingPreset = true
                                        defer { savingPreset = false }
                                        do {
                                            try await life.api.saveReminderSettings(option)
                                            preset = option
                                            presetError = nil
                                        } catch { presetError = error.localizedDescription }
                                    }
                                }
                            }
                        } label: {
                            HStack {
                                Label("New deadlines", systemImage: "bell")
                                Spacer()
                                Text(preset?.label ?? "Choose").font(.subheadline)
                            }
                        }.disabled(savingPreset)
                        if preset == .instructions {
                            Text("In About Me, add an instruction like “Whenever I borrow something, remind me the day before.” LifeLog looks for matches in dated notes. Check the task to see if it matched.")
                                .font(.footnote).foregroundStyle(.secondary)
                        }
                        if let message = presetError ?? model.reminderWarning {
                            Text(message).font(.footnote).foregroundStyle(.orange)
                        }
                    } footer: {
                        Text("Choose when to remind you about new deadlines from notes and confirmed photos. Normal timing keeps automatically tracked notes quiet. Existing items keep their settings.")
                    }.task(id: life.connectionID) {
                        do { preset = try await life.api.reminderSettings().preset }
                        catch { presetError = error.localizedDescription }
                    }
                }
                if let day = life.day {
                    Section {
                        DisclosureGroup("Activity & AI usage today") {
                            LabeledContent(day.usage.costComplete ? "Recorded AI cost" : "Known cost subtotal", value: String(format: "C$%.4f", day.usage.knownOrEstimatedCAD))
                            Text("Costs reflect processing time. Conversion uses your server's configured rate.")
                                .font(.caption).foregroundStyle(.secondary)
                            if !day.usage.costComplete { Text("Some request costs are unavailable; this subtotal is incomplete.").font(.caption).foregroundStyle(.orange) }
                            ForEach(day.coverage.keys.sorted(), id: \.self) { key in
                                LabeledContent(key.replacingOccurrences(of: "_", with: " ").capitalized, value: String(day.coverage[key] ?? 0))
                            }
                        }
                    }
                }
                if model.schoolIsPartOfLife || model.schoolActivation?.isProposed == true {
                    Section {
                        Button { school = true } label: { Label("School", systemImage: "graduationcap") }
                    }
                }
                Section {
                    NavigationLink("Advanced connection settings") { AdvancedConnectionView() }
                    if life.signedIn { Button("Sign out", role: .destructive) { signingOut = true } }
                }
            }.lifeLogPage("Settings")
                .task { if life.signedIn { await model.refreshSchool() } }
                .toolbar { Button("Done") { dismiss() } }
                .sheet(isPresented: $connection) { ConnectLifeLogView() }
                .sheet(isPresented: $privacy) { PrivacyView() }
                .sheet(isPresented: $queue) { QueueView() }
                .sheet(isPresented: $school) { SchoolMobileView().presentationDragIndicator(.visible) }
                .sheet(item: $exportedAccount) { CaptureExportSheet(item: $0) }
                .confirmationDialog("Sign out of LifeLog?", isPresented: $signingOut, titleVisibility: .visible) {
                    Button("Sign out", role: .destructive) { Task { await model.pauseAutomaticCollection(); life.signOut(); await model.refreshSnapshot() } }
                } message: { Text("Local originals remain encrypted. Sign back into the same account to resume uploads. Automatic collection will pause.") }
        }
    }

    private func exportAllData() async {
        exportingAccount = true; exportError = nil
        defer { exportingAccount = false }
        do {
            let url = try await life.api.exportAccount()
            exportedAccount = ExportedCapture(
                url: url,
                title: "Your LifeLog backup",
                subtitle: "A portable copy of your About Me notes, originals, conversations, and tasks."
            )
        } catch { exportError = error.localizedDescription }
    }
}

struct ConnectLifeLogView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var life: LifeLogExperience
    @Environment(\.dismiss) private var dismiss
    @State private var server = ""
    @State private var username = ""
    @State private var password = ""
    @State private var connecting = false
    @State private var error: String?
    @State private var pastedCode = ""
    @State private var scanning = false
    @State private var pairingMessage: String?
    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Text("Pair this iPhone").font(.title.bold())
                        .fixedSize(horizontal: false, vertical: true)
                    Text("On a device where you're already signed in, make a pairing code, then scan it here. No server address, no password, nothing to type.")
                        .font(.body).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    #if os(iOS)
                    Button {
                        scanning = true
                    } label: {
                        Label("Scan pairing code", systemImage: "qrcode.viewfinder")
                            .font(.headline).frame(maxWidth: .infinity).padding(.vertical, 8)
                    }
                    .buttonStyle(.borderedProminent).controlSize(.large)
                    #endif
                    HStack {
                        TextField("Or paste the pairing link", text: $pastedCode)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                        Button("Use it") { usePastedCode() }
                            .disabled(pastedCode.trimmingCharacters(in: .whitespaces).isEmpty)
                    }
                    if let pairingMessage {
                        Text(pairingMessage).font(.body).foregroundStyle(.orange)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                Section {
                    Text("Or sign in").font(.title3.bold())
                    Text("Your password is used for sign-in and isn't stored on this iPhone.")
                        .font(.body).foregroundStyle(.secondary)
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
                #if os(iOS)
                .sheet(isPresented: $scanning) {
                    PairingScannerSheet { payload in
                        pastedCode = payload
                        usePastedCode()
                    }
                }
                #endif
        }
    }
    private func usePastedCode() {
        let text = pastedCode.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = URL(string: text) else {
            pairingMessage = PairingInvite.InviteError.notAPairingCode.localizedDescription
            return
        }
        do {
            model.pendingPairing = try PairingInvite.parse(url)
            pairingMessage = nil
            dismiss()
        } catch {
            pairingMessage = error.localizedDescription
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
    @State private var connecting = false

    private var paired: Bool { !store.configuration.deviceAPIKey.isEmpty }
    private var collecting: Bool {
        paired && store.configuration.automaticCollectionEnabled
    }

    var body: some View {
        Form {
            Section {
                if !paired {
                    Label("Pair this iPhone first", systemImage: "iphone.and.arrow.forward")
                        .font(.headline)
                    Text("Automatic collection needs this phone paired to your LifeLog. Photographs, notes and recordings you start yourself work either way.")
                        .font(.body).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Button("Pair this iPhone") { connecting = true }
                        .font(.body.bold())
                } else {
                    Toggle("Let this iPhone help LifeLog remember", isOn: Binding(
                        get: { store.configuration.automaticCollectionEnabled },
                        set: { value in
                            Task {
                                if value { await model.enableAutomaticCollection() }
                                else { await model.pauseAutomaticCollection() }
                            }
                        }))
                        .font(.body.bold())
                    Text(collecting
                         ? "On. LifeLog quietly notes your calendar, reminders, movement and phone state, so you don't have to. iPhone will ask permission for each kind the first time — saying no to any of them is fine."
                         : "Off. Nothing is collected in the background. Turning this on covers calendar, reminders, movement and phone state; location, health and contacts stay off unless you choose them below.")
                        .font(.body).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Text("Recording and photos are always started by you. LifeLog never scans your photo library.")
                        .font(.body).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            if paired {
                Section {
                    DisclosureGroup("Choose each kind yourself") {
                        VStack(alignment: .leading, spacing: 4) {
                            ForEach(model.capabilities.filter { model.canToggleCapability($0.id) }) { item in
                                HStack(alignment: .top, spacing: 12) {
                                    Image(systemName: item.symbol).foregroundStyle(.teal)
                                        .frame(width: 24).padding(.top, 4)
                                    VStack(alignment: .leading, spacing: 5) {
                                        Text(plainName(item)).font(.headline)
                                        Text(item.detail).font(.subheadline).foregroundStyle(.secondary)
                                            .fixedSize(horizontal: false, vertical: true)
                                        Text(status(item)).font(.subheadline.weight(.medium))
                                            .foregroundStyle(item.state == .collecting ? Color.teal : .secondary)
                                    }
                                    Spacer()
                                    Toggle(plainName(item), isOn: Binding(
                                        get: { model.isCapabilityEnabled(item.id) },
                                        set: { _ in
                                            changing = item.id
                                            Task { await model.toggleCapability(item.id); changing = nil }
                                        }))
                                        .labelsHidden()
                                        .disabled(changing != nil)
                                }.padding(.vertical, 5)
                            }
                            Divider()
                            Toggle("Precise location trails", isOn: $store.configuration.preciseLocationMode)
                            Text("Off by default. Visits and big moves use far less battery; precise trails follow your route and use more.")
                                .font(.subheadline).foregroundStyle(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .padding(.top, 8)
                    }
                } footer: {
                    Text("iOS decides when background updates can run, so coverage can have gaps. LifeLog says so rather than pretending otherwise.")
                }
            }
        }.lifeLogPage("Automatic collection")
            .sheet(isPresented: $connecting) { ConnectLifeLogView() }
            .onChange(of: store.configuration.preciseLocationMode) { _, precise in
                if collecting && model.isCapabilityEnabled("location") {
                    model.location.start(precise: precise)
                }
            }
    }

    private func plainName(_ item: CapabilityStatus) -> String {
        switch item.id {
        case "location": return "Where you go"
        case "motion": return "Movement and steps"
        case "health": return "Health"
        case "calendar": return "Calendar"
        case "reminders": return "Reminders"
        case "contacts": return "People you know"
        case "device": return "Phone state"
        default: return item.name
        }
    }

    private func status(_ item: CapabilityStatus) -> String {
        guard collecting, model.isCapabilityEnabled(item.id) else { return "Off" }
        if item.state == .available { return "On · waiting for updates" }
        return item.state.rawValue
    }
}

struct AdvancedConnectionView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var life: LifeLogExperience
    @EnvironmentObject private var store: ConfigurationStore
    @State private var key = ""
    @State private var validating = false
    @State private var error: String?
    @State private var connecting = false
    var body: some View {
        Form {
            Section("This iPhone") {
                if store.configuration.deviceAPIKey.isEmpty {
                    Text("This phone isn't paired yet, so automatic collection is off. Manual captures still work.")
                        .font(.body).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Button("Pair this iPhone") { connecting = true }
                        .font(.body.bold())
                } else {
                    Label("Paired — this phone can upload", systemImage: "checkmark.circle.fill")
                        .font(.body).foregroundStyle(.teal)
                    Text("Automatic collection is controlled in Sources. You can turn it off there any time.")
                        .font(.body).foregroundStyle(.secondary)
                }
            }
            Section {
                DisclosureGroup("Enter a device key by hand") {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("Only needed if pairing isn't available. Use a key for the same account you signed into.")
                            .font(.body).foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                        SecureField("Device key", text: $key)
                        Button(validating ? "Checking…" : "Use this key") { Task {
                            validating = true; defer { validating = false }
                            do {
                                var candidate = store.configuration
                                candidate.deviceAPIKey = key.trimmingCharacters(in: .whitespacesAndNewlines)
                                try await LifeLogAPI(configuration: candidate).validateDeviceKey()
                                store.configuration = candidate; error = nil; await life.refresh()
                            } catch { self.error = error.localizedDescription }
                        } }.disabled(validating || key.isEmpty || !life.signedIn)
                        if let error { Text(error).font(.body).foregroundStyle(.orange) }
                    }
                    .padding(.top, 8)
                }
            }
            Section("Connection") {
                Text(store.configuration.serverURL.isEmpty
                     ? "Not connected yet" : store.configuration.serverURL)
                    .textSelection(.enabled)
                Text("Sign in through Settings to change server or account. Tokens are stored in the iPhone Keychain.")
                    .font(.subheadline).foregroundStyle(.secondary)
            }
        }.lifeLogPage("Pairing").task { key = store.configuration.deviceAPIKey }
            .sheet(isPresented: $connecting) { ConnectLifeLogView() }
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

struct AboutMeView: View {
    @EnvironmentObject private var life: LifeLogExperience
    @State private var entries: [PersonalContextEntry] = []
    @State private var kind = "background"
    @State private var topic = ""
    @State private var details = ""
    @State private var isPrivate = false
    @State private var loading = false
    @State private var saving = false
    @State private var error: String?

    private let kinds: [(id: String, label: String)] = [
        ("background", "My life right now"),
        ("goal", "Goals"),
        ("instruction", "How LifeLog should help"),
        ("preference", "Preferences"),
        ("decision", "Decisions"),
    ]

    var body: some View {
        Form {
            Section {
                Text("Tell LifeLog what matters right now—your routine, goals, and how you like to be helped. Everything here is written by you.")
                    .font(.subheadline).foregroundStyle(.secondary)
            }
            if let error { Section { Text(error).foregroundStyle(.orange) } }
            if life.signedIn {
                Section("Add something about you") {
                    Picker("Section", selection: $kind) {
                        ForEach(kinds, id: \.id) { item in Text(item.label).tag(item.id) }
                    }
                    TextField("Topic (e.g. My classes, Reminders)", text: $topic)
                    TextField("Details", text: $details, axis: .vertical).lineLimit(2...5)
                    Toggle("Keep private from connected apps", isOn: $isPrivate)
                    Button(saving ? "Saving…" : "Save") { Task { await save() } }
                        .disabled(saving || details.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
                Section("What LifeLog knows") {
                    if loading && entries.isEmpty { ProgressView("Loading…") }
                    else if entries.isEmpty {
                        Text("Nothing added yet.").foregroundStyle(.secondary)
                    } else {
                        ForEach(entries) { entry in
                            VStack(alignment: .leading, spacing: 4) {
                                HStack {
                                    Text(entry.displayTitle).font(.headline)
                                    Spacer()
                                    if entry.visibility == "private" {
                                        Text("Private").font(.caption).foregroundStyle(.orange)
                                    }
                                }
                                Text(entry.content).font(.subheadline).foregroundStyle(.secondary)
                            }
                            .swipeActions(edge: .trailing) {
                                Button("Remove", role: .destructive) { Task { await remove(entry) } }
                            }
                        }
                    }
                }
            } else {
                Section { Text("Sign in to manage About Me.").foregroundStyle(.secondary) }
            }
        }
        .lifeLogPage("About Me")
        .task { await load() }
        .refreshable { await load() }
    }

    private func load() async {
        guard life.signedIn else { return }
        loading = true; defer { loading = false }
        do { entries = try await life.api.personalContext(); error = nil }
        catch { self.error = error.localizedDescription }
    }

    private func save() async {
        let cleanDetails = details.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanDetails.isEmpty else { return }
        let label = topic.trimmingCharacters(in: .whitespacesAndNewlines)
        let key: String
        if label.isEmpty {
            key = "\(kind)_\(UUID().uuidString.prefix(8).lowercased())"
        } else {
            let rawKey = label
                .lowercased()
                .replacingOccurrences(of: " ", with: "_")
                .filter { $0.isLetter || $0.isNumber || $0 == "_" }
            key = rawKey.isEmpty ? "\(kind)_\(UUID().uuidString.prefix(8).lowercased())" : String(rawKey.prefix(80))
        }
        saving = true; defer { saving = false }
        do {
            _ = try await life.api.savePersonalContext(
                kind: kind,
                key: key,
                content: cleanDetails,
                areaID: nil,
                visibility: isPrivate ? "private" : "global"
            )
            topic = ""; details = ""; error = nil
            await load()
        } catch { self.error = error.localizedDescription }
    }

    private func remove(_ entry: PersonalContextEntry) async {
        do { try await life.api.removePersonalContext(entry.id); await load() }
        catch { self.error = error.localizedDescription }
    }
}

/// Pairing consumption: claim the invite, show the matching digits in
/// large type for the signed-in surface to confirm, then redeem once.
/// The digits comparison is the consent step and is never skipped.
struct PairingView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    let invite: PairingInvite
    @State private var claim: PairingClaim?
    @State private var working = false
    @State private var error: String?
    @State private var done = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    if done {
                        Label("This iPhone is paired", systemImage: "checkmark.circle.fill")
                            .font(.title2.bold()).foregroundStyle(.teal)
                        Text("Captures from this phone will upload to your LifeLog. To see your shared memories here too, sign in once in Settings — pairing alone doesn't sign you in.")
                            .font(.body).foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                        Button("Done") { dismiss() }
                            .buttonStyle(.borderedProminent).controlSize(.large)
                            .frame(maxWidth: .infinity)
                    } else if let claim {
                        Text("Check these digits match")
                            .font(.title2.bold())
                            .fixedSize(horizontal: false, vertical: true)
                        Text(claim.sas)
                            .font(.system(.largeTitle, design: .rounded).bold())
                            .monospacedDigit()
                            .accessibilityLabel("Pairing digits \(claim.sas.map(String.init).joined(separator: " "))")
                        Text("On the device where you made this code, approve pairing only if it shows the same digits. If they don't match, stop — nothing is paired.")
                            .font(.body).foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                        if let scope = claim.scopeCopy {
                            Text(scope).font(.body)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        HStack(spacing: 10) {
                            ProgressView()
                            Text("Waiting for approval…").font(.body).foregroundStyle(.secondary)
                        }
                        if let error {
                            Text(error).font(.body).foregroundStyle(.orange)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        Button("Cancel pairing", role: .destructive) { dismiss() }
                            .controlSize(.large)
                    } else {
                        Text("Pair this iPhone")
                            .font(.title2.bold())
                        Text("This connects this phone to the LifeLog at \(invite.origin). Only continue if you just made this pairing code yourself on another device.")
                            .font(.body).foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                        if let error {
                            Text(error).font(.body).foregroundStyle(.orange)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        Button {
                            Task { await claimInvite() }
                        } label: {
                            Label(working ? "Pairing…" : "Continue",
                                  systemImage: "iphone.and.arrow.forward")
                                .font(.headline).frame(maxWidth: .infinity)
                                .padding(.vertical, 10)
                        }
                        .buttonStyle(.borderedProminent).controlSize(.large)
                        .disabled(working)
                        Button("Not now") { dismiss() }
                            .frame(maxWidth: .infinity)
                            .controlSize(.large)
                    }
                }
                .padding(20)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .lifeLogPage("Pair this iPhone")
            .interactiveDismissDisabled(working)
            .task(id: claim?.claimToken) {
                guard let claim else { return }
                await pollRedeem(claim)
            }
        }
    }

    private func claimInvite() async {
        working = true
        defer { working = false }
        do {
            claim = try await LifeLogAPI(
                configuration: model.configurationStore.configuration
            ).claimPairing(invite, deviceName: "iPhone")
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func pollRedeem(_ claim: PairingClaim) async {
        // Redeem answers "not approved yet" until the other surface
        // confirms the digits. Poll gently: the endpoint rate-limits.
        let deadline = invite.expiresAt ?? Date.now.addingTimeInterval(300)
        var rateLimitDelay: Double = 7
        while !Task.isCancelled, Date.now < deadline {
            do {
                let redeemed = try await LifeLogAPI(
                    configuration: model.configurationStore.configuration
                ).redeemPairing(invite, claimToken: claim.claimToken)
                if model.applyPairing(redeemed) {
                    done = true
                    error = nil
                } else {
                    error = model.pairingError
                    model.pairingError = nil
                }
                return
            } catch APIError.httpStatus(409, let detail)
                        where detail.localizedCaseInsensitiveContains("approved") {
                try? await Task.sleep(for: .seconds(7))
            } catch APIError.httpStatus(429, _) {
                // Rate-limited polling must not strand an approved
                // pairing: back off (capped) within the expiry deadline.
                try? await Task.sleep(for: .seconds(rateLimitDelay))
                rateLimitDelay = min(rateLimitDelay * 2, 60)
            } catch {
                if !Task.isCancelled { self.error = error.localizedDescription }
                return
            }
        }
        if !Task.isCancelled, !done {
            error = "This pairing code expired before it was approved. Make a fresh one and try again."
        }
    }
}

#if os(iOS)
import AVFoundation
import VisionKit

/// Scanner sheet with honest fallbacks: unsupported device or denied
/// camera gets plain words and the paste path, never a black sheet.
struct PairingScannerSheet: View {
    let found: (String) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var cameraAllowed: Bool?

    var body: some View {
        Group {
            if !DataScannerViewController.isSupported
                || !DataScannerViewController.isAvailable {
                fallback("This iPhone can't scan codes here. Paste the pairing link instead — it's on the screen behind this one.")
            } else if cameraAllowed == false {
                fallback("Camera access is off for LifeLog, so scanning can't start. Paste the pairing link instead, or allow the camera in iPhone Settings.")
            } else if cameraAllowed == true {
                PairingCodeScanner(found: found).ignoresSafeArea()
            } else {
                ProgressView("Checking camera…")
            }
        }
        .task {
            switch AVCaptureDevice.authorizationStatus(for: .video) {
            case .authorized:
                cameraAllowed = true
            case .notDetermined:
                cameraAllowed = await AVCaptureDevice.requestAccess(for: .video)
            default:
                cameraAllowed = false
            }
        }
    }

    private func fallback(_ message: String) -> some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("Scanning isn't available").font(.title2.bold())
            Text(message).font(.body).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            Button("Paste the link instead") { dismiss() }
                .buttonStyle(.borderedProminent).controlSize(.large)
                .frame(maxWidth: .infinity)
        }
        .padding(20)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// Camera QR scanner for the pairing code shown on the other device.
struct PairingCodeScanner: UIViewControllerRepresentable {
    let found: (String) -> Void
    @Environment(\.dismiss) private var dismiss

    func makeCoordinator() -> Coordinator { Coordinator(parent: self) }

    func makeUIViewController(context: Context) -> DataScannerViewController {
        let controller = DataScannerViewController(
            recognizedDataTypes: [.barcode(symbologies: [.qr])],
            qualityLevel: .balanced,
            recognizesMultipleItems: false,
            isHighFrameRateTrackingEnabled: false,
            isPinchToZoomEnabled: true,
            isGuidanceEnabled: true,
            isHighlightingEnabled: true
        )
        controller.delegate = context.coordinator
        return controller
    }

    func updateUIViewController(_ controller: DataScannerViewController, context: Context) {
        // Start once: SwiftUI updates must not restart scanning (and a
        // start failure is surfaced by the sheet's fallback checks,
        // not swallowed on every update).
        guard !context.coordinator.started else { return }
        context.coordinator.started = true
        try? controller.startScanning()
    }

    static func dismantleUIViewController(
        _ controller: DataScannerViewController, coordinator: Coordinator
    ) {
        controller.stopScanning()
    }

    @MainActor final class Coordinator: NSObject, @preconcurrency DataScannerViewControllerDelegate {
        let parent: PairingCodeScanner
        var started = false
        private var delivered = false
        init(parent: PairingCodeScanner) { self.parent = parent }

        func dataScanner(
            _ dataScanner: DataScannerViewController,
            didTapOn item: RecognizedItem
        ) {
            deliver(item)
        }

        func dataScanner(
            _ dataScanner: DataScannerViewController,
            didAdd addedItems: [RecognizedItem],
            allItems: [RecognizedItem]
        ) {
            if let item = addedItems.first { deliver(item) }
        }

        private func deliver(_ item: RecognizedItem) {
            guard !delivered, case .barcode(let barcode) = item,
                  let payload = barcode.payloadStringValue else { return }
            delivered = true
            parent.found(payload)
            parent.dismiss()
        }
    }
}
#endif

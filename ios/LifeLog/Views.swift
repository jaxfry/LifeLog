import PhotosUI
import AVKit
import SwiftUI
import UniformTypeIdentifiers
@preconcurrency import VisionKit

private let lifeLogPurple = Color(red: 0.52, green: 0.38, blue: 1.0)
private let lifeLogPink = Color(red: 0.95, green: 0.35, blue: 0.55)
private let lifeLogGreen = Color(red: 0.35, green: 0.87, blue: 0.56)

struct RootView: View {
    @EnvironmentObject private var model: AppModel

    var body: some View {
        TabView(selection: $model.selectedTab) {
            TodayView().tag(AppTab.today).tabItem { Label("Today", systemImage: "circle.grid.cross") }
            SchoolMobileView().tag(AppTab.school).tabItem { Label("School", systemImage: "graduationcap.fill") }
            CaptureView().tag(AppTab.capture).tabItem { Label("Capture", systemImage: "plus.circle.fill") }
            AssistantView().tag(AppTab.assistant).tabItem { Label("Ask", systemImage: "sparkles") }
            SourcesView().tag(AppTab.sources).tabItem { Label("Signals", systemImage: "wave.3.right") }
            SettingsView().tag(AppTab.settings).tabItem { Label("You", systemImage: "person.crop.circle") }
        }
        .tint(lifeLogPurple)
        .onOpenURL { model.openDeepLink($0) }
        .onReceive(NotificationCenter.default.publisher(for: .lifeLogDeepLink)) { notification in
            guard let url = notification.object as? URL else { return }
            model.openDeepLink(url)
        }
        .sheet(isPresented: $model.showingQueue) { QueueView() }
        .sheet(isPresented: $model.showingPrivacy) { PrivacyView() }
        .sheet(item: $model.exportedCapture) { exported in
            NavigationStack {
                VStack(spacing: 22) {
                    Image(systemName: "archivebox.fill").font(.system(size: 48)).foregroundStyle(lifeLogPurple)
                    Text("Capture export ready").font(.title2.bold())
                    Text("This ZIP contains the original files and a manifest of processing and evidence metadata.")
                        .multilineTextAlignment(.center).foregroundStyle(.secondary)
                    ShareLink(item: exported.url) { Label("Share export", systemImage: "square.and.arrow.up") }
                        .buttonStyle(.borderedProminent).tint(lifeLogPurple)
                }.padding(28)
                .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { model.exportedCapture = nil } } }
            }
        }
        .alert(
            "LifeLog needs attention",
            isPresented: Binding(
                get: { model.lastCaptureError != nil },
                set: { if !$0 { model.lastCaptureError = nil } }
            )
        ) {
            Button("OK") { model.lastCaptureError = nil }
        } message: {
            Text(model.lastCaptureError ?? "The capture remains available to try again.")
        }
    }
}

struct SchoolWorkDetailView: View {
    @EnvironmentObject private var model: AppModel
    let workID: UUID
    @State private var detail: SchoolWorkDetail?
    @State private var loading = true
    @State private var error: String?
    @State private var nextStep = ""

    var body: some View {
        ScrollView {
            if loading {
                ProgressView().padding(40)
            } else if let detail {
                VStack(alignment: .leading, spacing: 18) {
                    Text(detail.course.displayName.uppercased()).font(.caption.bold()).foregroundStyle(lifeLogPurple)
                    Text(detail.commitment.title).font(.largeTitle.bold())
                    HStack {
                        Label(detail.commitment.dueAt?.formatted(date: .abbreviated, time: .shortened) ?? "Needs a date", systemImage: "calendar")
                        Spacer()
                        Text(detail.commitment.status.replacingOccurrences(of: "_", with: " ").capitalized)
                    }.font(.subheadline).foregroundStyle(.secondary)
                    if let description = detail.commitment.description { Text(description) }
                    HStack {
                        Menu("Start focus") {
                            ForEach([5, 15, 25], id: \.self) { minutes in
                                Button("\(minutes) minutes") {
                                    let item = SchoolWorkItem(
                                        academicWork: detail.academicWork,
                                        commitment: detail.commitment,
                                        course: detail.course,
                                        isOverdue: false
                                    )
                                    Task { await model.startFocus(item, minutes: minutes) }
                                }
                            }
                        }.buttonStyle(.borderedProminent).tint(lifeLogPurple)
                        if detail.commitment.status != "completed" {
                            Button("Mark finished") { Task { await model.completeSchoolWork(detail.commitment.id); await load() } }
                                .buttonStyle(.bordered)
                        }
                    }
                    GroupBox("Why LifeLog believes this") {
                        if let evidence = detail.evidenceSpan {
                            VStack(alignment: .leading, spacing: 8) {
                                Text(evidence.text).font(.body)
                                Text(locator(evidence)).font(.caption).foregroundStyle(.secondary)
                            }.frame(maxWidth: .infinity, alignment: .leading)
                        } else {
                            Text("Entered manually, or exact source evidence is not available.")
                                .foregroundStyle(.secondary)
                        }
                    }
                    GroupBox("Small steps") {
                        VStack(alignment: .leading, spacing: 10) {
                            ForEach(detail.breakdown) { item in
                                HStack { Text(item.title); Spacer(); Text("\(item.estimatedMinutes) min").foregroundStyle(.secondary) }
                            }
                            HStack {
                                TextField("One concrete next step", text: $nextStep)
                                Button("Add") { Task { await addStep() } }.disabled(nextStep.trimmingCharacters(in: .whitespaces).isEmpty)
                            }.textFieldStyle(.roundedBorder)
                        }
                    }
                    GroupBox("Progress and plan") {
                        VStack(alignment: .leading, spacing: 10) {
                            ForEach(detail.progress) { progress in
                                HStack { Text(progress.note ?? progress.origin ?? "Progress"); Spacer(); Text("\(progress.amount, specifier: "%.0f") \(progress.unit)") }
                            }
                            ForEach(detail.planBlocks) { block in
                                VStack(alignment: .leading) {
                                    Text(block.startAt.formatted(date: .abbreviated, time: .shortened)).font(.headline)
                                    Text(block.rationale ?? block.status.capitalized).font(.caption).foregroundStyle(.secondary)
                                }
                            }
                            if detail.progress.isEmpty && detail.planBlocks.isEmpty {
                                Text("No confirmed progress or planned blocks yet.").foregroundStyle(.secondary)
                            }
                        }.frame(maxWidth: .infinity, alignment: .leading)
                    }
                    GroupBox("Submission history") {
                        if detail.submissionHistory.isEmpty {
                            Text("No submission receipt observed.").foregroundStyle(.secondary)
                        } else {
                            ForEach(detail.submissionHistory) { state in
                                HStack { Text(state.state.capitalized); Spacer(); Text(state.observedAt.formatted(date: .abbreviated, time: .shortened)).foregroundStyle(.secondary) }
                            }
                        }
                    }
                }.padding(20)
            } else {
                ContentUnavailableView("Schoolwork unavailable", systemImage: "exclamationmark.triangle", description: Text(error ?? "Try again."))
            }
        }
        .navigationTitle("Schoolwork").navigationBarTitleDisplayMode(.inline)
        .task { await load() }.refreshable { await load() }
    }

    private func locator(_ evidence: SchoolEvidenceSpan) -> String {
        if let page = evidence.pageNumber { return "Page \(page)" }
        if let seconds = evidence.startSeconds { return "Recording at \(Int(seconds) / 60):\(String(format: "%02d", Int(seconds) % 60))" }
        return "Exact captured evidence"
    }

    private func load() async {
        loading = detail == nil
        do {
            detail = try await LifeLogAPI(configuration: model.configurationStore.configuration).schoolWorkDetail(workID)
            error = nil
        } catch { self.error = error.localizedDescription }
        loading = false
    }

    private func addStep() async {
        guard let detail else { return }
        let title = nextStep.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !title.isEmpty else { return }
        do {
            try await LifeLogAPI(configuration: model.configurationStore.configuration)
                .addSchoolBreakdownItem(commitmentID: detail.commitment.id, title: title)
            nextStep = ""
            await load()
        } catch { self.error = error.localizedDescription }
    }
}

struct SchoolClassDetailView: View {
    @EnvironmentObject private var model: AppModel
    let meetingID: UUID
    @State private var detail: SchoolClassDetail?
    @State private var error: String?
    @State private var player: AVPlayer?
    @State private var playingArtifactID: UUID?
    @State private var mediaLoading = false

    var body: some View {
        ScrollView {
            if let detail {
                VStack(alignment: .leading, spacing: 18) {
                    Text(detail.course?.displayName.uppercased() ?? "CLASS").font(.caption.bold()).foregroundStyle(lifeLogPurple)
                    Text(detail.meeting.scheduledStartAt.formatted(date: .long, time: .shortened)).font(.title.bold())
                    Label("Class \(detail.meeting.status) · capture \(detail.capture?.status ?? "not started")", systemImage: "waveform")
                        .font(.subheadline).foregroundStyle(.secondary)
                    GroupBox("Grounded recap") {
                        Text(detail.summary?.summaryText ?? "A recap appears after searchable evidence is ready. Unsupported points are omitted.")
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .foregroundStyle(detail.summary == nil ? .secondary : .primary)
                    }
                    if !detail.learningObjectives.isEmpty {
                        GroupBox("Learning objectives") {
                            VStack(alignment: .leading, spacing: 8) {
                                ForEach(detail.learningObjectives) { objective in Label(objective.description, systemImage: "target") }
                            }.frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                    Text("Class evidence").font(.title2.bold())
                    ForEach(detail.artifacts) { artifact in
                        GroupBox {
                            VStack(alignment: .leading, spacing: 12) {
                                HStack { Image(systemName: "doc.text"); Text(artifact.attachment.filename).font(.headline); Spacer(); Text(artifact.attachment.processingStatus.capitalized).font(.caption) }
                                if artifact.attachment.mimeType.hasPrefix("audio/") || artifact.attachment.mimeType.hasPrefix("video/") {
                                    Button(mediaLoading ? "Loading recording…" : "Play recording") {
                                        Task { await play(artifact, at: 0) }
                                    }.disabled(mediaLoading)
                                    if playingArtifactID == artifact.id, let player {
                                        VideoPlayer(player: player).frame(height: 72)
                                    }
                                }
                                if let processingError = artifact.attachment.processingError { Text(processingError).font(.caption).foregroundStyle(lifeLogPink) }
                                ForEach(artifact.chunks) { entry in
                                    VStack(alignment: .leading, spacing: 5) {
                                        Text(entry.chunk.content)
                                        if let seconds = entry.evidenceSpan?.startSeconds,
                                           artifact.attachment.mimeType.hasPrefix("audio/") || artifact.attachment.mimeType.hasPrefix("video/") {
                                            Button("\(locator(entry.evidenceSpan, fallback: entry.chunk.contentType)) · play") {
                                                Task { await play(artifact, at: seconds) }
                                            }.font(.caption.bold())
                                        } else {
                                            Text(locator(entry.evidenceSpan, fallback: entry.chunk.contentType)).font(.caption).foregroundStyle(.secondary)
                                        }
                                    }.padding(12).background(.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 12))
                                }
                            }
                        }
                    }
                }.padding(20)
            } else if let error {
                ContentUnavailableView("Class unavailable", systemImage: "exclamationmark.triangle", description: Text(error))
            } else {
                ProgressView().padding(40)
            }
        }
        .navigationTitle("Class").navigationBarTitleDisplayMode(.inline)
        .task { await load() }.refreshable { await load() }
    }

    private func locator(_ evidence: SchoolEvidenceSpan?, fallback: String) -> String {
        guard let evidence else { return fallback }
        if let page = evidence.pageNumber { return "Page \(page)" }
        if let seconds = evidence.startSeconds {
            let speaker = evidence.speakerLabel.map { " · \($0)" } ?? ""
            return "\(Int(seconds) / 60):\(String(format: "%02d", Int(seconds) % 60))\(speaker)"
        }
        return fallback
    }

    private func load() async {
        do {
            detail = try await LifeLogAPI(configuration: model.configurationStore.configuration).schoolClassDetail(meetingID)
            error = nil
        } catch { self.error = error.localizedDescription }
    }

    private func play(_ artifact: SchoolClassArtifact, at seconds: Double) async {
        do {
            let activePlayer: AVPlayer
            if playingArtifactID == artifact.id, let player {
                activePlayer = player
            } else {
                mediaLoading = true
                defer { mediaLoading = false }
                let url = try await LifeLogAPI(configuration: model.configurationStore.configuration)
                    .downloadFile(artifact.attachment.id, filename: artifact.attachment.filename)
                activePlayer = AVPlayer(url: url)
                player = activePlayer
                playingArtifactID = artifact.id
            }
            await activePlayer.seek(to: CMTime(seconds: seconds, preferredTimescale: 600))
            activePlayer.play()
        } catch {
            self.error = "The cited recording could not be loaded: \(error.localizedDescription)"
        }
    }
}

struct SchoolCourseDetailView: View {
    @EnvironmentObject private var model: AppModel
    let course: SchoolCourse

    var body: some View {
        List {
            Section("Course") {
                LabeledContent("Name", value: course.displayName)
                if let code = course.code { LabeledContent("Code", value: code) }
                if let room = course.room { LabeledContent("Room", value: room) }
            }
            Section("Open work") {
                ForEach(model.schoolToday?.openWork.filter { $0.course.id == course.id } ?? []) { item in
                    NavigationLink(value: item) {
                        VStack(alignment: .leading) { Text(item.commitment.title); Text(item.commitment.dueAt?.formatted(date: .abbreviated, time: .shortened) ?? "Needs a date").font(.caption).foregroundStyle(.secondary) }
                    }
                }
            }
            Section("Upcoming classes") {
                ForEach(model.schoolToday?.upcomingMeetings.filter { $0.courseSectionID == course.id } ?? []) { meeting in
                    NavigationLink(value: meeting) { Text(meeting.scheduledStartAt.formatted(date: .abbreviated, time: .shortened)) }
                }
            }
        }.navigationTitle(course.displayName)
    }
}

struct SchoolMobileView: View {
    @EnvironmentObject private var model: AppModel
    @State private var composer: SchoolComposer?

    var body: some View {
        NavigationStack {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 18) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("SCHOOL").font(.caption.bold()).tracking(1.3).foregroundStyle(lifeLogPurple)
                        Text("What matters next.").font(.system(size: 36, weight: .bold, design: .rounded))
                        Text("Classes, due work, and one-tap capture without holding it all in your head.")
                            .font(.subheadline).foregroundStyle(.secondary)
                        HStack {
                            if model.schoolTerms.isEmpty {
                                Button("Set up School") { composer = .setup }
                                    .buttonStyle(.borderedProminent).tint(lifeLogPurple)
                            } else {
                                Button("Add course") { composer = .course }.buttonStyle(.bordered)
                                if !model.schoolCourses.isEmpty {
                                    Button("Class time") { composer = .timetable }.buttonStyle(.bordered)
                                    Button("Add work") { composer = .work }
                                        .buttonStyle(.borderedProminent).tint(lifeLogPurple)
                                }
                            }
                        }.padding(.top, 8)
                    }
                    if model.schoolTerms.isEmpty {
                        Label(
                            "Add your school year first. Then courses, assignments, and class capture all work here on your phone.",
                            systemImage: "graduationcap.circle"
                        )
                        .font(.subheadline).foregroundStyle(.secondary)
                        .padding(18).background(.white.opacity(0.055), in: RoundedRectangle(cornerRadius: 22))
                    } else if model.schoolCourses.isEmpty {
                        Label(
                            "Add your first course so captures and schoolwork have the right context.",
                            systemImage: "books.vertical"
                        )
                        .font(.subheadline).foregroundStyle(.secondary)
                        .padding(18).background(.white.opacity(0.055), in: RoundedRectangle(cornerRadius: 22))
                    } else {
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 10) {
                                ForEach(model.schoolCourses) { course in
                                    NavigationLink(value: course) {
                                        VStack(alignment: .leading, spacing: 4) {
                                            Text(course.displayName).font(.headline)
                                            Text([course.code, course.room].compactMap { $0 }.joined(separator: " · "))
                                                .font(.caption).foregroundStyle(.secondary)
                                        }
                                        .frame(width: 170, alignment: .leading).padding(14)
                                        .background(.white.opacity(0.055), in: RoundedRectangle(cornerRadius: 18))
                                    }.buttonStyle(.plain)
                                }
                            }
                        }
                    }
                    if let readiness = model.schoolReadiness {
                        VStack(alignment: .leading, spacing: 10) {
                            HStack {
                                Text("READINESS").font(.caption.bold()).tracking(1.2).foregroundStyle(lifeLogPurple)
                                Spacer()
                                Text(readiness.status == "ready" ? "Core ready" : "Needs setup")
                                    .font(.caption.bold())
                                    .foregroundStyle(readiness.status == "ready" ? lifeLogGreen : lifeLogPink)
                            }
                            ForEach(readiness.capabilities) { capability in
                                HStack(alignment: .top, spacing: 10) {
                                    Image(systemName: capability.status == "ready" ? "checkmark.circle.fill" : "exclamationmark.circle.fill")
                                        .foregroundStyle(capability.status == "ready" ? lifeLogGreen : .orange)
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(capability.label).font(.subheadline.bold())
                                        Text(capability.detail).font(.caption).foregroundStyle(.secondary)
                                    }
                                }
                            }
                        }
                        .padding(16).background(.white.opacity(0.055), in: RoundedRectangle(cornerRadius: 22))
                    }
                    if let active = model.activeClassCapture {
                        activeClass(active)
                    } else if let next = model.schoolToday?.nextMeeting,
                              let course = model.schoolCourses.first(where: { $0.id == next.courseSectionID }) {
                        nextClass(next, course: course)
                    } else {
                        emptyClass
                    }
                    if let focus = model.activeFocus, let item = model.activeFocusItem {
                        focusPanel(focus, item: item)
                    }
                    if !model.schoolReviews.isEmpty {
                        VStack(alignment: .leading, spacing: 10) {
                            Text("REVIEW").font(.caption.bold()).tracking(1.2).foregroundStyle(lifeLogPink)
                            Text("A few things need your call").font(.title3.bold())
                            ForEach(model.schoolReviews.prefix(5)) { item in reviewRow(item) }
                        }
                    }
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("Needs attention").font(.title2.bold())
                            if let today = model.schoolToday {
                                Text("\(today.openWork.count) open · \(today.overdueCount) overdue")
                                    .font(.caption).foregroundStyle(.secondary)
                            }
                        }
                        Spacer()
                        if model.schoolLoading { ProgressView() }
                    }
                    if let work = model.schoolToday?.openWork, !work.isEmpty {
                        ForEach(work.prefix(12)) { item in workRow(item) }
                    } else {
                        ContentUnavailableView(
                            "Nothing urgent",
                            systemImage: "checkmark.circle.fill",
                            description: Text("When assignments or tests arrive, they will be ordered here.")
                        ).frame(minHeight: 180)
                    }
                }
                .padding(20)
            }
            .background(Color.black)
            .toolbar(.hidden, for: .navigationBar)
            .navigationDestination(for: SchoolWorkItem.self) { item in
                SchoolWorkDetailView(workID: item.id)
            }
            .navigationDestination(for: SchoolClassMeeting.self) { meeting in
                SchoolClassDetailView(meetingID: meeting.id)
            }
            .navigationDestination(for: SchoolCourse.self) { course in
                SchoolCourseDetailView(course: course)
            }
            .refreshable { await model.refreshSchool() }
            .task { await model.refreshSchool() }
            .sheet(item: $composer) { value in
                switch value {
                case .setup: SchoolSetupForm()
                case .course: SchoolCourseForm()
                case .timetable: SchoolTimetableForm()
                case .work: SchoolWorkForm()
                }
            }
        }
    }

    private func nextClass(_ meeting: SchoolClassMeeting, course: SchoolCourse) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                VStack(alignment: .leading, spacing: 3) {
                    Text("NEXT CLASS").font(.caption.bold()).foregroundStyle(.white.opacity(0.75))
                    Text(course.displayName).font(.title2.bold())
                    Text(meeting.scheduledStartAt.formatted(date: .abbreviated, time: .shortened))
                        .font(.subheadline).foregroundStyle(.white.opacity(0.8))
                }
                Spacer()
                Image(systemName: "book.closed.fill").font(.largeTitle).foregroundStyle(.white.opacity(0.8))
            }
            Button {
                Task {
                    await model.startClassCapture(course: course, meeting: meeting)
                    if model.audio.isRecording { model.selectedTab = .capture }
                }
            } label: {
                Label("Start class capture", systemImage: "waveform.circle.fill")
                    .font(.headline).frame(maxWidth: .infinity).padding(.vertical, 12)
                    .background(.white, in: RoundedRectangle(cornerRadius: 14))
                    .foregroundStyle(lifeLogPurple)
            }
            NavigationLink(value: meeting) {
                Label("Open class details", systemImage: "doc.text.magnifyingglass")
                    .font(.subheadline.bold()).frame(maxWidth: .infinity)
            }
        }
        .padding(20)
        .background(
            LinearGradient(colors: [lifeLogPurple, lifeLogPink.opacity(0.9)], startPoint: .topLeading, endPoint: .bottomTrailing),
            in: RoundedRectangle(cornerRadius: 26)
        )
    }

    private func activeClass(_ active: ActiveClassCapture) -> some View {
        Button { model.selectedTab = .capture } label: {
            HStack(spacing: 14) {
                Image(systemName: "waveform.circle.fill").font(.largeTitle).foregroundStyle(lifeLogPink)
                VStack(alignment: .leading, spacing: 3) {
                    Text(active.courseName).font(.headline)
                    Text("Recording · tap to add board photos or notes")
                        .font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                Image(systemName: "chevron.right")
            }
            .padding(17).background(.thinMaterial, in: RoundedRectangle(cornerRadius: 22))
        }.buttonStyle(.plain)
    }

    private var emptyClass: some View {
        VStack(alignment: .leading, spacing: 6) {
            Label("No class scheduled next", systemImage: "calendar.badge.clock").font(.headline)
            Text("Your timetable will make the right course and capture button appear here automatically.")
                .font(.subheadline).foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading).padding(18)
        .background(.white.opacity(0.055), in: RoundedRectangle(cornerRadius: 22))
    }

    private func workRow(_ item: SchoolWorkItem) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Button { Task { await model.completeSchoolWork(item.commitment.id) } } label: {
                Image(systemName: "circle").font(.title3).foregroundStyle(item.isOverdue ? lifeLogPink : .secondary)
            }
            VStack(alignment: .leading, spacing: 4) {
                Text(item.course.displayName).font(.caption.bold()).foregroundStyle(lifeLogPurple)
                Text(item.commitment.title).font(.headline)
                Text(item.commitment.dueAt?.formatted(date: .abbreviated, time: .shortened) ?? "No due date")
                    .font(.caption).foregroundStyle(item.isOverdue ? lifeLogPink : .secondary)
            }
            Spacer()
            VStack(alignment: .trailing, spacing: 9) {
                Text(item.academicWork.kind.capitalized).font(.caption2).padding(.horizontal, 8).padding(.vertical, 5)
                    .background(.white.opacity(0.07), in: Capsule())
                Button("Focus") { Task { await model.startFocus(item) } }
                    .font(.caption.bold()).foregroundStyle(lifeLogPurple)
                    .disabled(model.activeFocus != nil)
                NavigationLink(value: item) { Image(systemName: "chevron.right") }
            }
        }
        .padding(16).background(.white.opacity(0.045), in: RoundedRectangle(cornerRadius: 20))
    }

    private func focusPanel(_ focus: SchoolFocusSession, item: SchoolWorkItem) -> some View {
        HStack(spacing: 14) {
            ZStack {
                Circle().stroke(.white.opacity(0.12), lineWidth: 6)
                Image(systemName: "target").foregroundStyle(lifeLogGreen)
            }.frame(width: 52, height: 52)
            VStack(alignment: .leading, spacing: 3) {
                Text("FOCUSING").font(.caption.bold()).foregroundStyle(lifeLogGreen)
                Text(item.commitment.title).font(.headline).lineLimit(1)
                Text("Started \(focus.startedAt.formatted(date: .omitted, time: .shortened))")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            Menu("Check in") {
                Button("Done with this block") { Task { await model.finishFocus() } }
                Button("Finished assignment") { Task { await model.finishFocus(completeCommitment: true) } }
                Button("Blocked") { Task { await model.finishFocus(status: "blocked") } }
                Button("Skip and replan") { Task { await model.finishFocus(status: "abandoned") } }
            }
            .buttonStyle(.borderedProminent).tint(lifeLogGreen).foregroundStyle(.black)
        }
        .padding(16).background(.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 22))
    }

    private func reviewRow(_ item: SchoolReviewItem) -> some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack {
                Image(systemName: item.consequential ? "exclamationmark.triangle.fill" : "questionmark.circle.fill")
                    .foregroundStyle(item.consequential ? lifeLogPink : lifeLogPurple)
                Text(item.title).font(.headline)
            }
            if let summary = item.summary {
                Text(summary).font(.subheadline).foregroundStyle(.secondary)
            }
            HStack {
                if item.choices.isEmpty {
                    Button("Confirm") { Task { await model.decideSchoolReview(item, decision: "accept") } }
                        .buttonStyle(.borderedProminent).tint(lifeLogPurple)
                    Button("Not right") { Task { await model.decideSchoolReview(item, decision: "reject") } }
                        .buttonStyle(.bordered)
                } else {
                    ForEach(item.choices, id: \.id) { choice in
                        Button(choice.label) {
                            Task { await model.decideSchoolReview(item, decision: choice.id) }
                        }
                        .buttonStyle(.borderedProminent).tint(lifeLogPurple)
                    }
                }
            }
        }
        .padding(16).background(.white.opacity(0.055), in: RoundedRectangle(cornerRadius: 20))
    }
}

private enum SchoolComposer: String, Identifiable {
    case setup, course, timetable, work
    var id: String { rawValue }
}

private struct SchoolTimetableForm: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var courseID: UUID?
    @State private var weekday = (Calendar.current.component(.weekday, from: .now) + 5) % 7
    @State private var startsAt = Date.now
    @State private var endsAt = Date.now.addingTimeInterval(80 * 60)
    @State private var saving = false
    @State private var capacityMinutes = 90
    @State private var quietStart = "21:30"
    @State private var quietEnd = "07:00"
    @State private var recordingPermissionAcknowledged = false
    private let weekdayNames = Calendar.current.weekdaySymbols

    var body: some View {
        NavigationStack {
            Form {
                Picker("Course", selection: $courseID) {
                    ForEach(model.schoolCourses) { course in
                        Text(course.displayName).tag(Optional(course.id))
                    }
                }
                Picker("Day", selection: $weekday) {
                    ForEach(0..<7, id: \.self) { calendarWeekday in
                        Text(weekdayNames[calendarWeekday]).tag((calendarWeekday + 6) % 7)
                    }
                }
                DatePicker("Starts", selection: $startsAt, displayedComponents: .hourAndMinute)
                DatePicker("Ends", selection: $endsAt, displayedComponents: .hourAndMinute)
            }
            .navigationTitle("Add class time")
            .onAppear { courseID = courseID ?? model.schoolCourses.first?.id }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button(saving ? "Saving…" : "Add") {
                        guard let courseID else { return }
                        saving = true
                        Task {
                            if await model.addMeetingPattern(
                                courseID: courseID,
                                weekday: weekday,
                                startsAt: schoolTime(startsAt),
                                endsAt: schoolTime(endsAt)
                            ) { dismiss() }
                            saving = false
                        }
                    }.disabled(saving || courseID == nil || endsAt <= startsAt)
                }
            }
        }
    }
}

private struct SchoolSetupForm: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var name = "Grade 12"
    @State private var startsOn = Date.now
    @State private var endsOn = Calendar.current.date(byAdding: .day, value: 300, to: .now) ?? .now
    @State private var saving = false

    var body: some View {
        NavigationStack {
            Form {
                Section("School year") {
                    TextField("Grade 12", text: $name)
                    DatePicker("First day", selection: $startsOn, displayedComponents: .date)
                    DatePicker("Last day", selection: $endsOn, displayedComponents: .date)
                }
                Section("Planning") {
                    Stepper("School-day homework: \(capacityMinutes) min", value: $capacityMinutes, in: 15...480, step: 15)
                    TextField("Quiet hours start (21:30)", text: $quietStart)
                    TextField("Quiet hours end (07:00)", text: $quietEnd)
                }
                Section("Recording privacy") {
                    Toggle("I will only record when permitted by my school and teacher", isOn: $recordingPermissionAcknowledged)
                    Text("Recording always requires an explicit tap. LifeLog never starts the microphone secretly.")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            .navigationTitle("Set up School")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button(saving ? "Saving…" : "Save") {
                        saving = true
                        Task {
                            if await model.setupSchool(
                                name: name,
                                startsOn: schoolDate(startsOn),
                                endsOn: schoolDate(endsOn),
                                capacityMinutes: capacityMinutes,
                                quietStart: quietStart,
                                quietEnd: quietEnd,
                                recordingPermissionAcknowledged: recordingPermissionAcknowledged
                            ) { dismiss() }
                            saving = false
                        }
                    }.disabled(
                        saving
                        || name.trimmingCharacters(in: .whitespaces).isEmpty
                        || !recordingPermissionAcknowledged
                        || !quietStart.contains(":")
                        || !quietEnd.contains(":")
                    )
                }
            }
        }
    }
}

private struct SchoolCourseForm: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    @State private var code = ""
    @State private var room = ""
    @State private var saving = false

    var body: some View {
        NavigationStack {
            Form {
                TextField("Course name", text: $name)
                TextField("Code (optional)", text: $code).textInputAutocapitalization(.characters)
                TextField("Room (optional)", text: $room)
            }
            .navigationTitle("Add course")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button(saving ? "Saving…" : "Add") {
                        saving = true
                        Task {
                            if await model.addSchoolCourse(name: name, code: code, room: room) { dismiss() }
                            saving = false
                        }
                    }.disabled(saving || name.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
        }
    }
}

private struct SchoolWorkForm: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var courseID: UUID?
    @State private var title = ""
    @State private var kind = "assignment"
    @State private var hasDueDate = true
    @State private var dueAt = Date.now.addingTimeInterval(86_400)
    @State private var estimate = "25"
    @State private var saving = false

    var body: some View {
        NavigationStack {
            Form {
                Picker("Course", selection: $courseID) {
                    ForEach(model.schoolCourses) { course in
                        Text(course.displayName).tag(Optional(course.id))
                    }
                }
                TextField("What needs doing?", text: $title)
                Picker("Type", selection: $kind) {
                    ForEach(["assignment", "test", "quiz", "project", "reading", "practice"], id: \.self) {
                        Text($0.capitalized).tag($0)
                    }
                }
                Toggle("Has a due date", isOn: $hasDueDate)
                if hasDueDate { DatePicker("Due", selection: $dueAt) }
                TextField("Estimated minutes", text: $estimate).keyboardType(.numberPad)
            }
            .navigationTitle("Add schoolwork")
            .onAppear { courseID = courseID ?? model.schoolCourses.first?.id }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button(saving ? "Saving…" : "Add") {
                        guard let courseID else { return }
                        saving = true
                        Task {
                            if await model.addSchoolWork(
                                courseID: courseID,
                                title: title,
                                kind: kind,
                                dueAt: hasDueDate ? dueAt : nil,
                                estimateMinutes: Int(estimate)
                            ) { dismiss() }
                            saving = false
                        }
                    }
                    .disabled(saving || courseID == nil || title.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
        }
    }
}

private func schoolDate(_ value: Date) -> String {
    let formatter = DateFormatter()
    formatter.calendar = Calendar(identifier: .gregorian)
    formatter.locale = Locale(identifier: "en_US_POSIX")
    formatter.timeZone = TimeZone.current
    formatter.dateFormat = "yyyy-MM-dd"
    return formatter.string(from: value)
}

private func schoolTime(_ value: Date) -> String {
    let formatter = DateFormatter()
    formatter.locale = Locale(identifier: "en_US_POSIX")
    formatter.timeZone = TimeZone.current
    formatter.dateFormat = "HH:mm:ss"
    return formatter.string(from: value)
}

struct TodayView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var store: ConfigurationStore

    private var recent: [BufferedSignal] { Array(model.snapshot.signals.prefix(25)) }
    private var collectingCount: Int { model.capabilities.filter { $0.state == .collecting }.count }

    var body: some View {
        NavigationStack {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 22) {
                    header
                    ambientStatus
                    if model.audio.isRecording { activeRecording }
                    timeline
                }
                .padding(.horizontal, 20)
                .padding(.bottom, 28)
            }
            .background(Color.black)
            .toolbar(.hidden, for: .navigationBar)
            .refreshable {
                await model.refreshSnapshot()
                await model.syncEngine.syncNow()
            }
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 13) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 3) {
                    Text(Date.now.formatted(.dateTime.weekday(.wide).month(.abbreviated).day()))
                        .font(.caption.weight(.bold)).foregroundStyle(.secondary).textCase(.uppercase)
                    Text("Life, captured\nautomatically.")
                        .font(.system(size: 38, weight: .bold, design: .rounded)).tracking(-1.2)
                }
                Spacer()
                Button { model.showingPrivacy = true } label: {
                    Image(systemName: "hand.raised.fill")
                        .font(.system(size: 16, weight: .semibold))
                        .frame(width: 42, height: 42)
                        .background(.thinMaterial, in: Circle())
                }
                .accessibilityLabel("Privacy controls")
            }
            Button { model.showingQueue = true } label: {
                HStack(spacing: 8) {
                    Circle().fill(syncIndicatorColor).frame(width: 7, height: 7)
                    Text(queueLabel).font(.caption.weight(.semibold))
                    Image(systemName: "chevron.right").font(.caption2.weight(.bold))
                }
                .foregroundStyle(syncIndicatorColor)
                .padding(.horizontal, 12).padding(.vertical, 9)
                .background(syncIndicatorColor.opacity(0.12), in: Capsule())
            }
        }
        .padding(.top, 12)
    }

    private var queueLabel: String {
        if store.configuration.deviceAPIKey.isEmpty { return "Not paired · captures stay on this iPhone" }
        if !model.syncEngine.isOnline { return "Offline · everything safe on iPhone" }
        if model.snapshot.pendingCount > 0 { return "Safe · \(model.snapshot.pendingCount) syncing" }
        return "Everything safe and synced"
    }

    private var syncIndicatorColor: Color {
        store.configuration.deviceAPIKey.isEmpty || !model.syncEngine.isOnline ? .orange : lifeLogGreen
    }

    private var ambientStatus: some View {
        HStack(spacing: 18) {
            ZStack {
                Circle().stroke(.white.opacity(0.08), lineWidth: 8)
                Circle().trim(from: 0, to: min(Double(collectingCount) / Double(max(model.capabilities.count, 1)), 1))
                    .stroke(
                        AngularGradient(colors: [lifeLogPurple, lifeLogPink, lifeLogGreen], center: .center),
                        style: StrokeStyle(lineWidth: 8, lineCap: .round)
                    )
                    .rotationEffect(.degrees(-90))
                Image(systemName: "wave.3.right").font(.title2.weight(.semibold))
            }
            .frame(width: 78, height: 78)
            VStack(alignment: .leading, spacing: 5) {
                Text(store.configuration.automaticCollectionEnabled ? "Ambient collection is on" : "Automatic collection is ready").font(.headline)
                Text(store.configuration.automaticCollectionEnabled ? "\(collectingCount) automatic signals active" : "Enable once, then LifeLog keeps collecting")
                    .font(.subheadline).foregroundStyle(.secondary)
                if store.configuration.automaticCollectionEnabled {
                    Text("Tap Signals to control each source").font(.caption).foregroundStyle(.tertiary)
                } else {
                    Button("Turn on LifeLog") { Task { await model.enableAutomaticCollection() } }
                        .font(.caption.weight(.bold)).foregroundStyle(lifeLogGreen)
                }
            }
            Spacer()
        }
        .padding(17)
        .background(
            LinearGradient(colors: [lifeLogPurple.opacity(0.2), Color.white.opacity(0.04)], startPoint: .topLeading, endPoint: .bottomTrailing),
            in: RoundedRectangle(cornerRadius: 24, style: .continuous)
        )
        .overlay(RoundedRectangle(cornerRadius: 24).stroke(.white.opacity(0.09)))
    }

    private var activeRecording: some View {
        Button { model.selectedTab = .capture } label: {
            HStack(spacing: 13) {
                Image(systemName: "waveform.circle.fill").font(.largeTitle).foregroundStyle(lifeLogPink)
                VStack(alignment: .leading) {
                    Text("Audio recording").font(.headline)
                    Text("\(model.audio.duration.formattedDuration) · continues with screen locked")
                        .font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                Image(systemName: "chevron.right")
            }
            .padding(16).background(.thinMaterial, in: RoundedRectangle(cornerRadius: 20))
        }.buttonStyle(.plain)
    }

    private var timeline: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack { Text("Today").font(.title2.bold()); Spacer(); Text("Observed locally").font(.caption).foregroundStyle(.secondary) }
                .padding(.bottom, 12)
            if recent.isEmpty {
                ContentUnavailableView(
                    "Your timeline is warming up",
                    systemImage: "sparkles",
                    description: Text("Enable signals once. LifeLog will quietly reconstruct the day as observations arrive.")
                ).frame(height: 260).frame(maxWidth: .infinity)
            } else {
                ForEach(recent) { signal in TimelineRow(signal: signal) }
            }
        }
    }
}

private struct TimelineRow: View {
    let signal: BufferedSignal
    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Text(signal.occurredAt.formatted(date: .omitted, time: .shortened))
                .font(.caption.monospacedDigit()).foregroundStyle(.secondary).frame(width: 48, alignment: .leading)
            VStack(spacing: 0) {
                Circle().fill(color).frame(width: 10, height: 10)
                Rectangle().fill(.white.opacity(0.1)).frame(width: 1, height: 54)
            }
            VStack(alignment: .leading, spacing: 4) {
                Text(title).font(.subheadline.weight(.semibold))
                Text(detail).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                Label("Observed · \(signal.kind.rawValue)", systemImage: "circle.fill")
                    .font(.caption2).foregroundStyle(color)
            }
            Spacer()
        }
        .padding(.vertical, 5)
    }

    private var title: String {
        switch signal.kind {
        case .location: "Location changed"
        case .visit: "Visit detected"
        case .motion: (signal.payload["activity"] ?? "Motion").capitalized
        case .steps: "Movement summary"
        case .health: signal.payload["sample_type"]?.components(separatedBy: ".").last ?? "Health update"
        case .calendar: signal.payload["title"] ?? "Calendar event"
        case .reminder: signal.payload["title"] ?? "Reminder"
        case .connectivity: "Connectivity changed"
        case .battery: "Device state"
        case .audio: "Audio recording"
        case .note: "Quick note"
        case .photo: "Photo"
        case .photoLibrary: "New photo-library item"
        case .contact: "Contact updated"
        case .bluetooth: "Accessory nearby"
        case .file: "Imported file"
        case .power: "Power state"
        }
    }

    private var detail: String {
        if signal.kind == .note { return signal.payload["text"] ?? "Saved note" }
        if signal.kind == .calendar { return signal.payload["location"].flatMap { $0.isEmpty ? nil : $0 } ?? signal.payload["calendar"] ?? "" }
        return signal.payload.filter { $0.key != "source" }.prefix(3).map { "\($0.key.replacingOccurrences(of: "_", with: " ")): \($0.value)" }.joined(separator: " · ")
    }

    private var color: Color {
        signal.state == .excluded ? .secondary : (signal.redactionAudit.isEmpty ? lifeLogGreen : .orange)
    }
}

struct CaptureView: View {
    @EnvironmentObject private var model: AppModel
    @State private var note = ""
    @State private var photoItem: PhotosPickerItem?
    @State private var showingFiles = false
    @State private var showingScanner = false
    @FocusState private var noteFocused: Bool

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 24) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Capture").font(.system(size: 38, weight: .bold, design: .rounded))
                        Text("Save a thought, task, reminder, or anything you want to keep.").foregroundStyle(.secondary)
                    }
                    notePanel
                    HStack(spacing: 12) {
                        captureButton("Scan", icon: "doc.viewfinder") { showingScanner = true }
                        PhotosPicker(selection: $photoItem, matching: .images) {
                            VStack(spacing: 10) {
                                Image(systemName: "photo").font(.title2)
                                Text("Photo").font(.caption.weight(.semibold))
                            }
                            .frame(maxWidth: .infinity).padding(.vertical, 20)
                            .background(.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 20))
                        }
                        captureButton("Files", icon: "folder") { showingFiles = true }
                    }
                    audioPanel
                    Text("Nothing here requires choosing a Life Area, source, or category. Originals are encrypted locally first; classification happens later.")
                        .font(.caption).foregroundStyle(.tertiary).padding(.horizontal, 4)
                }.padding(20)
            }.background(Color.black).toolbar(.hidden, for: .navigationBar)
        }
        .fileImporter(isPresented: $showingFiles, allowedContentTypes: [.item]) { result in
            if case .success(let url) = result {
                Task { await model.preserveImportedFile(url, kind: .file, mimeType: UTType(filenameExtension: url.pathExtension)?.preferredMIMEType ?? "application/octet-stream") }
            }
        }
        .sheet(isPresented: $showingScanner) { DocumentScanner { urls in
            for url in urls { Task { await model.preserveImportedFile(url, kind: .photo, mimeType: "image/jpeg") } }
        }}
        .onChange(of: photoItem) { _, item in
            Task {
                guard let data = try? await item?.loadTransferable(type: Data.self) else {
                    model.reportCaptureError("The selected photo could not be read.")
                    return
                }
                let url = FileManager.default.temporaryDirectory.appendingPathComponent("photo-\(UUID().uuidString).jpg")
                do { try data.write(to: url, options: .atomic) }
                catch { model.reportCaptureError("The selected photo could not be staged safely."); return }
                await model.preserveImportedFile(url, kind: .photo, mimeType: "image/jpeg")
            }
        }
    }

    private var audioPanel: some View {
        VStack(spacing: 20) {
            ZStack {
                Circle().fill(LinearGradient(colors: [lifeLogPurple, lifeLogPink], startPoint: .topLeading, endPoint: .bottomTrailing)).frame(width: 94, height: 94)
                Image(systemName: model.audio.isRecording ? "stop.fill" : "waveform").font(.system(size: 34, weight: .semibold))
            }
            Text(model.audio.isRecording ? model.audio.duration.formattedDuration : "Record audio")
                .font(.title2.bold()).monospacedDigit()
            if let active = model.activeClassCapture {
                Label(active.courseName, systemImage: "graduationcap.fill")
                    .font(.headline).foregroundStyle(lifeLogPurple)
            }
            Text(model.audio.isRecording ? "Safe on this iPhone · photos and notes here stay aligned to this recording" : "For a class, meeting, voice note, or anything worth hearing again")
                .font(.subheadline).foregroundStyle(.secondary).multilineTextAlignment(.center)
            if let error = model.audio.lastError {
                Label(error, systemImage: "exclamationmark.triangle.fill")
                    .font(.caption).foregroundStyle(.orange).multilineTextAlignment(.center)
            }
            if model.audio.isRecording {
                HStack(spacing: 12) {
                    Button { model.audio.addBookmark() } label: { Label("Bookmark", systemImage: "bookmark.fill").frame(maxWidth: .infinity) }.buttonStyle(.bordered)
                    Button { Task {
                        if model.activeClassCapture != nil { await model.finishClassCapture() }
                        else { await model.audio.stop(); await model.refreshSnapshot() }
                    } } label: { Text("Finish").frame(maxWidth: .infinity) }.buttonStyle(.borderedProminent).tint(lifeLogPink)
                }
            } else {
                Button { Task { await model.audio.start() } } label: { Text("Record").frame(maxWidth: .infinity) }.buttonStyle(.borderedProminent).tint(lifeLogPurple)
            }
        }
        .padding(22).frame(maxWidth: .infinity)
        .background(LinearGradient(colors: [lifeLogPurple.opacity(0.2), .white.opacity(0.04)], startPoint: .topLeading, endPoint: .bottomTrailing), in: RoundedRectangle(cornerRadius: 28))
    }

    private var notePanel: some View {
        VStack(alignment: .leading, spacing: 12) {
            Label("What's on your mind?", systemImage: "text.cursor").font(.headline)
            TextEditor(text: $note).focused($noteFocused).frame(minHeight: 90).scrollContentBackground(.hidden)
                .padding(10).background(.black.opacity(0.2), in: RoundedRectangle(cornerRadius: 14))
            Button("Save note") {
                let value = note
                noteFocused = false
                Task { if await model.saveNote(value) { note = "" } }
            }
                .buttonStyle(.borderedProminent).tint(lifeLogPurple).disabled(note.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }.padding(18).background(.white.opacity(0.055), in: RoundedRectangle(cornerRadius: 22))
    }

    private func captureButton(_ title: String, icon: String, action: @escaping () -> Void) -> some View {
        Button(action: action) { captureButtonLabel(title, icon: icon) }
    }
    private func captureButtonLabel(_ title: String, icon: String) -> some View {
        VStack(spacing: 10) { Image(systemName: icon).font(.title2); Text(title).font(.caption.weight(.semibold)) }
            .frame(maxWidth: .infinity).padding(.vertical, 20).background(.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 20))
    }
}

struct QueueView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    var body: some View {
        NavigationStack {
            List {
                Section {
                    Label(connectionLabel, systemImage: connectionSymbol)
                        .foregroundStyle(connectionColor)
                    Text("\(model.snapshot.pendingCount) items waiting. Every item shown here is already encrypted and safe on this iPhone.").font(.subheadline).foregroundStyle(.secondary)
                    if let error = model.syncEngine.lastError {
                        Label(error, systemImage: "exclamationmark.triangle.fill")
                            .font(.caption).foregroundStyle(.orange)
                    }
                    Button("Sync now") { Task { await model.syncEngine.syncNow(); await model.refreshSnapshot() } }
                }
                Section("Signals") { ForEach(model.snapshot.signals.prefix(100)) { QueueSignalRow(signal: $0) } }
                Section("Files & recordings") { ForEach(model.snapshot.artifacts) { QueueArtifactRow(artifact: $0) } }
            }
            .navigationTitle("Safe & syncing")
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        }
    }


    private var connectionLabel: String {
        if model.configurationStore.configuration.deviceAPIKey.isEmpty { return "Server not paired" }
        return model.syncEngine.isOnline ? "Connected" : "Offline"
    }

    private var connectionSymbol: String {
        model.configurationStore.configuration.deviceAPIKey.isEmpty
            ? "iphone.slash" : (model.syncEngine.isOnline ? "checkmark.icloud.fill" : "icloud.slash.fill")
    }

    private var connectionColor: Color {
        model.configurationStore.configuration.deviceAPIKey.isEmpty || !model.syncEngine.isOnline ? .orange : lifeLogGreen
    }
}

private struct QueueSignalRow: View {
    let signal: BufferedSignal
    var body: some View { HStack { Image(systemName: signal.kind.symbol).foregroundStyle(lifeLogPurple); VStack(alignment: .leading) { Text(signal.kind.rawValue.capitalized); Text(signal.occurredAt.formatted()).font(.caption).foregroundStyle(.secondary) }; Spacer(); Text(signal.state.label).font(.caption).foregroundStyle(.secondary) } }
}
private struct QueueArtifactRow: View {
    @EnvironmentObject private var model: AppModel
    let artifact: BufferedArtifact
    @State private var confirmDelete = false
    var body: some View {
        HStack {
            Image(systemName: artifact.kind.symbol).foregroundStyle(lifeLogPink)
            VStack(alignment: .leading) {
                Text(artifact.originalFilename)
                ProgressView(value: Double(artifact.uploadedBytes), total: Double(max(artifact.byteCount, 1)))
            }
            Text(artifact.state.label).font(.caption).foregroundStyle(.secondary)
            Menu { Button("Export original & evidence") { Task { await model.exportCaptureBundle(artifact) } }; Button("Exclude from processing & recall") { Task { await model.excludeCaptureBundle(artifact) } }; Button("Delete everywhere", role: .destructive) { confirmDelete = true } } label: { Image(systemName: "ellipsis.circle") }
        }
        .confirmationDialog(
            "Delete this capture everywhere?",
            isPresented: $confirmDelete,
            titleVisibility: .visible
        ) {
            Button("Delete server and local originals", role: .destructive) {
                Task { await model.deleteCaptureBundle(artifact) }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("This removes the capture bundle, evidence, search projections, and derived memory. It cannot be undone.")
        }
    }
}

struct PrivacyView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var store: ConfigurationStore
    @Environment(\.dismiss) private var dismiss
    @State private var newOrigin = ""
    @State private var newPattern = ""
    @State private var privatePlaceName = ""
    var body: some View {
        NavigationStack {
            Form {
                Section("Before anything uploads") {
                    Toggle("Secrets and API keys", isOn: $store.privacyRules.redactSecrets)
                    Toggle("Financial numbers", isOn: $store.privacyRules.redactFinancialNumbers)
                    Toggle("Email addresses", isOn: $store.privacyRules.redactEmailAddresses)
                    Text("Text observations are redacted before they enter the queue. Files and recordings are encrypted locally; exclusions can prevent their upload, but binary content is not silently rewritten.").font(.caption).foregroundStyle(.secondary)
                }
                Section("Excluded origins") {
                    ForEach(store.privacyRules.excludedOrigins.sorted(), id: \.self) { Text($0) }
                        .onDelete { offsets in
                            let values = store.privacyRules.excludedOrigins.sorted()
                            for offset in offsets { store.privacyRules.excludedOrigins.remove(values[offset]) }
                        }
                    HStack { TextField("Bundle ID or source", text: $newOrigin).textInputAutocapitalization(.never); Button("Add") { if !newOrigin.isEmpty { store.privacyRules.excludedOrigins.insert(newOrigin); newOrigin = "" } } }
                }
                Section("Private places") {
                    ForEach($store.privacyRules.privateGeofences) { $place in
                        VStack(alignment: .leading) {
                            Text(place.name)
                            Stepper("Pause within \(Int(place.radiusMeters)) m", value: $place.radiusMeters, in: 25...2_000, step: 25)
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
                    .onDelete { store.privacyRules.privateGeofences.remove(atOffsets: $0) }
                    HStack {
                        TextField("Name this place", text: $privatePlaceName)
                        Button("Use current") { model.addCurrentPrivatePlace(name: privatePlaceName); privatePlaceName = "" }
                            .disabled(model.location.lastLocation == nil)
                    }
                }
                Section("Custom redaction") {
                    ForEach(store.privacyRules.customPatterns, id: \.self) { Text($0).font(.caption.monospaced()) }
                        .onDelete { store.privacyRules.customPatterns.remove(atOffsets: $0) }
                    HStack { TextField("Regular expression", text: $newPattern).textInputAutocapitalization(.never); Button("Add") { if (try? NSRegularExpression(pattern: newPattern)) != nil { store.privacyRules.customPatterns.append(newPattern); newPattern = "" } } }
                }
                Section("Emergency control") {
                    Button("Exclude the last 15 minutes", role: .destructive) { Task { await model.excludeRecent() } }
                    Text("Removes unsynced payloads from the recent local buffer and records only that you excluded the period.").font(.caption).foregroundStyle(.secondary)
                }
                Section("Local originals") { Stepper("Keep verified originals for \(store.configuration.keepOriginalDays) days", value: $store.configuration.keepOriginalDays, in: 1...365) }
            }
            .navigationTitle("Privacy on device")
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        }
    }
}

struct SourcesView: View {
    @EnvironmentObject private var model: AppModel
    var body: some View {
        NavigationStack {
            List {
                Section {
                    Button { Task { await model.enableAutomaticCollection() } } label: {
                        HStack { VStack(alignment: .leading) { Text("Turn on LifeLog").font(.headline); Text("Then enable each signal you want once; collection remains automatic").font(.caption).foregroundStyle(.secondary) }; Spacer(); Image(systemName: "arrow.right.circle.fill").font(.title2).foregroundStyle(lifeLogPurple) }
                    }
                }
                Section("Automatic signals") {
                    ForEach(model.capabilities) { capability in
                        let enabled = model.isCapabilityEnabled(capability.id)
                        Button { Task { await model.toggleCapability(capability.id) } } label: { HStack(spacing: 13) {
                            Image(systemName: capability.symbol).frame(width: 30).foregroundStyle(capability.state == .collecting ? lifeLogGreen : lifeLogPurple)
                            VStack(alignment: .leading, spacing: 3) { Text(capability.name); Text(capability.detail).font(.caption).foregroundStyle(.secondary) }
                            Spacer(); Text(enabled ? "On" : capability.state.rawValue).font(.caption2.weight(.semibold)).foregroundStyle(enabled ? lifeLogGreen : .secondary)
                        }.padding(.vertical, 5) }
                        .buttonStyle(.plain)
                        .disabled(!model.canToggleCapability(capability.id))
                    }
                }
                Section("Operating-system boundary") {
                    Text("Sideloading removes App Store review, not iOS sandboxing. Background delivery is system-scheduled. Audio continues in the background only after an explicit recording begins. Screen Time data still requires Apple's Family Controls entitlement.").font(.caption).foregroundStyle(.secondary)
                }
            }.navigationTitle("Signals")
        }
    }
}

struct AssistantView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var store: ConfigurationStore
    @State private var input = ""
    @State private var turns: [(role: String, content: String)] = []
    @State private var thinking = false
    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                ScrollView {
                    LazyVStack(spacing: 14) {
                        if turns.isEmpty {
                            ContentUnavailableView("Ask across your life", systemImage: "sparkles", description: Text("LifeLog retrieves relevant memories automatically and cites its evidence."))
                                .padding(.top, 90)
                        }
                        ForEach(Array(turns.enumerated()), id: \.offset) { _, turn in
                            HStack { if turn.role == "user" { Spacer(minLength: 40) }; Text(turn.content).textSelection(.enabled).padding(14).background(turn.role == "user" ? lifeLogPurple : .white.opacity(0.07), in: RoundedRectangle(cornerRadius: 18)); if turn.role != "user" { Spacer(minLength: 25) } }
                        }
                        if thinking { ProgressView().padding() }
                    }.padding()
                }
                HStack(spacing: 10) {
                    TextField("Ask LifeLog anything…", text: $input, axis: .vertical).lineLimit(1...5).padding(12).background(.white.opacity(0.07), in: RoundedRectangle(cornerRadius: 16))
                    Button { send() } label: { Image(systemName: "arrow.up").font(.headline).frame(width: 42, height: 42).background(lifeLogPurple, in: RoundedRectangle(cornerRadius: 15)) }.disabled(input.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || thinking)
                }.padding()
            }.navigationTitle("Ask")
        }
    }

    private func send() {
        let question = input.trimmingCharacters(in: .whitespacesAndNewlines)
        let history = turns.suffix(12).map { ["role": $0.role, "content": $0.content] }
        turns.append(("user", question)); input = ""; thinking = true
        Task {
            do { turns.append(("assistant", try await LifeLogAPI(configuration: store.configuration).chat(message: question, history: history))) }
            catch { turns.append(("assistant", error.localizedDescription)) }
            thinking = false
        }
    }
}

struct SettingsView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var store: ConfigurationStore
    var body: some View {
        NavigationStack {
            Form {
                Section("LifeLog server") {
                    TextField("https://lifelog.example.com", text: $store.configuration.serverURL).textInputAutocapitalization(.never).keyboardType(.URL)
                    SecureField("Device API key", text: $store.configuration.deviceAPIKey)
                    SecureField("Account token for Assistant", text: $store.configuration.bearerToken)
                    Toggle("Upload on cellular", isOn: $store.configuration.uploadOnCellular)
                    Button("Test & sync") { Task { await model.syncEngine.syncNow(); await model.refreshSnapshot() } }
                }
                Section("Location detail") {
                    Toggle("Precise background trails", isOn: $store.configuration.preciseLocationMode)
                    Text("Off uses low-power visits and significant changes. On adds frequent GPS while iOS permits it and uses substantially more battery.").font(.caption).foregroundStyle(.secondary)
                }
                Section("Storage") {
                    LabeledContent("Signals", value: model.snapshot.totalSignalCount.formatted())
                    LabeledContent("Files", value: model.snapshot.totalArtifactCount.formatted())
                    LabeledContent("Waiting", value: model.snapshot.pendingCount.formatted())
                }
                Section { Button("Privacy & exclusions") { model.showingPrivacy = true }; Button("Upload queue") { model.showingQueue = true } }
            }.navigationTitle("You")
            .onChange(of: store.configuration.preciseLocationMode) { _, precise in
                model.location.start(precise: precise)
            }
        }
    }
}

struct DocumentScanner: UIViewControllerRepresentable {
    let completion: ([URL]) -> Void
    @Environment(\.dismiss) private var dismiss

    func makeCoordinator() -> Coordinator { Coordinator(parent: self) }
    func makeUIViewController(context: Context) -> VNDocumentCameraViewController {
        let controller = VNDocumentCameraViewController(); controller.delegate = context.coordinator; return controller
    }
    func updateUIViewController(_ uiViewController: VNDocumentCameraViewController, context: Context) {}

    @MainActor final class Coordinator: NSObject, @preconcurrency VNDocumentCameraViewControllerDelegate {
        let parent: DocumentScanner
        init(parent: DocumentScanner) { self.parent = parent }
        func documentCameraViewController(_ controller: VNDocumentCameraViewController, didFinishWith scan: VNDocumentCameraScan) {
            var urls: [URL] = []
            for page in 0..<scan.pageCount {
                guard let data = scan.imageOfPage(at: page).jpegData(compressionQuality: 0.92) else { continue }
                let url = FileManager.default.temporaryDirectory.appendingPathComponent("scan-\(UUID().uuidString).jpg")
                try? data.write(to: url, options: .atomic); urls.append(url)
            }
            parent.completion(urls); parent.dismiss()
        }
        func documentCameraViewControllerDidCancel(_ controller: VNDocumentCameraViewController) { parent.dismiss() }
    }
}

private extension SignalKind {
    var symbol: String {
        switch self {
        case .location, .visit: "location.fill"
        case .motion, .steps: "figure.walk.motion"
        case .health: "heart.fill"
        case .calendar: "calendar"
        case .reminder: "checklist"
        case .connectivity: "wifi"
        case .battery, .power: "battery.75percent"
        case .audio: "waveform"
        case .note: "note.text"
        case .photo, .photoLibrary: "photo"
        case .contact: "person.crop.circle"
        case .bluetooth: "antenna.radiowaves.left.and.right"
        case .file: "doc"
        }
    }
}

private extension QueueState {
    var label: String {
        switch self {
        case .locallyCommitted: "Safe locally"
        case .redacted: "Redacted locally"
        case .queued: "Waiting"
        case .uploading: "Uploading"
        case .serverVerified: "Verified"
        case .processing: "Processing"
        case .ready: "Searchable"
        case .retrying: "Will retry"
        case .excluded: "Excluded"
        case .failed: "Needs attention"
        }
    }
}

private extension TimeInterval {
    var formattedDuration: String {
        let total = Int(self)
        return String(format: "%02d:%02d:%02d", total / 3600, (total % 3600) / 60, total % 60)
    }
}

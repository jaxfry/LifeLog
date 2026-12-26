import PhotosUI
import AVKit
import SwiftUI
import UniformTypeIdentifiers
@preconcurrency import VisionKit

private let lifeLogPurple = Color(red: 0.52, green: 0.38, blue: 1.0)
private let lifeLogPink = Color(red: 0.95, green: 0.35, blue: 0.55)
private let lifeLogGreen = Color(red: 0.35, green: 0.87, blue: 0.56)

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
                        Button("Start on this") {
                            let item = SchoolWorkItem(
                                academicWork: detail.academicWork,
                                commitment: detail.commitment,
                                course: detail.course,
                                isOverdue: false
                            )
                            Task { await model.startFocus(item) }
                        }.buttonStyle(.borderedProminent).tint(lifeLogPurple)
                            .controlSize(.large)
                        if detail.commitment.status != "completed" {
                            Button("Mark finished") { Task { await model.completeSchoolWork(detail.commitment.id); await load() } }
                                .buttonStyle(.bordered).controlSize(.large)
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
                                Text(item.title)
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
        .toolbar(.visible, for: .navigationBar)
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
        .toolbar(.visible, for: .navigationBar)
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
            .toolbar(.visible, for: .navigationBar)
    }
}

struct SchoolMobileView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var composer: SchoolComposer?
    @State private var deciding = false

    var body: some View {
        NavigationStack {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 18) {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("School").font(.largeTitle.bold())
                            .fixedSize(horizontal: false, vertical: true)
                        Text("Photograph the board, say what's due, and put your phone away. LifeLog sorts out the rest.")
                            .font(.body).foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                        Button {
                            composer = .work
                        } label: {
                            Label("Add something due", systemImage: "plus")
                                .font(.headline).frame(maxWidth: .infinity)
                                .padding(.vertical, 6)
                        }
                        .buttonStyle(.borderedProminent).tint(lifeLogPurple)
                        .controlSize(.large)
                        Button {
                            dismiss()
                            model.selectedTab = .capture
                        } label: {
                            Label("Photograph it instead", systemImage: "camera")
                                .font(.headline).frame(maxWidth: .infinity)
                                .padding(.vertical, 6)
                        }
                        .buttonStyle(.bordered).controlSize(.large)
                    }

                    if let activation = model.schoolActivation,
                       activation.isProposed, !model.schoolProposalSnoozed {
                        schoolProposalCard(activation)
                    } else if !model.schoolIsPartOfLife {
                        // Default off, and that's fine: no setup, no gate.
                        // Captures still work; school appears only if the
                        // evidence earns a proposal and it is ratified.
                        VStack(alignment: .leading, spacing: 8) {
                            Label("Nothing to set up", systemImage: "checkmark.circle")
                                .font(.headline)
                            Text("School stays off until your captures show it's part of your life — then LifeLog will ask, once, in plain words. Anything you photograph or add here is kept either way.")
                                .font(.body).foregroundStyle(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .padding(18)
                        .background(.thinMaterial, in: RoundedRectangle(cornerRadius: 22))
                    }

                    if !model.schoolCourses.isEmpty {
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 10) {
                                ForEach(model.schoolCourses) { course in
                                    NavigationLink(value: course) {
                                        VStack(alignment: .leading, spacing: 4) {
                                            Text(course.displayName).font(.headline)
                                                .fixedSize(horizontal: false, vertical: true)
                                            let detail = [course.code, course.room]
                                                .compactMap { $0 }.joined(separator: " · ")
                                            if !detail.isEmpty {
                                                Text(detail).font(.subheadline)
                                                    .foregroundStyle(.secondary)
                                            }
                                        }
                                        .frame(minWidth: 150, alignment: .leading).padding(14)
                                        .background(.thinMaterial, in: RoundedRectangle(cornerRadius: 18))
                                    }.buttonStyle(.plain)
                                }
                            }
                        }
                    }

                    if let active = model.activeClassCapture {
                        activeClass(active)
                    } else if let next = model.schoolToday?.nextMeeting,
                              let course = model.schoolCourses.first(where: { $0.id == next.courseSectionID }) {
                        nextClass(next, course: course)
                    } else if model.schoolIsPartOfLife {
                        emptyClass
                    }
                    if let focus = model.activeFocus, let item = model.activeFocusItem {
                        focusPanel(focus, item: item)
                    }
                    if !model.schoolReviews.isEmpty {
                        VStack(alignment: .leading, spacing: 10) {
                            Text("A few things need your call").font(.title3.bold())
                            ForEach(model.schoolReviews.prefix(5)) { item in reviewRow(item) }
                        }
                    }
                    if model.schoolIsPartOfLife {
                        HStack {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Needs attention").font(.title2.bold())
                                if let today = model.schoolToday {
                                    Text("\(today.openWork.count) open · \(today.overdueCount) overdue")
                                        .font(.subheadline).foregroundStyle(.secondary)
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

                    // Correction path, demoted: courses and class times are
                    // inferred; typing them by hand is never the front door.
                    DisclosureGroup("Fix something yourself") {
                        VStack(alignment: .leading, spacing: 12) {
                            Button("Add a course by hand") { composer = .course }
                            if !model.schoolCourses.isEmpty {
                                Button("Add a class time by hand") { composer = .timetable }
                            }
                            Text("You don't need to do this. Photograph a timetable or connect your calendar and LifeLog will propose the pattern for you to confirm.")
                                .font(.subheadline).foregroundStyle(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.top, 8)
                    }
                    .font(.headline)
                }
                .padding(20)
            }
            .toolbar(.hidden, for: .navigationBar)
            .safeAreaInset(edge: .top, spacing: 0) { schoolHeader }
            .navigationDestination(for: SchoolWorkItem.self) { item in
                SchoolWorkDetailView(workID: item.id)
            }
            .navigationDestination(for: SchoolClassMeeting.self) { meeting in
                SchoolClassDetailView(meetingID: meeting.id)
            }
            .navigationDestination(for: SchoolCourse.self) { course in
                SchoolCourseDetailView(course: course)
            }
            .task { await model.refreshSchool() }
            .sheet(item: $composer) { value in
                switch value {
                case .course: SchoolCourseForm()
                case .timetable: SchoolTimetableForm()
                case .work: SchoolWorkForm()
                }
            }
        }
    }

    private func schoolProposalCard(_ activation: SchoolActivation) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Label("Worth a quick check", systemImage: "graduationcap")
                .font(.subheadline.bold()).foregroundStyle(lifeLogPurple)
            Text(activation.proposalSentence)
                .font(.title3.bold())
                .fixedSize(horizontal: false, vertical: true)
            Text("Saying no is fine. Nothing changes until you say yes.")
                .font(.body).foregroundStyle(.secondary)
            proposalButtons
        }
        .padding(18)
        .background(.thinMaterial, in: RoundedRectangle(cornerRadius: 22))
        .accessibilityElement(children: .contain)
    }

    private var proposalButtons: some View {
        RatificationButtons(disabled: deciding) { answer in
            switch answer {
            case .notNow:
                model.schoolProposalSnoozed = true
            case .right, .wrong:
                deciding = true
                Task {
                    if !(await model.decideSchoolActivation(ratify: answer == .right)) {
                        model.reportCaptureError("That answer didn't save. Try again.")
                    }
                    deciding = false
                }
            }
        }
    }

    /// The School surface hides the system navigation bar, so it must
    /// provide its own always-visible way out.
    private var schoolHeader: some View {
        HStack(spacing: 12) {
            Text("School").font(.headline)
            Spacer(minLength: 8)
            if model.schoolLoading { ProgressView().controlSize(.small) }
            Button {
                Task { await model.refreshSchool() }
            } label: {
                Image(systemName: "arrow.clockwise")
                    .frame(width: 44, height: 44)
            }
            .accessibilityLabel("Refresh School")
            .disabled(model.schoolLoading)
            Button {
                dismiss()
            } label: {
                Text("Done").font(.body.bold())
                    .padding(.horizontal, 14).padding(.vertical, 10)
                    .background(.thinMaterial, in: Capsule())
            }
            .accessibilityLabel("Close School")
        }
        .padding(.horizontal, 20)
        .padding(.vertical, 6)
        .background(.bar)
    }

    private func nextClass(_ meeting: SchoolClassMeeting, course: SchoolCourse) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 3) {
                Text("Next class").font(.subheadline.bold()).foregroundStyle(.white.opacity(0.85))
                Text(course.displayName).font(.title2.bold())
                    .fixedSize(horizontal: false, vertical: true)
                Text(meeting.scheduledStartAt.formatted(date: .abbreviated, time: .shortened))
                    .font(.body).foregroundStyle(.white.opacity(0.9))
            }
            Button {
                Task {
                    await model.startClassCapture(course: course, meeting: meeting)
                    if model.audio.isRecording {
                        dismiss()
                        model.selectedTab = .capture
                    }
                }
            } label: {
                Label("Record this class", systemImage: "waveform.circle.fill")
                    .font(.headline).frame(maxWidth: .infinity).padding(.vertical, 10)
                    .background(.white, in: RoundedRectangle(cornerRadius: 14))
                    .foregroundStyle(lifeLogPurple)
            }
            Text("Only record when your school and teacher allow it. Recording never starts on its own.")
                .font(.subheadline).foregroundStyle(.white.opacity(0.9))
                .fixedSize(horizontal: false, vertical: true)
            NavigationLink(value: meeting) {
                Label("Open class details", systemImage: "doc.text.magnifyingglass")
                    .font(.body.bold()).frame(maxWidth: .infinity)
            }
        }
        .foregroundStyle(.white)
        .padding(20)
        .background(
            LinearGradient(colors: [lifeLogPurple, lifeLogPink.opacity(0.9)], startPoint: .topLeading, endPoint: .bottomTrailing),
            in: RoundedRectangle(cornerRadius: 26)
        )
    }

    private func activeClass(_ active: ActiveClassCapture) -> some View {
        Button {
            dismiss()
            model.selectedTab = .capture
        } label: {
            HStack(spacing: 14) {
                Image(systemName: "waveform.circle.fill").font(.largeTitle).foregroundStyle(lifeLogPink)
                VStack(alignment: .leading, spacing: 3) {
                    Text(active.courseName).font(.headline)
                    Text("Recording · tap to add board photos or notes")
                        .font(.subheadline).foregroundStyle(.secondary)
                }
                Spacer()
                Image(systemName: "chevron.right")
            }
            .padding(17).background(.thinMaterial, in: RoundedRectangle(cornerRadius: 22))
        }.buttonStyle(.plain)
    }

    private var emptyClass: some View {
        VStack(alignment: .leading, spacing: 6) {
            Label("No class coming up", systemImage: "calendar.badge.clock").font(.headline)
            Text("Photograph your timetable or connect your calendar, and the right class will show up here on its own.")
                .font(.body).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading).padding(18)
        .background(.thinMaterial, in: RoundedRectangle(cornerRadius: 22))
    }

    private func workRow(_ item: SchoolWorkItem) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Button { Task { await model.completeSchoolWork(item.commitment.id) } } label: {
                Image(systemName: "circle").font(.title3).foregroundStyle(item.isOverdue ? lifeLogPink : .secondary)
                    .frame(width: 44, height: 44)
            }
            .accessibilityLabel("Mark finished: \(item.commitment.title)")
            VStack(alignment: .leading, spacing: 4) {
                Text(item.course.displayName).font(.subheadline.bold()).foregroundStyle(lifeLogPurple)
                Text(item.commitment.title).font(.headline)
                    .fixedSize(horizontal: false, vertical: true)
                Text(item.commitment.dueAt?.formatted(date: .abbreviated, time: .shortened) ?? "No due date yet")
                    .font(.subheadline).foregroundStyle(item.isOverdue ? lifeLogPink : .secondary)
                HStack(spacing: 16) {
                    Button("Start on this") { Task { await model.startFocus(item) } }
                        .font(.body.bold()).foregroundStyle(lifeLogPurple)
                        .disabled(model.activeFocus != nil)
                    NavigationLink(value: item) { Text("Details") }
                        .font(.body)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(16).background(.thinMaterial, in: RoundedRectangle(cornerRadius: 20))
    }

    private func focusPanel(_ focus: SchoolFocusSession, item: SchoolWorkItem) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Label("Working on this", systemImage: "target")
                .font(.subheadline.bold()).foregroundStyle(lifeLogGreen)
            Text(item.commitment.title).font(.headline)
                .fixedSize(horizontal: false, vertical: true)
            Text("Started \(focus.startedAt.formatted(date: .omitted, time: .shortened))")
                .font(.subheadline).foregroundStyle(.secondary)
            Menu("Check in") {
                Button("Done for now") { Task { await model.finishFocus() } }
                Button("Finished it") { Task { await model.finishFocus(completeCommitment: true) } }
                Button("I'm stuck") { Task { await model.finishFocus(status: "blocked") } }
                Button("Skip it") { Task { await model.finishFocus(status: "abandoned") } }
            }
            .buttonStyle(.borderedProminent).tint(lifeLogGreen).foregroundStyle(.black)
            .controlSize(.large)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(16).background(.thinMaterial, in: RoundedRectangle(cornerRadius: 22))
    }

    private func reviewRow(_ item: SchoolReviewItem) -> some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack {
                Image(systemName: item.consequential ? "exclamationmark.triangle.fill" : "questionmark.circle.fill")
                    .foregroundStyle(item.consequential ? lifeLogPink : lifeLogPurple)
                Text(item.title).font(.headline)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let summary = item.summary {
                Text(summary).font(.body).foregroundStyle(.secondary)
            }
            if let context = item.decisionContext { Text(context).font(.body) }
            HStack {
                if item.choices.isEmpty {
                    Button("Right") { Task { await model.decideSchoolReview(item, decision: "accept") } }
                        .buttonStyle(.borderedProminent).tint(lifeLogPurple)
                    Button("Wrong") { Task { await model.decideSchoolReview(item, decision: "reject") } }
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
            .controlSize(.large)
        }
        .padding(16).background(.thinMaterial, in: RoundedRectangle(cornerRadius: 20))
    }
}

private enum SchoolComposer: String, Identifiable {
    case course, timetable, work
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
    @State private var hasDueDate = false
    @State private var dueAt = Date.now.addingTimeInterval(86_400)
    @State private var saving = false
    @FocusState private var titleFocused: Bool

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("What needs doing?", text: $title, axis: .vertical)
                        .font(.title3)
                        .focused($titleFocused)
                    Text("That's all LifeLog needs. A photo of the board works too.")
                        .font(.subheadline).foregroundStyle(.secondary)
                }
                Section("Only if you want to") {
                    Picker("Class", selection: $courseID) {
                        Text("LifeLog will sort it out").tag(UUID?.none)
                        ForEach(model.schoolCourses) { course in
                            Text(course.displayName).tag(Optional(course.id))
                        }
                    }
                    Toggle("It has a due date", isOn: $hasDueDate)
                    if hasDueDate { DatePicker("Due", selection: $dueAt) }
                }
            }
            .navigationTitle("Add something due")
            .onAppear { titleFocused = true }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button(saving ? "Saving…" : "Save") {
                        saving = true
                        Task {
                            if await model.addSchoolWork(
                                courseID: courseID,
                                title: title.trimmingCharacters(in: .whitespacesAndNewlines),
                                dueAt: hasDueDate ? dueAt : nil
                            ) { dismiss() }
                            saving = false
                        }
                    }
                    .bold()
                    .disabled(saving || title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
        }
    }
}

private func schoolTime(_ value: Date) -> String {
    let formatter = DateFormatter()
    formatter.locale = Locale(identifier: "en_US_POSIX")
    formatter.timeZone = TimeZone.current
    formatter.dateFormat = "HH:mm:ss"
    return formatter.string(from: value)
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
        if model.configurationStore.configuration.deviceAPIKey.isEmpty && model.configurationStore.configuration.bearerToken.isEmpty {
            return "Not connected · saved on this iPhone"
        }
        if model.syncEngine.lastError != nil { return "Upload needs attention" }
        return model.syncEngine.isOnline ? "Network available" : "Offline"
    }

    private var connectionSymbol: String {
        model.syncEngine.lastError != nil ? "exclamationmark.icloud" : (model.syncEngine.isOnline ? "icloud" : "icloud.slash")
    }

    private var connectionColor: Color {
        model.syncEngine.lastError != nil || !model.syncEngine.isOnline ? .orange : .teal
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
                Section {
                    Label("You're already covered", systemImage: "lock.shield")
                        .font(.headline)
                    Text("Before anything leaves this iPhone, LifeLog hides secrets and keys, card and account numbers, and email addresses in text it reads. Photos and recordings are locked on this iPhone first and are never quietly changed. You don't need to set anything up here.")
                        .font(.body).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Section("If something should never be kept") {
                    Button("Forget the last 15 minutes", role: .destructive) {
                        Task { await model.excludeRecent() }
                    }
                    .font(.body.bold())
                    Text("Removes anything from the last 15 minutes that hasn't uploaded yet. LifeLog remembers only that you asked.")
                        .font(.subheadline).foregroundStyle(.secondary)
                }
                Section("Places where LifeLog pauses") {
                    ForEach($store.privacyRules.privateGeofences) { $place in
                        VStack(alignment: .leading, spacing: 6) {
                            Text(place.name).font(.body)
                            Stepper("Pause within \(Int(place.radiusMeters)) metres",
                                    value: $place.radiusMeters, in: 25...2_000, step: 25)
                                .font(.subheadline).foregroundStyle(.secondary)
                        }
                    }
                    .onDelete { store.privacyRules.privateGeofences.remove(atOffsets: $0) }
                    HStack {
                        TextField("Name this place", text: $privatePlaceName)
                        Button("Pause here") {
                            model.addCurrentPrivatePlace(name: privatePlaceName)
                            privatePlaceName = ""
                        }
                        .disabled(model.location.lastLocation == nil)
                    }
                    if model.location.lastLocation == nil {
                        Text("LifeLog doesn't know where you are right now, so it can't pause this spot yet.")
                            .font(.subheadline).foregroundStyle(.secondary)
                    }
                }
                Section {
                    DisclosureGroup("Choose what gets hidden") {
                        VStack(alignment: .leading, spacing: 12) {
                            Toggle("Secrets and keys", isOn: $store.privacyRules.redactSecrets)
                            Toggle("Card and account numbers", isOn: $store.privacyRules.redactFinancialNumbers)
                            Toggle("Email addresses", isOn: $store.privacyRules.redactEmailAddresses)
                            Text("These are on by default. Turning one off means that kind of text can upload as written.")
                                .font(.subheadline).foregroundStyle(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .padding(.top, 8)
                    }
                    DisclosureGroup("Apps and sources to ignore") {
                        VStack(alignment: .leading, spacing: 12) {
                            ForEach(store.privacyRules.excludedOrigins.sorted(), id: \.self) { origin in
                                HStack {
                                    Text(origin)
                                    Spacer()
                                    Button("Stop ignoring", role: .destructive) {
                                        store.privacyRules.excludedOrigins.remove(origin)
                                    }
                                    .font(.subheadline)
                                }
                            }
                            HStack {
                                TextField("Name of an app or source", text: $newOrigin)
                                    .textInputAutocapitalization(.never)
                                Button("Ignore it") {
                                    let value = newOrigin.trimmingCharacters(in: .whitespaces)
                                    if !value.isEmpty {
                                        store.privacyRules.excludedOrigins.insert(value)
                                        newOrigin = ""
                                    }
                                }
                            }
                        }
                        .padding(.top, 8)
                    }
                    DisclosureGroup("Advanced: hide text that matches a pattern") {
                        VStack(alignment: .leading, spacing: 12) {
                            Text("For people who know regular expressions. Anything matching is hidden before upload. Most people never need this.")
                                .font(.subheadline).foregroundStyle(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                            ForEach(store.privacyRules.customPatterns, id: \.self) { pattern in
                                HStack {
                                    Text(pattern).font(.subheadline.monospaced())
                                    Spacer()
                                    Button("Remove", role: .destructive) {
                                        store.privacyRules.customPatterns.removeAll { $0 == pattern }
                                    }
                                    .font(.subheadline)
                                }
                            }
                            HStack {
                                TextField("Regular expression", text: $newPattern)
                                    .textInputAutocapitalization(.never)
                                    .autocorrectionDisabled()
                                Button("Add") {
                                    if (try? NSRegularExpression(pattern: newPattern)) != nil {
                                        store.privacyRules.customPatterns.append(newPattern)
                                        newPattern = ""
                                    }
                                }
                                .disabled((try? NSRegularExpression(pattern: newPattern)) == nil || newPattern.isEmpty)
                            }
                        }
                        .padding(.top, 8)
                    }
                    DisclosureGroup("Advanced: copies kept on this iPhone") {
                        Stepper("Keep verified originals for \(store.configuration.keepOriginalDays) days",
                                value: $store.configuration.keepOriginalDays, in: 1...365)
                            .padding(.top, 8)
                    }
                } header: {
                    Text("Only if you want to change something")
                }
            }
            .navigationTitle("Privacy")
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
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

extension TimeInterval {
    var formattedDuration: String {
        let total = Int(self)
        return String(format: "%02d:%02d:%02d", total / 3600, (total % 3600) / 60, total % 60)
    }
}

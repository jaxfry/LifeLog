import SwiftUI

struct AssistantView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var life: LifeLogExperience
    @State private var input: String
    @State private var anchor: SubjectUpdate?

    init(anchor: SubjectUpdate? = nil) {
        _anchor = State(initialValue: anchor)
        _input = State(initialValue: anchor == nil ? "" : "Where did I leave off? What changed, and what still needs an answer?")
    }
    @State private var conversationID: UUID?
    @State private var messages: [ConversationMessage] = []
    @State private var saved: [SavedConversation] = []
    @State private var memoryMode = "contribute"
    @State private var area: UUID?
    @State private var sending = false
    @State private var loadingHistory = false
    @State private var historySheet = false
    @State private var error: String?
    @State private var pending: PendingQuestion?
    @State private var pendingAnswer: AssistantReply?
    @FocusState private var focused: Bool
    @StateObject private var spoken = SpokenAskController()
    private struct PendingQuestion { let id: String; let text: String; let conversationID: UUID?; let area: UUID?; let mode: String; let anchorID: UUID? }
    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                scopeBar
                if let anchor {
                    HStack {
                        Text("Using the history of \(anchor.title)").font(.subheadline)
                        Spacer()
                        Button("Remove") { self.anchor = nil }.disabled(sending)
                    }.padding(.horizontal, 20).padding(.vertical, 10).background(.teal.opacity(0.08))
                }
                ScrollViewReader { scroll in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 18) {
                            if anchor == nil && messages.isEmpty && pending == nil && !loadingHistory { introduction }
                            ForEach(messages.filter { $0.retractedAt == nil }) { message in
                                messageView(message.content, user: message.role == "user")
                                if message.status == "failed" { Text("This reply didn't complete. Your question was preserved.").font(.caption).foregroundStyle(.orange) }
                                if message.role == "assistant" {
                                    Button {
                                        if spoken.speaking { spoken.stopSpeaking() }
                                        else { spoken.speak(message.content) }
                                    } label: {
                                        Label(spoken.speaking ? "Stop speaking" : "Read aloud",
                                              systemImage: "speaker.wave.2")
                                            .font(.caption)
                                    }.buttonStyle(.borderless)
                                    let proposals = message.result["proposed_actions"].array.compactMap(Self.parseProposal)
                                    ForEach(proposals) { proposal in
                                        ProposedActionCardView(proposal: proposal)
                                    }
                                    if !message.result["citations"].array.isEmpty {
                                        CitationList(citations: message.result["citations"].array)
                                    }
                                }
                            }
                            if let pending { messageView(pending.text, user: true) }
                            if let pendingAnswer {
                                messageView(pendingAnswer.response, user: false)
                                ForEach(pendingAnswer.proposedActions ?? []) { proposal in
                                    ProposedActionCardView(proposal: proposal)
                                }
                                if !pendingAnswer.citations.isEmpty { CitationList(citations: pendingAnswer.citations) }
                            }
                            if sending || loadingHistory { ProgressView(sending ? "Looking through relevant memories…" : "Opening conversation…") }
                            if let error {
                                ExperienceError(message: error, retry: pending == nil ? nil : { Task { await send(retry: true) } })
                            }
                            Color.clear.frame(height: 1).id("bottom")
                        }.padding(20)
                    }.onChange(of: messages.count) { _, _ in withAnimation { scroll.scrollTo("bottom", anchor: .bottom) } }
                        .onChange(of: sending) { _, _ in withAnimation { scroll.scrollTo("bottom", anchor: .bottom) } }
                }
                if spoken.listening || spoken.reply != nil || spoken.error != nil {
                    SpokenAskCard(spoken: spoken).padding(.horizontal, 16)
                }
                composer
            }.background(Color.secondary.opacity(0.04)).lifeLogPage("Ask LifeLog")
                .toolbar {
                    ToolbarItemGroup(placement: .primaryAction) {
                        Button { Task { await listHistory() } } label: { Image(systemName: "clock.arrow.circlepath") }
                            .accessibilityLabel("Conversation history").disabled(sending || loadingHistory || !life.signedIn)
                        Button { newConversation() } label: { Image(systemName: "square.and.pencil") }
                            .accessibilityLabel("New conversation").disabled(sending || loadingHistory)
                    }
                }
                .sheet(isPresented: $historySheet) { historyList }
        }
    }
    private var scopeBar: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Picker("Conversation scope", selection: $area) {
                    Text("Whole life").tag(UUID?.none)
                    ForEach(life.areas) { Text($0.name).tag(Optional($0.id)) }
                }.disabled(anchor != nil || conversationID != nil || sending || !messages.isEmpty)
                Spacer()
                Label(memoryMode == "private" ? "Private chat" : "Contributes to memory", systemImage: memoryMode == "private" ? "lock" : "leaf")
                    .font(.caption).foregroundStyle(.secondary)
            }
            if conversationID == nil && messages.isEmpty {
                Toggle("Remember things I share here", isOn: Binding(get: { memoryMode == "contribute" }, set: { memoryMode = $0 ? "contribute" : "private" }))
                    .font(.caption).disabled(sending)
            }
        }.padding(.horizontal, 20).padding(.vertical, 10).background(.background)
    }
    private var introduction: some View {
        VStack(alignment: .leading, spacing: 20) {
            Image(systemName: "sparkles").font(.largeTitle).foregroundStyle(.teal).accessibilityHidden(true)
            Text("Make sense of\nwhat's on your mind.").font(.largeTitle.bold())
            Text("One assistant across your life. Answers about your memories use evidence; gaps and uncertainty should stay visible.")
                .font(.subheadline).foregroundStyle(.secondary)
            if !life.signedIn {
                Button("Connect your LifeLog account") { model.showingSettings = true }.buttonStyle(.borderedProminent)
            } else {
                ForEach(["What needs my attention?", "What do you remember about my project ideas?", "What information is still missing?"], id: \.self) { question in
                    Button { input = question; focused = true } label: {
                        HStack { Text(question).multilineTextAlignment(.leading); Spacer(); Image(systemName: "arrow.up.left") }
                            .font(.subheadline).memoryPaper()
                    }.buttonStyle(.plain)
                }
            }
            Text(memoryMode == "contribute" ? "Things you share can become evidence-backed memories. Turn remembering off for a private conversation."
                 : "This conversation remains in chat history but doesn't contribute to shared memory. Existing memories can still inform answers within the selected scope.")
                .font(.caption).foregroundStyle(.secondary)
        }.padding(.vertical, 20)
    }
    private var composer: some View {
        HStack(alignment: .bottom, spacing: 12) {
            TextField("Ask LifeLog…", text: $input, axis: .vertical).lineLimit(1...6).focused($focused)
                .padding(13).background(.background, in: RoundedRectangle(cornerRadius: 18))
                .disabled(sending || loadingHistory || pending != nil || !life.signedIn).accessibilityLabel("Question for LifeLog")
            Button {
                Task { await spoken.toggleListening(api: life.api, areaID: area) }
            } label: {
                Image(systemName: spoken.listening ? "mic.fill" : "mic")
                    .font(.headline).frame(width: 46, height: 46)
            }.buttonStyle(.bordered).clipShape(Circle())
                .accessibilityLabel(spoken.listening ? "Stop and ask" : "Ask out loud")
                .disabled(sending || loadingHistory || !life.signedIn)
            Button { Task { await send() } } label: {
                Image(systemName: "arrow.up").font(.headline).frame(width: 46, height: 46)
            }.buttonStyle(.borderedProminent).clipShape(Circle()).accessibilityLabel("Send question")
                .disabled(input.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || sending || loadingHistory || pending != nil || !life.signedIn)
        }.padding(16)
    }
    private func messageView(_ text: String, user: Bool) -> some View {
        HStack {
            if user { Spacer(minLength: 26) }
            // Plain text: server markdown/links must not render tappable.
            Text(text).textSelection(.enabled).padding(16)
                .background(user ? Color.teal.opacity(0.12) : Color.secondary.opacity(0.06), in: RoundedRectangle(cornerRadius: 20))
                .accessibilityLabel("\(user ? "You" : "LifeLog"): \(text)")
            if !user { Spacer(minLength: 12) }
        }
    }
    private var historyList: some View {
        NavigationStack {
            List {
                if saved.isEmpty { ContentUnavailableView("No conversations yet", systemImage: "bubble.left.and.bubble.right") }
                ForEach(saved) { conversation in
                    Button { historySheet = false; Task { await open(conversation) } } label: {
                        VStack(alignment: .leading, spacing: 7) {
                            Text(conversation.updatedAt.formatted(date: .abbreviated, time: .shortened)).font(.headline)
                            Text(conversation.memoryMode == "private" ? "Private conversation" : "Conversation with shared memory")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
            }.lifeLogPage("Conversations").toolbar { Button("Done") { historySheet = false } }
        }
    }
    private func listHistory() async {
        do { saved = try await life.api.conversations(); historySheet = true; error = nil }
        catch { self.error = error.localizedDescription }
    }
    private func open(_ conversation: SavedConversation) async {
        loadingHistory = true; error = nil
        defer { loadingHistory = false }
        do {
            let values = try await life.api.conversation(conversation.id)
            anchor = nil
            conversationID = conversation.id; messages = values
            area = conversation.areaID; memoryMode = conversation.memoryMode; pending = nil; pendingAnswer = nil
        } catch { self.error = error.localizedDescription }
    }
    private func newConversation() {
        anchor = nil
        conversationID = nil; messages = []; input = ""; error = nil; pending = nil; pendingAnswer = nil; area = nil
    }
    private func send(retry: Bool = false) async {
        guard !sending, life.signedIn else { return }
        if !retry {
            let text = input.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !text.isEmpty else { return }
            pending = PendingQuestion(id: UUID().uuidString, text: text, conversationID: conversationID, area: area, mode: memoryMode, anchorID: anchor?.id)
            input = ""; focused = false
        }
        guard let question = pending else { return }
        sending = true; error = nil
        defer { sending = false }
        do {
            let reply = try await life.api.ask(question.text, conversation: question.conversationID,
                area: question.area, requestID: question.id, memoryMode: question.mode, anchorID: question.anchorID)
            anchor = nil
            conversationID = reply.conversationID
            pendingAnswer = reply
            if let id = reply.conversationID {
                // If this read fails, keep the delivered answer and the stable retry id.
                messages = try await life.api.conversation(id)
                pending = nil; pendingAnswer = nil
            }
        } catch { self.error = error.localizedDescription }
    }
    private static func parseProposal(_ raw: WireValue) -> StagedActionProposal? {
        guard let idString = raw["review_item_id"].string,
              let reviewID = UUID(uuidString: idString),
              let title = raw["title"].string
        else { return nil }
        return StagedActionProposal(
            reviewItemID: reviewID,
            title: title,
            actionType: raw["action_type"].string,
            status: raw["status"].string ?? "pending",
            action: raw["action"]
        )
    }
}

struct ProposedActionCardView: View {
    @EnvironmentObject private var life: LifeLogExperience
    let proposal: StagedActionProposal
    @State private var status: String
    @State private var saving = false
    @State private var error: String?

    init(proposal: StagedActionProposal) {
        self.proposal = proposal
        _status = State(initialValue: proposal.status)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text(proposal.kindLabel.uppercased())
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.teal)
                Spacer()
                if status != "pending" {
                    Text(status.capitalized).font(.caption).foregroundStyle(.secondary)
                }
            }
            Text(proposal.title).font(.subheadline.weight(.medium))
            if let summary = proposal.detailSummary {
                Text(summary).font(.caption).foregroundStyle(.secondary)
            }
            if let error { Text(error).font(.caption).foregroundStyle(.orange) }
            if status == "pending" {
                HStack(spacing: 10) {
                    Button("Confirm") { Task { await decide("accept") } }
                        .buttonStyle(.borderedProminent).tint(.teal).disabled(saving)
                    Button("Decline") { Task { await decide("reject") } }
                        .buttonStyle(.bordered).disabled(saving)
                }
            }
        }
        .padding(14)
        .background(Color.teal.opacity(0.08), in: RoundedRectangle(cornerRadius: 16))
    }

    private func decide(_ choice: String) async {
        saving = true; error = nil
        defer { saving = false }
        do {
            try await life.api.decideReview(proposal.reviewItemID, decision: choice)
            status = choice == "accept" ? "confirmed" : "declined"
            await life.refresh()
        } catch {
            if error.localizedDescription.lowercased().contains("already been decided") {
                status = "decided"
                return
            }
            self.error = error.localizedDescription
        }
    }
}

struct CitationList: View {
    let citations: [WireValue]
    var body: some View {
        DisclosureGroup("Sources · \(citations.count)") {
            VStack(alignment: .leading, spacing: 12) {
                ForEach(Array(citations.enumerated()), id: \.offset) { index, citation in
                    VStack(alignment: .leading, spacing: 5) {
                        Text(citation["label"].string ?? citation["title"].string ?? citation["marker"].string ?? "Source \(index + 1)")
                            .font(.caption.bold())
                        if let text = citation["content"].string ?? citation["excerpt"].string ?? citation["text"].string {
                            Text(text).font(.caption).textSelection(.enabled)
                        }
                        if let original = citation.originalCard {
                            NavigationLink("Open original") { SavedMemoryView(item: original) }.font(.caption.bold())
                        } else if let kind = citation["source_type"].string {
                            Text(kind.replacingOccurrences(of: "_", with: " ")).font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
            }.padding(.top, 8)
        }.font(.subheadline).padding(.horizontal, 4)
    }
}

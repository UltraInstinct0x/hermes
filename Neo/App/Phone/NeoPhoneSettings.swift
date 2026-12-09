#if os(iOS)
import HermesBox
import HermesKit
import HermesPush
import SwiftUI
import UIKit

/// Settings → Phone for your Bots (docs/neo-phone.md §1): what this iPhone shares, whether adds need asking, the
/// Shortcuts Bots may run, and the changes waiting for an answer.
struct NeoPhoneSettingsRow: View {
    @State private var phone = NeoPhone.shared

    var body: some View {
        Section {
            NavigationLink {
                NeoPhoneSettingsView()
            } label: {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Phone for your Bots")
                    Text(phone.summaryLine).font(.footnote).foregroundStyle(.secondary)
                }
            }
        } footer: {
            Text("Let your Bots read your calendar, reminders and alarms, and ask to change them.")
        }
    }
}

struct NeoPhoneSettingsView: View {
    @State private var phone = NeoPhone.shared
    @State private var newShortcut = ""
    @State private var newNote = ""

    var body: some View {
        Form {
            SetupSection(phone.setup, check: { await phone.sync(); await phone.checkBox() }, fix: openSettings) {
                if let failure = phone.failure {
                    NeoFailureRow(failure: failure) { Task { await phone.sync() } }
                }
            }
            Section {
                area(.calendar, "Calendar", "calendar")
                area(.reminders, "Reminders", "checklist")
                area(.alarms, "Alarms and timers", "alarm")
                area(.shortcuts, "Shortcuts", "square.2.layers.3d")
            } header: {
                Text("Share with your Bots")
            } footer: {
                Text("Your Bots see a copy on your gateway: events from a week back to two months ahead, open reminders, and the alarms Neo set. Turning one off removes its copy.")
            }
            Section {
                Toggle(isOn: Binding(get: { phone.sharing.autoAdd }, set: { on in Task { await phone.setAutoAdd(on) } })) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Add without asking")
                        Text("New events, reminders, alarms and timers. Neo tells you each time.")
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                }
                .disabled(!phone.sharing.sharesAnything)
            } footer: {
                Text("Changing or deleting something, and running a shortcut, always asks first.")
            }
            Section {
                Picker("Phone change alerts", selection: $phone.alertDetail) {
                    Text("Show details").tag(PhoneNotice.AlertDetail.show)
                    Text("Hide details").tag(PhoneNotice.AlertDetail.hide)
                }
            } footer: {
                Text("Hide details shows only “A Bot wants to change your phone · Open Neo to see it.” Approve and Decline work either way, and your iPhone's Show Previews setting still applies.")
            }
            if !phone.waiting.isEmpty {
                Section("Waiting for you") {
                    ForEach(phone.waiting) { change in
                        NeoPhoneChangeRow(change: change)
                    }
                }
            }
            if phone.sharing.shortcuts {
                shortcutsSection
            }
            if !phone.recent.isEmpty {
                Section("Recently") {
                    ForEach(Array(phone.recent.enumerated()), id: \.offset) { _, item in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.summary).font(.subheadline)
                            Text("\(Self.word(item.outcome)), \(item.at.formatted(.relative(presentation: .named)))")
                                .font(.footnote).foregroundStyle(.secondary)
                        }
                        .accessibilityElement(children: .combine)
                    }
                }
            }
        }
        .navigationTitle("Phone for your Bots")
        .navigationBarTitleDisplayMode(.inline)
        .task { await phone.sync() }
        .refreshable { await phone.sync() }
    }

    private func area(_ area: PhoneArea, _ title: String, _ symbol: String) -> some View {
        Toggle(isOn: Binding(get: { phone.sharing.allows(area) }, set: { on in Task { await phone.set(area, on) } })) {
            Label(title, systemImage: symbol)
        }
    }

    private var shortcutsSection: some View {
        Section {
            ForEach(phone.shortcuts) { shortcut in
                VStack(alignment: .leading, spacing: 2) {
                    Text(shortcut.name)
                    if let note = shortcut.note { Text(note).font(.footnote).foregroundStyle(.secondary) }
                }
            }
            .onDelete { offsets in Task { await phone.removeShortcuts(at: offsets) } }
            TextField("Shortcut name, as in the Shortcuts app", text: $newShortcut)
                .textInputAutocapitalization(.words)
                .autocorrectionDisabled()
            TextField("What it does, for your Bots (optional)", text: $newNote)
            Button("Add Shortcut") {
                let name = newShortcut
                let note = newNote
                newShortcut = ""
                newNote = ""
                Task { await phone.addShortcut(name, note: note) }
            }
            .disabled(newShortcut.trimmingCharacters(in: .whitespaces).isEmpty || phone.shortcuts.count >= NeoPhone.shortcutLimit)
        } header: {
            Text("Shortcuts Bots can run")
        } footer: {
            Text("Only these can run, and each run asks first. Running one opens the Shortcuts app.")
        }
    }

    private func openSettings() {
        if let url = URL(string: UIApplication.openSettingsURLString) { UIApplication.shared.open(url) }
    }

    static func word(_ outcome: PhoneOutcome.Result) -> String {
        switch outcome {
        case .applied: "Done"
        case .dismissed: "Declined"
        case .failed: "Didn't work"
        }
    }
}

/// One waiting change: what the Bot asked for, in the box's words, and the two answers.
struct NeoPhoneChangeRow: View {
    let change: PhoneChange

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(VisibleText.of(change.summary)).font(.subheadline)
            if let reason = change.reason {
                Text(VisibleText.of(reason)).font(.footnote).foregroundStyle(.secondary)
            }
            HStack {
                Button(change.kind == .runShortcut ? "Run" : "Approve") { Task { await NeoPhone.shared.approve(change.id) } }
                Spacer()
                Button("Decline", role: .destructive) { Task { await NeoPhone.shared.decline(change.id) } }
            }
            .buttonStyle(.borderless)
        }
    }
}

extension NeoPhone {
    /// The line under Settings' row.
    var summaryLine: String {
        guard sharing.sharesAnything else { return "Off" }
        let areas = PhoneArea.allCases.filter { sharing.allows($0) }.map(\.label)
        let waitingCount = waiting.count
        let base = ListFormatter.localizedString(byJoining: areas)
        return waitingCount == 0 ? base : "\(base). \(waitingCount) waiting"
    }
}

extension PhoneArea {
    var label: String {
        switch self {
        case .calendar: "Calendar"
        case .reminders: "Reminders"
        case .alarms: "Alarms"
        case .shortcuts: "Shortcuts"
        }
    }
}

extension View {
    /// The answer for a change a notification opened: shown over whatever screen is up.
    func neoPhoneApproval() -> some View {
        modifier(NeoPhoneApproval())
    }
}

private struct NeoPhoneApproval: ViewModifier {
    @State private var phone = NeoPhone.shared

    func body(content: Content) -> some View {
        let change = phone.presented
        content.alert(
            change?.kind == .runShortcut ? "Run this shortcut?" : "Make this change?",
            isPresented: Binding(get: { phone.presented != nil }, set: { if !$0 { phone.presented = nil } }),
            presenting: change
        ) { change in
            Button(change.kind == .runShortcut ? "Run" : "Approve") { Task { await phone.approve(change.id) } }
            Button("Decline", role: .destructive) { Task { await phone.decline(change.id) } }
            Button("Not Now", role: .cancel) {}
        } message: { change in
            Text([VisibleText.of(change.summary), change.reason.map { VisibleText.of($0) as String }].compactMap { $0 }.joined(separator: "\n\n"))
        }
    }
}
#endif

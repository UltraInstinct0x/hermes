import HermesKit
import SwiftUI

struct NeoRequestSources: View {
    let workspace: BotWorkspace
    @Binding var openedSource: LedgerSource.ID?

    var body: some View {
        if !workspace.ledgerSources.isEmpty { requestSources }
    }

    private var requestSources: some View {
        Section {
            ForEach(workspace.ledgerSources.filter { $0.state != .live }) { source in
                requestSourceRow(source)
            }
            let connected = workspace.ledgerSources.filter { $0.state == .live }
            if !connected.isEmpty {
                DisclosureGroup {
                    ForEach(connected) { requestSourceRow($0) }
                } label: {
                    Label("\(connected.count) connected", systemImage: "checkmark.circle")
                        .foregroundStyle(Theme.secondaryText)
                }
                .accessibilityIdentifier("setup.connectedSources")
            }
        } header: {
            Text("Request Sources")
        } footer: {
            Text("Where Needs You checks for requests. Expand connected sources for details.")
        }
    }

    fileprivate static func status(for source: LedgerSource, workspace: BotWorkspace) -> SetupStatus {
        var status = source.setupStatus
        // Only use a local Bot's name when the gateway identity matches. A profile name alone
        // isn't enough to identify a Bot in a federated ledger.
        let local = workspace.app?.workspaces.values.first { $0.id.uuidString == source.gatewayID }
        status.title = source.profileID.flatMap { local?.roster?.bot(named: $0)?.title }
            ?? local?.bot.name ?? String(localized: "Request source")
        switch source.state {
        case .live: status.detail = String(localized: "Connected")
        case .offline: status.detail = String(localized: "Offline. Requests may be missing.")
        case .error: status.detail = String(localized: "Couldn't check requests.")
        case .notAuthorized: status.detail = String(localized: "Sign in to check requests.")
        case .unsupported:
            status.detail = nil
            status.fallback = String(localized: "Open chats still show their requests.")
        }
        return status
    }

    private func requestSourceRow(_ source: LedgerSource) -> some View {
        let status = Self.status(for: source, workspace: workspace)
        return Button {
            openedSource = source.id
        } label: {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text(status.title).foregroundStyle(Theme.primaryText)
                    Text(source.profileID.map { "\(source.gatewayID) · \($0)" } ?? source.gatewayID)
                        .font(.caption).foregroundStyle(Theme.secondaryText)
                        .fixedSize(horizontal: false, vertical: true)
                    if source.state != .live { SetupStateLabel(state: status.state) }
                }
                Spacer(minLength: 8)
                Image(systemName: "chevron.forward")
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(Theme.tertiaryText)
                    .accessibilityHidden(true)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(.isLink)
        .accessibilityIdentifier("setup.source.\(source.gatewayID).\(source.profileID ?? "")")
    }
}

struct NeoRequestSourcePage: View {
    let workspace: BotWorkspace
    let id: LedgerSource.ID

    var body: some View {
        let status = workspace.ledgerSources.first { $0.id == id }.map { NeoRequestSources.status(for: $0, workspace: workspace) }
            ?? SetupStatus.unknown(id: "missing-source", title: String(localized: "Request source"),
                                   reason: String(localized: "This source is no longer listed. Check again to update coverage."))
        return Form {
            SetupSection(status, showsTitle: false, check: { await workspace.setup.check() })
            Section("Source Details") {
                LabeledContent("Gateway", value: id.gatewayID)
                if let profile = id.profileID { LabeledContent("Profile", value: profile) }
            }
            .textSelection(.enabled)
        }
        .formStyle(.grouped)
        .navigationTitle(status.title)
    }
}

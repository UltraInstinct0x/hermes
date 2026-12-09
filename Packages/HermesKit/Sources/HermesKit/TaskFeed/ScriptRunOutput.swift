import Foundation

/// A script-only run as the runs route lists it (`docs/neo-tasks.md` §4a): a routine with `no_agent`,
/// or an agent routine whose script gate kept the agent asleep, runs without a session. Hermes keeps
/// one output doc per fire (`cron/output/<job>/<time>.md`) and lists it beside the sessions in
/// `GET /api/cron/jobs/{id}/runs` as a row in session shape: `source: cron_output`, an id
/// `cron_output:<job>:<stem>` (or `:latest`, `:exec:<n>` for a fire that left no doc), no profile and
/// no error (`hermes_cli/web_routers/cron.py` `_cron_output_run_row`, `_reconcile_cron_runs` at the
/// pinned `eb729a56`). There is no session to open, and the runs route gives only the row's
/// `preview`, the doc's first 180 characters with whitespace collapsed, `# Cron Job` header first; the
/// whole doc is read on its own (`ScriptRunDoc`). A fire's status, when Hermes knows it, is only in the title (`FAILED · <error>`,
/// `_execution_status_title`), as Hermes Desktop reads it back (`outputRunStatus`).
public struct ScriptRunOutput: Hashable, Sendable {
    /// What the script printed, as far as the preview reaches, without the doc's header. Nil when
    /// it printed nothing worth showing: a silent fire, or a row with no preview.
    public var text: String?
    /// The fire failed (or was cancelled or missed), with Hermes's reason.
    public var failed: Bool
    public var reason: String?

    /// The output of a runs row, or nil when the row is a session (an agent run).
    public init?(json: JSONValue) {
        let id = json["id"]?.stringValue ?? ""
        guard json["source"]?.stringValue == "cron_output" || json["kind"]?.stringValue == "output"
                || id.hasPrefix("cron_output:") else { return nil }
        let verdict = Self.verdict(title: json["title"]?.stringValue)
        failed = verdict?.failed ?? false
        reason = verdict?.reason.flatMap { $0.isEmpty ? nil : $0 }
        text = Self.body(of: json["preview"]?.stringValue ?? json["output"]?.stringValue)
    }

    /// The statuses Hermes writes into a title, and whether each is a failure (Desktop's `OUTPUT_CHIP`).
    private static let statuses: [String: Bool] = [
        "FAILED": true, "ERROR": true, "MISSED": true, "DELIVERY FAILED": true,
        "CANCELLED": false, "COMPLETED": false, "OK": false, "SUCCEEDED": false,
    ]

    /// `<STATUS> · <reason>`, or nil for a title that names no status (a doc's own preview).
    static func verdict(title: String?) -> (failed: Bool, reason: String?)? {
        guard let title, let match = title.wholeMatch(of: /([A-Za-z][A-Za-z ]*) · ([\s\S]*)/) else { return nil }
        guard let failed = statuses[String(match.1).trimmingCharacters(in: .whitespaces).uppercased()] else { return nil }
        return (failed, String(match.2).trimmingCharacters(in: .whitespacesAndNewlines))
    }

    /// The preview without the header `_job_doc_header` writes (`# Cron Job: <name>`, then Job ID,
    /// Run Time and Mode, collapsed onto one line) and the `---` under it. Nil for a silent fire
    /// (`**Status:** silent (…)`, what `_run_no_agent_job` writes when the script said nothing or
    /// `wakeAgent=false`) and for the agent-skipped note of a gated script, which, like an empty
    /// agent run, said nothing.
    static func body(of preview: String?) -> String? {
        guard var text = preview?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty else { return nil }
        if text.hasPrefix("# Cron Job:") {
            let fields = /^# Cron Job: .*? \*\*Job ID:\*\* \S+ \*\*Run Time:\*\* \S+ \S+(?: \*\*Mode:\*\* (?:no_agent \(script\)|monitor))?/
            if let header = text.firstMatch(of: fields) {
                text = String(text[header.range.upperBound...])
            } else {
                // Cut inside the header: nothing of the output is in the preview.
                return nil
            }
            text = text.trimmingCharacters(in: .whitespaces)
            if text.hasPrefix("---") { text = String(text.dropFirst(3)).trimmingCharacters(in: .whitespaces) }
        }
        if text.hasPrefix("**Status:** silent") || text.hasPrefix("Script gate returned `wakeAgent=false`") { return nil }
        return text.isEmpty ? nil : text
    }
}

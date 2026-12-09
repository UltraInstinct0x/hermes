import Foundation

/// A script-only run's whole output (`docs/neo-tasks.md` §4a). The runs route lists 180 characters of
/// each doc (`ScriptRunOutput`), and no cron route serves one by id at the pinned `eb729a56`. The doc
/// is a file under the routine's profile home, `<home>/cron/output/<job>/<%Y-%m-%d_%H-%M-%S>.md`
/// (`cron/jobs.py` `save_job_output`, `_job_output_dir`), which the dashboard's own file preview
/// reads (`GET /api/fs/read-text`, `hermes_cli/web_routers/files.py`), as the Inspector reads any
/// gateway file. The route keeps its rules: no sensitive names or credential folders, a locked
/// deployment only under its files root (403 "Path is outside the managed read boundary"), an SSH
/// profile on its own machine, 64 MB at most, the first 512 KB returned (`truncated`). The home
/// comes from the routine itself (`GET /api/cron/jobs/{id}`'s `hermes_home`, `_annotate_cron_job`),
/// never guessed. A refusal, a missing doc or a binary file leaves the run on its preview.
public enum ScriptRunDoc {
    /// The most of a doc the Output card draws; the rest is cut at a line, and the card says so.
    public static let shownCharacters = 20_000

    /// What the card shows of a doc.
    public struct Shown: Hashable, Sendable {
        public var text: String
        /// Hermes returned only the start of the file, or the card cut it.
        public var isCut: Bool

        public init(text: String, isCut: Bool) {
            self.text = text
            self.isCut = isCut
        }
    }

    /// The doc's path for a runs-list id `cron_output:<job>:<stem>` under a profile home, or nil when the
    /// id names no doc (`:latest`, `:exec:<n>`) or anything in it could leave the job's output folder.
    /// The stem is the time `save_job_output` writes; the job id one path component, as
    /// `_job_output_dir` accepts.
    public static func path(outputID: String, hermesHome: String) -> String? {
        guard let match = outputID.wholeMatch(of: /cron_output:([A-Za-z0-9_.\-]+):(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})/)
        else { return nil }
        let job = String(match.1)
        guard job != ".", job != "..", !job.hasPrefix(".") else { return nil }
        var home = hermesHome.trimmingCharacters(in: .whitespacesAndNewlines)
        guard home.hasPrefix("/"), !home.contains("\0"),
              !home.split(separator: "/").contains(where: { $0 == ".." || $0 == "." }) else { return nil }
        while home.count > 1, home.hasSuffix("/") { home.removeLast() }
        return "\(home == "/" ? "" : home)/cron/output/\(job)/\(match.2).md"
    }

    /// What the script printed, from the doc `_run_no_agent_job` (or the monitor runner) wrote: without
    /// the `# Cron Job` header and the `---` under it. Nil for a silent fire, one with no change, and
    /// the note a gated script leaves, which said nothing, as `ScriptRunOutput.body` reads the preview.
    public static func output(of doc: String) -> String? {
        var lines = doc.replacingOccurrences(of: "\r\n", with: "\n").components(separatedBy: "\n")[...]
        if lines.first?.hasPrefix("# Cron Job:") == true {
            let header = ["# Cron Job:", "**Job ID:**", "**Run Time:**", "**Mode:**"]
            while let line = lines.first,
                  line.trimmingCharacters(in: .whitespaces).isEmpty || header.contains(where: line.hasPrefix) {
                lines = lines.dropFirst()
            }
            if lines.first?.trimmingCharacters(in: .whitespaces) == "---" { lines = lines.dropFirst() }
        }
        let text = lines.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        let quiet = ["**Status:** silent", "**Status:** no_change", "Script gate returned `wakeAgent=false`"]
        guard !text.isEmpty, !quiet.contains(where: text.hasPrefix) else { return nil }
        return text
    }

    /// The card's text from a read file: its output, at most `shownCharacters`, cut at the last line
    /// that fits. Nil for a binary file or a doc with nothing to show.
    public static func shown(_ file: WorkspaceText) -> Shown? {
        guard !file.binary, let output = output(of: file.text) else { return nil }
        guard output.count > shownCharacters else { return Shown(text: output, isCut: file.truncated) }
        let head = output.prefix(shownCharacters)
        let cut = head.lastIndex(of: "\n").map { head[..<$0] } ?? head
        return Shown(text: String(cut), isCut: true)
    }
}

extension BackendClient {
    /// The profile home a routine keeps its files under (`GET /api/cron/jobs/{id}`'s `hermes_home`);
    /// nil when Hermes doesn't say.
    public func cronJobHome(jobID: String, profile: String?) async throws -> String? {
        var query: [URLQueryItem] = []
        if let profile, !profile.isEmpty { query.append(URLQueryItem(name: "profile", value: profile)) }
        let job = try await rest("api/cron/jobs/\(Self.escape(jobID))", query: query)
        return job["hermes_home"]?.stringValue.flatMap { $0.isEmpty ? nil : $0 }
    }

    /// A script-only run's whole output (`ScriptRunDoc`), or nil when its id names no doc, Hermes
    /// doesn't say where the routine keeps its files, or the doc has nothing to show. Throws what the
    /// reads throw (a refusal, a missing doc).
    public func scriptRunDoc(outputID: String, jobID: String, profile: String?) async throws -> ScriptRunDoc.Shown? {
        // Nothing to read for an id that names no doc, or another routine's: no call at all.
        guard outputID.hasPrefix("cron_output:\(jobID):"), ScriptRunDoc.path(outputID: outputID, hermesHome: "/") != nil,
              let home = try await cronJobHome(jobID: jobID, profile: profile),
              let path = ScriptRunDoc.path(outputID: outputID, hermesHome: home) else { return nil }
        return ScriptRunDoc.shown(try await readText(path, profile: profile))
    }
}

import Foundation
import Testing
@testable import HermesKit

/// A card description written with upper-case section lines, as Board cards are (2026-12-16).
struct BoardCardTextTests {
    private let body = """
    OBJECTIVE
    Prove on the Box that capture never disturbs work.

    PRECONDITIONS (check first, do not fix yourself)
    - The PR is merged.
    - If not: kanban_block(kind="needs_input").

    SPEC docs/neo-autonomy.md (v5.3) §3
    INPUT YOU MUST READ FIRST The stall table on the acceptance card.
    EXPERIENCE LINEAGE (added 2026-12-16; spec docs/x.md). This adds to the card above.
    PR #124 is open and OK to merge.
    """

    @Test func upperCaseLinesBecomeSectionsWithNotesAndInlineText() {
        let sections = BoardCardText.sections(body)
        #expect(sections.map(\.heading) == ["Objective", "Preconditions", "Spec", "Input you must read first", "Experience lineage"])
        #expect(sections[0].text == "Prove on the Box that capture never disturbs work.")
        #expect(sections[1].note == "check first, do not fix yourself")
        #expect(sections[1].text.hasPrefix("- The PR is merged."))
        #expect(sections[2].text == "docs/neo-autonomy.md (v5.3) §3")
        #expect(sections[3].text == "The stall table on the acceptance card.")
        #expect(sections[4].note == "added 2026-12-16; spec docs/x.md")
        // A line that only starts with a short code stays text of the section above.
        #expect(sections[4].text == "This adds to the card above.\nPR #124 is open and OK to merge.")
    }

    @Test func theLeadIsTheObjectiveElseTheFirstText() {
        #expect(BoardCardText.lead(body) == "Prove on the Box that capture never disturbs work.")
        #expect(BoardCardText.lead("Just a plain note.\nSecond line.") == "Just a plain note.\nSecond line.")
        #expect(!BoardCardText.hasMore("Just a plain note."))
        #expect(BoardCardText.hasMore(body))
        #expect(BoardCardText.lead("") == nil)
    }

    @Test func markdownKeepsEveryWordAndBoldsTheHeadings() {
        let markdown = BoardCardText.markdown(body)
        #expect(markdown.hasPrefix("**Objective**\nProve on the Box"))
        #expect(markdown.contains("**Preconditions** · _check first, do not fix yourself_\n- The PR is merged."))
        for word in ["kanban_block", "§3", "stall table", "OK to merge"] { #expect(markdown.contains(word)) }
    }

    @Test func aDetailFindsThePullRequestItsWorkerPublished() throws {
        let detail = try #require(BoardCardDetail(json: JSONValue.parse("""
        {"task": {"id": "t_1", "title": "x", "status": "review"}, "events": [],
         "runs": [{"id": 1, "status": "done", "metadata": {"pr_url": "https://github.com/o/r/pull/7"}},
                  {"id": 2, "status": "done", "metadata": "{\\"changed_files\\": []}"}]}
        """)!))
        #expect(detail.publishedPR?.absoluteString == "https://github.com/o/r/pull/7")
        let none = try #require(BoardCardDetail(json: JSONValue.parse(#"{"task": {"id": "t_2", "title": "x", "status": "review"}, "events": [], "runs": []}"#)!))
        #expect(none.publishedPR == nil)
    }
}

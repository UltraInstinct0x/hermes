import CoreGraphics

/// Where Needs You's focus line sits and what it opens (`docs/neo-requests.md`, Needs You, Focus
/// line). A card or detail opens once its top scrolls up past the line and stays open behind it;
/// ahead of the line it stays compact. Things close only out of sight: below the visible area as the
/// person scrolls back up, or above it once the scroll stops, with the scroll moved by what closed,
/// so opening and closing never move what the person is reading.
public enum FocusLine {
    /// How far down the visible area the line sits, between the header and the Composer.
    public static let fraction: CGFloat = 0.4
    /// Scrolling slower than this, in points a second, lets the focus move before the scroll stops.
    public static let slowSpeed: CGFloat = 400

    /// The line in the scroll view's coordinates. At the end of the content, or when it all fits,
    /// the line drops to the bottom of the visible area so the last cards open too.
    public static func line(
        containerHeight: CGFloat,
        topInset: CGFloat,
        bottomInset: CGFloat,
        distanceToEnd: CGFloat
    ) -> CGFloat {
        let top = max(0, topInset)
        let bottom = max(top, containerHeight - max(0, bottomInset))
        if distanceToEnd <= 1 { return bottom }
        return top + (bottom - top) * fraction
    }

    /// Whether a card or detail is open after the focus settles.
    /// - Parameters:
    ///   - open: whether it's open now, by the line or by a tap.
    ///   - wasReached: whether its top was above the line at the last settle; nil the first time.
    ///   - top: its top, in the scroll view's coordinates.
    ///   - collapseBelow: true when the person scrolled back up since the last settle.
    public static func isOpen(
        _ open: Bool,
        wasReached: Bool?,
        top: CGFloat,
        line: CGFloat,
        collapseBelow: Bool
    ) -> Bool {
        let reached = top <= line
        if reached { return wasReached == false ? true : open }
        return collapseBelow || wasReached == nil ? false : open
    }

    /// Whether a settle closes what's below the line: only after the person scrolled back up, never
    /// at the end of the content, where content closing would pull the scroll back.
    public static func scrolledUp(from settled: CGFloat?, to offset: CGFloat, distanceToEnd: CGFloat) -> Bool {
        guard let settled else { return true }
        return offset < settled && distanceToEnd > 1
    }

    /// Whether a card or detail below the line closes as the person scrolls back up: only once it's
    /// out of sight below the visible area, so closing never moves anything they can see.
    public static func collapses(top: CGFloat, visibleBottom: CGFloat, scrolledUp: Bool) -> Bool {
        scrolledUp && top > visibleBottom
    }

    /// Whether an open card or detail closes because it scrolled out of sight above the visible
    /// area: its bottom is above the top, under the header. Done once the scroll stops, with the
    /// scroll moved by the height that closed.
    public static func collapsesAbove(bottom: CGFloat, visibleTop: CGFloat) -> Bool {
        bottom < visibleTop
    }

    /// Where to scroll after content above the visible area closed, so what's visible stays put.
    public static func offsetAfterClosingAbove(offset: CGFloat, heightBefore: CGFloat, heightAfter: CGFloat) -> CGFloat {
        max(0, offset - max(0, heightBefore - heightAfter))
    }

    /// Whether the scroll is slow enough for the focus to move while it's still going.
    public static func isSlow(speed: CGFloat) -> Bool {
        abs(speed) < slowSpeed
    }
}

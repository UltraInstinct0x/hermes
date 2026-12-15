import CoreGraphics

/// Where Needs You's focus line sits and what it opens (`docs/neo-requests.md`, Needs You, Focus
/// line). A card or detail opens once its top scrolls up past the line and stays open behind it;
/// ahead of the line it stays compact. Things only ever close below the line, so opening and closing
/// never move what the person is reading.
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

    /// Whether the scroll is slow enough for the focus to move while it's still going.
    public static func isSlow(speed: CGFloat) -> Bool {
        abs(speed) < slowSpeed
    }
}

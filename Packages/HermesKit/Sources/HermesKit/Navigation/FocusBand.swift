import CoreGraphics

/// Which cards in a scrolling list are in focus: the ones a band across the middle of the view
/// passes through (`docs/neo-requests.md`, Needs You, Focus band). Needs You opens their details
/// and keeps the rest compact.
public enum FocusBand {
    /// The band's top and bottom, as fractions of the visible height: a little above the middle,
    /// where the eye rests while reading down.
    public static let top: CGFloat = 0.3
    public static let bottom: CGFloat = 0.55

    /// The cards in focus, from each card's frame in the scroll view's visible coordinates.
    ///
    /// The card the band covers most is in focus, with the cards beside it in the same grid row.
    /// A card already in focus keeps it while it still covers at least half as much of the band as
    /// the best one, so a card opening or closing near the edge of the band doesn't hand focus
    /// back and forth. When nothing crosses the band (a short list), the visible card nearest it
    /// is in focus.
    public static func focused<ID: Hashable>(frames: [ID: CGRect], visibleHeight: CGFloat, current: Set<ID> = []) -> Set<ID> {
        guard visibleHeight > 0 else { return [] }
        let bandTop = visibleHeight * top, bandBottom = visibleHeight * bottom
        let visible = frames.filter { $0.value.maxY > 0 && $0.value.minY < visibleHeight }
        func overlap(_ frame: CGRect) -> CGFloat { max(0, min(frame.maxY, bandBottom) - max(frame.minY, bandTop)) }
        func distance(_ frame: CGRect) -> CGFloat {
            frame.maxY < bandTop ? bandTop - frame.maxY : frame.minY > bandBottom ? frame.minY - bandBottom : 0
        }
        let best = visible.max { lhs, rhs in
            let left = overlap(lhs.value), right = overlap(rhs.value)
            if left != right { return left < right }
            let leftDistance = distance(lhs.value), rightDistance = distance(rhs.value)
            if leftDistance != rightDistance { return leftDistance > rightDistance }
            return lhs.value.minX > rhs.value.minX
        }
        guard let best else { return [] }
        let bestOverlap = overlap(best.value)
        let kept = current.filter { id in
            guard let frame = visible[id] else { return false }
            return bestOverlap > 0 && overlap(frame) * 2 >= bestOverlap
        }
        let anchor = kept.compactMap { visible[$0] }.first ?? best.value
        return Set(visible.filter { abs($0.value.minY - anchor.minY) < 1 }.keys)
    }
}

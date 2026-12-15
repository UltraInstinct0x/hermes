import CoreGraphics

/// Rows of equal columns at least `minimumWidth` wide, each row as tall as its tallest card
/// (`docs/neo-requests.md`, Needs You, Using the screen). Every card stays laid out, so a card
/// scrolling out of view keeps its state and never comes back at another height.
public struct CardGrid: Sendable {
    public var minimumWidth: CGFloat
    public var spacing: CGFloat

    public init(minimumWidth: CGFloat, spacing: CGFloat) {
        self.minimumWidth = minimumWidth
        self.spacing = spacing
    }

    public func columns(width: CGFloat) -> Int {
        guard width.isFinite, width > 0 else { return 1 }
        return max(1, Int(((width + spacing) / (minimumWidth + spacing)).rounded(.down)))
    }

    /// Each card's frame and the grid's size at `width`; `height` measures a card at a column's width.
    public func frames(width: CGFloat, count: Int, height: (Int, CGFloat) -> CGFloat) -> (frames: [CGRect], size: CGSize) {
        let width = width.isFinite && width > 0 ? width : minimumWidth
        let columns = columns(width: width)
        let column = max(0, (width - spacing * CGFloat(columns - 1)) / CGFloat(columns))
        var frames: [CGRect] = []
        var y: CGFloat = 0
        for rowStart in stride(from: 0, to: count, by: columns) {
            let row = rowStart..<min(count, rowStart + columns)
            let heights = row.map { height($0, column) }
            let rowHeight = heights.max() ?? 0
            for (offset, cardHeight) in heights.enumerated() {
                frames.append(CGRect(x: CGFloat(offset) * (column + spacing), y: y, width: column, height: cardHeight))
            }
            y += rowHeight + spacing
        }
        return (frames, CGSize(width: width, height: max(0, y - (count > 0 ? spacing : 0))))
    }
}

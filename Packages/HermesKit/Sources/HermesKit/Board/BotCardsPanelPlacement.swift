import CoreGraphics

/// Where a Bot Chat's open card list lies over its pill (`docs/bots-groups-skills.md` §1.4).
///
/// The pill hugs its line of counts ("1 stopped" is about 120 pt), so a panel as wide as the pill
/// wrapped every title one word a line and cut its badge to "Sto…" (2026-12-09). The panel takes
/// the width it's designed for (at most 382 pt, the column at the largest sizes) whatever the pill's,
/// kept 16 pt inside the layer and centred on the pill where it fits.
public enum BotCardsPanelPlacement {
    public static let maxWidth: CGFloat = 382
    public static let margin: CGFloat = 16

    /// The panel's width and its leading offset in the layer, both in points.
    public static func place(pill: CGRect, layer: CGRect, isLarge: Bool) -> (leading: CGFloat, width: CGFloat) {
        let room = max(0, layer.width - 2 * margin)
        let width = isLarge ? room : min(maxWidth, room)
        let centred = pill.midX - layer.minX - width / 2
        let leading = min(max(margin, centred), max(margin, layer.width - margin - width))
        return (leading, width)
    }
}

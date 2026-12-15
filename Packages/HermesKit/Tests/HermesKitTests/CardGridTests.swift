import CoreGraphics
import HermesKit
import Testing

struct CardGridTests {
    let grid = CardGrid(minimumWidth: 340, spacing: 12)

    @Test func columnsFitTheWidth() {
        #expect(grid.columns(width: 390) == 1)
        #expect(grid.columns(width: 692) == 2)
        #expect(grid.columns(width: 1080) == 3)
        #expect(grid.columns(width: .infinity) == 1)
    }

    @Test func eachRowIsAsTallAsItsTallestCard() {
        let heights: [CGFloat] = [100, 300, 50, 80]
        let layout = grid.frames(width: 692, count: 4) { index, _ in heights[index] }
        #expect(layout.frames.map(\.minY) == [0, 0, 312, 312])
        #expect(layout.frames.map(\.minX) == [0, 352, 0, 352])
        #expect(layout.frames.allSatisfy { $0.width == 340 })
        #expect(layout.size == CGSize(width: 692, height: 392))
    }

    @Test func anEmptyGridHasNoHeight() {
        #expect(grid.frames(width: 692, count: 0) { _, _ in 0 }.size.height == 0)
    }
}

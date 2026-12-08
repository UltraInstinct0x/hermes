import Foundation

public enum APNsEnvironment: String, Sendable {
    case development, production

    public static let current: Self = {
        #if targetEnvironment(simulator)
        let isSimulator = true
        #else
        let isSimulator = false
        #endif
        return Self(
            entitlement: Bundle.main.object(forInfoDictionaryKey: "HermesAPNsEnvironment") as? String,
            isSimulator: isSimulator
        )
    }()

    public init(entitlement: String?, isSimulator: Bool = false) {
        self = isSimulator ? .development : (entitlement.flatMap(Self.init(rawValue:)) ?? .production)
    }

    public var boxValue: String { self == .development ? "sandbox" : "production" }
}

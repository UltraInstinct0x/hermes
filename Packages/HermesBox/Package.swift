// swift-tools-version: 6.2
import PackageDescription

// Hermes Neo: the box half of the app, ported from the owner's Hermes Bot app (hermes-bot-app, ios/Packages/HermesKit).
// Pairing with the box BFF, the device bearer, "Calls from your bots" (PushKit VoIP registration, the ring decision
// and coordinator for CallKit) and the call client of the box's call hub. Its own package so it never collides with
// upstream's HermesKit (both have a `PairingLink`, a `HermesKit` module and more); the app glue lives in App/Calls.
let package = Package(
    name: "HermesBox",
    platforms: [.iOS("26.0"), .macOS("26.0")],
    products: [
        .library(name: "HermesBox", targets: ["HermesBox"]),
    ],
    dependencies: [
        // Hermes Neo: the Live Activity attributes the box pushes (shared with the widget extension).
        .package(path: "../HermesActivityKit"),
        // Hermes Neo: the sealing a phone change's notification uses (`PushDeviceKey`, `PushEnvelope`, `VisibleText`),
        // the same as upstream's sealed notices. Only `HermesPush` is linked, never upstream's `HermesKit` module.
        .package(path: "../HermesKit"),
    ],
    targets: [
        .target(name: "HermesBox", dependencies: [
            .product(name: "HermesActivityKit", package: "HermesActivityKit"),
            .product(name: "HermesPush", package: "HermesKit"),
        ]),
        .testTarget(
            name: "HermesBoxTests",
            dependencies: [
                "HermesBox", .product(name: "HermesActivityKit", package: "HermesActivityKit"),
                .product(name: "HermesPush", package: "HermesKit"),
            ],
            resources: [.copy("Fixtures")]
        ),
    ],
    swiftLanguageModes: [.v6]
)

// swift-tools-version:5.10
import PackageDescription

let package = Package(
    name: "Palantiri",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "Palantiri", targets: ["PalantiriApp"]),
        .executable(name: "palantiri-icon", targets: ["palantiri-icon"]),
    ],
    targets: [
        .target(name: "PalantiriOrb"),
        .target(name: "PalantiriCore"),
        .target(name: "PalantiriSystem", dependencies: ["PalantiriCore"]),
        .target(name: "PalantiriClient", dependencies: ["PalantiriCore"]),
        .executableTarget(
            name: "PalantiriApp",
            dependencies: ["PalantiriCore", "PalantiriSystem", "PalantiriClient", "PalantiriOrb"]
        ),
        .executableTarget(name: "palantiri-icon", dependencies: ["PalantiriOrb"]),
        .testTarget(name: "PalantiriCoreTests", dependencies: ["PalantiriCore"]),
    ]
)

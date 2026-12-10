// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "LifeLogBar",
    platforms: [.macOS(.v15)],
    products: [.executable(name: "LifeLogBar", targets: ["LifeLogBar"])],
    targets: [
        .executableTarget(name: "LifeLogBar"),
        .testTarget(name: "LifeLogBarTests", dependencies: ["LifeLogBar"])
    ]
)

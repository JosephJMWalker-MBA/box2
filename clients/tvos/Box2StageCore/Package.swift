// swift-tools-version:5.9
// Box2StageCore: the stage-screen protocol rules shared by the tvOS app, with no UIKit, so they compile and
// are tested on Linux too. box2-stage-probe runs the same code against the real Python server.
import PackageDescription

let package = Package(
    name: "Box2StageCore",
    platforms: [.tvOS(.v16), .iOS(.v16), .macOS(.v13)],
    products: [
        .library(name: "Box2StageCore", targets: ["Box2StageCore"]),
    ],
    targets: [
        .target(name: "Box2StageCore"),
        .executableTarget(name: "box2-stage-probe", dependencies: ["Box2StageCore"]),
        .testTarget(name: "Box2StageCoreTests", dependencies: ["Box2StageCore"]),
    ]
)

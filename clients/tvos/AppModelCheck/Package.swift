// swift-tools-version:5.9
// Type-checks the Apple TV app's model code (StageModel, PairingModel: symlinked from ../Box2Stage) against
// Box2StageCore on Linux, with small stand-ins for the Apple-only APIs it uses. It does not build the app:
// the views need SwiftUI, which only Xcode has. Run: swift build --package-path clients/tvos/AppModelCheck
import PackageDescription

let package = Package(
    name: "AppModelCheck",
    dependencies: [.package(path: "../Box2StageCore")],
    targets: [
        .target(name: "UIKit"),
        .target(name: "Combine"),
        .target(name: "Box2StageAppCheck", dependencies: [
            "UIKit", "Combine", .product(name: "Box2StageCore", package: "Box2StageCore"),
        ]),
    ]
)

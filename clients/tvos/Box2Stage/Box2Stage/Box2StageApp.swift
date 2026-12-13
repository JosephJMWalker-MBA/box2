// Box2 Stage: a full-screen stage display for the performer. It shows the picture the Box2 broadcast
// computer sends, or black. Nothing else is drawn except a small connection dot in the corner.

import SwiftUI
import UIKit

@main
struct Box2StageApp: App {
    @StateObject private var model = StageModel()

    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(model)
                .onAppear { UIApplication.shared.isIdleTimerDisabled = true }
        }
    }
}

struct RootView: View {
    @EnvironmentObject private var model: StageModel
    @Environment(\.scenePhase) private var phase
    @AppStorage("server") private var server = ""
    @State private var setup = false

    var body: some View {
        Group {
            if setup || URL(string: server) == nil || KeyStore.load() == nil {
                SetupView(done: { setup = false; connect() })
            } else {
                StageView(openSetup: { model.stop(); setup = true })
            }
        }
        .onAppear(perform: connect)
        .onChange(of: phase) { p in
            if p == .active { connect() } else { model.stop() }
        }
    }

    private func connect() {
        guard !setup, let url = URL(string: server), let key = KeyStore.load() else { return }
        model.start(server: url, key: key)
    }
}

struct StageView: View {
    @EnvironmentObject private var model: StageModel
    let openSetup: () -> Void
    @State private var armed = Date.distantPast

    var body: some View {
        ZStack(alignment: .bottomTrailing) {
            Color.black.ignoresSafeArea()
            if let image = model.image {
                Image(uiImage: image)
                    .resizable()
                    .aspectRatio(contentMode: .fit)
                    .ignoresSafeArea()
            }
            // Green: connected. Orange: the key was refused (revoked): pair again. Red: no connection.
            Circle()
                .fill(model.connected ? Color(red: 0.1, green: 0.6, blue: 0.2)
                      : model.refused ? Color(red: 0.8, green: 0.45, blue: 0.0) : Color(red: 0.6, green: 0.1, blue: 0.1))
                .frame(width: 10, height: 10)
                .opacity(0.6)
                .padding(12)
                .accessibilityHidden(true)
        }
        .focusable(true)
        // Play/Pause twice within 2 seconds opens setup; one press does nothing, so a bumped remote
        // never covers the stage picture.
        .onPlayPauseCommand {
            if Date().timeIntervalSince(armed) < 2 { openSetup() } else { armed = Date() }
        }
    }
}

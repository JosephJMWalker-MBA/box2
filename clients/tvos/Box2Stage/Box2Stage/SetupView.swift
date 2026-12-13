// One-time setup: the Box2 server address, then pairing. The owner opens pairing in the Control Center
// (Stage screens), this screen shows a six-digit code, and the owner types it there; the key arrives by
// itself and is kept in this Apple TV's Keychain. A key issued by hand can still be typed instead.

import Box2StageCore
import SwiftUI

struct SetupView: View {
    @AppStorage("server") private var server = ""
    @State private var address = ""
    @State private var key = ""
    @State private var message = ""
    @State private var byHand = false
    @StateObject private var pairing = PairingModel()
    let done: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 28) {
            Text("Box2 stage screen").font(.title2)
            TextField("Server, for example http://192.168.1.20:8766", text: $address)
                .textContentType(.URL)
                .autocorrectionDisabled(true)
            switch pairing.phase {
            case .showing(let code, let left):
                VStack(alignment: .leading, spacing: 12) {
                    Text("Type this code in the Control Center, Stage screens:")
                    Text(code).font(.system(size: 120, weight: .bold, design: .monospaced))
                        .accessibilityLabel("Pairing code \(code)")
                    Text("Waiting for approval (\(left / 60 + 1) min left)").foregroundColor(.secondary)
                    Button("Cancel") { pairing.cancel() }
                }
            case .asking:
                Text("Asking the Box2 server...").foregroundColor(.secondary)
            default:
                HStack(spacing: 40) {
                    Button("Pair with the Control Center", action: pair)
                    Button(byHand ? "Hide key entry" : "Enter a key instead") { byHand.toggle() }
                }
                if byHand {
                    SecureField("Display key for this screen", text: $key)
                    Button("Connect with this key", action: saveTypedKey)
                }
                Button("Forget this screen", role: .destructive) {
                    KeyStore.delete()
                    server = ""
                    key = ""
                    message = "The key is removed from this Apple TV. Revoke it in the Control Center too."
                }
            }
            if case .failed(let why) = pairing.phase { Text(why).foregroundColor(.orange) }
            if !message.isEmpty { Text(message).foregroundColor(.secondary) }
        }
        .padding(80)
        .onAppear { address = server }
        .onDisappear { pairing.cancel() }
        .onChange(of: pairing.phase) { phase in
            if case .paired = phase { done() }
        }
    }

    private func checkedServer() -> URL? {
        guard let url = StageRules.serverAddress(address) else {
            message = "Enter the address as http://ADDRESS:PORT"
            return nil
        }
        return url
    }

    private func pair() {
        message = ""
        guard let url = checkedServer() else { return }
        server = url.absoluteString
        pairing.start(server: url, label: "Apple TV") { KeyStore.save($0) }
    }

    private func saveTypedKey() {
        guard let url = checkedServer() else { return }
        let k = key.trimmingCharacters(in: .whitespacesAndNewlines)
        guard k.count >= 16 else {
            message = "Enter the whole key"
            return
        }
        guard KeyStore.save(k) else {
            message = "The key could not be stored"
            return
        }
        server = url.absoluteString
        key = ""
        done()
    }
}

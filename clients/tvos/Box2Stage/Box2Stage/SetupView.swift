// One-time setup: the Box2 server address and this screen's display key. The owner issues the key on the
// Jetson with `python3 -m tools.programming.display_server endpoint add stage-tv --kind tvos`; the key is
// shown once there and typed here (an iPhone nearby offers its keyboard for tvOS text fields).

import SwiftUI

struct SetupView: View {
    @AppStorage("server") private var server = ""
    @State private var address = ""
    @State private var key = ""
    @State private var message = ""
    let done: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 28) {
            Text("Box2 stage screen").font(.title2)
            TextField("Server, for example http://192.168.1.20:8765", text: $address)
                .textContentType(.URL)
                .autocorrectionDisabled(true)
            SecureField("Display key for this screen", text: $key)
            HStack(spacing: 40) {
                Button("Connect", action: save)
                Button("Forget this screen", role: .destructive) {
                    KeyStore.delete()
                    server = ""
                    key = ""
                    message = "The key is removed from this Apple TV. Revoke it on the Jetson too."
                }
            }
            if !message.isEmpty { Text(message).foregroundColor(.secondary) }
        }
        .padding(80)
        .onAppear { address = server }
    }

    private func save() {
        guard let url = URL(string: address.trimmingCharacters(in: .whitespaces)),
              ["http", "https"].contains(url.scheme ?? ""), url.host != nil, url.path.isEmpty || url.path == "/" else {
            message = "Enter the address as http://ADDRESS:PORT"
            return
        }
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

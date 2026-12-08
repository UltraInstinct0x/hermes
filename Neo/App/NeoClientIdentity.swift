import HermesKit
import HermesPush
#if os(iOS)
import UIKit
#endif

extension GatewaySocket.ClientIdentity {
    static var hermesApp: Self {
        #if os(iOS)
        let label = UIDevice.current.userInterfaceIdiom == .pad ? "Neo on iPad" : "Neo on iPhone"
        return Self(id: PushShared.current.deviceID, label: label, kind: "ios")
        #else
        return Self(id: PushShared.current.deviceID, label: "Neo on Mac", kind: "macos")
        #endif
    }
}

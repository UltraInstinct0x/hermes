extension SessionPromptCall {
    fileprivate func routed(to profile: String?) -> Self {
        guard let profile, !profile.isEmpty else { return self }
        var call = self
        call.params["profile"] = .string(profile)
        return call
    }
}

extension SessionPrompts {
    public mutating func answer(_ id: String, result: JSONValue, sessionID: String, profile: String?) -> SessionPromptCall? {
        answer(id, result: result, sessionID: sessionID)?.routed(to: profile)
    }
}

extension NotificationAnswer {
    public static func approval(requestID: String, choice: ApprovalChoice, sessionID: String, profile: String?,
                                snapshot: JSONValue?) -> Self {
        approval(requestID: requestID, choice: choice, sessionID: sessionID, snapshot: snapshot).routed(to: profile)
    }

    public static func question(wanted: String, answer text: String, sessionID: String, profile: String?,
                                snapshot: JSONValue) -> Self {
        question(wanted: wanted, answer: text, sessionID: sessionID, snapshot: snapshot).routed(to: profile)
    }

    private func routed(to profile: String?) -> Self {
        guard case .prompt(let call) = self else { return self }
        return .prompt(call.routed(to: profile))
    }
}

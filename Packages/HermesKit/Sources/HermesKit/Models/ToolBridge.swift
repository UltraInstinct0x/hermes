import Foundation

/// Hermes's deferred-tool bridge (hermes-agent `tools/deferral.py`, `tools/tool_search_catalog.py`).
///
/// With tool search on, the model calls a deferred tool through `tool_call`
/// (`{"calls": [{"name": "neo_calendar", "arguments": {…}}]}`) and finds one with `tool_search` and
/// `tool_describe`. Hermes runs, streams and stores the result under the underlying tool's name, but the
/// stored assistant call keeps the literal `tool_call`. Everything that keys on a tool's name (a phone
/// change's step, a widget's card, the Library, terminal jobs, `message_agent`) reads the call through
/// `unwrap`, here in one place, so a bridged call is the tool it runs (`docs/chat.md` §2, Tools).
public enum ToolBridge {
    public static let callName = "tool_call"
    /// Lookups the model makes to find a deferred tool: not work of their own, never a step.
    public static let lookupNames: Set<String> = ["tool_search", "tool_describe"]

    public static func isLookup(_ name: String) -> Bool {
        lookupNames.contains(name)
    }

    /// The tool a `tool_call` runs and its arguments, as Hermes resolves a single call
    /// (`normalize_tool_call_entries`: `calls` as an array, one object or JSON text, or the older
    /// `{name, arguments}`). Nil for any other tool, an unreadable call, or a batch of several
    /// (Hermes runs a batch as one connector call; it keeps its own name).
    public static func unwrap(name: String, arguments: JSONValue?) -> (name: String, arguments: JSONValue?)? {
        guard name == callName, case .object(let fields)? = arguments else { return nil }
        var entries: [JSONValue]
        switch fields["calls"] {
        case .array(let list)?: entries = list
        case .object?: entries = [fields["calls"]!]
        case .string(let text)?:
            switch JSONValue.parse(text) {
            case .array(let list)?: entries = list
            case let object? where object.isObject: entries = [object]
            default: return nil
            }
        case nil, .null?: entries = [.object(fields)]
        default: return nil
        }
        guard entries.count == 1, case .object(let entry) = entries[0],
              let inner = entry["name"]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines),
              !inner.isEmpty, inner != callName, !isLookup(inner) else { return nil }
        var innerArguments = entry["arguments"]
        if case .string(let text)? = innerArguments {
            innerArguments = text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? .object([:]) : JSONValue.parse(text) ?? innerArguments
        } else if innerArguments == nil || innerArguments == .null {
            innerArguments = .object([:])
        }
        return (inner, innerArguments)
    }

    /// A live event's tool name: the tool a bridged call runs, and a lookup as Hermes's own `_`
    /// tools are, so the step list skips it (Hermes streams the underlying name; this keeps an
    /// older stream's `tool_call` right too).
    public static func liveName(_ name: String, arguments: JSONValue?) -> String {
        if isLookup(name) { return "_" + name }
        return unwrap(name: name, arguments: arguments)?.name ?? name
    }

    /// `unwrap` over JSON text, as a stored call carries its arguments.
    public static func unwrap(name: String, argumentsText: String) -> (name: String, arguments: String)? {
        guard name == callName, let inner = unwrap(name: name, arguments: JSONValue.parse(argumentsText)) else { return nil }
        return (inner.name, inner.arguments?.displayText ?? "{}")
    }
}

private extension JSONValue {
    var isObject: Bool {
        if case .object = self { true } else { false }
    }
}

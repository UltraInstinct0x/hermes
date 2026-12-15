import Foundation

public struct LibraryLinkMetadata: Equatable, Sendable {
    public let title: String?
    public let imageURL: URL?
    public let iconURL: URL?

    private static let tags = try! NSRegularExpression(
        pattern: #"<(?:!--[\s\S]*?(?:-->|\z)|(?:script|style)\b(?:"[^"]*"|'[^']*'|[^'"<>])*>[\s\S]*?(?:</(?:script|style)\s*>|\z)|/head\s*>|title\b[^>]*>([\s\S]*?)</title\s*>|(meta|link)\b(?:"[^"]*"|'[^']*'|[^'"<>])*>)"#,
        options: .caseInsensitive
    )
    private static let attributePattern = try! NSRegularExpression(
        pattern: #"([^\s=/<>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?"#
    )
    private static let entities = try! NSRegularExpression(pattern: #"&(#(?:[xX][0-9a-fA-F]+|[0-9]+)|[a-zA-Z]+);"#)

    public init(html: String, pageURL: URL) {
        var metadata: [String: String] = [:]
        var icons: [String: URL] = [:]
        var pageTitle: String?
        let source = html as NSString

        for match in Self.tags.matches(in: html, range: NSRange(location: 0, length: source.length)) {
            let tag = source.substring(with: match.range)
            if tag.lowercased().hasPrefix("</head") { break }
            if match.range(at: 1).location != NSNotFound {
                pageTitle = pageTitle ?? Self.cleaned(source.substring(with: match.range(at: 1)))
                continue
            }
            guard match.range(at: 2).location != NSNotFound else { continue }
            let name = source.substring(with: match.range(at: 2)).lowercased()
            let attributes = Self.readAttributes(tag.dropFirst(name.count + 1).dropLast())
            if name == "meta", let key = (attributes["property"] ?? attributes["name"])?.lowercased(),
               let value = attributes["content"], !value.isEmpty {
                if metadata[key] == nil { metadata[key] = value }
            } else if name == "link", let rel = attributes["rel"], let url = Self.webURL(attributes["href"], relativeTo: pageURL) {
                let roles = Set(rel.lowercased().split(whereSeparator: \.isWhitespace))
                for role in ["apple-touch-icon", "icon"] where roles.contains(Substring(role)) && icons[role] == nil {
                    icons[role] = url
                }
            }
        }

        title = metadata["og:title"] ?? metadata["twitter:title"] ?? pageTitle
        imageURL = ["og:image", "twitter:image"].lazy.compactMap { Self.webURL(metadata[$0], relativeTo: pageURL) }.first
        iconURL = icons["apple-touch-icon"] ?? icons["icon"]
    }

    private static func readAttributes(_ text: Substring) -> [String: String] {
        let text = String(text)
        let source = text as NSString
        var attributes: [String: String] = [:]
        for match in attributePattern.matches(in: text, range: NSRange(location: 0, length: source.length)) {
            let name = source.substring(with: match.range(at: 1)).lowercased()
            guard attributes[name] == nil,
                  let index = (2...4).first(where: { match.range(at: $0).location != NSNotFound }) else { continue }
            attributes[name] = cleaned(source.substring(with: match.range(at: index)))
        }
        return attributes
    }

    private static func webURL(_ address: String?, relativeTo base: URL) -> URL? {
        guard let address, !address.isEmpty, let url = URL(string: address, relativeTo: base)?.absoluteURL,
              WebLink.isWeb(url), url.user == nil, url.password == nil else { return nil }
        return url
    }

    private static func cleaned(_ text: String) -> String? {
        let decoded = NSMutableString(string: text)
        let source = text as NSString
        for match in entities.matches(in: text, range: NSRange(location: 0, length: source.length)).reversed() {
            let name = source.substring(with: match.range(at: 1))
            let value: String? = switch name {
            case "amp": "&"
            case "quot": "\""
            case "apos": "'"
            case "lt": "<"
            case "gt": ">"
            case "nbsp": " "
            default:
                if name.hasPrefix("#x") || name.hasPrefix("#X") {
                    UInt32(name.dropFirst(2), radix: 16).flatMap(Unicode.Scalar.init).map(String.init)
                } else if name.hasPrefix("#") {
                    UInt32(name.dropFirst()).flatMap(Unicode.Scalar.init).map(String.init)
                } else {
                    nil
                }
            }
            if let value { decoded.replaceCharacters(in: match.range, with: value) }
        }
        let trimmed = (decoded as String).trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }
}

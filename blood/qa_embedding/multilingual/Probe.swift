import Foundation
import NaturalLanguage
import Translation

// Only public SDK APIs. No download, preparation, or asset request.
@main
struct Probe {
    static func emit(_ data: [String: Any]) throws {
        let blob = try JSONSerialization.data(withJSONObject: data, options: [.sortedKeys])
        FileHandle.standardOutput.write(blob)
    }

    static func inventory() -> [String: Any] {
        var out = [String: Any]()
        for language in [NLLanguage.english, .vietnamese] {
            let revisions = NLEmbedding.supportedSentenceEmbeddingRevisions(for: language)
            let words = NLEmbedding.supportedRevisions(for: language)
            out[language.rawValue] = ["sentence": Array(revisions), "word": Array(words)]
        }
        let models = NLContextualEmbedding.contextualEmbeddings(forValues: [.languages: [NLLanguage.vietnamese]])
        out["contextual"] = models.map { model -> [String: Any] in
            ["id": model.modelIdentifier, "revision": model.revision,
             "english": model.languages.contains(.english),
             "vietnamese": model.languages.contains(.vietnamese),
             "assets": model.hasAvailableAssets, "dimension": model.dimension]
        }
        return out
    }

    static func main() async throws {
        let arg = CommandLine.arguments[1]
        if arg == "catalog" {
            try emit(inventory())
            return
        }
        let source = Locale.Language(identifier: "vi")
        let target = Locale.Language(identifier: "en")
        let strategy: TranslationSession.Strategy = arg == "high" ? .highFidelity : .lowLatency
        let availability = LanguageAvailability(preferredStrategy: strategy)
        let status = await availability.status(from: source, to: target)
        var result: [String: Any] = ["status": String(describing: status)]
        guard status == .installed else {
            try emit(result)
            return
        }
        let session = TranslationSession(installedSource: source, target: target, preferredStrategy: strategy)
        result["downloads"] = session.canRequestDownloads
        guard !session.canRequestDownloads, await session.isReady else {
            try emit(result)
            return
        }
        do {
            let phrases = try JSONDecoder().decode([String].self, from: FileHandle.standardInput.readDataToEndOfFile())
            var texts = [String]()
            for phrase in phrases {
                let response = try await session.translate(phrase)
                texts.append(response.targetText)
            }
            result["translations"] = texts
        } catch {
            result["error"] = (error as NSError).domain
            result["code"] = (error as NSError).code
        }
        try emit(result)
    }
}

// Minimal blocking adapter for the installed-only, async macOS Translation API.
// No I/O, automatic asset preparation, fallback or language selection here.
import Foundation
import Translation
import NaturalLanguage

private final class ReplyBox: @unchecked Sendable {
    let signal = DispatchSemaphore(value: 0)
    var value: String?
}

@_cdecl("conductor_translate_vi")
public func translateVI(_ src: UnsafePointer<UInt8>, _ n: Int, _ dest: UnsafeMutablePointer<UInt8>, _ cap: Int) -> UInt64 {
    guard #available(macOS 26.4, *), n > 0, n <= 1024,
          let input = String(bytes: UnsafeBufferPointer(start: src, count: n), encoding: .utf8) else { return 0 }
    let result = ReplyBox()
    let operation = Task.detached {
        defer { result.signal.signal() }
        let vi = Locale.Language(identifier: "vi"), en = Locale.Language(identifier: "en")
        let check = LanguageAvailability(preferredStrategy: .highFidelity)
        guard await check.status(from: vi, to: en) == .installed else { return }
        let session = TranslationSession(installedSource: vi, target: en, preferredStrategy: .highFidelity)
        guard !session.canRequestDownloads, await session.isReady, !Task.isCancelled else { return }
        result.value = try? await session.translate(input).targetText
    }
    let deadline = DispatchTime.now() + .seconds(4)
    while result.signal.wait(timeout: .now() + .milliseconds(2)) != .success {
        if DispatchTime.now() >= deadline { operation.cancel(); return 0 }
        if Thread.isMainThread { _ = RunLoop.current.run(mode: .default, before: Date(timeIntervalSinceNow: 0.01)) }
    }
    guard let text = result.value, !text.isEmpty, text.utf8.count <= cap else { return 0 }
    return text.utf8.withContiguousStorageIfAvailable { data in
        dest.initialize(from: data.baseAddress!, count: data.count)
        return UInt64(data.count)
    } ?? 0
}

// Return macOS lexical annotations. Policy and selection stay in Blood.
@_cdecl("conductor_word_tags")
public func wordTags(_ src: UnsafePointer<UInt8>, _ n: Int, _ dest: UnsafeMutablePointer<UInt8>, _ cap: Int) -> UInt64 {
    guard n > 0, n <= 1024,
          let input = String(bytes: UnsafeBufferPointer(start: src, count: n), encoding: .utf8),
          let dictionary = NLEmbedding.wordEmbedding(for: .english), dictionary.revision == 1 else { return 0 }
    let tagger = NLTagger(tagSchemes: [.nameTypeOrLexicalClass,.lemma])
    tagger.string = input
    let range = input.startIndex..<input.endIndex
    tagger.setLanguage(.english, range: range)
    var tags = ""
    tagger.enumerateTags(in: range, unit: .word, scheme: .nameTypeOrLexicalClass, options: [.omitWhitespace,.omitPunctuation]) { tag, span in
        let lemma = tagger.tag(at: span.lowerBound, unit: .word, scheme: .lemma).0?.rawValue ?? String(input[span])
        let token = lemma.lowercased()
        let member = dictionary.contains(token) ? "1" : "0"
        tags += "\(tag?.rawValue ?? "-") \(member) \(token)\n"
        return true
    }
    guard tags.utf8.count <= cap else { return 0 }
    return tags.utf8.withContiguousStorageIfAvailable { data in
        guard let source = data.baseAddress else { return 0 }
        dest.initialize(from: source, count: data.count)
        return UInt64(data.count)
    } ?? 0
}

// Local lexical model already used by wordTags. No lookup or download.
@_cdecl("conductor_lexical_distance")
public func lexicalDistance(_ a: UnsafePointer<UInt8>, _ n: Int,
                            _ b: UnsafePointer<UInt8>, _ m: Int) -> Double {
    guard n > 0, m > 0, n <= 64, m <= 64,
          let left = String(bytes: UnsafeBufferPointer(start: a, count: n), encoding: .utf8),
          let right = String(bytes: UnsafeBufferPointer(start: b, count: m), encoding: .utf8),
          let model = NLEmbedding.wordEmbedding(for: .english), model.revision == 1,
          model.contains(left), model.contains(right) else { return .infinity }
    return model.distance(between: left, and: right)
}

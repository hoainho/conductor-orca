// Minimal blocking adapter for the installed-only, async macOS Translation API.
// No I/O, automatic asset preparation, fallback or language selection here.
import Foundation
import Translation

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

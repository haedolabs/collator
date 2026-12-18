// The words spoken in a clip or recording, read on this Mac by Apple's speech model, with when each was said.
// usage: collator_speech transcribe FILE LOCALE   (a locale such as en-US, whose model is installed: nothing is downloaded)
import AVFoundation
import Foundation
import Speech

func emit(_ object: [String: Any]) {
    FileHandle.standardOutput.write(try! JSONSerialization.data(withJSONObject: object))
}

func milliseconds(_ time: CMTime) -> Int64 {
    time.isNumeric ? Int64((time.seconds * 1000).rounded()) : 0
}

func transcribe(_ locale: Locale, _ url: URL) async throws -> [String: Any] {
    guard #available(macOS 26.0, *) else { return ["error": "Reading speech needs macOS 26 or later."] }
    let installed = await SpeechTranscriber.installedLocales.map { $0.identifier(.bcp47) }
    guard installed.contains(locale.identifier(.bcp47)) else {
        return ["error": "The speech model for \(locale.identifier(.bcp47)) is not installed on this Mac.", "installed": installed]
    }
    if AVURLAsset(url: url).tracks(withMediaType: .audio).isEmpty {
        return ["segments": [], "audio": false]
    }
    let file: AVAudioFile
    do {
        file = try AVAudioFile(forReading: url)
    } catch {
        return ["error": "The clip's sound could not be opened: \(error.localizedDescription)"]
    }
    let transcriber = SpeechTranscriber(locale: locale, preset: .timeIndexedProgressiveTranscription)
    let analyzer = SpeechAnalyzer(modules: [transcriber])
    async let heard: [[String: Any]] = {
        var segments: [[String: Any]] = []
        for try await result in transcriber.results where result.isFinal {
            let text = String(result.text.characters).trimmingCharacters(in: .whitespacesAndNewlines)
            if !text.isEmpty {
                segments.append(["start_ms": milliseconds(result.range.start), "end_ms": milliseconds(result.range.end), "text": text])
            }
        }
        return segments
    }()
    if let last = try await analyzer.analyzeSequence(from: file) {
        try await analyzer.finalizeAndFinish(through: last)
    } else {
        await analyzer.cancelAndFinishNow()
    }
    let seconds = Double(file.length) / file.processingFormat.sampleRate
    return ["segments": try await heard, "audio": true, "audio_ms": Int64((seconds * 1000).rounded())]
}

let arguments = CommandLine.arguments
if arguments.count != 4 || arguments[1] != "transcribe" {
    emit(["error": "usage: collator_speech transcribe FILE LOCALE"])
} else {
    do {
        emit(try await transcribe(Locale(identifier: arguments[3]), URL(fileURLWithPath: arguments[2])))
    } catch {
        emit(["error": error.localizedDescription])
    }
}

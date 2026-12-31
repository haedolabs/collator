// Moving pictures of one place, side by side: stretches of clips drawn through where the place lies in each frame and
// written as one video, so that both sides always show the moment they should. The clips are only read.
import AVFoundation
import CoreImage
import CoreText
import Foundation

enum SweepError: String, Error {
    case arguments = "What was asked for the video does not fit together."
    case clip = "This clip could not be opened."
    case frame = "The clip could not be read at that moment."
    case film = "The video could not be written."
}

struct Job: Decodable {
    struct Stretch: Decodable { let from: Double, to: Double, at: Double, till: Double }   // milliseconds of the video, and of the clip
    struct Pane: Decodable {
        let path: String
        let clock: [Stretch]        // which moment of the clip stands when; between two stretches the pane is empty
        let places: [[Double]]      // a moment of the clip, and there the pane's corner and its two sides, in fractions of the upright frame
        let title: String?, more: String?, none: String?
    }
    let to: String, told: String?
    let panes: [Pane], width: Int, height: Int, gap: Int, seconds: Double, rate: Int   // the size of one pane; a rate of 0 is the first clip's own
    let empty: Int, quality: Double          // the tone of what a pane does not show; bits for each pixel
}

let screen = CGColorSpace(name: CGColorSpace.sRGB)!, movie = CGColorSpace(name: CGColorSpace.itur_709)!  // a clip's own tones pass through as they are

/// A clip read forward or backward. Frames come in the order they are asked for, each the one nearest its moment.
final class Clip {
    let asset: AVURLAsset, track: AVAssetTrack, orientation: CGImagePropertyOrientation, rate: Double, long: Double
    private var reader: AVAssetReader?, output: AVAssetReaderTrackOutput?, held: [(ms: Double, pixels: CVPixelBuffer)] = [], ended = false
    private let beat: Double

    init(_ path: String) throws {
        asset = AVURLAsset(url: URL(fileURLWithPath: path), options: [AVURLAssetPreferPreciseDurationAndTimingKey: true])
        guard let first = asset.tracks(withMediaType: .video).first else { throw SweepError.clip }
        track = first
        let t = track.preferredTransform
        switch (Int(t.a.rounded()), Int(t.b.rounded()), Int(t.c.rounded()), Int(t.d.rounded())) {
        case (0, 1, -1, 0): orientation = .right
        case (-1, 0, 0, -1): orientation = .down
        case (0, -1, 1, 0): orientation = .left
        case (-1, 0, 0, 1): orientation = .upMirrored
        case (1, 0, 0, -1): orientation = .downMirrored
        case (0, 1, 1, 0): orientation = .leftMirrored
        case (0, -1, -1, 0): orientation = .rightMirrored
        default: orientation = .up
        }
        let own = Double(track.nominalFrameRate)
        rate = own.isFinite && own > 1 ? own : 30
        (beat, long) = (1000 / rate, asset.duration.seconds * 1000)
    }

    private func open(_ from: Double) throws {
        reader?.cancelReading()
        held = []
        ended = false
        let made = try AVAssetReader(asset: asset), out = AVAssetReaderTrackOutput(track: track, outputSettings: [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange, kCVPixelBufferMetalCompatibilityKey as String: true])
        out.alwaysCopiesSampleData = false
        guard made.canAdd(out) else { throw SweepError.clip }
        made.add(out)
        let start = CMTime(value: CMTimeValue(max(0, from) * 1000), timescale: 1_000_000)
        made.timeRange = CMTimeRange(start: start, end: .positiveInfinity)
        guard made.startReading() else { throw SweepError.clip }
        (reader, output) = (made, out)
    }

    private func next() -> Bool {
        while !ended, let sample = output?.copyNextSampleBuffer() {
            guard let pixels = CMSampleBufferGetImageBuffer(sample) else { continue }
            held.append((CMSampleBufferGetPresentationTimeStamp(sample).seconds * 1000, pixels))
            return true
        }
        ended = true
        return false
    }

    /// The frame nearest a moment. `back` says that earlier ones follow: they are then read a stretch at a time.
    func frame(_ ms: Double, back: Bool) throws -> (ms: Double, pixels: CVPixelBuffer) {
        if held.isEmpty || ms < held[0].ms || ms > held.last!.ms + (back ? beat : 1000) {
            var reach = back ? 700.0 : 3 * beat
            while true {
                let start = max(0, ms - reach)
                try open(start)
                if start == 0 { break }
                // A range can retime its first sample to the seek boundary. Get a genuine predecessor even across a long hold.
                _ = output?.copyNextSampleBuffer()
                if next(), held[0].ms <= ms { break }
                reach *= 4
            }
        }
        while (held.last?.ms ?? -1) < ms, next() {
            if !back, held.count > 2 { held.removeFirst(held.count - 2) }
        }
        guard let best = held.min(by: { abs($0.ms - ms) < abs($1.ms - ms) }) else { throw SweepError.frame }
        return best
    }

    /// The tones of an ordinary clip pass through as they are. One whose light goes past what an ordinary screen shows is brought into it.
    func upright(_ pixels: CVPixelBuffer) -> CIImage {
        func tagged(_ key: CFString) -> String? { CVBufferCopyAttachment(pixels, key, nil) as? String }
        let curve = tagged(kCVImageBufferTransferFunctionKey), colors = tagged(kCVImageBufferColorPrimariesKey)
        var options: [CIImageOption: Any] = [:]
        if curve == kCVImageBufferTransferFunction_ITU_R_2100_HLG as String || curve == kCVImageBufferTransferFunction_SMPTE_ST_2084_PQ as String { options[.toneMapHDRtoSDR] = true }
        else if colors == nil || colors == kCVImageBufferColorPrimaries_ITU_R_709_2 as String { options[.colorSpace] = movie }
        let image = CIImage(cvPixelBuffer: pixels, options: options).oriented(orientation)
        return image.transformed(by: CGAffineTransform(translationX: -image.extent.minX, y: -image.extent.minY))
    }
}

/// Where the pane lies at a moment, between the two places known around it.
func place(_ places: [[Double]], _ ms: Double) -> [Double] {
    var low = 0, high = places.count - 1
    if ms <= places[low][0] { return Array(places[low][1...]) }
    if ms >= places[high][0] { return Array(places[high][1...]) }
    while high - low > 1 { let mid = (low + high) / 2; if places[mid][0] <= ms { low = mid } else { high = mid } }
    let share = (ms - places[low][0]) / max(1e-9, places[high][0] - places[low][0])
    return (1...6).map { places[low][$0] + share * (places[high][$0] - places[low][$0]) }
}

/// Draws a picture between its own pixels by a filter that keeps its finest lines, where the system's own softens them.
let sharp: CIKernel? = try? CIKernel.kernels(withMetalString: """
    #include <CoreImage/CoreImage.h>
    using namespace metal;
    static float bell(float x) { x = abs(x); return x < 1e-4 ? 1.0 : x >= 3.0 ? 0.0 : 3.0 * sin(M_PI_F * x) * sin(M_PI_F * x / 3.0) / (M_PI_F * M_PI_F * x * x); }
    [[ stitchable ]] float4 sweep(coreimage::sampler picture, float2 across, float2 up, float2 from, float2 size, coreimage::destination to) {
        float2 at = from + across * to.coord().x + up * to.coord().y, base = floor(at - 0.5) + 0.5, inside = clamp(min(at, size - at) + 0.5, 0.0, 1.0);
        if (inside.x * inside.y <= 0.0) return float4(0.0);
        float4 sum = float4(0.0);
        float whole = 0.0;
        for (int y = -2; y <= 3; y++) {
            float down = bell(base.y + y - at.y);
            for (int x = -2; x <= 3; x++) {
                float share = down * bell(base.x + x - at.x);
                sum += share * picture.sample(picture.transform(clamp(base + float2(x, y), float2(0.5), size - 0.5)));
                whole += share;
            }
        }
        return float4(clamp(sum.rgb / whole, 0.0, 1.0), 1.0) * (inside.x * inside.y);
    }
    """).first

func laid(_ image: CIImage, _ p: [Double], _ w: Double, _ h: Double) -> CIImage? {
    let W = Double(image.extent.width), H = Double(image.extent.height), pane = CGRect(x: 0, y: 0, width: w, height: h)
    let from = CGAffineTransform(a: p[2] * W / w, b: -p[3] * H / w, c: -p[4] * W / h, d: p[5] * H / h, tx: (p[0] + p[4]) * W, ty: H - (p[1] + p[5]) * H)
    let grown = abs(from.a * from.d - from.b * from.c).squareRoot()  // pixels of the frame for each one drawn
    guard grown > 1e-6 else { return nil }
    if grown < 1.25, let sharp {
        return sharp.apply(extent: pane, roiCallback: { _, part in part.applying(from).insetBy(dx: -4, dy: -4).intersection(image.extent) },
                           arguments: [image, CIVector(x: from.a, y: from.b), CIVector(x: from.c, y: from.d), CIVector(x: from.tx, y: from.ty), CIVector(x: W, y: H)])
    }
    return image.transformed(by: from.inverted(), highQualityDownsample: true)
}

func said(_ day: String) -> String {
    let read = DateFormatter(), say = DateFormatter()
    (read.locale, read.dateFormat, read.timeZone) = (Locale(identifier: "en_US_POSIX"), "yyyy-MM-dd", TimeZone(identifier: "UTC"))
    say.timeZone = read.timeZone
    say.setLocalizedDateFormatFromTemplate("dMMMMyyyy")
    return read.date(from: day).map(say.string) ?? day
}

func words(_ width: Int, _ height: Int, _ lines: [(text: String, size: CGFloat, strong: Bool, tone: CGFloat, x: CGFloat, y: CGFloat, middle: Bool)], _ ground: CGFloat) throws -> CIImage {
    guard let ctx = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0, space: screen, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { throw SweepError.film }
    ctx.setFillColor(CGColor(srgbRed: ground, green: ground, blue: ground, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: width, height: height))
    for one in lines where !one.text.isEmpty {
        func line(_ size: CGFloat) -> (CTLine, CGFloat) {
            let font = CTFontCreateUIFontForLanguage(one.strong ? .emphasizedSystem : .system, size, nil) ?? CTFontCreateWithName("Helvetica" as CFString, size, nil)
            let made = CTLineCreateWithAttributedString(NSAttributedString(string: one.text, attributes: [
                NSAttributedString.Key(kCTFontAttributeName as String): font, NSAttributedString.Key(kCTForegroundColorAttributeName as String): CGColor(srgbRed: one.tone, green: one.tone, blue: one.tone, alpha: 1)]))
            return (made, CGFloat(CTLineGetTypographicBounds(made, nil, nil, nil)))
        }
        let room = CGFloat(width) - 2 * (one.middle ? one.size : one.x)
        var (made, wide) = line(one.size)
        if wide > room, room > 0 { (made, wide) = line(one.size * room / wide) }
        ctx.textPosition = CGPoint(x: one.middle ? (CGFloat(width) - wide) / 2 : one.x, y: one.y)
        CTLineDraw(made, ctx)
    }
    guard let image = ctx.makeImage() else { throw SweepError.film }
    return CIImage(cgImage: image)
}

func film(_ data: Data) throws -> [String: Any] {
    let job = try JSONDecoder().decode(Job.self, from: data), n = job.panes.count, w = job.width & ~1, h = job.height & ~1
    guard (1...4).contains(n), w >= 64, h >= 64, w <= 2160, h <= 2160, job.gap >= 0, job.gap <= 64, job.gap % 2 == 0, job.seconds > 0, job.seconds <= 600, n * w + (n - 1) * job.gap <= 4096, (0...60).contains(job.rate),
          job.panes.allSatisfy({ !$0.places.isEmpty && $0.places.allSatisfy { $0.count == 7 && $0.allSatisfy { $0.isFinite && abs($0) < 1e9 } }
              && $0.clock.allSatisfy { $0.to > $0.from && $0.at.isFinite && $0.till.isFinite } }) else { throw SweepError.arguments }
    let clips = try job.panes.map { try Clip($0.path) }
    var rate = Double(job.rate)
    if job.rate == 0 { rate = min(clips[0].rate, 120); while rate > 61 { rate /= 2 }; rate = max(5, rate.rounded()) }
    let named = job.panes.contains { $0.title != nil }, band = named ? Int(Double(min(w, h)) * 0.13) & ~1 : 0
    let W = n * w + (n - 1) * job.gap, H = h + band
    // Count every sample before the end of the clock. The last hold can be shorter than half a frame.
    let offset = 0.01, count = max(1, Int(((1000 * job.seconds - offset) * rate / 1000).rounded(.up)))
    let ground = CIImage(color: CIColor(red: 0.067, green: 0.067, blue: 0.063, colorSpace: screen)!).cropped(to: CGRect(x: 0, y: 0, width: W, height: H))
    let tone = CGFloat(job.empty) / 255, blank = CIImage(color: CIColor(red: tone, green: tone, blue: tone, colorSpace: screen)!).cropped(to: CGRect(x: 0, y: 0, width: w, height: h))
    let none = try job.panes.map { pane in try words(w, h, [(pane.none ?? "", CGFloat(min(w, h)) * 0.04, false, 0.95, 0, CGFloat(h) * 0.49, true)], tone) }
    var under = ground
    if named {
        for (i, pane) in job.panes.enumerated() {
            let high = CGFloat(band), text = try words(w, band, [(said(pane.title ?? ""), high * 0.32, true, 0.96, high * 0.2, high * 0.56, false), (pane.more ?? "", high * 0.2, false, 0.68, high * 0.2, high * 0.2, false)], 0.067)
            under = text.transformed(by: CGAffineTransform(translationX: CGFloat(i * (w + job.gap)), y: 0)).composited(over: under)
        }
    }
    let context = CIContext(options: [.cacheIntermediates: false, .workingColorSpace: movie, .name: "sweep"])

    let writer = try AVAssetWriter(outputURL: URL(fileURLWithPath: job.to), fileType: .mp4)
    writer.shouldOptimizeForNetworkUse = true
    let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
        AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: W, AVVideoHeightKey: H,
        AVVideoColorPropertiesKey: [AVVideoColorPrimariesKey: AVVideoColorPrimaries_ITU_R_709_2, AVVideoTransferFunctionKey: AVVideoTransferFunction_ITU_R_709_2, AVVideoYCbCrMatrixKey: AVVideoYCbCrMatrix_ITU_R_709_2],
        AVVideoCompressionPropertiesKey: [AVVideoAverageBitRateKey: Int(Double(W * H) * rate * job.quality), AVVideoMaxKeyFrameIntervalKey: max(1, Int(rate / 3)),
                                          AVVideoAllowFrameReorderingKey: false, AVVideoProfileLevelKey: AVVideoProfileLevelH264HighAutoLevel]])
    input.expectsMediaDataInRealTime = false
    let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
        kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA, kCVPixelBufferWidthKey as String: W, kCVPixelBufferHeightKey as String: H, kCVPixelBufferMetalCompatibilityKey as String: true])
    guard writer.canAdd(input) else { throw SweepError.film }
    writer.add(input)
    guard writer.startWriting() else { throw writer.error ?? SweepError.film }
    writer.startSession(atSourceTime: .zero)

    /// The moment of its clip that a pane shows in a frame of the video, or none.
    func moment(_ pane: Job.Pane, _ k: Int) -> Double? {
        let at = 1000 * Double(k) / rate + offset
        return pane.clock.first { $0.from <= at && at < $0.to }.map { $0.at + ($0.till - $0.at) * (at - $0.from) / ($0.to - $0.from) }
    }
    var shown = [[Any]](repeating: [], count: n)
    let when = CFAbsoluteTimeGetCurrent()
    do {
        for k in 0..<count {
            try autoreleasepool {
                var drawn = [CIImage?](repeating: nil, count: n), at = [Double?](repeating: nil, count: n), trouble: Error?
                let lock = NSLock()
                DispatchQueue.concurrentPerform(iterations: n) { i in
                    guard let ms = moment(job.panes[i], k) else { return }
                    do {
                        let found = try clips[i].frame(ms, back: k + 1 < count && (moment(job.panes[i], k + 1) ?? ms) < ms)
                        let picture = laid(clips[i].upright(found.pixels), place(job.panes[i].places, found.ms), Double(w), Double(h))
                        lock.lock(); drawn[i] = picture; at[i] = found.ms; lock.unlock()
                    } catch { lock.lock(); trouble = error; lock.unlock() }
                }
                if let trouble { throw trouble }
                let panes = (0..<n).map { i in drawn[i].map { $0.composited(over: blank).cropped(to: blank.extent) } ?? none[i] }
                for i in 0..<n {
                    shown[i].append(at[i].map { ($0 * 10).rounded() / 10 } ?? NSNull())
                }
                while !input.isReadyForMoreMediaData {
                    guard writer.status == .writing else { throw writer.error ?? SweepError.film }
                    usleep(500)
                }
                var made: CVPixelBuffer?
                guard let pool = adaptor.pixelBufferPool, CVPixelBufferPoolCreatePixelBuffer(nil, pool, &made) == kCVReturnSuccess, let buffer = made else { throw SweepError.film }
                let to = CIRenderDestination(pixelBuffer: buffer)
                to.colorSpace = movie
                // Each pane is drawn by itself: put together in one drawing, one pane's pixels were read for another's.
                _ = try context.startTask(toRender: under, from: under.extent, to: to, at: .zero).waitUntilCompleted()
                for i in 0..<n {
                    _ = try context.startTask(toRender: panes[i], from: blank.extent, to: to, at: CGPoint(x: i * (w + job.gap), y: band)).waitUntilCompleted()
                }
                guard adaptor.append(buffer, withPresentationTime: CMTime(value: CMTimeValue(k), timescale: CMTimeScale(rate))) else { throw writer.error ?? SweepError.film }
            }
            if let told = job.told, k % 15 == 14 { try? "\(k + 1) \(count)".write(toFile: told, atomically: true, encoding: .utf8) }
        }
    } catch {
        writer.cancelWriting()
        throw error
    }
    input.markAsFinished()
    writer.endSession(atSourceTime: CMTime(value: CMTimeValue(count), timescale: CMTimeScale(rate)))
    let done = DispatchSemaphore(value: 0)
    writer.finishWriting { done.signal() }
    done.wait()
    guard writer.status == .completed else { throw writer.error ?? SweepError.film }
    return ["seconds": Double(count) / rate, "rate": Int(rate), "frames": count, "width": W, "height": H, "shown": shown, "took": CFAbsoluteTimeGetCurrent() - when]
}

let output: [String: Any]
do {
    guard CommandLine.arguments.count == 3, CommandLine.arguments[1] == "film" else { throw SweepError.arguments }
    output = try film(Data(contentsOf: URL(fileURLWithPath: CommandLine.arguments[2])))
} catch {
    output = ["error": (error as? SweepError)?.rawValue ?? error.localizedDescription]
}
FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject: output))

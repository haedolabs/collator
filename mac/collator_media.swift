// Upright views of immutable media, feature prints of many crops in one run, and candidate spots in a view.
// Only a new JPEG's pixels go to a model.
import Accelerate
import AVFoundation
import Foundation
import ImageIO
import VideoToolbox
import Vision

enum MediaError: String, Error {
    case image = "ImageIO could not open this image."
    case video = "No readable video track with a finite duration."
    case frame = "AVFoundation could not decode a frame at that time."
    case encoding = "The upright image could not be encoded."
    case feature = "Vision could not describe this region."
    case arguments = "Invalid media helper arguments."
}

let maxSide = 1600

func photoSource(_ url: URL) throws -> CGImageSource {
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
          CGImageSourceGetStatus(source) == .statusComplete,
          CGImageSourceGetStatusAtIndex(source, 0) == .statusComplete
    else { throw MediaError.image }
    return source
}

func photoInfo(_ url: URL) throws -> [String: Any] {
    let source = try photoSource(url)
    guard let p = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
          let w = p[kCGImagePropertyPixelWidth] as? Int, let h = p[kCGImagePropertyPixelHeight] as? Int
    else { throw MediaError.image }
    let rotated = (5...8).contains(p[kCGImagePropertyOrientation] as? Int ?? 1)
    var info: [String: Any] = ["width": rotated ? h : w, "height": rotated ? w : h, "pictures": CGImageSourceGetCount(source)]
    if let exif = p[kCGImagePropertyExifDictionary] as? [String: Any],
       let date = exif["DateTimeOriginal"] as? String {
        info["capture_time"] = date + (exif["OffsetTimeOriginal"] as? String ?? "")
    }
    return info
}

func videoInfo(_ url: URL) throws -> [String: Any] {
    let asset = AVURLAsset(url: url, options: [AVURLAssetPreferPreciseDurationAndTimingKey: true])
    guard let track = asset.tracks(withMediaType: .video).first,
          asset.duration.seconds.isFinite, asset.duration.seconds > 0 else { throw MediaError.video }
    let size = CGRect(origin: .zero, size: track.naturalSize).applying(track.preferredTransform)
    var info: [String: Any] = ["width": Int(size.width.rounded()), "height": Int(size.height.rounded()),
                               "duration_ms": Int64(ceil(asset.duration.seconds * 1000))]
    if let time = captureTime(asset) { info["capture_time"] = time }
    return info
}

/// A phone writes its local time into a clip, with its zone. AVFoundation's creation date is that moment in UTC,
/// which can fall on another day, so the text is kept where there is one.
func captureTime(_ asset: AVURLAsset) -> String? {
    let form = "^[0-9]{4}(-[0-9]{2}){2}(T[0-9]{2}(:[0-9]{2}){2}(Z|[+-][0-9]{2}:?[0-9]{2})?)?$"
    let written = AVMetadataItem.metadataItems(from: asset.metadata, filteredByIdentifier: .quickTimeMetadataCreationDate)
    if let text = written.compactMap({ $0.stringValue }).first(where: { $0.range(of: form, options: .regularExpression) != nil }) {
        return text
    }
    guard let creation = asset.creationDate else { return nil }
    return creation.dateValue.map { ISO8601DateFormatter().string(from: $0) } ?? creation.stringValue
}

func jpeg(_ image: CGImage) throws -> [String: Any] {
    let data = NSMutableData()
    guard let dest = CGImageDestinationCreateWithData(data, "public.jpeg" as CFString, 1, nil)
    else { throw MediaError.encoding }
    CGImageDestinationAddImage(dest, image, [kCGImageDestinationLossyCompressionQuality: 0.90] as CFDictionary)
    guard CGImageDestinationFinalize(dest) else { throw MediaError.encoding }
    return ["width": image.width, "height": image.height, "jpeg": (data as Data).base64EncodedString()]
}

func photoView(_ url: URL, _ side: Int = maxSide) throws -> [String: Any] {
    let source = try photoSource(url)
    let options: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true,
                                    kCGImageSourceCreateThumbnailWithTransform: true,
                                    kCGImageSourceThumbnailMaxPixelSize: side]
    guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary)
    else { throw MediaError.image }
    return try jpeg(image)
}

/// The picture drawn larger, smoothly, so that its longer side comes to `least` pixels. One that large stays as it is.
func enlarged(_ image: CGImage, _ least: Int) throws -> CGImage {
    let scale = Double(least) / Double(max(image.width, image.height))
    guard scale > 1 else { return image }
    let w = max(1, Int((Double(image.width) * scale).rounded())), h = max(1, Int((Double(image.height) * scale).rounded()))
    func canvas(_ space: CGColorSpace) -> CGContext? {
        CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: space,
                  bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)
    }
    let own = image.colorSpace.flatMap { $0.model == .rgb ? canvas($0) : nil }
    guard let ctx = own ?? canvas(CGColorSpaceCreateDeviceRGB()) else { throw MediaError.encoding }
    ctx.interpolationQuality = .high
    ctx.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
    guard let larger = ctx.makeImage() else { throw MediaError.encoding }
    return larger
}

/// One part of a photo, upright, from the original's own pixels: a box of [left, top, width, height] in fractions of
/// the view. The photo is decoded just large enough that the part's longer side comes to `side` pixels, or at its
/// own size when that is smaller; a part still under `least` pixels is then enlarged to that. `box` in the answer is
/// the part as cut, on whole pixels.
func photoPart(_ url: URL, _ box: [Double], _ side: Int, _ least: Int) throws -> [String: Any] {
    let source = try photoSource(url)
    guard let p = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
          let w = p[kCGImagePropertyPixelWidth] as? Int, let h = p[kCGImagePropertyPixelHeight] as? Int
    else { throw MediaError.image }
    let turned = (5...8).contains(p[kCGImagePropertyOrientation] as? Int ?? 1)
    let longer = max(box[2] * Double(turned ? h : w), box[3] * Double(turned ? w : h))
    guard longer > 0 else { throw MediaError.arguments }
    let scale = min(1, Double(side) / longer)
    let options: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true,
                                    kCGImageSourceCreateThumbnailWithTransform: true,
                                    kCGImageSourceThumbnailMaxPixelSize: Int((Double(max(w, h)) * scale).rounded(.down))]
    guard let view = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { throw MediaError.image }
    let W = Double(view.width), H = Double(view.height)
    let x0 = (box[0] * W).rounded(), y0 = (box[1] * H).rounded()
    let x1 = min(W, ((box[0] + box[2]) * W).rounded()), y1 = min(H, ((box[1] + box[3]) * H).rounded())
    guard x1 > x0, y1 > y0, let part = view.cropping(to: CGRect(x: x0, y: y0, width: x1 - x0, height: y1 - y0))
    else { throw MediaError.arguments }
    var out = try jpeg(enlarged(part, least))
    out["box"] = [x0 / W, y0 / H, (x1 - x0) / W, (y1 - y0) / H]
    return out
}

func videoView(_ url: URL, _ ms: Int64, _ side: Int = maxSide) throws -> [String: Any] {
    let asset = AVURLAsset(url: url, options: [AVURLAssetPreferPreciseDurationAndTimingKey: true])
    let generator = AVAssetImageGenerator(asset: asset)
    generator.appliesPreferredTrackTransform = true
    generator.maximumSize = CGSize(width: side, height: side)
    generator.requestedTimeToleranceBefore = .zero
    generator.requestedTimeToleranceAfter = .zero
    var actual = CMTime.invalid
    guard let image = try? generator.copyCGImage(at: CMTime(value: ms, timescale: 1000), actualTime: &actual),
          actual.seconds.isFinite, actual.seconds >= 0 else { throw MediaError.frame }
    var view = try jpeg(image)
    view["time_ms"] = Int64((actual.seconds * 1000).rounded())
    view["presentation_time"] = ["value": actual.value, "timescale": Int64(actual.timescale)]
    return view
}

/// Every frame's focus, scored as the spread of its brightness edges on a copy at most 960 pixels wide; the sharpest
/// frame of each second; and the sharpest second of each of `count` equal parts of the clip, so the moments kept are
/// both in focus and spread over it. A time is given in whole milliseconds at or just after the frame's own, so a
/// frame requested at it is that frame.
func moments(_ url: URL, _ count: Int) throws -> [String: Any] {
    let asset = AVURLAsset(url: url, options: [AVURLAssetPreferPreciseDurationAndTimingKey: true])
    guard let track = asset.tracks(withMediaType: .video).first else { throw MediaError.frame }
    let reader = try AVAssetReader(asset: asset)
    let output = AVAssetReaderTrackOutput(track: track, outputSettings: [
        kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange])
    output.alwaysCopiesSampleData = false
    reader.add(output)
    guard reader.startReading() else { throw MediaError.frame }
    let kernel: [Int16] = [0, 1, 0, 1, -4, 1, 0, 1, 0]
    var frames = 0, best: [Int: (score: Double, time: CMTime)] = [:]
    var small = [UInt8](), edges = [UInt8](), values = [Float]()
    while let sample = output.copyNextSampleBuffer() {
        guard let pixels = CMSampleBufferGetImageBuffer(sample) else { continue }
        let time = CMSampleBufferGetPresentationTimeStamp(sample)
        CVPixelBufferLockBaseAddress(pixels, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(pixels, .readOnly) }
        guard let base = CVPixelBufferGetBaseAddressOfPlane(pixels, 0) else { continue }
        let w = CVPixelBufferGetWidthOfPlane(pixels, 0), h = CVPixelBufferGetHeightOfPlane(pixels, 0)
        let sw = min(w, 960), sh = max(1, h * sw / w)
        var source = vImage_Buffer(data: base, height: vImagePixelCount(h), width: vImagePixelCount(w),
                                   rowBytes: CVPixelBufferGetBytesPerRowOfPlane(pixels, 0))
        if small.count != sw * sh {
            small = .init(repeating: 0, count: sw * sh)
            edges = small
            values = .init(repeating: 0, count: sw * sh)
        }
        var mean: Float = 0, deviation: Float = 0
        small.withUnsafeMutableBytes { a in
            edges.withUnsafeMutableBytes { b in
                var scaled = vImage_Buffer(data: a.baseAddress!, height: vImagePixelCount(sh), width: vImagePixelCount(sw), rowBytes: sw)
                var edge = vImage_Buffer(data: b.baseAddress!, height: vImagePixelCount(sh), width: vImagePixelCount(sw), rowBytes: sw)
                vImageScale_Planar8(&source, &scaled, nil, vImage_Flags(kvImageNoFlags))
                vImageConvolveWithBias_Planar8(&scaled, &edge, nil, 0, 0, kernel, 3, 3, 1, 128, 0, vImage_Flags(kvImageEdgeExtend))
                vDSP_vfltu8(b.baseAddress!.assumingMemoryBound(to: UInt8.self), 1, &values, 1, vDSP_Length(values.count))
            }
        }
        vDSP_normalize(values, 1, nil, 1, &mean, &deviation, vDSP_Length(values.count))
        frames += 1
        let score = Double(deviation * deviation), second = Int(max(0, time.seconds))
        if score > best[second]?.score ?? -1 { best[second] = (score, time) }
    }
    guard reader.status == .completed else { throw MediaError.frame }
    let duration = max(asset.duration.seconds, Double((best.keys.max() ?? 0) + 1))
    var chosen: [Int] = []
    for part in 0..<count {
        let from = duration * Double(part) / Double(count), to = duration * Double(part + 1) / Double(count)
        let inside = best.keys.filter { Double($0) >= from.rounded(.down) && Double($0) < max(to, from + 1) && !chosen.contains($0) }
        if let second = inside.max(by: { best[$0]!.score < best[$1]!.score || (best[$0]!.score == best[$1]!.score && $0 > $1) }) {
            chosen.append(second)
        }
    }
    let rows: [[String: Any]] = chosen.sorted().map { second in
        let entry = best[second]!
        return ["time_ms": Int64((entry.time.seconds * 1000).rounded(.up)), "sharpness": entry.score]
    }
    return ["moments": rows, "frames": frames, "duration_ms": Int64((asset.duration.seconds * 1000).rounded())]
}

// ---------------------------------------------------------------- describing crops for matching

/// The whole image, upright, at its own resolution: a box is a fraction of this.
func upright(_ url: URL) throws -> CGImage {
    let source = try photoSource(url)
    guard let p = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
          let w = p[kCGImagePropertyPixelWidth] as? Int, let h = p[kCGImagePropertyPixelHeight] as? Int
    else { throw MediaError.image }
    let options: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true,
                                    kCGImageSourceCreateThumbnailWithTransform: true,
                                    kCGImageSourceThumbnailMaxPixelSize: max(w, h)]
    guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary)
    else { throw MediaError.image }
    return image
}

struct Policy: Decodable {
    let margin: Double   // the surround kept on every side, in box sides: 1.0 describes a square three boxes wide
    let tone: String     // "fixed": scale each channel so the patch's mean is one tone, which cancels the light's gain and tint
    let side: Int        // the patch is drawn at this many pixels a side: one level of detail for a close-up and a wide view
    let revision: Int    // the Vision feature print revision
}

struct Item: Decodable {
    let path: String
    let boxes: [[Double]]
    let turns: [Double]  // degrees: the patch is also described turned about its centre
}

struct Job: Decodable {
    let policy: Policy
    let images: [Item]
}

/// A square patch around the box, its surround kept, drawn small and turned about its centre.
/// It is drawn several times larger and averaged down, so a large crop loses its fine detail evenly
/// and a close-up and a wide view of one place come out alike. Where the square leaves the image,
/// the missing part takes the patch's own mean color.
func patch(_ full: CGImage, _ box: [Double], _ policy: Policy, _ degrees: Double) -> CGImage? {
    guard box.count == 4 else { return nil }
    let W = Double(full.width), H = Double(full.height)
    let cx = (box[0] + box[2] / 2) * W, cy = (box[1] + box[3] / 2) * H
    let side = max(box[2] * W, box[3] * H) * (1 + 2 * policy.margin)
    let n = policy.side
    guard side >= 1, n >= 16, n <= 1024 else { return nil }
    let k = max(1, min(6, Int((side / Double(n)).rounded(.up))))  // draw at k times the size, then average k by k
    let m = n * k
    guard let ctx = CGContext(data: nil, width: m, height: m, bitsPerComponent: 8, bytesPerRow: m * 4,
                              space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
    else { return nil }
    let reach = side * 0.75 + 2  // half the square's diagonal, so a turned square is still covered
    let region = CGRect(x: cx - reach, y: cy - reach, width: 2 * reach, height: 2 * reach).integral
        .intersection(CGRect(x: 0, y: 0, width: W, height: H))
    guard !region.isEmpty, let part = full.cropping(to: region) else { return nil }
    ctx.interpolationQuality = .high
    ctx.translateBy(x: CGFloat(m) / 2, y: CGFloat(m) / 2)
    ctx.rotate(by: CGFloat(degrees * .pi / 180))
    ctx.scaleBy(x: CGFloat(Double(m) / side), y: CGFloat(Double(m) / side))
    ctx.draw(part, in: CGRect(x: region.minX - cx, y: cy - region.maxY, width: region.width, height: region.height))
    guard let data = ctx.data else { return nil }
    let big = data.bindMemory(to: UInt8.self, capacity: m * m * 4)
    // Average each k by k block of what the image covers; remember how much of the block it covers.
    var small = [Double](repeating: 0, count: n * n * 3), cover = [Double](repeating: 0, count: n * n)
    for y in 0..<m {
        for x in 0..<m where big[(y * m + x) * 4 + 3] == 255 {
            let j = (y / k) * n + x / k
            cover[j] += 1
            for c in 0..<3 { small[j * 3 + c] += Double(big[(y * m + x) * 4 + c]) }
        }
    }
    var sum = [0.0, 0.0, 0.0], covered = 0.0
    for j in 0..<(n * n) where cover[j] > 0 {
        for c in 0..<3 {
            small[j * 3 + c] /= cover[j]
            sum[c] += small[j * 3 + c]
        }
        covered += 1
    }
    guard covered > 0 else { return nil }
    let mean = sum.map { $0 / covered }
    var gain = [1.0, 1.0, 1.0]
    if policy.tone == "fixed" {
        let target = [200.0, 160.0, 135.0]
        gain = (0..<3).map { mean[$0] > 1 ? min(4, max(0.25, target[$0] / mean[$0])) : 1 }
    }
    var out = [UInt8](repeating: 255, count: n * n * 4)
    for j in 0..<(n * n) {
        for c in 0..<3 {
            let v = (cover[j] > 0 ? small[j * 3 + c] : mean[c]) * gain[c]
            out[j * 4 + c] = UInt8(max(0, min(255, v.rounded())))
        }
    }
    guard let provider = CGDataProvider(data: Data(out) as CFData) else { return nil }
    return CGImage(width: n, height: n, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: n * 4,
                   space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.noneSkipLast.rawValue),
                   provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent)
}

func print(of image: CGImage, revision: Int) throws -> VNFeaturePrintObservation {
    let request = VNGenerateImageFeaturePrintRequest()
    request.revision = revision == 2 ? VNGenerateImageFeaturePrintRequestRevision2 : VNGenerateImageFeaturePrintRequestRevision1
    request.imageCropAndScaleOption = .scaleFit
    try VNImageRequestHandler(cgImage: image, options: [:]).perform([request])
    guard let result = request.results?.first as? VNFeaturePrintObservation, result.elementType == .float
    else { throw MediaError.feature }
    return result
}

/// Many patches in one run: each image is opened once. One unreadable image does not stop the rest, and one
/// box that cannot be described (too small to hold a pixel, say) does not stop the other boxes of its image.
func describe(_ url: URL) throws -> [String: Any] {
    let job = try JSONDecoder().decode(Job.self, from: Data(contentsOf: url))
    var vectors: [Any] = [], errors: [String: String] = [:], dims = 0
    for (index, item) in job.images.enumerated() {
        do {
            let full = try upright(URL(fileURLWithPath: item.path))
            var rows: [Any] = []
            for box in item.boxes {
                var turned: [String] = []
                for degrees in item.turns {
                    guard let image = patch(full, box, job.policy, degrees),
                          let result = try? print(of: image, revision: job.policy.revision) else { break }
                    dims = result.elementCount
                    turned.append(result.data.base64EncodedString())
                }
                rows.append(turned.count == item.turns.count ? turned : NSNull())
            }
            vectors.append(rows)
        } catch {
            vectors.append(NSNull())
            errors[String(index)] = (error as? MediaError)?.rawValue ?? error.localizedDescription
        }
    }
    return ["vectors": vectors, "dims": dims, "errors": errors]
}

// ---------------------------------------------------------------- finding candidate spots in a view

/// Places darker or redder than their surround, at several sizes: where a spot may be, for a person to
/// confirm. Each is a box in fractions of the upright image, strongest first. Nothing here says what a place is.
func spots(_ url: URL, _ limit: Int) throws -> [String: Any] {
    let source = try photoSource(url)
    let options: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true,
                                    kCGImageSourceCreateThumbnailWithTransform: true,
                                    kCGImageSourceThumbnailMaxPixelSize: 2000]
    guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { throw MediaError.image }
    let w = image.width, h = image.height
    guard w >= 32, h >= 32,
          let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4,
                              space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue),
          let data = { ctx.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h)); return ctx.data }()
    else { throw MediaError.image }
    let px = data.bindMemory(to: UInt8.self, capacity: w * h * 4)
    // Summed tables of lightness and of redness: the mean of any box in four reads.
    let stride = w + 1
    var light = [Double](repeating: 0, count: stride * (h + 1)), red = light
    for y in 0..<h {
        var rowLight = 0.0, rowRed = 0.0
        for x in 0..<w {
            let i = (y * w + x) * 4
            let r = Double(px[i]), g = Double(px[i + 1]), b = Double(px[i + 2])
            rowLight += 0.299 * r + 0.587 * g + 0.114 * b
            rowRed += r - g
            light[(y + 1) * stride + x + 1] = light[y * stride + x + 1] + rowLight
            red[(y + 1) * stride + x + 1] = red[y * stride + x + 1] + rowRed
        }
    }
    func total(_ table: [Double], _ x0: Int, _ y0: Int, _ x1: Int, _ y1: Int) -> Double {
        table[y1 * stride + x1] - table[y0 * stride + x1] - table[y1 * stride + x0] + table[y0 * stride + x0]
    }
    struct Found { let strength: Double; let x: Double; let y: Double; let r: Double }
    var found: [Found] = []
    // A spot stands out from what lies on every side of it. A hair, a crease, or an edge runs on through two
    // opposite sides: there the place is no darker (or redder) than its neighbors, so it is passed over.
    // Eight directions, a sixteenth of a turn apart, so a line at any slant runs close to one of them.
    let directions: [(Double, Double)] = (0..<8).map { k in (cos(Double(k) * .pi / 8), sin(Double(k) * .pi / 8)) }
    func runsOn(_ table: [Double], _ sign: Double, _ x: Int, _ y: Int, _ half: Int, _ strength: Double) -> Bool {
        let d = 2 * half + 1, area = Double(d * d)
        func mean(_ cx: Int, _ cy: Int) -> Double? {
            let x0 = cx - half, y0 = cy - half
            if x0 < 0 || y0 < 0 || x0 + d > w || y0 + d > h { return nil }
            return total(table, x0, y0, x0 + d, y0 + d) / area
        }
        guard let centre = mean(x, y) else { return false }
        for (dx, dy) in directions {
            let ox = Int((dx * Double(d)).rounded()), oy = Int((dy * Double(d)).rounded())
            guard let a = mean(x + ox, y + oy), let b = mean(x - ox, y - oy) else { continue }
            if max(sign * (a - centre), sign * (b - centre)) < 0.35 * strength { return true }
        }
        return false
    }
    var r = 2.5
    while r <= Double(min(w, h)) / 8 {
        let inner = Int(r.rounded()), outer = Int((2 * r).rounded()), step = max(1, inner / 3)
        let cols = (w - 2 * outer) / step, rows = (h - 2 * outer) / step
        if cols > 2 && rows > 2 {
            var resp = [Float](repeating: 0, count: cols * rows)
            let areaIn = Double((2 * inner + 1) * (2 * inner + 1)), areaOut = Double((2 * outer + 1) * (2 * outer + 1)) - areaIn
            for j in 0..<rows {
                let y = outer + j * step
                for i in 0..<cols {
                    let x = outer + i * step
                    let inLight = total(light, x - inner, y - inner, x + inner + 1, y + inner + 1)
                    let outLight = total(light, x - outer, y - outer, x + outer + 1, y + outer + 1) - inLight
                    let inRed = total(red, x - inner, y - inner, x + inner + 1, y + inner + 1)
                    let outRed = total(red, x - outer, y - outer, x + outer + 1, y + outer + 1) - inRed
                    let darker = outLight / areaOut - inLight / areaIn, redder = inRed / areaIn - outRed / areaOut
                    // The sign says which of the two it is: positive for darker, negative for redder.
                    resp[j * cols + i] = Float(darker >= redder ? darker : -redder)
                }
            }
            for j in 1..<(rows - 1) {
                for i in 1..<(cols - 1) {
                    let signed = resp[j * cols + i], v = abs(signed)
                    if v < 4 { continue }
                    var peak = true
                    for dj in -1...1 where peak { for di in -1...1 where (dj != 0 || di != 0) && abs(resp[(j + dj) * cols + i + di]) > v { peak = false } }
                    if !peak { continue }
                    let x = outer + i * step, y = outer + j * step
                    // Darker: the neighbors' lightness is above the centre's. Redder: their redness is below it.
                    if signed >= 0 ? runsOn(light, 1, x, y, inner, Double(v)) : runsOn(red, -1, x, y, inner, Double(v)) { continue }
                    found.append(Found(strength: Double(v), x: Double(x), y: Double(y), r: r))
                }
            }
        }
        r *= 1.4
    }
    found.sort { $0.strength > $1.strength }
    var kept: [Found] = []
    for f in found {  // one candidate per place: the strongest size wins
        if kept.contains(where: { hypot($0.x - f.x, $0.y - f.y) < 0.9 * max($0.r, f.r) }) { continue }
        kept.append(f)
        if kept.count >= limit { break }
    }
    let rows: [[Double]] = kept.map { f in
        let half = 1.6 * f.r  // the box around a spot of this size, with a little room
        let x0 = max(0, f.x - half), y0 = max(0, f.y - half), x1 = min(Double(w), f.x + half), y1 = min(Double(h), f.y + half)
        return [x0 / Double(w), y0 / Double(h), (x1 - x0) / Double(w), (y1 - y0) / Double(h), f.strength]
    }
    return ["spots": rows, "width": w, "height": h]
}

// ---------------------------------------------------------------- marks that survive a turn, and the fit of two views

/// Lightness from 0 to 1, a row after a row.
struct Plane {
    let w: Int, h: Int
    var v: [Float]
}

func lightness(_ image: CGImage) throws -> Plane {
    let w = image.width, h = image.height
    var bytes = [UInt8](repeating: 0, count: w * h)
    let drawn = bytes.withUnsafeMutableBytes { p -> Bool in
        guard let ctx = CGContext(data: p.baseAddress, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w,
                                  space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return false }
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
        return true
    }
    guard drawn else { throw MediaError.image }
    var out = Plane(w: w, h: h, v: .init(repeating: 0, count: w * h))
    vDSP_vfltu8(bytes, 1, &out.v, 1, vDSP_Length(w * h))
    var scale: Float = 1 / 255
    vDSP_vsmul(out.v, 1, &scale, &out.v, 1, vDSP_Length(w * h))
    return out
}

func blurred(_ p: Plane, _ sigma: Double) -> Plane {
    let reach = max(1, Int((3.2 * sigma).rounded(.up)))
    var kernel = (-reach...reach).map { Float(exp(-Double($0 * $0) / (2 * sigma * sigma))) }
    let sum = kernel.reduce(0, +)
    kernel = kernel.map { $0 / sum }
    var out = Plane(w: p.w, h: p.h, v: .init(repeating: 0, count: p.v.count))
    p.v.withUnsafeBufferPointer { a in
        out.v.withUnsafeMutableBufferPointer { b in
            var from = vImage_Buffer(data: UnsafeMutableRawPointer(mutating: a.baseAddress!), height: vImagePixelCount(p.h),
                                     width: vImagePixelCount(p.w), rowBytes: p.w * 4)
            var to = vImage_Buffer(data: b.baseAddress!, height: vImagePixelCount(p.h), width: vImagePixelCount(p.w), rowBytes: p.w * 4)
            vImageSepConvolve_PlanarF(&from, &to, nil, 0, 0, kernel, UInt32(kernel.count), kernel, UInt32(kernel.count), 0, 0,
                                      vImage_Flags(kvImageEdgeExtend))
        }
    }
    return out
}

func halved(_ p: Plane) -> Plane {
    let w = p.w / 2, h = p.h / 2
    var out = Plane(w: w, h: h, v: .init(repeating: 0, count: w * h))
    for y in 0..<h { for x in 0..<w { out.v[y * w + x] = p.v[2 * y * p.w + 2 * x] } }
    return out
}

/// A place that can be found again under a turn and a change of size: where it is, in pixels, how large, which way it
/// points (radians, clockwise from image right), and a description of its surround relative to that size and direction.
struct Mark {
    var x: Float, y: Float, size: Float, angle: Float
    var look: [UInt8]
}

struct Peak {
    let octave: Int, level: Int
    let x: Float, y: Float, size: Float  // in the octave's pixels
    let strength: Float
}

let turnBins = 36, cells = 4, lines = 8, lookSize = cells * cells * lines

/// The strongest places of an image over all sizes, spread over it: a cell of a grid keeps no more than its share, so a
/// detailed background does not crowd out a smooth subject.
func marks(_ base: Plane, _ limit: Int, _ covered: Plane?) -> [Mark] {
    let steps = 3, first = 1.6
    let factor = pow(2, 1 / Double(steps))
    var now = blurred(base, sqrt(first * first - 0.25))
    var octaves: [[Plane]] = [], peaks: [Peak] = []
    while min(now.w, now.h) >= 24 && octaves.count < 7 {
        var levels = [now]
        for s in 1..<(steps + 3) {
            let before = first * pow(factor, Double(s - 1))
            levels.append(blurred(levels[s - 1], before * sqrt(factor * factor - 1)))
        }
        let w = now.w, h = now.h
        let gaps: [[Float]] = (0..<(steps + 2)).map { s in
            var d = [Float](repeating: 0, count: w * h)
            vDSP_vsub(levels[s].v, 1, levels[s + 1].v, 1, &d, 1, vDSP_Length(w * h))
            return d
        }
        for s in 1...steps {
            gaps[s - 1].withUnsafeBufferPointer { lo in gaps[s].withUnsafeBufferPointer { mid in gaps[s + 1].withUnsafeBufferPointer { hi in
                for y in 5..<max(5, h - 5) {
                    for x in 5..<max(5, w - 5) {
                        let i = y * w + x, v = mid[i]
                        if abs(v) < 0.0012 { continue }
                        var peak = true
                        if v > 0 {
                            for j in [i - w - 1, i - w, i - w + 1, i - 1, i, i + 1, i + w - 1, i + w, i + w + 1] {
                                if lo[j] >= v || hi[j] >= v || (j != i && mid[j] >= v) { peak = false; break }
                            }
                        } else {
                            for j in [i - w - 1, i - w, i - w + 1, i - 1, i, i + 1, i + w - 1, i + w, i + w + 1] {
                                if lo[j] <= v || hi[j] <= v || (j != i && mid[j] <= v) { peak = false; break }
                            }
                        }
                        if !peak { continue }
                        let dx = (mid[i + 1] - mid[i - 1]) / 2, dy = (mid[i + w] - mid[i - w]) / 2, ds = (hi[i] - lo[i]) / 2
                        let dxx = mid[i + 1] + mid[i - 1] - 2 * v, dyy = mid[i + w] + mid[i - w] - 2 * v, dss = hi[i] + lo[i] - 2 * v
                        let dxy = (mid[i + w + 1] - mid[i + w - 1] - mid[i - w + 1] + mid[i - w - 1]) / 4
                        let det = dxx * dyy - dxy * dxy, trace = dxx + dyy
                        // A place on an edge slides along it: only one sharp in both directions stays put.
                        if det <= 0 || trace * trace * 8 >= 81 * det { continue }
                        let ox = max(-0.6, min(0.6, -(dyy * dx - dxy * dy) / det)), oy = max(-0.6, min(0.6, -(dxx * dy - dxy * dx) / det))
                        let os = dss == 0 ? 0 : max(-0.6, min(0.6, -ds / dss))
                        let size = Float(first) * pow(2, (Float(s) + os) / Float(steps))
                        peaks.append(Peak(octave: octaves.count, level: s, x: Float(x) + ox, y: Float(y) + oy, size: size, strength: abs(v)))
                    }
                }
            } } }
        }
        octaves.append(levels)
        now = halved(levels[steps])
    }
    if let covered {
        peaks = peaks.filter { p in
            let k = Float(1 << p.octave)
            let x = min(covered.w - 1, Int(p.x * k / Float(base.w) * Float(covered.w))), y = min(covered.h - 1, Int(p.y * k / Float(base.h) * Float(covered.h)))
            return covered.v[max(0, y) * covered.w + max(0, x)] > 0.5
        }
    }
    peaks.sort { ($0.strength, $1.x, $1.y) > ($1.strength, $0.x, $0.y) }
    let across = 8, share = max(4, 3 * limit / (across * across))
    var held = [Int](repeating: 0, count: across * across), kept: [Peak] = []
    for p in peaks {
        let k = Float(1 << p.octave)
        let cell = min(across - 1, Int(p.y * k / Float(base.h) * Float(across))) * across + min(across - 1, Int(p.x * k / Float(base.w) * Float(across)))
        if held[cell] >= share { continue }
        held[cell] += 1
        kept.append(p)
        if kept.count >= limit { break }
    }
    var out: [Mark] = []
    for p in kept {
        let plane = octaves[p.octave][p.level]
        for angle in directions(plane, p) {
            guard let look = look(plane, p, angle) else { continue }
            let k = Float(1 << p.octave)
            out.append(Mark(x: p.x * k, y: p.y * k, size: p.size * k, angle: angle, look: look))
        }
    }
    return out
}

/// The way the lightness mostly runs around a place, and a second way when it is nearly as strong.
func directions(_ plane: Plane, _ p: Peak) -> [Float] {
    let w = plane.w, h = plane.h, sigma = 1.5 * p.size, reach = Int((3 * sigma).rounded()), cx = Int(p.x.rounded()), cy = Int(p.y.rounded())
    var bins = [Float](repeating: 0, count: turnBins)
    plane.v.withUnsafeBufferPointer { v in
        for y in max(1, cy - reach)..<max(max(1, cy - reach), min(h - 1, cy + reach + 1)) {
            for x in max(1, cx - reach)..<max(max(1, cx - reach), min(w - 1, cx + reach + 1)) {
                let i = y * w + x, gx = v[i + 1] - v[i - 1], gy = v[i + w] - v[i - w]
                let ddx = Float(x) - p.x, ddy = Float(y) - p.y
                let weight = exp(-(ddx * ddx + ddy * ddy) / (2 * sigma * sigma)) * sqrt(gx * gx + gy * gy)
                let bin = Int((atan2(gy, gx) / (2 * .pi) * Float(turnBins)).rounded())
                bins[(bin + turnBins) % turnBins] += weight
            }
        }
    }
    for _ in 0..<2 {
        let b = bins
        for i in 0..<turnBins { bins[i] = (b[(i + turnBins - 1) % turnBins] + 2 * b[i] + b[(i + 1) % turnBins]) / 4 }
    }
    guard let top = bins.max(), top > 0 else { return [] }
    var found: [(Float, Float)] = []
    for i in 0..<turnBins {
        let l = bins[(i + turnBins - 1) % turnBins], c = bins[i], r = bins[(i + 1) % turnBins]
        if c > l, c >= r, c >= 0.8 * top {
            let bend = l - 2 * c + r
            found.append((c, (Float(i) + (bend == 0 ? 0 : 0.5 * (l - r) / bend)) / Float(turnBins) * 2 * .pi))
        }
    }
    return found.sorted { $0.0 > $1.0 }.prefix(2).map { $0.1 }
}

/// How the lightness changes around a place, in four by four cells of eight directions each, turned to the place's own
/// direction and scaled to its size. Only relative strengths are kept, so the light's strength does not enter.
func look(_ plane: Plane, _ p: Peak, _ angle: Float) -> [UInt8]? {
    let w = plane.w, h = plane.h, cell = 3 * p.size, c = cos(angle) / cell, s = sin(angle) / cell
    let reach = min(Int((cell * 1.4142 * Float(cells + 1) * 0.5).rounded()), max(w, h))
    let cx = Int(p.x.rounded()), cy = Int(p.y.rounded())
    guard cx > 1, cy > 1, cx < w - 2, cy < h - 2 else { return nil }
    var sums = [Float](repeating: 0, count: (cells + 2) * (cells + 2) * (lines + 1)), inside = 0, all = 0
    plane.v.withUnsafeBufferPointer { v in
        sums.withUnsafeMutableBufferPointer { sums in
            for y in (cy - reach)...(cy + reach) {
                for x in (cx - reach)...(cx + reach) {
                    let dx = Float(x) - p.x, dy = Float(y) - p.y
                    let u = c * dx + s * dy, t = -s * dx + c * dy  // in cells, along the direction and across it
                    let col = u + Float(cells) / 2 - 0.5, row = t + Float(cells) / 2 - 0.5
                    guard col > -1, row > -1, col < Float(cells), row < Float(cells) else { continue }
                    all += 1
                    guard x > 0, y > 0, x < w - 1, y < h - 1 else { continue }
                    inside += 1
                    let i = y * w + x, gx = v[i + 1] - v[i - 1], gy = v[i + w] - v[i - w]
                    let strength = sqrt(gx * gx + gy * gy) * exp(-(u * u + t * t) / Float(cells * cells / 2))
                    var way = (atan2(gy, gx) - angle) / (2 * .pi) * Float(lines)
                    while way < 0 { way += Float(lines) }
                    while way >= Float(lines) { way -= Float(lines) }
                    let c0 = Int(col.rounded(.down)), r0 = Int(row.rounded(.down)), o0 = Int(way)
                    let fc = col - Float(c0), fr = row - Float(r0), fo = way - Float(o0)
                    for dr in 0...1 { for dc in 0...1 {
                        let part = strength * (dr == 0 ? 1 - fr : fr) * (dc == 0 ? 1 - fc : fc)
                        let at = ((r0 + dr + 1) * (cells + 2) + c0 + dc + 1) * (lines + 1) + o0
                        sums[at] += part * (1 - fo)
                        sums[at + 1] += part * fo
                    } }
                }
            }
        }
    }
    guard inside * 10 >= all * 6 else { return nil }
    var out = [Float](repeating: 0, count: lookSize)
    for r in 0..<cells { for k in 0..<cells {
        let at = ((r + 1) * (cells + 2) + k + 1) * (lines + 1)
        for o in 0..<lines { out[(r * cells + k) * lines + o] = sums[at + o] + (o == 0 ? sums[at + lines] : 0) }
    } }
    func unit() -> Bool {
        let length = sqrt(out.reduce(0) { $0 + $1 * $1 })
        guard length > 1e-9 else { return false }
        for i in out.indices { out[i] /= length }
        return true
    }
    guard unit() else { return nil }
    for i in out.indices { out[i] = min(out[i], 0.2) }
    guard unit() else { return nil }
    let sum = out.reduce(0, +)
    return out.map { UInt8(min(255, (sqrt($0 / sum) * 512).rounded())) }
}

/// Where the picture shows a person, from 0 to 1, or nothing when no person is found or one fills too little of it to be
/// what the picture is of. Two pictures of one room lie over each other as well as two of one subject do.
func subjectArea(_ image: CGImage) -> Plane? {
    let request = VNGeneratePersonSegmentationRequest()
    request.qualityLevel = .accurate
    request.outputPixelFormat = kCVPixelFormatType_OneComponent8
    guard (try? VNImageRequestHandler(cgImage: image, options: [:]).perform([request])) != nil,
          let pixels = request.results?.first?.pixelBuffer else { return nil }
    CVPixelBufferLockBaseAddress(pixels, .readOnly)
    defer { CVPixelBufferUnlockBaseAddress(pixels, .readOnly) }
    guard let base = CVPixelBufferGetBaseAddress(pixels) else { return nil }
    let w = CVPixelBufferGetWidth(pixels), h = CVPixelBufferGetHeight(pixels), row = CVPixelBufferGetBytesPerRow(pixels)
    var out = Plane(w: w, h: h, v: .init(repeating: 0, count: w * h)), sum: Float = 0
    for y in 0..<h {
        let line = base.advanced(by: y * row).assumingMemoryBound(to: UInt8.self)
        for x in 0..<w { out.v[y * w + x] = Float(line[x]) / 255; sum += out.v[y * w + x] }
    }
    let share = sum / Float(w * h)
    guard share >= 0.04 else { return nil }
    // A person seen whole has a plain outline. A small ragged one is a guess at a close view, which is all subject.
    // A large one is kept as it is: marks left out cost less than marks on the room behind.
    if share >= 0.3 { return out }
    let rows = 288 * h / max(w, h), cols = 288 * w / max(w, h)
    func on(_ r: Int, _ c: Int) -> Bool { out.v[(r * h / rows) * w + c * w / cols] > 0.5 }
    var held = 0, edge = 0
    for r in 0..<rows { for c in 0..<cols {
        if on(r, c) { held += 1 }
        if c > 0 && on(r, c) != on(r, c - 1) { edge += 1 }
        if r > 0 && on(r, c) != on(r - 1, c) { edge += 1 }
    } }
    return Double(edge) <= 8 * Double(held).squareRoot() ? out : nil
}

struct MarkItem: Decodable { let path: String; let out: String; let subject: Bool }
struct MarkJob: Decodable { let side: Int; let limit: Int; let images: [MarkItem] }

let smallSide = 288

/// A picture's marks, and the picture made small, with nothing (0) where it does not show the subject.
struct Described {
    let plane: Plane, area: Plane?, found: [Mark], small: Plane, shown: [UInt8]

    init(_ image: CGImage, _ limit: Int, subject: Bool) throws {
        plane = try lightness(image)
        area = subject ? subjectArea(image) : nil
        found = marks(plane, limit, area)
        let small = try reduced(plane, smallSide), area = area
        self.small = small
        shown = small.v.indices.map { i in
            if let area, area.v[(i / small.w) * area.h / small.h * area.w + (i % small.w) * area.w / small.w] <= 0.5 { return 0 }
            return UInt8(max(1, min(255, (small.v[i] * 255).rounded())))
        }
    }
}

/// An image's marks as a file holds them: "CMK2", the counts, each mark's place, size, and direction with the image's
/// height as one, each mark's look, and the picture made small.
func marksData(_ seen: Described) -> Data {
    var data = Data("CMK2".utf8)
    func put<T>(_ v: T) { withUnsafeBytes(of: v) { data.append(contentsOf: $0) } }
    for n in [seen.found.count, seen.plane.w, seen.plane.h, seen.small.w, seen.small.h] { put(Int32(n)) }
    let H = Float(seen.plane.h)
    for m in seen.found { put(m.x / H); put(m.y / H); put(m.size / H); put(m.angle) }
    for m in seen.found { data.append(contentsOf: m.look) }
    data.append(contentsOf: seen.shown)
    return data
}

/// Each image's marks, written to a file of their own.
func markFiles(_ url: URL) throws -> [String: Any] {
    let job = try JSONDecoder().decode(MarkJob.self, from: Data(contentsOf: url))
    var rows: [[String: Any]] = []
    for item in job.images {
        autoreleasepool {
            do {
                let source = try photoSource(URL(fileURLWithPath: item.path))
                let options: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true,
                                                kCGImageSourceCreateThumbnailWithTransform: true,
                                                kCGImageSourceThumbnailMaxPixelSize: job.side]
                guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { throw MediaError.image }
                let seen = try Described(image, job.limit, subject: item.subject), plane = seen.plane
                try marksData(seen).write(to: URL(fileURLWithPath: item.out), options: .atomic)
                rows.append(["marks": seen.found.count, "width": plane.w, "height": plane.h, "sharp": sharpness(plane), "subject": seen.area.map { Double($0.v.reduce(0, +)) / Double($0.v.count) } ?? -1])
            } catch {
                rows.append(["error": (error as? MediaError)?.rawValue ?? error.localizedDescription])
            }
        }
    }
    return ["images": rows]
}

func reduced(_ p: Plane, _ smallSide: Int) throws -> Plane {
    let k = min(1, Double(smallSide) / Double(max(p.w, p.h)))
    let w = max(8, Int((Double(p.w) * k).rounded())), h = max(8, Int((Double(p.h) * k).rounded()))
    var out = Plane(w: w, h: h, v: .init(repeating: 0, count: w * h))
    p.v.withUnsafeBufferPointer { a in out.v.withUnsafeMutableBufferPointer { b in
        var from = vImage_Buffer(data: UnsafeMutableRawPointer(mutating: a.baseAddress!), height: vImagePixelCount(p.h), width: vImagePixelCount(p.w), rowBytes: p.w * 4)
        var to = vImage_Buffer(data: b.baseAddress!, height: vImagePixelCount(h), width: vImagePixelCount(w), rowBytes: w * 4)
        vImageScale_PlanarF(&from, &to, nil, vImage_Flags(kvImageHighQualityResampling))
    } }
    return out
}

/// How much of the finest detail the picture holds beside its coarser detail: near 1 in focus, near 0 when blurred.
func sharpness(_ p: Plane) -> Double {
    let one = blurred(p, 0.7), two = blurred(p, 1.4), four = blurred(p, 2.8)
    func energy(_ a: Plane, _ b: Plane) -> Double {
        var d = [Float](repeating: 0, count: a.v.count), sum: Float = 0
        vDSP_vsub(b.v, 1, a.v, 1, &d, 1, vDSP_Length(d.count))
        vDSP_measqv(d, 1, &sum, vDSP_Length(d.count))
        return Double(sum)
    }
    let fine = energy(one, two), coarse = energy(two, four)
    return fine + coarse > 0 ? sqrt(fine / (fine + coarse)) : 0
}

/// A view's marks, read back from their file.
final class Marked {
    let n: Int, aspect: Float, small: Plane, coarse: Plane
    let x: [Float], y: [Float], size: [Float], angle: [Float]
    let looks: [Float]
    let covered: [Bool]  // where something on the glass lies, in the small picture's pixels; empty when nothing does
    lazy var mirrored: [Float] = {
        // A mirror image turns each look over its own direction: the rows change places, and each line its sense.
        var out = [Float](repeating: 0, count: looks.count)
        for m in 0..<n { for r in 0..<cells { for c in 0..<cells { for o in 0..<lines {
            out[m * lookSize + (r * cells + c) * lines + o] = looks[m * lookSize + ((cells - 1 - r) * cells + c) * lines + (lines - o) % lines]
        } } } }
        return out
    }()

    /// Whether the view shows its subject at a point, in heights of the view.
    func shows(_ px: Float, _ py: Float) -> Bool {
        let c = Int(px * Float(small.h)), r = Int(py * Float(small.h))
        guard c >= 0 && r >= 0 && c < small.w && r < small.h && small.v[r * small.w + c] > 0 else { return false }
        return covered.isEmpty || !covered[r * small.w + c]
    }

    /// The same view and marks, with more of the picture covered.
    init(_ m: Marked, covered: [Bool]) {
        n = m.n; aspect = m.aspect; small = m.small; coarse = m.coarse
        x = m.x; y = m.y; size = m.size; angle = m.angle; looks = m.looks
        self.covered = covered
    }

    /// What lies outside the instrument's round field, and its edge: dark, and reaching in from the sides of the picture.
    /// Empty where the picture has no such edge.
    lazy var outside: [Bool] = {
        let w = small.w, h = small.h
        var dark = [Bool](repeating: false, count: w * h), next: [Int] = []
        func reach(_ i: Int) { if !dark[i] && small.v[i] < 40 { dark[i] = true; next.append(i) } }
        for x in 0..<w { reach(x); reach((h - 1) * w + x) }
        for y in 0..<h { reach(y * w); reach(y * w + w - 1) }
        while let i = next.popLast() {
            if i % w > 0 { reach(i - 1) }
            if i % w < w - 1 { reach(i + 1) }
            if i >= w { reach(i - w) }
            if i < w * (h - 1) { reach(i + w) }
        }
        guard dark.lazy.filter({ $0 }).count * 50 >= w * h else { return [] }
        let wide = blurred(Plane(w: w, h: h, v: dark.map { $0 ? 1 : 0 }), Double(h) * 0.02)
        return wide.v.map { $0 > 0.05 }
    }()

    /// The marks of a picture that was just described, as its file would give them back.
    init(_ seen: Described) {
        let H = Float(seen.plane.h)
        n = seen.found.count
        aspect = Float(seen.plane.w) / H
        x = seen.found.map { $0.x / H }; y = seen.found.map { $0.y / H }; size = seen.found.map { $0.size / H }; angle = seen.found.map { $0.angle }
        looks = seen.found.flatMap { $0.look.map { Float($0) / 512 } }
        small = Plane(w: seen.small.w, h: seen.small.h, v: seen.shown.map(Float.init))
        coarse = blurred(small, 1.6)
        covered = []
    }

    init?(_ path: String) {
        guard let data = FileManager.default.contents(atPath: path), data.count >= 24, data.prefix(4) == Data("CMK2".utf8) else { return nil }
        func int(_ i: Int) -> Int { data.withUnsafeBytes { Int($0.loadUnaligned(fromByteOffset: 4 + 4 * i, as: Int32.self)) } }
        let n = int(0), w = int(1), h = int(2), sw = int(3), sh = int(4)
        guard n >= 0, w > 0, h > 0, sw > 0, sh > 0, data.count == 24 + n * (16 + lookSize) + sw * sh else { return nil }
        self.n = n
        aspect = Float(w) / Float(h)
        func column(_ k: Int) -> [Float] { data.withUnsafeBytes { p in (0..<n).map { p.loadUnaligned(fromByteOffset: 24 + 16 * $0 + 4 * k, as: Float.self) } } }
        x = column(0); y = column(1); size = column(2); angle = column(3)
        var f = [Float](repeating: 0, count: n * lookSize), g = [Float](repeating: 0, count: sw * sh)
        data.withUnsafeBytes { p in
            let from = p.baseAddress!.assumingMemoryBound(to: UInt8.self) + 24 + 16 * n
            vDSP_vfltu8(from, 1, &f, 1, vDSP_Length(f.count))
            vDSP_vfltu8(from + n * lookSize, 1, &g, 1, vDSP_Length(g.count))
        }
        var k: Float = 1 / 512
        vDSP_vsmul(f, 1, &k, &f, 1, vDSP_Length(f.count))
        looks = f
        small = Plane(w: sw, h: sh, v: g)
        coarse = blurred(small, 1.6)
        covered = []
    }
}

/// A place on a view and the room around it, in heights of the view.
struct Spot { let x: Float, y: Float, room: Float }

/// Which pixels of a picture lie within the room of any of these places, or did before.
func laidOver(_ p: Plane, _ spots: [Spot], _ before: [Bool]) -> [Bool] {
    var out = before.isEmpty ? [Bool](repeating: false, count: p.w * p.h) : before
    let H = Float(p.h)
    for s in spots {
        let reach = s.room * H, cx = s.x * H - 0.5, cy = s.y * H - 0.5
        let x0 = max(0, Int((cx - reach).rounded(.up))), x1 = min(p.w - 1, Int((cx + reach).rounded(.down)))
        let y0 = max(0, Int((cy - reach).rounded(.up))), y1 = min(p.h - 1, Int((cy + reach).rounded(.down)))
        guard x0 <= x1, y0 <= y1 else { continue }
        for y in y0...y1 { for x in x0...x1 where hypot(Float(x) - cx, Float(y) - cy) <= reach { out[y * p.w + x] = true } }
    }
    return out
}

let glassSeen: Float = 0.25      // the least contrast that shows anything, of 255
let glassFewer = 16              // marks that agree on a move of another kind before it needs no more than that
let glassPlain = 24              // marks a fit needs where nothing else is to be seen, or another group is borne out as well
let glassFew = 6                 // marks that stay in place together before they are taken for something on the glass
let glassAway: Float = 0.08      // the most such a mark moves when the glass is taken off and put on again, in heights
let glassTurn: Float = 0.14      // and the most it turns, in radians
let glassSize: Float = 0.04      // how far a fit on a few of the glass's marks may miss that the glass keeps its size
let glassGrown: Float = 0.08     // how much nearer or farther a subject that hardly moved may be held
let glassReach: Float = 0.008    // how near its counterpart one move of the glass must put a mark
let glassAlike: Float = 0.75     // how alike the looks of the two are
let glassRoom: Float = 0.03      // what lies this near one of them is left out with it
let glassOdd: Float = 1.5        // the marks that lie as one move says by chance, once those that look less alike are passed over
let glassRest = 0.6              // half the picture's parts agree at least this much beside them where it is the subject that stays
let glassMore = 0.035            // and more than beside every other group by this, or either may be the glass's
let glassMany = 64               // marks a fit needs before no move near it is tried against it
let glassNear = Near(away: 0.2, reach: 0.03, room: 0.1, ratio: 0.92)  // how marks are looked for where a fit puts them
let glassChance = -5.0           // and they bear it out where chance would give as many less often than this power of ten
let glassOff = 6                 // with this many of them off any one line
let glassMiss = 2                // each within so many of 144 rows of its place, since no surface lies quite as flat as a fit says

/// What two views through one instrument show of what lies on its glass, such as a scale, dust, or a label: the views with
/// those places covered, and the marks of each that are the glass's. No other mark is lost by it.
struct Glass {
    var a: Marked, b: Marked, inA: [Bool], inB: [Bool]
    /// The moves of the groups that are borne out, and how much the pictures agree beside each.
    var stayed: [(t: Carried, rest: Double)] = []
    let bar: Float

    /// Such marks stay in place, or move a little together, while the rest of the picture changes. Where the rest stays with
    /// them, it is the subject that hardly moved: its marks are kept, and what moved otherwise is looked for among the others.
    init(_ a: Marked, _ b: Marked) {
        self.a = a; self.b = b
        inA = [Bool](repeating: false, count: a.n); inB = [Bool](repeating: false, count: b.n)
        bar = aboveChance(a, b)
        if !a.outside.isEmpty && !b.outside.isEmpty { self.a = Marked(a, covered: a.outside); self.b = Marked(b, covered: b.outside) }
        var known = Set<SIMD2<Float>>()
        for _ in 0..<4 {
            guard let (t, places) = staying(a, b, bar: bar, but: known) else { break }
            let rest = agreeBeside(self.a, self.b, t, places, closely: true)
            if rest < glassRest { leave(places) } else if !rest.isNaN { stayed.append((t, rest)) }
            known.formUnion(places.map { SIMD2(a.x[$0.i], a.y[$0.i]) })
        }
    }

    /// These are the glass's.
    mutating func leave(_ places: [(i: Int, j: Int)]) {
        func covered(_ m: Marked, _ at: [Int], _ on: inout [Bool]) -> Marked {
            for i in 0..<m.n where !on[i] { on[i] = at.contains { hypot(m.x[$0] - m.x[i], m.y[$0] - m.y[i]) < glassReach } }
            return Marked(m, covered: laidOver(m.small, at.map { Spot(x: m.x[$0], y: m.y[$0], room: max(glassRoom, 3 * m.size[$0])) }, m.covered))
        }
        a = covered(a, places.map { $0.i }, &inA)
        b = covered(b, places.map { $0.j }, &inB)
    }
}

/// The marks of two views that look alike, within `far` of where a move puts them: hardly turned, about one size, and more
/// alike than chance makes them (`bar`).
func alike(_ a: Marked, _ b: Marked, _ t: Carried, from near: Float = 0, to far: Float, bar: Float, but known: Set<SIMD2<Float>> = []) -> [(i: Int, j: Int, look: Float)] {
    func cell(_ x: Float, _ y: Float) -> SIMD2<Int32> { SIMD2(Int32((x / glassAway).rounded(.down)), Int32((y / glassAway).rounded(.down))) }
    let at = Dictionary(grouping: 0..<b.n) { cell(b.x[$0], b.y[$0]) }, turn = atan2(t.ai, t.ar), wide = Int32((far / glassAway).rounded(.up))
    var out: [(i: Int, j: Int, look: Float)] = []
    a.looks.withUnsafeBufferPointer { la in b.looks.withUnsafeBufferPointer { lb in
        for i in 0..<a.n where !known.contains(SIMD2(a.x[i], a.y[i])) {
            let u = t.ar * a.x[i] - t.ai * a.y[i] + t.br, v = t.ai * a.x[i] + t.ar * a.y[i] + t.bi, here = cell(u, v)
            for r in -wide...wide { for c in -wide...wide { for j in at[here &+ SIMD2(c, r)] ?? [] {
                let dx = b.x[j] - u, dy = b.y[j] - v, off = dx * dx + dy * dy
                if off > far * far || off < near * near || abs(b.size[j] - a.size[i]) > 0.25 * a.size[i] { continue }
                var d = abs(b.angle[j] - a.angle[i] - turn).truncatingRemainder(dividingBy: 2 * .pi)
                if d > .pi { d = 2 * .pi - d }
                if d > glassTurn + 0.1 { continue }
                var look: Float = 0
                vDSP_dotpr(la.baseAddress! + i * lookSize, 1, lb.baseAddress! + j * lookSize, 1, &look, vDSP_Length(lookSize))
                if look > bar { out.append((i, j, look)) }
            } } }
        }
    } }
    return out
}

let still = Carried(ar: 1, ai: 0, br: 0, bi: 0)

/// How alike two marks have to be before it says anything that one lies where the other did. On a fine, even surface most
/// marks look like one near them, so the bar is where few of those too far apart to be one mark reach it.
func aboveChance(_ a: Marked, _ b: Marked) -> Float {
    let looks = alike(a, b, still, from: 2 * glassAway, to: 3 * glassAway, bar: glassAlike).map { $0.look }
    let few = Int(5 * glassAway * glassAway / (glassReach * glassReach) * glassOdd)
    return looks.count <= few ? glassAlike : looks.sorted(by: >)[few]
}

/// How much the rest of two views through one instrument agrees with a fit most of whose marks moved no more than the
/// glass's may, since what is left of those can still agree on one. Every mark that lies as the fit says is left out, not
/// only those it rests on. Nil for any other fit.
func besideFit(_ glass: Glass, _ t: Carried, moved: [Float]) -> Double? {
    guard abs(atan2(t.ai, t.ar)) <= glassTurn, abs(hypot(t.ar, t.ai) - 1) <= glassSize, moved.filter({ $0 < 1.2 * glassAway }).count * 5 >= moved.count * 3 else { return nil }
    return rests(glass, t, moved.count)
}

/// How much the pictures agree with a fit beside the marks that lie as it says.
func rests(_ glass: Glass, _ t: Carried, _ count: Int) -> Double {
    let places = alike(glass.a, glass.b, t, to: 1.5 * glassReach, bar: glass.bar).map { (i: $0.i, j: $0.j) }
    return agreeBeside(glass.a, glass.b, t, places, closely: count < glassMany)
}

/// Whether more marks are found near where a fit puts them than chance would give, off any one line, that lie as it says:
/// those that agree on another move near it bear that one out, and not this.
func borneOut(_ a: Marked, _ b: Marked, _ t: Carried, glass: Glass) -> Bool {
    let row = fittedNear(a, b, t, (b.aspect / 2, 0.5), sqrt(b.aspect), glassNear, glass: glass)
    guard let chance = row["log_chance"] as? Double, chance <= glassChance, let spots = row["spots"] as? [[Int]],
          let turn = row["a"] as? [Double], let shift = row["b"] as? [Double],
          near(Carried(ar: Float(turn[0]), ai: Float(turn[1]), br: Float(shift[0]), bi: Float(shift[1])), t, a.aspect, glassRoom) else { return false }
    let x = spots.map { Float($0[0]) / 1000 }, y = spots.map { Float($0[1]) / 1000 }
    return offLine(x, y, 0.03 * hypot((x.max() ?? 0) - (x.min() ?? 0), (y.max() ?? 0) - (y.min() ?? 0))) >= glassOff
}

/// Whether a fit on this many marks that moves no more than the glass may is the glass's, or cannot be told from it. On a
/// plain subject what is left of a scale can agree as well as the few marks there are.
func onGlass(_ glass: Glass, _ t: Carried, _ rest: Double, _ count: Int) -> Bool {
    if rest.isNaN || rest < glassRest { return rest.isNaN ? count < glassPlain : true }
    var here = rest, other = 0.0
    for one in glass.stayed { if near(one.t, t, glass.a.aspect, glassRoom) { here = max(here, one.rest) } else { other = max(other, one.rest) } }
    return count < glassPlain && other > here - glassMore
}

/// The marks of two views that stay in place under one small move, and that move, but for those at the places already
/// known in the first: nil where chance could give as many.
func staying(_ a: Marked, _ b: Marked, bar: Float, but known: Set<SIMD2<Float>>) -> (Carried, [(i: Int, j: Int)])? {
    let pairs = alike(a, b, still, to: glassAway, bar: bar, but: known).map { (i: $0.i, j: $0.j) }
    guard pairs.count >= glassFew else { return nil }
    let ax = pairs.map { a.x[$0.i] }, ay = pairs.map { a.y[$0.i] }, bx = pairs.map { b.x[$0.j] }, by = pairs.map { b.y[$0.j] }
    func agreeing(_ t: Carried, _ within: Float) -> [Int] {
        pairs.indices.filter {
            let ex = t.ar * ax[$0] - t.ai * ay[$0] + t.br - bx[$0], ey = t.ai * ax[$0] + t.ar * ay[$0] + t.bi - by[$0]
            return ex * ex + ey * ey < within * within
        }
    }
    /// The turn, shift, and scale: the glass keeps its size, and a subject held a little nearer has to be known whole.
    func settled(_ some: [Int]) -> Carried {
        let n = Float(some.count)
        var mx: Float = 0, my: Float = 0, nx: Float = 0, ny: Float = 0, re: Float = 0, im: Float = 0, d: Float = 0
        for k in some { mx += ax[k] / n; my += ay[k] / n; nx += bx[k] / n; ny += by[k] / n }
        for k in some {
            let px = ax[k] - mx, py = ay[k] - my, qx = bx[k] - nx, qy = by[k] - ny
            re += px * qx + py * qy; im += px * qy - py * qx; d += px * px + py * py
        }
        let turn = max(-glassTurn, min(glassTurn, re > 0 ? atan2(im, re) : 0))
        let k = d > 1e-9 ? max(1 - glassGrown, min(1 + glassGrown, hypot(re, im) / d)) : 1, c = k * cos(turn), s = k * sin(turn)
        return Carried(ar: c, ai: s, br: nx - (c * mx - s * my), bi: ny - (s * mx + c * my))
    }
    func places(_ some: [Int]) -> [Int] {
        var out: [Int] = []
        for n in some where !out.contains(where: { hypot(ax[$0] - ax[n], ay[$0] - ay[n]) < 1e-5 || hypot(bx[$0] - bx[n], by[$0] - by[n]) < 1e-5 }) { out.append(n) }
        return out
    }
    var best: Carried?, held = 0
    for n in stride(from: 0, to: pairs.count, by: max(1, pairs.count / 300)) {
        var t = Carried(ar: 1, ai: 0, br: bx[n] - ax[n], bi: by[n] - ay[n]), some = agreeing(t, 0.025)
        for within in [0.014, glassReach, glassReach / 2, glassReach / 2] {
            if some.count <= held { break }
            t = settled(some)
            some = agreeing(t, within)
        }
        if some.count > held { held = some.count; best = t }
    }
    guard let t = best else { return nil }
    let some = agreeing(t, glassReach), count = places(some).count
    // Two that do not belong together land this near by chance about so often, for any of the moves tried.
    let odds = Double(glassReach * glassReach / (glassAway * glassAway))
    guard count >= glassFew, Double(count) > 4 + 8 * Double(pairs.count) * odds else { return nil }
    return (t, some.map { pairs[$0] })
}

/// How much two views agree under a move, away from the marks that lie as it says: how alike their middle detail is in half
/// of the picture's parts at least. Not a number where next to nothing is to be seen beside those marks.
/// Looked at `closely`, it is -1 where more of the parts suit a move near this one better.
func agreeBeside(_ a: Marked, _ b: Marked, _ t: Carried, _ places: [(i: Int, j: Int)], closely: Bool = false) -> Double {
    let rows = 144, cols = max(16, min(320, Int(Float(rows) * b.aspect))), part = 12, k2 = t.ar * t.ar + t.ai * t.ai
    let marked = laidOver(Plane(w: cols, h: rows, v: []), places.map { Spot(x: b.x[$0.j], y: b.y[$0.j], room: max(2 * glassRoom, 4 * b.size[$0.j])) }, [])
    var va = [Float](repeating: 0, count: rows * cols), vb = va, on = va, shown = 0
    for r in 0..<rows { for c in 0..<cols {
        let wx = (Float(c) + 0.5) / Float(rows), wy = (Float(r) + 0.5) / Float(rows), dx = wx - t.br, dy = wy - t.bi
        let ux = (t.ar * dx + t.ai * dy) / k2, uy = (t.ar * dy - t.ai * dx) / k2
        guard let p = sampled(a.small, ux * Float(a.small.h) - 0.5, uy * Float(a.small.h) - 0.5), let q = sampled(b.small, wx * Float(b.small.h) - 0.5, wy * Float(b.small.h) - 0.5),
              a.shows(ux, uy), b.shows(wx, wy) else { continue }
        va[r * cols + c] = p; vb[r * cols + c] = q; on[r * cols + c] = 1
        shown += 1
    } }
    typealias Seen = (on: [Float], a: [Float], b: [Float])
    func middle(_ on: [Float]) -> Seen {
        func smooth(_ v: [Float], _ sigma: Double) -> [Float] { blurred(Plane(w: cols, h: rows, v: v), sigma).v }
        let near = smooth(on, 1.6), wide = smooth(on, 6)
        func detail(_ v: [Float]) -> [Float] {
            let v = v.indices.map { on[$0] > 0 ? v[$0] : 0 }, fine = smooth(v, 1.6), broad = smooth(v, 6)
            return v.indices.map { on[$0] > 0 ? fine[$0] / near[$0] - broad[$0] / wide[$0] : 0 }
        }
        return (on, detail(va), detail(vb))
    }
    /// Part by part, how alike the two are with the second moved by so many rows and columns, and how much there is to see.
    func parted(_ s: Seen, _ down: Int, _ right: Int, by step: Int = 1) -> [(alike: Float, much: Float)?] {
        var parts: [(alike: Float, much: Float)?] = []
        for r in stride(from: 0, to: rows, by: part) { for c in stride(from: 0, to: cols, by: part) {
            var ab: Float = 0, aa: Float = 0, bb: Float = 0, n = 0
            for y in stride(from: max(r, -down), to: min(rows, r + part, rows - down), by: step) { for x in stride(from: max(c, -right), to: min(cols, c + part, cols - right), by: step) {
                let i = y * cols + x, j = i + down * cols + right
                if s.on[i] == 0 || s.on[j] == 0 { continue }
                let p = s.a[i], q = s.b[j]
                ab += p * q; aa += p * p; bb += q * q; n += 1
            } }
            parts.append(n * step * step >= part * part / 3 && aa > 0 && bb > 0 ? (ab / sqrt(aa * bb), sqrt((aa + bb) / Float(n))) : nil)
        } }
        return parts
    }
    // Where the marks lie over most of the picture they are no print's, and the whole of it is compared.
    let beside = on.indices.map { marked[$0] ? 0 : on[$0] }, bare = beside.lazy.filter { $0 > 0 }.count * 3 >= shown
    // The light of the instrument stays with its glass too, in glints and a falling off, and is strong where it lies. So each
    // part that shows anything has one say, and half of them have to agree.
    let seen = middle(bare ? beside : on)
    var best = [Float](repeating: -1, count: parted(seen, 0, 0).count)
    for down in -glassMiss...glassMiss { for right in -glassMiss...glassMiss {
        for (n, one) in parted(seen, down, right).enumerated() { if let one, one.much > glassSeen { best[n] = max(best[n], one.alike) } }
    } }
    let parts = best.filter { $0 > -1 }.sorted()
    guard parts.count >= 8 else { return .nan }
    // Something large lies partly over itself a little way off too, and a print's own move then finds some agreement. So
    // each part has a vote on whether a move near this one suits it better: a print lies in the fewer of them.
    if closely {
        let whole = middle(on), here = parted(whole, 0, 0, by: 2)
        for far in [3, 4, 8, 12] { for way in 0..<9 where way != 4 {
            let down = (way / 3 - 1) * far, right = (way % 3 - 1) * far
            var better = 0, worse = 0
            for (one, two) in zip(here, parted(whole, down, right, by: 2)) {
                guard let one, let two, one.much > glassSeen, two.much > glassSeen else { continue }
                if two.alike > one.alike + 0.1 { better += 1 } else if one.alike > two.alike + 0.1 { worse += 1 }
            }
            if better > 2 * worse && better * 7 > here.count { return -1 }
        } }
    }
    return Double(parts[parts.count / 2])
}

func place(of value: Float, in row: UnsafePointer<Float>, _ n: Int) -> Int {
    var i = 0
    while i + 16 <= n {
        if any(UnsafeRawPointer(row + i).loadUnaligned(as: SIMD16<Float>.self) .== value) { break }
        i += 16
    }
    while i < n - 1 && row[i] != value { i += 1 }
    return i
}

struct Carried { var ar: Float, ai: Float, br: Float, bi: Float }

/// The turn, scale, and shift that carry one view onto another, from marks of the two that look alike. Each pair of
/// marks proposes one by itself, from the places, sizes, and directions of its two marks; the one most others agree
/// with is settled by least squares.
/// One that is the glass's gives way to the next best.
func fitted(_ a: Marked, _ b: Marked, _ mirror: Bool, _ ratio: Float, _ reach: Float, glass: Glass? = nil) -> [String: Any]? {
    guard a.n >= 4, b.n >= 4 else { return nil }
    var pairs = matched(a, b, mirror, ratio)
    let whole = pairs
    if let glass { pairs.removeAll { glass.inA[$0.i] && glass.inB[$0.j] } }
    for _ in 0..<3 {
        let (row, refused) = settled(a, b, pairs, mirror, reach, glass: glass)
        guard let refused else {
            // What is left once the glass's marks are gone can agree by chance on a move no glass makes. Unless all the marks
            // say the same, a few of them need the pictures to agree too.
            if !mirror, let glass, pairs.count < whole.count, let row, row["rest"] == nil, let few = row["agree"] as? Int, few < glassFewer,
               let t = carried(row), rests(glass, t, few) < glassRest, !(settled(a, b, whole, mirror, reach, glass: nil).0.flatMap(carried).map { near($0, t, a.aspect, glassRoom) } ?? false) { break }
            return row
        }
        pairs.removeAll { hypot(refused.ar * a.x[$0.i] - refused.ai * a.y[$0.i] + refused.br - b.x[$0.j], refused.ai * a.x[$0.i] + refused.ar * a.y[$0.i] + refused.bi - b.y[$0.j]) < reach }
    }
    return ["pairs": whole.count, "agree": 0]
}

/// The move a row of numbers says.
func carried(_ row: [String: Any]) -> Carried? {
    guard let a = row["a"] as? [Double], let b = row["b"] as? [Double] else { return nil }
    return Carried(ar: Float(a[0]), ai: Float(a[1]), br: Float(b[0]), bi: Float(b[1]))
}

/// Whether two moves lay a view alike.
func near(_ t: Carried, _ u: Carried, _ aspect: Float, _ room: Float) -> Bool {
    [(0, 0), (aspect, 0), (0, 1), (aspect, 1)].allSatisfy { (x: Float, y: Float) in
        hypot((t.ar - u.ar) * x - (t.ai - u.ai) * y + t.br - u.br, (t.ai - u.ai) * x + (t.ar - u.ar) * y + t.bi - u.bi) < room
    }
}

/// The marks of two views that look more alike than any other place does, and how much more.
func matched(_ a: Marked, _ b: Marked, _ mirror: Bool, _ ratio: Float) -> [(i: Int, j: Int, gap: Float)] {
    var turned = [Float](repeating: 0, count: b.n * lookSize), alike = [Float](repeating: 0, count: a.n * b.n)
    vDSP_mtrans(b.looks, 1, &turned, 1, vDSP_Length(lookSize), vDSP_Length(b.n))
    vDSP_mmul(mirror ? a.mirrored : a.looks, 1, turned, 1, &alike, 1, vDSP_Length(a.n), vDSP_Length(b.n), vDSP_Length(lookSize))
    var pairs: [(i: Int, j: Int, gap: Float)] = [], beside: [(Int, Float)] = []
    alike.withUnsafeMutableBufferPointer { s in
        let base = s.baseAddress!, wide = vDSP_Length(b.n)
        var most = [Float](repeating: -1, count: b.n), top: Float = 0
        most.withUnsafeMutableBufferPointer { m in for i in 0..<a.n { vDSP_vmax(base + i * b.n, 1, m.baseAddress!, 1, m.baseAddress!, 1, wide) } }
        for i in 0..<a.n {
            let row = base + i * b.n
            vDSP_maxv(row, 1, &top, wide)
            let best = top, j = place(of: best, in: row, b.n)
            // A place described in two directions holds two marks, one after the other: either answers for it.
            if best < most[j] {
                guard [i - 1, i + 1].contains(where: { $0 >= 0 && $0 < a.n && base[$0 * b.n + j] == most[j] && a.x[$0] == a.x[i] && a.y[$0] == a.y[i] })
                else { continue }
            }
            // The next best is sought away from the best: the same place at another size is no rival to it.
            let clear = 2 * b.size[j]
            for k in 0..<b.n where abs(b.x[k] - b.x[j]) <= clear && abs(b.y[k] - b.y[j]) <= clear { beside.append((k, row[k])); row[k] = -1 }
            vDSP_maxv(row, 1, &top, wide)
            for (k, v) in beside { row[k] = v }
            beside.removeAll(keepingCapacity: true)
            let near = max(0, 2 - 2 * best), other = max(1e-6, 2 - 2 * top)
            if near < ratio * ratio * other { pairs.append((i, j, sqrt(near / other))) }
        }
    }
    return pairs
}

/// The fit most of these pairs of marks agree with, or the one that was refused for being the glass's.
func settled(_ a: Marked, _ b: Marked, _ pairs: [(i: Int, j: Int, gap: Float)], _ mirror: Bool, _ reach: Float, glass: Glass?) -> ([String: Any]?, refused: Carried?) {
    let m = pairs.count
    guard m >= 4 else { return (["pairs": m, "agree": 0], nil) }
    let ax = pairs.map { mirror ? -a.x[$0.i] : a.x[$0.i] }, ay = pairs.map { a.y[$0.i] }
    let bx = pairs.map { b.x[$0.j] }, by = pairs.map { b.y[$0.j] }
    let way = pairs.map { p -> Float in
        var d = b.angle[p.j] - (mirror ? .pi - a.angle[p.i] : a.angle[p.i])
        while d > .pi { d -= 2 * .pi }
        while d <= -.pi { d += 2 * .pi }
        return d
    }
    let grow = pairs.map { log(b.size[$0.j] / a.size[$0.i]) }
    func agreeing(_ t: Carried, _ loose: Float, _ out: inout [Int]) -> Float {
        out.removeAll(keepingCapacity: true)
        let k = hypot(t.ar, t.ai), turn = atan2(t.ai, t.ar), size = log(k), r = loose * reach * min(1, k)
        var error: Float = 0
        for n in 0..<m {
            var d = way[n] - turn
            if d > .pi { d -= 2 * .pi } else if d < -.pi { d += 2 * .pi }
            if abs(d) > 0.45 || abs(grow[n] - size) > 0.5 { continue }
            let ex = t.ar * ax[n] - t.ai * ay[n] + t.br - bx[n], ey = t.ai * ax[n] + t.ar * ay[n] + t.bi - by[n]
            let e = ex * ex + ey * ey
            if e < r * r { out.append(n); error += e }
        }
        return error
    }
    func settled(_ some: [Int]) -> Carried? {
        let n = Float(some.count)
        var mx: Float = 0, my: Float = 0, nx: Float = 0, ny: Float = 0
        for k in some { mx += ax[k]; my += ay[k]; nx += bx[k]; ny += by[k] }
        mx /= n; my /= n; nx /= n; ny /= n
        var re: Float = 0, im: Float = 0, d: Float = 0
        for k in some {
            let px = ax[k] - mx, py = ay[k] - my, qx = bx[k] - nx, qy = by[k] - ny
            re += px * qx + py * qy; im += px * qy - py * qx; d += px * px + py * py
        }
        guard d > 1e-9 else { return nil }
        let r = re / d, i = im / d
        guard hypot(r, i) > 0.02, hypot(r, i) < 50 else { return nil }
        return Carried(ar: r, ai: i, br: nx - (r * mx - i * my), bi: ny - (i * mx + r * my))
    }
    var best: Carried?, held: [Int] = [], held2: [Int] = [], bestError: Float = 0, bestCount = 0
    for n in 0..<m {
        let k = exp(grow[n]), ar = k * cos(way[n]), ai = k * sin(way[n])
        var t = Carried(ar: ar, ai: ai, br: bx[n] - (ar * ax[n] - ai * ay[n]), bi: by[n] - (ai * ax[n] + ar * ay[n]))
        _ = agreeing(t, 3, &held)
        if held.count < max(4, bestCount) { continue }
        guard let u = settled(held) else { continue }
        t = u
        _ = agreeing(t, 1.5, &held)
        if held.count < 3 { continue }
        guard let v = settled(held) else { continue }
        t = v
        let error = agreeing(t, 1, &held2)
        if held2.count > bestCount || (held2.count == bestCount && error < bestError) { best = t; bestCount = held2.count; bestError = error }
    }
    guard var t = best, bestCount >= 4 else { return (["pairs": m, "agree": bestCount], nil) }
    for _ in 0..<3 { _ = agreeing(t, 1, &held); if held.count >= 4, let u = settled(held) { t = u } }
    _ = agreeing(t, 1, &held)
    // One place counts once, however many directions it was described in.
    var places: [Int] = []
    for n in held where !places.contains(where: { hypot(ax[$0] - ax[n], ay[$0] - ay[n]) < 1e-5 || hypot(bx[$0] - bx[n], by[$0] - by[n]) < 1e-5 }) { places.append(n) }
    let rest = mirror ? nil : glass.flatMap { besideFit($0, t, moved: places.map { hypot(ax[$0] - bx[$0], ay[$0] - by[$0]) }) }
    if let glass, let rest, onGlass(glass, t, rest, places.count) { return (nil, t) }
    var seen: [Int] = []
    for n in 0..<m where !seen.contains(where: { hypot(ax[$0] - ax[n], ay[$0] - ay[n]) < 1e-5 }) { seen.append(n) }
    let count = places.count, all = seen.count, k = hypot(t.ar, t.ai)
    // A pair that is not of one place lands within reach, at the right turn and size, about this often.
    let r = Double(reach * min(1, k)), odds = min(0.5, .pi * r * r / Double(b.aspect) * (0.9 / (2 * .pi)) * 0.35)
    var chance = log10(Double(m))
    if count >= 2 {
        var tail = 0.0
        for q in (count - 1)...max(count - 1, all - 1) {
            let e = lgamma(Double(all)) - lgamma(Double(q + 1)) - lgamma(Double(all - q)) + Double(q) * log(odds) + Double(all - 1 - q) * log1p(-odds)
            tail += exp(e)
            if q > count + 20 { break }
        }
        chance += log10(max(1e-300, tail))
    }
    let xs = places.map { bx[$0] }, ys = places.map { by[$0] }
    let across = max((xs.max() ?? 0) - (xs.min() ?? 0), 0), down = max((ys.max() ?? 0) - (ys.min() ?? 0), 0)
    let us = places.map { a.x[pairs[$0].i] }, vs = places.map { ay[$0] }
    func around(_ x: [Float], _ y: [Float]) -> [Double] { [x.min() ?? 0, y.min() ?? 0, x.max() ?? 0, y.max() ?? 0].map(Double.init) }
    // What lies on the glass is over another place of the subject in each view once that has moved, and hides how alike they are.
    var seenAlike = overlap(a, b, t, mirror)
    if let glass, !mirror { let clear = overlap(glass.a, glass.b, t, mirror); if clear.alike > seenAlike.alike { seenAlike = clear } }
    // Where hardly anything moved, a few marks can be the glass's though the pictures agree beside them, as two of one kind do.
    let bare = places.count < glassPlain && hypot(t.ar - 1, t.ai) < 0.02 && hypot(t.br, t.bi) < 0.02
    let compared: [String: Any] = rest.map { $0.isNaN || (bare && !(glass.map { borneOut(a, b, t, glass: $0) } ?? false)) ? [:] : ["rest": $0] } ?? [:]
    return (compared.merging(["pairs": all, "agree": count, "a": [Double(t.ar), Double(t.ai)], "b": [Double(t.br), Double(t.bi)], "mirror": mirror,
            "log_chance": chance, "spread": [Double(across), Double(down)], "from": around(us, vs), "on": around(xs, ys), "even": Double(evenness(xs, ys)), "off_line": offLine(xs, ys, 1.5 * reach * min(1, k)),
            "alike": seenAlike.alike, "parts": seenAlike.parts, "shared": seenAlike.shared]) { $1 }, nil)
}

/// How far points are from lying on one line, from 0 to 1.
func evenness(_ x: [Float], _ y: [Float]) -> Float {
    guard x.count > 2 else { return 0 }
    let n = Float(x.count), mx = x.reduce(0, +) / n, my = y.reduce(0, +) / n
    var xx: Float = 0, yy: Float = 0, xy: Float = 0
    for i in x.indices { xx += (x[i] - mx) * (x[i] - mx); yy += (y[i] - my) * (y[i] - my); xy += (x[i] - mx) * (y[i] - my) }
    let gap = sqrt(max(0, (xx - yy) * (xx - yy) + 4 * xy * xy))
    return xx + yy + gap > 0 ? sqrt(max(0, xx + yy - gap) / (xx + yy + gap)) : 0
}

/// How many points lie off whichever line holds the most of them. A printed scale, a hair, or a fold puts marks along one
/// line, and a line lies over any other: what is off it is what places a view.
func offLine(_ x: [Float], _ y: [Float], _ width: Float) -> Int {
    let some = stride(from: 0, to: x.count, by: max(1, x.count / 40)).map { $0 }
    var most = min(x.count, 2)
    for (n, i) in some.enumerated() { for j in some[(n + 1)...] {
        let dx = x[j] - x[i], dy = y[j] - y[i], length = hypot(dx, dy)
        if length < 1e-6 { continue }
        var on = 0
        for k in x.indices where abs((x[k] - x[i]) * dy - (y[k] - y[i]) * dx) <= width * length { on += 1 }
        most = max(most, on)
    } }
    return x.count - most
}

func sampled(_ p: Plane, _ x: Float, _ y: Float) -> Float? {
    guard x >= 0, y >= 0, x <= Float(p.w - 1), y <= Float(p.h - 1) else { return nil }
    let x0 = min(p.w - 2, Int(x)), y0 = min(p.h - 2, Int(y)), fx = x - Float(x0), fy = y - Float(y0), i = y0 * p.w + x0
    return (p.v[i] * (1 - fx) + p.v[i + 1] * fx) * (1 - fy) + (p.v[i + p.w] * (1 - fx) + p.v[i + p.w + 1] * fx) * fy
}

/// How alike the two pictures are where one lies over the other: the correlation of their middle detail over the whole of
/// it, the share of its parts where they agree, and how much of the smaller view is shared.
func overlap(_ a: Marked, _ b: Marked, _ t: Carried, _ mirror: Bool) -> (alike: Double, parts: Double, shared: Double) {
    let k2 = t.ar * t.ar + t.ai * t.ai, k = sqrt(k2)
    // Walk the smaller view on a grid, and look up the same place in both.
    let first = k < 1, aspect = first ? a.aspect : b.aspect, rows = 72, cols = max(8, min(160, Int(Float(rows) * aspect)))
    let pa = first && k < 0.5 ? a.coarse : a.small, pb = !first && k > 2 ? b.coarse : b.small
    var va = [Float](repeating: 0, count: rows * cols), vb = va, on = [Bool](repeating: false, count: rows * cols)
    var shared = 0
    for r in 0..<rows { for c in 0..<cols {
        var ux = (Float(c) + 0.5) / Float(cols) * aspect, uy = (Float(r) + 0.5) / Float(rows), wx = ux, wy = uy
        if first {
            let mx = mirror ? -ux : ux
            wx = t.ar * mx - t.ai * uy + t.br; wy = t.ai * mx + t.ar * uy + t.bi
        } else {
            let dx = wx - t.br, dy = wy - t.bi
            ux = (t.ar * dx + t.ai * dy) / k2; uy = (t.ar * dy - t.ai * dx) / k2
            if mirror { ux = -ux }
        }
        guard let p = sampled(pa, ux * Float(pa.h) - 0.5, uy * Float(pa.h) - 0.5), let q = sampled(pb, wx * Float(pb.h) - 0.5, wy * Float(pb.h) - 0.5),
              a.shows(ux, uy), b.shows(wx, wy) else { continue }
        va[r * cols + c] = p; vb[r * cols + c] = q; on[r * cols + c] = true
        shared += 1
    } }
    guard shared > 60 else { return (0, 0, Double(shared) / Double(rows * cols)) }
    func middle(_ v: [Float]) -> [Float] {
        var mean: Float = 0
        for i in v.indices where on[i] { mean += v[i] }
        mean /= Float(shared)
        let filled = Plane(w: cols, h: rows, v: v.indices.map { on[$0] ? v[$0] : mean })
        let fine = blurred(filled, 0.8), broad = blurred(filled, 6)
        return zip(fine.v, broad.v).map { $0 - $1 }
    }
    let da = middle(va), db = middle(vb)
    func correlation(_ some: [Int]) -> Float {
        var sa: Float = 0, sb: Float = 0
        for i in some { sa += da[i]; sb += db[i] }
        sa /= Float(some.count); sb /= Float(some.count)
        var ab: Float = 0, aa: Float = 0, bb: Float = 0
        for i in some { let p = da[i] - sa, q = db[i] - sb; ab += p * q; aa += p * p; bb += q * q }
        return aa > 0 && bb > 0 ? ab / sqrt(aa * bb) : 0
    }
    var good = 0, parts = 0
    let step = 18
    for r in stride(from: 0, to: rows, by: step) { for c in stride(from: 0, to: cols, by: step) {
        var some: [Int] = []
        for y in r..<min(rows, r + step) { for x in c..<min(cols, c + step) where on[y * cols + x] { some.append(y * cols + x) } }
        if some.count < step * step / 2 { continue }
        parts += 1
        if correlation(some) > 0.35 { good += 1 }
    } }
    return (Double(correlation(on.indices.filter { on[$0] })), parts > 0 ? Double(good) / Double(parts) : 0, Double(shared) / Double(rows * cols))
}

/// How alike the middle detail of two views is over one square part of the second, one view lying on the other as `t` has
/// it: nil where they do not both show enough of it.
func alikeNear(_ a: Marked, _ b: Marked, _ t: Carried, _ centre: (Float, Float), _ side: Float) -> Double? {
    let n = 48, k2 = t.ar * t.ar + t.ai * t.ai, k = sqrt(k2)
    let pa = k < 0.5 ? a.coarse : a.small, pb = k > 2 ? b.coarse : b.small
    var va = [Float](repeating: 0, count: n * n), vb = va, on = [Bool](repeating: false, count: n * n), shared: Float = 0
    for r in 0..<n { for c in 0..<n {
        let wx = centre.0 + side * ((Float(c) + 0.5) / Float(n) - 0.5), wy = centre.1 + side * ((Float(r) + 0.5) / Float(n) - 0.5)
        let dx = wx - t.br, dy = wy - t.bi, ux = (t.ar * dx + t.ai * dy) / k2, uy = (t.ar * dy - t.ai * dx) / k2
        guard let p = sampled(pa, ux * Float(pa.h) - 0.5, uy * Float(pa.h) - 0.5), let q = sampled(pb, wx * Float(pb.h) - 0.5, wy * Float(pb.h) - 0.5),
              a.shows(ux, uy), b.shows(wx, wy) else { continue }
        va[r * n + c] = p; vb[r * n + c] = q; on[r * n + c] = true
        shared += 1
    } }
    guard shared > Float(n * n) / 4 else { return nil }
    func middle(_ v: [Float]) -> [Float] {
        var mean: Float = 0
        for i in v.indices where on[i] { mean += v[i] / shared }
        let filled = Plane(w: n, h: n, v: v.indices.map { on[$0] ? v[$0] : mean }), fine = blurred(filled, 0.8), broad = blurred(filled, 5)
        var out = zip(fine.v, broad.v).map { $0 - $1 }, off: Float = 0
        for i in v.indices where on[i] { off += out[i] / shared }
        for i in v.indices { out[i] = on[i] ? out[i] - off : 0 }
        return out
    }
    let da = middle(va), db = middle(vb)
    var ab: Float = 0, aa: Float = 0, bb: Float = 0
    for i in da.indices { ab += da[i] * db[i]; aa += da[i] * da[i]; bb += db[i] * db[i] }
    return aa > 0 && bb > 0 ? Double(ab / sqrt(aa * bb)) : 0
}

struct FitJob: Decodable { let files: [String]; let pairs: [[Int]]; let mirror: Bool; let ratio: Float; let reach: Float; let enough: Double; let glass: [Bool]? }

/// The fit of each pair of views, both read from their files of marks. The mirrored fit is tried where the plain one has
/// more than `enough` (a power of ten) agreements like it to expect by chance. `glass` says which files are of views
/// through an instrument: between two of those, what lies on its glass is left out first.
func fitFiles(_ url: URL) throws -> [String: Any] {
    let job = try JSONDecoder().decode(FitJob.self, from: Data(contentsOf: url))
    if let glass = job.glass, glass.count != job.files.count { throw MediaError.arguments }
    var open: [Int: Marked] = [:], order: [Int] = [], rows: [Any] = []
    func marked(_ i: Int) -> Marked? {
        if let m = open[i] { return m }
        guard job.files.indices.contains(i), let m = Marked(job.files[i]) else { return nil }
        open[i] = m
        order.append(i)
        if order.count > 96 { open[order.removeFirst()] = nil }
        return m
    }
    for pair in job.pairs {
        autoreleasepool {
            guard pair.count == 2, let a = marked(pair[0]), let b = marked(pair[1]) else { rows.append(NSNull()); return }
            let glass = job.glass.map { $0[pair[0]] && $0[pair[1]] } ?? false ? Glass(a, b) : nil
            var found = fitted(a, b, false, job.ratio, job.reach, glass: glass)
            if job.mirror, found?["log_chance"] as? Double ?? 0 > job.enough, let other = fitted(a, b, true, job.ratio, job.reach),
               other["log_chance"] as? Double ?? 0 < found?["log_chance"] as? Double ?? 0 { found = other }
            rows.append(found ?? NSNull())
        }
    }
    return ["fits": rows]
}

/// How one view lies over another in one part of it, given about how the whole of it does. Only marks the guess puts near
/// each other are compared, so more of them can be told apart than over two whole views, and what they give holds where
/// the part is, though the subject turned or bent elsewhere. `centre` and `side` are the part, in heights of the second.
func fittedNear(_ a: Marked, _ b: Marked, _ guess: Carried, _ centre: (Float, Float), _ side: Float, _ job: Near, glass: Glass?) -> [String: Any] {
    let half = side * (0.5 + job.room), far = job.away * side, loose = job.reach * side
    let grown = log(hypot(guess.ar, guess.ai)), turn = atan2(guess.ai, guess.ar)
    func laid(_ t: Carried, _ x: Float, _ y: Float) -> (Float, Float) { (t.ar * x - t.ai * y + t.br, t.ai * x + t.ar * y + t.bi) }
    func inside(_ x: Float, _ y: Float) -> Bool { abs(x - centre.0) < half && abs(y - centre.1) < half }
    var mine: [(i: Int, x: Float, y: Float)] = []
    for i in 0..<a.n { let (x, y) = laid(guess, a.x[i], a.y[i]); if inside(x, y) { mine.append((i, x, y)) } }
    let theirs = (0..<b.n).filter { inside(b.x[$0], b.y[$0]) }
    // What lies on the glass says nothing of how much of the subject there is to find.
    let seen = min(mine.lazy.filter { glass?.inA[$0.i] != true }.count, theirs.lazy.filter { glass?.inB[$0] != true }.count)
    let none: [String: Any] = ["agree": 0, "seen": seen, "log_chance": 0.0, "spots": [[Int]]()]
    guard mine.count >= 4, theirs.count >= 4 else { return none }
    var most = [Float](repeating: -1, count: b.n), best: [(i: Int, j: Int, alike: Float, next: Float)] = []
    a.looks.withUnsafeBufferPointer { la in b.looks.withUnsafeBufferPointer { lb in
        var row: [(j: Int, alike: Float)] = []
        for (i, x, y) in mine {
            row.removeAll(keepingCapacity: true)
            for j in theirs where hypot(b.x[j] - x, b.y[j] - y) < far {
                var d = b.angle[j] - a.angle[i] - turn
                while d > .pi { d -= 2 * .pi }
                while d < -.pi { d += 2 * .pi }
                if abs(d) > 0.5 || abs(log(b.size[j] / a.size[i]) - grown) > 0.6 { continue }
                var alike: Float = 0
                vDSP_dotpr(la.baseAddress! + i * lookSize, 1, lb.baseAddress! + j * lookSize, 1, &alike, vDSP_Length(lookSize))
                most[j] = max(most[j], alike)
                row.append((j, alike))
            }
            guard let top = row.max(by: { $0.alike < $1.alike }) else { continue }
            let clear = 2 * b.size[top.j]
            let next = row.reduce(Float(-1)) { hypot(b.x[$1.j] - b.x[top.j], b.y[$1.j] - b.y[top.j]) < clear ? $0 : max($0, $1.alike) }
            best.append((i, top.j, top.alike, next))
        }
    } }
    if let glass { best.removeAll { glass.inA[$0.i] && glass.inB[$0.j] } }
    let pairs = best.filter { $0.alike > 0.55 && $0.alike >= most[$0.j] - 1e-6 && 1 - $0.alike < job.ratio * job.ratio * (1 - min($0.next, 0.999)) }
    guard pairs.count >= 5 else { return none }
    let ax = pairs.map { a.x[$0.i] }, ay = pairs.map { a.y[$0.i] }, bx = pairs.map { b.x[$0.j] }, by = pairs.map { b.y[$0.j] }
    func agreeing(_ t: Carried, _ within: Float) -> [Int] {
        pairs.indices.filter { let (x, y) = laid(t, ax[$0], ay[$0]); return hypot(x - bx[$0], y - by[$0]) < within }
    }
    func settled(_ some: [Int], _ much: [Float]? = nil) -> Carried? {
        let w = much ?? [Float](repeating: 1, count: pairs.count), n = some.reduce(Float(0)) { $0 + w[$1] }
        var mx: Float = 0, my: Float = 0, nx: Float = 0, ny: Float = 0, re: Float = 0, im: Float = 0, d: Float = 0
        for k in some { mx += w[k] * ax[k] / n; my += w[k] * ay[k] / n; nx += w[k] * bx[k] / n; ny += w[k] * by[k] / n }
        for k in some {
            let px = ax[k] - mx, py = ay[k] - my, qx = bx[k] - nx, qy = by[k] - ny
            re += w[k] * (px * qx + py * qy); im += w[k] * (px * qy - py * qx); d += w[k] * (px * px + py * py)
        }
        guard d > 1e-9 else { return nil }
        return Carried(ar: re / d, ai: im / d, br: nx - (re * mx - im * my) / d, bi: ny - (im * mx + re * my) / d)
    }
    var chosen: Carried?, held = 0
    for n in pairs.indices {
        let k = b.size[pairs[n].j] / a.size[pairs[n].i], way = b.angle[pairs[n].j] - a.angle[pairs[n].i]
        for (r, i) in [(k * cos(way), k * sin(way)), (guess.ar, guess.ai)] {
            var t = Carried(ar: r, ai: i, br: bx[n] - (r * ax[n] - i * ay[n]), bi: by[n] - (i * ax[n] + r * ay[n])), some = agreeing(t, 2 * loose)
            for within in [1.3 * loose, loose] {
                guard some.count >= 4, let u = settled(some) else { some = []; break }
                t = u
                some = agreeing(t, within)
            }
            if some.count > held { held = some.count; chosen = t }
        }
    }
    guard var t = chosen else { return none }
    var some = agreeing(t, loose)
    for _ in 0..<3 { guard some.count >= 4, let u = settled(some) else { return none }; t = u; some = agreeing(t, loose) }
    // One place counts once, however many directions it was described in.
    let spots = Set(some.map { SIMD2(ax[$0], ay[$0]) }), count = spots.count, all = Set(pairs.indices.map { SIMD2(ax[$0], ay[$0]) }).count
    guard count >= 5 else { return none }
    if let glass, let rest = besideFit(glass, t, moved: spots.map { q in some.first { SIMD2(ax[$0], ay[$0]) == q }.map { hypot(ax[$0] - bx[$0], ay[$0] - by[$0]) } ?? 0 }),
       onGlass(glass, t, rest, count) { return none }
    let odds = Double(job.reach * job.reach / (job.away * job.away))
    var tail = 0.0
    for q in (count - 2)..<max(count - 1, all) {  // two of them are spent on the fit itself
        tail += exp(lgamma(Double(all)) - lgamma(Double(q + 1)) - lgamma(Double(all - q)) + Double(q) * log(odds) + Double(all - 1 - q) * log1p(-odds))
        if q > count + 20 { break }
    }
    // Settled once more with each mark counting by how near the middle it is: the subject curves, and the middle is what
    // has to stay in place.
    let near = pairs.indices.map { exp(-4 * (pow(bx[$0] - centre.0, 2) + pow(by[$0] - centre.1, 2)) / (side * side)) }
    if let u = settled(some, near) { t = u }
    let n = some.reduce(Float(0)) { $0 + near[$1] }
    let mx = some.reduce(Float(0)) { $0 + near[$1] * bx[$1] } / n, my = some.reduce(Float(0)) { $0 + near[$1] * by[$1] } / n
    let spread = sqrt(some.reduce(Float(0)) { $0 + near[$1] * ((bx[$1] - mx) * (bx[$1] - mx) + (by[$1] - my) * (by[$1] - my)) } / n)
    return ["agree": count, "seen": seen, "pairs": all, "a": [Double(t.ar), Double(t.ai)], "b": [Double(t.br), Double(t.bi)],
            "log_chance": log10(Double(all) * max(1e-300, tail)), "alike": alikeNear(a, b, t, centre, side) ?? NSNull(), "middle": [Double(mx), Double(my)], "spread": Double(spread),
            // where on the second the marks that agree lie, to a thousandth
            "spots": Set(some.map { [Int((bx[$0] * 1000).rounded()), Int((by[$0] * 1000).rounded())] }).sorted { ($0[0], $0[1]) < ($1[0], $1[1]) }]
}

/// How alike the middle detail of two views is in half of the parts they share, under a move: nil where too little shows.
func alikeInHalf(_ a: Marked, _ b: Marked, _ t: Carried) -> Double? {
    // Looked at on the grid of whichever is smaller there.
    let k2 = t.ar * t.ar + t.ai * t.ai, ar = t.ar / k2, ai = -t.ai / k2
    let back = Carried(ar: ar, ai: ai, br: -(ar * t.br - ai * t.bi), bi: -(ai * t.br + ar * t.bi))
    let half = k2 < 1 ? agreeBeside(b, a, back, []) : agreeBeside(a, b, t, [])
    return half.isNaN ? nil : half
}

/// How far from its place a mark is looked for, how near it has to lie, and how much room there is around the part, in
/// sides of the part, and how much more alike than the next best it is.
struct Near { let away: Float, reach: Float, room: Float, ratio: Float }

struct NearJob: Decodable {
    struct Pair: Decodable { let of: [Int], a: [Float], b: [Float], centre: [Float], side: Float }
    let files: [String], pairs: [Pair], glass: [Bool]?, pictures: Bool?
    let away: Float, reach: Float, room: Float, ratio: Float  // the first three in sides of the part
}

/// The fit of each pair of views near one part of the second, from a guess at it.
func fitNearFiles(_ url: URL) throws -> [String: Any] {
    let job = try JSONDecoder().decode(NearJob.self, from: Data(contentsOf: url))
    if let glass = job.glass, glass.count != job.files.count { throw MediaError.arguments }
    var open: [Int: Marked] = [:], order: [Int] = [], rows: [Any] = []
    func marked(_ i: Int) -> Marked? {
        if let m = open[i] { return m }
        guard job.files.indices.contains(i), let m = Marked(job.files[i]) else { return nil }
        open[i] = m
        order.append(i)
        if order.count > 96 { open[order.removeFirst()] = nil }
        return m
    }
    for pair in job.pairs {
        autoreleasepool {
            guard pair.of.count == 2, pair.a.count == 2, pair.b.count == 2, pair.centre.count == 2, let a = marked(pair.of[0]), let b = marked(pair.of[1])
            else { rows.append(NSNull()); return }
            let glass = job.glass.map { $0[pair.of[0]] && $0[pair.of[1]] } ?? false ? Glass(a, b) : nil
            let guess = Carried(ar: pair.a[0], ai: pair.a[1], br: pair.b[0], bi: pair.b[1])
            var row = fittedNear(a, b, guess, (pair.centre[0], pair.centre[1]), pair.side, Near(away: job.away, reach: job.reach, room: job.room, ratio: job.ratio), glass: glass)
            if job.pictures == true, let half = alikeInHalf(glass?.a ?? a, glass?.b ?? b, guess) { row["half"] = half }
            rows.append(row)
        }
    }
    return ["fits": rows]
}

struct WarpJob: Decodable {
    let path: String, side: Int
    let corner: [Double], across: [Double], down: [Double]  // the window's corner and its two sides, in fractions of the view
    let empty: Int
}

/// A square picture of a window laid over a view at any turn, drawn from the original's pixels. What the view does not
/// show takes one neutral tone.
func warp(_ url: URL) throws -> [String: Any] {
    let job = try JSONDecoder().decode(WarpJob.self, from: Data(contentsOf: url))
    let source = try photoSource(URL(fileURLWithPath: job.path))
    guard job.side >= 16, job.side <= 4096, job.corner.count == 2, job.across.count == 2, job.down.count == 2,
          let p = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
          let pw = p[kCGImagePropertyPixelWidth] as? Int, let ph = p[kCGImagePropertyPixelHeight] as? Int else { throw MediaError.arguments }
    let turned = (5...8).contains(p[kCGImagePropertyOrientation] as? Int ?? 1), W = Double(turned ? ph : pw), H = Double(turned ? pw : ph)
    let side = max(hypot(job.across[0] * W, job.across[1] * H), hypot(job.down[0] * W, job.down[1] * H))
    guard side > 0 else { throw MediaError.arguments }
    let scale = min(1, 1.5 * Double(job.side) / side)
    let options: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true,
                                    kCGImageSourceThumbnailMaxPixelSize: max(16, Int((max(W, H) * scale).rounded()))]
    guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { throw MediaError.image }
    let n = Double(job.side), w = Double(image.width), h = Double(image.height)
    let own = image.colorSpace.flatMap { $0.model == .rgb ? $0 : nil } ?? CGColorSpaceCreateDeviceRGB()
    func canvas(_ space: CGColorSpace) -> CGContext? {
        CGContext(data: nil, width: job.side, height: job.side, bitsPerComponent: 8, bytesPerRow: 0, space: space, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)
    }
    guard let ctx = canvas(own) ?? canvas(CGColorSpaceCreateDeviceRGB()) else { throw MediaError.encoding }
    let tone = CGFloat(job.empty) / 255
    ctx.setFillColor(CGColor(gray: tone, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: n, height: n))
    ctx.interpolationQuality = .high
    // The window's axes in the view's pixels, y down; its inverse carries a pixel of the view onto the canvas.
    let ax = job.across[0] * w / n, ay = job.across[1] * h / n, dx = job.down[0] * w / n, dy = job.down[1] * h / n
    let det = ax * dy - dx * ay
    guard abs(det) > 1e-12 else { throw MediaError.arguments }
    let cx = job.corner[0] * w, cy = job.corner[1] * h
    let onto = CGAffineTransform(a: dy / det, b: -ay / det, c: -dx / det, d: ax / det, tx: (dx * cy - dy * cx) / det, ty: (ay * cx - ax * cy) / det)
    ctx.concatenate(CGAffineTransform(a: 1, b: 0, c: 0, d: -1, tx: 0, ty: n))
    ctx.concatenate(onto)
    ctx.concatenate(CGAffineTransform(a: 1, b: 0, c: 0, d: -1, tx: 0, ty: h))
    ctx.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
    guard let drawn = ctx.makeImage() else { throw MediaError.encoding }
    return try jpeg(drawn)
}

// ---------------------------------------------------------------- reading a clip for its steady, sharp moments

/// A small lightness copy of a frame at full, half, and quarter size, each evened out to a mean of 0 and a spread of 1,
/// so that a change of exposure is not taken for a movement.
struct Glance {
    var levels: [(w: Int, h: Int, v: [Float])] = []

    init(_ pixels: [UInt8], _ w: Int, _ h: Int) {
        var v = pixels.map(Float.init), w = w, h = h
        for level in 0..<3 {
            var even = v, mean: Float = 0, spread: Float = 0
            vDSP_normalize(v, 1, nil, 1, &mean, &spread, vDSP_Length(v.count))
            let scale = 1 / max(spread, 1)
            for i in 0..<v.count { even[i] = (v[i] - mean) * scale }
            levels.append((w, h, even))
            if level == 2 { break }
            let hw = w / 2, hh = h / 2
            var half = [Float](repeating: 0, count: hw * hh)
            for y in 0..<hh {
                for x in 0..<hw {
                    let i = 2 * y * w + 2 * x
                    half[y * hw + x] = (v[i] + v[i + 1] + v[i + w] + v[i + w + 1]) / 4
                }
            }
            (v, w, h) = (half, hw, hh)
        }
    }
}

/// How the picture moved from one frame to the next: a shift in fractions of the longer side, the change of scale, the
/// turn in radians about the middle, and how well the first then agrees with the second (their correlation).
struct Move {
    var x = 0.0, y = 0.0, grow = 0.0, turn = 0.0, agree = 0.0
}

/// The correlation of `a` with `b` where the movement lays one over the other, and, when asked, one least-squares step
/// that brings them closer. Shifts here are in pixels of this level.
func compare(_ a: (w: Int, h: Int, v: [Float]), _ b: (w: Int, h: Int, v: [Float]), _ m: Move, step: Bool) -> (agree: Double, next: Move) {
    let w = a.w, h = a.h, cx = Float(w - 1) / 2, cy = Float(h - 1) / 2, reach = Float(max(w, h)) / 2
    let c = Float(1 + m.grow), s = Float(m.turn), mx = Float(m.x), my = Float(m.y)
    let right = Float(w - 2), low = Float(h - 2)
    var n = 0, sa: Float = 0, sb: Float = 0, saa: Float = 0, sbb: Float = 0, sab: Float = 0
    var n00: Float = 0, n01: Float = 0, n02: Float = 0, n03: Float = 0, n11: Float = 0, n12: Float = 0, n13: Float = 0
    var n22: Float = 0, n23: Float = 0, n33: Float = 0, r0: Float = 0, r1: Float = 0, r2: Float = 0, r3: Float = 0
    a.v.withUnsafeBufferPointer { a in
        b.v.withUnsafeBufferPointer { b in
            for y in 1..<(h - 1) {
                let v = Float(y) - cy
                for x in 1..<(w - 1) {
                    let u = Float(x) - cx
                    let px = cx + mx + c * u - s * v, py = cy + my + s * u + c * v
                    if px < 1 || py < 1 || px >= right || py >= low { continue }
                    let ix = Int(px), iy = Int(py), fx = px - Float(ix), fy = py - Float(iy), i = iy * w + ix
                    let top = b[i] + fx * (b[i + 1] - b[i]), under = b[i + w] + fx * (b[i + w + 1] - b[i + w])
                    let p = a[y * w + x], q = top + fy * (under - top)
                    n += 1; sa += p; sb += q; saa += p * p; sbb += q * q; sab += p * q
                    if !step { continue }
                    let gx = (b[i + 1] - b[i - 1]) / 2, gy = (b[i + w] - b[i - w]) / 2, off = p - q
                    let gz = (gx * u + gy * v) / reach, gt = (gy * u - gx * v) / reach
                    n00 += gx * gx; n01 += gx * gy; n02 += gx * gz; n03 += gx * gt; n11 += gy * gy; n12 += gy * gz; n13 += gy * gt
                    n22 += gz * gz; n23 += gz * gt; n33 += gt * gt
                    r0 += gx * off; r1 += gy * off; r2 += gz * off; r3 += gt * off
                }
            }
        }
    }
    // Less than a third of the picture in common says nothing of where it went.
    guard n * 3 > w * h else { return (0, m) }
    let count = Float(n), va = saa - sa * sa / count, vb = sbb - sb * sb / count
    let agree = va > 1e-3 && vb > 1e-3 ? Double((sab - sa * sb / count) / (va * vb).squareRoot()) : 0
    guard step else { return (agree, m) }
    let damp = 1e-3 * count
    var normal = [[n00 + damp, n01, n02, n03], [n01, n11 + damp, n12, n13], [n02, n12, n22 + damp, n23], [n03, n13, n23, n33 + damp]].map { $0.map(Double.init) }
    var by = [r0, r1, r2, r3].map(Double.init)
    for j in 0..<4 {
        for k in (j + 1)..<4 {
            let f = normal[k][j] / normal[j][j]
            for l in j..<4 { normal[k][l] -= f * normal[j][l] }
            by[k] -= f * by[j]
        }
    }
    for j in stride(from: 3, through: 0, by: -1) {
        for k in (j + 1)..<4 { by[j] -= normal[j][k] * by[k] }
        by[j] /= normal[j][j]
    }
    return (agree, Move(x: m.x + by[0], y: m.y + by[1], grow: m.grow + by[2] / Double(reach), turn: m.turn + by[3] / Double(reach)))
}

/// The movement that lays one frame over the next: every shift is tried on the smallest copies, then the shift, the
/// scale, and the turn are refined on each larger one.
func moved(_ a: Glance, _ b: Glance) -> Move {
    let least = a.levels[2], most = max(3, max(least.w, least.h) / 4)
    var best = Move(), agree = compare(least, b.levels[2], best, step: false).agree
    if agree < 0.97 {
        for y in -most...most {
            for x in -most...most where x != 0 || y != 0 {
                let tried = Move(x: Double(x), y: Double(y)), found = compare(least, b.levels[2], tried, step: false).agree
                if found > agree { (best, agree) = (tried, found) }
            }
        }
    }
    for level in [2, 1, 0] {
        if level < 2 { best.x *= 2; best.y *= 2 }
        var kept = best, held = -1.0
        for _ in 0..<5 {
            let (now, next) = compare(a.levels[level], b.levels[level], best, step: true)
            if now <= held + 1e-5 { break }
            (kept, held, best) = (best, now, next)
        }
        let last = compare(a.levels[level], b.levels[level], best, step: false).agree
        if last <= held { best = kept }
        best.agree = max(last, held)
    }
    let side = Double(max(a.levels[0].w, a.levels[0].h))
    return Move(x: best.x / side, y: best.y / side, grow: best.grow, turn: best.turn, agree: best.agree)
}

/// Every frame of a clip in one pass. A row is [milliseconds, focus of the frame, focus of each ninth of it by rows], the
/// focus as `moments` scores it and a time as given there; where a movement was measured, it goes on with [x, y, grow,
/// turn, agree] since the last row that has one. Frames less than 25 ms after that row have none. All of it is in the
/// frame as stored: `upright` is the clip's own turn, in degrees clockwise.
func scan(_ url: URL) throws -> [String: Any] {
    let asset = AVURLAsset(url: url, options: [AVURLAssetPreferPreciseDurationAndTimingKey: true])
    guard let track = asset.tracks(withMediaType: .video).first else { throw MediaError.frame }
    let reader = try AVAssetReader(asset: asset), stored = track.naturalSize
    var settings: [String: Any] = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange]
    if stored.width > 960 {  // scaled by the decoder, which is quicker than scaling here
        settings[kCVPixelBufferWidthKey as String] = 960
        settings[kCVPixelBufferHeightKey as String] = max(2, Int((stored.height * 960 / stored.width / 2).rounded()) * 2)
    }
    let output = AVAssetReaderTrackOutput(track: track, outputSettings: settings)
    output.alwaysCopiesSampleData = false
    reader.add(output)
    guard reader.startReading() else { throw MediaError.frame }
    let kernel: [Int16] = [0, 1, 0, 1, -4, 1, 0, 1, 0]
    var rows: [[Double]] = [], before: Glance?, seen = -Double.infinity
    var small = [UInt8](), edges = [UInt8](), tiny = [UInt8](), values = [Float]()
    while let sample = output.copyNextSampleBuffer() {
        guard let pixels = CMSampleBufferGetImageBuffer(sample) else { continue }
        let time = CMSampleBufferGetPresentationTimeStamp(sample).seconds
        CVPixelBufferLockBaseAddress(pixels, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(pixels, .readOnly) }
        guard let base = CVPixelBufferGetBaseAddressOfPlane(pixels, 0) else { continue }
        let w = CVPixelBufferGetWidthOfPlane(pixels, 0), h = CVPixelBufferGetHeightOfPlane(pixels, 0)
        let sw = min(w, 960), sh = max(1, h * sw / w)
        let tw = max(16, 96 * w / max(w, h)), th = max(16, 96 * h / max(w, h))
        guard sw >= 48, sh >= 48 else { throw MediaError.frame }
        var source = vImage_Buffer(data: base, height: vImagePixelCount(h), width: vImagePixelCount(w),
                                   rowBytes: CVPixelBufferGetBytesPerRowOfPlane(pixels, 0))
        if small.count != sw * sh {
            small = .init(repeating: 0, count: sw * sh)
            edges = small
            values = .init(repeating: 0, count: sw * sh)
            tiny = .init(repeating: 0, count: tw * th)
            before = nil
        }
        let moves = before == nil || time - seen >= 0.025
        small.withUnsafeMutableBytes { a in
            edges.withUnsafeMutableBytes { b in
                tiny.withUnsafeMutableBytes { c in
                    var scaled = vImage_Buffer(data: a.baseAddress!, height: vImagePixelCount(sh), width: vImagePixelCount(sw), rowBytes: sw)
                    var edge = vImage_Buffer(data: b.baseAddress!, height: vImagePixelCount(sh), width: vImagePixelCount(sw), rowBytes: sw)
                    var least = vImage_Buffer(data: c.baseAddress!, height: vImagePixelCount(th), width: vImagePixelCount(tw), rowBytes: tw)
                    vImageScale_Planar8(&source, &scaled, nil, vImage_Flags(kvImageNoFlags))
                    if moves { vImageScale_Planar8(&scaled, &least, nil, vImage_Flags(kvImageNoFlags)) }
                    vImageConvolveWithBias_Planar8(&scaled, &edge, nil, 0, 0, kernel, 3, 3, 1, 128, 0, vImage_Flags(kvImageEdgeExtend))
                    vDSP_vfltu8(b.baseAddress!.assumingMemoryBound(to: UInt8.self), 1, &values, 1, vDSP_Length(values.count))
                }
            }
        }
        var sums = [Double](repeating: 0, count: 9), squares = sums, counts = sums
        values.withUnsafeBufferPointer { v in
            for y in 0..<sh {
                for part in 0..<3 {
                    let x = part * sw / 3, n = (part + 1) * sw / 3 - x, tile = min(2, y * 3 / sh) * 3 + part
                    var mean: Float = 0, square: Float = 0
                    vDSP_meanv(v.baseAddress! + y * sw + x, 1, &mean, vDSP_Length(n))
                    vDSP_measqv(v.baseAddress! + y * sw + x, 1, &square, vDSP_Length(n))
                    sums[tile] += Double(mean) * Double(n)
                    squares[tile] += Double(square) * Double(n)
                    counts[tile] += Double(n)
                }
            }
        }
        func spread(_ sum: Double, _ square: Double, _ n: Double) -> Double { max(0, square / n - (sum / n) * (sum / n)) }
        func brief(_ v: Double, _ places: Double) -> Double { (v * places).rounded() / places }
        var row = [(time * 1000).rounded(.up), brief(spread(sums.reduce(0, +), squares.reduce(0, +), counts.reduce(0, +)), 100)]
        row += (0..<9).map { brief(spread(sums[$0], squares[$0], counts[$0]), 100) }
        if moves {
            let now = Glance(tiny, tw, th), move = before.map { moved($0, now) } ?? Move()
            row += [move.x, move.y, move.grow, move.turn, move.agree].map { brief($0, 1_000_000) }
            (before, seen) = (now, time)
        }
        rows.append(row)
    }
    guard reader.status == .completed, !rows.isEmpty else { throw MediaError.frame }
    let turn = atan2(Double(track.preferredTransform.b), Double(track.preferredTransform.a)) * 180 / .pi
    return ["frames": rows, "width": Int(stored.width), "height": Int(stored.height), "upright": Int(turn.rounded()),
            "duration_ms": Int64((asset.duration.seconds * 1000).rounded())]
}

/// The upright pictures of a clip at several moments, each written as a JPEG at the clip's own size: opening the clip
/// once costs less than once for every picture. The job names the clip and gives [milliseconds, file] pairs.
func frames(_ url: URL) throws -> [String: Any] {
    guard let job = try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any],
          let path = job["path"] as? String, let wanted = job["frames"] as? [[String: Any]] else { throw MediaError.arguments }
    let asset = AVURLAsset(url: URL(fileURLWithPath: path), options: [AVURLAssetPreferPreciseDurationAndTimingKey: true])
    let generator = AVAssetImageGenerator(asset: asset)
    generator.appliesPreferredTrackTransform = true
    generator.requestedTimeToleranceBefore = .zero
    generator.requestedTimeToleranceAfter = .zero
    var made: [[String: Any]] = []
    for item in wanted {
        guard let ms = (item["ms"] as? NSNumber)?.int64Value, let file = item["to"] as? String else { throw MediaError.arguments }
        var row: [String: Any] = ["ms": ms]
        do {
            guard let image = try? generator.copyCGImage(at: CMTime(value: ms, timescale: 1000), actualTime: nil) else { throw MediaError.frame }
            guard let to = CGImageDestinationCreateWithURL(URL(fileURLWithPath: file) as CFURL, "public.jpeg" as CFString, 1, nil)
            else { throw MediaError.encoding }
            CGImageDestinationAddImage(to, image, [kCGImageDestinationLossyCompressionQuality: 0.92] as CFDictionary)
            guard CGImageDestinationFinalize(to) else { throw MediaError.encoding }
            row["width"] = image.width
            row["height"] = image.height
        } catch { row["error"] = (error as? MediaError)?.rawValue ?? error.localizedDescription }
        made.append(row)
    }
    return ["frames": made]
}

/// Frames of a clip lined up with each other, without writing a picture: `moments`, in milliseconds and in order, each
/// fitted to those of them that `stills` names by place, and to those `back` places before it. Each pair is of the later
/// or the plain frame first and the still or the earlier frame second, with what `fitted` says of the two, or nothing.
/// The reply says how "sharp" each frame is, in the measure of `marks`, or -1 for one that was not read. With `keep`, each frame's marks are left in that folder, in a file named by its place among the moments.
struct PassJob: Decodable {
    let path: String, moments: [Int], stills: [Int], back: [Int], side: Int, limit: Int, ratio: Float, reach: Float, keep: String?
}

func linePass(_ url: URL) throws -> [String: Any] {
    let job = try JSONDecoder().decode(PassJob.self, from: Data(contentsOf: url))
    guard let first = job.moments.first, let last = job.moments.last, first >= 0, zip(job.moments, job.moments.dropFirst()).allSatisfy({ $0 < $1 }),
          job.stills.allSatisfy({ job.moments.indices.contains($0) }), job.back.allSatisfy({ $0 > 0 }), job.side >= 64 else { throw MediaError.arguments }
    let asset = AVURLAsset(url: URL(fileURLWithPath: job.path), options: [AVURLAssetPreferPreciseDurationAndTimingKey: true])
    guard let track = asset.tracks(withMediaType: .video).first else { throw MediaError.frame }
    let turn = Int((atan2(Double(track.preferredTransform.b), Double(track.preferredTransform.a)) * 2 / .pi).rounded())
    let stored = track.naturalSize, scale = min(1, Double(job.side) / Double(max(stored.width, stored.height)))
    var settings: [String: Any] = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]
    if scale < 1 {
        settings[kCVPixelBufferWidthKey as String] = max(2, Int((Double(stored.width) * scale / 2).rounded()) * 2)
        settings[kCVPixelBufferHeightKey as String] = max(2, Int((Double(stored.height) * scale / 2).rounded()) * 2)
    }
    let sharp = UnsafeMutableBufferPointer<Double>.allocate(capacity: job.moments.count)
    sharp.initialize(repeating: -1)
    defer { sharp.deallocate() }
    /// Each wanted frame of a stretch, a few at a time, described at once.
    func read(_ from: Int, _ to: Int, _ wanted: [Int: Int], _ take: ([(at: Int, seen: Marked?)]) -> Void) throws {
        let reader = try AVAssetReader(asset: asset), output = AVAssetReaderTrackOutput(track: track, outputSettings: settings)
        output.alwaysCopiesSampleData = false
        reader.add(output)
        reader.timeRange = CMTimeRange(start: CMTime(value: Int64(max(0, from - 100)), timescale: 1000), end: CMTime(value: Int64(to + 100), timescale: 1000))
        guard reader.startReading() else { throw MediaError.frame }
        var held: [(Int, CGImage)] = []
        func describe() {
            var seen = [Marked?](repeating: nil, count: held.count)
            seen.withUnsafeMutableBufferPointer { out in
                let place = UncheckedPlace(out), clear = UncheckedPlace(sharp)
                DispatchQueue.concurrentPerform(iterations: held.count) { n in
                    autoreleasepool {
                        guard let one = try? Described(held[n].1, job.limit, subject: true) else { return }
                        if let keep = job.keep { try? marksData(one).write(to: URL(fileURLWithPath: keep).appendingPathComponent("\(held[n].0).marks")) }
                        clear.at[held[n].0] = sharpness(one.plane)
                        place.at[n] = Marked(one)
                    }
                }
            }
            take(zip(held, seen).map { ($0.0, $1) })
            held = []
        }
        while let sample = output.copyNextSampleBuffer() {
            let ms = Int((CMSampleBufferGetPresentationTimeStamp(sample).seconds * 1000).rounded(.up))
            guard let at = wanted[ms], let pixels = CMSampleBufferGetImageBuffer(sample) else { continue }
            var image: CGImage?
            VTCreateCGImageFromCVPixelBuffer(pixels, options: nil, imageOut: &image)
            guard let image else { continue }
            held.append((at, try stood(image, turn)))
            if held.count == passAtOnce { describe() }
        }
        describe()
        guard reader.status == .completed else { throw MediaError.frame }
    }
    let place = Dictionary(uniqueKeysWithValues: job.moments.enumerated().map { ($1, $0) })
    var stills: [Int: Marked] = [:], near: [Int: Marked] = [:], rows: [[String: Any]] = [], missing = Set(job.moments.indices)
    for at in job.stills { try read(job.moments[at], job.moments[at], [job.moments[at]: at]) { for one in $0 { stills[at] = one.seen } } }
    let furthest = job.back.max() ?? 0
    try read(first, last, place) { some in
        for (at, seen) in some {
            guard let seen else { continue }
            missing.remove(at)
            near[at] = seen
        }
        let pairs = some.flatMap { one in
            (job.stills.filter { $0 != one.at }.map { (one.at, $0, true) } + job.back.map { (one.at, one.at - $0, false) }) }
            .filter { near[$0.0] != nil && ($0.2 ? stills[$0.1] : near[$0.1]) != nil }
        var found = [[String: Any]?](repeating: nil, count: pairs.count)
        found.withUnsafeMutableBufferPointer { out in
            let place = UncheckedPlace(out)
            DispatchQueue.concurrentPerform(iterations: pairs.count) { n in
                let (a, b, still) = pairs[n]
                place.at[n] = fitted(near[a]!, still ? stills[b]! : near[b]!, false, job.ratio, job.reach)
            }
        }
        for (pair, row) in zip(pairs, found) { if let row { rows.append(["of": [pair.0, pair.1], "still": pair.2, "fit": row]) } }
        if let least = some.map({ $0.at }).max() { near = near.filter { $0.key > least - furthest } }
    }
    let shape = near.values.first ?? stills.values.first
    return ["pairs": rows, "missing": missing.sorted(), "sharp": Array(sharp), "aspect": shape.map { Double($0.aspect) } ?? 0]
}

let passAtOnce = 4  // frames described at the same time

/// Where the parts of a job done at the same time put what each of them found.
struct UncheckedPlace<T>: @unchecked Sendable {
    let at: UnsafeMutableBufferPointer<T>
    init(_ at: UnsafeMutableBufferPointer<T>) { self.at = at }
}

/// A frame as stored, stood upright by so many quarter turns clockwise.
func stood(_ image: CGImage, _ quarters: Int) throws -> CGImage {
    let turn = ((quarters % 4) + 4) % 4
    if turn == 0 { return image }
    let w = turn % 2 == 0 ? image.width : image.height, h = turn % 2 == 0 ? image.height : image.width
    guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                              bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { throw MediaError.frame }
    ctx.translateBy(x: CGFloat(w) / 2, y: CGFloat(h) / 2)
    ctx.rotate(by: -CGFloat(turn) * .pi / 2)
    ctx.draw(image, in: CGRect(x: -image.width / 2, y: -image.height / 2, width: image.width, height: image.height))
    guard let out = ctx.makeImage() else { throw MediaError.frame }
    return out
}

func result(_ args: [String]) throws -> [String: Any] {
    guard args.count >= 3 else { throw MediaError.arguments }
    let url = URL(fileURLWithPath: args[2])
    switch args[1] {
    case "image-info": return try photoInfo(url)
    case "video-info": return try videoInfo(url)
    case "photo":
        guard args.count <= 4 else { throw MediaError.arguments }
        if args.count == 4 {
            guard let side = Int(args[3]), side >= 64, side <= 8192 else { throw MediaError.arguments }
            return try photoView(url, side)
        }
        return try photoView(url)
    case "part":
        guard args.count == 9, let side = Int(args[7]), side >= 64, side <= 8192, let least = Int(args[8]), least >= 0, least <= side
        else { throw MediaError.arguments }
        let box = args[3...6].compactMap(Double.init)
        guard box.count == 4, box.allSatisfy({ $0 >= 0 && $0 <= 1 }) else { throw MediaError.arguments }
        return try photoPart(url, box, side, least)
    case "frame":
        guard args.count == 4 || args.count == 5, let ms = Int64(args[3]), ms >= 0 else { throw MediaError.arguments }
        if args.count == 5 {
            guard let side = Int(args[4]), side >= 64, side <= 8192 else { throw MediaError.arguments }
            return try videoView(url, ms, side)
        }
        return try videoView(url, ms)
    case "moments":
        guard args.count == 4, let count = Int(args[3]), count >= 1, count <= 64 else { throw MediaError.arguments }
        return try moments(url, count)
    case "describe": return try describe(url)
    case "scan": return try scan(url)
    case "frames": return try frames(url)
    case "pass": return try linePass(url)
    case "spots":
        guard args.count == 4, let limit = Int(args[3]), limit > 0 else { throw MediaError.arguments }
        return try spots(url, limit)
    case "marks": return try markFiles(url)
    case "fits": return try fitFiles(url)
    case "near": return try fitNearFiles(url)
    case "warp": return try warp(url)
    default: throw MediaError.arguments
    }
}

let output: [String: Any]
do {
    output = try result(CommandLine.arguments)
} catch {
    output = ["error": (error as? MediaError)?.rawValue ?? error.localizedDescription]
}
FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject: output))

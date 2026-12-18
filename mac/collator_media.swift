// Upright views of immutable media, feature prints of many crops in one run, and candidate spots in a view.
// Only a new JPEG's pixels go to a model.
import Accelerate
import AVFoundation
import Foundation
import ImageIO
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
    case "spots":
        guard args.count == 4, let limit = Int(args[3]), limit > 0 else { throw MediaError.arguments }
        return try spots(url, limit)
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

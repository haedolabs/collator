// The pictures of a time-lapse: views of one place cut to one square window, bent a little so that what they share stays
// put, their light evened, and faded one into the next. Every number that says how is worked out from the pictures and
// given back; the originals are only read.
import Accelerate
import AVFoundation
import CoreText
import Foundation
import ImageIO

enum LapseError: String, Error {
    case image = "This picture could not be opened."
    case encoding = "The picture could not be encoded."
    case film = "The video could not be written."
    case unsolved = "The pictures could not be lined up."
    case arguments = "What was asked for the time-lapse does not fit together."
}

/// Pictures are read, evened, and written in Display P3, which holds all that a phone's camera records.
let working = CGColorSpace(name: CGColorSpace.displayP3)!

// ---------------------------------------------------------------- pictures laid in a window

/// Values at the nodes of a square grid laid over the window, `n` a side, by rows from the top left. Between the nodes
/// they are joined by smooth cubics, so nothing finer than the grid can be said by one.
struct Grid {
    let n: Int, parts: [[Float]]

    init?(_ n: Int, _ parts: [[Double]]) {
        guard n >= 2, n <= 33, !parts.isEmpty, parts.allSatisfy({ $0.count == n * n && $0.allSatisfy { $0.isFinite && abs($0) < 64 } }) else { return nil }
        (self.n, self.parts) = (n, parts.map { $0.map(Float.init) })
    }

    /// The four nodes around a place along one side, and the weight of each. Past the last node the line goes on straight.
    static func weights(_ t: Float, _ n: Int) -> (first: Int, w: (Float, Float, Float, Float)) {
        let x = min(max(t, 0), 1) * Float(n - 1), i = min(Int(x), n - 2), f = x - Float(i), g = f * f, h = g * f
        return (i - 1, (0.5 * (-h + 2 * g - f), 0.5 * (3 * h - 5 * g + 2), 0.5 * (-3 * h + 4 * g + f), 0.5 * (h - g)))
    }

    /// The grid's values over a square picture of `side` pixels: one plane for each part.
    func planes(_ side: Int) -> [[Float]] {
        let across = (0..<side).map { Grid.weights((Float($0) + 0.5) / Float(side), n) }
        return parts.map { v in
            /// A node one past the edge continues the line of the two beside it.
            func node(_ r: Int, _ c: Int) -> Float {
                if r < 0 { return 2 * node(0, c) - node(1, c) }
                if r >= n { return 2 * node(n - 1, c) - node(n - 2, c) }
                if c < 0 { return 2 * v[r * n] - v[r * n + 1] }
                if c >= n { return 2 * v[r * n + n - 1] - v[r * n + n - 2] }
                return v[r * n + c]
            }
            var padded = [Float](repeating: 0, count: (n + 2) * (n + 2))
            for r in -1...n { for c in -1...n { padded[(r + 1) * (n + 2) + c + 1] = node(r, c) } }
            var out = [Float](repeating: 0, count: side * side), line = [Float](repeating: 0, count: n + 2)
            for y in 0..<side {
                let (top, w) = Grid.weights((Float(y) + 0.5) / Float(side), n), at = (top + 1) * (n + 2)
                for c in 0..<(n + 2) {
                    let a = w.0 * padded[at + c] + w.1 * padded[at + n + 2 + c]
                    line[c] = a + w.2 * padded[at + 2 * (n + 2) + c] + w.3 * padded[at + 3 * (n + 2) + c]
                }
                for x in 0..<side {
                    let (left, u) = across[x], c = left + 1
                    out[y * side + x] = u.0 * line[c] + u.1 * line[c + 1] + u.2 * line[c + 2] + u.3 * line[c + 3]
                }
            }
            return out
        }
    }
}

struct BendSaid: Codable { var n: Int, x: [Double], y: [Double] }                     // in sides of the window
struct LightSaid: Codable { var n: Int, r: [Double], g: [Double], b: [Double] }       // in stops, in linear light
struct Asked: Codable {
    let path: String
    let corner: [Double], across: [Double], down: [Double]   // the window's corner and its two sides, in fractions of the view
    var bend: BendSaid?                                      // where in the window each place of the picture is taken from, less where it is
    var light: LightSaid?
}

/// A view laid in the window: its red, green, and blue as the file has them (Display P3, 0 to 1, with its curve), and 1
/// where the view shows the place, 0 where it ends before.
struct Laid {
    let side: Int
    var r: [Float], g: [Float], b: [Float], shown: [Float]
}

/// The view's own pixels under the window, decoded no larger than `side` asks for.
func laid(_ asked: Asked, _ side: Int) throws -> Laid {
    guard side >= 16, side <= 4096, asked.corner.count == 2, asked.across.count == 2, asked.down.count == 2,
          (asked.corner + asked.across + asked.down).allSatisfy({ $0.isFinite && abs($0) < 1e4 }),
          let source = CGImageSourceCreateWithURL(URL(fileURLWithPath: asked.path) as CFURL, nil), CGImageSourceGetStatusAtIndex(source, 0) == .statusComplete,
          let p = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
          let pw = p[kCGImagePropertyPixelWidth] as? Int, let ph = p[kCGImagePropertyPixelHeight] as? Int, pw > 0, ph > 0 else { throw LapseError.image }
    let turned = (5...8).contains(p[kCGImagePropertyOrientation] as? Int ?? 1), W = Double(turned ? ph : pw), H = Double(turned ? pw : ph)
    let across = hypot(asked.across[0] * W, asked.across[1] * H), down = hypot(asked.down[0] * W, asked.down[1] * H)
    guard across > 1e-3, down > 1e-3 else { throw LapseError.arguments }
    let scale = min(1, 1.25 * Double(side) / max(across, down))
    let options: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true,
                                    kCGImageSourceThumbnailMaxPixelSize: max(16, Int((max(W, H) * scale).rounded()))]
    guard let whole = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { throw LapseError.image }
    let w = Double(whole.width), h = Double(whole.height), n = side
    var out = Laid(side: n, r: [Float](repeating: 0, count: n * n), g: [Float](repeating: 0, count: n * n), b: [Float](repeating: 0, count: n * n), shown: [Float](repeating: 0, count: n * n))
    // Where each pixel of the window is taken from, in the decoded picture's pixels.
    let bend = asked.bend.flatMap { Grid($0.n, [$0.x, $0.y]) }?.planes(n)
    if asked.bend != nil && bend == nil { throw LapseError.arguments }
    let (cx, cy) = (asked.corner[0] * w, asked.corner[1] * h), (ax, ay) = (asked.across[0] * w, asked.across[1] * h), (dx, dy) = (asked.down[0] * w, asked.down[1] * h)
    var px = [Float](repeating: 0, count: n * n), py = px
    for y in 0..<n {
        for x in 0..<n {
            let i = y * n + x, u = (Double(x) + 0.5) / Double(n) + Double(bend?[0][i] ?? 0), v = (Double(y) + 0.5) / Double(n) + Double(bend?[1][i] ?? 0)
            (px[i], py[i]) = (Float(cx + u * ax + v * dx), Float(cy + u * ay + v * dy))
        }
    }
    let left = max(0, Double(px.min()!).rounded(.down) - 3), top = max(0, Double(py.min()!).rounded(.down) - 3)
    let right = min(w, Double(px.max()!).rounded(.up) + 3), bottom = min(h, Double(py.max()!).rounded(.up) + 3)
    guard right - left >= 1, bottom - top >= 1 else { return out }  // the view does not reach the window
    guard let part = whole.cropping(to: CGRect(x: left, y: top, width: right - left, height: bottom - top)) else { throw LapseError.image }
    let pw8 = part.width, ph8 = part.height
    var bytes = [UInt8](repeating: 0, count: pw8 * ph8 * 4)
    let drawn = bytes.withUnsafeMutableBytes { raw -> Bool in
        guard let ctx = CGContext(data: raw.baseAddress, width: pw8, height: ph8, bitsPerComponent: 8, bytesPerRow: pw8 * 4, space: working,
                                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return false }
        ctx.draw(part, in: CGRect(x: 0, y: 0, width: pw8, height: ph8))
        return true
    }
    guard drawn else { throw LapseError.image }
    let (l, t, fw, fh) = (Float(left), Float(top), Float(w), Float(h))
    bytes.withUnsafeBufferPointer { src in
        out.r.withUnsafeMutableBufferPointer { r in out.g.withUnsafeMutableBufferPointer { g in out.b.withUnsafeMutableBufferPointer { b in out.shown.withUnsafeMutableBufferPointer { s in
            let (rp, gp, bp, sp) = (r.baseAddress!, g.baseAddress!, b.baseAddress!, s.baseAddress!)
            DispatchQueue.concurrentPerform(iterations: n) { row in
                for i in (row * n)..<((row + 1) * n) {
                    let X = px[i], Y = py[i]
                    guard X >= 0, Y >= 0, X <= fw, Y <= fh else { continue }
                    let x = X - l - 0.5, y = Y - t - 0.5, x0 = Int(x.rounded(.down)), y0 = Int(y.rounded(.down))
                    guard src[(min(max(Int(y.rounded()), 0), ph8 - 1) * pw8 + min(max(Int(x.rounded()), 0), pw8 - 1)) * 4 + 3] > 127 else { continue }  // transparent
                    let wx = cubic(x - Float(x0)), wy = cubic(y - Float(y0))
                    var (sr, sg, sb): (Float, Float, Float) = (0, 0, 0)
                    for j in 0..<4 {
                        let q = min(max(y0 - 1 + j, 0), ph8 - 1) * pw8
                        var (lr, lg, lb): (Float, Float, Float) = (0, 0, 0)
                        for k in 0..<4 {
                            let at = (q + min(max(x0 - 1 + k, 0), pw8 - 1)) * 4, m = wx[k]
                            lr += m * Float(src[at]); lg += m * Float(src[at + 1]); lb += m * Float(src[at + 2])
                        }
                        sr += wy[j] * lr; sg += wy[j] * lg; sb += wy[j] * lb
                    }
                    (rp[i], gp[i], bp[i], sp[i]) = (min(max(sr / 255, 0), 1), min(max(sg / 255, 0), 1), min(max(sb / 255, 0), 1), 1)
                }
            }
        } } } }
    }
    return out
}

@inline(__always) func cubic(_ f: Float) -> SIMD4<Float> {
    let g = f * f, h = g * f
    return SIMD4(0.5 * (-h + 2 * g - f), 0.5 * (3 * h - 5 * g + 2), 0.5 * (-3 * h + 4 * g + f), 0.5 * (h - g))
}

// ---------------------------------------------------------------- light

/// Display P3 has sRGB's curve.
@inline(__always) func linear(_ v: Float) -> Float { v <= 0.04045 ? v / 12.92 : powf((v + 0.055) / 1.055, 2.4) }
@inline(__always) func curved(_ v: Float) -> Float { v <= 0.0031308 ? v * 12.92 : 1.055 * powf(v, 1 / 2.4) - 0.055 }
let toLinear: [Float] = (0...4096).map { linear(Float($0) / 4096) }

/// The picture in the light it was given: each channel, in linear light, by its own smooth stops. Nothing is added to
/// what the view does not show.
func evened(_ picture: Laid, _ light: LightSaid?) throws -> Laid {
    guard let light else { return picture }
    let n = picture.side
    guard let stops = Grid(light.n, [light.r, light.g, light.b])?.planes(n) else { throw LapseError.arguments }
    var out = picture
    func run(_ v: inout [Float], _ c: Int) {
        for i in 0..<(n * n) where picture.shown[i] > 0 { v[i] = curved(brightened(toLinear[Int(v[i] * 4096)], stops[c][i])) }
    }
    run(&out.r, 0); run(&out.g, 1); run(&out.b, 2)
    return out
}

/// A value given so many stops. What they would push past white is brought in gently rather than cut off, never below what
/// it was.
@inline(__always) func brightened(_ v: Float, _ stops: Float) -> Float {
    let x = v * exp2f(stops), knee = max(0.8, v)
    return x <= knee || knee >= 1 ? min(x, 1) : knee + (1 - knee) * (1 - expf(-(x - knee) / (1 - knee)))
}

/// A plane blurred by a Gaussian, its edges held.
func blurred(_ v: [Float], _ side: Int, _ sigma: Float) -> [Float] {
    let half = max(1, Int((3 * sigma).rounded(.up)))
    var kernel = (-half...half).map { expf(-Float($0 * $0) / (2 * sigma * sigma)) }
    let sum = kernel.reduce(0, +)
    kernel = kernel.map { $0 / sum }
    var a = v, b = [Float](repeating: 0, count: v.count)
    a.withUnsafeMutableBufferPointer { ap in b.withUnsafeMutableBufferPointer { bp in
        var from = vImage_Buffer(data: ap.baseAddress!, height: vImagePixelCount(side), width: vImagePixelCount(side), rowBytes: side * 4)
        var to = vImage_Buffer(data: bp.baseAddress!, height: vImagePixelCount(side), width: vImagePixelCount(side), rowBytes: side * 4)
        vImageConvolve_PlanarF(&from, &to, nil, 0, 0, kernel, 1, UInt32(kernel.count), 0, vImage_Flags(kvImageEdgeExtend))
        vImageConvolve_PlanarF(&to, &from, nil, 0, 0, kernel, UInt32(kernel.count), 1, 0, vImage_Flags(kvImageEdgeExtend))
    } }
    return a
}

// ---------------------------------------------------------------- pictures written

func image(_ picture: Laid, _ empty: Int) throws -> CGImage {
    let n = picture.side, tone = UInt8(clamping: empty)
    var bytes = [UInt8](repeating: 255, count: n * n * 4)
    for i in 0..<(n * n) {
        let shown = picture.shown[i] > 0
        bytes[4 * i] = shown ? UInt8(picture.r[i] * 255 + 0.5) : tone
        bytes[4 * i + 1] = shown ? UInt8(picture.g[i] * 255 + 0.5) : tone
        bytes[4 * i + 2] = shown ? UInt8(picture.b[i] * 255 + 0.5) : tone
    }
    guard let data = CGDataProvider(data: Data(bytes) as CFData),
          let made = CGImage(width: n, height: n, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: n * 4, space: working,
                             bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.noneSkipLast.rawValue), provider: data, decode: nil, shouldInterpolate: true, intent: .defaultIntent)
    else { throw LapseError.encoding }
    return made
}

func write(_ picture: CGImage, to path: String) throws {
    guard let dest = CGImageDestinationCreateWithURL(URL(fileURLWithPath: path) as CFURL, "public.jpeg" as CFString, 1, nil) else { throw LapseError.encoding }
    CGImageDestinationAddImage(dest, picture, [kCGImageDestinationLossyCompressionQuality: 0.90] as CFDictionary)
    guard CGImageDestinationFinalize(dest) else { throw LapseError.encoding }
}

struct DrawJob: Decodable {
    struct One: Decodable { let of: Asked, to: String }
    let pictures: [One], side: Int, empty: Int
}

/// Each view as it stands in the time-lapse, written as a JPEG.
func draw(_ data: Data) throws -> [String: Any] {
    let job = try JSONDecoder().decode(DrawJob.self, from: data)
    guard job.side >= 16, job.side <= 4096 else { throw LapseError.arguments }
    let rows = each(job.pictures, at: 3) { one -> [String: Any] in
        let picture = try evened(laid(one.of, job.side), one.of.light)
        try write(image(picture, job.empty), to: one.to)
        return ["shown": Double(picture.shown.reduce(0, +)) / Double(job.side * job.side)]
    }
    return ["pictures": rows]
}

/// `work` on each item, a few at a time, in order; what one could not do is said in its place.
func each<T>(_ items: [T], at once: Int, _ work: @escaping (T) throws -> [String: Any]) -> [[String: Any]] {
    var out = [[String: Any]](repeating: [:], count: items.count)
    let lock = NSLock(), gate = DispatchSemaphore(value: once), group = DispatchGroup()
    for (i, item) in items.enumerated() {
        gate.wait()
        DispatchQueue.global(qos: .userInitiated).async(group: group) {
            defer { gate.signal() }
            let row: [String: Any] = autoreleasepool { do { return try work(item) } catch { return ["error": (error as? LapseError)?.rawValue ?? error.localizedDescription] } }
            lock.lock(); out[i] = row; lock.unlock()
        }
    }
    group.wait()
    return out
}

// ---------------------------------------------------------------- small sums

func median(_ v: [Double]) -> Double {
    guard !v.isEmpty else { return .nan }
    let s = v.sorted(), h = s.count / 2
    return s.count % 2 == 1 ? s[h] : (s[h - 1] + s[h]) / 2
}

func percentile(_ v: [Double], _ p: Double) -> Double {
    guard !v.isEmpty else { return .nan }
    let s = v.sorted(), at = p / 100 * Double(s.count - 1), i = min(Int(at), s.count - 1), j = min(i + 1, s.count - 1)
    return s[i] + (s[j] - s[i]) * (at - Double(i))
}

/// The mean of the better half.
func top(_ v: [Double]) -> Double {
    guard !v.isEmpty else { return .nan }
    let s = v.sorted(by: >), n = (s.count + 1) / 2
    return s[0..<n].reduce(0, +) / Double(n)
}

func known(_ v: [Double]) -> [Double] { v.filter { !$0.isNaN } }
func mean(_ v: [Double]) -> Double { v.isEmpty ? .nan : v.reduce(0, +) / Double(v.count) }
func limited(_ v: Double, _ low: Double, _ high: Double) -> Double { min(max(v, low), high) }

/// `work` on each number below `n`, at most `once` at a time; the answers in order.
func several<T>(_ n: Int, at once: Int = ProcessInfo.processInfo.activeProcessorCount, _ work: (Int) throws -> T) throws -> [T] {
    var out = [Result<T, Error>?](repeating: nil, count: n), next = 0
    let lock = NSLock()
    DispatchQueue.concurrentPerform(iterations: min(once, n)) { _ in
        while true {
            lock.lock(); let i = next; next += 1; lock.unlock()
            guard i < n else { return }
            let made = Result { try autoreleasepool { try work(i) } }
            lock.lock(); out[i] = made; lock.unlock()
        }
    }
    return try out.map { try $0!.get() }
}

/// A plane taken from where `x` and `y` say, in pixels, joined straight between them.
func moved(_ v: [Float], _ side: Int, _ x: [Float], _ y: [Float]) -> [Float] {
    var out = [Float](repeating: 0, count: v.count)
    let last = Float(side) - 1.001
    for i in v.indices {
        let a = min(max(x[i], 0), last), b = min(max(y[i], 0), last), p = Int(a), q = Int(b), f = a - Float(p), g = b - Float(q), at = q * side + p
        out[i] = (v[at] * (1 - f) + v[at + 1] * f) * (1 - g) + (v[at + side] * (1 - f) + v[at + side + 1] * f) * g
    }
    return out
}

/// Summed areas of a square map, for the sum over any square of it.
struct Areas {
    let m: Int, sums: [Double]

    init(_ v: [Double], _ m: Int) {
        var s = [Double](repeating: 0, count: (m + 1) * (m + 1))
        for y in 0..<m {
            var line = 0.0
            for x in 0..<m { line += v[y * m + x]; s[(y + 1) * (m + 1) + x + 1] = s[y * (m + 1) + x + 1] + line }
        }
        (self.m, sums) = (m, s)
    }

    func over(_ x: Int, _ y: Int, _ n: Int) -> Double {
        let w = m + 1
        return sums[(y + n) * w + x + n] - sums[y * w + x + n] - sums[(y + n) * w + x] + sums[y * w + x]
    }
}

// ---------------------------------------------------------------- how the pictures lie on each other
// Small patches of each picture are looked for in the others, and one smooth bend for each picture is worked out from all
// that is found, together, so that no picture stands for the rest and one that lies badly is outvoted by the others.

/// What a patch is matched by: its gray in two sizes of detail and its redness in one, each evened to its own
/// surroundings, so that how much light there was, and of what color, says nothing. `unit` is 1/384 of the window in pixels.
func look(_ p: Laid, _ unit: Float) -> [[Float]] {
    let n = p.side, count = n * n, m = p.shown
    guard vDSP.sum(m) >= 0.02 * Float(count) else { return [[Float]](repeating: [Float](repeating: 0, count: count), count: 3) }
    var gray = [Float](repeating: 0, count: count), red = gray
    for i in 0..<count {
        gray[i] = 0.25 * p.r[i] + 0.6 * p.g[i] + 0.15 * p.b[i]
        red[i] = log2f(max(toLinear[Int(p.r[i] * 4096)], 2e-3) / max(toLinear[Int(p.g[i] * 4096)], 2e-3))
    }
    // Past the picture's edge the plane goes on as its own surroundings, so that the edge itself is nothing to match by.
    let far = 18 * unit, near = vDSP.clip(blurred(m, n, far), to: 1e-3...2)
    func filled(_ v: [Float]) -> [Float] {
        let around = vDSP.divide(blurred(vDSP.multiply(v, m), n, far), near)
        return zip(zip(v, around), m).map { $1 > 0 ? $0.0 : $0.1 }
    }
    (gray, red) = (filled(gray), filled(red))
    let core = blurred(m, n, 2 * unit).map { Float($0 > 0.97 ? 1 : 0) }
    let bands: [([Float], Float, Float, Float, Float)] = [(gray, 1.1, 5, 1, 2e-5), (gray, 3, 16, 0.8, 3e-5), (red, 3, 16, 0.7, 4e-4)]
    return bands.map { plane, low, high, much, floor in
        let band = vDSP.subtract(blurred(plane, n, low * unit), blurred(plane, n, high * unit))
        var strength = vDSP.add(floor, blurred(vDSP.multiply(band, band), n, 16 * unit))
        vvrsqrtf(&strength, strength, [Int32(count)])
        return vDSP.multiply(vDSP.multiply(much, band), vDSP.multiply(strength, core))
    }
}

/// `k` x `k` places spread evenly over a picture: their middles in pixels, and the same as shares of its side.
struct Lattice {
    let at: [(x: Int, y: Int)], x: [Double], y: [Double]

    init(_ k: Int, _ side: Int) {
        let c = (0..<k).map { Int(((Double($0) + 0.5) / Double(k) * Double(side)).rounded(.toNearestOrEven)) }
        at = c.flatMap { y in c.map { (x: $0, y: y) } }
        (x, y) = (at.map { Double($0.x) / Double(side) }, at.map { Double($0.y) / Double(side) })
    }
}

/// Where one patch of a picture lies in another: how far it moved, in pixels, how alike the two are there, and how much
/// more alike than at the next best place. `like` is below 0 where there was nothing to compare.
struct Found { var x: Float = 0, y: Float = 0, like: Float = -1, lead: Float = 0 }

/// Every patch of the first picture of each pair looked for in the second, up to `reach` pixels away.
func matches(_ looks: [[[Float]]], _ shown: [[Float]], _ side: Int, _ pairs: [(Int, Int)], _ places: Lattice, size: Int, reach: Int, apart: Int = 5) throws -> [[Found]] {
    let n = size + 2 * reach, bits = vDSP_Length((Double(n)).logarithm2Up), N = 1 << Int(bits), area = N * N, m = 2 * reach + 1, K = places.at.count
    guard let setup = vDSP_create_fftsetup(bits, FFTRadix(kFFTRadix2)) else { throw LapseError.unsolved }
    defer { vDSP_destroy_fftsetup(setup) }
    let each = try several(K, at: 8) { k -> [(Int, Found)] in  // a few at a time, since each holds the waves of every picture
        let (cx, cy) = places.at[k], left = cx - size / 2 - reach, top = cy - size / 2 - reach, V = looks.count
        // Each picture's patch, and the wider piece it is looked for in, as waves.
        var patch = [Float](repeating: 0, count: V * 6 * area), wide = patch
        var energy = [Float](repeating: 0, count: V), power = [Float](repeating: 0, count: V * m * m), whole = [Bool](repeating: false, count: V), most = whole
        var sums = [Double](repeating: 0, count: (n + 1) * (n + 1))
        for v in 0..<V {
            var seen: Float = 0, seenWide: Float = 0
            for y in 0..<n {
                let row = top + y
                guard row >= 0, row < side else { continue }
                for x in 0..<n where left + x >= 0 && left + x < side {
                    let s = shown[v][row * side + left + x]
                    seenWide += s
                    if y >= reach, y < reach + size, x >= reach, x < reach + size { seen += s }
                }
            }
            whole[v] = seen > 0.92 * Float(size * size)
            most[v] = seenWide > 0.75 * Float(n * n)
            guard whole[v] || most[v] else { continue }
            var square = [Float](repeating: 0, count: n * n)
            for c in 0..<3 {
                let plane = looks[v][c], w = (v * 6 + c * 2) * area
                for y in 0..<n {
                    let row = top + y
                    guard row >= 0, row < side else { continue }
                    for x in max(0, -left)..<min(n, side - left) {
                        let value = plane[row * side + left + x]
                        wide[w + y * N + x] = value
                        square[y * n + x] += value * value
                        if y >= reach, y < reach + size, x >= reach, x < reach + size {
                            patch[w + (y - reach) * N + x - reach] = value
                            energy[v] += value * value
                        }
                    }
                }
            }
            for y in 0..<n {
                var line = 0.0
                for x in 0..<n {
                    line += Double(square[y * n + x])
                    sums[(y + 1) * (n + 1) + x + 1] = sums[y * (n + 1) + x + 1] + line
                }
            }
            for y in 0..<m { for x in 0..<m {
                power[(v * m + y) * m + x] = Float(sums[(y + size) * (n + 1) + x + size] - sums[y * (n + 1) + x + size] - sums[(y + size) * (n + 1) + x] + sums[y * (n + 1) + x])
            } }
        }
        func waves(_ all: UnsafeMutablePointer<Float>, _ v: Int, _ c: Int) -> DSPSplitComplex {
            DSPSplitComplex(realp: all + (v * 6 + c * 2) * area, imagp: all + (v * 6 + c * 2 + 1) * area)
        }
        var rows = [(Int, Found)]()
        patch.withUnsafeMutableBufferPointer { patchAll in wide.withUnsafeMutableBufferPointer { wideAll in
            let (p, w) = (patchAll.baseAddress!, wideAll.baseAddress!)
            for v in 0..<V {
                for c in 0..<3 {
                    if whole[v] { var one = waves(p, v, c); vDSP_fft2d_zip(setup, &one, 1, 0, bits, bits, FFTDirection(FFT_FORWARD)) }
                    if most[v] { var one = waves(w, v, c); vDSP_fft2d_zip(setup, &one, 1, 0, bits, bits, FFTDirection(FFT_FORWARD)) }
                }
            }
            let usable = pairs.indices.filter { whole[pairs[$0].0] && most[pairs[$0].1] }
            var a = [Float](repeating: 0, count: 2 * area), b = a, both = a, like = [Float](repeating: 0, count: m * m)
            a.withUnsafeMutableBufferPointer { ap in b.withUnsafeMutableBufferPointer { bp in both.withUnsafeMutableBufferPointer { cp in
                var one = DSPSplitComplex(realp: ap.baseAddress!, imagp: ap.baseAddress! + area), two = DSPSplitComplex(realp: bp.baseAddress!, imagp: bp.baseAddress! + area)
                var sum = DSPSplitComplex(realp: cp.baseAddress!, imagp: cp.baseAddress! + area)
                func cross(_ pair: Int, _ into: inout DSPSplitComplex) {
                    let (i, j) = pairs[pair]
                    vDSP_vclr(into.realp, 1, vDSP_Length(2 * area))
                    for c in 0..<3 {
                        var from = waves(p, i, c), to = waves(w, j, c)
                        vDSP_zvcma(&from, 1, &to, 1, &into, 1, &into, 1, vDSP_Length(area))
                    }
                }
                // Two real answers come out of one transform back: one as its real part, the other as its imaginary part.
                for at in stride(from: 0, to: usable.count, by: 2) {
                    cross(usable[at], &one)
                    let paired = at + 1 < usable.count
                    if paired { cross(usable[at + 1], &two) } else { vDSP_vclr(two.realp, 1, vDSP_Length(2 * area)) }
                    vDSP_vsub(two.imagp, 1, one.realp, 1, sum.realp, 1, vDSP_Length(area))
                    vDSP_vadd(one.imagp, 1, two.realp, 1, sum.imagp, 1, vDSP_Length(area))
                    vDSP_fft2d_zip(setup, &sum, 1, 0, bits, bits, FFTDirection(FFT_INVERSE))
                    for part in 0..<(paired ? 2 : 1) {
                        let (i, j) = pairs[usable[at + part]], plane = part == 0 ? sum.realp : sum.imagp
                        for y in 0..<m { for x in 0..<m {
                            like[y * m + x] = plane[y * N + x] / Float(area) / (energy[i] * power[(j * m + y) * m + x] + 1e-3).squareRoot()
                        } }
                        rows.append((usable[at + part], peak(like, m, reach, apart)))
                    }
                }
            } } }
        } }
        return rows
    }
    var out = [[Found]](repeating: [Found](repeating: Found(), count: K), count: pairs.count)
    for k in 0..<K { for (pair, found) in each[k] { out[pair][k] = found } }
    return out
}

extension Double { var logarithm2Up: Int { Int(log2(self).rounded(.up)) } }

/// The best place of a map of likeness, to part of a pixel, and its lead over the best place not beside it.
func peak(_ like: [Float], _ m: Int, _ reach: Int, _ apart: Int) -> Found {
    var top: Float = -2, at: vDSP_Length = 0
    vDSP_maxvi(like, 1, &top, &at, vDSP_Length(m * m))
    let (y, x) = Int(at).quotientAndRemainder(dividingBy: m)
    guard x > 0, x < m - 1, y > 0, y < m - 1 else { return Found(x: Float(x - reach), y: Float(y - reach), like: top, lead: 0) }
    var second: Float = -1
    for r in 0..<m {
        let row = r * m
        if abs(r - y) > apart {
            for c in 0..<m { second = max(second, like[row + c]) }
        } else {
            for c in 0..<max(0, x - apart) { second = max(second, like[row + c]) }
            for c in min(m, x + apart + 1)..<m { second = max(second, like[row + c]) }
        }
    }
    func part(_ low: Float, _ high: Float) -> Float {
        let d = low - 2 * top + high
        return abs(d) > 1e-6 ? min(max(0.5 * (low - high) / d, -0.5), 0.5) : 0
    }
    let i = Int(at)
    return Found(x: Float(x - reach) + part(like[i - 1], like[i + 1]), y: Float(y - reach) + part(like[i - m], like[i + m]), like: top, lead: top - second)
}

/// The weights with which the nodes of an `n` x `n` grid make up its value at each of some places: places by rows.
func basis(_ n: Int, _ x: [Double], _ y: [Double]) -> [Double] {
    func one(_ t: Double) -> [Double] {
        let u = min(max(t, 0), 1) * Double(n - 1), i = min(Int(u), n - 2), f = u - Double(i), g = f * f, h = g * f
        var row = [Double](repeating: 0, count: n + 2)
        for (k, w) in [0.5 * (-h + 2 * g - f), 0.5 * (3 * h - 5 * g + 2), 0.5 * (-3 * h + 4 * g + f), 0.5 * (h - g)].enumerated() { row[i + k] += w }
        row[1] += 2 * row[0]; row[2] -= row[0]
        row[n] += 2 * row[n + 1]; row[n - 1] -= row[n + 1]
        return Array(row[1...n])
    }
    var out = [Double](repeating: 0, count: x.count * n * n)
    for k in x.indices {
        let (u, v) = (one(x[k]), one(y[k]))
        for r in 0..<n { for c in 0..<n { out[(k * n + r) * n + c] = v[r] * u[c] } }
    }
    return out
}

/// What a grid costs for not being flat: its second differences, and a little for any slope and any value at all.
func stiffness(_ n: Int) -> [Double] {
    let N = n * n, h = 1 / Double(n - 1)
    var out = [Double](repeating: 0, count: N * N)
    /// Adds much * (row' row) for a row of differences given by its nodes and their weights.
    func add(_ much: Double, _ row: [(Int, Double)]) { for (i, a) in row { for (j, b) in row { out[i * N + j] += much * a * b / Double(N) } } }
    for r in 0..<n { for c in 0..<n {
        let at = r * n + c
        for (step, room) in [(1, c), (n, r)] {
            if room + 2 < n { add(1, [(at, 1 / (h * h)), (at + step, -2 / (h * h)), (at + 2 * step, 1 / (h * h))]) }
            if room + 1 < n { add(0.02, [(at, -1 / h), (at + step, 1 / h)]) }
        }
        if r + 1 < n, c + 1 < n { add(2, [(at, 1 / (h * h)), (at + 1, -1 / (h * h)), (at + n, -1 / (h * h)), (at + n + 1, 1 / (h * h))]) }
        add(0.002, [(at, 1)])
    } }
    return out
}

/// What two pictures say of each other at some places: how the second's surface should differ from the first's there, and
/// how much that counts.
struct Pull { let first: Int, second: Int; var places: [Int], by: [[Double]], weight: [Double] }

/// One smooth surface for each picture (nodes x parts) whose differences agree with what the pairs say, all solved
/// together. Each round counts a pull by how well it agrees with the rest so far (Geman-McClure), ever more strictly.
/// Where `from` is given, the surfaces are what is added to it, and the whole is what should be smooth.
func joint(_ pictures: Int, _ pulls: [Pull], _ basis: [Double], _ stiff: [Double], weight: Double, scales: [Double], parts: Int, from: [[Double]]? = nil) -> [[Double]]? {
    let N = Int(Double(stiff.count).squareRoot().rounded()), size = pictures * N
    var g = [[Double]](repeating: [Double](repeating: 0, count: N * parts), count: pictures)
    for (round, scale) in scales.enumerated() {
        var H = [Double](repeating: 0, count: size * size), R = [Double](repeating: 0, count: size * parts)
        for pull in pulls where !pull.places.isEmpty {
            let count = pull.places.count
            var rows = [Double](repeating: 0, count: count * N), scaled = rows, right = [Double](repeating: 0, count: count * parts)
            for (n, k) in pull.places.enumerated() {
                let at = k * N
                var off = 0.0
                if round > 0 {
                    for p in 0..<parts {
                        var is_ = 0.0
                        for q in 0..<N { is_ += basis[at + q] * (g[pull.second][q * parts + p] - g[pull.first][q * parts + p]) }
                        off += (is_ - pull.by[n][p]) * (is_ - pull.by[n][p])
                    }
                }
                let u = 1 + off / (scale * scale), w = pull.weight[n] / (u * u)
                for q in 0..<N { rows[n * N + q] = basis[at + q]; scaled[n * N + q] = basis[at + q] * w }
                for p in 0..<parts { right[n * parts + p] = pull.by[n][p] }
            }
            var A = [Double](repeating: 0, count: N * N), b = [Double](repeating: 0, count: N * parts)
            cblas_dgemm(CblasRowMajor, CblasTrans, CblasNoTrans, Int32(N), Int32(N), Int32(count), 1, scaled, Int32(N), rows, Int32(N), 0, &A, Int32(N))
            cblas_dgemm(CblasRowMajor, CblasTrans, CblasNoTrans, Int32(N), Int32(parts), Int32(count), 1, scaled, Int32(N), right, Int32(parts), 0, &b, Int32(parts))
            let (i, j) = (pull.first * N, pull.second * N)
            for r in 0..<N {
                for c in 0..<N {
                    let v = A[r * N + c]
                    H[(i + r) * size + i + c] += v; H[(j + r) * size + j + c] += v
                    H[(i + r) * size + j + c] -= v; H[(j + r) * size + i + c] -= v
                }
                // One right side after another, as LAPACK takes them.
                for p in 0..<parts { R[p * size + j + r] += b[r * parts + p]; R[p * size + i + r] -= b[r * parts + p] }
            }
        }
        for v in 0..<pictures { for r in 0..<N { for c in 0..<N {
            H[(v * N + r) * size + v * N + c] += weight * stiff[r * N + c]
            if let from { for p in 0..<parts { R[p * size + v * N + r] -= weight * stiff[r * N + c] * from[v][c * parts + p] } }
        } } }
        var uplo = Int8(UInt8(ascii: "L")), order = __CLPK_integer(size), sides = __CLPK_integer(parts), lead = order, leadRight = order, info: __CLPK_integer = 0
        dposv_(&uplo, &order, &sides, &H, &lead, &R, &leadRight, &info)
        guard info == 0 else { return nil }
        for v in 0..<pictures { for r in 0..<N { for p in 0..<parts { g[v][r * parts + p] = R[p * size + v * N + r] } } }
    }
    return g
}

// ---------------------------------------------------------------- which pictures are shown (study)

struct StudyJob: Decodable {
    struct One: Decodable {
        let of: Asked      // the square studied, over this picture
        let day: Int       // days are numbered in order from 0
        let said: Bool     // a person chose it for its day
        let held: Bool?    // a reference for the direction, focus, and light of the others
    }
    let pictures: [One]    // in the order they were taken
    let wide: Double       // how much larger the square studied is than the site's own window in its middle
    let box: [Double]?     // the window a person set: left, top, and side, in shares of the square studied
}

/// One picture as it was taken, before it is held against any other.
struct Shot {
    let at: Int, day: Int, said: Bool, held: Bool, asked: Asked
    let laid: Laid
    var look: [[Float]] = []
    // Of the site's own window: how much it shows, how much of its detail is fine, that fine detail itself, and its light in
    // stops. Of all that was studied: the light of its brighter part, and how much is burnt out.
    let fills: Double, sharp: Double, fine: Double, light: Double, bright: Double, blown: Double
    var worth: Double { fills * 2 + sharp }   // where nothing else tells which picture is the better one
}

/// What all the pictures of a site say of each other once their marks lie together.
struct Held {
    var alike: [Float] = []          // places x pictures x pictures
    var see: [Bool] = []             // pictures x places
    var ofDay: [Double] = [], ofRest: [Double] = []   // pictures x places: how alike each is to the rest of its day, and to the other days
    var typical: [Double] = []       // places: how alike pictures of different days are there at all
    var fine: [Double] = []          // pictures x places: detail, against the picture's own and the place's
    var change: [Double] = [], noise: [Double] = []   // maps: what stands out on the days that differ most, and what differs within a day
    var shown: [[Bool]] = []         // maps: what each picture shows both as taken and as bent
}

final class Study {
    static let side = 320, k = 11, patch = 36, reach = 18, nodes = 5, map = 80, held = 160
    let wide: Double, lattice = Lattice(Study.k, Study.side)
    var shots: [Shot], pairs: [(Int, Int)] = [], pulls: [Pull] = [], bends: [[Double]] = [], held = Held(), hidden: [Bool] = []
    var center = 0, plain: [Bool] = [], excluded: [(at: Int, day: Int, why: String)] = [], missed: [Int] = []   // `missed`: every picture that did not open
    var days: Int { (shots.map(\.day).max() ?? -1) + 1 }

    init(_ job: StudyJob) throws {
        wide = job.wide
        let side = Study.side, unit = Float(Double(side) / job.wide / 384), wide = job.wide, days = Set(job.pictures.map(\.day)).sorted()
        let groups = Dictionary(grouping: job.pictures.indices) { job.pictures[$0].day }
        // Reserve room for every date before sharing the remaining places among busier days.
        var room = max(Study.held, days.count), limits = [Int: Int]()
        for (i, day) in days.sorted(by: { (groups[$0]!.count, $0) < (groups[$1]!.count, $1) }).enumerated() {
            let count = min(groups[day]!.count, room / (days.count - i))
            limits[day] = count
            room -= count
        }
        var kept = [Shot]()
        for day in days {
            let of = groups[day]!
            let opened = try several(of.count, at: 4) { n -> Shot? in
                let one = job.pictures[of[n]]
                guard let laid = try? laid(one.of, side) else { return nil }
                let q = quality(laid, wide)
                return Shot(at: of[n], day: day, said: one.said || one.held == true, held: one.held == true, asked: one.of, laid: laid, fills: q.fills, sharp: q.sharp, fine: q.fine, light: q.light, bright: q.bright, blown: q.blown)
            }, read = opened.compactMap { $0 }
            missed += of.indices.filter { opened[$0] == nil }.map { of[$0] }
            // Flat views cannot anchor the fit, even when several of them look identical.
            let detailed = read.filter { $0.fine >= 0.003 }
            if detailed.isEmpty {
                if let s = read.first(where: \.said) ?? read.first {
                    let why = s.fills < 0.6 ? "part" : s.bright < -5 || s.blown > 0.5 ? "dark" : "blurred"
                    excluded.append((s.at, day, why))
                } else { excluded.append((of.first { job.pictures[$0].said } ?? of[0], day, "unread")) }
            }
            kept += Study.few(detailed, limits[day]!)
        }
        guard Set(kept.map(\.day)).count >= 2 else {
            if let only = kept.first(where: \.said) ?? kept.first { excluded.append((only.at, only.day, "unlike")) }
            shots = []
            return
        }
        let looks = try several(kept.count) { look(kept[$0].laid, unit) }
        for n in kept.indices { kept[n].look = looks[n] }
        shots = kept
        pairs = matched()
        var found = try matches(shots.map(\.look), shots.map(\.laid.shown), side, pairs, lattice, size: Study.patch, reach: Study.reach)
        try wider(&found)
        pulls = Study.pulls(found, pairs, side, like: (0.15, 0.35), lead: (0.03, 0.15))
        try solve()
    }

    /// A rough placement can put the same mark outside the first search. Try twice as far on
    /// a smaller picture. Only a consistent displacement across many patches can replace it.
    func wider(_ found: inout [[Found]]) throws {
        let weak = pairs.indices.filter { p in found[p].filter { $0.like > 0.4 && $0.lead > 0.1 }.count < 24 }
        guard !weak.isEmpty else { return }
        let side = Study.side / 2
        func half(_ plane: [Float]) -> [Float] {
            var out = [Float](repeating: 0, count: side * side)
            for i in out.indices {
                let a = 2 * (i / side * Study.side + i % side), b = a + Study.side
                out[i] = (plane[a] + plane[a + 1] + plane[b] + plane[b + 1]) * 0.25
            }
            return out
        }
        let wide = try matches(shots.map { $0.look.map(half) }, shots.map { half($0.laid.shown) }, side, weak.map { pairs[$0] }, Lattice(Study.k, side), size: 28, reach: Study.reach)
        for (p, row) in zip(weak, wide) {
            let clear = row.filter { $0.like > 0.3 && $0.lead > 0.07 }
            guard clear.count >= 8 else { continue }
            let x = Float(median(clear.map { Double($0.x) })), y = Float(median(clear.map { Double($0.y) }))
            func near(_ f: Found) -> Bool { max(abs(f.x - x), abs(f.y - y)) <= 4 }
            guard max(abs(x), abs(y)) > 8, clear.filter(near).count >= max(8, clear.count / 2) else { continue }
            found[p] = row.map { f in near(f) ? Found(x: 2 * f.x, y: 2 * f.y, like: f.like, lead: f.lead) : Found() }
        }
    }

    /// The pictures the others are measured against: those that are to stay, or all where none is.
    static func steer(_ shots: [Shot]) -> [Shot] { shots.contains { $0.held } ? shots.filter(\.held) : shots }

    /// How far a picture's light is past that at which it is still shown: above 0, it is too dark, even in its brighter part, or
    /// burnt out over half of it. The place itself may have turned dark or pale over most of the window.
    static func light(_ shots: [Shot]) -> (Shot) -> Double {
        let least = limited(median(steer(shots).map(\.bright)) - 1.5, -5, -3.7)
        return { max(least - $0.bright, 4 * ($0.blown - 0.5)) }
    }

    /// How far a picture is past the blur at which it is still shown: above 0, too far. Little of its detail is fine then, and
    /// it has less fine detail than the others. Spots all over a place make less of the detail fine, and none of it less.
    static func blur(_ shots: [Shot]) -> (Shot) -> Double {
        let those = steer(shots), sharp = median(those.map(\.sharp)), fine = median(those.map(\.fine))
        return { min((0.45 * sharp - $0.sharp) / (0.2 * sharp), (0.8 * fine - $0.fine) / (0.2 * fine)) }
    }

    /// At most `most` pictures of a day: the best of each stretch of them, so that a clip's near copies do not fill it.
    static func few(_ day: [Shot], _ most: Int) -> [Shot] {
        guard day.count > most else { return day }
        func worth(_ s: Shot) -> Double { min(s.fills, 0.97) * 2 + min(s.sharp, 1) - 0.5 * max(0, -3.2 - s.light) + (s.said ? 100 : 0) }
        var from = 0
        return (0..<most).map { part in
            let n = day.count / most + (part < day.count % most ? 1 : 0)
            defer { from += n }
            return day[from..<(from + n)].reduce(day[from]) { worth($1) > worth($0) ? $1 : $0 }
        }
    }

    /// Which pictures are held against each other: all of a day, and each with the best two of the nearest days and of a few others.
    func matched() -> [(Int, Int)] {
        let of = (0..<days).map { d in shots.indices.filter { shots[$0].day == d } }, held = (0..<days).filter { !of[$0].isEmpty }
        func worth(_ i: Int) -> Double { min(shots[i].fills, 0.97) * 2 + min(shots[i].sharp, 1) }
        let best = of.map { Array($0.sorted { (worth($0), $1) > (worth($1), $0) }.prefix(2)) }
        var out = Set<[Int]>()
        for (n, d) in held.enumerated() {
            let others = held.indices.filter { $0 != n }.sorted { (abs($0 - n), $0) < (abs($1 - n), $1) }
            let rest = Array(others.dropFirst(4)), step = max(1, rest.count / 3)
            let chosen = others.prefix(4) + stride(from: 0, to: rest.count, by: step).prefix(3).map { rest[$0] }
            for a in of[d] {
                for b in of[d] where b != a { out.insert([min(a, b), max(a, b)]) }
                for m in chosen { for b in best[held[m]] { out.insert([min(a, b), max(a, b)]) } }
            }
        }
        return out.sorted { ($0[0], $0[1]) < ($1[0], $1[1]) }.map { ($0[0], $0[1]) }
    }

    /// What was found of each pair, as the joint solution takes it: how clearly a patch was found is how much it counts.
    static func pulls(_ found: [[Found]], _ pairs: [(Int, Int)], _ side: Int, like: (Double, Double), lead: (Double, Double)) -> [Pull] {
        found.enumerated().compactMap { n, row in
            var pull = Pull(first: pairs[n].0, second: pairs[n].1, places: [], by: [], weight: [])
            for (k, f) in row.enumerated() where f.like > -1 {
                let w = limited((Double(f.like) - like.0) / like.1, 0, 1) * limited((Double(f.lead) - lead.0) / lead.1, 0, 1)
                if w > 0 { pull.places.append(k); pull.by.append([Double(f.x) / Double(side), Double(f.y) / Double(side)]); pull.weight.append(w) }
            }
            return pull.places.isEmpty ? nil : pull
        }
    }

    func solve() throws {
        guard let made = joint(shots.count, pulls, basis(Study.nodes, lattice.x, lattice.y), stiffness(Study.nodes), weight: 3e-3, scales: [0.05, 0.05, 0.03, 0.02, 0.014, 0.010, 0.008, 0.008], parts: 2)
        else { throw LapseError.unsolved }
        bends = made
    }

    /// Goes on with these pictures alone.
    func keep(_ those: [Int]) throws {
        let new = Dictionary(uniqueKeysWithValues: those.enumerated().map { ($1, $0) })
        shots = those.map { shots[$0] }
        pairs = pairs.compactMap { a, b in new[a].flatMap { i in new[b].map { (i, $0) } } }
        pulls = pulls.compactMap { p in new[p.first].flatMap { i in new[p.second].map { Pull(first: i, second: $0, places: p.places, by: p.by, weight: p.weight) } } }
        try solve()
    }

    func bend(_ i: Int) -> Grid { grid(bends[i]) }

    // ------------------------------------------------ what they say of each other

    /// Where every point comes from in a picture as it is bent, and which of them it shows.
    func taken(_ i: Int) -> (x: [Float], y: [Float], shown: [Float]) {
        let side = Study.side, d = bend(i).planes(side), last = Float(side - 1)
        var x = [Float](repeating: 0, count: side * side), y = x
        for r in 0..<side { for c in 0..<side { let at = r * side + c; (x[at], y[at]) = (Float(c) + d[0][at] * Float(side), Float(r) + d[1][at] * Float(side)) } }
        var shown = moved(shots[i].laid.shown, side, x, y)
        for at in shown.indices { shown[at] = shown[at] > 0.5 && x[at] >= 0 && y[at] >= 0 && x[at] <= last && y[at] <= last ? 1 : 0 }
        return (x, y, shown)
    }

    func weigh() throws {
        let side = Study.side, V = shots.count, K = lattice.at.count, m = Study.map, cell = side / m
        struct Bent { var look: [[Float]], shown: [Float], light: [[Float]], fine: [Double] }
        let bent = try several(V) { i -> Bent in
            let p = self.shots[i].laid, (x, y, shown) = self.taken(i)
            let light = [p.r, p.g, p.b].map { moved($0, side, x, y).map { toLinear[Int($0 * 4096)] } }
            var g = [Float](repeating: 0, count: side * side)
            for at in g.indices { g[at] = log2f(max(0.25 * light[0][at] + 0.6 * light[1][at] + 0.15 * light[2][at], 2e-3)) }
            let f = vDSP.subtract(blurred(g, side, 1), blurred(g, side, 4))
            let of = blurred(vDSP.multiply(vDSP.multiply(f, f), shown), side, 6), seen = blurred(shown, side, 6)
            return Bent(look: self.shots[i].look.map { moved($0, side, x, y) }, shown: shown, light: light,
                        fine: self.lattice.at.map { Double((of[$0.y * side + $0.x] / max(seen[$0.y * side + $0.x], 0.05)).squareRoot()) })
        }
        var h = Held()
        // How alike every two pictures are at every place, now that nothing has moved.
        h.see = [Bool](repeating: false, count: V * K)
        let half = Study.patch / 2
        let at = try several(K) { k -> ([Float], [Bool]) in
            let (cx, cy) = self.lattice.at[k], xs = max(0, cx - half)..<min(side, cx + half), ys = max(0, cy - half)..<min(side, cy + half), D = xs.count * ys.count * 3
            var F = [Float](repeating: 0, count: V * D), G = [Float](repeating: 0, count: V * V), seen = [Bool](repeating: false, count: V)
            for v in 0..<V {
                var to = v * D, sum: Float = 0
                for c in 0..<3 { for y in ys { for x in xs { F[to] = bent[v].look[c][y * side + x]; to += 1 } } }
                for y in ys { for x in xs { sum += bent[v].shown[y * side + x] } }
                seen[v] = sum > 0.9 * Float(xs.count * ys.count)
            }
            cblas_sgemm(CblasRowMajor, CblasNoTrans, CblasTrans, Int32(V), Int32(V), Int32(D), 1, F, Int32(D), F, Int32(D), 0, &G, Int32(V))
            let e = (0..<V).map { G[$0 * V + $0] }
            for i in 0..<V { for j in 0..<V { G[i * V + j] /= (e[i] * e[j] + 1e-3).squareRoot() } }
            return (G, seen)
        }
        h.alike = at.flatMap(\.0)
        for k in 0..<K { for v in 0..<V { h.see[v * K + k] = at[k].1[v] } }
        (h.ofDay, h.ofRest) = ([Double](repeating: .nan, count: V * K), [Double](repeating: .nan, count: V * K))
        for i in 0..<V { for k in 0..<K where h.see[i * K + k] {
            var mine = [Double](), others = [Double]()
            for j in 0..<V where j != i && h.see[j * K + k] {
                if shots[j].day == shots[i].day { mine.append(Double(h.alike[(k * V + i) * V + j])) } else { others.append(Double(h.alike[(k * V + i) * V + j])) }
            }
            (h.ofDay[i * K + k], h.ofRest[i * K + k]) = (top(mine), top(others))
        } }
        h.typical = (0..<K).map { k in let v = median(known((0..<V).map { h.ofRest[$0 * K + k] })); return v.isNaN ? 0 : v }
        // Detail at each place against the picture's own middle value and against what the place usually has.
        var fine = (0..<V).flatMap { v in (0..<K).map { h.see[v * K + $0] ? log2(bent[v].fine[$0] + 1e-3) : .nan } }
        func usual() -> [Double] { (0..<K).map { k in median(known((0..<V).map { fine[$0 * K + k] })) } }
        for _ in 0..<2 {
            let u = usual()
            for v in 0..<V { let own = median(known((0..<K).map { fine[v * K + $0] - u[$0] })); for k in 0..<K { fine[v * K + k] -= own } }
        }
        let u = usual()
        for v in 0..<V { for k in 0..<K { fine[v * K + k] -= u[k] } }
        h.fine = fine
        // Their light evened, then what stands out from its surroundings on each day.
        let wells = Lattice(16, side), lit = bent.map { patchLight($0.light, $0.shown, side, wells, 20) }
        let stops = try evenly(lit, pairs, wells)
        let maps = try several(V) { v -> (light: [[Double]], shown: [Bool]) in
            let own = Grid(4, (0..<3).map { c in (0..<16).map { stops[v][$0 * 3 + c] } })?.planes(m)
            var out = [[Double]](repeating: [Double](repeating: .nan, count: m * m), count: 3), shown = [Bool](repeating: false, count: m * m)
            for y in 0..<m { for x in 0..<m {
                var sums = (0.0, 0.0, 0.0), seen: Float = 0, taken: Float = 0
                for r in (y * cell)..<((y + 1) * cell) { for c in (x * cell)..<((x + 1) * cell) {
                    let at = r * side + c
                    seen += bent[v].shown[at]; taken += self.shots[v].laid.shown[at]
                    sums.0 += Double(log2f(max(bent[v].light[0][at], 1.5e-3))); sums.1 += Double(log2f(max(bent[v].light[1][at], 1.5e-3))); sums.2 += Double(log2f(max(bent[v].light[2][at], 1.5e-3)))
                } }
                let all = Float(cell * cell), i = y * m + x
                shown[i] = seen > 0.98 * all && taken > 0.98 * all
                if seen > 0.98 * all { (out[0][i], out[1][i], out[2][i]) = (sums.0 / Double(all) + Double(own?[0][i] ?? 0), sums.1 / Double(all) + Double(own?[1][i] ?? 0), sums.2 / Double(all) + Double(own?[2][i] ?? 0)) }
            } }
            return (out, shown)
        }
        h.shown = maps.map(\.shown)
        let here = (0..<days).filter { d in shots.contains { $0.day == d } }
        let each = try several(here.count) { n -> ([[Double]], [Double]?) in
            let mine = self.shots.indices.filter { self.shots[$0].day == here[n] }
            let middle = (0..<3).map { c in (0..<(m * m)).map { i in median(known(mine.map { maps[$0].light[c][i] })) } }
            guard mine.count > 2 else { return (middle, nil) }
            let off = (0..<3).map { c in (0..<(m * m)).map { i in median(known(mine.map { abs(maps[$0].light[c][i] - middle[c][i]) })) } }
            return (middle, off.flatMap { $0 })
        }
        let red = each.map { zip($0.0[0], $0.0[1]).map(-) }, lum = each.map { d in (0..<(m * m)).map { (d.0[0][$0] + d.0[1][$0] + d.0[2][$0]) / 3 } }
        let usualRed = (0..<(m * m)).map { i in median(known(red.map { $0[i] })) }, usualLum = (0..<(m * m)).map { i in median(known(lum.map { $0[i] })) }
        let out = try several(here.count) { n -> [Double] in
            spots((0..<(m * m)).map { i in let v = abs(red[n][i] - usualRed[i]) + 0.5 * abs(lum[n][i] - usualLum[i]); return v.isNaN ? 0 : v }, m).map { limited($0, 0, 0.5) }
        }
        // Over the days that differ most, so that what came and went in two days counts.
        let count = min(here.count, max(2, (here.count + 3) / 4))
        h.change = (0..<(m * m)).map { i in out.map { $0[i] }.sorted(by: >).prefix(count).reduce(0, +) / Double(count) }
        let within = each.compactMap(\.1)
        h.noise = (0..<(m * m)).map { i in
            let c = (0..<3).map { c -> Double in let v = mean(known(within.map { $0[c * m * m + i] })); return v.isNaN ? 0 : v }
            return abs(c[0] - c[1]) + 0.5 * (c[0] + c[1] + c[2]) / 3
        }
        held = h
    }

    /// The pictures taken from the direction most days have. They are gathered by how alike they are once they lie
    /// together, the two most alike gatherings first, judged by the mean over all pairs between them, so that no single
    /// chance likeness joins two. Other pictures may still be proved by the nearest dates:
    /// the place may have changed all over. Where pictures are to stay, the direction is that of most of their days.
    func oneWay() throws -> [Int] {
        let V = shots.count, K = lattice.at.count, high = max(percentile(held.typical, 90), 1e-3)
        let counts = held.typical.map { let v = limited($0 / high, 0, 1); return v * v }, all = counts.reduce(0, +)
        let usual = zip(held.typical, counts).map(*).reduce(0, +) / max(all, 1e-9), least = max(0.08, 0.3 * usual)
        var total = [[Double]](repeating: [Double](repeating: 0, count: V), count: V), pairs = total
        for i in 0..<V { for j in 0..<V where i != j {
            var sum = 0.0, w = 0.0
            for k in 0..<K where held.see[i * K + k] && held.see[j * K + k] { sum += counts[k] * Double(held.alike[(k * V + i) * V + j]); w += counts[k] }
            if w >= 0.3 * all, w > 0 { total[i][j] = sum / w; pairs[i][j] = 1 }
        } }
        var of = Array(0..<V), alive = Set(0..<V)
        while alive.count > 1 {
            var best = (-1.0, 0, 0)
            let left = alive.sorted()
            for (n, i) in left.enumerated() { for j in left[(n + 1)...] where pairs[i][j] > 0 { let v = total[i][j] / pairs[i][j]; if v > best.0 { best = (v, i, j) } } }
            guard best.0 >= least else { break }
            let (_, i, j) = best
            for a in 0..<V { total[i][a] += total[j][a]; pairs[i][a] += pairs[j][a] }
            for a in 0..<V { total[a][i] += total[a][j]; pairs[a][i] += pairs[a][j] }
            alive.remove(j)
            for a in 0..<V where of[a] == j { of[a] = i }
        }
        func rank(_ g: Int) -> (Int, Int, Int, Int) {
            let mine = shots.indices.filter { of[$0] == g }
            return (Set(mine.filter { shots[$0].held }.map { shots[$0].day }).count, Set(mine.map { shots[$0].day }).count, mine.count, -g)
        }
        guard let best = Set(of).max(by: { rank($0) < rank($1) }) else { return [] }
        let mine = shots.indices.filter { of[$0] == best }, held = Set(mine.map { shots[$0].day })
        let lies = try several(V, at: 2) { i -> Bool in
            guard of[i] != best, held.count > 1 else { return of[i] == best }
            func far(_ j: Int) -> (Int, Int) { (abs(self.shots[j].day - self.shots[i].day), j) }
            let those = [i] + mine.filter { self.shots[$0].day != self.shots[i].day }.sorted { far($0) < far($1) }.prefix(6), at = those.map { self.taken($0) }
            let looks = zip(those, at).map { n, at in self.shots[n].look.map { moved($0, Study.side, at.x, at.y) } }
            return try inPlace(looks, at.map(\.shown), Study.side, places: 9, size: 90, reach: 14, off: 2) > 0.3
        }
        return shots.indices.filter { lies[$0] }
    }

    /// How the shape of each picture's bend differs from another's inside a box, past any turn, scale, and shift: from the
    /// same direction, none does. In sides of the box.
    func apart(_ box: [Double]) -> [[Double]] {
        let c = (0..<9).map { (Double($0) + 0.5) / 9 }, x = c.flatMap { _ in c }, y = c.flatMap { v in c.map { _ in v } }
        let B = basis(Study.nodes, x.map { box[0] + $0 * box[2] }, y.map { box[1] + $0 * box[2] }), N = Study.nodes * Study.nodes
        let zx = x.map { $0 - 0.5 }, zy = y.map { $0 - 0.5 }, size = zip(zx, zy).map { $0 * $0 + $1 * $1 }.reduce(0, +)
        let shapes = bends.map { g -> ([Double], [Double]) in
            var dx = [Double](repeating: 0, count: 81), dy = dx
            for k in 0..<81 { for q in 0..<N { dx[k] += B[k * N + q] * g[q * 2] / box[2]; dy[k] += B[k * N + q] * g[q * 2 + 1] / box[2] } }
            let (mx, my) = (mean(dx), mean(dy))
            var a = 0.0, b = 0.0
            for k in 0..<81 { dx[k] -= mx; dy[k] -= my; a += dx[k] * zx[k] + dy[k] * zy[k]; b += dy[k] * zx[k] - dx[k] * zy[k] }
            for k in 0..<81 { dx[k] -= (a * zx[k] - b * zy[k]) / size; dy[k] -= (a * zy[k] + b * zx[k]) / size }
            return (dx, dy)
        }
        return shapes.map { p in shapes.map { q in
            var sum = 0.0
            for k in 0..<81 { let (u, v) = (p.0[k] - q.0[k], p.1[k] - q.1[k]); sum += u * u + v * v }
            return (sum / 81).squareRoot()
        } }
    }

    /// Which pictures may decide the window: in focus, neither too dark nor burnt out, and from near enough the direction
    /// most days have.
    func sortOut() {
        let far = apart([0.2, 0.2, 0.6]), blur = Study.blur(shots), light = Study.light(shots)
        let fine = shots.map { blur($0) < 0 && light($0) < 0 }
        func rank(_ i: Int) -> (Int, Int, Int, Double, Int) {
            let near = shots.indices.filter { fine[$0] && far[i][$0] < 0.035 }
            return (Set(near.filter { shots[$0].held }.map { shots[$0].day }).count, Set(near.map { shots[$0].day }).count, near.count, -median(far[i]), -i)
        }
        center = shots.indices.max { rank($0) < rank($1) } ?? 0
        plain = shots.indices.map { fine[$0] && far[center][$0] < 0.06 }
    }

    /// The places where something lies over what is shown. With two or more other pictures of the day that agree there: this
    /// one does not, and is unlike the other days too. With one: the two differ, and this one is much less like the other
    /// days. With none: unlike every other day, with less than half the detail the place has, and reaching in from outside,
    /// as what is laid over a place does. A change of the place lies within it.
    func cover() {
        let V = shots.count, K = lattice.at.count, k1 = Study.k, S = held.ofDay, C = held.ofRest, usual = held.typical
        let pair = (0..<K).map { k -> Double in let v = median(known((0..<V).map { S[$0 * K + k] })); return v.isNaN ? 0 : v }
        func beside(_ k: Int) -> [Int?] {
            let (r, c) = k.quotientAndRemainder(dividingBy: k1)
            return [r > 0 ? k - k1 : nil, r < k1 - 1 ? k + k1 : nil, c > 0 ? k - 1 : nil, c < k1 - 1 ? k + 1 : nil]
        }
        hidden = [Bool](repeating: false, count: V * K)
        for i in 0..<V {
            let mates = shots.indices.filter { $0 != i && shots[$0].day == shots[i].day }
            var over = [Bool](repeating: false, count: K), alone = over
            for k in 0..<K where held.see[i * K + k] && usual[k] >= 0.12 {
                let m = mates.filter { held.see[$0 * K + k] }, best = m.map { S[$0 * K + k] }.filter { !$0.isNaN }.max() ?? .nan, mine = C[i * K + k]
                if m.count >= 2 && best > 0.3 { over[k] = S[i * K + k] < 0.5 * best && mine < 0.7 * usual[k] }
                else if m.count == 1 { over[k] = Double(held.alike[(k * V + i) * V + m[0]]) < 0.5 * pair[k] && mine < 0.6 * C[m[0] * K + k] }
                else { over[k] = mine < 0.4 * usual[k] && held.fine[i * K + k] < -1; alone[k] = over[k] }
            }
            var next = (0..<K).filter { over[$0] && beside($0).contains { $0 == nil || !held.see[i * K + $0!] } }, reached = Set(next)
            while let k = next.popLast() {
                for q in beside(k).compactMap({ $0 }) where over[q] && reached.insert(q).inserted { next.append(q) }
            }
            for k in 0..<K where alone[k] && !reached.contains(k) { over[k] = false }
            // One place alone is chance: something laid over takes in its neighbors.
            for k in 0..<K where over[k] { hidden[i * K + k] = beside(k).contains { $0.map { over[$0] } ?? false } }
        }
    }

    /// The square that holds what changes, where the pictures match from day to day, filled on nearly every day. It holds the
    /// middle of the site with some room around it, and lies off that middle only for a clear change: with few days, what
    /// differs between them is as likely their light and direction. In shares of the square studied: left, top, side.
    func window() -> [Double]? {
        let m = Study.map, high = max(1e-3, percentile(held.typical, 90))
        let like = grown(held.typical, Study.k, m).map { limited($0 / high, 0, 1) }
        let soft = blurred(held.noise.map(Float.init), m, 0.03 * Float(m))
        var what = (0..<(m * m)).map { max(held.change[$0] - 0.5 * Double(soft[$0]), 0) * limited((like[$0] - 0.5) / 0.3, 0, 1) }
        let most = what.max() ?? 0
        what = what.map { max($0 - 0.2 * most, 0) }
        let all = max(what.reduce(0, +), 3), room = m / 10, K = lattice.at.count  // less change than this in all is what light and noise leave
        let missing = held.shown.map { Areas($0.map { $0 ? 0 : 1 }, m) }
        let over = shots.indices.map { i in Areas(grown((0..<K).map { hidden[i * K + $0] ? 1 : 0 }, Study.k, m).map { $0 > 0.5 ? 1 : 0 }, m) }
        let changed = Areas(what.map { $0 / all }, m), alike = Areas(like, m)
        let may = shots.indices.filter { plain[$0] }, of = Double(max(1, Set(may.map { shots[$0].day }).count)), pull = 1.5 + 20 / of
        var best: (Double, [Double])?
        for n in stride(from: Int(0.38 * Double(m)), through: Int(Double(m) / wide), by: 2) {
            let edges = [0.08, 0.14, 0.20].map { Int((($0 * Double(n))).rounded(.toNearestOrEven)) }, area = Double(n * n)
            for y in stride(from: 0, through: m - n, by: 2) { for x in stride(from: 0, through: m - n, by: 2) {
                guard max(abs(2 * x + n - m), abs(2 * y + n - m)) <= n - 2 * room else { continue }
                let full = Double(Set(may.filter { missing[$0].over(x, y, n) <= 0.001 * area && over[$0].over(x, y, n) < 0.05 * area }.map { shots[$0].day }).count) / of
                guard full > 0 else { continue }
                let inside = mean(edges.map { changed.over(x + $0, y + $0, n - 2 * $0) }), match = alike.over(x, y, n) / area
                let (cx, cy) = ((Double(x) + Double(n) / 2) / Double(m) - 0.5, (Double(y) + Double(n) / 2) / Double(m) - 0.5)
                let worth = 2.5 * log(full) + log(0.05 + inside) + log(max(match, 0.01)) + 0.35 * log(Double(n) / Double(m)) - pull * (cx * cx + cy * cy)
                if best == nil || worth > best!.0 + 1e-9 { best = (worth, [Double(x) / Double(m), Double(y) / Double(m), Double(n) / Double(m)]) }
            } }
        }
        return best?.1
    }

    /// The best picture of each day in the window, and why a day has none that is fit to be shown.
    func choose(_ box: [Double]) -> (shown: [Int], alternates: [Int], left: [(at: Int, why: String)]) {
        let V = shots.count, K = lattice.at.count
        let inside = (0..<K).filter { lattice.x[$0] > box[0] && lattice.x[$0] < box[0] + box[2] && lattice.y[$0] > box[1] && lattice.y[$0] < box[1] + box[2] }
        let those = Study.steer(shots), sharp = median(those.map(\.sharp)), usualLight = median(those.map(\.light)), blur = Study.blur(shots), light = Study.light(shots), far = apart(box)[center]
        var worth = [Double](repeating: 0, count: V), wrong = [[(String, Double)]](repeating: [], count: V)
        for i in 0..<V {
            let s = shots[i], fill = sees(s.asked, box, bend(i), 40), over = mean(inside.map { hidden[i * K + $0] ? 1 : 0 })
            let ratio = known(inside.map { held.ofRest[i * K + $0] / max(held.typical[$0], 0.1) }), cross = ratio.isEmpty ? 0 : mean(ratio)
            let across = pixels(s.asked, box)
            worth[i] = 2 * min(cross, 1.15) - 8 * max(0, 0.995 - fill) - 4 * max(0, over - 0.02) - 12 * max(0, far[i] - 0.012)
            worth[i] += 0.5 * min(s.sharp / sharp, 1.1) - 0.25 * max(0, usualLight - 1 - s.light) - 0.3 * max(0, log2(500 / across)) - s.blown
            // What keeps a picture from being shown, each as how far past its limit it is.
            wrong[i] = [("part", (0.955 - fill) / 0.2), ("blurred", blur(s)), ("dark", light(s)),
                        ("turned", (far[i] - 0.06) / 0.02), ("hidden", (over - 0.15) / 0.1), ("small", log2(200 / across))]
            if let most = wrong[i].map(\.1).max(), most > 0 { worth[i] = -2 * most }
        }
        func alike(_ i: Int, _ j: Int) -> Double {
            let v = inside.filter { held.see[i * K + $0] && held.see[j * K + $0] }.map { Double(held.alike[($0 * V + i) * V + j]) }
            return v.isEmpty ? 0 : mean(v)
        }
        let here = Set(shots.map(\.day)).sorted(), of = here.map { d in shots.indices.filter { shots[$0].day == d } }
        func fit(_ i: Int) -> Bool { !wrong[i].contains { $0.1 > 0 } }
        /// Of a day's pictures the one a person chose, or the best of those fit to be shown, or else the one that comes nearest.
        func best(_ those: [Int], _ value: (Int) -> Double) -> Int {
            if let said = those.first(where: { shots[$0].said && fit($0) }) { return said }
            let from = those.contains(where: fit) ? those.filter(fit) : those
            return from.reduce(from[0]) { value($1) > value($0) ? $1 : $0 }
        }
        var pick = of.map { best($0) { worth[$0] } }
        for _ in 0..<3 {  // of a day's pictures, the one that goes best with what the other days show
            for n in here.indices {
                let others = here.indices.filter { $0 != n && fit(pick[$0]) }.map { (pick[$0], 1 / Double(1 + abs($0 - n))) }, all = max(others.map(\.1).reduce(0, +), 1e-9)
                pick[n] = best(of[n]) { i in worth[i] + 2 * others.map { alike(i, $0.0) * $0.1 }.reduce(0, +) / all }
            }
        }
        let others = shots.indices.filter { fit($0) && !pick.contains($0) }
        return (pick.filter(fit), others, pick.filter { !fit($0) }.map { i in (i, wrong[i].reduce(wrong[i][0]) { $1.1 > $0.1 ? $1 : $0 }.0) })
    }
}

func grid(_ bend: [Double]) -> Grid {
    let n = Int(Double(bend.count / 2).squareRoot().rounded())
    return Grid(n, [0, 1].map { p in (0..<(n * n)).map { limited(bend[$0 * 2 + p], -8, 8) } })!
}

/// Of the site's own window: how much of it a picture shows, how much of its detail is fine, that fine detail itself, and its
/// light in stops. Of all that was studied: the light that a fifth of it is brighter than, and how much of it is burnt out.
func quality(_ p: Laid, _ wide: Double) -> (fills: Double, sharp: Double, fine: Double, light: Double, bright: Double, blown: Double) {
    let n = p.side, reach = 0.4 / wide
    var g = [Float](repeating: 0, count: n * n)
    for i in g.indices { g[i] = log2f(max(0.25 * toLinear[Int(p.r[i] * 4096)] + 0.6 * toLinear[Int(p.g[i] * 4096)] + 0.15 * toLinear[Int(p.b[i] * 4096)], 1e-3)) }
    let near = blurred(g, n, 1), wider = blurred(g, n, 4), edge = blurred(p.shown, n, 3)
    var inner = 0, seen = 0, light = [Float](), fine = (0.0, 0.0, 0), core = fine
    for y in 0..<n { for x in 0..<n where max(abs((Double(x) + 0.5) / Double(n) - 0.5), abs((Double(y) + 0.5) / Double(n) - 0.5)) < reach {
        let i = y * n + x
        inner += 1
        guard p.shown[i] > 0 else { continue }
        seen += 1
        light.append(g[i])
        let (a, b) = (Double(g[i] - near[i]), Double(near[i] - wider[i]))
        fine = (fine.0 + a * a, fine.1 + b * b, fine.2 + 1)
        if edge[i] > 0.99 { core = (core.0 + a * a, core.1 + b * b, core.2 + 1) }
    } }
    guard seen >= 200 else { return (0, 0, 0, -9, -9, 1) }
    let of = core.2 >= 200 ? core : fine, f = (of.0 / Double(of.2)).squareRoot(), m = (of.1 / Double(of.2)).squareRoot()
    let shown = g.indices.filter { p.shown[$0] > 0 }
    var all = shown.map { g[$0] }
    vDSP.sort(&light, sortOrder: .ascending)
    vDSP.sort(&all, sortOrder: .ascending)
    return (Double(seen) / Double(inner), f / (m + 0.02), f, Double(light[light.count / 2]), Double(all[all.count * 4 / 5]),
            Double(shown.filter { max(p.r[$0], p.g[$0], p.b[$0]) > 0.985 }.count) / Double(shown.count))
}

/// How far each place stands out from what lies on both sides of it, whichever way one looks: a spot does, an edge or the
/// border of a shadow does not. Two sizes of spot, up to about a tenth and a fifth of the square across.
func spots(_ v: [Double], _ m: Int) -> [Double] {
    var out = [Double](repeating: 0, count: m * m)
    for (far, soft) in [(0.055, 0.012), (0.10, 0.02)] {
        let c = blurred(v.map(Float.init), m, Float(soft * Double(m))), R = Int((far * Double(m)).rounded(.toNearestOrEven)), slant = Int((Double(R) * 0.7).rounded(.toNearestOrEven))
        func at(_ y: Int, _ x: Int) -> Double { Double(c[min(max(y, 0), m - 1) * m + min(max(x, 0), m - 1)]) }
        for y in 0..<m { for x in 0..<m {
            let low = [(0, R), (R, 0), (slant, slant), (slant, -slant)].map { at(y, x) - max(at(y + $0.0, x + $0.1), at(y - $0.0, x - $0.1)) }.min()!
            out[y * m + x] = max(out[y * m + x], low)
        } }
    }
    return out
}

/// A `k` x `k` map made `m` x `m`, joined straight.
func grown(_ v: [Double], _ k: Int, _ m: Int) -> [Double] {
    let c = (0..<m).map { limited((Double($0) + 0.5) / Double(m) * Double(k) - 0.5, 0, Double(k - 1)) }, i = c.map { min(Int($0), k - 2) }
    return (0..<m).flatMap { y in (0..<m).map { x in
        let (p, q) = (i[y], i[x]), (f, g) = (c[y] - Double(p), c[x] - Double(q))
        return (v[p * k + q] * (1 - g) + v[p * k + q + 1] * g) * (1 - f) + (v[(p + 1) * k + q] * (1 - g) + v[(p + 1) * k + q + 1] * g) * f
    } }
}

/// How much of a box (in shares of the square asked for) a picture shows, as taken and as bent: the worse of the two.
func sees(_ asked: Asked, _ box: [Double], _ bend: Grid, _ k: Int = 60) -> Double {
    let c = (0..<k).map { (Double($0) + 0.5) / Double(k) }, x = c.flatMap { _ in c.map { box[0] + $0 * box[2] } }, y = c.flatMap { v in c.map { _ in box[1] + v * box[2] } }
    let n = bend.n, B = basis(n, x, y)
    var taken = 0, bent = 0
    func there(_ u: Double, _ v: Double) -> Bool {
        let p = asked.corner[0] + u * asked.across[0] + v * asked.down[0], q = asked.corner[1] + u * asked.across[1] + v * asked.down[1]
        return p >= 0 && q >= 0 && p <= 1 && q <= 1
    }
    for i in x.indices {
        var (dx, dy) = (0.0, 0.0)
        for q in 0..<(n * n) { dx += B[i * n * n + q] * Double(bend.parts[0][q]); dy += B[i * n * n + q] * Double(bend.parts[1][q]) }
        taken += there(x[i], y[i]) ? 1 : 0
        bent += there(x[i] + dx, y[i] + dy) ? 1 : 0
    }
    return Double(min(taken, bent)) / Double(k * k)
}

/// The largest box inside this one that every picture fills.
func trimmed(_ of: [(Asked, Grid)], _ box: [Double]) -> [Double] {
    func low(_ b: [Double], _ k: Int, _ least: Double) -> Double {
        var out = 1.0
        for (asked, bend) in of { out = min(out, sees(asked, b, bend, k)); if out <= least { break } }
        return out
    }
    var best = (low(box, 60, -1), box)
    if best.0 > 0.9975 { return box }
    for step in 1...3 {
        let n = box[2] * (1 - 0.02 * Double(step)), room = box[2] - n
        for y in [0, 0.25, 0.5, 0.75, 1] { for x in [0, 0.25, 0.5, 0.75, 1] {
            let b = [box[0] + x * room, box[1] + y * room, n], v = low(b, 40, best.0)
            if v > best.0 { best = (v, b) }
        } }
        if best.0 > 0.9975 { break }
    }
    return best.1
}

/// How many of the picture's own pixels lie along one side of the box.
func pixels(_ asked: Asked, _ box: [Double]) -> Double {
    guard let source = CGImageSourceCreateWithURL(URL(fileURLWithPath: asked.path) as CFURL, nil), let p = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
          let pw = p[kCGImagePropertyPixelWidth] as? Double, let ph = p[kCGImagePropertyPixelHeight] as? Double else { return 1 }
    let turned = (5...8).contains(p[kCGImagePropertyOrientation] as? Int ?? 1), (w, h) = turned ? (ph, pw) : (pw, ph)
    return max(1, hypot(asked.across[0] * w, asked.across[1] * h) * box[2])
}

// ---------------------------------------------------------------- how each picture's light is evened

/// The light on each patch: the mean stops of each channel, and how much of the patch is shown.
func patchLight(_ light: [[Float]], _ shown: [Float], _ side: Int, _ places: Lattice, _ size: Int) -> [(stops: [Double], seen: Double)] {
    let half = size / 2
    return places.at.map { at in
        var sums = [0.0, 0.0, 0.0], seen = 0.0, all = 0.0
        for y in max(0, at.y - half)..<min(side, at.y + half) { for x in max(0, at.x - half)..<min(side, at.x + half) {
            all += 1
            let i = y * side + x
            guard shown[i] > 0 else { continue }
            seen += 1
            for c in 0..<3 { sums[c] += Double(log2f(max(light[c][i], 1.5e-3))) }
        } }
        return (sums.map { $0 / max(seen, 1) }, seen / all)
    }
}

func usableLight(_ patch: (stops: [Double], seen: Double)) -> Bool {
    patch.seen > 0.9 && patch.stops.min()! > -8.5 && patch.stops.max()! < -0.03
}

/// Smooth stops for each channel of each picture, at 4 x 4 nodes, from the patches every pair shares, solved together.
/// Light makes a place darker or lighter, and bluer or yellower: lamps and daylight differ along that one line of color.
/// What leaves the line, redder or greener, is a change of the place. So it is evened by a level and a slope over the whole
/// square alone, and a part that turned redder stays so. The rest is evened at every node, a patch counting less the
/// further it left the line.
func evenly(_ lit: [[(stops: [Double], seen: Double)]], _ pairs: [(Int, Int)], _ places: Lattice, protectChanges: Bool = false) throws -> [[Double]] {
    let good = lit.map { $0.map(usableLight) }
    let shared = pairs.map { i, j in places.at.indices.filter { good[i][$0] && good[j][$0] } }
    /// The surfaces, at n x n nodes, that bring together what each picture's patches say, and how far apart that leaves them.
    func together(_ of: [[[Double]]], _ n: Int, _ count: [[Double]]? = nil) throws -> (nodes: [[Double]], apart: [[Double]]) {
        let B = basis(n, places.x, places.y), parts = of[0][0].count
        let pulls = pairs.indices.map { p in
            Pull(first: pairs[p].0, second: pairs[p].1, places: shared[p], by: shared[p].map { k in zip(of[pairs[p].0][k], of[pairs[p].1][k]).map(-) }, weight: count?[p] ?? shared[p].map { _ in 1 })
        }
        let stiffnessWeight = protectChanges && n == 4 ? 0.06 : 0.01
        guard let nodes = joint(lit.count, pulls, B, stiffness(n), weight: stiffnessWeight, scales: [1, 0.7, 0.5, 0.35, 0.25, 0.2, 0.2, 0.2], parts: parts) else { throw LapseError.unsolved }
        let given = nodes.map { applied(B, $0, parts) }
        return (nodes, pulls.map { pull in pull.places.indices.map { n in pull.by[n][0] + given[pull.first][pull.places[n] * parts] - given[pull.second][pull.places[n] * parts] } })
    }
    // Red less green and blue less green, turned so that the light's own line is one of the two.
    let (u, v) = (0.566, 0.824), c = (0..<4).map { Double($0) / 3 }
    func color(_ s: [Double]) -> (off: Double, along: Double) { (v * (s[0] - s[1]) + u * (s[2] - s[1]), v * (s[2] - s[1]) - u * (s[0] - s[1])) }
    let off = try together(lit.map { $0.map { [color($0.stops).off] } }, 2), steady = basis(2, c.flatMap { _ in c }, c.flatMap { y in c.map { _ in y } })
    let level = lit.map { $0.map { [$0.stops.reduce(0, +) / 3, color($0.stops).along] } }
    var weight = off.apart.map { $0.map { 1 / pow(1 + $0 * $0 / 0.01, 2) } }
    if protectChanges {
        // A local change of brightness can have no tint. Measure it against a broad gradient before
        // fitting the finer light surface, so it cannot steer that surface toward itself.
        for (p, (i, j)) in pairs.enumerated() where !shared[p].isEmpty {
            let gap = shared[p].map { k in level[i][k][0] - level[j][k][0] }
            let center = median(gap)
            for k in gap.indices {
                let d = gap[k] - center
                weight[p][k] /= pow(1 + d * d, 2)
            }
        }
        let slope = try together(level, 2, weight)
        for p in weight.indices {
            for k in weight[p].indices {
                let d = slope.apart[p][k]
                weight[p][k] /= pow(1 + d * d / 0.0225, 2)
            }
        }
    }
    let rest = try together(level, 4, weight)
    return lit.indices.map { i in
        let left = applied(steady, off.nodes[i], 1)
        return left.indices.flatMap { q -> [Double] in
            let (all, along) = (rest.nodes[i][q * 2], rest.nodes[i][q * 2 + 1]), red = v * left[q] - u * along, blue = u * left[q] + v * along, green = all - (red + blue) / 3
            return [green + red, green, green + blue]
        }
    }
}

// ---------------------------------------------------------------- the pictures shown, matched again finer

func boxed(_ asked: Asked, _ box: [Double], _ bend: [Double]?) -> Asked {
    func part(_ u: Double, _ v: Double, _ i: Int) -> Double { asked.corner[i] + u * asked.across[i] + v * asked.down[i] }
    let said = bend.map { b -> BendSaid in let n = b.count / 2; return BendSaid(n: Int(Double(n).squareRoot().rounded()), x: (0..<n).map { b[$0 * 2] }, y: (0..<n).map { b[$0 * 2 + 1] }) }
    return Asked(path: asked.path, corner: [part(box[0], box[1], 0), part(box[0], box[1], 1)], across: asked.across.map { $0 * box[2] }, down: asked.down.map { $0 * box[2] }, bend: said)
}

/// A bend over one square, said over a box inside it.
func within(_ bend: [Double], _ box: [Double]) -> [Double] {
    let n = Study.nodes, c = (0..<n).map { Double($0) / Double(n - 1) }, x = c.flatMap { _ in c.map { box[0] + $0 * box[2] } }, y = c.flatMap { v in c.map { _ in box[1] + v * box[2] } }
    return applied(basis(n, x, y), bend).map { $0 / box[2] }
}

/// A grid's parts at the places a basis stands for.
func applied(_ B: [Double], _ g: [Double], _ parts: Int = 2) -> [Double] {
    let N = g.count / parts, K = B.count / N
    var out = [Double](repeating: 0, count: K * parts)
    for k in 0..<K { for q in 0..<N { for p in 0..<parts { out[k * parts + p] += B[k * N + q] * g[q * parts + p] } } }
    return out
}

/// Of the parts of the first of these pictures, how many are found in the others just where they lie there, and not beside it.
/// What came up all over a place leaves a picture little like the others, and still a share of its parts are found so. Of a
/// picture of another place, or one laid wrong, next to none are.
func inPlace(_ looks: [[[Float]]], _ shown: [[Float]], _ side: Int, places: Int, size: Int, reach: Int, off: Float, lead: Float = 0) throws -> Double {
    let parts = try matches(looks, shown, side, (1..<max(1, looks.count)).map { (0, $0) }, Lattice(places, side), size: size, reach: reach).flatMap { $0 }.filter { $0.like > -1 }
    return parts.isEmpty ? 0 : Double(parts.filter { hypotf($0.x, $0.y) <= off && $0.lead >= lead }.count) / Double(parts.count)
}

/// Keep a single connected set. A stack of near copies from one day must not outweigh more dates.
func connected(_ days: [Int], _ pairs: [(Int, Int)], _ references: Set<Int>) -> Set<Int> {
    var group = Array(days.indices)
    for (i, j) in pairs where group[i] != group[j] {
        let to = min(group[i], group[j]), from = max(group[i], group[j])
        for k in group.indices where group[k] == from { group[k] = to }
    }
    func rank(_ members: [Int]) -> (Int, Int, Int, Int) {
        let held = Set(members.filter { references.contains($0) }.map { days[$0] })
        return (held.count, Set(members.map { days[$0] }).count, members.count, -members[0])
    }
    let sets = Dictionary(grouping: days.indices) { group[$0] }
    let confirmed = sets.values.filter { Set($0.map { days[$0] }).count >= 2 }
    guard let best = confirmed.max(by: { rank($0) < rank($1) }) else { return [] }
    return Set(best)
}

/// Refit progressively smaller patches in the chosen window, keeping the mean bend at zero.
/// Then verify where larger patches actually land, independently of the fit's own score.
func refined(_ of: [Asked], _ start: [[Double]], _ days: [Int]) throws -> (bends: [[Double]], alike: [Double], links: [(Int, Int)]) {
    let side = 384, plan = [(size: 56, reach: 16, k: 11), (size: 44, reach: 10, k: 13), (size: 38, reach: 7, k: 15)]
    let n = Study.nodes, N = n * n, V = of.count, c = (0..<n).map { Double($0) / Double(n - 1) }, nx = c.flatMap { _ in c }, ny = c.flatMap { v in c.map { _ in v } }
    let every = (1..<V).flatMap { apart in (0..<(V - apart)).map { ($0, $0 + apart) } }
    func judged(_ h: [[Double]], _ laidOut: [Laid], _ looks: [[[Float]]], _ pairs: [(Int, Int)]) throws -> (bends: [[Double]], alike: [Double], links: [(Int, Int)]) {
        let checks = pairs.filter { days[$0.0] != days[$0.1] }
        let places = Lattice(9, side)
        let found = try matches(looks, laidOut.map(\.shown), side, checks, places, size: 90, reach: 16)
        var alike = [Double](repeating: 0, count: V), links = [(Int, Int)]()
        for ((i, j), row) in zip(checks, found) {
            let seen = row.filter { $0.like > -1 }.count
            let hits = row.indices.filter { k in
                let f = row[k]
                return f.like > 0.12 && f.lead >= 0.02 && hypotf(f.x, f.y) <= 1.5
            }
            let score = Double(hits.count) / Double(max(1, seen))
            guard hits.count >= 8, score >= 0.20 else { continue }
            // Patches clustered at a single detail tell little about the rest of the window.
            let x = hits.map { places.x[$0] }, y = hits.map { places.y[$0] }
            guard x.max()! - x.min()! > 0.3, y.max()! - y.min()! > 0.3 else { continue }
            links.append((i, j))
            alike[i] = max(alike[i], score)
            alike[j] = max(alike[j], score)
        }
        return (h, alike, links)
    }
    func pictured(_ h: [[Double]]) throws -> (laidOut: [Laid], looks: [[[Float]]]) {
        let laidOut = try several(V, at: 6) { try laid(boxed(of[$0], [0, 0, 1], h[$0]), side) }
        return (laidOut, try several(V) { look(laidOut[$0], 1) })
    }
    func matched(_ pairs: [(Int, Int)]) throws -> (bends: [[Double]], alike: [Double], links: [(Int, Int)]) {
        var h = start
        for (size, reach, k) in plan {
            let places = Lattice(k, side), (laidOut, looks) = try pictured(h)
            let pulls = Study.pulls(try matches(looks, laidOut.map(\.shown), side, pairs, places, size: size, reach: reach), pairs, side, like: (0.12, 0.35), lead: (0.03, 0.12))
            // Nothing to pull by leaves the bends as they are. Whether two lie together is asked all the same.
            guard !pulls.isEmpty else { return try judged(h, laidOut, looks, pairs) }
            guard let more = joint(V, pulls, basis(n, places.x, places.y), stiffness(n), weight: 2e-3, scales: [0.03, 0.02, 0.012, 0.008, 0.006, 0.005, 0.005], parts: 2, from: h) else { throw LapseError.unsolved }
            // What is added goes on top of what was there: taken from where the new bend says, and there from where the old one did.
            let new = (0..<V).map { v -> [Double] in
                let there = applied(basis(n, (0..<N).map { nx[$0] + more[v][$0 * 2] }, (0..<N).map { ny[$0] + more[v][$0 * 2 + 1] }), h[v])
                return zip(more[v], there).map(+)
            }
            let usual = (0..<(N * 2)).map { q in new.map { $0[q] }.reduce(0, +) / Double(V) }
            let back = basis(n, (0..<N).map { nx[$0] - usual[$0 * 2] }, (0..<N).map { ny[$0] - usual[$0 * 2 + 1] })
            h = new.map { zip(applied(back, $0), usual).map(-) }
        }
        let (laidOut, looks) = try pictured(h)
        return try judged(h, laidOut, looks, pairs)
    }
    // Of many pictures, those far apart are not all matched with each other. Where none is then found to lie with another,
    // two that were not matched may still do so, as with days between them that a person chose: every pair is matched.
    let near = every.filter { i, j in
        // Every view in a long burst needs a chance to meet a picture from another date.
        let nextDay = days[i] != days[j] && (days[i + 1] == days[j] || days[j - 1] == days[i])
        return nextDay || j - i <= 6 || (i + j) % 3 == 0
    }.sorted { ($0.0, $0.1) < ($1.0, $1.1) }
    let found = try matched(near)
    return found.links.isEmpty && near.count < every.count ? try matched(every) : found
}

/// The time-lapse of a site: the window, the picture of each day, and how each is bent and lit.
func study(_ data: Data) throws -> [String: Any] {
    let job = try JSONDecoder().decode(StudyJob.self, from: data)
    guard job.wide >= 1, job.wide <= 3, !job.pictures.isEmpty, job.pictures.count <= 5000, job.pictures.allSatisfy({ $0.day >= 0 && $0.day < 5000 }),
          job.box.map({ $0.count == 3 && $0.allSatisfy(\.isFinite) && $0[2] > 0.05 && $0[2] <= 1 }) ?? true else { throw LapseError.arguments }
    let s = try Study(job), own = (1 - 1 / job.wide) / 2
    var left = s.excluded, box = job.box ?? [own, own, 1 / job.wide], shown = [Int](), preferred = [Int]()
    if !s.shots.isEmpty {
        try s.weigh()
        // One day alone cannot establish the usual direction. Every candidate is checked again after fitting.
        let before = s.shots, gathered = try s.oneWay(), several = Set(gathered.map { before[$0].day }).count > 1
        let way = before.indices.filter { !several || gathered.contains($0) || before[$0].said }, held = Set(way.map { before[$0].day })
        let blur = Study.blur(before), light = Study.light(before)
        for d in Set(before.map(\.day)).sorted() where !held.contains(d) {
            let mine = before.filter { $0.day == d }, best = mine.reduce(mine[0]) { $1.worth > $0.worth ? $1 : $0 }
            // One that shows too little, or is too dark or too blurred, is like no other for that reason, not for its direction.
            let why = best.fills < 0.6 ? "part" : light(best) > 0 ? "dark" : blur(best) > 0 ? "blurred" : "turned"
            left.append((best.at, d, why))
        }
        if way.count < before.count { try s.keep(way); try s.weigh() }
        s.sortOut()
        s.cover()
        if job.box == nil, let found = s.window() { box = found }
        let chosen = s.choose(box)
        preferred = chosen.shown
        shown = (preferred + chosen.alternates).sorted()
        left += chosen.left.map { (s.shots[$0.at].at, s.shots[$0.at].day, $0.why) }
        if !shown.isEmpty, job.box == nil { box = trimmed(preferred.map { (s.shots[$0].asked, s.bend($0)) }, box) }
    }
    var bends = [[Double]](), stops = [[Double]](), alike = [Double]()
    func restrict(_ keep: Set<Int>, _ why: String) {
        let kept = shown.indices.filter { keep.contains($0) }.map { shown[$0] }
        let days = Set(kept.map { s.shots[$0].day })
        for i in preferred where shown.contains(i) && !days.contains(s.shots[i].day) {
            left.append((s.shots[i].at, s.shots[i].day, why))
        }
        preferred = preferred.filter { kept.contains($0) }
        var picked = Set(preferred.map { s.shots[$0].day })
        for i in kept where picked.insert(s.shots[i].day).inserted { preferred.append(i) }
        shown = kept
    }
    while !shown.isEmpty {
        let days = shown.map { s.shots[$0].day }
        guard Set(days).count > 1 else { restrict([], "unlike"); break }
        let start = shown.map { within(s.bends[$0], box) }, usual = start[0].indices.map { q in start.map { $0[q] }.reduce(0, +) / Double(start.count) }
        let asked = shown.map { boxed(s.shots[$0].asked, box, nil) }
        let fit = try refined(asked, start.map { zip($0, usual).map(-) }, days)
        let together = Set(fit.links.flatMap { [$0, $1] })
        if together.count < shown.count { restrict(together, "unlike"); continue }
        (bends, alike) = (fit.bends, fit.alike)
        var at = box
        if job.box == nil {
            let again = trimmed(zip(asked, bends).map { ($0, grid($1)) }, [0, 0, 1])
            if again[2] < 1 {
                bends = bends.map { within($0, again) }
                at = [box[0] + again[0] * box[2], box[1] + again[1] * box[2], box[2] * again[2]]
            }
        }
        let side = 384, wells = Lattice(16, side), those = shown.map { s.shots[$0].asked }, how = bends, finalBox = at
        let lit = try several(shown.count, at: 6) { n -> [(stops: [Double], seen: Double)] in
            let p = try laid(boxed(those[n], finalBox, how[n]), side)
            guard vDSP.sum(p.shown) >= 0.955 * Float(side * side) else { return [] }
            return patchLight([p.r, p.g, p.b].map { $0.map { toLinear[Int($0 * 4096)] } }, p.shown, side, wells, 12)
        }
        let complete = Set(lit.indices.filter { !lit[$0].isEmpty })
        if complete.count < shown.count { restrict(complete, "part"); continue }
        stops = try evenly(lit, fit.links, wells, protectChanges: true)
        // A smooth solution exists even with no useful observations. Require the corrected light
        // to agree over a substantial, distributed part of the same pairs that proved the geometry.
        let B = basis(4, wells.x, wells.y), gains = stops.map { applied(B, $0, 3) }
        let good = lit.map { $0.map(usableLight) }
        let safe = stops.map { $0.allSatisfy { $0.isFinite && abs($0) <= 8 } }
        let pairs = fit.links.filter { i, j in
            guard safe[i], safe[j] else { return false }
            var count = 0, quadrants = Set<Int>()
            for k in wells.at.indices where good[i][k] && good[j][k] {
                let agrees = (0..<3).allSatisfy { c in
                    let a = lit[i][k].stops[c] + gains[i][k * 3 + c]
                    let b = lit[j][k].stops[c] + gains[j][k * 3 + c]
                    return abs(a - b) < 0.35
                }
                if agrees {
                    count += 1
                    quadrants.insert((wells.x[k] < 0.5 ? 0 : 1) + (wells.y[k] < 0.5 ? 0 : 2))
                }
            }
            return count >= wells.at.count / 4 && quadrants.count >= 3
        }
        let even = connected(days, pairs, Set(shown.indices.filter { s.shots[shown[$0]].held }))
        if even.count < shown.count { restrict(even, pairs.count == fit.links.count ? "unlike" : "dark"); continue }
        box = at
        break
    }
    func said(_ v: [Double], _ places: Double) -> [Double] { v.map { ($0 * places).rounded() / places } }
    func picture(_ n: Int) -> [String: Any] {
        let N = Study.nodes * Study.nodes, b = said(bends[n], 1e6), l = said(stops[n], 1e4)
        return ["at": s.shots[shown[n]].at, "alike": alike[n],
                "bend": ["n": Study.nodes, "x": (0..<N).map { b[$0 * 2] }, "y": (0..<N).map { b[$0 * 2 + 1] }] as [String: Any],
                "light": ["n": 4, "r": (0..<16).map { l[$0 * 3] }, "g": (0..<16).map { l[$0 * 3 + 1] }, "b": (0..<16).map { l[$0 * 3 + 2] }] as [String: Any]]
    }
    return ["box": box,
            "pictures": shown.indices.filter { preferred.contains(shown[$0]) }.map(picture),
            "alternates": shown.indices.filter { !preferred.contains(shown[$0]) }.map(picture),
            "left_out": left.sorted { $0.day < $1.day }.map { ["at": $0.at, "why": $0.why] as [String: Any] },
            "missed": s.missed]
}

// ---------------------------------------------------------------- the film

struct FilmJob: Decodable {
    struct One: Decodable {
        let of: Asked, date: String, day: String, at: Double   // `date` as 2026-05-03; `at`: its place on the time line, 0 to 1
        let change: Bool?
    }
    let pictures: [One], side: Int, to: String
    let rest: Double, fade: Double, last: Double, rate: Int                         // seconds each stands, fades, and the last one stands
    let note: String, skipped: [Double]
}

/// The pictures one after the other, each fading into the next, with the date and a line true to the calendar beneath:
/// H.264 in an MP4 file. Nothing is laid over the pictures.
func film(_ data: Data) throws -> [String: Any] {
    let job = try JSONDecoder().decode(FilmJob.self, from: data)
    let n = job.side & ~1, band = Int(Double(n) * 0.15) & ~1, W = n, H = n + band, count = job.pictures.count
    guard n >= 64, n <= 2160, count >= 2, job.rate >= 1, job.rate <= 60, job.rest >= 0, job.fade > 0, job.last >= 0, job.rest + job.fade + job.last < 60
    else { throw LapseError.arguments }
    let url = URL(fileURLWithPath: job.to), writer = try AVAssetWriter(outputURL: url, fileType: .mp4)
    writer.shouldOptimizeForNetworkUse = true
    // What the frames are written in. Called anything else, a player shows their middle tones lighter than they are.
    var tones = AVVideoTransferFunction_ITU_R_709_2
    if #available(macOS 15.0, *) { tones = AVVideoTransferFunction_IEC_sRGB }
    let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
        AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: W, AVVideoHeightKey: H,
        AVVideoColorPropertiesKey: [AVVideoColorPrimariesKey: AVVideoColorPrimaries_ITU_R_709_2, AVVideoTransferFunctionKey: tones,
                                    AVVideoYCbCrMatrixKey: AVVideoYCbCrMatrix_ITU_R_709_2],
        AVVideoCompressionPropertiesKey: [AVVideoAverageBitRateKey: W * H * 4, AVVideoMaxKeyFrameIntervalKey: job.rate * 2, AVVideoProfileLevelKey: AVVideoProfileLevelH264HighAutoLevel]])
    input.expectsMediaDataInRealTime = false
    let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
        kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA, kCVPixelBufferWidthKey as String: W, kCVPixelBufferHeightKey as String: H])
    guard writer.canAdd(input) else { throw LapseError.film }
    writer.add(input)
    guard writer.startWriting() else { throw writer.error ?? LapseError.film }
    writer.startSession(atSourceTime: .zero)
    var frame = 0
    func drawn(_ buffer: CVPixelBuffer, _ low: [UInt8], _ high: [UInt8], _ share: Double, _ paint: (CGContext) -> Void) throws {
        CVPixelBufferLockBaseAddress(buffer, [])
        defer { CVPixelBufferUnlockBaseAddress(buffer, []) }
        let row = CVPixelBufferGetBytesPerRow(buffer), base = CVPixelBufferGetBaseAddress(buffer)!.assumingMemoryBound(to: UInt8.self)
        guard let ctx = CGContext(data: base, width: W, height: H, bitsPerComponent: 8, bytesPerRow: row, space: screen, bitmapInfo: little) else { throw LapseError.film }
        paint(ctx)
        let part = Int32((share * 256).rounded())
        low.withUnsafeBufferPointer { a in
            high.withUnsafeBufferPointer { b in
                for y in 0..<n {
                    let to = base + y * row, from = y * n * 4
                    if part == 0 { memcpy(to, a.baseAddress! + from, n * 4); continue }
                    for x in 0..<(n * 4) { to[x] = UInt8(truncatingIfNeeded: (Int32(a[from + x]) * (256 - part) + Int32(b[from + x]) * part + 128) >> 8) }
                }
            }
        }
    }
    func append(_ low: [UInt8], _ high: [UInt8]?, _ share: Double, _ paint: (CGContext) -> Void) throws {
        try autoreleasepool {
            while !input.isReadyForMoreMediaData {
                guard writer.status == .writing else { throw writer.error ?? LapseError.film }
                usleep(2000)
            }
            var made: CVPixelBuffer?
            guard let pool = adaptor.pixelBufferPool, CVPixelBufferPoolCreatePixelBuffer(nil, pool, &made) == kCVReturnSuccess, let buffer = made else { throw LapseError.film }
            try drawn(buffer, low, high ?? low, share, paint)
            guard adaptor.append(buffer, withPresentationTime: CMTime(value: CMTimeValue(frame), timescale: CMTimeScale(job.rate))) else { throw writer.error ?? LapseError.film }
            frame += 1
        }
    }
    let words = Caption(width: W, height: band, job)
    var ahead = [Int: [UInt8]]()
    /// The next few pictures are drawn at once, and each is let go when it has been shown.
    func pixels(_ i: Int) throws -> [UInt8] {
        if let have = ahead[i] { return have }
        let some = Array(i..<min(count, i + 3)).filter { ahead[$0] == nil }, lock = NSLock()
        var trouble: Error?
        DispatchQueue.concurrentPerform(iterations: some.count) { k in
            do {
                let one = job.pictures[some[k]].of, made = try onScreen(image(evened(laid(one, n), one.light), 128), n)
                lock.lock(); ahead[some[k]] = made; lock.unlock()
            } catch { lock.lock(); trouble = error; lock.unlock() }
        }
        if let trouble { throw trouble }
        return ahead[i]!
    }
    do {
        func ease(_ t: Double) -> Double { t * t * (3 - 2 * t) }
        lazy var gray = [UInt8](repeating: 32, count: n * n * 4)
        let rate = Double(job.rate), fades = max(1, Int((job.fade * rate).rounded()))
        for i in 0..<count {
            let here = try pixels(i), final = i == count - 1
            for _ in 0..<max(1, Int(((final ? job.last : job.rest) * rate).rounded())) { try append(here, nil, 0) { words.draw($0, i, i, 0) } }
            if final { break }
            let next = try pixels(i + 1), change = job.pictures[i + 1].change == true
            for k in 1...fades {
                let t = Double(k) / Double(fades + 1), eased = ease(t)
                if change {
                    // Two different windows must never lie on each other. The calendar continues across both halves.
                    try append(t < 0.5 ? here : next, gray, ease(1 - abs(2 * t - 1))) { words.draw($0, i, i + 1, eased) }
                } else {
                    try append(here, next, eased) { words.draw($0, i, i + 1, eased) }
                }
            }
            ahead[i] = nil
        }
    } catch {
        writer.cancelWriting()
        throw error
    }
    input.markAsFinished()
    writer.endSession(atSourceTime: CMTime(value: CMTimeValue(frame), timescale: CMTimeScale(job.rate)))
    let done = DispatchSemaphore(value: 0)
    writer.finishWriting { done.signal() }
    done.wait()
    guard writer.status == .completed else { throw writer.error ?? LapseError.film }
    return ["seconds": Double(frame) / Double(job.rate), "width": W, "height": H, "frames": frame]
}

let screen = CGColorSpace(name: CGColorSpace.sRGB)!, little = CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue

/// A picture's pixels as a screen of ordinary colors shows them: blue, green, red, and an unused byte.
func onScreen(_ picture: CGImage, _ n: Int) throws -> [UInt8] {
    var bytes = [UInt8](repeating: 0, count: n * n * 4)
    let drawn = bytes.withUnsafeMutableBytes { raw -> Bool in
        guard let ctx = CGContext(data: raw.baseAddress, width: n, height: n, bitsPerComponent: 8, bytesPerRow: n * 4, space: screen, bitmapInfo: little) else { return false }
        ctx.draw(picture, in: CGRect(x: 0, y: 0, width: n, height: n))
        return true
    }
    guard drawn else { throw LapseError.encoding }
    return bytes
}

/// The strip under the pictures: the date and the day, and a line true to the calendar with a mark for each picture.
struct Caption {
    let width: CGFloat, height: CGFloat, job: FilmJob, dates: [String], ends: [String]

    init(width: Int, height: Int, _ job: FilmJob) {
        (self.width, self.height, self.job) = (CGFloat(width), CGFloat(height), job)
        dates = job.pictures.map { Caption.said($0.date, "dMMMMyyyy") }
        ends = [job.pictures.first, job.pictures.last].map { Caption.said($0?.date ?? "", "dMMMyyyy") }
    }

    /// A day as this Mac writes one.
    static func said(_ day: String, _ parts: String) -> String {
        let read = DateFormatter(), say = DateFormatter()
        (read.locale, read.dateFormat, read.timeZone) = (Locale(identifier: "en_US_POSIX"), "yyyy-MM-dd", TimeZone(identifier: "UTC"))
        say.timeZone = read.timeZone
        say.setLocalizedDateFormatFromTemplate(parts)
        return read.date(from: day).map(say.string) ?? day
    }

    func line(_ text: String, _ size: CGFloat, _ weight: CGFloat, _ tone: CGFloat) -> (CTLine, CGFloat) {
        let plain = CTFontCreateUIFontForLanguage(weight > 0 ? .emphasizedSystem : .system, size, nil) ?? CTFontCreateWithName("Helvetica" as CFString, size, nil)
        let color = CGColor(srgbRed: tone, green: tone, blue: tone, alpha: 1)
        let made = CTLineCreateWithAttributedString(NSAttributedString(string: text, attributes: [
            NSAttributedString.Key(kCTFontAttributeName as String): plain, NSAttributedString.Key(kCTForegroundColorAttributeName as String): color]))
        return (made, CGFloat(CTLineGetTypographicBounds(made, nil, nil, nil)))
    }

    /// The strip while picture `i` turns into picture `j`, `share` of the way there. The date changes halfway.
    func draw(_ ctx: CGContext, _ i: Int, _ j: Int, _ share: Double) {
        ctx.setFillColor(CGColor(srgbRed: 0.067, green: 0.067, blue: 0.063, alpha: 1))
        ctx.fill(CGRect(x: 0, y: 0, width: width, height: height))
        let edge = height * 0.22, now = share < 0.5 ? i : j
        func put(_ text: String, _ size: CGFloat, _ weight: CGFloat, _ tone: CGFloat, _ y: CGFloat, _ from: CGFloat) {  // `from`: 0 left, 0.5 middle, 1 right
            let (made, wide) = line(text, size, weight, tone)
            ctx.textPosition = CGPoint(x: edge + (width - 2 * edge - wide) * from, y: y)
            CTLineDraw(made, ctx)
        }
        put(dates[now], height * 0.25, 1, 0.96, height * 0.64, 0)
        put(job.pictures[now].day, height * 0.19, 0, 0.72, height * 0.64, 1)
        let small = height * 0.125, low = height * 0.13
        put(ends[0], small, 0, 0.62, low, 0)
        put(job.note, small, 0, 0.62, low, 0.5)
        put(ends[1], small, 0, 0.62, low, 1)
        let y = height * 0.43, across = width - 2 * edge, dot = height * 0.035
        func x(_ at: Double) -> CGFloat { edge + CGFloat(min(max(at, 0), 1)) * across }
        ctx.setFillColor(CGColor(srgbRed: 0.42, green: 0.42, blue: 0.41, alpha: 1))
        ctx.fill(CGRect(x: edge, y: y - 1, width: across, height: 2))
        for at in job.skipped { ctx.fill(CGRect(x: x(at) - 1, y: y - dot, width: 2, height: 2 * dot)) }
        for (k, picture) in job.pictures.enumerated() {
            let tone: CGFloat = k <= now ? 0.9 : 0.55
            ctx.setFillColor(CGColor(srgbRed: tone, green: tone, blue: tone, alpha: 1))
            ctx.fillEllipse(in: CGRect(x: x(picture.at) - dot, y: y - dot, width: 2 * dot, height: 2 * dot))
        }
        let here = x(job.pictures[i].at + (job.pictures[j].at - job.pictures[i].at) * share), big = height * 0.075
        ctx.setFillColor(CGColor(srgbRed: 1, green: 1, blue: 1, alpha: 1))
        ctx.fillEllipse(in: CGRect(x: here - big, y: y - big, width: 2 * big, height: 2 * big))
    }
}


// ----------------------------------------------------------------

func result(_ args: [String]) throws -> [String: Any] {
    guard args.count == 3 else { throw LapseError.arguments }
    let job = try Data(contentsOf: URL(fileURLWithPath: args[2]))
    switch args[1] {
    case "study": return try study(job)
    case "draw": return try draw(job)
    case "film": return try film(job)
    default: throw LapseError.arguments
    }
}

let output: [String: Any]
do {
    output = try result(CommandLine.arguments)
} catch {
    output = ["error": (error as? LapseError)?.rawValue ?? error.localizedDescription]
}
FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject: output))

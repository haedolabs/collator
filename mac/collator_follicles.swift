import CoreGraphics
import Foundation
import ImageIO

private struct Photo {
    let width, height, w, h: Int
    let originX, originY, rasterW, rasterH: Int
    let gray: [UInt8]

    var pitchX: Double { Double(width) / Double(rasterW) }
    var pitchY: Double { Double(height) / Double(rasterH) }
    var pitch: Double { max(pitchX, pitchY) }

    init?(_ url: URL, maxSide: Int) {
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              let info = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
              let rawW = info[kCGImagePropertyPixelWidth] as? Int,
              let rawH = info[kCGImagePropertyPixelHeight] as? Int, min(rawW, rawH) > 0 else { return nil }
        let rotated = (5...8).contains(info[kCGImagePropertyOrientation] as? Int ?? 1)
        (width, height) = rotated ? (rawH, rawW) : (rawW, rawH)
        let options: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true,
                                        kCGImageSourceCreateThumbnailWithTransform: true,
                                        kCGImageSourceThumbnailMaxPixelSize: min(maxSide, max(rawW, rawH))]
        guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary),
              CGImageSourceGetStatusAtIndex(source, 0) == .statusComplete else { return nil }
        w = image.width
        h = image.height
        (originX, originY, rasterW, rasterH) = (0, 0, w, h)
        guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w,
                                  space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue),
              let ptr = ctx.data else { return nil }
        let bounds = CGRect(x: 0, y: 0, width: w, height: h)
        ctx.setFillColor(gray: 1, alpha: 1)
        ctx.fill(bounds)
        ctx.draw(image, in: bounds)
        gray = Array(UnsafeBufferPointer(start: ptr.assumingMemoryBound(to: UInt8.self), count: w * h))
    }

    init(tileOf image: Photo, x: Range<Int>, y: Range<Int>) {
        (width, height, rasterW, rasterH) = (image.width, image.height, image.w, image.h)
        (w, h, originX, originY) = (x.count, y.count, x.lowerBound, y.lowerBound)
        var pixels: [UInt8] = []
        pixels.reserveCapacity(w * h)
        for row in y {
            let i = row * image.w + originX
            pixels.append(contentsOf: image.gray[i..<(i + w)])
        }
        gray = pixels
    }

    func position(_ x: Double, _ y: Double) -> CGPoint {
        CGPoint(x: (Double(originX) + x + 0.5) * pitchX - 0.5,
                y: (Double(originY) + y + 0.5) * pitchY - 0.5)
    }

    func contrastMask() -> [Int8] {
        var mask = [Int8](repeating: 0, count: w * h)
        guard min(w, h) > 4 else { return mask }
        var ring = [UInt8](repeating: 0, count: 8)
        for y in 1..<(h - 1) {
            for x in 1..<(w - 1) {
                let left = max(0, x - 10), right = min(w - 1, x + 10)
                let top = max(0, y - 10) * w, bottom = min(h - 1, y + 10) * w
                ring[0] = gray[top + left]
                ring[1] = gray[top + right]
                ring[2] = gray[bottom + left]
                ring[3] = gray[bottom + right]
                ring[4] = gray[y * w + max(0, x - 14)]
                ring[5] = gray[y * w + min(w - 1, x + 14)]
                ring[6] = gray[max(0, y - 14) * w + x]
                ring[7] = gray[min(h - 1, y + 14) * w + x]
                ring.sort()
                let background = (Int(ring[3]) + Int(ring[4])) / 2
                let i = y * w + x, delta = Int(gray[i]) - background
                if abs(delta) >= 12 { mask[i] = delta < 0 ? -1 : 1 }
            }
        }
        return mask
    }
}

// Using both polarities keeps a light shaft across a dark base from splitting it in two.
private func thickness(_ mask: [Int8], _ w: Int) -> [Int] {
    var d = mask.map { $0 != 0 ? 60 : 0 }
    guard d.count > 2 * w else { return d }
    for i in w..<(d.count - w) where d[i] > 0 {
        d[i] = min(d[i], 3 + min(d[i-1], d[i-w]), 4 + min(d[i-w-1], d[i-w+1]))
    }
    for i in (w..<(d.count - w)).reversed() where d[i] > 0 {
        d[i] = min(d[i], 3 + min(d[i+1], d[i+w]), 4 + min(d[i+w-1], d[i+w+1]))
    }
    return d
}

private struct Anchor {
    let x, y: Double
    let descriptor: [Double]
    let strength: Double
}

private func anchor(_ pixels: [Int], _ photo: Photo, _ mask: [Int8]) -> Anchor? {
    guard (9...700).contains(pixels.count) else { return nil }
    let n = Double(pixels.count), r = sqrt(n / .pi)
    var x = 0.0, y = 0.0
    for i in pixels {
        guard mask[i] == mask[pixels[0]] else { return nil }
        x += Double(i % photo.w)
        y += Double(i / photo.w)
    }
    x /= n
    y /= n
    guard min(x, y, Double(photo.w - 1) - x, Double(photo.h - 1) - y) >= 2.5 * r else { return nil }
    var extent = 0.0
    for i in pixels {
        extent = max(extent, hypot(Double(i % photo.w) - x, Double(i / photo.w) - y))
    }
    guard extent < 1.35 * r else { return nil }
    // Sampling the rasterized rim can switch from the mark to its background after zoom.
    // Describe the interior and surround, clear of the rim.
    var tones: [Double] = []
    for scale in [0.25, 0.65, 1.6, 1.9, 2.3] {
        let samples = (0..<24).map { k -> Int in
            let angle = Double(k) * .pi / 12
            let px = Int((x + scale * r * cos(angle)).rounded())
            let py = Int((y + scale * r * sin(angle)).rounded())
            return Int(photo.gray[py * photo.w + px])
        }.sorted()
        tones += [Double(samples[5]), Double(samples[17])]
    }
    let bg = (tones[8] + tones[9]) / 2
    let strength = abs(tones[0] - bg)
    guard strength >= 12 else { return nil }
    let descriptor = tones.prefix(8).map { ($0 - bg) / 255 } + [bg / 255, extent / r]
    return Anchor(x: x, y: y, descriptor: descriptor, strength: strength)
}

private struct Arm {
    let angle: Double
    let polarity: String
    let full: Bool
    let reverseVisible: Bool
}

private func branches(_ root: Int, _ radius: Double, _ mask: [Int8], _ labels: [Int], _ photo: Photo) -> [Arm] {
    let x = root % photo.w, y = root / photo.w
    let inner = radius * 1.35, outer = inner + max(7, 2 * radius)
    let reach = Int(ceil(outer)), side = reach * 2 + 1
    var patch = [Int8](repeating: 0, count: side * side)
    for dy in -reach...reach {
        for dx in -reach...reach {
            let length = hypot(Double(dx), Double(dy))
            guard length > inner, length <= outer,
                  (0..<photo.w).contains(x + dx), (0..<photo.h).contains(y + dy) else { continue }
            let i = (y + dy) * photo.w + x + dx
            if labels[i] == labels[root] { patch[(dy + reach) * side + dx + reach] = mask[i] }
        }
    }
    var arms: [Arm] = []
    for start in patch.indices where patch[start] != 0 {
        let sign = patch[start]
        var queue = [start], head = 0, near = outer, far = 0.0, sumX = 0.0, sumY = 0.0
        patch[start] = 0
        while head < queue.count {
            let k = queue[head], px = k % side, py = k / side
            head += 1
            let dx = Double(px - reach), dy = Double(py - reach), length = hypot(dx, dy)
            near = min(near, length)
            far = max(far, length)
            sumX += dx
            sumY += dy
            for ny in max(0, py-1)...min(side-1, py+1) {
                for nx in max(0, px-1)...min(side-1, px+1) {
                    let j = ny * side + nx
                    if patch[j] == sign { patch[j] = 0; queue.append(j) }
                }
            }
        }
        guard near <= inner + 1.5, far >= inner + max(3, radius * 0.9) else { continue }
        let length = hypot(sumX, sumY)
        guard length > 0 else { continue }
        let ux = sumX / length, uy = sumY / length
        var low = Double.infinity, high = -Double.infinity
        for k in queue {
            let across = Double(k / side - reach) * ux - Double(k % side - reach) * uy
            low = min(low, across)
            high = max(high, across)
        }
        guard high - low + 1 <= 1.45 * radius else { continue }
        let degrees = atan2(uy * photo.pitchY, ux * photo.pitchX) * 180 / .pi
        let reverseX = Double(x) - ux * outer, reverseY = Double(y) - uy * outer
        let reverseVisible = reverseX >= 1 && reverseX < Double(photo.w - 1)
                          && reverseY >= 1 && reverseY < Double(photo.h - 1)
        arms.append(Arm(angle: (degrees + 360).truncatingRemainder(dividingBy: 360),
                        polarity: sign < 0 ? "dark" : "light", full: far >= outer - 1.5,
                        reverseVisible: reverseVisible))
    }
    return arms
}

private struct Shaft {
    let axis: Double
    var direction: Double?
    let polarity: String

    var json: [String: Any] {
        ["axis_deg": axis, "direction_deg": direction as Any, "polarity": polarity]
    }
}

private func shafts(_ arms: [Arm], shared: Bool) -> [Shaft] {
    var used = Set<Int>(), result: [Shaft] = []
    for (i, arm) in arms.enumerated() where arm.full && !used.contains(i) {
        var axis = arm.angle
        let opposite = arms.indices.first { j in
            j != i && !used.contains(j) && abs(abs(arm.angle - arms[j].angle) - 180) <= 25
        }
        used.insert(i)
        if let j = opposite {
            used.insert(j)
            let delta = arms[j].angle - axis
            axis += (delta > 0 ? delta - 180 : delta + 180) / 2
        }
        let ambiguous = shared || opposite != nil || !arm.reverseVisible
        result.append(Shaft(axis: (axis + 360).truncatingRemainder(dividingBy: 180),
                            direction: ambiguous ? nil : arm.angle, polarity: arm.polarity))
    }
    return result
}

private struct Opening {
    let center: CGPoint
    let radius, pitch: Double
    let pass: String
    var shafts: [Shaft]

    var json: [String: Any] {
        ["x": center.x, "y": center.y, "shafts": shafts.map { $0.json }, "pass": pass, "pixel_pitch": pitch]
    }
}

private struct Measurements {
    var openings: [Opening] = []
    var anchors: [Anchor] = []
    var limited = false
    var contrast = false
}

private let cellCap = 32
private let detailTileCap = 512

private func measure(_ photo: Photo, core: CGRect? = nil) -> Measurements {
    let detail = core != nil
    var result = Measurements()
    guard let low = photo.gray.min(), let high = photo.gray.max(), Int(high) - Int(low) >= 12 else { return result }
    let w = photo.w, h = photo.h, mask = photo.contrastMask(), d = thickness(mask, w)
    let neighbors = [-w-1, -w, -w+1, -1, 1, w-1, w, w+1]
    var labels = [Int](repeating: 0, count: mask.count)
    var anchors: [Int: Anchor] = [:], peaks: [Int] = [], clipped = Set<Int>()
    for start in mask.indices where mask[start] != 0 && labels[start] == 0 {
        result.contrast = true
        // The mask has a zero border; every stored pixel has eight addressable neighbors.
        var pixels = [start], head = 0
        labels[start] = start + 1
        while head < pixels.count {
            let i = pixels[head]
            head += 1
            if detail {
                let x = i % w, y = i / w
                if (x == 1 && photo.originX > 0) || (y == 1 && photo.originY > 0)
                    || (x == w-2 && photo.originX + w < photo.rasterW)
                    || (y == h-2 && photo.originY + h < photo.rasterH) { clipped.insert(start + 1) }
            }
            for offset in neighbors {
                let j = i + offset
                if mask[j] != 0 && labels[j] == 0 {
                    labels[j] = start + 1
                    pixels.append(j)
                }
            }
        }
        if let a = anchor(pixels, photo, mask) {
            guard !detail else { continue }
            let cell = min(7, Int(8 * a.y) / h) * 8 + min(7, Int(8 * a.x) / w)
            if a.strength > (anchors[cell]?.strength ?? 0) { anchors[cell] = a }
        } else {
            for i in pixels where (6...39).contains(d[i]) {
                if !neighbors.contains(where: { d[i + $0] > d[i] }) { peaks.append(i) }
            }
        }
    }
    peaks.sort { d[$0] == d[$1] ? $0 < $1 : d[$0] > d[$1] }
    var occupied = [Bool](repeating: false, count: mask.count)
    var tested = [Int](repeating: 0, count: 64), testedTotal = 0
    var found: [(Int, [Arm])] = [], perComponent: [Int: Int] = [:]
    for i in peaks where !occupied[i] {
        let x = i % w, y = i / w, r = Double(d[i]) / 3 - 0.35
        let reach = Int(ceil(1.5 * r))
        guard min(x, y, w-1-x, h-1-y) > reach + 2 else { continue }
        let cell = (8 * y / h) * 8 + 8 * x / w
        let half = max(1, Int((r * 0.45).rounded()))
        var dark = 0
        for dx in [-half, 0, half] {
            for dy in [-half, 0, half] where mask[i + dy * w + dx] < 0 { dark += 1 }
        }
        guard dark >= 5 else { continue }
        // Most of the ring just beyond a compact base must be clear.
        let occupiedRing = (0..<16).filter { k in
            let a = Double(k) * .pi / 8
            let dx = Int((1.55 * r * cos(a)).rounded()), dy = Int((1.55 * r * sin(a)).rounded())
            return mask[i + dy * w + dx] != 0
        }.count
        guard occupiedRing <= 6 else { continue }
        guard tested[cell] < cellCap, !detail || testedTotal < detailTileCap else {
            result.limited = true
            continue
        }
        for py in (y-reach)...(y+reach) {
            for px in (x-reach)...(x+reach) { occupied[py * w + px] = true }
        }
        tested[cell] += 1
        testedTotal += 1
        let arms = branches(i, r, mask, labels, photo)
        if arms.contains(where: { $0.full }) {
            found.append((i, arms))
            perComponent[labels[i], default: 0] += 1
        }
    }
    for (i, arms) in found {
        let x = i % w, y = i / w
        if let core = core, !core.contains(CGPoint(x: photo.originX + x, y: photo.originY + y)) { continue }
        let center = photo.position(Double(x), Double(y))
        let shared = perComponent[labels[i], default: 0] > 1 || clipped.contains(labels[i])
        result.openings.append(Opening(center: center, radius: Double(d[i]) / 3 * photo.pitch,
                                       pitch: photo.pitch, pass: detail ? "detail" : "overview",
                                       shafts: shafts(arms, shared: shared)))
    }
    result.anchors = anchors.keys.sorted().compactMap { anchors[$0] }
    return result
}

private let coreSide = 640
// The largest branch window extends 43 pixels and its contrast samples reach another 14.
private let halo = 64

private func scanDetail(_ image: Photo) -> (Measurements, Int, Int) {
    var total = Measurements(), tiles = 0, limited = 0
    for y in stride(from: 0, to: image.h, by: coreSide) {
        for x in stride(from: 0, to: image.w, by: coreSide) {
            let right = min(image.w, x + coreSide), bottom = min(image.h, y + coreSide)
            let tile = Photo(tileOf: image, x: max(0, x - halo)..<min(image.w, right + halo),
                             y: max(0, y - halo)..<min(image.h, bottom + halo))
            let part = measure(tile, core: CGRect(x: x, y: y, width: right - x, height: bottom - y))
            total.openings += part.openings
            total.contrast = total.contrast || part.contrast
            tiles += 1
            if part.limited { limited += 1 }
        }
    }
    return (total, tiles, limited)
}

// Keep each overview base at its measured scale; attach only detail bases outside those footprints.
private func merge(_ overview: [Opening], _ detail: [Opening]) -> [Opening] {
    var result = overview
    let side = max(1, overview.map { $0.radius + $0.pitch }.max() ?? 1)
    struct Cell: Hashable { let x, y: Int }
    var cells: [Cell: [Int]] = [:]
    for (i, base) in overview.enumerated() {
        let cell = Cell(x: Int(base.center.x / side), y: Int(base.center.y / side))
        cells[cell, default: []].append(i)
    }
    for base in detail {
        let x = Int(base.center.x / side), y = Int(base.center.y / side)
        var match: Int?, nearest = Double.infinity
        for dy in -1...1 {
            for dx in -1...1 {
                for i in cells[Cell(x: x + dx, y: y + dy)] ?? [] {
                    let other = overview[i]
                    let distance = hypot(base.center.x - other.center.x, base.center.y - other.center.y)
                    if distance <= other.radius + other.pitch / 2 && distance < nearest {
                        match = i
                        nearest = distance
                    }
                }
            }
        }
        guard let i = match else { result.append(base); continue }
        for j in result[i].shafts.indices {
            guard let angle = result[i].shafts[j].direction else { continue }
            for shaft in base.shafts {
                let separation = abs(shaft.axis - angle.truncatingRemainder(dividingBy: 180))
                guard min(separation, 180 - separation) <= 25 else { continue }
                if let direction = shaft.direction, cos((angle - direction) * .pi / 180) > 0 { continue }
                result[i].shafts[j].direction = nil
            }
        }
    }
    return result
}

private func passInfo(_ name: String, _ image: Photo, count: Int, tiles: Int, limited: Int) -> [String: Any] {
    ["name": name, "width": image.w, "height": image.h, "pitch_x": image.pitchX, "pitch_y": image.pitchY,
     "native": image.width == image.w && image.height == image.h, "tiles_scanned": tiles,
     "tiles_at_candidate_limit": limited, "opening_count_before_merge": count, "frame_coverage": 1.0,
     "cells_per_tile": 64, "candidate_cap_per_cell": cellCap,
     "candidate_cap_per_tile": name == "detail" ? detailTileCap : 64 * cellCap]
}

private struct TexturePoint {
    let x, y, band: Int
    let strength: Float
}

private let textureRadii = [1, 2, 3, 5, 8, 12]

private struct TextureLevel {
    let w, h: Int
    let samples: [Float]

    func reduced() -> TextureLevel {
        let width = w / 2, height = h / 2
        var next = [Float](repeating: 0, count: width * height)
        for y in 0..<height {
            for x in 0..<width {
                let i = 2 * (y * w + x)
                next[y * width + x] = (samples[i] + samples[i + 1] + samples[i + w] + samples[i + w + 1]) * 0.25
            }
        }
        return TextureLevel(w: width, h: height, samples: next)
    }

    func blur(_ radius: Int) -> [Float] {
        var across = samples, output = samples
        let side = Float(2 * radius + 1)
        for y in 0..<h {
            let base = y * w
            var total = Float(radius) * samples[base]
            for x in 0...radius { total += samples[base + x] }
            for x in 0..<w {
                across[base + x] = total / side
                total += samples[base + min(w - 1, x + radius + 1)] - samples[base + max(0, x - radius)]
            }
        }
        var totals = [Float](repeating: 0, count: w)
        for x in 0..<w {
            totals[x] = Float(radius) * across[x]
            for y in 0...radius { totals[x] += across[y * w + x] }
        }
        for y in 0..<h {
            let high = min(h - 1, y + radius + 1) * w, low = max(0, y - radius) * w
            for x in 0..<w {
                output[y * w + x] = totals[x] / side
                totals[x] += across[high + x] - across[low + x]
            }
        }
        return output
    }

    func texture() -> ([TexturePoint], [[Float]]) {
        guard min(w, h) >= 75 else { return ([], []) }
        let smooth = textureRadii.map(blur)
        let bands = zip(smooth, smooth.dropFirst()).map { small, large in zip(small, large).map(-) }
        var candidates: [TexturePoint] = []
        for band in 1..<(bands.count - 1) {
            let scale = Double(textureRadii[band])
            let edge = max(Int(ceil(9 * scale)) + 2, min(w, h) / 22)
            guard 2 * edge < min(w, h) else { continue }
            let response = bands[band]
            for y in edge..<(h - edge) {
                for x in edge..<(w - edge) {
                    let i = y * w + x, value = response[i]
                    let magnitude = abs(value)
                    guard magnitude >= 1.8,
                          magnitude >= abs(bands[band - 1][i]), magnitude > abs(bands[band + 1][i])
                    else { continue }
                    let sign: Float = value < 0 ? -1 : 1
                    guard [-w-1, -w, -w+1, -1, 1, w-1, w, w+1].allSatisfy({
                        response[i + $0] * sign < magnitude
                    }) else { continue }
                    let dxx = response[i - 1] + response[i + 1] - 2 * value
                    let dyy = response[i - w] + response[i + w] - 2 * value
                    let dxy = (response[i+w+1] + response[i-w-1] - response[i+w-1] - response[i-w+1]) * 0.25
                    let trace = dxx + dyy
                    guard dxx * dyy - dxy * dxy > 0.075 * trace * trace else { continue }
                    candidates.append(TexturePoint(x: x, y: y, band: band, strength: magnitude))
                }
            }
        }
        candidates.sort {
            $0.strength == $1.strength ? ($0.y, $0.x, $0.band) < ($1.y, $1.x, $1.band) : $0.strength > $1.strength
        }
        var used = [Int](repeating: 0, count: 64), result: [TexturePoint] = []
        for candidate in candidates {
            let cell = (8 * candidate.y / h) * 8 + 8 * candidate.x / w
            guard used[cell] < 8 else { continue }
            let scale = textureRadii[candidate.band]
            if result.contains(where: { abs($0.x - candidate.x) < scale && abs($0.y - candidate.y) < scale }) { continue }
            result.append(candidate)
            used[cell] += 1
        }
        return (result, smooth)
    }

    func gradientPatch(_ gray: [Float], x: Int, y: Int, scale: Double) -> [Double]? {
        let half = Int(ceil(8 * scale))
        let step = max(1, Int(scale / 2))
        let tau = 2 * Double.pi, bin = tau / 8
        var gradients: [(x: Double, y: Double, phase: Double, weight: Double)] = []
        var directions = [Double](repeating: 0, count: 36)
        for dy in stride(from: -half, through: half, by: step) {
            for dx in stride(from: -half, through: half, by: step) {
                let xx = Double(dx) / scale, yy = Double(dy) / scale
                let squared = xx * xx + yy * yy
                guard squared <= 64 else { continue }
                let i = (y + dy) * w + x + dx
                let gx = Double(gray[i + 1] - gray[i - 1]), gy = Double(gray[i + w] - gray[i - w])
                let magnitude = hypot(gx, gy)
                guard magnitude > 0.3 else { continue }
                let angle = atan2(gy, gx)
                let direction = (angle + tau) * 36 / tau
                let base = Int(direction), remainder = direction - Double(base)
                let orientWeight = magnitude * exp(-squared / 12)
                directions[base % 36] += orientWeight * (1 - remainder)
                directions[(base + 1) % 36] += orientWeight * remainder
                gradients.append((xx, yy, angle, magnitude * exp(-squared / 36)))
            }
        }
        let smooth = directions.indices.map { i in directions[(i + 35) % 36] + 2 * directions[i] + directions[(i + 1) % 36] }
        guard let peak = smooth.indices.max(by: { smooth[$0] < smooth[$1] }), smooth[peak] > 0 else { return nil }
        let left = smooth[(peak + 35) % 36], middle = smooth[peak], right = smooth[(peak + 1) % 36]
        let bend = left + right - 2 * middle
        let shift = bend < -1e-9 ? 0.5 * (left - right) / bend : 0
        let angle = (Double(peak) + shift) * tau / 36
        let c = cos(angle), s = sin(angle)
        var descriptor = [Double](repeating: 0, count: 128)
        for p in gradients {
            let u = (c * p.x + s * p.y) / 3 + 1.5, v = (-s * p.x + c * p.y) / 3 + 1.5
            let xi = Int(floor(u)), yi = Int(floor(v))
            let phase = (p.phase - angle + 2 * tau) / bin
            let pi = Int(floor(phase)), fraction = phase - Double(pi)
            for gridY in yi...(yi + 1) where (0..<4).contains(gridY) {
                for gridX in xi...(xi + 1) where (0..<4).contains(gridX) {
                    let index = (4 * gridY + gridX) * 8
                    let weight = p.weight * (1 - abs(u - Double(gridX))) * (1 - abs(v - Double(gridY)))
                    descriptor[index + pi % 8] += weight * (1 - fraction)
                    descriptor[index + (pi + 1) % 8] += weight * fraction
                }
            }
        }
        let mass = descriptor.reduce(0, +)
        guard mass > 1 else { return nil }
        return descriptor.map { sqrt($0 / mass) }
    }
}

private func textureLandmarks(_ image: Photo, excluding openings: [Opening]) -> [[String: Any]] {
    var level = TextureLevel(w: image.w, h: image.h, samples: image.gray.map(Float.init))
    var levels: [(TextureLevel, [[Float]])] = []
    var marks: [(x: Double, y: Double, scale: Double, octave: Int, point: TexturePoint)] = []
    for octave in 0..<3 {
        let stride = Double(1 << octave)
        let (points, smooth) = level.texture()
        levels.append((level, smooth))
        marks += points.map {
            ((Double($0.x) + 0.5) * stride - 0.5, (Double($0.y) + 0.5) * stride - 0.5,
             Double(textureRadii[$0.band]) * stride, octave, $0)
        }
        if octave < 2 { level = level.reduced() }
    }
    marks.sort {
        $0.point.strength == $1.point.strength ? ($0.y, $0.x, $0.scale) < ($1.y, $1.x, $1.scale)
            : $0.point.strength > $1.point.strength
    }
    var selected: [(x: Double, y: Double, scale: Double)] = []
    var cells = [Int](repeating: 0, count: 64)
    var output: [[String: Any]] = []
    for mark in marks {
        let cell = (Int(8 * mark.y) / image.h) * 8 + Int(8 * mark.x) / image.w
        guard cells[cell] < 5,
              !selected.contains(where: { hypot(mark.x - $0.x, mark.y - $0.y) < max(5, min(mark.scale, $0.scale) * 2) })
        else { continue }
        let p = image.position(mark.x, mark.y)
        guard !openings.contains(where: { hypot($0.center.x - p.x, $0.center.y - p.y) <= $0.radius + image.pitch })
        else { continue }
        let point = mark.point
        let (level, smooth) = levels[mark.octave]
        guard let descriptor = level.gradientPatch(smooth[point.band - 1], x: point.x, y: point.y,
                                                   scale: Double(textureRadii[point.band])) else { continue }
        selected.append((mark.x, mark.y, mark.scale))
        cells[cell] += 1
        output.append(["x": p.x, "y": p.y, "descriptor": descriptor, "family": "root-gradient/1"])
    }
    return output
}

private func detect(_ overview: Photo, url: URL) -> [String: Any] {
    let coarse = measure(overview)
    var openings = coarse.openings, contrast = coarse.contrast
    var passes = [passInfo("overview", overview, count: openings.count, tiles: 1, limited: coarse.limited ? 1 : 0)]
    var reasons = coarse.limited ? ["candidate_limit"] : []
    if max(overview.width, overview.height) > 1280 {
        let area = Double(overview.width) * Double(overview.height)
        let scale = min(1, sqrt(16_000_000 / area))
        let side = Int(min(6000, floor(Double(max(overview.width, overview.height)) * scale)))
        if let image = Photo(url, maxSide: side) {
            let (detail, tiles, limited) = scanDetail(image)
            contrast = contrast || detail.contrast
            openings = merge(coarse.openings, detail.openings)
            var pass = passInfo("detail", image, count: detail.openings.count, tiles: tiles, limited: limited)
            pass["tile_core_side"] = coreSide
            pass["tile_overlap_each_side"] = halo
            passes.append(pass)
            if limited > 0 && !coarse.limited { reasons.append("candidate_limit") }
            if image.w != image.width || image.h != image.height { reasons.append("detail_resolution_capped") }
        } else {
            reasons.append("detail_decode_unavailable")
        }
    }
    if openings.isEmpty { reasons.append(contrast ? "no_connected_base_and_shaft" : "insufficient_local_contrast") }
    let landmarks = coarse.anchors.compactMap { a -> [String: Any]? in
        let p = overview.position(a.x, a.y)
        if openings.contains(where: { hypot($0.center.x - p.x, $0.center.y - p.y) <= $0.radius + overview.pitch }) {
            return nil
        }
        return ["x": p.x, "y": p.y, "descriptor": a.descriptor]
    }
    return ["width": overview.width, "height": overview.height, "analysis_width": overview.w,
            "analysis_height": overview.h, "analysis_passes": passes,
            "openings": openings.map { $0.json }, "landmarks": landmarks + textureLandmarks(overview, excluding: openings),
            "quality": ["reasons": reasons]]
}

private let args = CommandLine.arguments
private let output: [String: Any]
if args.count != 3 || !["follicles", "landmarks"].contains(args[1]) {
    output = ["error": "Expected follicles and an image path."]
} else if let photo = Photo(URL(fileURLWithPath: args[2]), maxSide: 1280) {
    if args[1] == "landmarks" {
        output = ["width": photo.width, "height": photo.height, "analysis_width": photo.w,
                  "analysis_height": photo.h, "openings": [], "landmarks": textureLandmarks(photo, excluding: [])]
    } else {
        output = detect(photo, url: URL(fileURLWithPath: args[2]))
    }
} else {
    output = ["error": "ImageIO could not decode this image."]
}
FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject: output, options: [.sortedKeys]))

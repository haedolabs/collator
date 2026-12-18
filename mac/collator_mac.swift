// Reads PDF text and runs OCR on this Mac, with Apple's PDFKit and Vision. Nothing leaves the computer.
//
//   ee-mac pdf <file> [--ocr pictures|every-page|native-only]
//                         every page: its text layer, or OCR when the layer is missing or short. A page
//                         with a text layer is also read by OCR, given apart: when it shows a picture
//                         (the default), or always (every-page)
//   ee-mac image <file>   OCR of a photo or scan, upright by its EXIF orientation
//   ee-mac pages <file>   the number of pages in a PDF's page tree, wherever the file keeps it
//   ee-mac warm           one unhurried use of the accurate recognizer, so it is loaded for the pages that follow
//
// Prints one JSON object on standard output. Progress on long files goes to standard error.
// Collator builds this file with swiftc on first use and keeps the program in its cache folder.

import CoreGraphics
import CoreText
import Darwin
import Foundation
import ImageIO
import PDFKit
import Vision

struct PageOut: Codable {
    let n: Int
    let method: String  // "text-layer", "ocr", or "none"
    let text: String
    let confidence: Double?
    let note: String?
    var also_ocr: String? = nil  // the page read by OCR as well, when it has a text layer
    var also_ocr_confidence: Double? = nil
    var fast_ocr: String? = nil  // a page read by OCR alone, read by the fast pass as well: the bridge keeps it when longer
    var fast_ocr_confidence: Double? = nil
}

struct DocOut: Codable {
    let pages: [PageOut]
    let page_count: Int
    let error: String?
}

func emit(_ doc: DocOut) {
    if let data = try? JSONEncoder().encode(doc) {
        FileHandle.standardOutput.write(data)
        FileHandle.standardOutput.write(Data("\n".utf8))
    }
}

func say(_ s: String) {
    FileHandle.standardError.write(Data((s + "\n").utf8))
}

func visibleCount(_ s: String) -> Int {
    return s.unicodeScalars.filter { !CharacterSet.whitespacesAndNewlines.contains($0) }.count
}

struct Piece {
    let box: CGRect
    let text: String
    let confidence: Float
}

// `alongside`: a second reading of a page already read, which never ends the page when it finds nothing.
func recognize(_ image: CGImage, orientation: CGImagePropertyOrientation = .up, fast: Bool = ocrPass == "fast",
               alongside: Bool = false) -> (String, Double)? {
    if ocrPass == "skip" { return nil }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = fast ? .fast : .accurate
    request.usesLanguageCorrection = true
    if #available(macOS 13.0, *) {
        request.automaticallyDetectsLanguage = true
    }
    let handler = VNImageRequestHandler(cgImage: image, orientation: orientation, options: [:])
    // A wedged Vision request can also block the next request in this process. The bridge
    // keeps completed pages and retries this one in a fresh process if the alarm fires.
    if streaming { alarm(pageLimit) }
    defer { if streaming { alarm(0) } }
    do {
        try handler.perform([request])
    } catch {
        if streaming && !alongside { exit(75) }
        return nil
    }
    var pieces: [Piece] = []
    for observation in request.results ?? [] {
        if let best = observation.topCandidates(1).first {
            pieces.append(Piece(box: observation.boundingBox, text: best.string, confidence: best.confidence))
        }
    }
    if pieces.isEmpty {
        if streaming && !alongside { exit(75) }
        return ("", 0)
    }
    // Vision's boxes start at the bottom left: read from the top down, then left to right.
    pieces.sort { $0.box.midY > $1.box.midY }
    var lines: [[Piece]] = []
    for piece in pieces {
        if let last = lines.last, let first = last.first,
           abs(first.box.midY - piece.box.midY) < min(first.box.height, piece.box.height) * 0.5 {
            lines[lines.count - 1].append(piece)
        } else {
            lines.append([piece])
        }
    }
    let text = lines.map { line in
        line.sorted { $0.box.minX < $1.box.minX }.map { $0.text }.joined(separator: " ")
    }.joined(separator: "\n")
    let mean = Double(pieces.map { $0.confidence }.reduce(0, +)) / Double(pieces.count)
    return (text, mean)
}

func render(_ page: PDFPage) -> CGImage? {
    let box = page.bounds(for: .mediaBox)
    var width = box.width
    var height = box.height
    if page.rotation % 180 != 0 {
        swap(&width, &height)
    }
    let longest = max(width, height)
    if longest <= 0 {
        return nil
    }
    let scale = min(3.0, 3000.0 / longest)
    let w = Int(width * scale)
    let h = Int(height * scale)
    guard w > 0, h > 0,
          let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                              space: CGColorSpaceCreateDeviceRGB(),
                              bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else {
        return nil
    }
    ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
    ctx.scaleBy(x: scale, y: scale)
    page.transform(ctx, for: .mediaBox)
    page.draw(with: .mediaBox, to: ctx)
    return ctx.makeImage()
}

// A picture big enough to hold words: an image of at least 20,000 pixels, neither side under 24, among
// the page's resources (its own or inherited) or those of the forms it draws. Its drawn size is not
// known, so a small logo can count too; that costs one OCR of the page, and Collator keeps the OCR
// only when it finds words the text layer lacks.
let pictureArea = 20_000
let pictureSide = 24

func hasPicture(_ resources: CGPDFDictionaryRef, _ depth: Int) -> Bool {
    if depth > 3 {
        return false
    }
    var xobjects: CGPDFDictionaryRef? = nil
    guard CGPDFDictionaryGetDictionary(resources, "XObject", &xobjects), let xo = xobjects else {
        return false
    }
    var found = false
    CGPDFDictionaryApplyBlock(xo, { _, object, _ in
        var stream: CGPDFStreamRef? = nil
        guard CGPDFObjectGetValue(object, .stream, &stream), let s = stream, let dict = CGPDFStreamGetDictionary(s) else {
            return true
        }
        var subtype: UnsafePointer<Int8>? = nil
        guard CGPDFDictionaryGetName(dict, "Subtype", &subtype), let st = subtype else {
            return true
        }
        let kind = String(cString: st)
        if kind == "Image" {
            var w: CGPDFInteger = 0
            var h: CGPDFInteger = 0
            if CGPDFDictionaryGetInteger(dict, "Width", &w), CGPDFDictionaryGetInteger(dict, "Height", &h),
               min(w, h) >= pictureSide, w * h >= pictureArea {
                found = true
                return false
            }
        } else if kind == "Form" {
            var inner: CGPDFDictionaryRef? = nil
            if CGPDFDictionaryGetDictionary(dict, "Resources", &inner), let r = inner, hasPicture(r, depth + 1) {
                found = true
                return false
            }
        }
        return true
    }, nil)
    return found
}

func pageHasPicture(_ page: PDFPage) -> Bool {
    guard let cg = page.pageRef, let dict = cg.dictionary else {
        return false
    }
    var node: CGPDFDictionaryRef? = dict
    for _ in 0..<32 {  // resources can be inherited from the page tree
        guard let current = node else {
            return false
        }
        var resources: CGPDFDictionaryRef? = nil
        if CGPDFDictionaryGetDictionary(current, "Resources", &resources), let r = resources {
            return hasPicture(r, 0)
        }
        var parent: CGPDFDictionaryRef? = nil
        node = CGPDFDictionaryGetDictionary(current, "Parent", &parent) ? parent : nil
    }
    return false
}

func readPage(_ doc: PDFDocument, _ index: Int, mode: String) -> PageOut {
    let n = index + 1
    guard let page = doc.page(at: index) else {
        return PageOut(n: n, method: "none", text: "", confidence: nil, note: "the page could not be opened")
    }
    let layer = page.string ?? ""
    let layerCount = visibleCount(layer)
    if mode == "native-only" {
        return PageOut(n: n, method: layerCount > 0 ? "text-layer" : "none", text: layer,
                       confidence: nil, note: layerCount > 0 ? nil : "no native text")
    }
    if layerCount >= 200 {
        var out = PageOut(n: n, method: "text-layer", text: layer, confidence: nil, note: nil)
        // A picture's words are not in the text layer, and the layer's order is not always the page's:
        // read the page by OCR as well, and give that apart.
        if mode == "every-page" || pageHasPicture(page), let image = render(page), let (text, confidence) = recognize(image), visibleCount(text) > 0 {
            out.also_ocr = text
            out.also_ocr_confidence = confidence
        }
        return out
    }
    // A missing or short text layer: run OCR and keep whichever found clearly more.
    guard let image = render(page), let result = recognize(image) else {
        if layerCount > 0 {
            return PageOut(n: n, method: "text-layer", text: layer, confidence: nil, note: "OCR could not run")
        }
        return PageOut(n: n, method: "none", text: "", confidence: nil, note: "no text layer, and OCR could not run")
    }
    let (ocrText, confidence) = result
    let ocrCount = visibleCount(ocrText)
    var out: PageOut
    if ocrCount > 0 && ocrCount >= layerCount * 2 && ocrCount - layerCount >= 50 {
        let note = layerCount > 0 ? "the text layer was short, so OCR was used" : nil
        out = PageOut(n: n, method: "ocr", text: ocrText, confidence: confidence, note: note)
    } else if layerCount > 0 {
        out = PageOut(n: n, method: "text-layer", text: layer, confidence: nil, note: nil)
    } else if ocrCount > 0 {
        out = PageOut(n: n, method: "ocr", text: ocrText, confidence: confidence, note: nil)
    } else {
        out = PageOut(n: n, method: "none", text: "", confidence: nil, note: "no text found")
    }
    alsoFast(image, &out)
    return out
}

// Accurate OCR can pass over dense or stylized text that the fast pass reads. A page with no usable text layer, and a
// picture, is read by the fast pass as well, and the bridge keeps that reading beside the page's own when it is longer.
func alsoFast(_ image: CGImage, _ out: inout PageOut, orientation: CGImagePropertyOrientation = .up) {
    guard ocrPass == "accurate" || ocrPass == "unhurried",
          let (text, confidence) = recognize(image, orientation: orientation, fast: true, alongside: true),
          visibleCount(text) > 0 else {
        return
    }
    out.fast_ocr = text
    out.fast_ocr_confidence = confidence
}

func readPDF(_ url: URL, mode: String) {
    guard let doc = PDFDocument(url: url) else {
        emit(DocOut(pages: [], page_count: 0, error: "not a PDF this Mac can open"))
        return
    }
    if doc.isLocked && !doc.unlock(withPassword: "") {
        emit(DocOut(pages: [], page_count: doc.pageCount, error: "locked: the PDF needs a password"))
        return
    }
    let count = doc.pageCount
    var pages: [PageOut] = []
    guard firstPage - 1 <= count else { exit(2) }
    let end = ocrPass == "accurate" ? count : min(count, firstPage)
    for i in (firstPage - 1)..<end {
        autoreleasepool {
            let page = readPage(doc, i, mode: mode)
            if streaming {
                emit(DocOut(pages: [page], page_count: count, error: nil))
            } else {
                pages.append(page)
            }
        }
        if count >= 20 && ((i + 1) % 10 == 0 || i + 1 == count) {
            say("page \(i + 1) of \(count)")
        }
    }
    if !streaming || count == 0 { emit(DocOut(pages: pages, page_count: count, error: nil)) }
}

// Counting "/Type /Page" in the bytes misses every page kept in a compressed object stream, so the bridge asks here
// before it sets a file's time limit.
func countPages(_ url: URL) {
    guard let doc = PDFDocument(url: url) else {
        emit(DocOut(pages: [], page_count: 0, error: "not a PDF this Mac can open"))
        return
    }
    if doc.isLocked {
        _ = doc.unlock(withPassword: "")
    }
    emit(DocOut(pages: [], page_count: doc.pageCount, error: nil))
}

// Draws an image onto white, so transparent pixels do not read as black, and enlarges a small one for OCR.
func flatten(_ image: CGImage) -> CGImage? {
    let longest = CGFloat(max(image.width, image.height))
    if longest <= 0 {
        return nil
    }
    let scale = min(3.0, max(1.0, 2000.0 / longest))
    let w = Int(CGFloat(image.width) * scale)
    let h = Int(CGFloat(image.height) * scale)
    guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                              space: CGColorSpaceCreateDeviceRGB(),
                              bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else {
        return nil
    }
    ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
    ctx.interpolationQuality = .high
    ctx.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
    return ctx.makeImage()
}

func readImage(_ url: URL) {
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
          let original = CGImageSourceCreateImageAtIndex(source, 0, nil),
          let image = flatten(original) else {
        emit(DocOut(pages: [], page_count: 0, error: "not an image this Mac can open"))
        return
    }
    var orientation = CGImagePropertyOrientation.up
    if let props = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [String: Any],
       let raw = (props[kCGImagePropertyOrientation as String] as? NSNumber)?.uint32Value,
       let o = CGImagePropertyOrientation(rawValue: raw) {
        orientation = o
    }
    guard let result = recognize(image, orientation: orientation) else {
        emit(DocOut(pages: [PageOut(n: 1, method: "none", text: "", confidence: nil, note: "OCR could not run")],
                    page_count: 1, error: nil))
        return
    }
    let (text, confidence) = result
    let found = visibleCount(text) > 0
    var out = PageOut(n: 1, method: found ? "ocr" : "none", text: text, confidence: found ? confidence : nil,
                      note: found ? nil : "no text found")
    alsoFast(image, &out, orientation: orientation)
    emit(DocOut(pages: [out], page_count: 1, error: nil))
}

// A few invented words on white, for the recognizer's first use.
func warmImage() -> CGImage? {
    let w = 720, h = 160
    guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                              space: CGColorSpaceCreateDeviceRGB(),
                              bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else {
        return nil
    }
    ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
    let font = CTFontCreateWithName("Helvetica" as CFString, 44, nil)
    let attributes: [NSAttributedString.Key: Any] = [
        NSAttributedString.Key(kCTFontAttributeName as String): font,
        NSAttributedString.Key(kCTForegroundColorAttributeName as String): CGColor(red: 0, green: 0, blue: 0, alpha: 1),
    ]
    let line = CTLineCreateWithAttributedString(NSAttributedString(string: "Reading test page 2026", attributes: attributes))
    ctx.textPosition = CGPoint(x: 40, y: 60)
    CTLineDraw(line, ctx)
    return ctx.makeImage()
}

var arguments = CommandLine.arguments
if arguments.count == 2 && arguments[1] == "warm" {
    // The first time a newly built helper uses the accurate recognizer, it can take half a minute to load. A page's
    // own limit would stop it before it had ever loaded, so this run has no limit: once it finishes, pages are quick.
    say("Loading this Mac's text recognizer. Its first use by a new build of Collator's helper can take a minute.")
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = true
    if #available(macOS 13.0, *) {
        request.automaticallyDetectsLanguage = true
    }
    guard let image = warmImage(), (try? VNImageRequestHandler(cgImage: image, options: [:]).perform([request])) != nil,
          !(request.results ?? []).isEmpty else {
        exit(1)
    }
    exit(0)
}
if arguments.count == 3 && arguments[1] == "pages" {
    countPages(URL(fileURLWithPath: arguments[2]))
    exit(0)
}
// Private bridge protocol: --page-stream FIRST PASS SECONDS. Each line holds a complete page, and each page's OCR is
// stopped after SECONDS. "accurate" reads from FIRST to the end. A retry reads only FIRST: "unhurried" by the accurate
// pass, given time for macOS to compile the recognizer it needs, "fast", or "skip" (no OCR).
let streaming = arguments.count >= 7 && arguments[arguments.count - 4] == "--page-stream"
let firstPage = streaming ? Int(arguments[arguments.count - 3]) ?? 0 : 1
let ocrPass = streaming ? arguments[arguments.count - 2] : "accurate"
let pageLimit = streaming ? UInt32(arguments[arguments.count - 1]) ?? 0 : 0
if streaming {
    guard firstPage > 0, pageLimit > 0, ["accurate", "unhurried", "fast", "skip"].contains(ocrPass) else { exit(2) }
    signal(SIGALRM, SIG_DFL)
    arguments.removeLast(4)
}
let ocrModes = ["pictures", "every-page", "native-only"]
let validOptions = arguments.count == 3 || (arguments.count == 5 && arguments[1] == "pdf" && arguments[3] == "--ocr" && ocrModes.contains(arguments[4]))
if !validOptions || !(arguments[1] == "pdf" || arguments[1] == "image") {
    say("usage: ee-mac pdf <file> [--ocr pictures|every-page|native-only] | ee-mac image <file>")
    exit(2)
}
let target = URL(fileURLWithPath: arguments[2])
if arguments[1] == "pdf" {
    readPDF(target, mode: arguments.count == 5 ? arguments[4] : "pictures")
} else {
    readImage(target)
}

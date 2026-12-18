import Foundation
import ImageIO
import UniformTypeIdentifiers
import Vision

private typealias Landmarks = [String: [Double]]

private struct Photo {
    let width: Int
    let height: Int
    let raster: CGImage

    init?(_ url: URL) {
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              let type = CGImageSourceGetType(source),
              let format = UTType(type as String), format.conforms(to: .image),
              let info = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
              let rawWidth = info[kCGImagePropertyPixelWidth] as? Int,
              let rawHeight = info[kCGImagePropertyPixelHeight] as? Int,
              min(rawWidth, rawHeight) > 0 else { return nil }
        let rotated = (5...8).contains(info[kCGImagePropertyOrientation] as? Int ?? 1)
        (width, height) = rotated ? (rawHeight, rawWidth) : (rawWidth, rawHeight)
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: min(1600, max(rawWidth, rawHeight))
        ]
        guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary),
              CGImageSourceGetStatusAtIndex(source, 0) == .statusComplete else { return nil }
        raster = image
    }
}

private func save(_ values: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: values, options: [.sortedKeys]) else {
        print(#"{"error":"The anatomical measurements could not be encoded."}"#)
        return
    }
    print(String(decoding: data, as: UTF8.self))
}

private func measure(_ photo: Photo) -> [String: Any] {
    let handler = VNImageRequestHandler(cgImage: photo.raster, orientation: .up)
    var warnings: [String] = []

    func perform(_ request: VNRequest, _ name: String) -> Bool {
        do {
            try handler.perform([request])
            return true
        } catch {
            warnings.append("Vision could not measure \(name).")
            return false
        }
    }

    func point(_ recognized: VNRecognizedPoint) -> [Double] {
        [recognized.location.x, 1 - recognized.location.y, Double(recognized.confidence)]
    }

    let body = VNDetectHumanBodyPoseRequest()
    let bodyJoints: [(String, VNHumanBodyPoseObservation.JointName)] = [
        ("leftShoulder", .leftShoulder), ("rightShoulder", .rightShoulder),
        ("leftElbow", .leftElbow), ("rightElbow", .rightElbow),
        ("leftWrist", .leftWrist), ("rightWrist", .rightWrist),
        ("leftHip", .leftHip), ("rightHip", .rightHip),
        ("leftKnee", .leftKnee), ("rightKnee", .rightKnee),
        ("leftAnkle", .leftAnkle), ("rightAnkle", .rightAnkle)
    ]
    var bodies: [Landmarks] = []
    if perform(body, "body pose") {
        for observation in body.results ?? [] {
            var landmarks: Landmarks = [:]
            for (key, joint) in bodyJoints {
                if let recognized = try? observation.recognizedPoint(joint), recognized.confidence > 0 {
                    landmarks[key] = point(recognized)
                }
            }
            bodies.append(landmarks)
        }
    }

    let hand = VNDetectHumanHandPoseRequest()
    hand.maximumHandCount = 4
    let handJoints: [(String, VNHumanHandPoseObservation.JointName)] = [
        ("wrist", .wrist), ("indexMCP", .indexMCP), ("middleMCP", .middleMCP),
        ("ringMCP", .ringMCP), ("littleMCP", .littleMCP)
    ]
    var hands: [Landmarks] = []
    if perform(hand, "hand pose") {
        for observation in hand.results ?? [] {
            var landmarks: Landmarks = [:]
            for (key, joint) in handJoints {
                if let recognized = try? observation.recognizedPoint(joint), recognized.confidence > 0 {
                    landmarks[key] = point(recognized)
                }
            }
            hands.append(landmarks)
        }
    }

    let face = VNDetectFaceLandmarksRequest()
    var faces: [Landmarks] = []
    if perform(face, "face landmarks") {
        for observation in face.results ?? [] {
            guard let landmarks = observation.landmarks,
                  let leftEye = landmarks.leftEye, let rightEye = landmarks.rightEye,
                  let nose = landmarks.nose, let contour = landmarks.faceContour else { continue }
            let box = observation.boundingBox
            let regions = [("leftEye", leftEye), ("rightEye", rightEye), ("nose", nose)]
            let confidence = Double(observation.confidence)
            var points: Landmarks = [:]
            for (name, region) in regions where region.pointCount > 0 {
                let mean = region.normalizedPoints.reduce(CGPoint.zero) {
                    CGPoint(x: $0.x + $1.x, y: $0.y + $1.y)
                }
                points[name] = [box.minX + mean.x * box.width / Double(region.pointCount),
                                1 - box.minY - mean.y * box.height / Double(region.pointCount), confidence]
            }
            for (index, pt) in contour.normalizedPoints.enumerated() {
                points["contour\(index)"] = [box.minX + pt.x * box.width, 1 - box.minY - pt.y * box.height, confidence]
            }
            faces.append(points)
        }
    }
    if warnings.count == 3 {
        return ["error": warnings.joined(separator: " ")]
    }
    return ["width": photo.width, "height": photo.height, "bodies": bodies, "hands": hands,
            "faces": faces, "warnings": warnings]
}

let args = CommandLine.arguments
if args.count != 3 || args[1] != "body-sites" {
    save(["error": "Give one photograph for anatomical measurements."])
} else if let photo = Photo(URL(fileURLWithPath: args[2])) {
    save(measure(photo))
} else {
    save(["error": "The original is not a complete, decodable photograph."])
}

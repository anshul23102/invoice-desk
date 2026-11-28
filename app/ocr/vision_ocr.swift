import Foundation
import Vision
import AppKit

// Usage: vision_ocr <image.png>   -> JSON array of {text,x,y,w,h,conf}; coords normalised, origin bottom-left.
guard CommandLine.arguments.count > 1 else { fputs("usage: vision_ocr <image>\n", stderr); exit(64) }
let path = CommandLine.arguments[1]
guard let img = NSImage(contentsOfFile: path),
      let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
    fputs("cannot load image\n", stderr); exit(2)
}
let req = VNRecognizeTextRequest()
req.recognitionLevel = .accurate
req.usesLanguageCorrection = false      // we read codes and numbers; "correction" would corrupt them
req.recognitionLanguages = ["en-US"]
if ProcessInfo.processInfo.environment["VISION_CPU"] == "1" { req.usesCPUOnly = true }   // fallback when the Neural Engine faults
try VNImageRequestHandler(cgImage: cg, options: [:]).perform([req])
var out: [[String: Any]] = []
for o in (req.results ?? []) {
    guard let c = o.topCandidates(1).first else { continue }
    let b = o.boundingBox
    out.append(["text": c.string, "x": b.origin.x, "y": b.origin.y, "w": b.size.width, "h": b.size.height, "conf": c.confidence])
}
FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject: out))

// iglove-fm: Apple's on-device language model as a local decision helper for iglove.
// Reads one JSON object per line on stdin: {"prompt": "..."}; writes {"text": "...", "ms": N} or {"error": "..."}.
// Stays running so each answer costs ~0.25 s (the first ~1 s). Nothing leaves the Mac.
import Foundation
import FoundationModels

@main struct IgloveFM {
    static func main() async {
        let model = SystemLanguageModel.default
        guard case .available = model.availability else {
            print(#"{"error": "on-device model unavailable"}"#)
            return
        }
        while let line = readLine() {
            guard let data = line.data(using: .utf8),
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let prompt = obj["prompt"] as? String else {
                print(#"{"error": "bad request"}"#); fflush(stdout); continue
            }
            let t0 = Date()
            do {
                let session = LanguageModelSession()
                let r = try await session.respond(to: prompt)
                let out: [String: Any] = ["text": r.content, "ms": Int(Date().timeIntervalSince(t0) * 1000)]
                print(String(data: try JSONSerialization.data(withJSONObject: out), encoding: .utf8)!)
            } catch {
                let out = ["error": "\(error)"]
                print(String(data: try! JSONSerialization.data(withJSONObject: out), encoding: .utf8)!)
            }
            fflush(stdout)
        }
    }
}

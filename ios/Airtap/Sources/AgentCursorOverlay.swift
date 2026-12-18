import SwiftUI

// MARK: - Agent Cursor Motion (pure value: position is a function of time)

/// One leg of the agent cursor, in normalized stream coordinates (0...1).
/// A Bezier flight from wherever the cursor was drawn to `to`, then (drag/draw) a walk
/// along `path`. Actions on the Mac never wait for this animation.
struct AgentCursorMotion: Equatable {
    let seq: Int
    let kind: String
    let label: String
    let from: CGPoint
    let to: CGPoint
    let path: [CGPoint]
    let start: Date
    let flight: Double
    let pathDuration: Double

    var flightEnd: Date { start.addingTimeInterval(flight) }
    var end: Date { flightEnd.addingTimeInterval(pathDuration) }
    var hasRipple: Bool { kind == "click" || kind == "double_click" || kind == "right_click" }

    /// Build the next leg from an `agent_cursor` payload, continuing from `previous`.
    static func next(
        after previous: AgentCursorMotion?,
        payload: [String: Any],
        screenW: Double,
        screenH: Double,
        now: Date
    ) -> AgentCursorMotion? {
        let seq = (payload["seq"] as? NSNumber)?.intValue ?? 0
        if let previous, seq != 0, seq <= previous.seq { return nil }
        let kind = (payload["kind"] as? String) ?? "status"
        let label = (payload["label"] as? String) ?? ""
        let w = max(1, (payload["screen_w"] as? NSNumber)?.doubleValue ?? screenW)
        let h = max(1, (payload["screen_h"] as? NSNumber)?.doubleValue ?? screenH)
        let path: [CGPoint] = ((payload["path"] as? [[NSNumber]]) ?? []).compactMap { pair in
            guard pair.count >= 2 else { return nil }
            return CGPoint(x: pair[0].doubleValue / w, y: pair[1].doubleValue / h)
        }
        let target: CGPoint? = {
            guard let x = (payload["x"] as? NSNumber)?.doubleValue,
                  let y = (payload["y"] as? NSNumber)?.doubleValue else { return nil }
            return CGPoint(x: x / w, y: y / h)
        }()
        let current = previous?.position(at: now)
        guard let to = path.first ?? target ?? current else { return nil }
        let from = current ?? to
        let distancePt = hypot((to.x - from.x) * w, (to.y - from.y) * h)
        let isPathKind = kind == "drag" || kind == "draw"
        let flight = distancePt < 1 ? 0 : min(max(distancePt / 2200, isPathKind ? 0.06 : 0.16), isPathKind ? 0.2 : 0.42)
        let durationS = ((payload["duration_ms"] as? NSNumber)?.doubleValue ?? 0) / 1000
        let walk = isPathKind && path.count >= 2 ? max(0.06, durationS - flight) : 0
        return AgentCursorMotion(
            seq: seq,
            kind: kind,
            label: label.isEmpty ? (previous?.label ?? "") : label,
            from: from,
            to: to,
            path: isPathKind ? path : [],
            start: now,
            flight: flight,
            pathDuration: walk
        )
    }

    func position(at date: Date) -> CGPoint {
        let t = date.timeIntervalSince(start)
        if t < flight, flight > 0 {
            let u = Self.easeInOut(max(0, t / flight))
            let d = hypot(to.x - from.x, to.y - from.y)
            let control = CGPoint(x: (from.x + to.x) / 2, y: (from.y + to.y) / 2 - min(d * 0.18, 0.07))
            let a = (1 - u) * (1 - u)
            let b = 2 * (1 - u) * u
            let c = u * u
            return CGPoint(x: a * from.x + b * control.x + c * to.x, y: a * from.y + b * control.y + c * to.y)
        }
        guard path.count >= 2, pathDuration > 0 else { return path.last ?? to }
        let f = max(0, min(1, (t - flight) / pathDuration))
        var lengths: [Double] = [0]
        for i in 1..<path.count {
            lengths.append(lengths[i - 1] + hypot(path[i].x - path[i - 1].x, path[i].y - path[i - 1].y))
        }
        let goal = f * (lengths.last ?? 0)
        var i = 1
        while i < lengths.count - 1 && lengths[i] < goal { i += 1 }
        let seg = max(lengths[i] - lengths[i - 1], 0.000001)
        let k = (goal - lengths[i - 1]) / seg
        return CGPoint(x: path[i - 1].x + (path[i].x - path[i - 1].x) * k, y: path[i - 1].y + (path[i].y - path[i - 1].y) * k)
    }

    private static func easeInOut(_ u: Double) -> Double {
        u < 0.5 ? 4 * u * u * u : 1 - pow(-2 * u + 2, 3) / 2
    }
}

// MARK: - Overlay View (drawn over the live stream, in the image's own coordinate space)

struct AgentCursorOverlay: View {
    let motion: AgentCursorMotion
    let size: CGSize
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var settledStart: Date?

    private static let accent = Color(red: 1, green: 0.439, blue: 0.149)
    private static let pulseDuration = 0.36

    init(motion: AgentCursorMotion, size: CGSize) {
        self.motion = motion
        self.size = size
    }

    private var animationEnd: Date { motion.end.addingTimeInterval(motion.hasRipple ? Self.pulseDuration : 0) }

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 60.0, paused: reduceMotion || settledStart == motion.start)) { timeline in
            Canvas { context, _ in
                draw(in: context, now: settledStart == motion.start ? animationEnd : timeline.date)
            }
        }
        .task(id: motion.start) {
            do { try await Task.sleep(for: .seconds(max(0, animationEnd.timeIntervalSinceNow))) } catch { return }
            settledStart = motion.start
        }
        .frame(width: size.width, height: size.height)
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }

    private func draw(in context: GraphicsContext, now: Date) {
        let normalized = motion.position(at: reduceMotion ? motion.end : now)
        let point = CGPoint(x: normalized.x * size.width, y: normalized.y * size.height)
        let age = now.timeIntervalSince(motion.flightEnd)
        if !reduceMotion, motion.hasRipple, age >= 0, age < Self.pulseDuration {
            let progress = age / Self.pulseDuration
            let radius = 6 + 20 * progress
            let rect = CGRect(x: point.x - radius, y: point.y - radius, width: 2 * radius, height: 2 * radius)
            context.stroke(Path(ellipseIn: rect), with: .color(Self.accent.opacity(0.85 * (1 - progress))), lineWidth: 2)
        }

        // Match the HUD and keep the tip on the event's exact pixel.
        var pointer = context
        pointer.translateBy(x: point.x, y: point.y)
        var arrow = Path()
        arrow.addLines([CGPoint(x: 0, y: 0), CGPoint(x: 5, y: 25), CGPoint(x: 11, y: 17), CGPoint(x: 23, y: 12)])
        arrow.closeSubpath()
        pointer.stroke(arrow, with: .color(Color(white: 0.08)), style: StrokeStyle(lineWidth: 4, lineJoin: .round))
        pointer.fill(arrow, with: .color(Self.accent))
        pointer.stroke(arrow, with: .color(.white), style: StrokeStyle(lineWidth: 1.6, lineJoin: .round))
    }
}

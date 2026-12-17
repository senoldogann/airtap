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

    private static let accent = Color(red: 1.0, green: 0.42, blue: 0.10)
    private static let rippleDuration = 0.46

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 60.0)) { timeline in
            Canvas { context, _ in
                draw(in: &context, now: timeline.date)
            }
        }
        .frame(width: size.width, height: size.height)
        .allowsHitTesting(false)
    }

    private func draw(in context: inout GraphicsContext, now: Date) {
        let n = motion.position(at: now)
        let p = CGPoint(x: n.x * size.width, y: n.y * size.height)

        if motion.hasRipple {
            let starts = motion.kind == "double_click" ? [0.0, 0.1] : [0.0]
            for offset in starts {
                let age = now.timeIntervalSince(motion.flightEnd) - offset
                guard age >= 0, age < Self.rippleDuration else { continue }
                let u = age / Self.rippleDuration
                let r = 4 + 18 * (1 - pow(1 - u, 3))
                let center = CGPoint(x: motion.to.x * size.width, y: motion.to.y * size.height)
                let color = motion.kind == "right_click" ? Color.white : Self.accent
                context.stroke(
                    Path(ellipseIn: CGRect(x: center.x - r, y: center.y - r, width: r * 2, height: r * 2)),
                    with: .color(color.opacity(0.9 * (1 - u))),
                    lineWidth: 2 * (1 - u) + 0.5
                )
            }
        }

        var pointer = context
        pointer.translateBy(x: p.x, y: p.y)
        pointer.scaleBy(x: 0.8, y: 0.8)
        var dart = Path()
        dart.move(to: .zero)
        dart.addLine(to: CGPoint(x: 4.0, y: 21.0))
        dart.addQuadCurve(to: CGPoint(x: 9.6, y: 9.6), control: CGPoint(x: 7.0, y: 13.0))
        dart.addQuadCurve(to: CGPoint(x: 21.0, y: 4.0), control: CGPoint(x: 13.0, y: 7.0))
        dart.closeSubpath()
        var shadowed = pointer
        shadowed.addFilter(.shadow(color: .black.opacity(0.45), radius: 3, x: 0, y: 1.5))
        shadowed.fill(dart, with: .color(Self.accent))
        pointer.stroke(dart, with: .color(.white), style: StrokeStyle(lineWidth: 1.5, lineJoin: .round))

        guard !motion.label.isEmpty, now.timeIntervalSince(motion.start) < 2.4 else { return }
        let resolved = context.resolve(
            Text(motion.label).font(.system(size: 10.5, weight: .semibold)).foregroundColor(.white)
        )
        let textSize = resolved.measure(in: CGSize(width: 180, height: 30))
        let boxW = textSize.width + 12
        let boxH = textSize.height + 6
        // Keep the label inside the stream image.
        let bx = min(max(p.x + 16, 2), max(2, size.width - boxW - 2))
        let by = min(max(p.y + 16, 2), max(2, size.height - boxH - 2))
        let box = CGRect(x: bx, y: by, width: boxW, height: boxH)
        context.fill(Path(roundedRect: box, cornerRadius: 6), with: .color(Color(white: 0.08).opacity(0.84)))
        context.stroke(Path(roundedRect: box, cornerRadius: 6), with: .color(Self.accent.opacity(0.7)), lineWidth: 0.8)
        context.draw(resolved, at: CGPoint(x: box.midX, y: box.midY), anchor: .center)
    }
}

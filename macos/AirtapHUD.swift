import AppKit
import CoreImage
import CoreImage.CIFilterBuiltins
import Foundation
import SwiftUI

// MARK: - Live WebSocket Store

@MainActor
final class AirtapHUDModel: ObservableObject {
    @Published var connected: Bool = false
    @Published var hostname: String = "Mac"
    @Published var pairingURL: String = ""
    @Published var connectedClients: Int = 0
    @Published var dryRun: Bool = true
    @Published var yoloMode: Bool = false
    @Published var allowLiveMode: Bool = false
    @Published var demoMode: Bool = false
    @Published var runActive: Bool = false
    @Published var statusLine: String = "Hazır"
    @Published var activeStepDetail: String = ""
    @Published var expanded: Bool = false
    @Published var copiedFlash: Bool = false

    let port: Int
    let token: String
    let cursor = AgentCursorEngine()

    private var session: URLSession?
    private var wsTask: URLSessionWebSocketTask?
    private var pingTimer: Timer?
    private var reconnectWork: DispatchWorkItem?
    private var stopped: Bool = false

    var modeLabel: String {
        if demoMode { return "Demo" }
        if dryRun { return "Dry" }
        return yoloMode ? "YOLO" : "Live"
    }

    var phoneCount: Int {
        max(0, connectedClients - 1)
    }

    init(port: Int, token: String) {
        self.port = port
        self.token = token
        let cfg = URLSessionConfiguration.default
        cfg.waitsForConnectivity = true
        self.session = URLSession(configuration: cfg)
    }

    func start() {
        stopped = false
        connect()
        pingTimer?.invalidate()
        pingTimer = Timer.scheduledTimer(withTimeInterval: 5.0, repeats: true) { [weak self] _ in
            Task { @MainActor in
                self?.sendControl(type: "ping", payload: [:])
            }
        }
    }

    func shutdown() {
        stopped = true
        pingTimer?.invalidate()
        pingTimer = nil
        reconnectWork?.cancel()
        wsTask?.cancel(with: .goingAway, reason: nil)
        wsTask = nil
    }

    private func connect() {
        guard !stopped else { return }
        wsTask?.cancel(with: .normalClosure, reason: nil)
        let encodedToken = token.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? token
        guard let url = URL(string: "ws://127.0.0.1:\(port)/ws/control?token=\(encodedToken)") else { return }
        let task = session?.webSocketTask(with: url)
        self.wsTask = task
        task?.resume()
        receiveLoop(for: task)
    }

    private func scheduleReconnect() {
        guard !stopped else { return }
        connected = false
        reconnectWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            Task { @MainActor in
                self?.connect()
            }
        }
        reconnectWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5, execute: work)
    }

    private func receiveLoop(for task: URLSessionWebSocketTask?) {
        task?.receive { [weak self] result in
            Task { @MainActor in
                guard let self else { return }
                switch result {
                case .success(let message):
                    if !self.connected { self.connected = true }
                    switch message {
                    case .string(let text):
                        self.handleEnvelope(text)
                    case .data(let data):
                        if let text = String(data: data, encoding: .utf8) {
                            self.handleEnvelope(text)
                        }
                    @unknown default:
                        break
                    }
                    self.receiveLoop(for: task)
                case .failure:
                    self.scheduleReconnect()
                }
            }
        }
    }

    private func handleEnvelope(_ text: String) {
        guard
            let data = text.data(using: .utf8),
            let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
            let type = root["type"] as? String
        else { return }
        let payload = (root["payload"] as? [String: Any]) ?? [:]

        switch type {
        case "hello":
            connected = true
            hostname = ((payload["hostname"] as? String) ?? "Mac").components(separatedBy: ".").first ?? "Mac"
            pairingURL = (payload["pairing_url"] as? String) ?? pairingURL
            connectedClients = (payload["connected_clients"] as? Int) ?? connectedClients
            dryRun = (payload["dry_run"] as? Bool) ?? dryRun
            yoloMode = (payload["yolo_mode"] as? Bool) ?? yoloMode
            allowLiveMode = (payload["allow_live_mode"] as? Bool) ?? allowLiveMode
            demoMode = (payload["demo_mode"] as? Bool) ?? demoMode
            cursor.resetSequence()
        case "agent_cursor":
            cursor.apply(payload)
        case "clients_changed":
            connectedClients = (payload["connected_clients"] as? Int) ?? connectedClients
        case "run_accepted":
            runActive = true
            cursor.runStarted()
            let g = (payload["goal"] as? String) ?? "Planlanıyor..."
            statusLine = String(g.prefix(44))
            activeStepDetail = "Planlanıyor..."
        case "plan_started":
            runActive = true
            let s = (payload["summary"] as? String) ?? (payload["goal"] as? String) ?? "Çalışıyor..."
            statusLine = String(s.prefix(48))
        case "step_update":
            if let d = payload["detail"] as? String, !d.isEmpty {
                activeStepDetail = String(d.prefix(48))
            }
        case "assistant_say":
            if let t = payload["text"] as? String, !t.isEmpty {
                statusLine = String(t.prefix(52))
            }
        case "user_heard":
            if let t = payload["text"] as? String, !t.isEmpty {
                statusLine = "Sen: " + String(t.prefix(44))
            }
        case "run_finished":
            runActive = false
            cursor.runFinished()
            let ms = (payload["total_ms"] as? Int) ?? 0
            let st = (payload["status"] as? String) ?? "completed"
            let label: String
            switch st {
            case "aborted": label = "Durduruldu"
            case "denied": label = "İptal edildi"
            case "failed": label = "Hata"
            case "dry_run_done": label = "Dry-Run"
            case "needs_input": label = "Yanıtını bekliyor"
            default: label = "Tamamlandı"
            }
            statusLine = "\(label) · \(ms)ms"
            activeStepDetail = ""
        default:
            break
        }
    }

    func sendControl(type: String, payload: [String: Any]) {
        guard let wsTask else { return }
        let env: [String: Any] = ["type": type, "payload": payload]
        guard
            let data = try? JSONSerialization.data(withJSONObject: env),
            let text = String(data: data, encoding: .utf8)
        else { return }
        wsTask.send(.string(text)) { _ in }
    }

    func triggerStop() {
        sendControl(type: "stop", payload: ["reason": "macos_hud_stop"])
    }

    func setMode(_ mode: String) {
        if mode != "dry" && !allowLiveMode { return }
        sendControl(type: "set_mode", payload: [
            "dry_run": mode == "dry",
            "yolo": mode == "yolo",
        ])
    }

    func copyPairingURL() {
        guard !pairingURL.isEmpty else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(pairingURL, forType: .string)
        copiedFlash = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) { [weak self] in
            self?.copiedFlash = false
        }
    }
}

// MARK: - Agent Cursor Engine (the agent's own pointer, drawn over the whole screen)

/// Animation state for the agent cursor. Events arrive from `agent_cursor` broadcasts in
/// global screen points (top-left origin of the main display); actions never wait for the
/// animation, so the engine always flies from wherever the cursor is drawn right now.
@MainActor
final class AgentCursorEngine: ObservableObject {
    @Published private(set) var visible: Bool = false

    private enum Segment {
        case bezier(from: CGPoint, control: CGPoint, to: CGPoint, start: Double, duration: Double)
        case polyline(points: [CGPoint], cumulative: [Double], start: Double, duration: Double)

        var end: Double {
            switch self {
            case let .bezier(_, _, _, start, duration): return start + duration
            case let .polyline(_, _, start, duration): return start + duration
            }
        }
    }

    @Published private(set) var animating = false

    private var origin: CGPoint?
    private var segments: [Segment] = []
    private var pulse: (point: CGPoint, start: Double)?
    private var lastSeq: Int = 0
    private var hideTask: Task<Void, Never>?
    private var animationTask: Task<Void, Never>?

    private static let pulseDuration = 0.36

    static func now() -> Double { CACurrentMediaTime() }

    func resetSequence() {
        lastSeq = 0
    }

    func runStarted() {
        hideTask?.cancel()
    }

    func runFinished() {
        scheduleHide(after: 1.1)
    }

    func apply(_ payload: [String: Any]) {
        let seq = (payload["seq"] as? NSNumber)?.intValue ?? 0
        if seq != 0 {
            if seq <= lastSeq { return }
            lastSeq = seq
        }
        let kind = (payload["kind"] as? String) ?? "status"
        let durationMs = (payload["duration_ms"] as? NSNumber)?.doubleValue ?? 0
        let target: CGPoint? = {
            guard let x = (payload["x"] as? NSNumber)?.doubleValue,
                  let y = (payload["y"] as? NSNumber)?.doubleValue else { return nil }
            return CGPoint(x: x, y: y)
        }()
        let path: [CGPoint] = ((payload["path"] as? [[NSNumber]]) ?? []).compactMap { pair in
            guard pair.count >= 2 else { return nil }
            return CGPoint(x: pair[0].doubleValue, y: pair[1].doubleValue)
        }

        let t = Self.now()
        let current = sample(at: t) ?? Self.userPointer()
        origin = current
        segments.removeAll()
        pulse = nil
        switch kind {
        case "drag", "draw":
            if let first = path.first ?? target {
                if let lead = flight(from: current, to: first, start: t, minDuration: 0.06, maxDuration: 0.2) {
                    segments.append(lead)
                } else {
                    origin = first
                }
                let pathStart = segments.last?.end ?? t
                if path.count >= 2 {
                    let total = max(durationMs / 1000, 0.08)
                    segments.append(Self.polyline(path, start: pathStart, duration: max(0.06, total - (pathStart - t))))
                }
            }
        case "click", "double_click", "right_click", "scroll":
            if let target {
                if let lead = flight(from: current, to: target, start: t, minDuration: 0.16, maxDuration: 0.42) {
                    segments.append(lead)
                } else {
                    origin = target
                }
                if kind != "scroll" { pulse = (target, segments.last?.end ?? t) }
            }
        default:
            break
        }
        let end = pulse.map { $0.start + Self.pulseDuration } ?? segments.last?.end ?? t
        animationTask?.cancel()
        animating = end > t
        if animating {
            animationTask = Task { [weak self] in
                do { try await Task.sleep(for: .seconds(end - t)) } catch { return }
                self?.animating = false
            }
        }
        visible = true
        scheduleHide(after: 7.0)
    }

    func point(at time: Double, reducedMotion: Bool) -> CGPoint? {
        sample(at: reducedMotion ? (segments.last?.end ?? time) : time)
    }

    func clickPulse(at time: Double) -> (point: CGPoint, progress: Double)? {
        guard let pulse else { return nil }
        let age = time - pulse.start
        guard age >= 0, age < Self.pulseDuration else { return nil }
        return (pulse.point, age / Self.pulseDuration)
    }

    private func sample(at now: Double) -> CGPoint? {
        guard !segments.isEmpty else { return origin }
        let active = segments.first { now < $0.end } ?? segments[segments.count - 1]
        switch active {
        case let .bezier(from, control, to, start, duration):
            let u = Self.easeInOut(max(0, min(1, (now - start) / duration)))
            let a = (1 - u) * (1 - u)
            let b = 2 * (1 - u) * u
            let c = u * u
            return CGPoint(x: a * from.x + b * control.x + c * to.x, y: a * from.y + b * control.y + c * to.y)
        case let .polyline(points, cumulative, start, duration):
            let total = cumulative.last ?? 0
            guard total > 0, points.count >= 2 else { return points.last }
            let goal = max(0, min(1, (now - start) / duration)) * total
            var i = 1
            while i < cumulative.count - 1 && cumulative[i] < goal { i += 1 }
            let segLen = max(cumulative[i] - cumulative[i - 1], 0.0001)
            let f = (goal - cumulative[i - 1]) / segLen
            let p0 = points[i - 1]
            let p1 = points[i]
            return CGPoint(x: p0.x + (p1.x - p0.x) * f, y: p0.y + (p1.y - p0.y) * f)
        }
    }

    private func flight(from: CGPoint, to: CGPoint, start: Double, minDuration: Double, maxDuration: Double) -> Segment? {
        let d = hypot(to.x - from.x, to.y - from.y)
        if d < 1 { return nil }
        let duration = min(max(d / 2200, minDuration), maxDuration)
        // Arc upward (screen y grows down) by a fraction of the distance, capped.
        let lift = min(d * 0.18, 80)
        let mid = CGPoint(x: (from.x + to.x) / 2, y: (from.y + to.y) / 2 - lift)
        return .bezier(from: from, control: mid, to: to, start: start, duration: duration)
    }

    private static func polyline(_ points: [CGPoint], start: Double, duration: Double) -> Segment {
        var cumulative: [Double] = [0]
        for i in 1..<points.count {
            cumulative.append(cumulative[i - 1] + hypot(points[i].x - points[i - 1].x, points[i].y - points[i - 1].y))
        }
        return .polyline(points: points, cumulative: cumulative, start: start, duration: duration)
    }

    private static func easeInOut(_ u: Double) -> Double {
        u < 0.5 ? 4 * u * u * u : 1 - pow(-2 * u + 2, 3) / 2
    }

    /// The user's pointer in top-left global coordinates: the agent cursor detaches from it.
    private static func userPointer() -> CGPoint {
        let loc = NSEvent.mouseLocation
        let height = NSScreen.screens.first?.frame.height ?? 0
        return CGPoint(x: loc.x, y: height - loc.y)
    }

    private func scheduleHide(after seconds: Double) {
        hideTask?.cancel()
        hideTask = Task { [weak self] in
            do { try await Task.sleep(for: .seconds(seconds)) } catch { return }
            guard let self else { return }
            self.animationTask?.cancel()
            self.visible = false
            self.animating = false
            self.origin = nil
            self.segments.removeAll()
            self.pulse = nil
        }
    }
}

/// Full-screen, click-through drawing of the agent cursor.
struct AgentCursorOverlayView: View {
    @ObservedObject var engine: AgentCursorEngine
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private static let accent = Color(red: 1, green: 0.439, blue: 0.149)

    init(engine: AgentCursorEngine) {
        self.engine = engine
    }

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 60.0, paused: !engine.animating || reduceMotion)) { _ in
            Canvas { context, _ in
                if engine.visible { draw(in: context, now: AgentCursorEngine.now()) }
            }
        }
        .allowsHitTesting(false)
        .accessibilityHidden(true)
        .ignoresSafeArea()
    }

    private func draw(in context: GraphicsContext, now: Double) {
        if !reduceMotion, let pulse = engine.clickPulse(at: now) {
            let r = 6 + 20 * pulse.progress
            let rect = CGRect(x: pulse.point.x - r, y: pulse.point.y - r, width: 2 * r, height: 2 * r)
            context.stroke(Path(ellipseIn: rect), with: .color(Self.accent.opacity(0.85 * (1 - pulse.progress))), lineWidth: 2)
        }
        guard let point = engine.point(at: now, reducedMotion: reduceMotion) else { return }
        // Keep the shape and hotspot at (0,0) aligned with the phone's AgentCursorOverlay.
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

final class AgentCursorPanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

// MARK: - Native QR Code Generator

enum QRGenerator {
    private static let context = CIContext()

    static func makeImage(from text: String) -> NSImage? {
        guard !text.isEmpty, let data = text.data(using: .utf8) else { return nil }
        let filter = CIFilter.qrCodeGenerator()
        filter.message = data
        filter.correctionLevel = "M"
        guard let output = filter.outputImage else { return nil }
        let scaled = output.transformed(by: CGAffineTransform(scaleX: 8, y: 8))
        guard let cg = context.createCGImage(scaled, from: scaled.extent) else { return nil }
        return NSImage(cgImage: cg, size: NSSize(width: 164, height: 164))
    }
}

// MARK: - Sculpted Obsidian Liquid Glass Surface (macOS 26 .glassEffect + specular rim)

private struct SculptedGlassModifier<S: InsettableShape>: ViewModifier {
    let shape: S
    let highlighted: Bool

    func body(content: Content) -> some View {
        let rim = LinearGradient(
            colors: [
                Color.white.opacity(highlighted ? 0.42 : 0.28),
                Color.white.opacity(0.06),
                Color.white.opacity(0.14),
            ],
            startPoint: .topLeading,
            endPoint: .bottomTrailing
        )
        if #available(macOS 26.0, *) {
            content
                .background(Color.black.opacity(0.36), in: shape)
                .glassEffect(.regular.tint(Color.black.opacity(0.28)).interactive(), in: shape)
                .overlay(shape.strokeBorder(rim, lineWidth: 0.9))
        } else {
            content
                .background(.ultraThinMaterial, in: shape)
                .background(Color.black.opacity(0.32), in: shape)
                .overlay(shape.strokeBorder(rim, lineWidth: 0.9))
        }
    }
}

extension View {
    fileprivate func sculptedGlass<S: InsettableShape>(in shape: S, highlighted: Bool = false) -> some View {
        modifier(SculptedGlassModifier(shape: shape, highlighted: highlighted))
    }
}

// MARK: - Organic Living Cell Nucleus

private struct LivingNucleusView: View {
    let color: Color
    let active: Bool
    @State private var breathe = false

    var body: some View {
        ZStack {
            Circle()
                .fill(
                    RadialGradient(
                        colors: [color.opacity(active ? 0.55 : 0.34), color.opacity(0.0)],
                        center: .center,
                        startRadius: 2,
                        endRadius: active ? 13 : 10
                    )
                )
                .frame(width: active ? 24 : 20, height: active ? 24 : 20)
                .scaleEffect(breathe ? 1.24 : 0.86)

            Circle()
                .fill(
                    RadialGradient(
                        colors: [Color.white.opacity(0.95), color],
                        center: UnitPoint(x: 0.32, y: 0.30),
                        startRadius: 0.5,
                        endRadius: 5.5
                    )
                )
                .frame(width: 8.5, height: 8.5)
                .shadow(color: color.opacity(0.9), radius: 4)
        }
        .frame(width: 20, height: 20)
        .onAppear {
            withAnimation(.easeInOut(duration: active ? 0.85 : 1.8).repeatForever(autoreverses: true)) {
                breathe = true
            }
        }
    }
}

// MARK: - Living Cell SwiftUI View

struct LivingCellView: View {
    @ObservedObject var model: AirtapHUDModel
    @State private var hovering = false

    private var nucleusColor: Color {
        if model.runActive { return Color(red: 1.0, green: 0.62, blue: 0.18) }
        if !model.connected { return Color.gray }
        if model.yoloMode && !model.dryRun { return Color(red: 0.98, green: 0.78, blue: 0.24) }
        return Color(red: 0.25, green: 0.92, blue: 0.56)
    }

    var body: some View {
        Group {
            if model.expanded {
                expandedCard
                    .transition(.asymmetric(
                        insertion: .scale(scale: 0.86, anchor: .top).combined(with: .opacity),
                        removal: .scale(scale: 0.90, anchor: .top).combined(with: .opacity)
                    ))
            } else {
                compactCapsule
                    .transition(.scale(scale: 0.92).combined(with: .opacity))
            }
        }
        .preferredColorScheme(.dark)
        .animation(.spring(response: 0.34, dampingFraction: 0.82), value: model.expanded)
        .animation(.spring(response: 0.28, dampingFraction: 0.84), value: model.runActive)
        .animation(.easeOut(duration: 0.16), value: hovering)
        .onHover { hovering = $0 }
    }

    private var compactCapsule: some View {
        HStack(spacing: 10) {
            LivingNucleusView(color: nucleusColor, active: model.runActive)

            if model.runActive {
                VStack(alignment: .leading, spacing: 1) {
                    Text(model.statusLine)
                        .font(.system(size: 12, weight: .semibold, design: .rounded))
                        .foregroundStyle(.white)
                        .lineLimit(1)
                    if !model.activeStepDetail.isEmpty {
                        Text(model.activeStepDetail)
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(.white.opacity(0.66))
                            .lineLimit(1)
                    }
                }
                .frame(maxWidth: 220, alignment: .leading)

                Button {
                    model.triggerStop()
                } label: {
                    HStack(spacing: 4) {
                        RoundedRectangle(cornerRadius: 2)
                            .fill(.white)
                            .frame(width: 6, height: 6)
                        Text("STOP")
                            .font(.system(size: 10.5, weight: .bold, design: .rounded))
                            .foregroundStyle(.white)
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 5)
                    .background(Color(red: 0.92, green: 0.22, blue: 0.22), in: Capsule())
                }
                .buttonStyle(.plain)
                .fixedSize()
            } else {
                Text("Airtap")
                    .font(.system(size: 13, weight: .semibold, design: .rounded))
                    .foregroundStyle(.white.opacity(0.96))
                    .tracking(-0.2)
                    .lineLimit(1)
                    .fixedSize()

                // Crisp single-line mode badge (NEVER wraps!)
                HStack(spacing: 3) {
                    if model.yoloMode && !model.dryRun {
                        Image(systemName: "bolt.fill")
                            .font(.system(size: 8.5, weight: .bold))
                    }
                    Text(model.modeLabel)
                        .font(.system(size: 10, weight: .bold, design: .rounded))
                        .tracking(0.35)
                }
                .foregroundStyle(
                    model.yoloMode && !model.dryRun
                        ? Color(red: 1.0, green: 0.82, blue: 0.30)
                        : (!model.dryRun ? Color(red: 0.42, green: 0.96, blue: 0.66) : .white.opacity(0.74))
                )
                .padding(.horizontal, 8)
                .padding(.vertical, 3.5)
                .background(
                    (model.yoloMode && !model.dryRun
                        ? Color(red: 1.0, green: 0.76, blue: 0.20).opacity(0.18)
                        : Color.white.opacity(0.10)),
                    in: Capsule()
                )
                .overlay(
                    Capsule().strokeBorder(
                        model.yoloMode && !model.dryRun
                            ? Color(red: 1.0, green: 0.80, blue: 0.28).opacity(0.35)
                            : Color.white.opacity(0.14),
                        lineWidth: 0.6
                    )
                )
                .fixedSize()

                if model.phoneCount > 0 {
                    HStack(spacing: 3.5) {
                        Image(systemName: "iphone")
                            .font(.system(size: 10.5, weight: .medium))
                        Text("\(model.phoneCount)")
                            .font(.system(size: 11, weight: .semibold, design: .monospaced))
                    }
                    .foregroundStyle(.white.opacity(0.76))
                    .fixedSize()
                }

                if hovering {
                    Image(systemName: "qrcode")
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(.white.opacity(0.82))
                        .transition(.opacity.combined(with: .scale(scale: 0.8)))
                }
            }
        }
        .padding(.leading, 11)
        .padding(.trailing, 14)
        .frame(height: model.runActive ? 44 : 38)
        .fixedSize(horizontal: true, vertical: true)
        .sculptedGlass(in: Capsule(), highlighted: hovering || model.runActive)
        .shadow(color: .black.opacity(0.38), radius: 22, y: 10)
        .contentShape(Capsule())
        .onTapGesture {
            model.expanded.toggle()
        }
    }

    private var expandedCard: some View {
        VStack(alignment: .leading, spacing: 14) {
            // Header
            HStack(spacing: 9) {
                LivingNucleusView(color: nucleusColor, active: model.runActive)
                VStack(alignment: .leading, spacing: 1.5) {
                    HStack(spacing: 6) {
                        Text("Airtap")
                            .font(.system(size: 14, weight: .semibold, design: .rounded))
                            .foregroundStyle(.white)
                        Text("· \(model.hostname)")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(.white.opacity(0.55))
                            .lineLimit(1)
                    }
                    Text(model.statusLine)
                        .font(.system(size: 11, weight: .regular))
                        .foregroundStyle(.white.opacity(0.68))
                        .lineLimit(1)
                }
                Spacer(minLength: 6)
                Button {
                    model.expanded = false
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(.white.opacity(0.75))
                        .frame(width: 24, height: 24)
                        .background(Color.white.opacity(0.11), in: Circle())
                }
                .buttonStyle(.plain)
            }

            // Crisp QR Code Frame
            if let qr = QRGenerator.makeImage(from: model.pairingURL) {
                VStack(spacing: 6) {
                    Image(nsImage: qr)
                        .interpolation(.none)
                        .resizable()
                        .frame(width: 156, height: 156)
                        .padding(10)
                        .background(Color.white, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
                        .shadow(color: .black.opacity(0.22), radius: 12, y: 4)
                    Text("iPhone kamerasıyla okut")
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundStyle(.white.opacity(0.55))
                }
                .frame(maxWidth: .infinity)
            }

            // 3-Way Segmented Mode Control
            HStack(spacing: 4) {
                modeChip("Dry", id: "dry", active: model.dryRun, accent: .white.opacity(0.24))
                modeChip("Live", id: "live", active: !model.dryRun && !model.yoloMode, accent: Color(red: 0.22, green: 0.80, blue: 0.48).opacity(0.36))
                modeChip("YOLO ⚡", id: "yolo", active: !model.dryRun && model.yoloMode, accent: Color(red: 0.98, green: 0.72, blue: 0.18).opacity(0.34))
            }
            .padding(3)
            .background(Color.white.opacity(0.08), in: Capsule())

            // Footer Actions
            HStack(spacing: 8) {
                Button {
                    model.copyPairingURL()
                } label: {
                    HStack(spacing: 5) {
                        Image(systemName: model.copiedFlash ? "checkmark" : "link")
                            .font(.system(size: 11, weight: .semibold))
                        Text(model.copiedFlash ? "Kopyalandı" : "Linki Kopyala")
                            .font(.system(size: 11.5, weight: .semibold))
                            .lineLimit(1)
                    }
                    .foregroundStyle(.white.opacity(0.92))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 8)
                    .background(Color.white.opacity(0.11), in: Capsule())
                }
                .buttonStyle(.plain)

                Button {
                    model.triggerStop()
                } label: {
                    HStack(spacing: 4) {
                        RoundedRectangle(cornerRadius: 2)
                            .fill(.white)
                            .frame(width: 6, height: 6)
                        Text("STOP")
                            .font(.system(size: 11.5, weight: .bold, design: .rounded))
                    }
                    .foregroundStyle(.white)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 8)
                    .background(Color(red: 0.90, green: 0.22, blue: 0.22), in: Capsule())
                }
                .buttonStyle(.plain)
                .fixedSize()
            }
        }
        .padding(16)
        .frame(width: 280)
        .sculptedGlass(in: RoundedRectangle(cornerRadius: 28, style: .continuous), highlighted: true)
        .shadow(color: .black.opacity(0.45), radius: 32, y: 14)
    }

    private func modeChip(_ title: String, id: String, active: Bool, accent: Color) -> some View {
        let disabled = id != "dry" && !model.allowLiveMode
        return Button {
            model.setMode(id)
        } label: {
            Text(title)
                .font(.system(size: 11, weight: .semibold, design: .rounded))
                .foregroundStyle(active ? .white : .white.opacity(0.64))
                .lineLimit(1)
                .frame(maxWidth: .infinity)
                .padding(.vertical, 6)
                .background(active ? accent : Color.clear, in: Capsule())
                .opacity(disabled ? 0.35 : 1.0)
        }
        .buttonStyle(.plain)
        .disabled(disabled)
    }
}

// MARK: - Non-Activating Floating Panel + Menu Bar Controller

final class LivingCellPanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

@MainActor
final class AirtapHUDAppDelegate: NSObject, NSApplicationDelegate {
    private var model: AirtapHUDModel!
    private var panel: LivingCellPanel!
    private var cursorPanel: AgentCursorPanel!
    private var statusItem: NSStatusItem!

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)

        let args = CommandLine.arguments
        let portStr = Self.argValue("--port", in: args) ?? ProcessInfo.processInfo.environment["AIRTAP_PORT"] ?? "8942"
        let token = Self.argValue("--token", in: args) ?? ProcessInfo.processInfo.environment["AIRTAP_TOKEN"] ?? ""
        let port = Int(portStr) ?? 8942

        model = AirtapHUDModel(port: port, token: token)
        setupMenuBar()
        setupFloatingPanel()
        setupCursorOverlay()
        model.start()
    }

    func applicationWillTerminate(_ notification: Notification) {
        model?.shutdown()
    }

    private static func argValue(_ flag: String, in args: [String]) -> String? {
        guard let idx = args.firstIndex(of: flag), idx + 1 < args.count else { return nil }
        return args[idx + 1]
    }

    private func setupMenuBar() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let btn = statusItem.button {
            btn.image = NSImage(systemSymbolName: "waveform.circle.fill", accessibilityDescription: "Airtap")
        }

        let menu = NSMenu()
        let toggleItem = NSMenuItem(title: "Canlı Hücreyi Göster / Gizle", action: #selector(togglePanel), keyEquivalent: "")
        toggleItem.target = self
        menu.addItem(toggleItem)

        let qrItem = NSMenuItem(title: "QR Kodu Aç / Kapat", action: #selector(toggleQR), keyEquivalent: "")
        qrItem.target = self
        menu.addItem(qrItem)

        let copyItem = NSMenuItem(title: "Telefon Bağlantısını Kopyala", action: #selector(copyURL), keyEquivalent: "")
        copyItem.target = self
        menu.addItem(copyItem)

        menu.addItem(.separator())

        let stopItem = NSMenuItem(title: "Acil Durdur (STOP)", action: #selector(stopAction), keyEquivalent: "")
        stopItem.target = self
        menu.addItem(stopItem)

        let quitItem = NSMenuItem(title: "Airtap HUD'u Kapat", action: #selector(quitApp), keyEquivalent: "q")
        quitItem.target = self
        menu.addItem(quitItem)

        statusItem.menu = menu
    }

    private func setupFloatingPanel() {
        let contentView = LivingCellView(model: model)
            .padding(28)
            .fixedSize()
        let hosting = NSHostingController(rootView: contentView)
        hosting.sizingOptions = [.preferredContentSize]

        let rect = NSRect(x: 0, y: 0, width: 340, height: 100)
        panel = LivingCellPanel(
            contentRect: rect,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.contentViewController = hosting
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.level = .floating
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        panel.isMovableByWindowBackground = true
        panel.hidesOnDeactivate = false
        // The cell shows the pairing QR, whose link carries the token: never in a capture the phone stream,
        // the planner's frames or a screen recording could carry. The phone scans it off the physical screen.
        panel.sharingType = .none

        // Anchor gracefully centered right below the top menu bar / notch
        if let screen = NSScreen.main {
            let vf = screen.visibleFrame
            let fitted = hosting.view.fittingSize
            let x = vf.midX - fitted.width / 2
            let y = vf.maxY - fitted.height + 16
            panel.setFrameOrigin(NSPoint(x: x, y: y))
        }
        panel.orderFrontRegardless()
    }

    /// Click-through overlay on the main display. Excluded from screen capture so neither the
    /// planner's screenshots nor the phone stream ever contain it (the phone draws its own),
    /// unless AIRTAP_CURSOR_CAPTURE=1 is set for recording a demo.
    private func setupCursorOverlay() {
        let frame = NSScreen.screens.first?.frame ?? .zero
        cursorPanel = AgentCursorPanel(
            contentRect: frame,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        let hosting = NSHostingView(rootView: AgentCursorOverlayView(engine: model.cursor))
        hosting.frame = NSRect(origin: .zero, size: frame.size)
        cursorPanel.contentView = hosting
        cursorPanel.isOpaque = false
        cursorPanel.backgroundColor = .clear
        cursorPanel.hasShadow = false
        cursorPanel.ignoresMouseEvents = true
        cursorPanel.level = .screenSaver
        // AIRTAP_CURSOR_CAPTURE=1 makes the cursor visible to screen recordings (demo videos).
        let capturable = ProcessInfo.processInfo.environment["AIRTAP_CURSOR_CAPTURE"] == "1"
        cursorPanel.sharingType = capturable ? .readOnly : .none
        cursorPanel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        cursorPanel.hidesOnDeactivate = false
        cursorPanel.setFrame(frame, display: false)
        cursorPanel.orderFrontRegardless()

        NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, let screen = NSScreen.screens.first else { return }
                self.cursorPanel.setFrame(screen.frame, display: true)
            }
        }
    }

    @objc private func togglePanel() {
        if panel.isVisible {
            panel.orderOut(nil)
        } else {
            panel.orderFrontRegardless()
        }
    }

    @objc private func toggleQR() {
        panel.orderFrontRegardless()
        model.expanded.toggle()
    }

    @objc private func copyURL() {
        model.copyPairingURL()
    }

    @objc private func stopAction() {
        model.triggerStop()
    }

    @objc private func quitApp() {
        NSApp.terminate(nil)
    }
}

// MARK: - Entry Point

MainActor.assumeIsolated {
    let app = NSApplication.shared
    let delegate = AirtapHUDAppDelegate()
    app.delegate = delegate
    // NSApplication holds its delegate weakly: keep it alive for the whole run, whatever -O does to locals.
    withExtendedLifetime(delegate) {
        app.run()
    }
}

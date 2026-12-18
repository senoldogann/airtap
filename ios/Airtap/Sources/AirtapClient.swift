import Foundation
import Network
import SwiftUI
import UIKit

// MARK: - Canonical Models

struct TouchTarget: Equatable {
    let xNorm: Double
    let yNorm: Double
    let screenX: Int
    let screenY: Int
    let resolvedAxId: String?
    let resolvedLabel: String?
}

/// One planner model the Mac offers (`hello.planner_choices`).
struct PlannerOption: Identifiable, Equatable {
    let id: String
    let label: String
    let detail: String

    static func list(from raw: Any?) -> [PlannerOption]? {
        guard let items = raw as? [[String: Any]] else { return nil }
        return items.compactMap { item in
            guard let id = item["id"] as? String, let label = item["label"] as? String else { return nil }
            return PlannerOption(id: id, label: label, detail: (item["detail"] as? String) ?? "")
        }
    }
}

struct StepItem: Identifiable, Equatable {
    let id: String
    var status: String
    var detail: String
    var ms: Int
}

struct ApprovalItem: Identifiable, Equatable {
    var id: String { approvalId }
    let approvalId: String
    let title: String
    let detail: String
    let timeoutS: Int
    let screenshotB64: String?
    let screenshotMime: String
}

// MARK: - Airtap Native WebSocket Client

@MainActor
final class AirtapClient: ObservableObject {
    @Published var pairingURLString: String = ""
    @Published var isPaired: Bool = false
    @Published var connected: Bool = false
    @Published var authError: Bool = false
    @Published var hostname: String = "Mac"
    @Published var screenW: Int = 1710
    @Published var screenH: Int = 1112
    @Published var dryRun: Bool = true
    @Published var yoloMode: Bool = false
    @Published var allowLiveMode: Bool = false
    @Published var demoMode: Bool = false
    @Published var liveVoiceAvailable: Bool = false
    @Published var runActive: Bool = false
    @Published var statusRibbon: String = ""
    @Published var showRibbon: Bool = false
    @Published var fps: Int = 0
    @Published var liveFrame: UIImage?
    @Published var pinnedTouch: TouchTarget?
    @Published var agentCursor: AgentCursorMotion?
    private var agentCursorHide: Task<Void, Never>?
    @Published var steps: [StepItem] = []
    @Published var approval: ApprovalItem?
    @Published var approvalRemain: Int = 45
    @Published var d2Ms: Int?
    @Published var cachePct: Int?
    @Published var totalCostUsd: Double = 0
    @Published var plannerOptions: [PlannerOption] = []
    @Published var plannerChoice: String?
    @Published var plannerModel: String = ""

    var onAssistantAudio: ((String) -> Void)?
    var onAssistantText: ((String) -> Void)?
    var onAssistantInterrupted: (() -> Void)?

    private var baseURL: URL?
    private var token: String = ""
    private var session: URLSession
    private var ctrlWS: URLSessionWebSocketTask?
    private var streamWS: URLSessionWebSocketTask?
    private var pingTimer: Timer?
    private var approvalTimer: Timer?
    private var ribbonTask: Task<Void, Never>?
    private var lastCtrlActivity = Date()
    private var lastStreamActivity = Date()
    private var frameCount = 0
    private var fpsWindowStart = Date()
    private var stopped = false
    private var pendingFrameBytes: Data?
    private var isDecodingFrame = false
    private let pathMonitor = NWPathMonitor()
    private var lastNetworkStatus: NWPath.Status = .requiresConnection
    private var pathMonitorStarted = false

    private static let savedURLKey = "airtap_ios_pairing_url"

    var activeMode: String {
        if dryRun { return "dry" }
        return yoloMode ? "yolo" : "live"
    }

    var modeLabel: String {
        if demoMode { return "Demo" }
        if dryRun { return "Dry" }
        return yoloMode ? "YOLO" : "Live"
    }

    init() {
        let cfg = URLSessionConfiguration.default
        cfg.waitsForConnectivity = true
        cfg.timeoutIntervalForRequest = 15
        self.session = URLSession(configuration: cfg)

        if let saved = UserDefaults.standard.string(forKey: Self.savedURLKey), !saved.isEmpty {
            _ = pair(with: saved, autoConnect: false)
        }
        ApprovalNotifier.shared.register()
        ApprovalNotifier.shared.onDecisionSent = { [weak self] approvalId, _ in
            Task { @MainActor [weak self] in
                if self?.approval?.approvalId == approvalId {
                    self?.clearApproval()
                }
            }
        }
        startNetworkMonitor()
    }

    private func startNetworkMonitor() {
        guard !pathMonitorStarted else { return }
        pathMonitorStarted = true
        pathMonitor.pathUpdateHandler = { [weak self] path in
            let status = path.status
            Task { @MainActor [weak self] in
                guard let self else { return }
                let prev = self.lastNetworkStatus
                self.lastNetworkStatus = status
                if status == .satisfied && prev != .satisfied && self.isPaired && !self.stopped {
                    self.reconnectAll(force: true)
                }
            }
        }
        pathMonitor.start(queue: DispatchQueue(label: "dev.airtap.netmon", qos: .utility))
    }

    @discardableResult
    func pair(with rawString: String, autoConnect: Bool = true) -> Bool {
        let trimmed = rawString.trimmingCharacters(in: .whitespacesAndNewlines)
        guard
            let url = URL(string: trimmed),
            let comps = URLComponents(url: url, resolvingAgainstBaseURL: false),
            let scheme = comps.scheme?.lowercased(),
            (scheme == "http" || scheme == "https"),
            let host = comps.host, !host.isEmpty
        else {
            return false
        }

        let tokenVal = comps.queryItems?.first(where: { $0.name == "token" })?.value ?? ""
        guard !tokenVal.isEmpty else { return false }

        var baseComps = URLComponents()
        baseComps.scheme = scheme
        baseComps.host = host
        baseComps.port = comps.port
        guard let cleanBase = baseComps.url else { return false }

        self.baseURL = cleanBase
        self.token = tokenVal
        self.pairingURLString = trimmed
        self.isPaired = true
        self.authError = false
        UserDefaults.standard.set(trimmed, forKey: Self.savedURLKey)
        ApprovalNotifier.shared.configure(baseURL: cleanBase, token: tokenVal)

        if autoConnect {
            reconnectAll(force: true)
        }
        return true
    }

    func unpair() {
        disconnectAll()
        UserDefaults.standard.removeObject(forKey: Self.savedURLKey)
        ApprovalNotifier.shared.clearConfiguration()
        baseURL = nil
        token = ""
        pairingURLString = ""
        isPaired = false
        liveFrame = nil
        pinnedTouch = nil
        steps.removeAll()
        approval = nil
    }

    func startIfPaired() {
        guard isPaired else { return }
        stopped = false
        connectControl(force: false)
        connectStream(force: false)
        startWatchdog()
    }

    func resumeFromBackground() {
        guard isPaired else { return }
        stopped = false
        let ctrlStale = Date().timeIntervalSince(lastCtrlActivity) > 8
        let streamStale = Date().timeIntervalSince(lastStreamActivity) > 12
        connectControl(force: ctrlStale)
        connectStream(force: streamStale)
        startWatchdog()
    }

    func reconnectAll(force: Bool) {
        guard isPaired else { return }
        stopped = false
        connectControl(force: force)
        connectStream(force: force)
        startWatchdog()
    }

    func disconnectAll() {
        stopped = true
        pingTimer?.invalidate()
        pingTimer = nil
        approvalTimer?.invalidate()
        approvalTimer = nil
        ctrlWS?.cancel(with: .normalClosure, reason: nil)
        ctrlWS = nil
        streamWS?.cancel(with: .normalClosure, reason: nil)
        streamWS = nil
        connected = false
        fps = 0
        runActive = false
        clearApproval()
    }

    private func wsURL(path: String) -> URL? {
        guard let baseURL, var comps = URLComponents(url: baseURL, resolvingAgainstBaseURL: false) else { return nil }
        comps.scheme = (comps.scheme == "https") ? "wss" : "ws"
        comps.path = path
        comps.queryItems = [URLQueryItem(name: "token", value: token)]
        return comps.url
    }

    private func startWatchdog() {
        pingTimer?.invalidate()
        pingTimer = Timer.scheduledTimer(withTimeInterval: 5.0, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self, !self.stopped, self.isPaired else { return }
                let now = Date()
                if self.ctrlWS != nil {
                    if now.timeIntervalSince(self.lastCtrlActivity) > 12.0 {
                        self.connectControl(force: true)
                    } else {
                        self.sendControl(type: "ping", payload: [:])
                    }
                } else {
                    self.connectControl(force: false)
                }

                if self.streamWS != nil {
                    if now.timeIntervalSince(self.lastStreamActivity) > 20.0 {
                        self.connectStream(force: true)
                    } else {
                        self.streamWS?.send(.string("ping")) { _ in }
                    }
                } else {
                    self.connectStream(force: false)
                }
            }
        }
    }

    // MARK: - Control Socket

    private func connectControl(force: Bool) {
        guard !stopped, isPaired, let url = wsURL(path: "/ws/control") else { return }
        if !force, let existing = ctrlWS, existing.state == .running { return }
        ctrlWS?.cancel(with: .normalClosure, reason: nil)
        connected = false
        let task = session.webSocketTask(with: url)
        task.maximumMessageSize = 8 * 1024 * 1024
        ctrlWS = task
        lastCtrlActivity = Date()
        task.resume()
        receiveControl(for: task)
    }

    private func receiveControl(for task: URLSessionWebSocketTask) {
        task.receive { [weak self] result in
            Task { @MainActor in
                guard let self, self.ctrlWS === task else { return }
                switch result {
                case .success(let msg):
                    self.lastCtrlActivity = Date()
                    if !self.connected { self.connected = true }
                    switch msg {
                    case .string(let txt):
                        self.handleControlMessage(txt)
                    case .data(let data):
                        if let txt = String(data: data, encoding: .utf8) {
                            self.handleControlMessage(txt)
                        }
                    @unknown default:
                        break
                    }
                    self.receiveControl(for: task)
                case .failure:
                    self.connected = false
                    self.ctrlWS = nil
                    if Self.isAuthRejection(task) {
                        self.authError = true
                        self.flashRibbon("Oturum sona erdi · Yeni QR okut", persist: true)
                        return
                    }
                    if !self.stopped {
                        try? await Task.sleep(for: .milliseconds(900))
                        self.connectControl(force: false)
                    }
                }
            }
        }
    }

    private func handleControlMessage(_ text: String) {
        guard
            let data = text.data(using: .utf8),
            let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
            let type = root["type"] as? String
        else { return }
        if type == "pong" { return }
        let p = (root["payload"] as? [String: Any]) ?? [:]

        switch type {
        case "hello":
            connected = true
            authError = false
            hostname = ((p["hostname"] as? String) ?? "Mac").components(separatedBy: ".").first ?? "Mac"
            screenW = (p["screen_w"] as? Int) ?? screenW
            screenH = (p["screen_h"] as? Int) ?? screenH
            dryRun = (p["dry_run"] as? Bool) ?? dryRun
            yoloMode = (p["yolo_mode"] as? Bool) ?? yoloMode
            allowLiveMode = (p["allow_live_mode"] as? Bool) ?? allowLiveMode
            demoMode = (p["demo_mode"] as? Bool) ?? demoMode
            liveVoiceAvailable = (p["live_voice_available"] as? Bool) ?? liveVoiceAvailable
            plannerOptions = PlannerOption.list(from: p["planner_choices"]) ?? plannerOptions
            applyPlanner(p)
            if let pending = p["pending_approvals"] as? [[String: Any]], let first = pending.first {
                setApprovalFromDict(first)
            } else {
                clearApproval()
                runActive = false
            }
        case "agent_cursor":
            if let next = AgentCursorMotion.next(
                after: agentCursor,
                payload: p,
                screenW: Double(screenW),
                screenH: Double(screenH),
                now: Date()
            ) {
                agentCursor = next
                scheduleAgentCursorHide(after: 7.0)
            }
        case "touch_resolved":
            let rx = (p["x_norm"] as? Double) ?? 0.5
            let ry = (p["y_norm"] as? Double) ?? 0.5
            if let current = pinnedTouch, abs(current.xNorm - rx) > 0.002 || abs(current.yNorm - ry) > 0.002 {
                break  // reply to an older tap
            }
            pinnedTouch = TouchTarget(
                xNorm: (p["x_norm"] as? Double) ?? 0.5,
                yNorm: (p["y_norm"] as? Double) ?? 0.5,
                screenX: (p["screen_x"] as? Int) ?? 0,
                screenY: (p["screen_y"] as? Int) ?? 0,
                resolvedAxId: p["resolved_ax_id"] as? String,
                resolvedLabel: p["resolved_label"] as? String
            )
        case "telemetry":
            let phase = (p["phase"] as? String) ?? ""
            if phase == "reflex" || phase == "checkpoint" {
                d2Ms = p["latency_ms"] as? Int
            }
            if phase == "plan" || phase == "cache" {
                if let pct = p["cache_hit_pct"] as? Double {
                    cachePct = Int(pct.rounded())
                }
            }
            if let c = p["cost_usd"] as? Double {
                totalCostUsd += c
            }
        case "run_accepted":
            runActive = true
            flashRibbon(String(((p["goal"] as? String) ?? "Planlanıyor...").prefix(56)), persist: true)
        case "plan_started":
            runActive = true
            if let rawSteps = p["steps"] as? [[String: Any]] {
                for s in rawSteps {
                    let id = (s["id"] as? String) ?? UUID().uuidString
                    let op = (s["op"] as? String) ?? "step"
                    let lbl = (s["label"] as? String) ?? op
                    upsertStep(id: id, status: "pending", detail: "\(op): \(lbl)", ms: 0)
                }
            }
            let summary = (p["summary"] as? String) ?? (p["goal"] as? String) ?? "Çalışıyor..."
            flashRibbon(summary, persist: true)
        case "step_update":
            let id = (p["step_id"] as? String) ?? ""
            let st = (p["status"] as? String) ?? "pending"
            let detail = (p["detail"] as? String) ?? st
            let ms = (p["duration_ms"] as? Int) ?? 0
            upsertStep(id: id, status: st, detail: detail, ms: ms)
            flashRibbon(detail, persist: runActive || st == "paused")
        case "approval_required":
            setApprovalFromDict(p)
            if let item = approval {
                ApprovalNotifier.shared.scheduleApprovalNotification(for: item)
            }
            UINotificationFeedbackGenerator().notificationOccurred(.warning)
        case "assistant_interrupted":
            onAssistantInterrupted?()
        case "planner_changed":
            applyPlanner(p)
            if let id = plannerChoice, let opt = plannerOptions.first(where: { $0.id == id }) {
                flashRibbon("Model: \(opt.label)", persist: false)
            }
        case "user_heard":
            if let txt = p["text"] as? String, !txt.isEmpty {
                flashRibbon("Sen: \(txt)", persist: false)
            }
        case "assistant_say":
            let hasServerAudio: Bool
            if let audio = p["audio_b64"] as? String, !audio.isEmpty {
                hasServerAudio = true
                onAssistantAudio?(audio)
            } else {
                hasServerAudio = false
            }
            if let txt = p["text"] as? String, !txt.isEmpty {
                flashRibbon(txt, persist: false)
                if !hasServerAudio {
                    onAssistantText?(txt)
                }
            }
        case "voice_state":
            if let st = p["state"] as? String, st == "error", let detail = p["detail"] as? String, !detail.isEmpty {
                flashRibbon(detail, persist: false)
                UINotificationFeedbackGenerator().notificationOccurred(.error)
            }
        case "run_finished":
            runActive = false
            clearApproval()
            pinnedTouch = nil
            scheduleAgentCursorHide(after: 1.2)
            let ms = (p["total_ms"] as? Int) ?? 0
            let st = (p["status"] as? String) ?? "completed"
            let label: String
            switch st {
            case "aborted": label = "Durduruldu"
            case "denied": label = "İptal edildi"
            case "failed": label = (p["error"] as? String).map { "Hata: \($0)" } ?? "Başarısız"
            case "dry_run_done": label = "Dry-Run Tamamlandı"
            case "needs_input": label = "Yanıtını bekliyor"
            default: label = "Tamamlandı"
            }
            flashRibbon("\(label) · \(ms)ms", persist: st == "failed")
        default:
            break
        }
    }

    private func scheduleAgentCursorHide(after seconds: Double) {
        agentCursorHide?.cancel()
        agentCursorHide = Task { @MainActor [weak self] in
            try? await Task.sleep(for: .seconds(seconds))
            guard !Task.isCancelled else { return }
            self?.agentCursor = nil
        }
    }

    // MARK: - Stream Socket

    private func connectStream(force: Bool) {
        guard !stopped, isPaired, let url = wsURL(path: "/ws/stream") else { return }
        if !force, let existing = streamWS, existing.state == .running { return }
        streamWS?.cancel(with: .normalClosure, reason: nil)
        let task = session.webSocketTask(with: url)
        task.maximumMessageSize = 8 * 1024 * 1024
        streamWS = task
        lastStreamActivity = Date()
        task.resume()
        receiveStream(for: task)
    }

    private func drainFrameDecode(for task: URLSessionWebSocketTask) {
        guard !isDecodingFrame else { return }
        isDecodingFrame = true
        Task { @MainActor [weak self] in
            guard let self else { return }
            defer {
                self.isDecodingFrame = false
                if self.pendingFrameBytes != nil && !self.stopped {
                    self.drainFrameDecode(for: task)
                }
            }
            while let frameBytes = self.pendingFrameBytes, !self.stopped {
                self.pendingFrameBytes = nil
                // Hardware JPEG decode & display decompression completely OFF MainActor (buttery 120Hz ProMotion!)
                let decoded: UIImage? = await Task.detached(priority: .userInitiated) {
                    guard let raw = UIImage(data: frameBytes) else { return nil }
                    return raw.preparingForDisplay() ?? raw
                }.value
                if let img = decoded {
                    self.liveFrame = img
                    self.frameCount += 1
                    let now = Date()
                    let dt = now.timeIntervalSince(self.fpsWindowStart)
                    if dt >= 1.0 {
                        self.fps = Int((Double(self.frameCount) / dt).rounded())
                        self.frameCount = 0
                        self.fpsWindowStart = now
                    }
                }
            }
        }
    }

    private func receiveStream(for task: URLSessionWebSocketTask) {
        task.receive { [weak self] result in
            Task { @MainActor in
                guard let self, self.streamWS === task else { return }
                switch result {
                case .success(let msg):
                    self.lastStreamActivity = Date()
                    switch msg {
                    case .data(let frameBytes):
                        // Ack every frame so the server's in-flight window never stalls,
                        // then coalesce: only the latest frame is decoded.
                        task.send(.string("ack")) { _ in }
                        self.pendingFrameBytes = frameBytes
                        self.drainFrameDecode(for: task)
                    case .string:
                        break
                    @unknown default:
                        break
                    }
                    self.receiveStream(for: task)
                case .failure:
                    self.fps = 0
                    self.streamWS = nil
                    if Self.isAuthRejection(task) { return }
                    if !self.stopped {
                        try? await Task.sleep(for: .milliseconds(900))
                        self.connectStream(force: false)
                    }
                }
            }
        }
    }

    /// The server closes with 4401/4403 before accepting, which uvicorn turns into an HTTP 403
    /// handshake rejection; check both so a rotated token stops the reconnect loop.
    private static func isAuthRejection(_ task: URLSessionWebSocketTask) -> Bool {
        let code = task.closeCode.rawValue
        if code == 4401 || code == 4403 { return true }
        let status = (task.response as? HTTPURLResponse)?.statusCode ?? 0
        return status == 401 || status == 403
    }

    // MARK: - Outbound Commands

    func sendControl(type: String, payload: [String: Any]) {
        guard let ctrlWS else { return }
        let env: [String: Any] = ["type": type, "payload": payload]
        guard
            let data = try? JSONSerialization.data(withJSONObject: env),
            let str = String(data: data, encoding: .utf8)
        else { return }
        ctrlWS.send(.string(str)) { _ in }
    }

    func sendCommand(_ goal: String, source: String = "text", touchOverride: TouchTarget? = nil) {
        let t = touchOverride ?? pinnedTouch
        let trimmed = goal.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty || t != nil else { return }
        var payload: [String: Any] = ["goal": trimmed, "source": source]
        if let t {
            var td: [String: Any] = [
                "x_norm": t.xNorm,
                "y_norm": t.yNorm,
                "screen_x": t.screenX,
                "screen_y": t.screenY,
            ]
            if let aid = t.resolvedAxId { td["resolved_ax_id"] = aid }
            if let lbl = t.resolvedLabel, lbl != Self.resolvingPlaceholder { td["resolved_label"] = lbl }
            payload["touch"] = td
        }
        sendControl(type: "command", payload: payload)
    }

    func previewTouch(xNorm: Double, yNorm: Double) {
        let cx = max(0, min(1, xNorm))
        let cy = max(0, min(1, yNorm))
        pinnedTouch = TouchTarget(
            xNorm: cx,
            yNorm: cy,
            screenX: Int((cx * Double(screenW)).rounded()),
            screenY: Int((cy * Double(screenH)).rounded()),
            resolvedAxId: nil,
            resolvedLabel: Self.resolvingPlaceholder
        )
        UIImpactFeedbackGenerator(style: .light).impactOccurred()
        sendControl(type: "touch_preview", payload: ["x_norm": cx, "y_norm": cy])
    }

    static let resolvingPlaceholder = "Çözümleniyor..."

    func clearTouch() {
        pinnedTouch = nil
        sendControl(type: "touch_clear", payload: [:])
    }

    func triggerStop() {
        UIImpactFeedbackGenerator(style: .heavy).impactOccurred()
        onAssistantInterrupted?()
        sendControl(type: "stop", payload: ["reason": "ios_native_stop"])
        clearApproval()
        if let baseURL, var comps = URLComponents(url: baseURL, resolvingAgainstBaseURL: false) {
            comps.path = "/api/stop"
            comps.queryItems = [URLQueryItem(name: "token", value: token)]
            if let stopURL = comps.url {
                var req = URLRequest(url: stopURL)
                req.httpMethod = "POST"
                session.dataTask(with: req).resume()
            }
        }
    }

    private func applyPlanner(_ p: [String: Any]) {
        plannerChoice = p["planner_choice"] as? String
        plannerModel = (p["planner_model"] as? String) ?? plannerModel
    }

    func setPlanner(_ id: String) {
        guard id != plannerChoice else { return }
        UISelectionFeedbackGenerator().selectionChanged()
        sendControl(type: "set_planner", payload: ["choice": id])
    }

    func setMode(_ mode: String) {
        if mode != "dry" && !allowLiveMode { return }
        sendControl(type: "set_mode", payload: ["dry_run": mode == "dry", "yolo": mode == "yolo"])
    }

    func respondApproval(_ approved: Bool) {
        guard let approval else { return }
        UIImpactFeedbackGenerator(style: approved ? .medium : .rigid).impactOccurred()
        sendControl(type: "approval_response", payload: ["approval_id": approval.approvalId, "approved": approved])
        clearApproval()
    }

    func sendDirectText(_ text: String, enter: Bool = true) {
        sendControl(type: "type_direct", payload: ["text": text, "enter": enter])
    }

    func sendDirectKey(_ key: String) {
        sendControl(type: "key_direct", payload: ["key": key])
    }

    func sendVoiceStart() {
        sendControl(type: "voice_start", payload: [:])
    }

    func sendAudioPCM(_ base64: String, sampleRate: Int = 16000) {
        sendControl(type: "audio_chunk", payload: ["pcm_b64": base64, "sample_rate": sampleRate])
    }

    func sendAudioEnd() {
        sendControl(type: "audio_end", payload: [:])
    }

    // MARK: - Helpers

    private func upsertStep(id: String, status: String, detail: String, ms: Int) {
        if let idx = steps.firstIndex(where: { $0.id == id }) {
            steps[idx].status = status
            if !detail.isEmpty { steps[idx].detail = detail }
            if ms > 0 { steps[idx].ms = ms }
        } else {
            steps.insert(StepItem(id: id, status: status, detail: detail, ms: ms), at: 0)
            if steps.count > 60 { steps.removeLast(steps.count - 60) }
        }
    }

    private func setApprovalFromDict(_ p: [String: Any]) {
        let item = ApprovalItem(
            approvalId: (p["approval_id"] as? String) ?? "",
            title: (p["title"] as? String) ?? "Kritik Aksiyon",
            detail: (p["detail"] as? String) ?? "",
            timeoutS: (p["timeout_s"] as? Int) ?? 45,
            screenshotB64: p["screenshot_b64"] as? String,
            screenshotMime: (p["screenshot_mime"] as? String) ?? "image/jpeg"
        )
        approval = item
        approvalRemain = max(1, item.timeoutS)
        approvalTimer?.invalidate()
        approvalTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                if self.approvalRemain > 0 { self.approvalRemain -= 1 }
            }
        }
    }

    private func clearApproval() {
        if let approvalId = approval?.approvalId, !approvalId.isEmpty {
            ApprovalNotifier.shared.cancelApprovalNotification(approvalId: approvalId)
        }
        approval = nil
        approvalTimer?.invalidate()
        approvalTimer = nil
    }

    func flashRibbon(_ text: String, persist: Bool) {
        statusRibbon = text
        showRibbon = true
        ribbonTask?.cancel()
        if !persist && !runActive {
            ribbonTask = Task {
                try? await Task.sleep(for: .seconds(4.2))
                if !Task.isCancelled && !runActive {
                    showRibbon = false
                }
            }
        }
    }
}

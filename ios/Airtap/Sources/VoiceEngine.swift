import AVFoundation
import Foundation

// MARK: - Non-isolated real-time audio core
//
// All AVAudioEngine work runs on one private serial queue; nothing here touches the
// main actor, so CoreAudio threads never trip Swift 6 isolation checks.
//
// Echo: the engine's input node runs with Apple voice processing (hardware AEC + noise
// suppression). Without it the assistant's reply leaks from the speaker back into the
// mic, Gemini hears itself, fires "interrupted" and cuts its own sentence off.

private final class AudioCore: @unchecked Sendable {
    private let queue = DispatchQueue(label: "dev.airtap.audio.serial", qos: .userInteractive)
    private let engine = AVAudioEngine()
    private let playerNode = AVAudioPlayerNode()
    private let playbackFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 24000, channels: 1, interleaved: false)!

    private var playerAttached = false
    private var voiceProcessingEnabled = false
    private var tapInstalled = false
    private var isMicActive = false
    private var pendingBuffers = 0
    private var idleGeneration = 0

    // Anti-alias low-pass (biquad, ~7 kHz) + phase-continuous linear resampler to 16 kHz.
    private var lpB0: Float = 1, lpB1: Float = 0, lpB2: Float = 0, lpA1: Float = 0, lpA2: Float = 0
    private var lpZ1: Float = 0, lpZ2: Float = 0
    private var lpRate: Double = 0
    private var resamplePhase: Double = 0.0
    private var lastSample: Float = 0.0
    private var outSamples: [Int16] = []
    private var outSumSq: Double = 0.0

    private var noiseFloor: Float = 0.008
    private var lastSpeechTime = CFAbsoluteTimeGetCurrent() - 10
    private var lastMeterEmit = CFAbsoluteTimeGetCurrent() - 10

    var onChunk: (@Sendable (String) -> Void)?
    var onMeter: (@Sendable (CGFloat, Bool) -> Void)?
    var onAudioEnd: (@Sendable () -> Void)?
    var onError: (@Sendable (String) -> Void)?

    private var observers: [NSObjectProtocol] = []

    init() {
        outSamples.reserveCapacity(640)
        let center = NotificationCenter.default
        observers.append(center.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: nil) { [weak self] note in
            self?.handleInterruption(note)
        })
        observers.append(center.addObserver(forName: AVAudioSession.routeChangeNotification, object: nil, queue: nil) { [weak self] note in
            self?.handleRouteChange(note)
        })
        observers.append(center.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: nil) { [weak self] _ in
            self?.handleConfigurationChange()
        })
    }

    deinit {
        observers.forEach { NotificationCenter.default.removeObserver($0) }
    }

    // MARK: - Session & graph (call on `queue`)

    private func configureAudioSessionLocked() throws {
        let session = AVAudioSession.sharedInstance()
        // .allowBluetoothA2DP is invalid with .voiceChat (OSStatus -50); HFP is the valid option.
        try session.setCategory(.playAndRecord, mode: .voiceChat, options: [.defaultToSpeaker, .allowBluetoothHFP])
        try? session.setPreferredIOBufferDuration(0.02)
        try session.setActive(true, options: [])
        let outputs = session.currentRoute.outputs.map(\.portType)
        let hasHeadset = outputs.contains {
            $0 == .bluetoothHFP || $0 == .bluetoothA2DP || $0 == .bluetoothLE || $0 == .headphones || $0 == .usbAudio
        }
        if !hasHeadset {
            try? session.overrideOutputAudioPort(.speaker)
        }
    }

    /// Builds the graph with voice processing; the engine must be stopped.
    private func prepareGraphLocked() throws {
        if !voiceProcessingEnabled {
            try engine.inputNode.setVoiceProcessingEnabled(true)
            voiceProcessingEnabled = true
        }
        if !playerAttached {
            engine.attach(playerNode)
            engine.connect(playerNode, to: engine.mainMixerNode, format: playbackFormat)
            playerAttached = true
        }
    }

    private func startEngineLocked(withMicTap: Bool) throws {
        engine.stop()
        try configureAudioSessionLocked()
        try prepareGraphLocked()
        if withMicTap {
            installMicTapLocked()
        }
        engine.prepare()
        try engine.start()
        if !playerNode.isPlaying {
            playerNode.play()
        }
    }

    private func installMicTapLocked() {
        if tapInstalled {
            engine.inputNode.removeTap(onBus: 0)
            tapInstalled = false
        }
        resamplePhase = 0.0
        lastSample = 0.0
        lpZ1 = 0
        lpZ2 = 0
        outSamples.removeAll(keepingCapacity: true)
        outSumSq = 0.0
        // format: nil = the voice-processed hardware format, whatever the route is.
        engine.inputNode.installTap(onBus: 0, bufferSize: 1024, format: nil) { [weak self] buffer, _ in
            self?.captureSamplesOnAudioThread(buffer)
        }
        tapInstalled = true
    }

    private func removeMicTapLocked() {
        if tapInstalled {
            engine.inputNode.removeTap(onBus: 0)
            tapInstalled = false
        }
    }

    /// When neither mic nor playback needs the engine, stop it and release the session so the
    /// orange mic indicator goes away and the app can suspend in the background.
    private func scheduleIdleStopLocked() {
        guard !isMicActive, pendingBuffers == 0 else { return }
        idleGeneration += 1
        let generation = idleGeneration
        queue.asyncAfter(deadline: .now() + 1.2) { [weak self] in
            guard let self, generation == self.idleGeneration, !self.isMicActive, self.pendingBuffers == 0 else { return }
            self.playerNode.stop()
            self.engine.stop()
            try? AVAudioSession.sharedInstance().setActive(false, options: [.notifyOthersOnDeactivation])
        }
    }

    // MARK: - Capture (CoreAudio thread -> queue)

    private func captureSamplesOnAudioThread(_ buffer: AVAudioPCMBuffer) {
        let n = Int(buffer.frameLength)
        guard n > 0 else { return }
        let sr = buffer.format.sampleRate
        guard sr > 0 else { return }

        var mono = [Float](repeating: 0, count: n)
        if let fCh = buffer.floatChannelData {
            let ptr = fCh[0]
            if buffer.format.isInterleaved && buffer.format.channelCount > 1 {
                let stride = Int(buffer.format.channelCount)
                for i in 0..<n { mono[i] = ptr[i * stride] }
            } else {
                for i in 0..<n { mono[i] = ptr[i] }
            }
        } else if let iCh = buffer.int16ChannelData {
            let ptr = iCh[0]
            let stride = buffer.format.isInterleaved ? max(1, Int(buffer.format.channelCount)) : 1
            for i in 0..<n { mono[i] = Float(ptr[i * stride]) / 32768.0 }
        } else {
            return
        }

        queue.async { [weak self] in
            self?.resampleAndEmitLocked(samples: mono, sampleRate: sr)
        }
    }

    /// RBJ biquad low-pass at 7 kHz, Q = 0.707 (keeps 8-24 kHz from folding into speech).
    private func updateLowPassLocked(sampleRate: Double) {
        guard sampleRate != lpRate else { return }
        lpRate = sampleRate
        guard sampleRate > 17_000 else {
            lpB0 = 1; lpB1 = 0; lpB2 = 0; lpA1 = 0; lpA2 = 0
            return
        }
        let w0 = 2.0 * Double.pi * 7_000.0 / sampleRate
        let alpha = sin(w0) / (2.0 * 0.7071)
        let cosw = cos(w0)
        let a0 = 1.0 + alpha
        lpB0 = Float(((1.0 - cosw) / 2.0) / a0)
        lpB1 = Float((1.0 - cosw) / a0)
        lpB2 = lpB0
        lpA1 = Float((-2.0 * cosw) / a0)
        lpA2 = Float((1.0 - alpha) / a0)
    }

    private func resampleAndEmitLocked(samples raw: [Float], sampleRate: Double) {
        guard isMicActive, !raw.isEmpty else { return }
        updateLowPassLocked(sampleRate: sampleRate)
        var samples = raw
        for i in 0..<samples.count {
            let x = samples[i]
            let y = lpB0 * x + lpZ1
            lpZ1 = lpB1 * x - lpA1 * y + lpZ2
            lpZ2 = lpB2 * x - lpA2 * y
            samples[i] = y
        }

        let step = sampleRate / 16000.0
        let n = samples.count
        var phase = resamplePhase
        while phase < Double(n) {
            let idx = Int(phase)
            let frac = Float(phase - Double(idx))
            let s0: Float = (idx == 0) ? lastSample : samples[idx - 1]
            let s1: Float = samples[min(idx, n - 1)]
            let interp = max(-1.0, min(1.0, s0 + (s1 - s0) * frac))

            outSumSq += Double(interp * interp)
            let intVal: Int16 = interp < 0
                ? Int16(max(-32768.0, Double(interp) * 32768.0))
                : Int16(min(32767.0, Double(interp) * 32767.0))
            outSamples.append(intVal.littleEndian)

            if outSamples.count >= 640 {
                emitChunkLocked()
            }
            phase += step
        }
        lastSample = samples[n - 1]
        resamplePhase = phase - Double(n)
    }

    private func emitChunkLocked() {
        guard !outSamples.isEmpty else { return }
        let rms = Float(sqrt(outSumSq / Double(outSamples.count)))
        let chunkData = outSamples.withUnsafeBytes { Data($0) }
        outSamples.removeAll(keepingCapacity: true)
        outSumSq = 0.0
        onChunk?(chunkData.base64EncodedString())
        updateMeterLocked(rms: rms)
    }

    private func updateMeterLocked(rms: Float) {
        let now = CFAbsoluteTimeGetCurrent()
        if rms < noiseFloor * 2.2 {
            noiseFloor = min(0.025, noiseFloor * 0.96 + rms * 0.04)
        }
        let active = rms >= max(0.015, noiseFloor * 2.4)
        if active { lastSpeechTime = now }
        let showRing = active || (now - lastSpeechTime) < 0.34

        if (now - lastMeterEmit) >= 0.066 {
            lastMeterEmit = now
            let lvl = CGFloat(showRing ? min(1.0, rms * 5.2) : min(0.18, rms * 2.0))
            onMeter?(lvl, showRing)
        }
    }

    // MARK: - Public controls

    func startMic(completion: @escaping @Sendable (Bool, String?) -> Void) {
        queue.async { [weak self] in
            guard let self else { return }
            do {
                self.idleGeneration += 1  // cancel a pending idle stop
                self.isMicActive = true
                try self.startEngineLocked(withMicTap: true)
                completion(true, nil)
            } catch {
                self.isMicActive = false
                self.removeMicTapLocked()
                completion(false, error.localizedDescription)
            }
        }
    }

    func stopMic() {
        queue.async { [weak self] in
            guard let self else { return }
            let wasActive = self.isMicActive
            self.isMicActive = false
            self.removeMicTapLocked()
            // Flush the partial (< 40 ms) tail so the last syllable is not lost.
            if wasActive && self.outSamples.count >= 160 {
                self.emitChunkLocked()
            }
            self.outSamples.removeAll(keepingCapacity: true)
            self.outSumSq = 0.0
            if wasActive {
                self.onAudioEnd?()
            }
            self.onMeter?(0, false)
            self.scheduleIdleStopLocked()
        }
    }

    func playPcm24k(base64: String) {
        queue.async { [weak self] in
            guard let self, let raw = Data(base64Encoded: base64), raw.count >= 2 else { return }
            self.idleGeneration += 1
            if !self.engine.isRunning {
                do {
                    try self.startEngineLocked(withMicTap: self.isMicActive)
                } catch {
                    self.onError?("Ses çalınamadı: \(error.localizedDescription)")
                    return
                }
            }

            let samples = raw.count / 2
            guard let buf = AVAudioPCMBuffer(pcmFormat: self.playbackFormat, frameCapacity: AVAudioFrameCount(samples)) else { return }
            buf.frameLength = AVAudioFrameCount(samples)
            guard let dst = buf.floatChannelData?[0] else { return }
            raw.withUnsafeBytes { rawBuf in
                let src = rawBuf.bindMemory(to: Int16.self)
                for i in 0..<samples {
                    dst[i] = Float(Int16(littleEndian: src[i])) / 32768.0
                }
            }

            if !self.playerNode.isPlaying {
                self.playerNode.play()
            }
            self.pendingBuffers += 1
            self.playerNode.scheduleBuffer(buf) { [weak self] in
                self?.queue.async {
                    guard let self else { return }
                    self.pendingBuffers = max(0, self.pendingBuffers - 1)
                    self.scheduleIdleStopLocked()
                }
            }
        }
    }

    func flushPlayback() {
        queue.async { [weak self] in
            guard let self, self.playerAttached else { return }
            self.playerNode.stop()
            self.pendingBuffers = 0
            if self.engine.isRunning {
                self.playerNode.play()
            }
            self.scheduleIdleStopLocked()
        }
    }

    // MARK: - Interruptions, routes, engine reconfiguration

    private func handleInterruption(_ note: Notification) {
        guard
            let info = note.userInfo,
            let rawType = info[AVAudioSessionInterruptionTypeKey] as? UInt,
            let type = AVAudioSession.InterruptionType(rawValue: rawType)
        else { return }

        queue.async { [weak self] in
            guard let self else { return }
            if type == .began {
                self.engine.pause()
            } else if type == .ended, self.isMicActive {
                do {
                    try self.startEngineLocked(withMicTap: true)
                } catch {
                    self.onError?(error.localizedDescription)
                }
            }
        }
    }

    private func handleRouteChange(_ note: Notification) {
        guard
            let info = note.userInfo,
            let rawReason = info[AVAudioSessionRouteChangeReasonKey] as? UInt,
            let reason = AVAudioSession.RouteChangeReason(rawValue: rawReason),
            (reason == .newDeviceAvailable || reason == .oldDeviceUnavailable)
        else { return }
        restartIfMicActive()
    }

    /// AVAudioEngine stops itself when the hardware format changes (AirPods, sample rate).
    private func handleConfigurationChange() {
        restartIfMicActive()
    }

    private func restartIfMicActive() {
        queue.async { [weak self] in
            guard let self, self.isMicActive else { return }
            do {
                try self.startEngineLocked(withMicTap: true)
            } catch {
                self.onError?(error.localizedDescription)
            }
        }
    }
}

// MARK: - On-device Spoken Result Formatter (PLAN.md Step C.11)

enum SpokenResultFormatter {
    static let storageKey = "airtap_tts_enabled"
    static let maxLength = 140
    private static let minSentenceCut = 24
    private static let turkishChars = CharacterSet(charactersIn: "çğıöşüÇĞİÖŞÜ")
    private static let turkishWords: Set<String> = [
        "açılıyor", "kapatılıyor", "tamamlandı", "durduruldu",
        "onaylandı", "reddedildi", "kaydırılıyor",
        "aciliyor", "kapatiliyor", "tamamlandi", "onaylandi",
        "kaydiriliyor", "iptal", "hata", "hazır", "hazir",
        "tıklandı", "yazıldı",
    ]

    static func format(_ raw: String) -> String {
        guard !raw.isEmpty else { return "" }
        var text = raw
        // Strip fenced code blocks
        text = text.replacingOccurrences(of: "```[\\s\\S]*?```", with: " ", options: .regularExpression)
        // Keep label from markdown links [label](url)
        text = text.replacingOccurrences(
            of: "\\[([^\\]]+)\\]\\((?:https?://|mailto:)[^)]+\\)",
            with: "$1",
            options: [.regularExpression, .caseInsensitive]
        )
        // Strip bare URLs
        text = text.replacingOccurrences(
            of: "https?://[^\\s)\\]>]+",
            with: " ",
            options: [.regularExpression, .caseInsensitive]
        )
        // Strip inline backticks and markdown markers
        text = text.replacingOccurrences(of: "`([^`]*)`", with: "$1", options: .regularExpression)
        text = text.replacingOccurrences(of: "[*_~]+", with: "", options: .regularExpression)
        text = text.replacingOccurrences(of: "(^|\\n)\\s{0,3}(?:#{1,6}|>|[-+])\\s+", with: " ", options: .regularExpression)
        // Collapse whitespace
        text = text.replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)

        guard !text.isEmpty, text.rangeOfCharacter(from: .alphanumerics) != nil else {
            return ""
        }
        guard text.count > maxLength else {
            return text
        }

        let prefix = String(text.prefix(maxLength))
        if let sentenceRange = prefix.range(of: "[.!?](?=[^.!?]*$)", options: .regularExpression) {
            let cut = String(prefix[..<sentenceRange.upperBound]).trimmingCharacters(in: .whitespacesAndNewlines)
            if cut.count >= minSentenceCut {
                return cut
            }
        }
        if let lastSpace = prefix.lastIndex(of: " ") {
            let cut = String(prefix[..<lastSpace])
                .trimmingCharacters(in: CharacterSet(charactersIn: ",;:- "))
            if cut.count >= minSentenceCut {
                return cut
            }
        }
        return prefix.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func detectLanguage(_ text: String) -> String {
        if text.rangeOfCharacter(from: turkishChars) != nil {
            return "tr-TR"
        }
        let words = text.lowercased().components(separatedBy: CharacterSet.letters.inverted)
        for word in words where turkishWords.contains(word) {
            return "tr-TR"
        }
        return "en-US"
    }
}

// MARK: - MainActor SwiftUI wrapper

@MainActor
final class VoiceEngine: ObservableObject {
    @Published var listening: Bool = false
    @Published var speechDetected: Bool = false
    @Published var micLevel: CGFloat = 0
    @Published var permissionDenied: Bool = false
    @Published var lastError: String?
    @Published var ttsEnabled: Bool = UserDefaults.standard.bool(forKey: SpokenResultFormatter.storageKey) {
        didSet {
            UserDefaults.standard.set(ttsEnabled, forKey: SpokenResultFormatter.storageKey)
            if !ttsEnabled {
                stopSpeaking()
            }
        }
    }

    var onVoiceStart: (() -> Void)?
    var onAudioChunk: ((String) -> Void)?
    var onAudioEnd: (() -> Void)?

    private let core = AudioCore()
    private let synthesizer = AVSpeechSynthesizer()
    private var starting = false
    /// True while the finger is on the mic button (push-to-talk).
    private var holding = false
    /// Keeps recording this long after release so the last syllable is not cut off.
    private let releaseTail: Duration = .milliseconds(150)

    init() {
        core.onChunk = { [weak self] b64 in
            Task { @MainActor [weak self] in
                self?.onAudioChunk?(b64)
            }
        }
        core.onMeter = { [weak self] lvl, active in
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.micLevel = lvl
                if self.speechDetected != active {
                    self.speechDetected = active
                }
            }
        }
        core.onAudioEnd = { [weak self] in
            Task { @MainActor [weak self] in
                self?.onAudioEnd?()
            }
        }
        core.onError = { [weak self] msg in
            Task { @MainActor [weak self] in
                self?.lastError = msg
            }
        }
    }

    /// Finger down on the mic: one utterance starts. Release ends it and the Mac runs the transcript.
    func beginHold() {
        stopSpeaking()
        holding = true
        Task { await startMic() }
    }

    /// Finger up. A short tail keeps capturing; pressing again within it continues the same utterance.
    func endHold() {
        holding = false
        guard listening || starting else { return }
        Task { [releaseTail] in
            try? await Task.sleep(for: releaseTail)
            if !self.holding { self.stopMic() }
        }
    }

    func startMic() async {
        stopSpeaking()
        guard !starting, !listening else { return }

        switch AVAudioApplication.shared.recordPermission {
        case .granted:
            break
        case .denied:
            permissionDenied = true
            return
        case .undetermined:
            // The prompt takes over the touch, so this press only asks; the next press records.
            // The async API resumes on our actor; the callback variant fires on a background
            // thread and crashed Swift 6's main-actor check on the first permission prompt.
            permissionDenied = !(await AVAudioApplication.requestRecordPermission())
            return
        @unknown default:
            permissionDenied = true
            return
        }
        permissionDenied = false
        lastError = nil

        starting = true
        defer { starting = false }
        // Opens the utterance on the Mac (and its transcription session) while the engine spins up.
        onVoiceStart?()

        let (ok, errMsg): (Bool, String?) = await withCheckedContinuation { cont in
            core.startMic { ok, msg in
                cont.resume(returning: (ok, msg))
            }
        }
        guard ok else {
            listening = false
            lastError = errMsg ?? "Mikrofon başlatılamadı"
            onAudioEnd?()  // balance the voice_start already sent
            return
        }
        listening = true
        if !holding {
            // Released while the engine was starting: end the utterance right away.
            stopMic()
        }
    }

    func stopMic() {
        listening = false
        speechDetected = false
        micLevel = 0
        core.stopMic()
    }

    func speakResult(_ raw: String) {
        guard ttsEnabled, !listening, !holding else { return }
        let formatted = SpokenResultFormatter.format(raw)
        guard !formatted.isEmpty else { return }
        if synthesizer.isSpeaking {
            synthesizer.stopSpeaking(at: .immediate)
        }
        let utterance = AVSpeechUtterance(string: formatted)
        utterance.voice = AVSpeechSynthesisVoice(language: SpokenResultFormatter.detectLanguage(formatted))
        utterance.rate = min(AVSpeechUtteranceMaximumSpeechRate, AVSpeechUtteranceDefaultSpeechRate * 1.05)
        synthesizer.speak(utterance)
    }

    func stopSpeaking() {
        if synthesizer.isSpeaking {
            synthesizer.stopSpeaking(at: .immediate)
        }
    }

    func playPcm24k(base64: String) {
        core.playPcm24k(base64: base64)
    }

    func flushPlayback() {
        stopSpeaking()
        core.flushPlayback()
    }
}

/// Non-publishing holder so ContentView owns VoiceEngine via @StateObject WITHOUT subscribing to 15Hz micLevel updates!
@MainActor
final class VoiceHolder: ObservableObject {
    let engine = VoiceEngine()
}

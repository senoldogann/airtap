import SwiftUI
import UIKit

// MARK: - Isolated Voice Orb (prevents ContentView & Live Mac Frame from re-rendering at 15Hz!)

private struct VoiceOrbButton: View {
    @ObservedObject var voice: VoiceEngine
    var diameter: CGFloat = 58
    var onDenied: () -> Void
    var onStatus: (String) -> Void
    @State private var pressed = false

    var body: some View {
        ZStack {
            if voice.speechDetected {
                Circle()
                    .strokeBorder(Color.white.opacity(0.72), lineWidth: 2)
                    .frame(width: diameter + 10, height: diameter + 10)
                    .scaleEffect(1.0 + voice.micLevel * 0.24)
            }
            Image(systemName: voice.listening ? "mic.fill" : "mic")
                .font(.system(size: diameter * 0.36, weight: .semibold))
                .foregroundStyle(.white)
                .frame(width: diameter, height: diameter)
                .liquidGlass(
                    in: Circle(),
                    tint: voice.speechDetected
                        ? Color.green.opacity(0.54)
                        : (voice.listening ? Color.white.opacity(0.22) : Color.black.opacity(0.32))
                )
                .scaleEffect((pressed ? 1.12 : 1.0) + voice.micLevel * 0.13)
                .contentShape(Circle())
                // Push-to-talk: finger down starts the utterance, finger up sends it.
                .gesture(
                    DragGesture(minimumDistance: 0)
                        .onChanged { _ in
                            guard !pressed else { return }
                            pressed = true
                            UIImpactFeedbackGenerator(style: .medium).impactOccurred()
                            voice.beginHold()
                        }
                        .onEnded { _ in
                            pressed = false
                            UIImpactFeedbackGenerator(style: .light).impactOccurred()
                            voice.endHold()
                        }
                )
                .accessibilityLabel("Konuşmak için basılı tut")
                .accessibilityAddTraits(.isButton)
        }
        .animation(.easeOut(duration: 0.08), value: voice.micLevel)
        .onChange(of: voice.permissionDenied) { _, denied in
            if denied { onDenied() }
        }
        .onChange(of: voice.listening) { _, on in
            onStatus(on ? "Dinliyorum — bırakınca gönderilir" : "Gönderildi")
        }
        .onChange(of: voice.lastError) { _, err in
            if let err, !err.isEmpty { onStatus("Ses hatası: \(err)") }
        }
    }
}

// MARK: - Main ContentView

struct ContentView: View {
    @Environment(\.scenePhase) private var scenePhase
    @StateObject private var air = AirtapClient()
    @StateObject private var voiceHolder = VoiceHolder()

    private var voice: VoiceEngine { voiceHolder.engine }

    @State private var showScanner = false
    @State private var showControlSheet = false
    @State private var showMicAlert = false
    @State private var landInputOpen = false
    @State private var sheetTab = 0
    @State private var directKeyMode = false
    @State private var inputText = ""
    @State private var manualURL = ""
    @State private var pairError = ""
    @State private var zoomScale: CGFloat = 1.0
    @State private var lastZoom: CGFloat = 1.0
    @AppStorage(SpokenResultFormatter.storageKey) private var ttsEnabled = false
    @FocusState private var inputFocused: Bool

    var body: some View {
        GeometryReader { rootGeo in
            let isLandscape = rootGeo.size.width > rootGeo.size.height && rootGeo.size.height < 520

            ZStack {
                LinearGradient(
                    colors: [
                        Color(red: 0.12, green: 0.115, blue: 0.105),
                        Color(red: 0.065, green: 0.062, blue: 0.058),
                    ],
                    startPoint: .top,
                    endPoint: .bottom
                )
                .ignoresSafeArea()

                if !air.isPaired {
                    pairingScreen
                } else if isLandscape {
                    landscapeCinemaStage
                } else {
                    portraitControlStage
                }

                if let appr = air.approval {
                    approvalOverlay(appr)
                }
            }
        }
        .preferredColorScheme(.dark)
        .onAppear {
            wireVoice()
            air.startIfPaired()
            UIApplication.shared.isIdleTimerDisabled = air.isPaired
        }
        .onDisappear {
            UIApplication.shared.isIdleTimerDisabled = false
        }
        .onChange(of: air.isPaired) { _, paired in
            UIApplication.shared.isIdleTimerDisabled = paired
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active {
                air.resumeFromBackground()
                UIApplication.shared.isIdleTimerDisabled = air.isPaired
            } else if phase == .background {
                UIApplication.shared.isIdleTimerDisabled = false
            }
        }
        .alert("Mikrofon İzni Gerekli", isPresented: $showMicAlert) {
            Button("Ayarları Aç") {
                if let url = URL(string: UIApplication.openSettingsURLString) {
                    UIApplication.shared.open(url)
                }
            }
            Button("Vazgeç", role: .cancel) {}
        } message: {
            Text("Mac'i sesle kontrol etmek için Ayarlar → Airtap bölümünden mikrofon iznini aç.")
        }
        .sheet(isPresented: $showScanner) {
            qrScannerSheet
        }
        .onChange(of: ttsEnabled) { _, enabled in
            voice.ttsEnabled = enabled
        }
        .sheet(isPresented: $showControlSheet) {
            controlSheet
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
    }

    private func wireVoice() {
        let eng = voiceHolder.engine
        eng.ttsEnabled = ttsEnabled
        eng.onVoiceStart = { [weak air] in
            air?.sendVoiceStart()
        }
        eng.onAudioChunk = { [weak air] b64 in
            air?.sendAudioPCM(b64, sampleRate: 16000)
        }
        eng.onAudioEnd = { [weak air] in
            air?.sendAudioEnd()
        }
        air.onAssistantAudio = { [weak eng] b64 in
            eng?.playPcm24k(base64: b64)
        }
        air.onAssistantText = { [weak eng] txt in
            eng?.speakResult(txt)
        }
        air.onAssistantInterrupted = { [weak eng] in
            eng?.flushPlayback()
        }
    }

    // MARK: - First-Run Pairing Screen

    private var pairingScreen: some View {
        VStack(spacing: 22) {
            Spacer()

            VStack(spacing: 10) {
                ZStack {
                    Circle()
                        .fill(Color.white.opacity(0.08))
                        .frame(width: 68, height: 68)
                    Image(systemName: "waveform.circle.fill")
                        .font(.system(size: 38))
                        .foregroundStyle(.white)
                }
                Text("Airtap")
                    .font(.system(size: 32, weight: .bold, design: .rounded))
                    .foregroundStyle(.white)
                Text("Mac ekranını sesin ve dokunuşunla kontrol et.")
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(.white.opacity(0.66))
                    .multilineTextAlignment(.center)
            }

            ZStack {
                QRScannerView { scanned in
                    if air.pair(with: scanned) {
                        pairError = ""
                        UINotificationFeedbackGenerator().notificationOccurred(.success)
                        return true
                    }
                    pairError = "Geçersiz Airtap QR kodu."
                    return false
                }
                .clipShape(RoundedRectangle(cornerRadius: 28, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 28, style: .continuous)
                        .strokeBorder(Color.white.opacity(0.28), lineWidth: 1)
                )

                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .strokeBorder(Color.white.opacity(0.75), style: StrokeStyle(lineWidth: 2, dash: [14, 10]))
                    .frame(width: 170, height: 170)
                    .allowsHitTesting(false)
            }
            .frame(width: 256, height: 256)
            .shadow(color: .black.opacity(0.45), radius: 24, y: 10)

            Text("Mac'teki Canlı Hücre veya terminal QR kodunu okut")
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(.white.opacity(0.62))

            HStack(spacing: 8) {
                TextField("veya Airtap linkini yapıştır...", text: $manualURL)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .font(.system(size: 14))
                    .foregroundStyle(.white)

                Button {
                    if !air.pair(with: manualURL) {
                        pairError = "Geçerli bir token=... linki gir."
                    } else {
                        pairError = ""
                        manualURL = ""
                    }
                } label: {
                    Image(systemName: "arrow.right")
                        .font(.system(size: 13, weight: .bold))
                        .foregroundStyle(.black)
                        .frame(width: 34, height: 34)
                        .background(.white, in: Circle())
                }
            }
            .padding(.leading, 16)
            .padding(.trailing, 6)
            .frame(height: 46)
            .liquidGlass(in: Capsule())
            .padding(.horizontal, 24)

            if !pairError.isEmpty {
                Text(pairError)
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(.red.opacity(0.9))
            }

            Spacer()
        }
    }

    // MARK: - Portrait Mode

    private var portraitControlStage: some View {
        VStack(spacing: 10) {
            if !inputFocused {
                topBar
                    .padding(.horizontal, 14)
                    .padding(.top, 4)
            }

            liveScreenStage
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .padding(.horizontal, 10)

            if air.showRibbon && !air.statusRibbon.isEmpty {
                Text(air.statusRibbon)
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(.white.opacity(0.90))
                    .lineLimit(1)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 5)
                    .liquidGlass(in: Capsule())
                    .transition(.opacity.combined(with: .scale(scale: 0.94)))
            }

            bottomDock
                .padding(.horizontal, 14)
                .padding(.bottom, 6)
        }
        .animation(.spring(response: 0.30, dampingFraction: 0.84), value: inputFocused)
        .animation(.easeOut(duration: 0.2), value: air.showRibbon)
    }

    // MARK: - Cinema Landscape Mode (~88% Live Mac Screen + Right Liquid Glass Rail)

    private var landscapeCinemaStage: some View {
        HStack(spacing: 10) {
            ZStack(alignment: .topLeading) {
                liveScreenStage

                // Tucked tiny top-left mode + fps badge
                HStack(spacing: 6) {
                    Circle()
                        .fill(air.runActive ? Color.orange : (air.connected ? Color.green : Color.gray))
                        .frame(width: 7, height: 7)
                    Text(air.modeLabel)
                        .font(.system(size: 11, weight: .bold, design: .rounded))
                        .foregroundStyle(air.activeMode == "yolo" ? Color.yellow : .white)
                    Text("\(air.fps)fps")
                        .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(.white.opacity(0.7))
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 5)
                .liquidGlass(in: Capsule())
                .padding(8)

                if landInputOpen {
                    VStack {
                        Spacer()
                        composerBar
                            .padding(.horizontal, 14)
                            .padding(.bottom, 10)
                    }
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)

            // Right Vertical Liquid Glass Rail
            VStack(spacing: 10) {
                VStack(spacing: 8) {
                    railButton(icon: "keyboard") {
                        landInputOpen.toggle()
                        if landInputOpen { inputFocused = true }
                    }
                    railButton(icon: zoomScale > 1.05 ? "minus.magnifyingglass" : "plus.magnifyingglass") {
                        withAnimation(.spring(response: 0.28, dampingFraction: 0.8)) {
                            zoomScale = zoomScale > 1.05 ? 1.0 : 1.85
                            lastZoom = zoomScale
                        }
                    }
                    railButton(icon: "slider.horizontal.3") {
                        sheetTab = 0
                        showControlSheet = true
                    }
                }

                Spacer()

                VoiceOrbButton(voice: voice, diameter: 50, onDenied: {
                    showMicAlert = true
                }, onStatus: { msg in
                    air.flashRibbon(msg, persist: false)
                })

                Spacer()

                Button {
                    air.triggerStop()
                } label: {
                    RoundedRectangle(cornerRadius: 3)
                        .fill(.white)
                        .frame(width: 12, height: 12)
                        .frame(width: 42, height: 42)
                        .liquidGlass(
                            in: Circle(),
                            tint: air.runActive ? Color.red.opacity(0.72) : Color.black.opacity(0.32)
                        )
                }
            }
            .padding(.vertical, 8)
            .padding(.trailing, 8)
        }
        .padding(.leading, 8)
    }

    private func railButton(icon: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 15, weight: .medium))
                .foregroundStyle(.white)
                .frame(width: 42, height: 42)
                .liquidGlass(in: Circle())
        }
    }

    // MARK: - Top Bar

    private var topBar: some View {
        HStack(spacing: 10) {
            Button {
                sheetTab = 0
                showControlSheet = true
            } label: {
                HStack(spacing: 8) {
                    Circle()
                        .fill(air.runActive ? Color.orange : (air.connected ? Color.green : Color.gray))
                        .frame(width: 8, height: 8)
                        .shadow(color: (air.runActive ? Color.orange : Color.green).opacity(0.7), radius: 4)

                    Text(air.hostname)
                        .font(.system(size: 13.5, weight: .semibold, design: .rounded))
                        .foregroundStyle(.white)
                        .lineLimit(1)

                    Text(air.modeLabel)
                        .font(.system(size: 10.5, weight: .bold, design: .rounded))
                        .foregroundStyle(air.activeMode == "yolo" ? Color.yellow : .white.opacity(0.82))
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2.5)
                        .background(
                            air.activeMode == "yolo" ? Color.orange.opacity(0.24) : Color.white.opacity(0.12),
                            in: Capsule()
                        )
                        .fixedSize()

                    Text("\(air.fps)fps")
                        .font(.system(size: 11, weight: .medium, design: .monospaced))
                        .foregroundStyle(.white.opacity(0.65))
                        .fixedSize()
                }
                .padding(.horizontal, 13)
                .frame(height: 38)
                .liquidGlass(in: Capsule())
            }
            .buttonStyle(.plain)

            Spacer(minLength: 4)

            HStack(spacing: 0) {
                Button {
                    withAnimation(.spring(response: 0.28, dampingFraction: 0.8)) {
                        zoomScale = zoomScale > 1.05 ? 1.0 : 1.85
                        lastZoom = zoomScale
                    }
                } label: {
                    Image(systemName: zoomScale > 1.05 ? "minus.magnifyingglass" : "plus.magnifyingglass")
                        .font(.system(size: 14, weight: .medium))
                        .foregroundStyle(.white)
                        .frame(width: 38, height: 38)
                }

                Divider().frame(height: 18).background(Color.white.opacity(0.2))

                Button {
                    showScanner = true
                } label: {
                    Image(systemName: "qrcode.viewfinder")
                        .font(.system(size: 14, weight: .medium))
                        .foregroundStyle(.white)
                        .frame(width: 38, height: 38)
                }

                Divider().frame(height: 18).background(Color.white.opacity(0.2))

                Button {
                    sheetTab = 0
                    showControlSheet = true
                } label: {
                    Image(systemName: "slider.horizontal.3")
                        .font(.system(size: 14, weight: .medium))
                        .foregroundStyle(.white)
                        .frame(width: 38, height: 38)
                }
            }
            .liquidGlass(in: Capsule())
        }
    }

    // MARK: - Live Mac Screen Stage

    private var liveScreenStage: some View {
        GeometryReader { outer in
            ZStack {
                if let img = air.liveFrame {
                    let imgAspect = img.size.width / max(1, img.size.height)
                    let boxAspect = outer.size.width / max(1, outer.size.height)
                    let fitW = imgAspect > boxAspect ? outer.size.width : outer.size.height * imgAspect
                    let fitH = imgAspect > boxAspect ? outer.size.width / imgAspect : outer.size.height
                    let renderW = fitW * zoomScale
                    let renderH = fitH * zoomScale

                    ScrollView([.horizontal, .vertical], showsIndicators: false) {
                        Image(uiImage: img)
                            .resizable()
                            .aspectRatio(contentMode: .fit)
                            .frame(width: renderW, height: renderH)
                            .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
                            .overlay(
                                RoundedRectangle(cornerRadius: 20, style: .continuous)
                                    .strokeBorder(Color.white.opacity(0.20), lineWidth: 0.8)
                            )
                            .shadow(color: .black.opacity(0.50), radius: 24, y: 12)
                            .contentShape(Rectangle())
                            .gesture(
                                SpatialTapGesture(count: 2)
                                    .onEnded { _ in
                                        if zoomScale > 1.05 {
                                            withAnimation(.spring(response: 0.25, dampingFraction: 0.82)) {
                                                zoomScale = 1.0
                                                lastZoom = 1.0
                                            }
                                        }
                                    }
                                    .exclusively(
                                        before: SpatialTapGesture(count: 1)
                                            .onEnded { val in
                                                let w = max(1, renderW)
                                                let h = max(1, renderH)
                                                air.previewTouch(xNorm: val.location.x / w, yNorm: val.location.y / h)
                                            }
                                    )
                            )
                            .simultaneousGesture(
                                MagnifyGesture()
                                    .onChanged { val in
                                        zoomScale = min(2.8, max(1.0, lastZoom * val.magnification))
                                    }
                                    .onEnded { _ in
                                        lastZoom = zoomScale
                                    }
                            )
                            .overlay(alignment: .topLeading) {
                                if let motion = air.agentCursor {
                                    AgentCursorOverlay(motion: motion, size: CGSize(width: renderW, height: renderH))
                                }
                            }
                            // Overlay strictly bound to exact image coordinate space (renderW x renderH) — 1:1 sub-pixel accuracy!
                            .overlay {
                                if let touch = air.pinnedTouch {
                                    let px = touch.xNorm * renderW
                                    let py = touch.yNorm * renderH
                                    let chipBelow = touch.yNorm < 0.22
                                    let chipHalfW: CGFloat = 104
                                    let clampedChipX = min(max(px, chipHalfW + 6), max(chipHalfW + 6, renderW - chipHalfW - 6))
                                    let chipOffsetX = clampedChipX - px

                                    ZStack {
                                        Circle()
                                            .strokeBorder(.white, lineWidth: 2)
                                            .background(Circle().fill(Color.white.opacity(0.18)))
                                            .frame(width: 40, height: 40)
                                            .shadow(color: .white.opacity(0.55), radius: 10)
                                        Circle()
                                            .fill(.white)
                                            .frame(width: 6, height: 6)

                                        HStack(spacing: 8) {
                                            Text(touch.resolvedLabel ?? "(\(touch.screenX),\(touch.screenY))")
                                                .font(.system(size: 11.5, weight: .medium))
                                                .foregroundStyle(.white)
                                                .lineLimit(1)
                                                .frame(maxWidth: 112)

                                            Button {
                                                let lbl = touch.resolvedLabel
                                                air.sendCommand(lbl.map { "Click \($0)" } ?? "Click here", source: "touch", touchOverride: touch)
                                            } label: {
                                                Text("Tıkla")
                                                    .font(.system(size: 11.5, weight: .bold))
                                                    .foregroundStyle(.black)
                                                    .padding(.horizontal, 10)
                                                    .padding(.vertical, 4.5)
                                                    .background(.white, in: Capsule())
                                            }

                                            Button {
                                                air.clearTouch()
                                            } label: {
                                                Image(systemName: "xmark")
                                                    .font(.system(size: 10, weight: .bold))
                                                    .foregroundStyle(.white.opacity(0.85))
                                                    .frame(width: 22, height: 22)
                                                    .background(Color.white.opacity(0.16), in: Circle())
                                            }
                                        }
                                        .padding(.leading, 11)
                                        .padding(.trailing, 5)
                                        .padding(.vertical, 5)
                                        .liquidGlass(in: Capsule(), tint: Color.black.opacity(0.62))
                                        .offset(x: chipOffsetX, y: chipBelow ? 44 : -44)
                                    }
                                    .position(x: px, y: py)
                                }
                            }
                            .frame(minWidth: outer.size.width, minHeight: outer.size.height)
                    }
                    .scrollDisabled(zoomScale <= 1.05)
                } else {
                    VStack(spacing: 12) {
                        ProgressView().tint(.white)
                        Text(air.authError ? "Oturum sona erdi · Yeni QR okut" : "Canlı Mac ekranına bağlanılıyor...")
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(.white.opacity(0.72))
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
        }
    }

    // MARK: - Composer & Bottom Dock

    private var composerBar: some View {
        HStack(spacing: 8) {
            Button {
                directKeyMode.toggle()
                inputFocused = true
            } label: {
                HStack(spacing: 4) {
                    Image(systemName: directKeyMode ? "keyboard" : "sparkles")
                        .font(.system(size: 11.5, weight: .semibold))
                    Text(directKeyMode ? "Mac" : "AI")
                        .font(.system(size: 11.5, weight: .semibold))
                }
                .foregroundStyle(directKeyMode ? Color.yellow : .white.opacity(0.92))
                .padding(.horizontal, 10)
                .frame(height: 32)
                .background(
                    directKeyMode ? Color.orange.opacity(0.24) : Color.white.opacity(0.12),
                    in: Capsule()
                )
            }

            TextField(
                directKeyMode ? "Mac'e doğrudan yaz..." : "Konuş, dokun veya komut yaz...",
                text: $inputText
            )
            .focused($inputFocused)
            .submitLabel(.send)
            .onSubmit { submitInput() }
            .font(.system(size: 15.5))
            .foregroundStyle(.white)

            if directKeyMode {
                Button {
                    air.sendDirectKey("Delete")
                } label: {
                    Image(systemName: "delete.left")
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(.white.opacity(0.85))
                        .frame(width: 30, height: 30)
                        .background(Color.white.opacity(0.12), in: Circle())
                }
            }

            Button {
                submitInput()
            } label: {
                Image(systemName: "arrow.up")
                    .font(.system(size: 14, weight: .bold))
                    .foregroundStyle(.black)
                    .frame(width: 34, height: 34)
                    .background(.white, in: Circle())
            }
        }
        .padding(.horizontal, 7)
        .frame(height: 48)
        .liquidGlass(in: Capsule())
    }

    private var bottomDock: some View {
        VStack(spacing: 12) {
            composerBar

            if !inputFocused {
                HStack {
                    Button {
                        if air.pinnedTouch != nil {
                            air.clearTouch()
                        } else {
                            sheetTab = 0
                            showControlSheet = true
                        }
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: air.pinnedTouch != nil ? "xmark" : "slider.horizontal.3")
                                .font(.system(size: 13, weight: .semibold))
                            Text(air.pinnedTouch != nil ? "Temizle" : "Kontrol")
                                .font(.system(size: 13.5, weight: .semibold))
                        }
                        .foregroundStyle(.white)
                        .padding(.horizontal, 16)
                        .frame(height: 44)
                        .liquidGlass(in: Capsule())
                    }

                    Spacer()

                    VoiceOrbButton(voice: voice, diameter: 58, onDenied: {
                        showMicAlert = true
                    }, onStatus: { msg in
                        air.flashRibbon(msg, persist: false)
                    })

                    Spacer()

                    Button {
                        air.triggerStop()
                    } label: {
                        HStack(spacing: 6) {
                            RoundedRectangle(cornerRadius: 2.5)
                                .fill(.white)
                                .frame(width: 9, height: 9)
                            Text("STOP")
                                .font(.system(size: 13.5, weight: .bold, design: .rounded))
                        }
                        .foregroundStyle(.white)
                        .padding(.horizontal, 16)
                        .frame(height: 44)
                        .liquidGlass(
                            in: Capsule(),
                            tint: air.runActive ? Color.red.opacity(0.68) : Color.black.opacity(0.28)
                        )
                    }
                }
            }
        }
    }

    private func submitInput() {
        let trimmed = inputText.trimmingCharacters(in: .whitespacesAndNewlines)
        if directKeyMode {
            if trimmed.isEmpty {
                air.sendDirectKey("Return")
            } else {
                air.sendDirectText(trimmed, enter: true)
            }
            inputText = ""
            return
        }
        guard !trimmed.isEmpty || air.pinnedTouch != nil else { return }
        air.sendCommand(trimmed, source: "text")
        inputText = ""
        inputFocused = false
        landInputOpen = false
    }

    // MARK: - Risk-2 Approval Overlay

    private func approvalOverlay(_ appr: ApprovalItem) -> some View {
        ZStack {
            Color.black.opacity(0.55).ignoresSafeArea()
            VStack(spacing: 14) {
                VStack(alignment: .leading, spacing: 10) {
                    HStack {
                        Text("Güvenlik Onayı · Risk 2")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(.white.opacity(0.7))
                        Spacer()
                        Text("\(air.approvalRemain)s")
                            .font(.system(size: 12, weight: .semibold, design: .monospaced))
                            .foregroundStyle(.white.opacity(0.75))
                    }
                    Text(appr.title)
                        .font(.system(size: 20, weight: .bold, design: .rounded))
                        .foregroundStyle(.white)
                    Text(appr.detail)
                        .font(.system(size: 14))
                        .foregroundStyle(.white.opacity(0.82))

                    SlideToConfirmView(title: "Onaylamak için kaydır") {
                        air.respondApproval(true)
                    }
                    .padding(.top, 8)
                }
                .padding(22)
                .liquidGlass(in: RoundedRectangle(cornerRadius: 30, style: .continuous), tint: Color.black.opacity(0.45))

                Button {
                    air.respondApproval(false)
                } label: {
                    Text("İptal")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(.white)
                        .frame(maxWidth: .infinity)
                        .frame(height: 50)
                        .liquidGlass(in: Capsule())
                }
            }
            .padding(24)
        }
    }

    // MARK: - QR Re-Pair Sheet

    private var qrScannerSheet: some View {
        NavigationStack {
            ZStack {
                QRScannerView { scanned in
                    guard air.pair(with: scanned) else { return false }
                    UINotificationFeedbackGenerator().notificationOccurred(.success)
                    showScanner = false
                    return true
                }
                .ignoresSafeArea()

                RoundedRectangle(cornerRadius: 22, style: .continuous)
                    .strokeBorder(.white, style: StrokeStyle(lineWidth: 2.5, dash: [16, 10]))
                    .frame(width: 220, height: 220)
                    .allowsHitTesting(false)
            }
            .navigationTitle("Mac QR Kodunu Okut")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Kapat") { showScanner = false }
                }
            }
        }
    }

    // MARK: - 2-Tab Control & Timeline Sheet

    private var controlSheet: some View {
        NavigationStack {
            VStack(spacing: 16) {
                Picker("Sekme", selection: $sheetTab) {
                    Text("Kontrol").tag(0)
                    Text("Akış (\(air.steps.count))").tag(1)
                }
                .pickerStyle(.segmented)
                .padding(.horizontal)

                if sheetTab == 0 {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 18) {
                            VStack(alignment: .leading, spacing: 8) {
                                Text("Çalışma Modu")
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(.secondary)
                                Picker("Mod", selection: Binding(
                                    get: { air.activeMode },
                                    set: { air.setMode($0) }
                                )) {
                                    Text("Dry").tag("dry")
                                    Text("Live").tag("live")
                                    Text("YOLO ⚡").tag("yolo")
                                }
                                .pickerStyle(.segmented)
                                .disabled(!air.allowLiveMode)
                            }

                            Toggle(isOn: $ttsEnabled) {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("Sesli Yanıt")
                                        .font(.system(size: 14, weight: .semibold))
                                    Text("Kısa sonucu cihazda seslendir (0 ms gecikme)")
                                        .font(.system(size: 12))
                                        .foregroundStyle(.secondary)
                                }
                            }
                            .tint(.green)
                            .padding(.horizontal, 14)
                            .padding(.vertical, 10)
                            .background(Color.white.opacity(0.09), in: RoundedRectangle(cornerRadius: 16, style: .continuous))

                            if !air.plannerOptions.isEmpty {
                                VStack(alignment: .leading, spacing: 8) {
                                    Text("Model")
                                        .font(.system(size: 12, weight: .semibold))
                                        .foregroundStyle(.secondary)
                                    VStack(spacing: 0) {
                                        ForEach(air.plannerOptions) { opt in
                                            Button {
                                                air.setPlanner(opt.id)
                                            } label: {
                                                HStack(spacing: 12) {
                                                    VStack(alignment: .leading, spacing: 2) {
                                                        Text(opt.label)
                                                            .font(.system(size: 15, weight: .semibold))
                                                        Text(opt.detail)
                                                            .font(.system(size: 12))
                                                            .foregroundStyle(.secondary)
                                                    }
                                                    Spacer()
                                                    if air.plannerChoice == opt.id {
                                                        Image(systemName: "checkmark")
                                                            .font(.system(size: 14, weight: .bold))
                                                    }
                                                }
                                                .foregroundStyle(.white)
                                                .padding(.horizontal, 14)
                                                .padding(.vertical, 11)
                                                .contentShape(Rectangle())
                                            }
                                            .accessibilityAddTraits(air.plannerChoice == opt.id ? .isSelected : [])
                                            if opt.id != air.plannerOptions.last?.id {
                                                Divider().overlay(Color.white.opacity(0.08))
                                            }
                                        }
                                    }
                                    .background(Color.white.opacity(0.09), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                                    if air.plannerChoice == nil, !air.plannerModel.isEmpty {
                                        Text("Şu an: \(air.plannerModel)")
                                            .font(.system(size: 12))
                                            .foregroundStyle(.secondary)
                                    }
                                }
                            }

                            VStack(alignment: .leading, spacing: 8) {
                                Text("Hızlı Aksiyonlar")
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(.secondary)
                                let tiles: [(String, String, String)] = [
                                    ("Oynat", "play.fill", "Oynat"),
                                    ("Tam Ekran", "arrow.up.left.and.arrow.down.right", "Tam ekran yap"),
                                    ("Yeni Sekme", "plus", "Yeni sekme aç"),
                                    ("Yenile", "arrow.clockwise", "Sayfayı yenile"),
                                    ("Kaydır", "arrow.down", "Aşağı kaydır"),
                                    ("Safari", "safari", "Safari'yi aç"),
                                ]
                                LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible()), GridItem(.flexible())], spacing: 10) {
                                    ForEach(tiles, id: \.0) { t in
                                        Button {
                                            air.sendCommand(t.2)
                                            showControlSheet = false
                                        } label: {
                                            VStack(spacing: 6) {
                                                Image(systemName: t.1)
                                                    .font(.system(size: 17, weight: .semibold))
                                                Text(t.0)
                                                    .font(.system(size: 12, weight: .medium))
                                            }
                                            .foregroundStyle(.white)
                                            .frame(maxWidth: .infinity)
                                            .frame(height: 68)
                                            .background(Color.white.opacity(0.09), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                                        }
                                    }
                                }
                            }

                            HStack(spacing: 10) {
                                Button {
                                    showControlSheet = false
                                    showScanner = true
                                } label: {
                                    Label("Yeni QR Okut", systemImage: "qrcode.viewfinder")
                                        .font(.system(size: 13.5, weight: .semibold))
                                        .frame(maxWidth: .infinity)
                                        .padding(.vertical, 12)
                                        .background(Color.white.opacity(0.12), in: Capsule())
                                }
                                .foregroundStyle(.white)

                                Button(role: .destructive) {
                                    showControlSheet = false
                                    voice.stopMic()
                                    air.unpair()
                                } label: {
                                    Text("Bağlantıyı Kes")
                                        .font(.system(size: 13.5, weight: .semibold))
                                        .padding(.horizontal, 16)
                                        .padding(.vertical, 12)
                                        .background(Color.red.opacity(0.22), in: Capsule())
                                }
                            }
                        }
                        .padding(.horizontal)
                    }
                } else {
                    List(air.steps) { st in
                        HStack(spacing: 10) {
                            Circle()
                                .fill(st.status == "done" ? Color.green : (st.status == "running" ? Color.orange : Color.gray))
                                .frame(width: 8, height: 8)
                            Text(st.detail)
                                .font(.system(size: 13))
                                .lineLimit(2)
                            Spacer()
                            if st.ms > 0 {
                                Text("\(st.ms)ms")
                                    .font(.system(size: 11, design: .monospaced))
                                    .foregroundStyle(.secondary)
                            }
                        }
                    }
                    .listStyle(.plain)
                }
            }
            .padding(.top, 8)
            .navigationTitle("Airtap · \(air.hostname)")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Bitti") { showControlSheet = false }
                }
            }
        }
    }
}

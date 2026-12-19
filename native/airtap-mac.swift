// airtap-mac — Native Apple Silicon (macOS / Swift 6) perception & control daemon.
// Capabilities:
//   1. `info`                              — Logical geometry + ScreenRecording / Accessibility / InputMonitoring probe
//   2. `stream <fps> <maxWidth> <quality>` — ScreenCaptureKit SCStream (GPU + cursor + dirtyRects, single-write JPEG frames)
//   3. `ocr [--fast|--accurate]`           — ScreenCaptureKit + Apple Vision VNRecognizeTextRequest (locale-checked)
//   4. `watch-esc`                         — System-wide CGEventTap double-Esc kill switch (timeout auto-reenable)
//   5. `ax-press <title> [role]`           — Legacy one-shot background press
//   6. `serve`                             — Persistent newline-delimited JSON-RPC daemon over stdin/stdout

import Foundation
import Darwin
import AppKit
import ApplicationServices
import Carbon
import CryptoKit
import CoreGraphics
import CoreImage
import CoreMedia
import ScreenCaptureKit
import Vision
import VideoToolbox

// Ignore SIGPIPE so closed pipes never abort the daemon unexpectedly
signal(SIGPIPE, SIG_IGN)

// MARK: - Helpers

private let ioLock = NSLock()

/// Writes to stdout. With SIGPIPE ignored, `FileHandle.write(_:)` raises an Objective-C exception (SIGABRT) when
/// the server has closed the pipe; the throwing `write(contentsOf:)` lets the process end cleanly instead.
func writeStdout(_ data: Data) {
    do {
        try FileHandle.standardOutput.write(contentsOf: data)
    } catch {
        fputs("{\"error\":\"stdout closed: \(error.localizedDescription)\"}\n", stderr)
        exit(1)
    }
}

func jsonOut(_ obj: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: obj, options: []) else { return }
    var lineData = Data(capacity: data.count + 1)
    lineData.append(data)
    lineData.append(0x0A)
    ioLock.lock()
    writeStdout(lineData)
    ioLock.unlock()
}

func logicalDisplaySize() -> (Int, Int) {
    let bounds = CGDisplayBounds(CGMainDisplayID())
    return (Int(bounds.size.width), Int(bounds.size.height))
}

func mainDisplay(from content: SCShareableContent) -> SCDisplay? {
    let mainID = CGMainDisplayID()
    return content.displays.first(where: { $0.displayID == mainID }) ?? content.displays.first
}

/// Restarts a live capture that ScreenCaptureKit stopped. When one airtap-mac capture process exits, a
/// capture running in another one stops with "the application connection was interrupted" (measured
/// 2026-12-17, even when the exiting process stops its capture first): the phone's H.264 stream ended
/// whenever the desktop's JPEG stream did, and the reverse. Retried with a growing delay; `attempt` counts
/// failures since the last delivered frame, and after five the process exits so the server sees it end.
func restartCapture(
    filter: SCContentFilter,
    config: SCStreamConfiguration,
    owner: SCStreamOutput & SCStreamDelegate,
    queue: DispatchQueue,
    attempt: Int,
    started: @escaping (SCStream) -> Void
) {
    guard attempt <= 5 else {
        fputs("{\"error\":\"capture did not restart after 5 attempts\"}\n", stderr)
        exit(1)
    }
    queue.asyncAfter(deadline: .now() + 0.15 * Double(attempt)) {
        Task {
            do {
                let capture = SCStream(filter: filter, configuration: config, delegate: owner)
                try capture.addStreamOutput(owner, type: .screen, sampleHandlerQueue: queue)
                try await capture.startCapture()
                started(capture)
            } catch {
                fputs("{\"warning\":\"capture restart \(attempt) failed: \(error.localizedDescription)\"}\n", stderr)
                restartCapture(filter: filter, config: config, owner: owner, queue: queue, attempt: attempt + 1, started: started)
            }
        }
    }
}


private let secretValueRegex = try? NSRegularExpression(
    pattern: "(AIza[0-9A-Za-z\\-_]{20,}|sk-[A-Za-z0-9\\-_]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|Bearer\\s+[A-Za-z0-9\\-_.]{16,})"
)

func redactValue(role: String, raw: String?) -> String? {
    if role == "AXSecureTextField" {
        return "[REDACTED_SECRET]"
    }
    guard let val = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !val.isEmpty else {
        return nil
    }
    if let re = secretValueRegex {
        let range = NSRange(val.startIndex..<val.endIndex, in: val)
        if re.firstMatch(in: val, options: [], range: range) != nil {
            return "[REDACTED_SECRET]"
        }
    }
    return String(val.prefix(60))
}

// MARK: - 1. ScreenCaptureKit Live Stream (GPU + Cursor + dirtyRects + Dual-Quality Crisp Upgrade)

final class LiveStreamRunner: NSObject, SCStreamOutput, SCStreamDelegate, @unchecked Sendable {
    private var stream: SCStream?
    private var captureFilter: SCContentFilter?
    private var captureConfig: SCStreamConfiguration?
    private var restartAttempt = 0
    private let captureQueue = DispatchQueue(label: "ai.airtap.sck.stream", qos: .userInteractive)
    private let ciContext = CIContext(options: [.useSoftwareRenderer: false])
    private let maxWidth: Int
    private let quality: CGFloat
    private let fps: Int
    private let writeLock = NSLock()
    private let colorSpace = CGColorSpaceCreateDeviceRGB()
    private var frameCount: Int = 0
    private var lastMotionTime: Date = .distantPast
    private var lastEmitTime: Date = .distantPast
    private var lastJpegData: Data?
    private var lastCrispImage: CIImage?
    private var crispWorkItem: DispatchWorkItem?
    private var crispDue: Date = .distantFuture
    private var heartbeatTimer: DispatchSourceTimer?
    private let crispQueue = DispatchQueue(label: "ai.airtap.sck.crisp", qos: .utility)
    /// Changes smaller than this share of the frame (a caret, the clock, a pulsing badge) are not motion.
    private static let ambientFraction: CGFloat = 0.02
    /// Motion is judged on a small thumbnail of each frame: SCK's dirty rects are no measure of it, they
    /// cover a whole window that redraws identical pixels (a Chrome window did, every frame, 2026-12-17).
    private static let thumbWidth = 96
    private static let thumbHeight = 60
    private var lastThumb: [Int32] = []
    /// A screen with only such changes gets a crisp frame at most this often...
    private static let ambientInterval: TimeInterval = 0.5
    /// ...and one whose thumbnail did not change at all (a window redrawing the same pixels) this often.
    private static let stillInterval: TimeInterval = 2.0

    init(fps: Int, maxWidth: Int, quality: Int) {
        self.fps = max(1, min(fps, 30))
        self.maxWidth = max(480, min(maxWidth, 1920))
        self.quality = CGFloat(max(25, min(quality, 95))) / 100.0
    }

    func start() async {
        do {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
            guard let display = mainDisplay(from: content) else {
                fputs("{\"error\":\"no_display\"}\n", stderr)
                exit(1)
            }

            let filter = SCContentFilter(display: display, excludingWindows: [])
            let cfg = SCStreamConfiguration()
            let scale = min(1.0, Double(maxWidth) / Double(max(1, display.width)))
            cfg.width = max(2, Int(Double(display.width) * scale) & ~1)
            cfg.height = max(2, Int(Double(display.height) * scale) & ~1)
            cfg.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(fps))
            cfg.pixelFormat = kCVPixelFormatType_32BGRA
            cfg.showsCursor = true
            cfg.queueDepth = 5

            captureFilter = filter
            captureConfig = cfg
            let scStream = SCStream(filter: filter, configuration: cfg, delegate: self)
            self.stream = scStream
            try scStream.addStreamOutput(self, type: .screen, sampleHandlerQueue: captureQueue)
            try await scStream.startCapture()

            // Idle heartbeat: re-emit last encoded JPEG every 2s when static so tunnel & UI never look frozen
            let timer = DispatchSource.makeTimerSource(queue: crispQueue)
            timer.schedule(deadline: .now() + 2.0, repeating: 2.0)
            timer.setEventHandler { [weak self] in
                guard let self else { return }
                self.writeLock.lock()
                defer { self.writeLock.unlock() }
                if let jpeg = self.lastJpegData, Date().timeIntervalSince(self.lastEmitTime) >= 1.8 {
                    self.writePacket(jpeg)
                }
            }
            self.heartbeatTimer = timer
            timer.resume()
        } catch {
            fputs("{\"error\":\"\(error.localizedDescription)\"}\n", stderr)
            exit(1)
        }
    }

    private func writePacket(_ jpegData: Data) {
        var lenBE = UInt32(jpegData.count).bigEndian
        var packet = Data(capacity: 4 + jpegData.count)
        withUnsafeBytes(of: &lenBE) { packet.append(contentsOf: $0) }
        packet.append(jpegData)
        writeStdout(packet)
        lastJpegData = jpegData
        lastEmitTime = Date()
    }

    private func emitImage(_ image: CIImage, targetMaxWidth: Int, jpegQuality: CGFloat) {
        var ciImage = image
        let extentW = ciImage.extent.width
        if extentW > CGFloat(targetMaxWidth) {
            let s = CGFloat(targetMaxWidth) / extentW
            ciImage = ciImage.transformed(by: CGAffineTransform(scaleX: s, y: s))
        }
        guard let jpegData = ciContext.jpegRepresentation(
            of: ciImage,
            colorSpace: colorSpace,
            options: [kCGImageDestinationLossyCompressionQuality as CIImageRepresentationOption: jpegQuality]
        ) else { return }
        writePacket(jpegData)
    }

    /// Mean brightness of each thumbnail cell, from every third pixel of every second row: a change shows in
    /// proportion to its size. Summing the BGRA buffer directly takes well under the ~6 ms that a Core
    /// Image Lanczos pass (or vImageScale) took per frame.
    private func thumbnail(_ pb: CVPixelBuffer) -> [Int32] {
        let cw = Self.thumbWidth, ch = Self.thumbHeight
        CVPixelBufferLockBaseAddress(pb, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(pb, .readOnly) }
        guard let base = CVPixelBufferGetBaseAddress(pb) else { return [] }
        let width = CVPixelBufferGetWidth(pb), height = CVPixelBufferGetHeight(pb)
        let rowBytes = CVPixelBufferGetBytesPerRow(pb)
        let px = base.assumingMemoryBound(to: UInt8.self)
        var sums = [Int32](repeating: 0, count: cw * ch)
        var counts = [Int32](repeating: 0, count: cw * ch)
        let cellOfColumn = (0..<width).map { $0 * cw / width }
        sums.withUnsafeMutableBufferPointer { sumPtr in
            counts.withUnsafeMutableBufferPointer { countPtr in
                cellOfColumn.withUnsafeBufferPointer { colPtr in
                    var y = 0
                    while y < height {
                        let row = px + y * rowBytes
                        let cellRow = (y * ch / height) * cw
                        var x = 0
                        while x < width {
                            let o = x &* 4
                            let cell = cellRow &+ colPtr[x]
                            sumPtr[cell] &+= Int32(row[o]) &+ Int32(row[o &+ 1]) &+ Int32(row[o &+ 2])
                            countPtr[cell] &+= 1
                            x &+= 3
                        }
                        y &+= 2
                    }
                }
            }
        }
        return zip(sums, counts).map { $0 / max(1, $1) }
    }

    /// Share of thumbnail cells whose brightness moved by more than a little; 1 when there is nothing to compare.
    static func changedShare(_ a: [Int32], _ b: [Int32]) -> CGFloat {
        guard a.count == b.count, !a.isEmpty else { return 1 }
        let changed = zip(a, b).reduce(0) { $0 + (abs($1.0 - $1.1) > 24 ? 1 : 0) }
        return CGFloat(changed) / CGFloat(a.count)
    }

    /// Emit lastCrispImage at full size after `delay`, unless motion cancels it first. Caller holds writeLock.
    private func scheduleCrisp(after delay: TimeInterval) {
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.writeLock.lock()
            defer { self.writeLock.unlock() }
            self.crispWorkItem = nil
            if let crisp = self.lastCrispImage {
                self.emitImage(crisp, targetMaxWidth: self.maxWidth, jpegQuality: max(self.quality, 0.76))
                self.lastCrispImage = nil
            }
        }
        crispWorkItem = work
        crispDue = Date().addingTimeInterval(delay)
        crispQueue.asyncAfter(deadline: .now() + delay, execute: work)
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, sampleBuffer.isValid, let pb = sampleBuffer.imageBuffer else { return }
        restartAttempt = 0

        if let attachments = CMSampleBufferGetSampleAttachmentsArray(sampleBuffer, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]],
           let info = attachments.first {
            if let statusRaw = info[.status] as? Int,
               let status = SCFrameStatus(rawValue: statusRaw),
               status != .complete {
                return
            }
            if frameCount > 0,
               let dirtyRects = info[.dirtyRects] as? [Any],
               dirtyRects.isEmpty {
                return
            }
        }

        // Convert immediately so we do NOT pin SCStream's CVPixelBuffer slot across frames!
        let ciImage = CIImage(cvPixelBuffer: pb)

        writeLock.lock()
        frameCount += 1
        let now = Date()
        let thumb = thumbnail(pb)
        let dirty = Self.changedShare(thumb, lastThumb)
        lastThumb = thumb

        // A caret, the clock or a pulsing badge changed: keep the picture crisp and refresh it at most
        // twice a second. Counting these as motion kept a busy screen at 960 px and JPEG 0.54 for good,
        // and sent full frames 12 times a second for a blinking dot (2026-12-17).
        if frameCount > 1 && dirty < Self.ambientFraction {
            if let cgCopy = ciContext.createCGImage(ciImage, from: ciImage.extent) {
                lastCrispImage = CIImage(cgImage: cgCopy)
                let interval = dirty == 0 ? Self.stillInterval : Self.ambientInterval
                let due = lastEmitTime.addingTimeInterval(interval)
                if crispWorkItem == nil || due < crispDue {
                    crispWorkItem?.cancel()
                    scheduleCrisp(after: max(0, due.timeIntervalSince(now)))
                }
            }
            writeLock.unlock()
            return
        }

        let isRapidMotion = frameCount > 1 && now.timeIntervalSince(lastMotionTime) < 0.35
        lastMotionTime = now
        crispWorkItem?.cancel()
        crispWorkItem = nil

        if isRapidMotion {
            let motionW = min(maxWidth, 960)
            let motionQ = min(quality, 0.54)
            emitImage(ciImage, targetMaxWidth: motionW, jpegQuality: motionQ)

            // Render a standalone CGImage copy for delayed crisp upgrade without holding SCK's CVPixelBuffer
            if let cgCopy = ciContext.createCGImage(ciImage, from: ciImage.extent) {
                lastCrispImage = CIImage(cgImage: cgCopy)
                scheduleCrisp(after: 0.32)
            }
        } else {
            lastCrispImage = nil
            emitImage(ciImage, targetMaxWidth: maxWidth, jpegQuality: max(quality, 0.74))
        }
        writeLock.unlock()
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        fputs("{\"warning\":\"capture stopped, restarting: \(error.localizedDescription)\"}\n", stderr)
        captureQueue.async { [self] in
            // Only the live capture restarts, and once: a late stop from a replaced stream must not start a second one.
            guard stream === self.stream else { return }
            guard let filter = captureFilter, let cfg = captureConfig else { exit(1) }
            self.stream = nil
            restartAttempt += 1
            restartCapture(filter: filter, config: cfg, owner: self, queue: captureQueue, attempt: restartAttempt) { [weak self] s in
                self?.captureQueue.async { self?.stream = s }
            }
        }
    }
}

// MARK: - 1b. Low-latency H.264 live stream (decision 0002)

/// ScreenCaptureKit frames -> VideoToolbox low-latency H.264 (no frame reordering, Constrained High) ->
/// stdout packets `[u32 BE length of the rest][u8 kind][payload]`:
///   kind 0 = delta access unit, 1 = keyframe access unit (SPS and PPS first), both Annex B;
///   kind 2 = a JPEG of the current screen for the server's frame cache (the planner's vision), at most
///            every `cacheInterval` while the screen moves and once when it settles; never sent to a phone.
/// One process serves one client: its first frame is a keyframe, and a client that falls behind is
/// disconnected and reconnects to a new process. After motion stops the last frame is encoded a few more
/// times, so the low-latency rate control can sharpen text that the moving frames left soft.
final class H264StreamRunner: NSObject, SCStreamOutput, SCStreamDelegate, @unchecked Sendable {
    private var stream: SCStream?
    private var session: VTCompressionSession?
    private var refineTimer: DispatchSourceTimer?
    private var captureFilter: SCContentFilter?
    private var captureConfig: SCStreamConfiguration?
    private let fps: Int
    private let maxWidth: Int
    private let bitrate: Int
    private let encodeQueue = DispatchQueue(label: "ai.airtap.h264", qos: .userInteractive)
    private let writeLock = NSLock()
    private let ciContext = CIContext(options: [.useSoftwareRenderer: false])
    private let colorSpace = CGColorSpaceCreateDeviceRGB()
    private static let refineFrames = 6
    private static let cacheInterval: TimeInterval = 0.4
    private static let cacheWidth: CGFloat = 1024
    /// A capture stopped before its first frame and restarted in-process can stay silent on a still screen
    /// (measured 2026-12-17: 20 s without a frame), and the phone would wait on a black view for ever. With
    /// no frame by this time the process exits, so the server ends the socket and the phone reconnects to a
    /// fresh process, whose first capture delivers the screen at once.
    private static let firstFrameDeadline: TimeInterval = 3
    // Only touched on encodeQueue.
    private var lastFrame: CVPixelBuffer?
    private var lastFrameTime: Date = .distantPast
    private var lastCacheTime: Date = .distantPast
    private var refineLeft = 0
    private var started = false
    /// Whether a keyframe has reached the client; until then a dropped frame asks for the keyframe again.
    private var keyframeOut = false
    private var restartAttempt = 0

    init(fps: Int, maxWidth: Int, bitrate: Int) {
        self.fps = max(1, min(fps, 60))
        self.maxWidth = max(480, min(maxWidth, 3840))
        self.bitrate = max(300_000, min(bitrate, 40_000_000))
    }

    func start() async {
        // Armed first: a start that is interrupted can leave `startCapture` waiting too.
        encodeQueue.asyncAfter(deadline: .now() + Self.firstFrameDeadline) { [self] in
            guard lastFrame == nil else { return }
            fputs("{\"error\":\"no frame within \(Self.firstFrameDeadline) s of starting\"}\n", stderr)
            exit(1)
        }
        do {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
            guard let display = mainDisplay(from: content) else {
                fputs("{\"error\":\"no_display\"}\n", stderr)
                exit(1)
            }
            let cfg = SCStreamConfiguration()
            // `display.width` is in points (1710 on a 15" Air); the phone zooms the view, so capture in the
            // display's real pixels, up to `maxWidth`, or zoomed text is upscaled from half its resolution.
            let pixelWidth = CGDisplayCopyDisplayMode(display.displayID)?.pixelWidth ?? display.width
            let scale = Double(min(maxWidth, max(pixelWidth, display.width))) / Double(max(1, display.width))
            cfg.width = max(2, Int(Double(display.width) * scale) & ~1)
            cfg.height = max(2, Int(Double(display.height) * scale) & ~1)
            cfg.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(fps))
            // The encoder's own format: no BGRA -> YUV conversion per frame.
            cfg.pixelFormat = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
            cfg.showsCursor = true
            cfg.queueDepth = 5
            try makeSession(width: Int32(cfg.width), height: Int32(cfg.height))

            let filter = SCContentFilter(display: display, excludingWindows: [])
            captureFilter = filter
            captureConfig = cfg
            let scStream = SCStream(filter: filter, configuration: cfg, delegate: self)
            self.stream = scStream
            try scStream.addStreamOutput(self, type: .screen, sampleHandlerQueue: encodeQueue)
            try await scStream.startCapture()

            let timer = DispatchSource.makeTimerSource(queue: encodeQueue)
            let tick = 1.0 / Double(fps)
            timer.schedule(deadline: .now() + tick, repeating: tick)
            timer.setEventHandler { [weak self] in self?.refineStill() }
            refineTimer = timer
            timer.resume()
        } catch {
            fputs("{\"error\":\"\(error.localizedDescription)\"}\n", stderr)
            exit(1)
        }
    }

    private func makeSession(width: Int32, height: Int32) throws {
        let spec: [CFString: Any] = [kVTVideoEncoderSpecification_EnableLowLatencyRateControl: true]
        var created: VTCompressionSession?
        let st = VTCompressionSessionCreate(
            allocator: nil, width: width, height: height, codecType: kCMVideoCodecType_H264,
            encoderSpecification: spec as CFDictionary, imageBufferAttributes: nil,
            compressedDataAllocator: nil, outputCallback: nil, refcon: nil, compressionSessionOut: &created)
        guard st == noErr, let s = created else {
            throw NSError(domain: "airtap.h264", code: Int(st),
                          userInfo: [NSLocalizedDescriptionKey: "VTCompressionSessionCreate failed: \(st)"])
        }
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_RealTime, value: kCFBooleanTrue)
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_ProfileLevel, value: kVTProfileLevel_H264_ConstrainedHigh_AutoLevel)
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_AllowFrameReordering, value: kCFBooleanFalse)
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_AverageBitRate, value: NSNumber(value: bitrate))
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_ExpectedFrameRate, value: NSNumber(value: fps))
        VTCompressionSessionPrepareToEncodeFrames(s)
        session = s
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, sb.isValid, let pb = sb.imageBuffer else { return }
        if let att = (CMSampleBufferGetSampleAttachmentsArray(sb, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]])?.first,
           let raw = att[.status] as? Int, let status = SCFrameStatus(rawValue: raw), status != .complete {
            return
        }
        let now = Date()
        restartAttempt = 0
        lastFrame = pb
        lastFrameTime = now
        refineLeft = Self.refineFrames
        encode(pb)
        if now.timeIntervalSince(lastCacheTime) >= Self.cacheInterval {
            emitCacheJpeg(pb, now: now)
        }
    }

    /// The encoder session lives on, so the phone's decoder continues without a reconnect or keyframe.
    func stream(_ stream: SCStream, didStopWithError error: Error) {
        fputs("{\"warning\":\"capture stopped, restarting: \(error.localizedDescription)\"}\n", stderr)
        encodeQueue.async { [self] in
            // Only the live capture restarts, and once: a late stop from a replaced stream must not start a second one.
            guard stream === self.stream else { return }
            guard let filter = captureFilter, let cfg = captureConfig else { exit(1) }
            self.stream = nil
            restartAttempt += 1
            restartCapture(filter: filter, config: cfg, owner: self, queue: encodeQueue, attempt: restartAttempt) { [weak self] s in
                self?.encodeQueue.async { self?.stream = s }
            }
        }
    }

    /// Runs every frame interval on encodeQueue: once the screen stopped changing, re-encode its last frame.
    private func refineStill() {
        guard refineLeft > 0, let pb = lastFrame,
              Date().timeIntervalSince(lastFrameTime) > 1.5 / Double(fps) else { return }
        refineLeft -= 1
        encode(pb)
        if refineLeft == 0 {
            emitCacheJpeg(pb, now: Date())
        }
    }

    private func encode(_ pb: CVPixelBuffer) {
        guard let session else { return }
        let props: CFDictionary? = started ? nil : ([kVTEncodeFrameOptionKey_ForceKeyFrame: true] as CFDictionary)
        started = true
        let pts = CMClockGetTime(CMClockGetHostTimeClock())
        let st = VTCompressionSessionEncodeFrame(session, imageBuffer: pb, presentationTimeStamp: pts, duration: .invalid,
                                                 frameProperties: props, infoFlagsOut: nil) { [weak self] status, flags, out in
            guard let self else { return }
            // A real-time session drops a frame it cannot fit (seen at 1.25 Mbit/s right after a reconnect, where
            // exiting cost the phone a reconnect each time). It is no error: the next frame still decodes against
            // what was encoded. If the dropped frame was the opening keyframe, force the next one to be a keyframe.
            if status == noErr, out == nil || flags.contains(.frameDropped) {
                self.encodeQueue.async { [self] in
                    if !self.keyframeOut { self.started = false }
                }
                return
            }
            guard status == noErr, let out else {
                fputs("{\"error\":\"h264 encode failed: \(status)\"}\n", stderr)
                exit(1)
            }
            self.emitAccessUnit(out)
        }
        if st != noErr {
            fputs("{\"error\":\"h264 encode submit failed: \(st)\"}\n", stderr)
            exit(1)
        }
    }

    private func emitCacheJpeg(_ pb: CVPixelBuffer, now: Date) {
        lastCacheTime = now
        var image = CIImage(cvPixelBuffer: pb)
        if image.extent.width > Self.cacheWidth {
            let s = Self.cacheWidth / image.extent.width
            image = image.transformed(by: CGAffineTransform(scaleX: s, y: s))
        }
        let opts: [CIImageRepresentationOption: Any] = [
            CIImageRepresentationOption(rawValue: kCGImageDestinationLossyCompressionQuality as String): 0.64,
        ]
        guard let jpeg = ciContext.jpegRepresentation(of: image, colorSpace: colorSpace, options: opts) else { return }
        writePacket(kind: 2, payload: jpeg)
    }

    private func emitAccessUnit(_ sb: CMSampleBuffer) {
        let attachments = CMSampleBufferGetSampleAttachmentsArray(sb, createIfNecessary: false) as? [[CFString: Any]]
        let key = !((attachments?.first?[kCMSampleAttachmentKey_NotSync] as? Bool) ?? false)
        if key { encodeQueue.async { [self] in self.keyframeOut = true } }
        var au = Data()
        let startCode: [UInt8] = [0, 0, 0, 1]
        if key, let fmt = sb.formatDescription {
            for i in 0..<2 {
                var ptr: UnsafePointer<UInt8>?
                var size = 0
                if CMVideoFormatDescriptionGetH264ParameterSetAtIndex(fmt, parameterSetIndex: i, parameterSetPointerOut: &ptr,
                                                                      parameterSetSizeOut: &size, parameterSetCountOut: nil,
                                                                      nalUnitHeaderLengthOut: nil) == noErr, let ptr {
                    au.append(contentsOf: startCode)
                    au.append(ptr, count: size)
                }
            }
        }
        guard let bb = sb.dataBuffer else { return }
        // Copied out, not read through CMBlockBufferGetDataPointer: that pointer covers only the first
        // segment of a non-contiguous buffer, so reading `total` bytes from it ran past its end.
        let total = CMBlockBufferGetDataLength(bb)
        var bytes = Data(count: total)
        let copied = bytes.withUnsafeMutableBytes { dst in
            CMBlockBufferCopyDataBytes(bb, atOffset: 0, dataLength: total, destination: dst.baseAddress!)
        }
        guard copied == kCMBlockBufferNoErr else { return }
        bytes.withUnsafeBytes { (buf: UnsafeRawBufferPointer) in
            let p = buf.bindMemory(to: UInt8.self).baseAddress!
            var off = 0
            // AVCC: 4-byte big-endian NAL lengths -> Annex B start codes.
            while off + 4 <= total {
                let n = (Int(p[off]) << 24) | (Int(p[off + 1]) << 16) | (Int(p[off + 2]) << 8) | Int(p[off + 3])
                guard n > 0, off + 4 + n <= total else { break }
                au.append(contentsOf: startCode)
                au.append(p + off + 4, count: n)
                off += 4 + n
            }
        }
        writePacket(kind: key ? 1 : 0, payload: au)
    }

    private func writePacket(kind: UInt8, payload: Data) {
        var lenBE = UInt32(payload.count + 1).bigEndian
        var packet = Data(capacity: 5 + payload.count)
        withUnsafeBytes(of: &lenBE) { packet.append(contentsOf: $0) }
        packet.append(kind)
        packet.append(payload)
        writeLock.lock()
        writeStdout(packet)
        writeLock.unlock()
    }
}

// MARK: - 2. On-Device Apple Neural Engine OCR (ScreenCaptureKit + Vision)

func performFastOCR(level: String = "fast") async -> [String: Any] {
    let t0 = Date()
    let (lw, lh) = logicalDisplaySize()
    do {
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        guard let display = mainDisplay(from: content) else {
            return ["ok": false, "error": "no_display", "elements": []]
        }
        let filter = SCContentFilter(display: display, excludingWindows: [])
        let cfg = SCStreamConfiguration()
        cfg.width = min(1440, display.width)
        cfg.height = Int(Double(display.height) * (Double(cfg.width) / Double(max(1, display.width))))
        cfg.showsCursor = false

        let cgImage = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: cfg)

        let req = VNRecognizeTextRequest()
        let isAccurate = (level.lowercased() == "accurate")
        req.recognitionLevel = isAccurate ? .accurate : .fast
        req.usesLanguageCorrection = isAccurate
        req.minimumTextHeight = 0.012

        let desired = ["tr-TR", "en-US"]
        if let supported = try? req.supportedRecognitionLanguages(), !supported.isEmpty {
            let filtered = desired.filter { supported.contains($0) }
            req.recognitionLanguages = filtered.isEmpty ? [supported[0]] : filtered
        } else {
            req.recognitionLanguages = desired
        }

        let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])
        try handler.perform([req])

        var items: [[String: Any]] = []
        if let obs = req.results {
            for (idx, o) in obs.prefix(50).enumerated() {
                guard let top = o.topCandidates(1).first else { continue }
                let text = top.string.trimmingCharacters(in: .whitespacesAndNewlines)
                if text.isEmpty { continue }
                let bb = o.boundingBox
                let x = Int(bb.origin.x * Double(lw))
                let y = Int((1.0 - bb.origin.y - bb.size.height) * Double(lh))
                let w = max(8, Int(bb.size.width * Double(lw)))
                let h = max(8, Int(bb.size.height * Double(lh)))
                items.append([
                    "id": "#ocr\(idx + 1)",
                    "role": "OCRText",
                    "title": String(text.prefix(64)),
                    "x": x, "y": y, "w": w, "h": h,
                    "confidence": Double(top.confidence)
                ])
            }
        }
        let ms = Int(Date().timeIntervalSince(t0) * 1000)
        return ["ok": true, "ms": ms, "screen_w": lw, "screen_h": lh, "elements": items]
    } catch {
        return ["ok": false, "error": error.localizedDescription, "elements": []]
    }
}

// MARK: - 3. AX Inspector & Position-Based Background Press (Swift Batch IPC)

private let interactiveRoles: Set<String> = [
    "AXButton", "AXTextField", "AXTextArea", "AXSearchField", "AXSecureTextField",
    "AXLink", "AXMenuItem", "AXMenuButton", "AXCheckBox", "AXRadioButton",
    "AXPopUpButton", "AXComboBox", "AXTab", "AXSlider", "AXRow", "AXCell"
]

// Text-only roles: not listed as elements, but their text feeds "content_hash" so a step that only
// changes page text (search results, a reply, a counter) still counts as a UI change.
private let contentRoles: Set<String> = ["AXStaticText", "AXHeading"]

private let enhancedAppHints: [String] = [
    "chrome", "chromium", "electron", "code", "cursor", "windsurf", "arc", "brave", "edge", "slack", "discord", "notion"
]

// Chromium browsers ignore AXManualAccessibility (kAXErrorAttributeUnsupported, Chrome 2026-12-18) and expose a
// page only once AXEnhancedUserInterface is on, as VoiceOver sets it: before that, Google's results page showed the
// planner Chrome's own buttons and bookmarks and no part of the page.
private let browserHints: [String] = ["google.chrome", "chromium", "brave", "microsoft.edge", "company.thebrowser", "vivaldi", "opera"]

final class AXService {
    private var enhancedPids: Set<pid_t> = []

    func frontmostAppElement() -> (name: String, bundleId: String, pid: pid_t, element: AXUIElement)? {
        let sys = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(sys, 0.15)
        var focusedRef: CFTypeRef?
        if AXUIElementCopyAttributeValue(sys, kAXFocusedApplicationAttribute as CFString, &focusedRef) == .success,
           let appRef = focusedRef {
            let axApp = appRef as! AXUIElement
            AXUIElementSetMessagingTimeout(axApp, 0.15)
            var pid: pid_t = 0
            AXUIElementGetPid(axApp, &pid)
            let running = pid > 0 ? NSRunningApplication(processIdentifier: pid) : NSWorkspace.shared.frontmostApplication
            var titleRef: CFTypeRef?
            AXUIElementCopyAttributeValue(axApp, kAXTitleAttribute as CFString, &titleRef)
            let axName = (titleRef as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let name = !axName.isEmpty ? axName : (running?.localizedName ?? "Unknown")
            let bundle = running?.bundleIdentifier ?? ""
            return (name, bundle, pid, axApp)
        }
        if let front = NSWorkspace.shared.frontmostApplication {
            let pid = front.processIdentifier
            let axApp = AXUIElementCreateApplication(pid)
            AXUIElementSetMessagingTimeout(axApp, 0.15)
            return (front.localizedName ?? "Unknown", front.bundleIdentifier ?? "", pid, axApp)
        }
        return nil
    }

    private func maybeEnableManualAX(axApp: AXUIElement, pid: pid_t, name: String, bundleId: String) {
        if pid <= 0 || enhancedPids.contains(pid) { return }
        enhancedPids.insert(pid)
        let hay = (name + " " + bundleId).lowercased()
        if enhancedAppHints.contains(where: { hay.contains($0) }) {
            AXUIElementSetAttributeValue(axApp, "AXManualAccessibility" as CFString, kCFBooleanTrue)
        }
        if browserHints.contains(where: { bundleId.lowercased().contains($0) }) {
            AXUIElementSetAttributeValue(axApp, "AXEnhancedUserInterface" as CFString, kCFBooleanTrue)
        }
    }

    private func batchAttributes(_ el: AXUIElement) -> (role: String, title: String, value: String?, x: Int, y: Int, w: Int, h: Int) {
        let attrs = [
            kAXRoleAttribute as CFString,
            kAXTitleAttribute as CFString,
            kAXDescriptionAttribute as CFString,
            kAXValueAttribute as CFString,
            kAXPositionAttribute as CFString,
            kAXSizeAttribute as CFString,
            kAXHelpAttribute as CFString,
        ] as CFArray

        var valuesRef: CFArray?
        var roleStr = ""
        var titleStr = ""
        var descStr = ""
        var helpStr = ""
        var rawVal: String? = nil
        var x = 0, y = 0, w = 0, h = 0

        if AXUIElementCopyMultipleAttributeValues(el, attrs, [], &valuesRef) == .success,
           let arr = valuesRef as? [Any] {
            if arr.count > 0, let r = arr[0] as? String { roleStr = r }
            if arr.count > 1, let t = arr[1] as? String { titleStr = t.trimmingCharacters(in: .whitespacesAndNewlines) }
            if arr.count > 2, let d = arr[2] as? String { descStr = d.trimmingCharacters(in: .whitespacesAndNewlines) }
            if arr.count > 3 {
                if let s = arr[3] as? String { rawVal = s }
                else if let n = arr[3] as? NSNumber { rawVal = n.stringValue }
            }
            if arr.count > 4 {
                let posRef = arr[4] as AnyObject
                if CFGetTypeID(posRef) == AXValueGetTypeID() {
                    var pt = CGPoint.zero
                    if AXValueGetValue(posRef as! AXValue, .cgPoint, &pt) {
                        x = Int(pt.x); y = Int(pt.y)
                    }
                }
            }
            if arr.count > 5 {
                let sizeRef = arr[5] as AnyObject
                if CFGetTypeID(sizeRef) == AXValueGetTypeID() {
                    var sz = CGSize.zero
                    if AXValueGetValue(sizeRef as! AXValue, .cgSize, &sz) {
                        w = Int(sz.width); h = Int(sz.height)
                    }
                }
            }
            if arr.count > 6, let hp = arr[6] as? String { helpStr = hp.trimmingCharacters(in: .whitespacesAndNewlines) }
        }

        let label = !titleStr.isEmpty ? titleStr : (!descStr.isEmpty ? descStr : helpStr)
        let safeVal = redactValue(role: roleStr, raw: rawVal)
        return (roleStr, label, safeVal, x, y, w, h)
    }

    private func contentHash(_ texts: [String]) -> String {
        let digest = SHA256.hash(data: Data(texts.joined(separator: "\u{1F}").utf8))
        return digest.prefix(6).map { String(format: "%02x", $0) }.joined()
    }

    func collectTree(maxNodes: Int = 40) -> [String: Any] {
        let t0 = Date()
        let (sw, sh) = logicalDisplaySize()
        guard let appInfo = frontmostAppElement() else {
            return ["ok": false, "reason": "no_focused_app", "screen_w": sw, "screen_h": sh, "elements": []]
        }
        maybeEnableManualAX(axApp: appInfo.element, pid: appInfo.pid, name: appInfo.name, bundleId: appInfo.bundleId)

        var winRef: CFTypeRef?
        var winTitle = ""
        guard AXUIElementCopyAttributeValue(appInfo.element, kAXFocusedWindowAttribute as CFString, &winRef) == .success,
              let winEl = winRef else {
            return [
                "ok": true,
                "front_app": appInfo.name,
                "bundle_id": appInfo.bundleId,
                "window_title": "",
                "screen_w": sw,
                "screen_h": sh,
                "elements": [],
                "ms": Int(Date().timeIntervalSince(t0) * 1000)
            ]
        }
        let focusedWin = winEl as! AXUIElement
        AXUIElementSetMessagingTimeout(focusedWin, 0.15)
        let winInfo = batchAttributes(focusedWin)
        let winRect = CGRect(x: winInfo.x, y: winInfo.y, width: winInfo.w, height: winInfo.h)
        var wtRef: CFTypeRef?
        if AXUIElementCopyAttributeValue(focusedWin, kAXTitleAttribute as CFString, &wtRef) == .success,
           let wt = wtRef as? String {
            winTitle = wt
        }

        var elements: [[String: Any]] = []
        var contentTexts: [String] = []
        // Text inside the window, for models that get no frame: search results and answers are text, not controls.
        var visibleTexts: [(y: Int, x: Int, text: String)] = []
        var bestCanvas: (area: Int, x: Int, y: Int, w: Int, h: Int)? = nil
        let canvasRoles: Set<String> = ["AXScrollArea", "AXGroup", "AXLayoutArea", "AXImage", "AXWebArea"]
        var queue: [(AXUIElement, Int)] = [(focusedWin, 0)]
        var qHead = 0
        var seen = 0
        // Web pages nest their content deep: 340 visits reached only the browser's own buttons and the
        // table of contents, never the links in the article (action eval, 2026-12-17).
        let deadline = Date().addingTimeInterval(0.2)

        while qHead < queue.count && elements.count < maxNodes && seen < 2500 && Date() < deadline {
            let (el, depth) = queue[qHead]
            qHead += 1
            seen += 1
            // A page's results sit 20+ levels down (Chrome's web area alone starts at 8); the visit and time budgets
            // bound the walk, not the depth.
            if depth > 40 { continue }

            let info = batchAttributes(el)
            if depth > 0, canvasRoles.contains(info.role), info.w >= 260, info.h >= 180 {
                let area = info.w * info.h
                if area < (sw * sh * 98 / 100), (bestCanvas == nil || area > bestCanvas!.area) {
                    bestCanvas = (area, max(0, info.x), max(0, info.y), min(sw - max(0, info.x), info.w), min(sh - max(0, info.y), info.h))
                }
            }
            if contentRoles.contains(info.role) {
                let text = info.value ?? info.title
                if !text.isEmpty { contentTexts.append(String(text.prefix(200))) }
            }
            let onScreen = winRect.width <= 0 || winRect.intersects(CGRect(x: info.x, y: info.y, width: info.w, height: info.h))
            if contentRoles.contains(info.role), onScreen, visibleTexts.count < 160 {
                let text = (info.value ?? info.title).trimmingCharacters(in: .whitespacesAndNewlines)
                if !text.isEmpty { visibleTexts.append((info.y, info.x, String(text.prefix(200)))) }
            }
            if interactiveRoles.contains(info.role), info.w > 4, info.h > 4, onScreen {
                let isTextInput = (info.role == "AXTextField" || info.role == "AXTextArea" || info.role == "AXSearchField" || info.role == "AXSecureTextField")
                if !info.title.isEmpty || info.value != nil || isTextInput {
                    let cleanTitle = !info.title.isEmpty ? info.title : info.role.replacingOccurrences(of: "AX", with: "")
                    var item: [String: Any] = [
                        "id": "#\(elements.count + 1)",
                        "role": info.role,
                        "title": cleanTitle,
                        "x": info.x,
                        "y": info.y,
                        "w": info.w,
                        "h": info.h,
                    ]
                    if let v = info.value { item["value"] = v }
                    elements.append(item)
                }
            }

            // Skip whole subtrees that lie outside the window (the rest of a long page): the walk then
            // spends its time budget on what the user can see. Zero-size containers are still entered.
            let hasFrame = info.w > 0 && info.h > 0
            var childrenRef: CFTypeRef?
            if !hasFrame || onScreen,
               AXUIElementCopyAttributeValue(el, kAXChildrenAttribute as CFString, &childrenRef) == .success,
               let children = childrenRef as? [AXUIElement] {
                for ch in children.prefix(200) {
                    queue.append((ch, depth + 1))
                }
            }
        }

        var out: [String: Any] = [
            "ok": true,
            "front_app": appInfo.name,
            "bundle_id": appInfo.bundleId,
            "window_title": winTitle,
            "screen_w": sw,
            "screen_h": sh,
            "elements": elements,
            "content_hash": contentHash(contentTexts),
            "texts": visibleTexts.sorted { ($0.y, $0.x) < ($1.y, $1.x) }.map { $0.text },
            "ms": Int(Date().timeIntervalSince(t0) * 1000)
        ]
        if let c = bestCanvas {
            out["canvas_bounds"] = ["x": c.x, "y": c.y, "w": c.w, "h": c.h]
        }
        return out
    }

    func hitTest(x: Int, y: Int) -> [String: Any] {
        guard let appInfo = frontmostAppElement() else {
            return ["ok": true, "found": false]
        }
        var hitRef: AXUIElement?
        let sys = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(sys, 0.15)
        var err = AXUIElementCopyElementAtPosition(appInfo.element, Float(x), Float(y), &hitRef)
        if err != .success || hitRef == nil {
            err = AXUIElementCopyElementAtPosition(sys, Float(x), Float(y), &hitRef)
        }
        guard err == .success, let hitEl = hitRef else {
            return ["ok": true, "found": false]
        }

        // Walk up to 4 levels if leaf text has no interactive role/title
        var cur: AXUIElement? = hitEl
        for _ in 0..<4 {
            guard let node = cur else { break }
            let info = batchAttributes(node)
            if interactiveRoles.contains(info.role) || !info.title.isEmpty {
                return [
                    "ok": true,
                    "found": true,
                    "role": info.role,
                    "title": info.title,
                    "x": info.x, "y": info.y, "w": info.w, "h": info.h
                ]
            }
            var parentRef: CFTypeRef?
            if AXUIElementCopyAttributeValue(node, kAXParentAttribute as CFString, &parentRef) == .success,
               let p = parentRef {
                cur = (p as! AXUIElement)
            } else {
                break
            }
        }
        let info = batchAttributes(hitEl)
        return [
            "ok": true,
            "found": !info.role.isEmpty,
            "role": info.role,
            "title": info.title,
            "x": info.x, "y": info.y, "w": info.w, "h": info.h
        ]
    }

    func pressAt(x: Int, y: Int, expectedTitle: String, expectedRole: String) -> [String: Any] {
        guard let appInfo = frontmostAppElement() else {
            return ["ok": false, "reason": "no_focused_app"]
        }
        var hitRef: AXUIElement?
        let err = AXUIElementCopyElementAtPosition(appInfo.element, Float(x), Float(y), &hitRef)
        let wantTitle = expectedTitle.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard err == .success, let hitEl = hitRef else {
            return pressContaining(app: appInfo.element, x: x, y: y, wantTitle: wantTitle, role: expectedRole)
        }

        var cur: AXUIElement? = hitEl
        for _ in 0..<4 {
            guard let node = cur else { break }
            let info = batchAttributes(node)
            let nodeTitle = info.title.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            let roleMatches = expectedRole.isEmpty || info.role == expectedRole

            var actionsRef: CFArray?
            let hasActions = AXUIElementCopyActionNames(node, &actionsRef) == .success
            let supportsPress = (actionsRef as? [String])?.contains(kAXPressAction as String) ?? false

            if supportsPress || (roleMatches && !wantTitle.isEmpty && nodeTitle == wantTitle) {
                if !wantTitle.isEmpty && !nodeTitle.isEmpty && nodeTitle != wantTitle && !nodeTitle.contains(wantTitle) {
                    // Keep walking parent if inner label differs; otherwise mismatch
                    var parentRef: CFTypeRef?
                    if AXUIElementCopyAttributeValue(node, kAXParentAttribute as CFString, &parentRef) == .success,
                       let p = parentRef {
                        cur = (p as! AXUIElement)
                        continue
                    }
                    return pressContaining(app: appInfo.element, x: x, y: y, wantTitle: wantTitle, role: expectedRole)
                }
                if !wantTitle.isEmpty && nodeTitle.isEmpty && hasActions {
                    // Accept unlabeled pressable button only if caller provided no conflicting title
                }
                let pErr = AXUIElementPerformAction(node, kAXPressAction as CFString)
                if pErr == .success {
                    return ["ok": true, "method": "kAXPressAction", "title": info.title, "role": info.role]
                }
            }

            var parentRef: CFTypeRef?
            if AXUIElementCopyAttributeValue(node, kAXParentAttribute as CFString, &parentRef) == .success,
               let p = parentRef {
                cur = (p as! AXUIElement)
            } else {
                break
            }
        }
        return pressContaining(app: appInfo.element, x: x, y: y, wantTitle: wantTitle, role: expectedRole)
    }

    /// Presses the element with this role and title whose frame holds the point, found by walking the
    /// focused window instead of hit-testing. The hit test lands on whatever is drawn on top: Safari's
    /// find highlight over a link, or a checkbox's label, and the HID click that followed then hit the
    /// highlight or lost the race to the next AXPress (action eval, 2026-12-17).
    private func pressContaining(app: AXUIElement, x: Int, y: Int, wantTitle: String, role: String) -> [String: Any] {
        if wantTitle.isEmpty || role.isEmpty {
            return ["ok": false, "reason": "press_unsupported_at_point"]
        }
        var winRef: CFTypeRef?
        guard AXUIElementCopyAttributeValue(app, kAXFocusedWindowAttribute as CFString, &winRef) == .success,
              let winEl = winRef else {
            return ["ok": false, "reason": "no_focused_window"]
        }
        let point = CGPoint(x: x, y: y)
        var queue: [AXUIElement] = [winEl as! AXUIElement]
        var head = 0
        let deadline = Date().addingTimeInterval(0.15)
        while head < queue.count && head < 3000 && Date() < deadline {
            let el = queue[head]
            head += 1
            let info = batchAttributes(el)
            let hasFrame = info.w > 0 && info.h > 0
            // A frame that does not hold the point cannot hold the target either.
            if hasFrame && !CGRect(x: info.x, y: info.y, width: info.w, height: info.h).insetBy(dx: -1, dy: -1).contains(point) {
                continue
            }
            if hasFrame && info.role == role
                && info.title.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == wantTitle {
                let pErr = AXUIElementPerformAction(el, kAXPressAction as CFString)
                if pErr == .success {
                    return ["ok": true, "method": "kAXPressAction.containing", "title": info.title, "role": info.role]
                }
                return ["ok": false, "reason": "press_failed", "ax_error": pErr.rawValue]
            }
            var childrenRef: CFTypeRef?
            if AXUIElementCopyAttributeValue(el, kAXChildrenAttribute as CFString, &childrenRef) == .success,
               let children = childrenRef as? [AXUIElement] {
                queue.append(contentsOf: children.prefix(400))
            }
        }
        return ["ok": false, "reason": "press_unsupported_at_point", "visited": head]
    }
}

// Legacy one-shot helper kept for CLI backwards compatibility
func runLegacyAXPress(titleQuery: String, roleQuery: String) {
    let svc = AXService()
    let tree = svc.collectTree(maxNodes: 40)
    guard let elements = tree["elements"] as? [[String: Any]] else {
        jsonOut(["ok": false, "reason": "no_elements"])
        return
    }
    let q = titleQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    for el in elements {
        let t = (el["title"] as? String ?? "").lowercased()
        let r = el["role"] as? String ?? ""
        if (roleQuery.isEmpty || r == roleQuery) && t == q,
           let x = el["x"] as? Int, let y = el["y"] as? Int,
           let w = el["w"] as? Int, let h = el["h"] as? Int {
            jsonOut(svc.pressAt(x: x + w / 2, y: y + h / 2, expectedTitle: titleQuery, expectedRole: roleQuery))
            return
        }
    }
    jsonOut(["ok": false, "reason": "not_found"])
}

// MARK: - 4. Layout-Aware Keyboard & Fast Input (TIS UCKeyTranslate + Private CGEventSource)

final class KeyboardDriver {
    private var cachedLayoutID: String = ""
    private var charToKey: [String: (code: CGKeyCode, shift: Bool)] = [:]

    private static let specialKeys: [String: CGKeyCode] = [
        "return": 36, "enter": 36, "tab": 48, "space": 49,
        "delete": 51, "backspace": 51, "escape": 53, "esc": 53,
        "left": 123, "right": 124, "down": 125, "up": 126,
        "home": 115, "end": 119, "pageup": 116, "pagedown": 121, "page_up": 116, "page_down": 121,
        "forwarddelete": 117,
        "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
        "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    ]

    private func ensureLayoutMap() {
        guard let source = TISCopyCurrentKeyboardLayoutInputSource()?.takeRetainedValue() else { return }
        let idStr: String
        if let idPtr = TISGetInputSourceProperty(source, kTISPropertyInputSourceID) {
            idStr = Unmanaged<CFString>.fromOpaque(idPtr).takeUnretainedValue() as String
        } else {
            idStr = "default"
        }
        if idStr == cachedLayoutID && !charToKey.isEmpty { return }
        cachedLayoutID = idStr
        charToKey.removeAll()

        guard let rawProp = TISGetInputSourceProperty(source, kTISPropertyUnicodeKeyLayoutData) else { return }
        let cfData = Unmanaged<CFData>.fromOpaque(rawProp).takeUnretainedValue()
        guard let bytePtr = CFDataGetBytePtr(cfData) else { return }
        let layoutPtr = UnsafeRawPointer(bytePtr).assumingMemoryBound(to: UCKeyboardLayout.self)
        let kbdType = UInt32(LMGetKbdType())

        let shifts: [(mod: UInt32, isShift: Bool)] = [(0, false), (UInt32(shiftKey >> 8) & 0xFF, true)]
        for item in shifts {
            for kc in 0..<128 {
                var deadKeyState: UInt32 = 0
                var actualLen = 0
                var chars = [UniChar](repeating: 0, count: 4)
                let status = UCKeyTranslate(
                    layoutPtr,
                    UInt16(kc),
                    UInt16(kUCKeyActionDisplay),
                    item.mod,
                    kbdType,
                    OptionBits(kUCKeyTranslateNoDeadKeysBit),
                    &deadKeyState,
                    4,
                    &actualLen,
                    &chars
                )
                if status == noErr && actualLen > 0 {
                    let s = String(utf16CodeUnits: chars, count: actualLen).lowercased()
                    if charToKey[s] == nil {
                        charToKey[s] = (CGKeyCode(kc), item.isShift)
                    }
                }
            }
        }
    }

    func pressHotkey(keys: [String]) -> [String: Any] {
        guard !keys.isEmpty else { return ["ok": false, "reason": "empty_hotkey"] }
        ensureLayoutMap()

        let keyLower = keys.last!.lowercased()
        var resolvedCode: CGKeyCode? = KeyboardDriver.specialKeys[keyLower]
        var needsShift = false
        if resolvedCode == nil, let mapped = charToKey[keyLower] {
            resolvedCode = mapped.code
            needsShift = mapped.shift
        }
        guard let finalCode = resolvedCode else {
            return ["ok": false, "reason": "unsupported_key:\(keyLower)"]
        }

        var flags: CGEventFlags = []
        for mod in keys.dropLast() {
            switch mod.lowercased() {
            case "cmd", "command", "meta": flags.insert(.maskCommand)
            case "ctrl", "control": flags.insert(.maskControl)
            case "alt", "opt", "option": flags.insert(.maskAlternate)
            case "shift": flags.insert(.maskShift)
            default: break
            }
        }
        if needsShift { flags.insert(.maskShift) }

        let src = CGEventSource(stateID: .privateState)
        guard let down = CGEvent(keyboardEventSource: src, virtualKey: finalCode, keyDown: true),
              let up = CGEvent(keyboardEventSource: src, virtualKey: finalCode, keyDown: false) else {
            return ["ok": false, "reason": "cgevent_create_failed"]
        }
        if !flags.isEmpty {
            down.flags = flags
            up.flags = flags
        }
        down.post(tap: .cghidEventTap)
        usleep(3000)
        up.post(tap: .cghidEventTap)
        return ["ok": true, "layout": cachedLayoutID]
    }

    func typeFast(text: String, enter: Bool) -> [String: Any] {
        let src = CGEventSource(stateID: .privateState)
        // A line break inside a unicode key event drops the rest of that event's text ("\nHello, wor"
        // typed only the newline in TextEdit, action eval 2026-12-17): line breaks go as Return presses.
        let lines = text.replacingOccurrences(of: "\r\n", with: "\n").split(separator: "\n", omittingEmptySubsequences: false)
        for (index, line) in lines.enumerated() {
            if index > 0 {
                _ = pressHotkey(keys: ["return"])
                usleep(2000)
            }
            postUnicodeChunks(String(line).replacingOccurrences(of: "\r", with: ""), source: src)
        }
        if enter {
            _ = pressHotkey(keys: ["return"])
        }
        return ["ok": true, "chars": text.count]
    }

    private func postUnicodeChunks(_ text: String, source: CGEventSource?) {
        // Chunk on whole grapheme clusters (<= 16 UTF-16 units each chunk) so emoji and
        // combined characters are never split across two key events.
        var chunks: [[UInt16]] = []
        var current: [UInt16] = []
        for ch in text {
            let u = Array(String(ch).utf16)
            if !current.isEmpty && current.count + u.count > 16 {
                chunks.append(current)
                current = []
            }
            current.append(contentsOf: u)
        }
        if !current.isEmpty { chunks.append(current) }
        for chunk in chunks {
            var slice = chunk
            if let down = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: true),
               let up = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: false) {
                down.keyboardSetUnicodeString(stringLength: slice.count, unicodeString: &slice)
                up.keyboardSetUnicodeString(stringLength: slice.count, unicodeString: &slice)
                down.post(tap: .cghidEventTap)
                up.post(tap: .cghidEventTap)
            }
            usleep(2000)
        }
    }
}

// MARK: - 5. System-Wide Global Double-Esc Kill Switch (Swift 6 Safe + Auto-Reenable)

final class EscState: @unchecked Sendable {
    static let shared = EscState()
    private let lock = NSLock()
    private var lastEscTime: TimeInterval = 0
    private var tap: CFMachPort?

    func setTap(_ t: CFMachPort) {
        lock.lock()
        tap = t
        lock.unlock()
    }

    func getTap() -> CFMachPort? {
        lock.lock()
        defer { lock.unlock() }
        return tap
    }

    func recordEsc(now: TimeInterval) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        if now - lastEscTime < 0.65 {
            lastEscTime = 0
            return true
        }
        lastEscTime = now
        return false
    }
}

func runWatchEsc() {
    let mask = (CGEventMask(1) << CGEventType.keyDown.rawValue)
    let cb: CGEventTapCallBack = { _, type, event, _ in
        if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
            if let t = EscState.shared.getTap() {
                CGEvent.tapEnable(tap: t, enable: true)
                jsonOut(["event": "tap_reenabled"])
            }
            return Unmanaged.passUnretained(event)
        }
        if type == .keyDown {
            let isRepeat = event.getIntegerValueField(.keyboardEventAutorepeat)
            let keycode = event.getIntegerValueField(.keyboardEventKeycode)
            if isRepeat == 0 && keycode == 53 {
                let now = Date().timeIntervalSince1970
                if EscState.shared.recordEsc(now: now) {
                    jsonOut(["event": "global_kill", "trigger": "double_esc", "ts_ms": Int(now * 1000)])
                }
            }
        }
        return Unmanaged.passUnretained(event)
    }

    guard let tap = CGEvent.tapCreate(
        tap: .cgSessionEventTap,
        place: .headInsertEventTap,
        options: .listenOnly,
        eventsOfInterest: mask,
        callback: cb,
        userInfo: nil
    ) else {
        jsonOut(["event": "error", "reason": "input_monitoring_permission_required"])
        exit(1)
    }

    EscState.shared.setTap(tap)
    let source = CFMachPortCreateRunLoopSource(kCFAllocatorDefault, tap, 0)
    CFRunLoopAddSource(CFRunLoopGetCurrent(), source, .commonModes)
    CGEvent.tapEnable(tap: tap, enable: true)
    jsonOut(["event": "ready", "watcher": "global_double_esc"])
    CFRunLoopRun()
}

// MARK: - 5b. High-Precision Mouse & Drawing Primitives (120Hz Drag & Multi-Point Paths)

final class MouseDriver {
    private func buttonSpec(_ name: String) -> (CGMouseButton, CGEventType, CGEventType, CGEventType) {
        if name.lowercased() == "right" {
            return (.right, .rightMouseDown, .rightMouseDragged, .rightMouseUp)
        }
        return (.left, .leftMouseDown, .leftMouseDragged, .leftMouseUp)
    }

    private func modifierFlags(_ mods: [String]) -> CGEventFlags {
        var flags: CGEventFlags = []
        for m in mods {
            switch m.lowercased() {
            case "cmd", "command", "meta": flags.insert(.maskCommand)
            case "shift": flags.insert(.maskShift)
            case "alt", "opt", "option": flags.insert(.maskAlternate)
            case "ctrl", "control": flags.insert(.maskControl)
            default: break
            }
        }
        return flags
    }

    func click(x: Double, y: Double, button: String = "left", clicks: Int = 1, modifiers: [String] = []) -> [String: Any] {
        let pt = CGPoint(x: x, y: y)
        let (btn, downType, _, upType) = buttonSpec(button)
        let flags = modifierFlags(modifiers)
        let n = max(1, min(clicks, 3))

        if let mv = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: btn) {
            mv.post(tap: .cghidEventTap)
        }
        usleep(4_000)
        for c in 1...n {
            if let down = CGEvent(mouseEventSource: nil, mouseType: downType, mouseCursorPosition: pt, mouseButton: btn) {
                down.setIntegerValueField(.mouseEventClickState, value: Int64(c))
                if !flags.isEmpty { down.flags = flags }
                down.post(tap: .cghidEventTap)
            }
            usleep(6_000)
            if let up = CGEvent(mouseEventSource: nil, mouseType: upType, mouseCursorPosition: pt, mouseButton: btn) {
                up.setIntegerValueField(.mouseEventClickState, value: Int64(c))
                if !flags.isEmpty { up.flags = flags }
                up.post(tap: .cghidEventTap)
            }
            if c < n { usleep(14_000) }
        }
        return ["ok": true, "x": Int(x), "y": Int(y), "button": button, "clicks": n]
    }

    // Direct control from the phone: a finger's press, move and release arrive as separate
    // events, so a long press really holds the button and press-move-release drags.
    // clickState 2 on the second tap makes AppKit see a double click.
    func press(x: Double, y: Double, button: String, clickState: Int) -> [String: Any] {
        let pt = CGPoint(x: x, y: y)
        let (btn, downType, _, _) = buttonSpec(button)
        if let mv = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: btn) {
            mv.post(tap: .cghidEventTap)
        }
        guard let down = CGEvent(mouseEventSource: nil, mouseType: downType, mouseCursorPosition: pt, mouseButton: btn) else {
            return ["ok": false, "reason": "event_create_failed"]
        }
        down.setIntegerValueField(.mouseEventClickState, value: Int64(max(1, min(clickState, 3))))
        down.post(tap: .cghidEventTap)
        return ["ok": true]
    }

    func release(x: Double, y: Double, button: String, clickState: Int) -> [String: Any] {
        let (btn, _, _, upType) = buttonSpec(button)
        guard let up = CGEvent(mouseEventSource: nil, mouseType: upType, mouseCursorPosition: CGPoint(x: x, y: y), mouseButton: btn) else {
            return ["ok": false, "reason": "event_create_failed"]
        }
        up.setIntegerValueField(.mouseEventClickState, value: Int64(max(1, min(clickState, 3))))
        up.post(tap: .cghidEventTap)
        return ["ok": true]
    }

    func dragTo(x: Double, y: Double, button: String) -> [String: Any] {
        let (btn, _, dragType, _) = buttonSpec(button)
        guard let dr = CGEvent(mouseEventSource: nil, mouseType: dragType, mouseCursorPosition: CGPoint(x: x, y: y), mouseButton: btn) else {
            return ["ok": false, "reason": "event_create_failed"]
        }
        dr.post(tap: .cghidEventTap)
        return ["ok": true]
    }

    // Pixel units follow a finger smoothly; line units (the planner's scroll) jump.
    func scrollPixels(x: Double, y: Double, dx: Int32, dy: Int32) -> [String: Any] {
        let pt = CGPoint(x: x, y: y)
        if let mv = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: .left) {
            mv.post(tap: .cghidEventTap)
        }
        guard let ev = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 2, wheel1: dy, wheel2: dx, wheel3: 0) else {
            return ["ok": false, "reason": "event_create_failed"]
        }
        ev.location = pt
        ev.post(tap: .cghidEventTap)
        return ["ok": true]
    }

    func drag(x1: Double, y1: Double, x2: Double, y2: Double, durationMs: Int = 180, button: String = "left") -> [String: Any] {
        return drawPath(points: [[x1, y1], [x2, y2]], durationMs: durationMs, button: button)
    }

    func drawPath(points: [[Double]], durationMs: Int = 260, button: String = "left") -> [String: Any] {
        let valid = points.compactMap { p -> CGPoint? in
            guard p.count >= 2 else { return nil }
            return CGPoint(x: p[0], y: p[1])
        }
        guard valid.count >= 2 else {
            return ["ok": false, "reason": "need_at_least_2_points"]
        }

        let (btn, downType, dragType, upType) = buttonSpec(button)
        let start = valid[0]
        if let mv = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: start, mouseButton: btn) {
            mv.post(tap: .cghidEventTap)
        }
        usleep(8_000)
        if let down = CGEvent(mouseEventSource: nil, mouseType: downType, mouseCursorPosition: start, mouseButton: btn) {
            down.setIntegerValueField(.mouseEventClickState, value: 1)
            down.post(tap: .cghidEventTap)
        }
        usleep(10_000)

        // Interpolate along segments so macOS drawing apps (Freeform/Preview/Excalidraw) render silky curves
        let clampedMs = max(40, min(durationMs, 2500))
        let targetSamples = max(valid.count, min(180, clampedMs / 6))
        var segLengths: [Double] = []
        var totalLen = 0.0
        for i in 0..<(valid.count - 1) {
            let d = hypot(Double(valid[i + 1].x - valid[i].x), Double(valid[i + 1].y - valid[i].y))
            segLengths.append(d)
            totalLen += d
        }

        let stepSleepUs = useconds_t(max(2_500, (clampedMs * 1000) / max(1, targetSamples)))
        var emitted = 0
        if totalLen < 1.0 {
            for pt in valid.dropFirst() {
                if let dr = CGEvent(mouseEventSource: nil, mouseType: dragType, mouseCursorPosition: pt, mouseButton: btn) {
                    dr.post(tap: .cghidEventTap)
                }
                emitted += 1
                usleep(stepSleepUs)
            }
        } else {
            for i in 0..<(valid.count - 1) {
                let p0 = valid[i]
                let p1 = valid[i + 1]
                let segN = max(1, Int(round((segLengths[i] / totalLen) * Double(targetSamples))))
                for s in 1...segN {
                    let t = Double(s) / Double(segN)
                    let pt = CGPoint(x: Double(p0.x) + (Double(p1.x) - Double(p0.x)) * t,
                                     y: Double(p0.y) + (Double(p1.y) - Double(p0.y)) * t)
                    if let dr = CGEvent(mouseEventSource: nil, mouseType: dragType, mouseCursorPosition: pt, mouseButton: btn) {
                        dr.post(tap: .cghidEventTap)
                    }
                    emitted += 1
                    usleep(stepSleepUs)
                }
            }
        }

        if let up = CGEvent(mouseEventSource: nil, mouseType: upType, mouseCursorPosition: valid.last!, mouseButton: btn) {
            up.setIntegerValueField(.mouseEventClickState, value: 1)
            up.post(tap: .cghidEventTap)
        }
        return ["ok": true, "points": valid.count, "emitted": emitted]
    }
}

// MARK: - 5c. App Discovery, Launch-and-Wait & Fresh Grounded Screenshot

func listInstalledAndRunningApps() -> [String: Any] {
    var running: [[String: Any]] = []
    for app in NSWorkspace.shared.runningApplications where app.activationPolicy == .regular {
        if let name = app.localizedName {
            running.append([
                "name": name,
                "bundle_id": app.bundleIdentifier ?? "",
                "active": app.isActive
            ])
        }
    }

    var installedSet = Set<String>()
    let fm = FileManager.default
    let dirs = ["/Applications", "/System/Applications", NSHomeDirectory() + "/Applications"]
    for d in dirs {
        if let items = try? fm.contentsOfDirectory(atPath: d) {
            for item in items where item.hasSuffix(".app") {
                installedSet.insert(String(item.dropLast(4)))
            }
        }
    }
    let installed = installedSet.sorted()
    return ["ok": true, "running": running, "installed": installed]
}

func captureFreshScreenshot(maxWidth: Int = 1152, quality: Int = 68) -> [String: Any] {
    let t0 = Date()
    let (lw, lh) = logicalDisplaySize()
    let tmpPath = NSTemporaryDirectory() + "airtap-shot-\(UUID().uuidString).jpg"
    defer { try? FileManager.default.removeItem(atPath: tmpPath) }

    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
    proc.arguments = ["-x", "-C", "-t", "jpg", tmpPath]
    proc.standardInput = FileHandle.nullDevice
    proc.standardOutput = FileHandle.nullDevice
    do {
        try proc.run()
        proc.waitUntilExit()
        if proc.terminationStatus != 0 {
            return ["ok": false, "error": "screencapture_failed:\(proc.terminationStatus)"]
        }
    } catch {
        return ["ok": false, "error": error.localizedDescription]
    }

    guard let rawUrl = URL(string: "file://" + tmpPath),
          var ciImg = CIImage(contentsOf: rawUrl) else {
        return ["ok": false, "error": "decode_failed"]
    }

    let clampedW = max(480, min(maxWidth, 1600))
    if ciImg.extent.width > CGFloat(clampedW) {
        let s = CGFloat(clampedW) / ciImg.extent.width
        ciImg = ciImg.transformed(by: CGAffineTransform(scaleX: s, y: s))
    }
    let ciCtx = CIContext(options: [.useSoftwareRenderer: false])
    let q = CGFloat(max(30, min(quality, 92))) / 100.0
    guard let jpeg = ciCtx.jpegRepresentation(
        of: ciImg,
        colorSpace: CGColorSpaceCreateDeviceRGB(),
        options: [kCGImageDestinationLossyCompressionQuality as CIImageRepresentationOption: q]
    ) else {
        return ["ok": false, "error": "jpeg_encode_failed"]
    }
    return [
        "ok": true,
        "b64": jpeg.base64EncodedString(),
        "mime": "image/jpeg",
        "img_w": Int(ciImg.extent.width),
        "img_h": Int(ciImg.extent.height),
        "screen_w": lw,
        "screen_h": lh,
        "ms": Int(Date().timeIntervalSince(t0) * 1000)
    ]
}

// MARK: - 6. Persistent JSON-RPC Daemon (`serve`)

/// The app in front right now, read on the main thread. `NSWorkspace.frontmostApplication` only updates
/// when the main run loop delivers activation notifications; with the main thread parked in `dispatchMain()`
/// it kept answering with the app that was in front when the daemon started: every launch waited out its
/// 2.2 s deadline and `open_url` picked the browser by a stale front app (2026-12-17). `serve` now runs the
/// main run loop; call this only from the serve queue, never from the main thread.
func liveFrontmostApplication() -> NSRunningApplication? {
    DispatchQueue.main.sync { NSWorkspace.shared.frontmostApplication }
}

/// Whether `app` is the one `open -a target` opened. The localized name alone misses on a non-English
/// Mac ("Calculator" is "Hesap Makinesi" in Turkish), which made every such launch wait out the full
/// 2.2 s deadline (action eval, 2026-12-17); the bundle's file name ("Calculator.app") is not localized.
func appMatches(_ app: NSRunningApplication, target: String) -> Bool {
    let names = [app.localizedName, app.bundleURL?.deletingPathExtension().lastPathComponent].compactMap { $0 }
    let wanted = (target as NSString).lastPathComponent.replacingOccurrences(of: ".app", with: "", options: .caseInsensitive)
    return names.contains { name in
        !name.isEmpty && (name.localizedCaseInsensitiveContains(wanted) || wanted.localizedCaseInsensitiveContains(name))
    }
}

private let appDirectories = [
    "/Applications", "/System/Applications", "/System/Applications/Utilities", NSHomeDirectory() + "/Applications",
]

/// The bundle path of the installed app whose localized name is `name` ("Hesap Makinesi" →
/// /System/Applications/Calculator.app). `open -a` only knows bundle file names, and the planner names apps
/// the way the user sees them: "Hesap Makinesi" failed with app_not_found and cost a 2.7 s re-plan (2026-12-17).
func appPathForLocalizedName(_ name: String) -> String? {
    let fm = FileManager.default
    let languages = userLanguageCodes()
    for dir in appDirectories {
        guard let items = try? fm.contentsOfDirectory(atPath: dir) else { continue }
        for item in items where item.hasSuffix(".app") {
            let path = dir + "/" + item
            let hit = localizedAppNames(appPath: path, languages: languages).contains {
                $0.compare(name, options: [.caseInsensitive, .diacriticInsensitive]) == .orderedSame
            }
            if hit { return path }
        }
    }
    return nil
}

/// The user's languages as bundle localization keys ("tr-TR" → "tr-TR", "tr"). A command-line tool has no
/// localizations of its own, so `FileManager.displayName` answers in English; the user's names come from here.
func userLanguageCodes() -> [String] {
    Locale.preferredLanguages.flatMap { code -> [String] in
        let base = String(code.split(separator: "-").first ?? Substring(code))
        return base == code ? [code] : [code, base]
    }
}

/// The app's display names in `languages`, from `InfoPlist.loctable` (system apps) or
/// `<lang>.lproj/InfoPlist.strings` (most other apps).
func localizedAppNames(appPath: String, languages: [String]) -> [String] {
    let res = appPath + "/Contents/Resources"
    let keys = ["CFBundleDisplayName", "CFBundleName"]
    var tables: [[String: Any]] = []
    if let data = FileManager.default.contents(atPath: res + "/InfoPlist.loctable"),
       let table = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any] {
        tables += languages.compactMap { table[$0] as? [String: Any] }
    }
    for lang in languages {
        if let data = FileManager.default.contents(atPath: "\(res)/\(lang).lproj/InfoPlist.strings"),
           let strings = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any] {
            tables.append(strings)
        }
    }
    return tables.flatMap { t in keys.compactMap { t[$0] as? String } }
}

/// Runs `open -a <app>` and returns its exit status.
func openApp(_ app: String) throws -> Int32 {
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/bin/open")
    proc.arguments = ["-a", app]
    proc.standardInput = FileHandle.nullDevice
    proc.standardOutput = FileHandle.nullDevice
    try proc.run()
    proc.waitUntilExit()
    return proc.terminationStatus
}

func focusMacOSApp(name: String, waitForWindow: Bool = true) -> [String: Any] {
    let target = name.trimmingCharacters(in: .whitespacesAndNewlines)
    if target.isEmpty { return ["ok": false, "reason": "empty_app"] }

    do {
        if try openApp(target) != 0 {
            guard let path = appPathForLocalizedName(target), try openApp(path) == 0 else {
                return ["ok": false, "reason": "app_not_found:\(target)"]
            }
        }
    } catch {
        return ["ok": false, "reason": error.localizedDescription]
    }

    if waitForWindow {
        let deadline = Date().addingTimeInterval(2.2)
        while Date() < deadline {
            if let front = liveFrontmostApplication(), appMatches(front, target: target) {
                usleep(120_000)
                return ["ok": true, "method": "launch_wait", "app": front.localizedName ?? target]
            }
            usleep(40_000)
        }
    }
    return ["ok": true, "method": "open_a", "app": target]
}

func openHttpUrl(urlStr: String) -> [String: Any] {
    guard let url = URL(string: urlStr.trimmingCharacters(in: .whitespacesAndNewlines)),
          let scheme = url.scheme?.lowercased(),
          (scheme == "http" || scheme == "https"),
          url.host != nil else {
        return ["ok": false, "reason": "blocked_url_scheme"]
    }
    // Open in the browser the user is looking at, not the system default: in Safari, a search opened in
    // Chrome looked like nothing happened (action eval, 2026-12-17).
    if let front = liveFrontmostApplication(),
       let bundle = front.bundleIdentifier, browserBundleIds.contains(bundle),
       let appURL = front.bundleURL {
        let sem = DispatchSemaphore(value: 0)
        var opened = false
        NSWorkspace.shared.open([url], withApplicationAt: appURL, configuration: NSWorkspace.OpenConfiguration()) { app, error in
            opened = app != nil && error == nil
            sem.signal()
        }
        _ = sem.wait(timeout: .now() + 3.0)
        return ["ok": opened, "url": url.absoluteString, "browser": bundle]
    }
    let ok = NSWorkspace.shared.open(url)
    return ["ok": ok, "url": url.absoluteString]
}

private let browserBundleIds: Set<String> = [
    "com.apple.Safari", "com.apple.SafariTechnologyPreview", "com.google.Chrome", "com.google.Chrome.beta",
    "company.thebrowser.Browser", "com.microsoft.edgemac", "com.brave.Browser", "org.mozilla.firefox",
]

func runServeLoop() {
    let ax = AXService()
    let kbd = KeyboardDriver()
    let mouse = MouseDriver()

    while let line = readLine(strippingNewline: true) {
        if line.isEmpty { continue }
        guard let rawData = line.data(using: .utf8),
              let req = (try? JSONSerialization.jsonObject(with: rawData, options: [])) as? [String: Any] else {
            jsonOut(["ok": false, "error": "invalid_json"])
            continue
        }

        let reqId = req["id"] ?? 0
        let op = req["op"] as? String ?? ""
        var res: [String: Any]

        switch op {
        case "ping":
            let (w, h) = logicalDisplaySize()
            res = ["ok": true, "screen_w": w, "screen_h": h]

        case "front_app":
            if let info = ax.frontmostAppElement() {
                res = ["ok": true, "front_app": info.name, "bundle_id": info.bundleId, "pid": Int(info.pid)]
            } else {
                res = ["ok": false, "front_app": "Unknown", "bundle_id": ""]
            }

        case "ax_tree":
            let maxNodes = req["max_nodes"] as? Int ?? 40
            res = ax.collectTree(maxNodes: max(1, min(maxNodes, 200)))

        case "hit_test":
            let x = req["x"] as? Int ?? 0
            let y = req["y"] as? Int ?? 0
            res = ax.hitTest(x: x, y: y)

        case "press_at":
            let x = req["x"] as? Int ?? 0
            let y = req["y"] as? Int ?? 0
            let title = req["expected_title"] as? String ?? ""
            let role = req["expected_role"] as? String ?? ""
            res = ax.pressAt(x: x, y: y, expectedTitle: title, expectedRole: role)

        case "type_fast":
            let text = req["text"] as? String ?? ""
            let enter = req["enter"] as? Bool ?? false
            res = kbd.typeFast(text: text, enter: enter)

        case "hotkey":
            let keys = req["keys"] as? [String] ?? []
            res = kbd.pressHotkey(keys: keys)

        case "focus_app", "launch_app":
            let app = req["app"] as? String ?? ""
            res = focusMacOSApp(name: app, waitForWindow: true)

        case "list_apps":
            res = listInstalledAndRunningApps()

        case "mouse_click":
            let x = (req["x"] as? NSNumber)?.doubleValue ?? 0
            let y = (req["y"] as? NSNumber)?.doubleValue ?? 0
            let btn = req["button"] as? String ?? "left"
            let clicks = req["clicks"] as? Int ?? 1
            let mods = req["modifiers"] as? [String] ?? []
            res = mouse.click(x: x, y: y, button: btn, clicks: clicks, modifiers: mods)

        case "mouse_press", "mouse_release":
            guard let x = (req["x"] as? NSNumber)?.doubleValue, let y = (req["y"] as? NSNumber)?.doubleValue,
                  let btn = req["button"] as? String, let state = req["click_state"] as? Int else {
                res = ["ok": false, "reason": "need x, y, button, click_state"]
                break
            }
            res = op == "mouse_press"
                ? mouse.press(x: x, y: y, button: btn, clickState: state)
                : mouse.release(x: x, y: y, button: btn, clickState: state)

        case "mouse_drag_to":
            guard let x = (req["x"] as? NSNumber)?.doubleValue, let y = (req["y"] as? NSNumber)?.doubleValue,
                  let btn = req["button"] as? String else {
                res = ["ok": false, "reason": "need x, y, button"]
                break
            }
            res = mouse.dragTo(x: x, y: y, button: btn)

        case "scroll_px":
            guard let x = (req["x"] as? NSNumber)?.doubleValue, let y = (req["y"] as? NSNumber)?.doubleValue,
                  let dx = (req["dx"] as? NSNumber)?.int32Value, let dy = (req["dy"] as? NSNumber)?.int32Value else {
                res = ["ok": false, "reason": "need x, y, dx, dy"]
                break
            }
            res = mouse.scrollPixels(x: x, y: y, dx: dx, dy: dy)

        case "drag":
            let x1 = (req["x1"] as? NSNumber)?.doubleValue ?? 0
            let y1 = (req["y1"] as? NSNumber)?.doubleValue ?? 0
            let x2 = (req["x2"] as? NSNumber)?.doubleValue ?? 0
            let y2 = (req["y2"] as? NSNumber)?.doubleValue ?? 0
            let dur = req["duration_ms"] as? Int ?? 180
            let btn = req["button"] as? String ?? "left"
            res = mouse.drag(x1: x1, y1: y1, x2: x2, y2: y2, durationMs: dur, button: btn)

        case "draw_path":
            let rawPts = req["points"] as? [[Any]] ?? []
            let pts: [[Double]] = rawPts.compactMap { pair in
                guard pair.count >= 2,
                      let px = (pair[0] as? NSNumber)?.doubleValue,
                      let py = (pair[1] as? NSNumber)?.doubleValue else { return nil }
                return [px, py]
            }
            let dur = req["duration_ms"] as? Int ?? 260
            let btn = req["button"] as? String ?? "left"
            res = mouse.drawPath(points: pts, durationMs: dur, button: btn)

        case "pointer_get":
            // Global display coordinates, top-left origin: the space every injected event uses.
            if let loc = CGEvent(source: nil)?.location {
                res = ["ok": true, "x": Double(loc.x), "y": Double(loc.y)]
            } else {
                res = ["ok": false, "reason": "event_create_failed"]
            }

        case "pointer_move":
            // A posted mouseMoved (not CGWarpMouseCursorPosition, which suppresses the user's
            // own mouse input for ~250ms after the warp).
            let x = (req["x"] as? NSNumber)?.doubleValue ?? 0
            let y = (req["y"] as? NSNumber)?.doubleValue ?? 0
            if let mv = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved,
                                mouseCursorPosition: CGPoint(x: x, y: y), mouseButton: .left) {
                mv.post(tap: .cghidEventTap)
                res = ["ok": true]
            } else {
                res = ["ok": false, "reason": "event_create_failed"]
            }

        case "screenshot":
            let maxW = req["max_width"] as? Int ?? 1152
            let q = req["quality"] as? Int ?? 68
            res = captureFreshScreenshot(maxWidth: maxW, quality: q)

        case "open_url":
            let url = req["url"] as? String ?? ""
            res = openHttpUrl(urlStr: url)

        case "ocr":
            let level = req["level"] as? String ?? "fast"
            let sem = DispatchSemaphore(value: 0)
            var out: [String: Any] = [:]
            Task {
                out = await performFastOCR(level: level)
                sem.signal()
            }
            sem.wait()
            res = out

        default:
            res = ["ok": false, "error": "unknown_op:\(op)"]
        }

        res["id"] = reqId
        jsonOut(res)
    }
}

// MARK: - Main Entrypoint

let args = CommandLine.arguments
let cmd = args.count > 1 ? args[1] : "info"

switch cmd {
case "info":
    let (w, h) = logicalDisplaySize()
    let screenOk = CGPreflightScreenCaptureAccess()
    let axOk = AXIsProcessTrusted()
    let inputOk = CGPreflightListenEventAccess()
    jsonOut([
        "ok": (w > 0 && h > 0),
        "arch": "arm64",
        "screen_w": w,
        "screen_h": h,
        "screen_recording": screenOk,
        "accessibility": axOk,
        "input_monitoring": inputOk,
        "engine": "ScreenCaptureKit+Vision+AX+Daemon"
    ])

case "ocr":
    let level = args.contains("--accurate") ? "accurate" : "fast"
    let sem = DispatchSemaphore(value: 0)
    Task {
        let out = await performFastOCR(level: level)
        jsonOut(out)
        sem.signal()
    }
    sem.wait()

case "ax-press":
    let title = args.count > 2 ? args[2] : ""
    let role = args.count > 3 ? args[3] : ""
    runLegacyAXPress(titleQuery: title, roleQuery: role)

case "watch-esc":
    runWatchEsc()

case "serve":
    DispatchQueue(label: "ai.airtap.serve", qos: .userInteractive).async {
        runServeLoop()
        exit(0)
    }
    // A real main run loop (not `dispatchMain()`): NSWorkspace delivers app activations through it, so
    // `frontmostApplication` stays current. It also drains the main queue like `dispatchMain()` did.
    RunLoop.main.run()

case "stream-h264":
    // Decision 0002: low-latency H.264 for clients that decode it with WebCodecs.
    guard args.count > 4, let fps = Int(args[2]), let maxW = Int(args[3]), let bitrate = Int(args[4]) else {
        fputs("Usage: airtap-mac stream-h264 <fps> <maxWidth> <bitrate>\n", stderr)
        exit(2)
    }
    let h264 = H264StreamRunner(fps: fps, maxWidth: maxW, bitrate: bitrate)
    Task {
        await h264.start()
    }
    dispatchMain()

case "stream":
    let fps = args.count > 2 ? (Int(args[2]) ?? 12) : 12
    let maxW = args.count > 3 ? (Int(args[3]) ?? 1280) : 1280
    let quality = args.count > 4 ? (Int(args[4]) ?? 65) : 65
    let runner = LiveStreamRunner(fps: fps, maxWidth: maxW, quality: quality)
    Task {
        await runner.start()
    }
    dispatchMain()

default:
    fputs("Usage: airtap-mac [info | serve | ocr [--accurate] | ax-press <title> [role] | watch-esc | stream [fps] [maxW] [quality] | stream-h264 <fps> <maxW> <bitrate>]\n", stderr)
    exit(2)
}

@preconcurrency import AVFoundation
import SwiftUI
import UIKit

struct QRScannerView: View {
    var onCodeScanned: (String) -> Bool
    @State private var authStatus = AVCaptureDevice.authorizationStatus(for: .video)

    var body: some View {
        ZStack {
            if authStatus == .authorized {
                QRScannerRepresentable(onCodeScanned: onCodeScanned)
            } else if authStatus == .notDetermined {
                Color.black
                    .overlay {
                        VStack(spacing: 10) {
                            ProgressView().tint(.white)
                            Text("Kamera izni bekleniyor...")
                                .font(.system(size: 12.5, weight: .medium))
                                .foregroundStyle(.white.opacity(0.75))
                        }
                    }
                    .task {
                        let ok = await AVCaptureDevice.requestAccess(for: .video)
                        authStatus = ok ? .authorized : .denied
                    }
            } else {
                Color.black
                    .overlay {
                        VStack(spacing: 12) {
                            Image(systemName: "camera.fill")
                                .font(.system(size: 26))
                                .foregroundStyle(.white.opacity(0.7))
                            Text("QR okutmak için kamera izni gerekli")
                                .font(.system(size: 12.5, weight: .medium))
                                .foregroundStyle(.white.opacity(0.75))
                                .multilineTextAlignment(.center)
                            Button("Ayarları Aç") {
                                if let url = URL(string: UIApplication.openSettingsURLString) {
                                    UIApplication.shared.open(url)
                                }
                            }
                            .font(.system(size: 12.5, weight: .semibold))
                            .foregroundStyle(.black)
                            .padding(.horizontal, 14)
                            .padding(.vertical, 7)
                            .background(.white, in: Capsule())
                        }
                        .padding()
                    }
            }
        }
    }
}

private struct QRScannerRepresentable: UIViewControllerRepresentable {
    var onCodeScanned: (String) -> Bool

    func makeUIViewController(context: Context) -> QRScannerController {
        let vc = QRScannerController()
        vc.onCodeScanned = onCodeScanned
        return vc
    }

    func updateUIViewController(_ uiViewController: QRScannerController, context: Context) {}
}

final class QRScannerController: UIViewController {
    var onCodeScanned: ((String) -> Bool)?

    private nonisolated(unsafe) let session = AVCaptureSession()
    private var previewLayer: AVCaptureVideoPreviewLayer?
    private var didEmit = false

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .black
        configureSession()
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        previewLayer?.frame = view.bounds
    }

    override func viewWillAppear(_ animated: Bool) {
        super.viewWillAppear(animated)
        didEmit = false
        let capSession = session
        if !capSession.isRunning {
            DispatchQueue.global(qos: .userInitiated).async {
                capSession.startRunning()
            }
        }
    }

    override func viewWillDisappear(_ animated: Bool) {
        super.viewWillDisappear(animated)
        let capSession = session
        if capSession.isRunning {
            DispatchQueue.global(qos: .userInitiated).async {
                capSession.stopRunning()
            }
        }
    }

    private func configureSession() {
        guard
            let device = AVCaptureDevice.default(for: .video),
            let input = try? AVCaptureDeviceInput(device: device),
            session.canAddInput(input)
        else { return }
        session.addInput(input)

        let output = AVCaptureMetadataOutput()
        guard session.canAddOutput(output) else { return }
        session.addOutput(output)
        output.setMetadataObjectsDelegate(self, queue: .main)
        output.metadataObjectTypes = [.qr]

        let preview = AVCaptureVideoPreviewLayer(session: session)
        preview.videoGravity = .resizeAspectFill
        preview.frame = view.bounds
        view.layer.addSublayer(preview)
        previewLayer = preview
    }

    @MainActor
    fileprivate func handleScannedValue(_ val: String) {
        guard !didEmit, val.contains("token=") else { return }
        didEmit = true
        let accepted = onCodeScanned?(val) ?? false
        if accepted {
            let capSession = session
            DispatchQueue.global(qos: .userInitiated).async {
                capSession.stopRunning()
            }
        } else {
            // Rejected code: keep the camera live and allow the next scan after a short pause.
            UINotificationFeedbackGenerator().notificationOccurred(.error)
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) { [weak self] in
                self?.didEmit = false
            }
        }
    }
}

extension QRScannerController: AVCaptureMetadataOutputObjectsDelegate {
    nonisolated func metadataOutput(
        _ output: AVCaptureMetadataOutput,
        didOutput metadataObjects: [AVMetadataObject],
        from connection: AVCaptureConnection
    ) {
        let values = metadataObjects.compactMap { ($0 as? AVMetadataMachineReadableCodeObject)?.stringValue }
        guard let matched = values.first(where: { $0.contains("token=") }) else { return }
        Task { @MainActor [weak self] in
            self?.handleScannedValue(matched)
        }
    }
}

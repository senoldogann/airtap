import Foundation
import UIKit
import UserNotifications

/// Delivers local notifications for risk-2 approval requests with the step screenshot
/// and resolves them over REST so Approve / Deny works from the iOS lock screen even
/// while the WebSocket is suspended in the background.
final class ApprovalNotifier: NSObject, UNUserNotificationCenterDelegate {
    static let shared = ApprovalNotifier()

    static let categoryId = "AIRTAP_APPROVAL"
    static let approveActionId = "APPROVE_ACTION"
    static let denyActionId = "DENY_ACTION"

    private static let approvalIdKey = "approval_id"
    private static let savedURLKey = "airtap_ios_pairing_url"
    private static let requestIdPrefix = "airtap.approval."

    private let lock = NSLock()
    private var serverBaseURL: URL?
    private var authToken: String = ""
    private var registered = false

    var onDecisionSent: ((String, Bool) -> Void)?

    private override init() {
        super.init()
    }

    func register() {
        lock.lock()
        let alreadyRegistered = registered
        registered = true
        lock.unlock()
        guard !alreadyRegistered else { return }

        let center = UNUserNotificationCenter.current()
        center.delegate = self

        let approveAction = UNNotificationAction(
            identifier: Self.approveActionId,
            title: "Onayla",
            options: [.authenticationRequired]
        )
        let denyAction = UNNotificationAction(
            identifier: Self.denyActionId,
            title: "Reddet",
            options: [.destructive]
        )
        let category = UNNotificationCategory(
            identifier: Self.categoryId,
            actions: [approveAction, denyAction],
            intentIdentifiers: [],
            options: []
        )
        center.setNotificationCategories([category])
        center.requestAuthorization(options: [.alert, .sound, .badge]) { _, _ in }
    }

    func configure(baseURL: URL, token: String) {
        lock.lock()
        serverBaseURL = baseURL
        authToken = token
        lock.unlock()
    }

    func clearConfiguration() {
        lock.lock()
        serverBaseURL = nil
        authToken = ""
        lock.unlock()
    }

    func scheduleApprovalNotification(for item: ApprovalItem) {
        guard !item.approvalId.isEmpty else { return }
        register()

        let content = UNMutableNotificationContent()
        content.title = item.title.isEmpty ? "Kritik Aksiyon" : item.title
        content.body = item.detail
        content.sound = .default
        content.categoryIdentifier = Self.categoryId
        content.userInfo = [Self.approvalIdKey: item.approvalId]

        if let b64 = item.screenshotB64, !b64.isEmpty,
           let attachment = Self.makeImageAttachment(
               approvalId: item.approvalId,
               base64: b64,
               mime: item.screenshotMime
           ) {
            content.attachments = [attachment]
        }

        let request = UNNotificationRequest(
            identifier: Self.requestIdPrefix + item.approvalId,
            content: content,
            trigger: nil
        )
        UNUserNotificationCenter.current().add(request) { _ in }
    }

    func cancelApprovalNotification(approvalId: String) {
        guard !approvalId.isEmpty else { return }
        let identifier = Self.requestIdPrefix + approvalId
        let center = UNUserNotificationCenter.current()
        center.removePendingNotificationRequests(withIdentifiers: [identifier])
        center.removeDeliveredNotifications(withIdentifiers: [identifier])
    }

    // MARK: - UNUserNotificationCenterDelegate

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .sound])
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        let approved: Bool
        switch response.actionIdentifier {
        case Self.approveActionId:
            approved = true
        case Self.denyActionId:
            approved = false
        default:
            completionHandler()
            return
        }

        guard let approvalId = response.notification.request.content.userInfo[Self.approvalIdKey] as? String,
              !approvalId.isEmpty else {
            completionHandler()
            return
        }

        sendDecision(approvalId: approvalId, approved: approved, completion: completionHandler)
    }

    // MARK: - Private Helpers

    private func resolveCredentials() -> (URL, String)? {
        lock.lock()
        let base = serverBaseURL
        let tok = authToken
        lock.unlock()

        if let base, !tok.isEmpty {
            return (base, tok)
        }

        guard let raw = UserDefaults.standard.string(forKey: Self.savedURLKey),
              let url = URL(string: raw.trimmingCharacters(in: .whitespacesAndNewlines)),
              let comps = URLComponents(url: url, resolvingAgainstBaseURL: false),
              let scheme = comps.scheme?.lowercased(),
              (scheme == "http" || scheme == "https"),
              let host = comps.host, !host.isEmpty,
              let tokenVal = comps.queryItems?.first(where: { $0.name == "token" })?.value,
              !tokenVal.isEmpty else {
            return nil
        }

        var baseComps = URLComponents()
        baseComps.scheme = scheme
        baseComps.host = host
        baseComps.port = comps.port
        guard let cleanBase = baseComps.url else { return nil }
        return (cleanBase, tokenVal)
    }

    private func sendDecision(approvalId: String, approved: Bool, completion: @escaping () -> Void) {
        guard let (baseURL, token) = resolveCredentials(),
              var comps = URLComponents(url: baseURL, resolvingAgainstBaseURL: false) else {
            completion()
            return
        }

        let safeId = approvalId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? approvalId
        comps.path = "/api/approvals/\(safeId)"
        guard let endpoint = comps.url else {
            completion()
            return
        }

        var req = URLRequest(url: endpoint)
        req.httpMethod = "POST"
        req.timeoutInterval = 10
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["approved": approved])

        let callback = onDecisionSent
        URLSession.shared.dataTask(with: req) { _, _, _ in
            DispatchQueue.main.async {
                callback?(approvalId, approved)
                completion()
            }
        }.resume()
    }

    private static func makeImageAttachment(approvalId: String, base64: String, mime: String) -> UNNotificationAttachment? {
        guard let rawData = Data(base64Encoded: base64, options: .ignoreUnknownCharacters), !rawData.isEmpty else {
            return nil
        }

        let jpegData: Data
        if mime.lowercased() == "image/jpeg" {
            jpegData = rawData
        } else if let image = UIImage(data: rawData), let converted = image.jpegData(compressionQuality: 0.78) {
            jpegData = converted
        } else {
            jpegData = rawData
        }

        let filename = "airtap-approval-\(approvalId)-\(UUID().uuidString).jpg"
        let tempURL = FileManager.default.temporaryDirectory.appendingPathComponent(filename)
        do {
            try jpegData.write(to: tempURL, options: .atomic)
            return try UNNotificationAttachment(identifier: "screenshot-\(approvalId)", url: tempURL, options: nil)
        } catch {
            try? FileManager.default.removeItem(at: tempURL)
            return nil
        }
    }
}

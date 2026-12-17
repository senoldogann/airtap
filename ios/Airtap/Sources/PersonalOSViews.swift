import SwiftUI

// MARK: - Personal OS Lightweight View Models

enum PersonalOSTab: String, CaseIterable, Identifiable {
    case scheduler = "Zamanlayıcı"
    case vault = "Kasa"
    case memory = "Hafıza"
    case agents = "Ajanlar"

    var id: String { rawValue }
}

struct PersonalOSScheduledJob: Identifiable, Sendable {
    let id: String
    let title: String
    let cadenceLabel: String
    let nextRunLabel: String
    var isEnabled: Bool
    let agentRole: String
}

struct PersonalOSVaultRef: Identifiable, Sendable {
    let id: String
    let refUri: String
    let label: String
    let category: String
    let allowedDomains: [String]
    let requiresBiometrics: Bool
}

struct PersonalOSHandoffRequest: Identifiable, Sendable {
    let id: String
    let domain: String
    let reasonLabel: String
    let title: String
    let instructions: String
    let remainSeconds: Int?
}

struct PersonalOSMemorySkill: Identifiable, Sendable {
    let id: String
    let title: String
    let summary: String
    let isVerified: Bool
    let replaySpeedMs: Int?
}

struct PersonalOSAgentStatus: Identifiable, Sendable {
    let id: String
    let displayName: String
    let laneLabel: String
    let effectiveModel: String
    let requiresVerifier: Bool
}

// MARK: - Personal OS Sheet View

struct PersonalOSSheetView: View {
    @Binding var jobs: [PersonalOSScheduledJob]
    let vaultRefs: [PersonalOSVaultRef]
    let memorySkills: [PersonalOSMemorySkill]
    let agents: [PersonalOSAgentStatus]
    let onToggleJob: (String, Bool) -> Void
    let onClose: () -> Void

    @State private var selectedTab: PersonalOSTab = .scheduler
    @State private var searchQuery: String = ""

    var body: some View {
        NavigationStack {
            VStack(spacing: 14) {
                Picker("Kişisel OS", selection: $selectedTab) {
                    ForEach(PersonalOSTab.allCases) { tab in
                        Text(tab.rawValue).tag(tab)
                    }
                }
                .pickerStyle(.segmented)
                .padding(.horizontal, 16)

                ScrollView {
                    LazyVStack(spacing: 12) {
                        switch selectedTab {
                        case .scheduler:
                            schedulerList
                        case .vault:
                            vaultList
                        case .memory:
                            memoryList
                        case .agents:
                            agentsList
                        }
                    }
                    .padding(.horizontal, 16)
                    .padding(.bottom, 24)
                }
            }
            .padding(.top, 12)
            .navigationTitle("Kişisel OS")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Kapat", action: onClose)
                        .fontWeight(.semibold)
                }
            }
        }
    }

    @ViewBuilder
    private var schedulerList: some View {
        ForEach($jobs) { $job in
            HStack(spacing: 12) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(job.title)
                        .font(.system(size: 15, weight: .semibold, design: .rounded))
                    Text("\(job.cadenceLabel) · Sonraki: \(job.nextRunLabel)")
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)
                    Text("Ajan: \(job.agentRole)")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(.secondary)
                }
                Spacer(minLength: 8)
                Toggle("", isOn: Binding(
                    get: { job.isEnabled },
                    set: { newValue in
                        job.isEnabled = newValue
                        onToggleJob(job.id, newValue)
                    }
                ))
                .labelsHidden()
            }
            .padding(14)
            .liquidGlass(in: RoundedRectangle(cornerRadius: 20, style: .continuous))
        }
    }

    @ViewBuilder
    private var vaultList: some View {
        Text("Ham parolalar modele gönderilmez; yalnızca opak vault:// referansları kullanılır.")
            .font(.system(size: 12))
            .foregroundStyle(.secondary)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 4)

        ForEach(vaultRefs) { item in
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text(item.label)
                        .font(.system(size: 15, weight: .semibold, design: .rounded))
                    Spacer()
                    Text(item.requiresBiometrics ? "Face ID" : "İzinli")
                        .font(.system(size: 11, weight: .semibold))
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(Color.white.opacity(0.12), in: Capsule())
                }
                Text(item.refUri)
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(.secondary)
                Text(item.allowedDomains.joined(separator: " · "))
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
            }
            .padding(14)
            .liquidGlass(in: RoundedRectangle(cornerRadius: 20, style: .continuous))
        }
    }

    @ViewBuilder
    private var memoryList: some View {
        TextField("Beceri veya hafıza ara...", text: $searchQuery)
            .textFieldStyle(.roundedBorder)

        let filtered = memorySkills.filter { item in
            searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ||
            item.title.localizedCaseInsensitiveContains(searchQuery) ||
            item.summary.localizedCaseInsensitiveContains(searchQuery)
        }

        ForEach(filtered) { item in
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text(item.title)
                        .font(.system(size: 15, weight: .semibold, design: .rounded))
                    Spacer()
                    let badge = item.isVerified
                        ? (item.replaySpeedMs.map { "Doğrulandı · \($0) ms" } ?? "Doğrulandı")
                        : "Taslak"
                    Text(badge)
                        .font(.system(size: 11, weight: .semibold))
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(
                            (item.isVerified ? Color.green : Color.gray).opacity(0.24),
                            in: Capsule()
                        )
                }
                Text(item.summary)
                    .font(.system(size: 13))
                    .foregroundStyle(.secondary)
            }
            .padding(14)
            .liquidGlass(in: RoundedRectangle(cornerRadius: 20, style: .continuous))
        }
    }

    @ViewBuilder
    private var agentsList: some View {
        ForEach(agents) { agent in
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text(agent.displayName)
                        .font(.system(size: 15, weight: .semibold, design: .rounded))
                    Spacer()
                    Text(agent.laneLabel)
                        .font(.system(size: 11, weight: .semibold))
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(Color.white.opacity(0.12), in: Capsule())
                }
                Text(agent.effectiveModel)
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(.secondary)
                if agent.requiresVerifier {
                    Text("Doğrulayıcı kapısı aktif")
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                }
            }
            .padding(14)
            .liquidGlass(in: RoundedRectangle(cornerRadius: 20, style: .continuous))
        }
    }
}

// MARK: - iPhone Human Handoff Banner View

struct HandoffBannerView: View {
    let request: PersonalOSHandoffRequest
    let onComplete: () -> Void
    let onCancel: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text("\(request.reasonLabel) · \(request.domain)")
                    .font(.system(size: 12, weight: .semibold, design: .rounded))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(Color.orange.opacity(0.26), in: Capsule())
                Spacer()
                if let remain = request.remainSeconds {
                    Text("\(remain) sn")
                        .font(.system(size: 12, weight: .medium).monospacedDigit())
                        .foregroundStyle(.secondary)
                }
            }

            Text(request.title)
                .font(.system(size: 17, weight: .semibold, design: .rounded))

            Text(request.instructions)
                .font(.system(size: 14))
                .foregroundStyle(.secondary)

            SlideToConfirmView(
                title: "Doğrulamayı tamamladım, devam et",
                onConfirm: onComplete
            )

            Button(action: onCancel) {
                Text("İptal")
                    .font(.system(size: 15, weight: .semibold, design: .rounded))
                    .frame(maxWidth: .infinity)
                    .frame(height: 42)
                    .background(Color.white.opacity(0.10), in: Capsule())
            }
            .buttonStyle(.plain)
        }
        .padding(18)
        .liquidGlass(in: RoundedRectangle(cornerRadius: 26, style: .continuous), tint: Color.black.opacity(0.32))
    }
}

// MARK: - Vault Approval Card View

struct VaultApprovalCardView: View {
    let refUri: String
    let label: String
    let targetDomain: String
    let scope: String
    let onApprove: () -> Void
    let onCancel: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text("Kasa Onayı")
                    .font(.system(size: 12, weight: .semibold, design: .rounded))
                    .foregroundStyle(.secondary)
                Spacer()
                Text(targetDomain)
                    .font(.system(size: 12, weight: .semibold))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(Color.blue.opacity(0.24), in: Capsule())
            }

            VStack(alignment: .leading, spacing: 4) {
                Text(label)
                    .font(.system(size: 17, weight: .semibold, design: .rounded))
                Text(refUri)
                    .font(.system(size: 13, design: .monospaced))
                    .foregroundStyle(.secondary)
                Text("Kapsam: \(scope)")
                    .font(.system(size: 12))
                    .foregroundStyle(.secondary)
            }

            SlideToConfirmView(
                title: "Otomatik doldurmayı onayla",
                onConfirm: onApprove
            )

            Button(action: onCancel) {
                Text("İptal")
                    .font(.system(size: 15, weight: .semibold, design: .rounded))
                    .frame(maxWidth: .infinity)
                    .frame(height: 42)
                    .background(Color.white.opacity(0.10), in: Capsule())
            }
            .buttonStyle(.plain)
        }
        .padding(18)
        .liquidGlass(in: RoundedRectangle(cornerRadius: 26, style: .continuous), tint: Color.black.opacity(0.32))
    }
}

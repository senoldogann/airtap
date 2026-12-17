// AirtapVaultBridge.swift — Self-contained macOS Keychain, CryptoKit & LocalAuthentication CLI helper.
//
// Reads a single JSON request from stdin and writes a single JSON response to stdout.
// Never implements custom cryptography: delegates exclusively to Apple Security (Keychain),
// CryptoKit (AES-GCM), and LocalAuthentication (Touch ID / Face ID / Apple Watch).
//
// Build on macOS:
//   swiftc -O native/AirtapVaultBridge.swift -o native/AirtapVaultBridge \
//     -framework Foundation -framework Security -framework CryptoKit -framework LocalAuthentication

import CryptoKit
import Foundation
import LocalAuthentication
import Security

private let vaultService = "com.airtap.vault"
private let docKeyService = "com.airtap.vault.doc_keys"

private struct VaultRefMetadata: Codable {
    let ref: String
    let category: String
    let alias: String
    let label: String
    let allowed_domains: [String]
    let require_biometric: Bool
    let updated_ms: Int64
}

private struct BridgeRequest: Decodable {
    let op: String
    let ref: String?
    let category: String?
    let alias: String?
    let label: String?
    let allowed_domains: [String]?
    let require_biometric: Bool?
    let updated_ms: Int64?
    let value: String?
    let reason: String?
    let plaintext_b64: String?
    let sealed_b64: String?
}

private func writeJSON(_ dict: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: dict, options: []),
          let str = String(data: data, encoding: .utf8)
    else {
        fputs("{\"ok\":false,\"error\":\"json_encode_failed\"}\n", stdout)
        return
    }
    fputs(str + "\n", stdout)
}

private func fail(_ message: String) -> Never {
    writeJSON(["ok": false, "error": message])
    exit(0)
}

private func authenticateBiometric(reason: String) -> (Bool, LAContext?, String?) {
    let context = LAContext()
    var authError: NSError?
    let policy: LAPolicy = .deviceOwnerAuthenticationWithBiometricsOrWatch
    guard context.canEvaluatePolicy(policy, error: &authError) else {
        return (false, nil, authError?.localizedDescription ?? "biometrics_unavailable")
    }

    let semaphore = DispatchSemaphore(value: 0)
    var succeeded = false
    var evalErrorMessage: String?

    context.evaluatePolicy(policy, localizedReason: reason) { ok, err in
        succeeded = ok
        if let err = err {
            evalErrorMessage = err.localizedDescription
        }
        semaphore.signal()
    }
    semaphore.wait()
    return (succeeded, succeeded ? context : nil, evalErrorMessage)
}

private func handleListRefs() {
    let query: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: vaultService,
        kSecReturnAttributes as String: true,
        kSecReturnData as String: false,
        kSecMatchLimit as String: kSecMatchLimitAll,
    ]

    var result: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &result)
    if status == errSecItemNotFound {
        writeJSON(["ok": true, "refs": []])
        return
    }
    guard status == errSecSuccess, let items = result as? [[String: Any]] else {
        fail("keychain_list_failed:\(status)")
    }

    let decoder = JSONDecoder()
    var refs: [[String: Any]] = []
    for item in items {
        guard let generic = item[kSecAttrGeneric as String] as? Data,
              let meta = try? decoder.decode(VaultRefMetadata.self, from: generic)
        else {
            continue
        }
        refs.append([
            "ref": meta.ref,
            "category": meta.category,
            "alias": meta.alias,
            "label": meta.label,
            "allowed_domains": meta.allowed_domains,
            "require_biometric": meta.require_biometric,
            "updated_ms": meta.updated_ms,
        ])
    }
    refs.sort { (($0["ref"] as? String) ?? "") < (($1["ref"] as? String) ?? "") }
    writeJSON(["ok": true, "refs": refs])
}

private func handleStore(_ req: BridgeRequest) {
    guard let ref = req.ref,
          let category = req.category,
          let alias = req.alias,
          let value = req.value
    else {
        fail("missing_required_fields")
    }
    guard ref == "vault://\(category)/\(alias)" else {
        fail("invalid_vault_ref")
    }
    guard let secretData = value.data(using: .utf8) else {
        fail("utf8_encode_failed")
    }

    let requireBiometric = req.require_biometric ?? true
    let meta = VaultRefMetadata(
        ref: ref,
        category: category,
        alias: alias,
        label: req.label ?? alias,
        allowed_domains: req.allowed_domains ?? [],
        require_biometric: requireBiometric,
        updated_ms: req.updated_ms ?? Int64(Date().timeIntervalSince1970 * 1000)
    )
    guard let metaData = try? JSONEncoder().encode(meta) else {
        fail("metadata_encode_failed")
    }

    // Remove any existing item for this ref before adding the updated secret.
    let deleteQuery: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: vaultService,
        kSecAttrAccount as String: ref,
    ]
    SecItemDelete(deleteQuery as CFDictionary)

    var addQuery: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: vaultService,
        kSecAttrAccount as String: ref,
        kSecAttrLabel as String: meta.label,
        kSecAttrGeneric as String: metaData,
        kSecValueData as String: secretData,
    ]

    if requireBiometric {
        var acError: Unmanaged<CFError>?
        if let accessControl = SecAccessControlCreateWithFlags(
            kCFAllocatorDefault,
            kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
            .biometryCurrentSet,
            &acError
        ) {
            addQuery[kSecAttrAccessControl as String] = accessControl
        } else {
            addQuery[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
        }
    } else {
        addQuery[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
    }

    let status = SecItemAdd(addQuery as CFDictionary, nil)
    guard status == errSecSuccess else {
        fail("keychain_store_failed:\(status)")
    }
    writeJSON(["ok": true, "ref": ref])
}

private func handleResolve(_ req: BridgeRequest) {
    guard let ref = req.ref else {
        fail("missing_ref")
    }

    let requireBiometric = req.require_biometric ?? true
    var authContext: LAContext?
    if requireBiometric {
        let reason = req.reason ?? "Authorize Airtap Vault access for \(ref)"
        let (ok, ctx, errMsg) = authenticateBiometric(reason: reason)
        guard ok else {
            fail("biometric_denied:\(errMsg ?? "cancelled")")
        }
        authContext = ctx
    }

    var query: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: vaultService,
        kSecAttrAccount as String: ref,
        kSecReturnData as String: true,
        kSecMatchLimit as String: kSecMatchLimitOne,
    ]
    if let ctx = authContext {
        query[kSecUseAuthenticationContext as String] = ctx
    }

    var result: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &result)
    if status == errSecItemNotFound {
        fail("not_found")
    }
    guard status == errSecSuccess,
          let data = result as? Data,
          let secret = String(data: data, encoding: .utf8)
    else {
        fail("keychain_resolve_failed:\(status)")
    }
    writeJSON(["ok": true, "value": secret])
}

private func loadOrCreateDocumentKey(ref: String, createIfMissing: Bool, authContext: LAContext?) -> SymmetricKey? {
    var query: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: docKeyService,
        kSecAttrAccount as String: ref,
        kSecReturnData as String: true,
        kSecMatchLimit as String: kSecMatchLimitOne,
    ]
    if let ctx = authContext {
        query[kSecUseAuthenticationContext as String] = ctx
    }

    var result: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &result)
    if status == errSecSuccess, let keyData = result as? Data {
        return SymmetricKey(data: keyData)
    }
    guard createIfMissing else {
        return nil
    }

    let newKey = SymmetricKey(size: .bits256)
    let rawKey = newKey.withUnsafeBytes { Data($0) }
    let addQuery: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: docKeyService,
        kSecAttrAccount as String: ref,
        kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
        kSecValueData as String: rawKey,
    ]
    let addStatus = SecItemAdd(addQuery as CFDictionary, nil)
    guard addStatus == errSecSuccess else {
        fail("doc_key_store_failed:\(addStatus)")
    }
    return newKey
}

private func handleSealDocument(_ req: BridgeRequest) {
    guard let ref = req.ref,
          let plaintextB64 = req.plaintext_b64,
          let plaintext = Data(base64Encoded: plaintextB64)
    else {
        fail("invalid_seal_request")
    }
    guard let key = loadOrCreateDocumentKey(ref: ref, createIfMissing: true, authContext: nil) else {
        fail("doc_key_unavailable")
    }
    do {
        let aad = Data(ref.utf8)
        let sealed = try AES.GCM.seal(plaintext, using: key, authenticating: aad)
        guard let combined = sealed.combined else {
            fail("aes_gcm_combined_unavailable")
        }
        writeJSON(["ok": true, "sealed_b64": combined.base64EncodedString()])
    } catch {
        fail("aes_gcm_seal_failed:\(error.localizedDescription)")
    }
}

private func handleOpenDocument(_ req: BridgeRequest) {
    guard let ref = req.ref,
          let sealedB64 = req.sealed_b64,
          let combined = Data(base64Encoded: sealedB64)
    else {
        fail("invalid_open_request")
    }

    let requireBiometric = req.require_biometric ?? true
    var authContext: LAContext?
    if requireBiometric {
        let reason = req.reason ?? "Authorize Airtap Vault document decryption for \(ref)"
        let (ok, ctx, errMsg) = authenticateBiometric(reason: reason)
        guard ok else {
            fail("biometric_denied:\(errMsg ?? "cancelled")")
        }
        authContext = ctx
    }

    guard let key = loadOrCreateDocumentKey(ref: ref, createIfMissing: false, authContext: authContext) else {
        fail("not_found")
    }
    do {
        let aad = Data(ref.utf8)
        let box = try AES.GCM.SealedBox(combined: combined)
        let plaintext = try AES.GCM.open(box, using: key, authenticating: aad)
        writeJSON(["ok": true, "plaintext_b64": plaintext.base64EncodedString()])
    } catch {
        fail("aes_gcm_open_failed:\(error.localizedDescription)")
    }
}

private func handleDelete(_ req: BridgeRequest) {
    guard let ref = req.ref else {
        fail("missing_ref")
    }
    let secretQuery: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: vaultService,
        kSecAttrAccount as String: ref,
    ]
    let secretStatus = SecItemDelete(secretQuery as CFDictionary)

    let docKeyQuery: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: docKeyService,
        kSecAttrAccount as String: ref,
    ]
    let keyStatus = SecItemDelete(docKeyQuery as CFDictionary)

    let deleted = (secretStatus == errSecSuccess) || (keyStatus == errSecSuccess)
    writeJSON(["ok": true, "deleted": deleted])
}

// MARK: - Main Entrypoint

let inputData = FileHandle.standardInput.readDataToEndOfFile()
guard !inputData.isEmpty else {
    fail("empty_stdin")
}

let request: BridgeRequest
do {
    request = try JSONDecoder().decode(BridgeRequest.self, from: inputData)
} catch {
    fail("invalid_json:\(error.localizedDescription)")
}

switch request.op {
case "list_refs":
    handleListRefs()
case "store":
    handleStore(request)
case "resolve":
    handleResolve(request)
case "seal_document":
    handleSealDocument(request)
case "open_document":
    handleOpenDocument(request)
case "delete":
    handleDelete(request)
default:
    fail("unsupported_op:\(request.op)")
}

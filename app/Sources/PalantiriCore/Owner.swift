import CryptoKit
import Foundation

/// The owner handshake (spec 01, 7.2): the app that started the brain proves
/// it knows the launch token without ever sending it, and the brain proves the
/// same back. The role labels stop one side's proof being replayed as the other's.
public enum OwnerProof {
    public static let environmentVariable = "PALANTIRI_OWNER_TOKEN"
    public static let appRole = "palantiri owner app\n"
    public static let brainRole = "palantiri owner brain\n"

    /// A fresh launch token: 32 random bytes as 64 lowercase hex chars.
    public static func newToken() -> String { randomHex(bytes: 32) }

    /// A fresh per-session nonce: 64 lowercase hex chars (alphanumeric, as the brain requires).
    public static func newNonce() -> String { randomHex(bytes: 32) }

    /// Lowercase hex HMAC-SHA256(key: token, message: role + nonce).
    public static func proof(token: String, role: String, nonce: String) -> String {
        let key = SymmetricKey(data: Data(token.utf8))
        let mac = HMAC<SHA256>.authenticationCode(for: Data((role + nonce).utf8), using: key)
        return mac.map { String(format: "%02x", $0) }.joined()
    }

    public static func appProof(token: String, nonce: String) -> String {
        proof(token: token, role: appRole, nonce: nonce)
    }

    public static func brainProof(token: String, nonce: String) -> String {
        proof(token: token, role: brainRole, nonce: nonce)
    }

    /// Constant-time comparison (lengths must match).
    public static func equal(_ a: String, _ b: String) -> Bool {
        let x = Array(a.utf8), y = Array(b.utf8)
        guard x.count == y.count else { return false }
        var diff: UInt8 = 0
        for i in 0..<x.count { diff |= x[i] ^ y[i] }
        return diff == 0
    }

    /// Whether the brain's `session.created.owner_proof` matches what we expect.
    public static func verifyBrain(_ given: String?, token: String, nonce: String) -> Bool {
        guard let given else { return false }
        return equal(given, brainProof(token: token, nonce: nonce))
    }

    static func randomHex(bytes: Int) -> String {
        var rng = SystemRandomNumberGenerator()   // arc4random: a CSPRNG on Apple platforms
        return (0..<bytes).map { _ in String(format: "%02x", UInt8.random(in: 0...255, using: &rng)) }.joined()
    }
}

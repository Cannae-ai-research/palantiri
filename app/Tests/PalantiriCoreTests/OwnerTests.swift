import Foundation
import PalantiriCore

func runOwnerTests() {
    test("owner proofs match the brain's vectors") {
        let token = "test-owner-token-" + String(repeating: "0", count: 32)
        let nonce = String(repeating: "a", count: 64)
        equal(OwnerProof.appProof(token: token, nonce: nonce), "bfd2eae14af2546061b241706129e149aa34f6d57870a978248025093c3c641b")
        equal(OwnerProof.brainProof(token: token, nonce: nonce), "b10ad05edeec85668f355d3a411772135df648514d7a126009b92e4a84572c54")
        check(OwnerProof.verifyBrain("b10ad05edeec85668f355d3a411772135df648514d7a126009b92e4a84572c54", token: token, nonce: nonce))
        check(!OwnerProof.verifyBrain(OwnerProof.appProof(token: token, nonce: nonce), token: token, nonce: nonce))
        check(!OwnerProof.verifyBrain(nil, token: token, nonce: nonce))
        check(!OwnerProof.equal("ab", "abc"))
    }
    test("tokens and nonces are fresh hex") {
        let a = OwnerProof.newToken(), b = OwnerProof.newToken()
        equal(a.count, 64); check(a != b)
        check(a.allSatisfy { "0123456789abcdef".contains($0) })
        equal(OwnerProof.newNonce().count, 64)
    }
}

import Foundation
import PalantiriCore

func runConsentTests() {
    test("recipients") {
        equal(Disclosure.recipients(provider: "openrouter", model: "google/gemini-3.1-flash-lite", openAIKeySaved: true),
              ["OpenRouter (Google model)", "OpenAI"])
        equal(Disclosure.recipients(provider: "openai", model: "gpt", openAIKeySaved: true), ["OpenAI"])
        equal(Disclosure.recipients(provider: "ollama", model: "q", serverURL: "http://localhost:11434/v1", openAIKeySaved: false), [])
        equal(Disclosure.recipients(provider: "ollama", model: "q", serverURL: "http://gpu.lan:11434/v1", openAIKeySaved: false),
              ["the Ollama server at gpu.lan"])
        equal(Disclosure.recipients(provider: "anthropic", model: "m", liveVendor: "gemini-live", openAIKeySaved: false), ["Anthropic", "Google"])
        equal(Disclosure.recipients(provider: "anthropic", model: "m", liveVendor: "gemini-live", voiceLocal: true, openAIKeySaved: false), ["Anthropic"])
        equal(Disclosure.list(["A", "B", "C"]), "A, B and C")
    }
    test("consent covers") {
        var c = Consent()
        check(!c.covers([]), "first acceptance is needed even for nobody")
        c.accept(["Anthropic"])
        check(c.covers(["Anthropic"])); check(!c.covers(["Anthropic", "OpenAI"]))
        equal(c.newSinceLine(["Anthropic", "OpenAI"]), "New since you last agreed: OpenAI.")
        c.accept(["OpenAI"])
        equal(c.stored, ["Anthropic", "OpenAI"])
        equal(Consent(stored: nil).newSinceLine(["X"]), nil)
        check(Disclosure.sentence(recipients: [], voiceLocal: false).contains("on this Mac only"))
        check(Disclosure.sentence(recipients: ["OpenAI"], voiceLocal: true).contains("your voice stays on this Mac"))
    }
}

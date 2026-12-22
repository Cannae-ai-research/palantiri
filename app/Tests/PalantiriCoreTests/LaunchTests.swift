import Foundation
import PalantiriCore

func runLaunchTests() {
    test("provider specs and key accounts") {
        equal(BrainProviders.spec(provider: "OpenRouter", model: "google/gemini-3.1-flash-lite"), "openrouter:google/gemini-3.1-flash-lite")
        equal(BrainProviders.spec(provider: "anthropic", model: "  "), "anthropic:claude-haiku-5-5")
        equal(BrainProviders.spec(provider: "demo", model: ""), "demo:demo")
        equal(BrainProviders.accountsForBrain(provider: "azure"), ["AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "OPENAI_API_KEY"])
        equal(BrainProviders.accountsForBrain(provider: "openai"), ["OPENAI_API_KEY"])
        check(BrainProviders.accountsForBrain(provider: nil).contains("AWS_ACCESS_KEY_ID"))
        check(BrainProviders.accountsForBrain(provider: nil).contains("GEMINI_API_KEY"))
        check(BrainProviders.provider("ollama") == nil)
        equal(BrainLaunch.effectiveMode(.action, provider: "demo"), .dryRun)
        equal(BrainLaunch.effectiveMode(.guide, provider: "demo"), .guide)
        equal(BrainLaunch.effectiveMode(.action, provider: "openai"), .action)
        equal(BrainLaunch.effectiveMode(.background, provider: "openai"), .background)
        equal(Mode(rawValue: "action"), .action)
        check(Mode(rawValue: "drive") == nil, "Drive is gone")
        equal(Mode.allCases, [.dryRun, .action, .background, .guide])
        check(Mode.action.postsInput && Mode.background.postsInput)
    }
    test("child environment") {
        let env = BrainLaunch.childEnvironment(base: ["PATH": "/bin", "OPENAI_API_KEY": "inherited", "PALANTIRI_OWNER_TOKEN": "old"],
                                               keys: ["OPENROUTER_API_KEY": "k", "OPENAI_API_KEY": ""], ownerToken: nil)
        equal(env["OPENROUTER_API_KEY"], "k"); equal(env["OPENAI_API_KEY"], "inherited")
        equal(env["PALANTIRI_APP_KEYS"], "OPENROUTER_API_KEY"); equal(env["PALANTIRI_EXIT_WITH_APP"], "1")
        equal(env["PYTHONUNBUFFERED"], "1"); equal(env["PALANTIRI_OWNER_TOKEN"], nil)
        equal(BrainLaunch.childEnvironment(base: [:], keys: [:], ownerToken: "t")["PALANTIRI_OWNER_TOKEN"], "t")
        equal(BrainLaunch.fingerprint(["A": "1", "B": ""]), BrainLaunch.fingerprint(["A": "1"]))
        check(BrainLaunch.fingerprint(["A": "1"]) != BrainLaunch.fingerprint(["A": "2"]))
    }
    test("redaction and failure text") {
        let r = BrainLaunch.redact("Authorization: Bearer abcdef123456 sk-abcdefghijk url?key=SECRET&alt=sse mysecretvalue",
                                   secrets: ["mysecretvalue"])
        check(!r.contains("abcdef123456") && !r.contains("sk-abc") && !r.contains("SECRET") && !r.contains("mysecretvalue"), r)
        check(r.contains("alt=sse"), r)
        check(BrainLaunch.explainFailure(logTail: "OSError: [Errno 48] Address already in use", port: 8765).contains("8765"))
        equal(BrainLaunch.explainFailure(logTail: "boom\nlast line\n\n", port: 1), "The brain stopped: last line")
        check(BrainLaunch.explainFailure(logTail: "", port: 1).contains("brain.log"))
    }
    test("urls") {
        check(BrainLaunch.sessionURL(" ws://127.0.0.1:8765/v1/session ") != nil)
        check(BrainLaunch.sessionURL("http://x/") == nil)
        check(BrainLaunch.sessionURL("ws://x:0/") == nil)
        check(BrainLaunch.sessionURL("ws://x/#f") == nil)
        let e = BrainLaunch.localEndpoint(URL(string: "ws://localhost/v1/session")!)
        equal(e?.host, "127.0.0.1"); equal(e?.port, 8765)
        check(BrainLaunch.localEndpoint(URL(string: "ws://example.com:9/")!) == nil)
        equal(BrainLaunch.voiceFlags(localModel: "--evil", whisperLocal: true, language: "xx"), ["--stt", "whisper-local"])
        equal(BrainLaunch.voiceFlags(localModel: "parakeet:v3", whisperLocal: false, language: "fr"), ["--stt", "parakeet:v3", "--stt-language", "fr"])
    }
    test("locating the brain") {
        let files: Set<String> = ["/repo/brain/pyproject.toml", "/repo/brain/.venv/bin/python", "/opt/homebrew/bin/uv", "/py"]
        let exists: (String) -> Bool = { files.contains($0) }
        equal(BrainLocator.locate(environment: ["PALANTIRI_BRAIN_PYTHON": "/py"], recorded: nil, repoGuesses: [], home: "/h", exists: exists)?.source, .environment)
        let v = BrainLocator.locate(environment: [:], recorded: nil, repoGuesses: ["/nope", "/repo"], home: "/h", exists: exists)
        equal(v?.executable, "/repo/brain/.venv/bin/python"); equal(v?.directory, "/repo/brain")
        equal(BrainLocator.locate(environment: [:], recorded: ["python": "/py", "root": "/repo"], repoGuesses: [], home: "/h", exists: exists)?.source, .recorded)
        let noVenv = files.subtracting(["/repo/brain/.venv/bin/python"])
        let uv = BrainLocator.locate(environment: [:], recorded: nil, repoGuesses: ["/repo"], home: "/h", exists: { noVenv.contains($0) })
        equal(uv?.prefix, ["run", "--quiet", "--project", "/repo/brain", "python"])
        equal(uv?.serveArguments(port: 9, provider: "demo:demo"),
              ["run", "--quiet", "--project", "/repo/brain", "python", "-m", "palantiri", "serve", "--host", "127.0.0.1", "--port", "9", "--provider", "demo:demo"])
        equal(BrainLocator.locate(environment: [:], recorded: nil, repoGuesses: [], home: "/h", exists: exists), nil)
        // The brain inside the app wins over any project folder, and runs isolated.
        let app = "/A.app/Contents/Resources"
        let inApp = BrainLocator.locate(environment: [:], recorded: ["python": "/py", "root": "/repo"], repoGuesses: ["/repo"], home: "/h",
                                        bundled: BrainLocator.bundledPython(resources: app),
                                        exists: { exists($0) || $0 == app + "/brain/python/bin/python3.13" })
        equal(inApp?.source, .bundled); equal(inApp?.executable, app + "/brain/python/bin/python3.13")
        equal(inApp?.serveArguments(port: 9, provider: nil), ["-E", "-s", "-B", "-m", "palantiri", "serve", "--host", "127.0.0.1", "--port", "9"])
        // A missing bundled brain falls through to the project folder.
        equal(BrainLocator.locate(environment: [:], recorded: nil, repoGuesses: ["/repo"], home: "/h",
                                  bundled: BrainLocator.bundledPython(resources: app), exists: exists)?.source, .venv)
        equal(BrainLocator.ancestors(of: "/a/b/c/exe", limit: 3), ["/a/b/c", "/a/b", "/a"])
    }
}

import Foundation
import PalantiriCore

func runProtocolTests() {
    test("media header is 13 bytes big-endian") {
        let pkt = MediaHeader(kind: .frame, ts: 1.5, seq: 7).packet(Data([0xAB]))
        equal(pkt.map { String(format: "%02x", $0) }.joined(), "013ff800000000000000000007ab")
        let (h, payload) = try MediaHeader.parse(pkt)
        equal(h, MediaHeader(kind: .frame, ts: 1.5, seq: 7))
        equal(payload, Data([0xAB]))
        do { _ = try MediaHeader.parse(Data([1, 2])); check(false, "short accepted") } catch { equal(error as? WireError, .tooShort) }
        var bad = pkt; bad[0] = 9
        do { _ = try MediaHeader.parse(bad); check(false) } catch { equal(error as? WireError, .unknownKind(9)) }
    }

    test("envelope encodes sorted keys and unescaped slashes") {
        let env = Envelope(type: "input.text.append", id: "evt_1", session: "s_1", ts: 2,
                           data: ClientEvent.textAppend("open a/b").data)
        let text = try env.encoded()
        equal(text, #"{"data":{"text":"open a/b"},"id":"evt_1","session":"s_1","ts":2,"type":"input.text.append"}"#)
        let id = Envelope.newID()
        check(id.hasPrefix("evt_") && id.count == 24, id)
        let back = try Envelope.decode(text)
        equal(back.type, "input.text.append")
        do { _ = try Envelope.decode(#"{"type":"x","data":[1]}"#); check(false, "array data accepted") } catch {}
    }

    test("brain events decode") {
        func ev(_ json: String) throws -> BrainEvent { BrainEvent(try Envelope.decode(json)) }
        let created = try ev(#"{"type":"session.created","id":"evt_x","session":"s_1","ts":0.1,"data":{"session":"s_1","brain":"palantiri/0.1","voice_local":true,"owner_proof":"ab"}}"#)
        guard case .sessionCreated(let c) = created else { return check(false, "\(created)") }
        equal(c.voiceLocal, true); equal(c.ownerProof, "ab")

        let cmds = try ev(#"{"type":"computer.commands","data":{"cmds":[{"cmd_id":"c_000000000001","line":"click 10 20","mode":"dry-run","target":{"x":10,"y":20}}],"frame_seq":4}}"#)
        guard case .commands(let b) = cmds else { return check(false, "\(cmds)") }
        equal(b.frameSeq, 4); equal(b.cmds.first?.mode, .dryRun); equal(b.cmds.first?.target?.x, 10)

        let task = try ev(#"{"type":"task.updated","data":{"task_id":3,"state":"done","notes":"one"}}"#)
        equal(task, .taskUpdated(TaskUpdate(taskId: "3", state: "done", title: "", notes: ["one"])))
        let task2 = try ev(#"{"type":"task.updated","data":{"task_id":"7","state":"active","title":"t","notes":["a","b"],"origin":"user"}}"#)
        equal(task2, .taskUpdated(TaskUpdate(taskId: "7", state: "active", title: "t", notes: ["a", "b"], origin: "user")))

        let label = try ev(#"{"type":"computer.label.updated","data":{"label":"Something new"}}"#)
        guard case .label(let l) = label else { return check(false) }
        equal(l.kind, .working)
        equal(try ev(#"{"type":"say","data":{"text":"hi"}}"#), .say("hi"))
        guard case .confirmRequest(let cr) = try ev(#"{"type":"confirm.request","data":{"confirm_id":"k","summary":"press return","countdown_s":60}}"#) else { return check(false) }
        equal(cr.countdownS, 60)
        guard case .unknown(let t, _) = try ev(#"{"type":"future.thing","data":{}}"#) else { return check(false) }
        equal(t, "future.thing")
        guard case .unknown = try ev(#"{"type":"say","data":{}}"#) else { return check(false, "bad payload should be unknown") }
        guard case .axQuery(let q) = try ev(#"{"type":"ax.query","data":{"query_id":"ax_1","app":null}}"#) else { return check(false) }
        equal(q.queryId, "ax_1")
        equal(q.typed, nil)
    }

    test("typed text is read back from the field") {
        func ev(_ json: String) throws -> BrainEvent { BrainEvent(try Envelope.decode(json)) }
        guard case .axQuery(let q) = try ev(#"{"type":"ax.query","data":{"query_id":"ax_2","app":null,"typed":["Milk"]}}"#) else { return check(false) }
        equal(q.typed, ["Milk"])
        equal(TypedCheck(typed: ["Milk", "Bread"], value: "\n\n").holds, [false, false])
        equal(TypedCheck(typed: ["milk", "Bread"], value: "Milk\nEggs").holds, [true, false])
        equal(TypedCheck(typed: ["it's \"ok\" - yes"], value: "It\u{2019}s \u{201C}ok\u{201D} \u{2014} yes").holds, [true])
        equal(TypedCheck(typed: ["!?"], value: "").holds, [false])
        let sent = ClientEvent.axResult(queryId: "ax_2", app: nil, elements: [], frame: nil, typed: TypedCheck(typed: ["a"], value: "b")).data
        equal(sent["typed"], .object(["holds": .array([.bool(false)]), "text": .string("b")]))
    }

    test("session.create payload") {
        let d = DisplayInfo(id: 1, widthPt: 1512, heightPt: 982, scale: 2, origin: [0, 0])
        let p = SessionCreate(mode: .action, displays: [d], targetApp: nil, capture: .screen, confirmations: true,
                              ownerNonce: "n", ownerProof: "p")
        let v = ClientEvent.sessionCreate(p).data
        equal(v["modes"], .array([.string("dry-run"), .string("action")]))
        equal(v["input_backend"], .string("hid"))
        check(v["drive_consent"] == nil, "Drive is gone: no drive_consent")
        check(v["confirmations"] == nil, "confirmations should be omitted when true")
        equal(v["platform"], .string("macos"))
        equal(v["displays"]?.array?.first?["width_pt"], .number(1512))
        equal(v["capabilities"], .array([.string("ax.query"), .string("ax.elements")]))
        let dry = ClientEvent.sessionCreate(SessionCreate(mode: .dryRun, displays: [], targetApp: "Safari", capture: .app,
                                                          confirmations: false)).data
        equal(dry["modes"], .array([.string("dry-run")]))
        equal(dry["confirmations"], .bool(false))
        equal(dry["input_backend"], .string("none"))
        check(dry["owner_nonce"] == nil)
    }

    test("client events") {
        let nack = ClientEvent.inputNack(scope: .userInput, cmdIds: ["c_1"], released: ["shift"])
        equal(nack.type, "computer.input.nack")
        equal(nack.data["scope"], .string("user-input"))
        equal(ClientEvent.task(.activate, id: "12").data["task_id"], .number(12))
        equal(ClientEvent.audioEnd(pointer: WirePoint(x: 10.4, y: 20.6)).data["pointer"]?["y"], .number(21))
        let res = ClientEvent.commandResults([CommandResult(cmdId: "c_1", ok: false, at: 1.25, error: "stale_target",
                                                            observed: .init(via: "noop"))])
        equal(res.data["results"]?.array?.first?["cmd_id"], .string("c_1"))
        equal(res.data["results"]?.array?.first?["observed"]?["via"], .string("noop"))
        let long = String(repeating: "é", count: 2500)
        equal(ClientEvent.memorySet(long).data["text"]?.string?.unicodeScalars.count, 2000)
        let st = ClientState(held: ["cmd"], pointer: WirePoint(x: 10.6, y: 3), framesHeld: "a password field", framesHeldSince: 4)
        let sv = ClientEvent.clientState(st).data
        equal(sv["pointer"]?["x"], .number(11))
        equal(sv["frames_held"], .string("a password field"))
        check(sv["ax_focus"] == nil)
        check(st.sameReport(as: ClientState(held: ["cmd"], pointer: WirePoint(x: 30, y: 20), framesHeld: "a password field", framesHeldSince: 4)))
        check(!st.sameReport(as: ClientState(held: ["cmd"], pointer: WirePoint(x: 60, y: 20), framesHeld: "a password field", framesHeldSince: 4)))
        let frame = CapturedFrame(jpeg: Data(), width: 1280, height: 831, seq: 3, captured: 5, display: 1, scale: 0.85,
                                  region: CGRectCodable(x: 0, y: 0, width: 1512, height: 982), changedRect: [])
        let meta = ClientEvent.frameMeta(FrameMeta(frame: frame, ts: 4.5, cropped: false)).data
        equal(meta["captured"], .number(4.5))
        equal(meta["changed_rect"], .array([]))
        check(meta["region"] == nil)
    }

    test("helpers") {
        equal(AnswerText.forInsert("  hello\n\tworld \u{200B}x "), "hello world x")
        equal(AnswerText.forInsert(" \n "), nil)
        equal(ConfirmTiming.wait(requested: 60, limit: 3), 3)
        equal(ConfirmTiming.wait(requested: 2, limit: 3), 2)
        equal(ConfirmTiming.wait(requested: 5, limit: .nan), 5)
        equal(ConfirmTiming.wait(requested: 60, limit: 0), 10)
        equal(ConfirmTiming.wait(requested: -1, limit: 3), 3)
        var seen = SeenCommands(capacity: 2)
        check(seen.take("a")); check(!seen.take("a")); check(seen.take("b")); check(seen.take("c")); check(seen.take("a"))
        equal(seen.repeats, 1)
        var p = ReconnectPolicy()
        var delays: [Double] = []
        while let d = p.nextDelay() { delays.append(d) }
        equal(delays, [0.5, 1, 2, 4, 8])
        equal(p.attempt, 0)
    }

    test("frame history stale rules") {
        var h = FrameHistory()
        h.record(seq: 1, ts: 0, changedRect: nil)
        h.record(seq: 2, ts: 1, changedRect: [0, 0, 100, 100])
        check(!h.isStale(seq: 1, now: 1.0))
        check(h.isStale(seq: 1, now: 2.0))
        check(!h.isStale(seq: 1, now: 2.0, point: (900, 700)))
        check(h.isStale(seq: 1, now: 2.0, point: (120, 120)))
        check(!h.isStale(seq: 2, now: 9.0))
        check(!h.isStale(seq: 99, now: 9.0))
        check(!h.isStale(seq: nil, now: 9.0))
        var hb = FrameHistory()
        hb.record(seq: 1, ts: 0, changedRect: [])
        hb.record(seq: 2, ts: 0.5, changedRect: [])
        check(!hb.isStale(seq: 1, now: 5, point: (10, 10)))
        hb.record(seq: 3, ts: 1, changedRect: nil)
        check(hb.isStale(seq: 1, now: 5, point: (10, 10)))
    }

    test("element table store") {
        var s = ElementTableStore(capacity: 2)
        let t = ElementTablePayload(table: "", frameSeq: 1, frame: [100, 100], elements: [AXElementRow(n: 1, role: "button", x: 1, y: 1, w: 5, h: 5)])
        equal(s.store(t).table, "e1")
        check(s.isUnchanged(ElementTablePayload(table: "", frameSeq: 2, frame: [100, 100], elements: t.elements)))
        check(!s.isUnchanged(ElementTablePayload(table: "", frameSeq: 2, frame: [100, 90], elements: t.elements)))
        _ = s.store(t); _ = s.store(t)
        check(s.table("e1") == nil); check(s.table("e3") != nil)
    }

    test("voice out and live events") {
        func ev(_ json: String) throws -> BrainEvent { BrainEvent(try Envelope.decode(json)) }
        guard case .sessionCreated(let c) = try ev(#"{"type":"session.created","data":{"session":"s","voice_out":true,"voice":"af_heart","speak":true,"voices":[{"id":"af_heart","label":"Heart (US)"},{"id":"bm_george"}]}}"#)
        else { return check(false) }
        equal(c.voiceOut, true); equal(c.voice, "af_heart"); equal(c.speak, true)
        equal(c.voices ?? [], [VoiceOption(id: "af_heart", label: "Heart (US)"), VoiceOption(id: "bm_george")])
        guard case .sessionCreated(let c2) = try ev(#"{"type":"session.created","data":{"session":"s","voice_out":false,"voices":["af_sky"]}}"#)
        else { return check(false) }
        equal(c2.voices ?? [], [VoiceOption(id: "af_sky")])
        guard case .liveState(let ls) = try ev(#"{"type":"live.state","data":{"on":true,"provider":"local","fps":null,"audio_rate":24000,"speak":true}}"#)
        else { return check(false, "live.state with extra fields") }
        equal(ls.on, true)
        guard case .voiceStarted(let vs) = try ev(#"{"type":"voice.started","data":{"id":3,"text":"Hi there."}}"#) else { return check(false) }
        equal(vs, VoiceStarted(id: "3", text: "Hi there."))
        guard case .voiceFinished(let vf) = try ev(#"{"type":"voice.finished","data":{"id":"v1","interrupted":true}}"#) else { return check(false) }
        equal(vf, VoiceFinished(id: "v1", interrupted: true))
        guard case .liveTranscript(let lt) = try ev(#"{"type":"live.transcript","data":{"role":"user","text":"hello","final":true}}"#) else { return check(false) }
        equal(lt.final, true)
        let (h, payload) = try MediaHeader.parse(MediaHeader(kind: .voice, ts: 1, seq: 2).packet(Data(count: 4800)))
        equal(h.kind, .voice); equal(payload.count, 4800)

        let p = SessionCreate(mode: .background, displays: [], targetApp: nil, capture: .screen, confirmations: true,
                              speak: true, voice: "af_heart", speed: 1.25)
        let v = ClientEvent.sessionCreate(p).data
        equal(v["speak"], .bool(true)); equal(v["voice"], .string("af_heart")); equal(v["speed"], .number(1.25))
        let plain = ClientEvent.sessionCreate(SessionCreate(mode: .background, displays: [], targetApp: nil, capture: .screen,
                                                            confirmations: true)).data
        check(plain["speak"] == nil && plain["voice"] == nil && plain["speed"] == nil)
        let set = ClientEvent.voiceSet(speak: false, voice: "bf_emma", speed: 3)
        equal(set.type, "voice.set")
        equal(set.data, .object(["speak": .bool(false), "voice": .string("bf_emma"), "speed": .number(2)]))
        equal(ClientEvent.voiceSet(speed: 1.234).data, .object(["speed": .number(1.23)]))
        equal(ClientEvent.voiceStop().type, "voice.stop")
        equal(ClientEvent.liveStart(speak: true).data, .object(["speak": .bool(true)]))
        equal(ClientEvent.liveStop().type, "live.stop")
    }

    test("natural voice names") {
        equal(NaturalVoices.label("af_heart"), "Heart (US)")
        equal(NaturalVoices.label("bm_george"), "George (UK)")
        equal(NaturalVoices.label("jf_alpha"), "Alpha (Japanese)")
        equal(NaturalVoices.label("weird"), "weird")
        equal(NaturalVoices.sorted(["bm_george", "zf_xiaobei", "af_sky", "af_bella"]), ["af_bella", "af_sky", "bm_george", "zf_xiaobei"])
    }

    test("realtime voices") {
        equal(RealtimeVoices.defaultVoice, "marin")
        equal(RealtimeVoices.label("cedar"), "Cedar")
        equal(RealtimeVoices.label("af_heart"), "Heart (US)")
        equal(RealtimeVoices.sorted(["verse", "alloy", "marin"]), ["marin", "alloy", "verse"])
    }

    test("live caption merging") {
        // Running text replaces, deltas append, a finished turn starts over.
        equal(LiveText.merge(current: "", incoming: "Open", final: false, fresh: false), "Open")
        equal(LiveText.merge(current: "Open", incoming: "Open Notes", final: false, fresh: false), "Open Notes")
        equal(LiveText.merge(current: "Sure,", incoming: " opening", final: false, fresh: false), "Sure, opening")
        equal(LiveText.merge(current: "Sure, opening", incoming: "Sure, opening Notes.", final: true, fresh: false), "Sure, opening Notes.")
        equal(LiveText.merge(current: "Old reply", incoming: "New", final: false, fresh: true), "New")
        equal(LiveText.merge(current: "Kept", incoming: "", final: true, fresh: false), "Kept")
    }

    test("live panel anchors") {
        equal(PanelAnchor.nearest(midX: 100, minX: 0, maxX: 1500), .left)
        equal(PanelAnchor.nearest(midX: 760, minX: 0, maxX: 1500), .center)
        equal(PanelAnchor.nearest(midX: 1400, minX: 0, maxX: 1500), .right)
        let c = PanelAnchor.center.origin(width: 420, height: 100, visibleMinX: 0, visibleMaxX: 1500, visibleMaxY: 900)
        equal(c.x, 540); equal(c.y, 790)
        equal(PanelAnchor.right.origin(width: 420, height: 100, visibleMinX: 0, visibleMaxX: 1500, visibleMaxY: 900).x, 1070)
        equal(ActionSpeed(rawValue: "slow"), .deliberate)
        equal(ActionSpeed.fast.title, "Fast")
    }
}

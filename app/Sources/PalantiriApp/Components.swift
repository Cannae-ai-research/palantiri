import AppKit
import PalantiriCore
import PalantiriOrb
import SwiftUI

// MARK: - Starfield

/// A field of faint dots drifting slowly in three parallax layers. Cheap:
/// a few hundred circles in one Canvas, 15 fps when calm, 30 when busy.
struct Starfield: View {
    var busy = false
    var density: Int = 260

    private struct Star { var x: Double; var y: Double; var r: Double; var a: Double; var layer: Int; var tw: Double }

    private static var cache: [Int: [Star]] = [:]

    private var stars: [Star] {
        if let s = Self.cache[density] { return s }
        var rng = SeededRandom(seed: 0x9A1A_7121)
        let s = (0..<density).map { _ -> Star in
            let layer = Int(rng.next() * 3)
            return Star(x: rng.next(), y: rng.next(), r: 0.4 + Double(layer) * 0.35 + rng.next() * 0.4,
                        a: 0.10 + rng.next() * (0.18 + Double(layer) * 0.12), layer: layer, tw: rng.next() * 6.28)
        }
        Self.cache[density] = s
        return s
    }

    var body: some View {
        TimelineView(.animation(minimumInterval: busy ? 1.0 / 30 : 1.0 / 15, paused: NSWorkspace.shared.accessibilityDisplayShouldReduceMotion)) { ctx in
            Canvas { g, size in
                let t = ctx.date.timeIntervalSinceReferenceDate
                for s in stars {
                    let speed = [0.0022, 0.0045, 0.008][s.layer]
                    var x = (s.x + t * speed * 0.35).truncatingRemainder(dividingBy: 1)
                    var y = (s.y + t * speed * 0.12).truncatingRemainder(dividingBy: 1)
                    if x < 0 { x += 1 }
                    if y < 0 { y += 1 }
                    let twinkle = 0.75 + 0.25 * sin(t * 0.6 + s.tw)
                    let rect = CGRect(x: x * size.width, y: y * size.height, width: s.r * 2, height: s.r * 2)
                    g.fill(Path(ellipseIn: rect), with: .color(Theme.star.opacity(s.a * twinkle)))
                }
            }
        }
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }
}

struct SeededRandom {
    private var state: UInt64
    init(seed: UInt64) { state = seed }
    mutating func next() -> Double {
        state = state &* 6364136223846793005 &+ 1442695040888963407
        return Double(state >> 11) / Double(1 << 53)
    }
}

/// The night canvas: pure black with an optional starfield.
struct NightBackground: View {
    var stars = true
    var busy = false
    var body: some View {
        ZStack {
            Theme.black
            if stars { Starfield(busy: busy) }
        }
        .ignoresSafeArea()
    }
}

/// The big glowing silver title.
struct HeroTitle: View {
    @Environment(\.colorScheme) private var scheme
    var text = "Palantiri"
    var size: CGFloat = 84
    var body: some View {
        Text(text)
            .font(.system(size: size, weight: .heavy, design: .rounded))
            .tracking(-1)
            .foregroundStyle(Theme.silver)
            .shadow(color: Theme.titleGlow.opacity(scheme == .dark ? 0.22 : 0.10), radius: size * 0.3)
            .accessibilityAddTraits(.isHeader)
    }
}

// MARK: - Small pieces

struct StepGlyph: View {
    let status: StepStatus
    @State private var pulse = false

    var body: some View {
        ZStack {
            switch status {
            case .done:
                Circle().fill(Theme.brand.opacity(0.18))
                Image(systemName: "checkmark").font(.system(size: 8, weight: .bold)).foregroundStyle(Theme.brand)
            case .active:
                Circle().fill(Theme.brand.opacity(0.18)).scaleEffect(pulse ? 1 : 0.6)
                Circle().fill(Theme.brand).frame(width: 6, height: 6)
            case .waiting:
                Circle().strokeBorder(Theme.warning, lineWidth: 1.5)
                Image(systemName: "pause.fill").font(.system(size: 6, weight: .bold)).foregroundStyle(Theme.warning)
            case .todo:
                Circle().strokeBorder(Theme.text3, lineWidth: 1)
            case .failed:
                Circle().fill(Theme.danger.opacity(0.18))
                Image(systemName: "xmark").font(.system(size: 7, weight: .bold)).foregroundStyle(Theme.danger)
            }
        }
        .frame(width: 16, height: 16)
        .onAppear {
            guard status == .active, !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion else { return }
            withAnimation(.easeInOut(duration: 0.8).repeatForever()) { pulse = true }
        }
        .accessibilityHidden(true)
    }
}

struct TaskGlyph: View {
    let state: TaskState
    var body: some View {
        switch state {
        case .active, .queued: StepGlyph(status: .active)
        case .done: StepGlyph(status: .done)
        case .stopped: StepGlyph(status: .failed)
        }
    }
}

struct Keycap: View {
    let text: String
    var body: some View {
        Text(text)
            .font(.system(size: 11, weight: .medium, design: .rounded))
            .foregroundStyle(Theme.text2)
            .padding(.horizontal, 6)
            .frame(minWidth: 20, minHeight: 19)
            .background(RoundedRectangle(cornerRadius: 5, style: .continuous).fill(Theme.raisedHover))
            .overlay(RoundedRectangle(cornerRadius: 5, style: .continuous).strokeBorder(Theme.hairline, lineWidth: 0.5))
    }
}

struct Hairline: View {
    var vertical = false
    var body: some View {
        Rectangle().fill(Theme.hairlineSoft)
            .frame(width: vertical ? 0.5 : nil, height: vertical ? nil : 0.5)
    }
}

struct SectionLabel: View {
    let text: String
    var trailing: AnyView?
    init(_ text: String, trailing: AnyView? = nil) { self.text = text; self.trailing = trailing }
    var body: some View {
        HStack {
            Text(text.uppercased()).font(.system(size: 10, weight: .semibold)).tracking(0.6).foregroundStyle(Theme.text3)
            Spacer()
            trailing
        }
    }
}

/// A switch that keeps its tint when the window is inactive.
struct NightSwitchStyle: ToggleStyle {
    func makeBody(configuration: Configuration) -> some View {
        HStack {
            configuration.label
            Spacer(minLength: 12)
            ZStack(alignment: configuration.isOn ? .trailing : .leading) {
                Capsule().fill(configuration.isOn ? Theme.brandDeep : Theme.raisedHover)
                    .overlay(Capsule().strokeBorder(Theme.hairline, lineWidth: 0.5))
                Circle().fill(.white).padding(2).shadow(color: .black.opacity(0.3), radius: 1, y: 0.5)
            }
            .frame(width: 32, height: 19)
            .onTapGesture { withAnimation(Theme.quick) { configuration.isOn.toggle() } }
            .accessibilityElement()
            .accessibilityAddTraits(.isButton)
            .accessibilityValue(configuration.isOn ? "On" : "Off")
            .accessibilityAction { configuration.isOn.toggle() }
        }
    }
}

// MARK: - Form building blocks (Settings, onboarding)

struct FormGroup<Content: View>: View {
    var title: String?
    var footer: String?
    @ViewBuilder var content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            if let title { SectionLabel(title).padding(.leading, 6) }
            VStack(spacing: 0) { content }
                .background(RoundedRectangle(cornerRadius: 16, style: .continuous).fill(Theme.panel))
                .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .strokeBorder(Theme.hairlineSoft, lineWidth: 0.5))
            if let footer {
                Text(footer).font(.system(size: 11)).foregroundStyle(Theme.text3).padding(.horizontal, 6)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}

struct FormRow<Trailing: View>: View {
    var title: String
    var subtitle: String?
    var divider = true
    /// Label on top and the control full width underneath (for text entry).
    var stacked = false
    /// A small coloured icon tile before the title (System Settings style).
    var symbol: String? = nil
    var tint: Color = Theme.brandDeep
    @ViewBuilder var trailing: Trailing

    @ViewBuilder private var icon: some View {
        if let symbol {
            Image(systemName: symbol)
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(.white)
                .frame(width: 24, height: 24)
                .background(RoundedRectangle(cornerRadius: 6.5, style: .continuous).fill(tint))
        }
    }

    private var label: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).font(.system(size: 13.5, weight: .medium)).foregroundStyle(Theme.text)
            if let subtitle {
                Text(subtitle).font(.system(size: 11.5)).foregroundStyle(Theme.text2)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            if stacked {
                VStack(alignment: .leading, spacing: 9) {
                    HStack(spacing: 11) { icon; label }
                    trailing.frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(.horizontal, 15)
                .padding(.vertical, 12)
            } else {
                HStack(alignment: .center, spacing: 11) {
                    icon
                    label
                    Spacer(minLength: 10)
                    trailing
                }
                .padding(.horizontal, 15)
                .padding(.vertical, 11)
            }
            if divider { Hairline().padding(.leading, symbol == nil ? 15 : 50) }
        }
    }
}

struct ToggleRow: View {
    var title: String
    var subtitle: String?
    @Binding var isOn: Bool
    var divider = true
    var symbol: String? = nil
    var tint: Color = Theme.brandDeep
    var body: some View {
        FormRow(title: title, subtitle: subtitle, divider: divider, symbol: symbol, tint: tint) {
            Toggle("", isOn: $isOn).toggleStyle(NightSwitchStyle()).labelsHidden().fixedSize()
                .accessibilityLabel(title)
        }
    }
}

/// A dark text field with a hairline edge.
struct NightField: View {
    var placeholder: String
    @Binding var text: String
    var secure = false
    var mono = false
    /// Also run `onSubmit` when the field loses focus, so a setting applies
    /// without pressing Return.
    var submitOnBlur = false
    var onSubmit: () -> Void = {}
    @FocusState private var focused: Bool

    var body: some View {
        Group {
            if secure {
                SecureField(placeholder, text: $text)
            } else {
                TextField(placeholder, text: $text)
            }
        }
        .focused($focused)
        .onChange(of: focused) { _, now in if !now && submitOnBlur { onSubmit() } }
        .textFieldStyle(.plain)
        .font(mono ? Theme.mono : Theme.body)
        .foregroundStyle(Theme.text)
        .padding(.horizontal, 10)
        .frame(height: 28)
        .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Theme.raised))
        .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).strokeBorder(Theme.hairline, lineWidth: 0.5))
        .onSubmit(onSubmit)
    }
}

// MARK: - Segmented mode picker

struct ModePicker: View {
    @EnvironmentObject var app: AppState
    var compact = false

    var body: some View {
        HStack(spacing: 2) {
            ForEach(Mode.allCases, id: \.self) { m in
                Button {
                    withAnimation(Theme.spring) { app.mode = m }
                } label: {
                    HStack(spacing: 4) {
                        if !compact { Image(systemName: m.symbol).font(.system(size: 10, weight: .semibold)) }
                        Text(m.title).font(.system(size: 11.5, weight: .medium))
                    }
                    .frame(maxWidth: .infinity)
                    .frame(height: 24)
                    .foregroundStyle(app.mode == m ? Theme.text : Theme.text2)
                    .background(
                        RoundedRectangle(cornerRadius: 7, style: .continuous)
                            .fill(app.mode == m ? Theme.raisedHover : .clear)
                            .overlay(RoundedRectangle(cornerRadius: 7, style: .continuous)
                                .strokeBorder(app.mode == m ? Theme.hairline : .clear, lineWidth: 0.5))
                    )
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help(m.note)
                .accessibilityAddTraits(app.mode == m ? .isSelected : [])
            }
        }
        .padding(2)
        .background(RoundedRectangle(cornerRadius: 9, style: .continuous).fill(Theme.raised))
        .overlay(RoundedRectangle(cornerRadius: 9, style: .continuous).strokeBorder(Theme.hairlineSoft, lineWidth: 0.5))
    }
}

// MARK: - Ask bar

/// The wide pill input: orb, field, key hint, mic and send.
/// A small trash button that deletes a finished task (grey, red on hover).
struct TaskTrash: View {
    @EnvironmentObject var app: AppState
    let task: TaskRecord
    @State private var hover = false

    var body: some View {
        if task.state != .active {
            Button { withAnimation(Theme.quick) { app.deleteTask(task.id) } } label: {
                Image(systemName: "trash")
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(hover ? Theme.danger : Theme.text3)
                    .frame(width: 22, height: 22)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .onHover { hover = $0 }
            .help("Delete this task")
            .accessibilityLabel("Delete task: \(task.title)")
        }
    }
}

struct AskBar: View {
    @EnvironmentObject var app: AppState
    var placeholder = "Type to Palantiri…"
    var height: CGFloat = 54
    var showsOrb = true
    var showsHint = true
    var showsLive = true
    var showsModel = true
    /// The Text page: send to Live (same model as the Live page) and show its model.
    var toLive = false
    /// Show Live's own prompts ("Live: just talk, or type…") while Live is on.
    var livePrompts = true
    @FocusState private var focused: Bool

    private var prompt: String {
        if toLive || !livePrompts { return placeholder }  // Text page and command box: always "Type to Palantiri…"
        guard app.liveOn else { return showsModel ? "Type to Palantiri…" : placeholder }
        return app.speaking ? "Palantiri is speaking. Talk to interrupt…" : "Live: just talk, or type…"
    }

    var body: some View {
        HStack(spacing: 10) {
            if showsOrb {
                OrbView(state: app.uiOrb, radius: 0.9)
                    .frame(width: height - 22, height: height - 22)
                    .accessibilityHidden(true)
            } else {
                Image(systemName: "sparkle").foregroundStyle(Theme.text2)
            }
            TextField("", text: $app.draft, prompt: Text(prompt).foregroundColor(Theme.text3))
                .textFieldStyle(.plain)
                .font(.system(size: 15))
                .foregroundStyle(Theme.text)
                .focused($focused)
                .onSubmit { toLive ? app.typeToLive() : app.ask() }
            // The Text page's picker: every provider (Live's own pill lists the providers Live runs on).
            if showsModel { ModelChip() }
            if showsHint && app.draft.isEmpty && !app.listening && !app.liveOn {
                HStack(spacing: 4) {
                    Keycap(text: app.talkCombo.display)
                    if !showsModel {
                        Text(app.pushToTalk ? "hold to talk" : "talk live").font(.system(size: 11)).foregroundStyle(Theme.text3)
                    }
                }
                .help(app.pushToTalk ? "Hold \(app.talkCombo.display) to talk from any app"
                                     : "Press \(app.talkCombo.display) in any app: Palantiri listens and acts while you talk")
            }
            Button(action: app.toggleListening) {
                Image(systemName: app.listening ? "waveform" : "mic")
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(app.listening ? .white : Theme.text2)
                    .frame(width: height - 20, height: height - 20)
                    .background(Circle().fill(app.listening ? Theme.brandDeep : .clear))
                    .contentShape(Circle())
            }
            .buttonStyle(.plain)
            .help(app.listening ? "Stop and send what you said"
                  : app.pushToTalk ? "Say one request (or hold \(app.talkCombo.display) in any app)" : "Say one request")
            .accessibilityLabel(app.listening ? "Stop listening" : "Talk")
            .disabled(app.liveOn)
            .opacity(app.liveOn ? 0.4 : 1)
            if showsLive { LiveButton(height: height - 22) }
            Button { toLive ? app.typeToLive() : app.ask() } label: {
                Image(systemName: "arrow.up")
                    .font(.system(size: 14, weight: .bold))
                    .foregroundStyle(app.draft.isEmpty ? Theme.text3 : Theme.black)
                    .frame(width: height - 18, height: height - 18)
                    .background(Circle().fill(app.draft.isEmpty ? Theme.raisedHover : Theme.text))
                    .overlay(Circle().strokeBorder(Theme.hairline, lineWidth: 0.5))
            }
            .buttonStyle(.plain)
            .disabled(app.draft.isEmpty)
            .accessibilityLabel("Send")
        }
        .padding(.leading, 11)
        .padding(.trailing, 9)
        .frame(height: height)
        .background(Capsule().fill(Theme.raised))
        .overlay(Capsule().strokeBorder(focused ? Theme.brand.opacity(0.45) : Theme.hairline, lineWidth: focused ? 1 : 0.5))
        .shadow(color: .black.opacity(0.5), radius: 24, y: 10)
        .animation(Theme.quick, value: focused)
    }
}

/// Turns hands-free Live mode on and off. On: a lit capsule whose dot follows
/// the voice (yours, or Palantiri's while it speaks).
struct LiveButton: View {
    @EnvironmentObject var app: AppState
    var height: CGFloat = 32
    @State private var hover = false

    var body: some View {
        let on = app.liveOn || app.panelShown
        let level = app.speaking ? app.speakLevel : app.micLevel
        Button { app.panelShown ? app.minimisePanel() : app.openPanel(voice: true) } label: {
            HStack(spacing: 6) {
                Circle()
                    .fill(on ? Theme.success : Theme.text3)
                    .frame(width: 6, height: 6)
                    .scaleEffect(on ? 1 + CGFloat(level) * 0.9 : 1)
                    .shadow(color: on ? Theme.success.opacity(0.8) : .clear, radius: on ? 3 + CGFloat(level) * 4 : 0)
                    .animation(.easeOut(duration: 0.08), value: level)
                Text("Live").font(.system(size: 12, weight: .semibold))
            }
            .foregroundStyle(on ? Color.white : hover ? Theme.text : Theme.text2)
            .padding(.horizontal, 11)
            .frame(height: height)
            .background(Capsule().fill(on ? Theme.brandDeep : hover ? Theme.raisedHover : Color.clear))
            .overlay(Capsule().strokeBorder(on ? Theme.brand.opacity(0.6) : Theme.hairline, lineWidth: 0.5))
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .onHover { hover = $0 }
        .animation(Theme.quick, value: on)
        .help(on ? "Live is on: just talk, and Palantiri acts and answers. Click, or press Esc twice, to stop."
                 : "Live (\(app.talkCombo.display)): opens the Live panel. Talk hands-free; interrupt any time.")
        .accessibilityLabel(on ? "Stop Live mode" : "Start Live mode")
        .accessibilityAddTraits(on ? .isSelected : [])
    }
}

/// Live captions above the ask bar: what you are saying, then what Palantiri says.
struct LiveCaption: View {
    @EnvironmentObject var app: AppState

    var body: some View {
        VStack(spacing: 6) {
            if !app.liveHeard.isEmpty {
                Text(app.liveHeard)
                    .font(.system(size: 13.5))
                    .foregroundStyle(Theme.text2)
                    .lineLimit(2)
                    .accessibilityLabel("You said: \(app.liveHeard)")
            }
            if !app.liveReply.isEmpty {
                Text(app.liveReply)
                    .font(.system(size: 15, weight: .medium))
                    .foregroundStyle(Theme.text)
                    .lineLimit(4)
                    .accessibilityLabel("Palantiri: \(app.liveReply)")
            }
            HStack(spacing: 6) {
                Circle().fill(Theme.success).frame(width: 5, height: 5)
                Text(app.speaking ? "Speaking · talk to interrupt" : "Live · listening")
                    .font(.system(size: 11, weight: .medium)).foregroundStyle(Theme.text3)
                Text("·").font(.system(size: 11)).foregroundStyle(Theme.text3)
                Keycap(text: "Esc"); Keycap(text: "Esc")
                Text("to stop").font(.system(size: 11)).foregroundStyle(Theme.text3)
            }
        }
        .multilineTextAlignment(.center)
        .textSelection(.enabled)
        .padding(.horizontal, 18)
        .padding(.vertical, 10)
        .frame(maxWidth: 660)
        .background(RoundedRectangle(cornerRadius: Theme.radius, style: .continuous).fill(Theme.raised.opacity(0.85)))
        .overlay(RoundedRectangle(cornerRadius: Theme.radius, style: .continuous).strokeBorder(Theme.hairline, lineWidth: 0.5))
        .animation(Theme.quick, value: app.liveHeard)
        .animation(Theme.quick, value: app.liveReply)
    }
}

// MARK: - Task cards

struct StepsTimeline: View {
    let task: TaskRecord
    var countdown: Int

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(task.steps.enumerated()), id: \.element.id) { i, s in
                HStack(alignment: .top, spacing: 10) {
                    VStack(spacing: 0) {
                        StepGlyph(status: s.status)
                        if i < task.steps.count - 1 {
                            Rectangle().fill(Theme.hairline).frame(width: 1).frame(maxHeight: .infinity)
                        }
                    }
                    .frame(width: 16)
                    Text(s.words)
                        .font(.system(size: 12.5, weight: s.status == .active || s.status == .waiting ? .semibold : .regular))
                        .foregroundStyle(s.status == .todo ? Theme.text3 : Theme.text)
                        .lineLimit(2)
                    Spacer()
                    if s.status == .waiting {
                        Text("in \(countdown) s").font(.system(size: 11, weight: .medium)).foregroundStyle(Theme.warning)
                    } else if s.totalMs > 0 {
                        Text(String(format: "%.1f s", s.totalMs / 1000)).font(.system(size: 11).monospacedDigit())
                            .foregroundStyle(Theme.text3)
                    }
                }
                .padding(.bottom, i < task.steps.count - 1 ? 8 : 0)
                .transition(.move(edge: .top).combined(with: .opacity))
                .accessibilityElement(children: .ignore)
                .accessibilityLabel("\(s.words), \(s.status.rawValue)\(s.totalMs > 0 ? String(format: ", %.1f seconds", s.totalMs / 1000) : "")")
            }
        }
        .animation(Theme.spring, value: task.steps.count)
    }
}

struct AnswerCard: View {
    @EnvironmentObject var app: AppState
    let text: String
    var problem = false
    var actions = true

    var body: some View {
        Card(padding: 14) {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Image(systemName: problem ? "exclamationmark.triangle" : "text.bubble")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(problem ? Theme.warning : Theme.brand)
                    Text(problem ? "What happened" : "Answer").font(Theme.section).foregroundStyle(Theme.text2)
                    Spacer()
                    if actions { Button("Dismiss", action: app.dismissAnswer).buttonStyle(LinkButtonStyle(color: Theme.text3)) }
                }
                Text(text).font(.system(size: 13.5)).foregroundStyle(Theme.text).textSelection(.enabled)
                    .lineLimit(8).fixedSize(horizontal: false, vertical: true)
                if actions {
                    HStack(spacing: 8) {
                        Button("Copy", action: app.copyAnswer).buttonStyle(SecondaryButtonStyle(compact: true))
                        if !problem {
                            Button("Insert", action: app.insertAnswer).buttonStyle(SecondaryButtonStyle(compact: true))
                                .help("Types the answer into the field you were in, through the safety checks, in the current mode.")
                        }
                        Spacer()
                        if let note = app.answerNote { Text(note).font(Theme.caption).foregroundStyle(Theme.text2) }
                    }
                }
            }
        }
    }
}

struct NowCard: View {
    @EnvironmentObject var app: AppState
    let task: TaskRecord

    var body: some View {
        Card(padding: 14) {
            VStack(alignment: .leading, spacing: 12) {
                HStack(spacing: 8) {
                    Text("Now").font(Theme.section).foregroundStyle(Theme.text2)
                    Spacer()
                    TimelineView(.periodic(from: .now, by: 0.25)) { _ in
                        Text(Text40.elapsed(task.duration)).font(.system(size: 11).monospacedDigit()).foregroundStyle(Theme.text3)
                    }
                    Button(action: app.stop) {
                        HStack(spacing: 5) {
                            RoundedRectangle(cornerRadius: 1.5).fill(Theme.text).frame(width: 7, height: 7)
                            Text("Stop").font(.system(size: 11, weight: .semibold))
                        }
                        .foregroundStyle(Theme.text)
                        .padding(.horizontal, 9).frame(height: 22)
                        .background(Capsule().fill(Theme.raisedHover))
                        .overlay(Capsule().strokeBorder(Theme.hairline, lineWidth: 0.5))
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Stop task")
                }
                Text(task.title).font(.system(size: 14, weight: .semibold)).foregroundStyle(Theme.text).lineLimit(1)
                if !task.steps.isEmpty { StepsTimeline(task: task, countdown: app.countdown) }
            }
        }
    }
}

struct RecentRow: View {
    let task: TaskRecord
    var body: some View {
        HStack(spacing: 9) {
            TaskGlyph(state: task.state)
            Text(task.title).font(.system(size: 12.5)).foregroundStyle(Theme.text).lineLimit(1).truncationMode(.middle)
            Spacer()
            Text(Text40.duration(task.duration)).font(.system(size: 11).monospacedDigit()).foregroundStyle(Theme.text3)
            Text(Text40.age(task.started)).font(.system(size: 11)).foregroundStyle(Theme.text3).frame(width: 30, alignment: .trailing)
        }
        .contentShape(Rectangle())
    }
}

extension AppState {
    /// Orb state for in-window orbs: Palantiri's voice while it speaks, the mic
    /// level while listening (or Live), motion while busy.
    var uiOrb: OrbState {
        let hearing = listening || liveOn
        let level = speaking ? speakLevel : hearing ? micLevel : 0
        var s = OrbState(level: Float(level), activity: 0, glow: 0.6, hue: 0)
        switch label {
        case .thinking: s.activity = 1; s.glow = 0.8
        case .working: s.activity = 2; s.glow = 1
        case .waiting, .paused: s.hue = 0.7
        default: break
        }
        if hearing || speaking { s.glow = 0.75 + Float(level) * 0.4 }
        if case .unreachable = status { s.glow = 0.35 }
        return s
    }
}

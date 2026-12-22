import AppKit
import PalantiriCore
import SwiftUI

struct HistoryView: View {
    @EnvironmentObject var app: AppState
    @State private var query = ""
    @State private var selection: UUID?

    private var visible: [TaskRecord] {
        let q = query.trimmingCharacters(in: .whitespaces).lowercased()
        return q.isEmpty ? app.tasks : app.tasks.filter { $0.title.lowercased().contains(q) }
    }

    private var detail: TaskRecord? {
        let v = visible
        if let s = selection, let t = v.first(where: { $0.id == s }) { return t }
        return v.first { $0.state != .active } ?? v.first
    }

    private var groups: [(String, [TaskRecord])] {
        let cal = Calendar.current
        var today: [TaskRecord] = [], yesterday: [TaskRecord] = [], earlier: [TaskRecord] = []
        for t in visible {
            if cal.isDateInToday(t.started) { today.append(t) }
            else if cal.isDateInYesterday(t.started) { yesterday.append(t) }
            else { earlier.append(t) }
        }
        return [("Today", today), ("Yesterday", yesterday), ("Earlier", earlier)].filter { !$0.1.isEmpty }
    }

    var body: some View {
        HStack(spacing: 0) {
            VStack(spacing: 10) {
                Color.clear.frame(height: 30)
                HStack(spacing: 6) {
                    Image(systemName: "magnifyingglass").font(.system(size: 11)).foregroundStyle(Theme.text3)
                    TextField("", text: $query, prompt: Text("Search tasks").foregroundColor(Theme.text3))
                        .textFieldStyle(.plain).font(.system(size: 12.5)).foregroundStyle(Theme.text)
                }
                .padding(.horizontal, 10).frame(height: 28)
                .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Theme.raised))
                .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).strokeBorder(Theme.hairline, lineWidth: 0.5))
                .padding(.horizontal, 10)
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        ForEach(groups, id: \.0) { name, items in
                            VStack(alignment: .leading, spacing: 2) {
                                SectionLabel(name).padding(.horizontal, 8).padding(.bottom, 2)
                                ForEach(items) { row($0) }
                            }
                        }
                    }
                    .padding(.horizontal, 10)
                }
            }
            .frame(width: 240)
            .background(Theme.black)
            Hairline(vertical: true)
            ZStack {
                NightBackground(stars: true)
                if let t = detail {
                    HistoryDetail(task: t)
                } else {
                    Text(query.isEmpty ? "No tasks yet" : "No tasks match your search")
                        .font(.system(size: 15, weight: .medium)).foregroundStyle(Theme.text3)
                }
            }
        }
        .frame(minWidth: 820, idealWidth: 820, maxWidth: .infinity, minHeight: 540, idealHeight: 540, maxHeight: .infinity)
        .ignoresSafeArea()
            }

    private func row(_ t: TaskRecord) -> some View {
        HStack(spacing: 2) {
            Button { selection = t.id } label: {
                HStack(spacing: 9) {
                    TaskGlyph(state: t.state)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(t.title).font(.system(size: 12.5)).foregroundStyle(Theme.text).lineLimit(1)
                        Text("\(t.started.formatted(date: .omitted, time: .shortened)) · \(Text40.duration(t.duration))")
                            .font(.system(size: 10.5)).foregroundStyle(Theme.text3)
                    }
                    Spacer()
                }
                .padding(.leading, 8).frame(height: 40)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            TaskTrash(task: t)
                .padding(.trailing, 4)
                .simultaneousGesture(TapGesture().onEnded { if selection == t.id { selection = nil } })
        }
        .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(detail?.id == t.id ? Theme.raisedHover : .clear))
    }
}

private struct HistoryDetail: View {
    @EnvironmentObject var app: AppState
    let task: TaskRecord
    @State private var copied = false

    private static let colors: [Color] = [Color(hex: 0x8EA8FF), Color(hex: 0x5C7CFA), Color(hex: 0xB197FC),
                                          Color(hex: 0x63E6BE), Color(hex: 0xFFD43B), Color(hex: 0xFF8787)]

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(task.title).font(.system(size: 22, weight: .bold)).foregroundStyle(Theme.text).textSelection(.enabled)
                    Text(meta).font(.system(size: 12)).foregroundStyle(Theme.text2)
                }
                if !task.notes.isEmpty {
                    Card { Text(task.notes.joined(separator: " ")).font(.system(size: 12.5)).foregroundStyle(Theme.text2) }
                }
                if let a = task.answer { Card { Text(a).font(.system(size: 13)).foregroundStyle(Theme.text).textSelection(.enabled) } }
                legend
                Card(padding: 0) {
                    VStack(spacing: 0) {
                        if task.steps.isEmpty {
                            Text("No actions recorded.").font(.system(size: 12)).foregroundStyle(Theme.text3).padding(14)
                        }
                        ForEach(Array(task.steps.enumerated()), id: \.element.id) { i, s in
                            stepRow(i, s)
                            if i < task.steps.count - 1 { Hairline().padding(.leading, 14) }
                        }
                    }
                }
                HStack(spacing: 10) {
                    Button { app.replay(task); app.onShowMain?() } label: { Label("Replay in Dry run", systemImage: "eye") }
                        .buttonStyle(SecondaryButtonStyle())
                    Button(copied ? "Copied" : "Copy Log", action: copyLog).buttonStyle(SecondaryButtonStyle())
                }
            }
            .padding(28)
            .padding(.top, 10)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .scrollIndicators(.never)
        .onChange(of: task.id) { copied = false }
    }

    private var meta: String {
        let cal = Calendar.current
        let day = cal.isDateInToday(task.started) ? "Today" : cal.isDateInYesterday(task.started) ? "Yesterday"
            : task.started.formatted(.dateTime.day().month(.abbreviated))
        var s = "\(day) \(task.started.formatted(date: .omitted, time: .shortened)) · \(task.mode.title) · \(task.steps.count) action\(task.steps.count == 1 ? "" : "s") · \(String(format: "%.1f s", task.duration))"
        if task.waitedMs > 0 { s += String(format: ", %.1f s of it waiting for you", task.waitedMs / 1000) }
        return s
    }

    private var legend: some View {
        HStack(spacing: 12) {
            ForEach(0..<6, id: \.self) { i in
                HStack(spacing: 4) {
                    RoundedRectangle(cornerRadius: 2).fill(Self.colors[i]).frame(width: 9, height: 9)
                    Text(TaskStep.clockNames[i]).font(.system(size: 11)).foregroundStyle(Theme.text2)
                }
            }
            HStack(spacing: 4) {
                Hatch().frame(width: 9, height: 9)
                Text("Waited for you").font(.system(size: 11)).foregroundStyle(Theme.text2)
            }
        }
        .accessibilityHidden(true)
    }

    private func stepRow(_ i: Int, _ s: TaskStep) -> some View {
        let maxTotal = max(task.steps.map(\.totalMs).max() ?? 1, 1)
        return HStack(alignment: .top, spacing: 12) {
            Text("\(i + 1)").font(.system(size: 11).monospacedDigit()).foregroundStyle(Theme.text3).frame(width: 18, alignment: .trailing)
            VStack(alignment: .leading, spacing: 3) {
                Text(s.line).font(Theme.mono).foregroundStyle(Theme.text).lineLimit(1)
                Text(s.words).font(.system(size: 11.5)).foregroundStyle(Theme.text2)
                if s.waitedMs > 0 {
                    Text(String(format: "Waited %.1f s for you", s.waitedMs / 1000)).font(.system(size: 10.5)).foregroundStyle(Theme.warning)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .layoutPriority(1)
            Image(systemName: s.ok == false ? "xmark" : "checkmark").font(.system(size: 10, weight: .bold))
                .foregroundStyle(s.ok == false ? Theme.danger : Theme.success)
            bar(s, width: 140 * s.totalMs / maxTotal)
                .frame(width: 140, alignment: .leading)
                .help(zip(TaskStep.clockNames, s.clocks).map { "\($0): \(Int($1)) ms" }.joined(separator: "\n"))
            Text(String(format: "%.2f s", s.totalMs / 1000)).font(.system(size: 11).monospacedDigit())
                .foregroundStyle(Theme.text2).frame(width: 52, alignment: .trailing)
        }
        .padding(.horizontal, 14).padding(.vertical, 10)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(s.words), \(String(format: "%.2f", s.totalMs / 1000)) seconds, think \(Int(s.clocks[2])) ms, act \(Int(s.clocks[3])) ms")
    }

    private func bar(_ s: TaskStep, width: Double) -> some View {
        let total = max(s.totalMs, 1)
        return HStack(spacing: 1) {
            ForEach(0..<6, id: \.self) { k in
                let w = max(width * s.clocks[k] / total, 0)
                if w > 0.5 {
                    ZStack(alignment: .leading) {
                        Rectangle().fill(Self.colors[k])
                        if k == 3 && s.waitedMs > 0 {
                            Hatch().frame(width: w * min(s.waitedMs / max(s.clocks[3], 1), 1))
                        }
                    }
                    .frame(width: w)
                }
            }
        }
        .frame(height: 8)
        .clipShape(RoundedRectangle(cornerRadius: 2))
        .padding(.top, 4)
    }

    private func copyLog() {
        let log = task.steps.map { "\($0.line)\t\(String(format: "%.2f", $0.totalMs / 1000))" }.joined(separator: "\n")
        NSPasteboard.general.clearContents()
        copied = NSPasteboard.general.setString(log, forType: .string)
    }
}

private struct Hatch: View {
    var body: some View {
        Canvas { g, size in
            g.fill(Path(CGRect(origin: .zero, size: size)), with: .color(Theme.warning.opacity(0.25)))
            var x: CGFloat = -size.height
            while x < size.width {
                var p = Path()
                p.move(to: CGPoint(x: x, y: size.height)); p.addLine(to: CGPoint(x: x + size.height, y: 0))
                g.stroke(p, with: .color(Theme.warning), lineWidth: 1)
                x += 3
            }
        }
    }
}

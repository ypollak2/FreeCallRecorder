// FreeCallRecorder — menu bar front end for the `callrec` command.
// Click the dot: it asks which project, then records. Click again: stop + transcribe.
// ponytail: no Xcode, no storyboard, no dependencies. One file, swiftc, done.
import AppKit

let home = FileManager.default.homeDirectoryForCurrentUser.path
let callrec = "\(home)/bin/callrec"
let setvolBin = "\(home)/bin/setvol"
let setoutBin = "\(home)/bin/setout"
let lastProjectFile = "\(home)/.callrec-last-project"

enum State { case idle, recording, transcribing }

/// Run a shell command and return its combined output.
///
/// ponytail: output goes to a FILE, never a Pipe. `callrec start` backgrounds ffmpeg, which
/// inherits whatever file descriptors it is given and holds them for the entire recording.
/// With a Pipe that means readDataToEndOfFile() never returns — the write end stays open —
/// so pressing "Start recording" beachballed this app forever while ffmpeg happily recorded
/// in the background, leaving no way to stop it. A file descriptor can be inherited all day
/// without blocking anyone. (The tests learned this first; the app did not, for a while.)
@discardableResult
func sh(_ args: [String], wait: Bool = true, stderr: Bool = true) -> String {
    let outPath = NSTemporaryDirectory() + "callrec-app-\(UUID().uuidString).out"
    // ponytail: `stderr: false` for anything whose output we PARSE — a volume, a device
    // name. The redirect below is the last one applied, so a `2>/dev/null` written at the
    // call site would be overridden and error text would land in the value we parse.
    let redirect = stderr ? " > '\(outPath)' 2>&1" : " > '\(outPath)' 2>/dev/null"
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/bin/bash")
    p.arguments = ["-c", args.joined(separator: " ") + redirect]
    var env = ProcessInfo.processInfo.environment
    env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:\(home)/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    p.environment = env
    try? p.run()
    guard wait else { return "" }
    p.waitUntilExit()
    defer { try? FileManager.default.removeItem(atPath: outPath) }
    return (try? String(contentsOfFile: outPath, encoding: .utf8)) ?? ""
}

// MARK: - Interface language
//
// Every visible string comes from callrec-strings.json (shipped inside the app bundle, with
// ~/bin as a fallback) in the language chosen under Settings. The choice lives in
// settings.json in the calls folder, the same file the CLI and the PDF read, and is re-read
// whenever a menu or dialog opens, so a change applies at once with no restart.
let callsDir = ProcessInfo.processInfo.environment["CALLREC_DIR"] ?? "\(home)/Calls"
let settingsFile = "\(callsDir)/settings.json"

let strings: [String: Any] = {
    let candidates = [Bundle.main.url(forResource: "callrec-strings", withExtension: "json"),
                      URL(fileURLWithPath: "\(home)/bin/callrec-strings.json")]
    for case let url? in candidates {
        if let data = try? Data(contentsOf: url),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            return obj
        }
    }
    return [:]
}()

// The supported languages, in menu order, come from the strings file itself, so adding a
// language is a data change. The fallback only matters if that file is missing.
let languageCodes: [String] = (strings["_order"] as? [String]) ?? ["en"]

/// A language setting's code. call_language may also be "auto", and is by default.
func setting(_ key: String) -> String {
    let fallback = key == "call_language" ? "auto" : "en"
    guard let data = try? Data(contentsOf: URL(fileURLWithPath: settingsFile)),
          let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let v = obj[key] as? String, languageCodes.contains(v) else { return fallback }
    return v
}

/// Hebrew and Arabic menus run right to left: items align right, the submenu arrow flips,
/// and mixed text like "יציאה מ-FreeCallRecorder" keeps its word order.
func interfaceDirection() -> NSUserInterfaceLayoutDirection {
    let langs = strings["_languages"] as? [String: [String: Any]]
    return (langs?[setting("interface_language")]?["rtl"] as? Bool ?? false) ? .rightToLeft : .leftToRight
}

func nativeName(_ code: String) -> String {
    let langs = strings["_languages"] as? [String: [String: Any]]
    return langs?[code]?["native"] as? String ?? code
}

/// A UI string in the interface language, English when a translation is missing, and the
/// key itself when even that is missing -- never an empty menu item.
func tr(_ key: String, _ subs: [String: String] = [:]) -> String {
    let table = (strings["ui"] as? [String: [String: String]])?[key] ?? [:]
    var s = table[setting("interface_language")] ?? table["en"] ?? key
    for (k, v) in subs { s = s.replacingOccurrences(of: "{\(k)}", with: v) }
    return s
}

func slug(_ s: String) -> String {
    let ok = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "-_"))
    let cleaned = s.lowercased().replacingOccurrences(of: " ", with: "-")
    return String(cleaned.unicodeScalars.filter { ok.contains($0) })
}

class App: NSObject, NSApplicationDelegate {
    let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    var state: State = .idle
    var started = Date()
    var timer: Timer?
    var pendingTimer: Timer?
    var pending = 0            // background transcriptions still running
    var isRoom = false

    func applicationDidFinishLaunching(_ n: Notification) {
        item.button?.action = #selector(click)
        item.button?.target = self
        item.button?.sendAction(on: [.leftMouseUp, .rightMouseUp])
        adoptRealState()
        refreshPending()   // a transcription may have outlived a previous run of this app
        render()
    }

    /// Ask `callrec` what is actually happening instead of trusting our own memory.
    ///
    /// ponytail: this app used to keep `state` purely in memory, which is wrong the moment
    /// the two get out of step — quit and relaunch the app (or add it as a login item, or
    /// start a recording from the terminal) and the menu bar says "idle" while ffmpeg is
    /// very much running. Clicking the dot to STOP then called start(), which was refused
    /// with "already recording", so the recording just kept going and the button looked
    /// dead. The recorder's state lives on disk; read it from there.
    @discardableResult
    func adoptRealState() -> Bool {
        let status = sh([callrec, "status"])
        if status.contains("recording →") {
            if state != .recording {
                state = .recording
                isRoom = currentMode() == "room"
                started = Date().addingTimeInterval(-elapsedFromMeta())
                startTicking()
            }
            return true
        }
        if state == .recording { state = .idle; timer?.invalidate() }
        return false
    }

    /// Path of the in-flight recording, per the state file the CLI writes.
    func currentDir() -> String? {
        let p = sh(["cat", "/tmp/callrec.current"], stderr: false)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return p.isEmpty ? nil : p
    }

    func currentMode() -> String {
        guard let d = currentDir() else { return "call" }
        return sh(["/usr/bin/python3", "-c",
                   "'import json;print(json.load(open(\"\(d)/meta.json\")).get(\"mode\",\"call\"))'"],
                  stderr: false).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// How long the CURRENT recording has been running, so a relaunched app shows a true
    /// timer instead of restarting the clock at zero.
    func elapsedFromMeta() -> TimeInterval {
        guard let d = currentDir() else { return 0 }
        let out = sh(["/usr/bin/python3", "-c",
                      "'import json,time;print(int(time.time())-json.load(open(\"\(d)/meta.json\"))[\"started_epoch\"])'"],
                     stderr: false).trimmingCharacters(in: .whitespacesAndNewlines)
        return TimeInterval(out) ?? 0
    }

    func startTicking() {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { _ in self.render() }
    }

    func render() {
        guard let b = item.button else { return }
        switch state {
        case .idle:
            // ponytail: idle-with-work-pending is still fully clickable — you can start the
            // next call while the last one is still transcribing. The dot just tells you
            // something is cooking, rather than locking you out the way it used to.
            if pending > 0 {
                b.image = symbol("waveform.circle", tint: .systemOrange)
                b.title = pending > 1 ? " \(pending)" : ""
                b.toolTip = tr("tooltip_pending", ["n": "\(pending)"])
            } else {
                b.image = symbol("record.circle", tint: nil)
                b.title = ""
                b.toolTip = tr("tooltip_record")
            }
        case .recording:
            // ponytail: different glyph for room mode, so a glance tells you whether the
            // far side is being captured or you are only recording the room.
            b.image = symbol(isRoom ? "mic.circle.fill" : "stop.circle.fill", tint: .systemRed)
            let secs = Int(Date().timeIntervalSince(started))
            b.title = String(format: " %d:%02d", secs / 60, secs % 60)
        case .transcribing:
            b.image = symbol("waveform", tint: .systemOrange)
            b.title = " …"
        }
    }

    func symbol(_ name: String, tint: NSColor?) -> NSImage? {
        let img = NSImage(systemSymbolName: name, accessibilityDescription: "FreeCallRecorder")
        if let tint {
            img?.isTemplate = false
            return img?.withSymbolConfiguration(.init(paletteColors: [tint]))
        }
        img?.isTemplate = true
        return img
    }

    @objc func click() {
        if NSApp.currentEvent?.type == .rightMouseUp { showMenu(); return }
        if state == .transcribing { return }  // whisper is busy; clicking again helps no one
        // ponytail: re-read the truth on every click. Cheap, and it means the button can
        // never be a no-op just because our idea of the world drifted.
        adoptRealState()
        render()
        if state == .recording { stop() } else { start() }
    }

    func showMenu() {
        let m = NSMenu()
        m.userInterfaceLayoutDirection = interfaceDirection()
        // ponytail: while recording, system output is the "Call Capture" aggregate, and an
        // aggregate device has NO volume control — the volume keys do nothing and even
        // `osascript set volume` returns "missing value". These reach past it and drive the
        // real speakers, which do still have a volume knob. Without this, every recorded
        // call is stuck at whatever level you happened to be at when you hit record.
        let vol = sh([setvolBin, "\"\(speakerName())\""], stderr: false)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let pct = (Double(vol).map { Int(($0 * 100).rounded()) }).map { "\($0)%" } ?? "—"
        let header = NSMenuItem(title: tr("speaker_volume", ["pct": pct]), action: nil, keyEquivalent: "")
        header.isEnabled = false
        m.addItem(header)
        m.addItem(withTitle: tr("volume_up"), action: #selector(volUp), keyEquivalent: "")
        m.addItem(withTitle: tr("volume_down"), action: #selector(volDown), keyEquivalent: "")
        m.addItem(.separator())
        m.addItem(withTitle: tr("open_latest_pdf"), action: #selector(openLatestPDF), keyEquivalent: "")
        m.addItem(withTitle: tr("open_calls"), action: #selector(openCalls), keyEquivalent: "")
        m.addItem(withTitle: tr("fix_audio"), action: #selector(fixAudio), keyEquivalent: "")
        m.addItem(.separator())
        let settings = NSMenuItem(title: tr("settings"), action: nil, keyEquivalent: "")
        let sub = NSMenu()
        sub.userInterfaceLayoutDirection = interfaceDirection()
        sub.addItem(languageMenu(tr("summary_language"), key: "summary_language",
                                 action: #selector(pickSummaryLanguage(_:))))
        sub.addItem(languageMenu(tr("interface_language"), key: "interface_language",
                                 action: #selector(pickInterfaceLanguage(_:))))
        sub.addItem(.separator())
        sub.addItem(languageMenu(tr("call_language"), key: "call_language",
                                 action: #selector(pickCallLanguage(_:)), withAuto: true))
        settings.submenu = sub
        m.addItem(settings)
        m.addItem(.separator())
        m.addItem(withTitle: tr("quit"), action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        for i in m.items where i.action != nil && i.action != #selector(NSApplication.terminate(_:)) {
            i.target = self
        }
        item.menu = m
        item.button?.performClick(nil)
        item.menu = nil  // right-click only; left-click keeps toggling
    }

    /// The real hardware behind the capture device — whatever output we saved on start,
    /// falling back to the current output when we are not recording.
    func speakerName() -> String {
        let prev = sh(["cat", "/tmp/callrec.prevout"], stderr: false)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if !prev.isEmpty { return prev }
        let cur = sh([setoutBin], stderr: false).trimmingCharacters(in: .whitespacesAndNewlines)
        return cur.isEmpty ? "MacBook Pro Speakers" : cur
    }

    @objc func volUp()   { sh([setvolBin, "\"\(speakerName())\"", "+0.0625"]) }
    @objc func volDown() { sh([setvolBin, "\"\(speakerName())\"", "-0.0625"]) }

    @objc func openCalls() {
        NSWorkspace.shared.open(URL(fileURLWithPath: callsDir))
    }

    /// A submenu listing the languages by their own names, with the current one ticked.
    func languageMenu(_ title: String, key: String, action: Selector,
                      withAuto: Bool = false) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        let menu = NSMenu()
        menu.userInterfaceLayoutDirection = interfaceDirection()
        let current = setting(key)
        if withAuto {
            let a = NSMenuItem(title: tr("auto"), action: action, keyEquivalent: "")
            a.target = self
            a.representedObject = "auto"
            a.state = current == "auto" ? .on : .off
            menu.addItem(a)
            menu.addItem(.separator())
        }
        for code in languageCodes {
            let i = NSMenuItem(title: nativeName(code), action: action, keyEquivalent: "")
            i.target = self
            i.representedObject = code
            i.state = code == current ? .on : .off
            menu.addItem(i)
        }
        item.submenu = menu
        return item
    }

    // The CLI does the writing, so validation and the file format live in one place.
    @objc func pickSummaryLanguage(_ sender: NSMenuItem) {
        guard let code = sender.representedObject as? String else { return }
        sh([callrec, "settings", "summary-language", code])
    }

    @objc func pickCallLanguage(_ sender: NSMenuItem) {
        guard let code = sender.representedObject as? String else { return }
        sh([callrec, "settings", "call-language", code])
    }

    @objc func pickInterfaceLanguage(_ sender: NSMenuItem) {
        guard let code = sender.representedObject as? String else { return }
        sh([callrec, "settings", "interface-language", code])
        render()                                         // tooltip in the new language now
    }

    // The summary PDF of the most recent call that has one. Folder names start with
    // YYYY-MM-DD_HHMM, so sorting by name sorts by when the call started. With none yet,
    // fall back to the folder rather than doing nothing.
    @objc func openLatestPDF() {
        let fm = FileManager.default
        let root = URL(fileURLWithPath: callsDir)
        let dirs = (try? fm.contentsOfDirectory(at: root, includingPropertiesForKeys: nil)) ?? []
        let latest = dirs.sorted { $0.lastPathComponent > $1.lastPathComponent }
            .map { $0.appendingPathComponent("analysis.pdf") }
            .first { fm.fileExists(atPath: $0.path) }
        if let pdf = latest { NSWorkspace.shared.open(pdf) } else { openCalls() }
    }

    // ponytail: the one-click version of "my volume keys stopped working after a crash".
    @objc func fixAudio() {
        let out = sh([callrec, "fix-audio"])
        let a = NSAlert()
        a.messageText = tr("audio_reset")
        a.informativeText = out.trimmingCharacters(in: .whitespacesAndNewlines)
        a.runModal()
    }

    func failed(_ message: String) {
        let a = NSAlert()
        a.alertStyle = .warning
        a.messageText = tr("recording_failed")
        a.informativeText = message.trimmingCharacters(in: .whitespacesAndNewlines)
        a.runModal()
    }

    func start() {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = tr("record_which")
        alert.informativeText = tr("record_hint")
        alert.addButton(withTitle: tr("start_recording"))
        alert.addButton(withTitle: tr("cancel"))

        // ponytail: name field + a room-mode checkbox, stacked. In-person meetings have no
        // system audio to capture, so switching the output device would be pure downside.
        //
        // NSButton(checkboxWithTitle:) comes back with autolayout ON, so setting .frame on it
        // did nothing and the checkbox rendered collapsed and misplaced. Turn autolayout off
        // explicitly, size it to its own title, and lay both controls out by hand.
        let width: CGFloat = 300
        let field = NSTextField(frame: NSRect(x: 0, y: 28, width: width, height: 24))
        field.placeholderString = "acme-renewal"
        field.stringValue = (try? String(contentsOfFile: lastProjectFile, encoding: .utf8))?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""

        let room = NSButton(checkboxWithTitle: tr("in_person"), target: nil, action: nil)
        room.translatesAutoresizingMaskIntoConstraints = true
        room.sizeToFit()
        room.frame = NSRect(x: 0, y: 0, width: max(room.frame.width, width), height: room.frame.height)

        let box = NSView(frame: NSRect(x: 0, y: 0, width: width, height: 28 + 24))
        box.autoresizingMask = [.width]
        box.addSubview(field)
        box.addSubview(room)
        alert.accessoryView = box
        alert.layout()                                  // size the alert around the accessory
        alert.window.initialFirstResponder = field
        guard alert.runModal() == .alertFirstButtonReturn else { return }

        let name = slug(field.stringValue)
        guard !name.isEmpty else { return }
        try? name.write(toFile: lastProjectFile, atomically: true, encoding: .utf8)

        isRoom = room.state == .on
        var args = [callrec, "start"]
        if isRoom { args.append("-r") }
        args.append(name)

        // ponytail: `callrec start` probes the audio devices with ffmpeg, which takes a
        // couple of seconds. Never do that on the main thread — a menu bar app that stops
        // drawing is indistinguishable from a crashed one. Show the recording state
        // optimistically, then correct it from the real result.
        state = .recording
        started = Date()
        startTicking()
        render()
        DispatchQueue.global().async {
            let out = sh(args)
            DispatchQueue.main.async {
                // If callrec refused (no BlackHole, already recording), don't sit there
                // showing a red dot and a running timer over a recording that never started.
                guard out.contains("recording (") else {
                    self.timer?.invalidate()
                    self.state = .idle
                    self.render()
                    self.failed(out)
                    return
                }
                self.adoptRealState()
                self.render()
            }
        }
    }

    func stop() {
        timer?.invalidate()
        state = .transcribing        // momentary: `callrec stop` returns in milliseconds now
        render()
        DispatchQueue.global().async {
            let out = sh([callrec, "stop"])
            DispatchQueue.main.async {
                self.state = .idle
                // ponytail: transcription is detached, so we are free the instant the file is
                // finalised. No modal alert either — the background job posts a notification
                // when the transcript is actually ready, which is minutes later for a long
                // call. A modal here used to block the whole app until whisper finished.
                self.refreshPending()
                self.render()
                if out.contains("no audio recorded") { self.failed(out) }
            }
        }
    }

    /// How many transcriptions are still chewing away in the background.
    func refreshPending() {
        let status = sh([callrec, "status"])
        pending = status
            .split(separator: "\n")
            .filter { $0.hasPrefix("transcribing → ") }
            .count
        // ponytail: poll unconditionally rather than only while pending > 0. Arming the timer
        // off the current count means one missed reading (a job that has not stamped its
        // marker yet) leaves the badge stuck at zero forever, with nothing to wake it.
        if pendingTimer == nil {
            pendingTimer = Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { _ in
                let before = self.pending
                self.refreshPending()
                if before != self.pending { self.render() }
            }
        }
    }

}
// ponytail: the old done() modal is gone on purpose. It fired only after whisper finished,
// which for a long call is many minutes after you clicked stop — by then you are in another
// meeting and a modal stealing focus is the last thing you want. The detached job posts a
// system notification instead, which you can ignore.

let app = NSApplication.shared
let delegate = App()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()

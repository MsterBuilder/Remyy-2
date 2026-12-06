// Remyy 2 for Mac: a native window around the same remyy.html page.
// Starts the local helper (remyy_server.py), shows the page in a WKWebView, and stops the helper on quit.
// Built by install_remyy_native.sh:  swiftc -O remyy_mac.swift -framework Cocoa -framework WebKit -framework Speech -framework AVFoundation -framework Security
import Cocoa
import WebKit
import Speech
import AVFoundation
import Security

let port = 8766            // Remyy 2 uses its own port, so it can run next to the original Remyy
let pageURL = URL(string: "http://localhost:\(port)/remyy.html")!


// MARK: iCloud memory
// Shares Remyy's memory with the iPhone app through iCloud key-value storage. It only turns on when this build is signed
// with the iCloud entitlement (install_remyy_native.sh does that when it finds your provisioning profile). Otherwise the
// page keeps its memory on this Mac only.
let kvKey = "remyy_memory_v1"
let iCloudOn: Bool = {
    guard let task = SecTaskCreateFromSelf(nil),
          let v = SecTaskCopyValueForEntitlement(task, "com.apple.developer.ubiquity-kvstore-identifier" as CFString, nil) else { return false }
    return (v as? String)?.isEmpty == false
}()

// MARK: wake word
// Safari's web view has no speech recognition, so this script gives the page a webkitSpeechRecognition
// that is backed by Apple's Speech framework (on-device when the Mac supports it).
let speechShim = """
(function(){
  if (window.SpeechRecognition || window.webkitSpeechRecognition) return;
  let active = null;
  const post = m => { try { window.webkit.messageHandlers.remyySR.postMessage(m); } catch (e) {} };
  class Rec {
    constructor(){ this.continuous=false; this.interimResults=false; this.lang="en-US";
      this.onresult=null; this.onerror=null; this.onend=null; this.onstart=null; this._on=false; }
    start(){ if (active && active !== this) { active._on = false; } active = this; this._on = true;
      post({cmd:"start", lang:this.lang}); if (this.onstart) this.onstart(); }
    abort(){ if (!this._on) return; this._on = false; if (active === this) active = null; post({cmd:"stop"}); }
    stop(){ this.abort(); }
  }
  window.SpeechRecognition = window.webkitSpeechRecognition = Rec;
  window.__remyySR = { native(ev){
    const r = active; if (!r || !r._on) return;
    if (ev.type === "result") {
      const alt = [{transcript: ev.transcript, confidence: 1}]; alt.isFinal = !!ev.final;
      if (r.onresult) r.onresult({resultIndex: 0, results: [alt]});
    } else if (ev.type === "error") { if (r.onerror) r.onerror({error: ev.error}); }
    else if (ev.type === "end") { r._on = false; active = null; if (r.onend) r.onend(); }
  }};
})();
"""

final class WakeListener {
    var engine = AVAudioEngine()
    var request: SFSpeechAudioBufferRecognitionRequest?
    var task: SFSpeechRecognitionTask?
    var running = false
    var gen = 0
    var emit: (([String: Any]) -> Void)?

    func start() {
        stop()
        SFSpeechRecognizer.requestAuthorization { [weak self] status in
            DispatchQueue.main.async {
                guard let self = self else { return }
                if status == .authorized { self.begin() }
                else { self.emit?(["type": "error", "error": "not-allowed"]); self.emit?(["type": "end"]) }
            }
        }
    }

    private func begin() {
        guard let rec = SFSpeechRecognizer(locale: Locale(identifier: "en-US")), rec.isAvailable else {
            emit?(["type": "error", "error": "service-not-allowed"]); emit?(["type": "end"]); return
        }
        gen += 1
        let my = gen
        let req = SFSpeechAudioBufferRecognitionRequest()
        req.shouldReportPartialResults = true
        if rec.supportsOnDeviceRecognition { req.requiresOnDeviceRecognition = true }
        request = req
        engine = AVAudioEngine()
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in req.append(buffer) }
        engine.prepare()
        do { try engine.start() } catch {
            teardown(); emit?(["type": "error", "error": "audio-capture"]); emit?(["type": "end"]); return
        }
        running = true
        task = rec.recognitionTask(with: req) { [weak self] result, error in
            DispatchQueue.main.async {
                guard let self = self, self.running, my == self.gen else { return }
                if let r = result {
                    self.emit?(["type": "result", "transcript": r.bestTranscription.formattedString, "final": r.isFinal])
                }
                if error != nil || (result?.isFinal ?? false) {
                    self.teardown()
                    self.emit?(["type": "end"])          // the page starts listening again by itself
                }
            }
        }
    }

    func stop() { gen += 1; teardown() }

    private func teardown() {
        running = false
        task?.cancel(); task = nil
        request?.endAudio(); request = nil
        if engine.isRunning { engine.stop() }
        engine.inputNode.removeTap(onBus: 0)
    }
}

/// A thin strip across the top of the page that drags the window (the page runs under the title bar, so the web view would
/// otherwise swallow the clicks). Double-click zooms the window, like a normal title bar.
final class DragStrip: NSView {
    override var mouseDownCanMoveWindow: Bool { true }
    override func mouseDown(with event: NSEvent) {
        if event.clickCount == 2 { window?.performZoom(nil) } else { window?.performDrag(with: event) }
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate, WKScriptMessageHandler {
    var window: NSWindow!
    var web: WKWebView!
    var helper: Process?
    var quitting = false
    var askedPermissions = false
    var enteredFullScreen = false
    var lastDownload: URL?
    var lastOtherApp: NSRunningApplication?    // the app that was in front before Remyy 2, where typing should go
    let wake = WakeListener()
    let dataDir = NSHomeDirectory() + "/.remyy"

    // MARK: launch
    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main) { [weak self] n in
            if let a = n.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication, a.processIdentifier != ProcessInfo.processInfo.processIdentifier {
                self?.lastOtherApp = a
            }
        }
        try? FileManager.default.createDirectory(atPath: dataDir, withIntermediateDirectories: true)
        buildWindow()
        stopStaleHelper()
        if !shell("/usr/sbin/lsof", ["-nP", "-iTCP:\(port)", "-sTCP:LISTEN", "-t"]).isEmpty {
            fail("Port \(port) is being used by another program. Quit it and open Remyy 2 again.")
            return
        }
        guard let script = Bundle.main.resourcePath.map({ $0 + "/remyy_server.py" }),
              FileManager.default.fileExists(atPath: script) else {
            fail("remyy_server.py is missing from the app. Run install_remyy_native.sh again.")
            return
        }
        guard let python = ["/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"]
            .first(where: { FileManager.default.isExecutableFile(atPath: $0) }) else {
            fail("Remyy 2 needs python3. Open Terminal and run: xcode-select --install")
            return
        }
        startHelper(python: python, script: script)
    }

    func startHelper(python: String, script: String) {
        let logPath = dataDir + "/launcher2.log"
        if !FileManager.default.fileExists(atPath: logPath) { FileManager.default.createFile(atPath: logPath, contents: nil) }
        let log = FileHandle(forWritingAtPath: logPath)
        _ = try? log?.seekToEnd()

        let p = Process()
        p.executableURL = URL(fileURLWithPath: python)
        p.arguments = [script, "--port", "\(port)", "--no-browser"]
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        env["PYTHONUNBUFFERED"] = "1"
        p.environment = env
        if let log = log { p.standardOutput = log; p.standardError = log }
        p.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async {
                guard let self = self, !self.quitting else { return }
                self.fail("The Remyy 2 helper stopped. Details are in \(self.dataDir)/launcher2.log")
            }
        }
        do { try p.run() } catch {
            fail("Could not start the Remyy 2 helper: \(error.localizedDescription)")
            return
        }
        helper = p
        try? "\(p.processIdentifier)".write(toFile: dataDir + "/helper2.pid", atomically: true, encoding: .utf8)

        // wait (off the main thread) until the helper answers, then load the page
        DispatchQueue.global().async { [weak self] in
            var up = false
            for _ in 0..<75 {
                if let d = try? Data(contentsOf: pageURL), !d.isEmpty { up = true; break }
                if let h = self?.helper, !h.isRunning { break }
                Thread.sleep(forTimeInterval: 0.2)
            }
            DispatchQueue.main.async {
                guard let self = self else { return }
                if up { self.web.load(URLRequest(url: pageURL)) }
                else if !self.quitting { self.fail("The Remyy 2 helper did not start. Details are in \(self.dataDir)/launcher2.log") }
            }
        }
    }

    func stopStaleHelper() {
        let pidFile = dataDir + "/helper2.pid"
        if let s = try? String(contentsOfFile: pidFile, encoding: .utf8),
           let pid = Int32(s.trimmingCharacters(in: .whitespacesAndNewlines)),
           shell("/bin/ps", ["-p", "\(pid)", "-o", "command="]).contains("remyy_server.py") {
            kill(pid, SIGTERM)
            Thread.sleep(forTimeInterval: 0.6)
        }
        try? FileManager.default.removeItem(atPath: pidFile)
    }

    func applicationWillTerminate(_ notification: Notification) {
        quitting = true
        wake.stop()
        helper?.terminate()
        try? FileManager.default.removeItem(atPath: dataDir + "/helper2.pid")
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    // MARK: window
    func buildWindow() {
        let config = WKWebViewConfiguration()
        config.mediaTypesRequiringUserActionForPlayback = []
        config.userContentController.addUserScript(WKUserScript(source: speechShim, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        config.userContentController.add(self, name: "remyySR")
        config.userContentController.add(self, name: "remyyAX")
        config.userContentController.add(self, name: "remyyInput")
        config.userContentController.addUserScript(WKUserScript(source: "window.REMYY_INPUT = true;", injectionTime: .atDocumentStart, forMainFrameOnly: true))
        if iCloudOn {
            config.userContentController.addUserScript(WKUserScript(source: "window.REMYY_KV = true;", injectionTime: .atDocumentStart, forMainFrameOnly: true))
            config.userContentController.add(self, name: "remyyKV")
            let kvs = NSUbiquitousKeyValueStore.default
            NotificationCenter.default.addObserver(forName: NSUbiquitousKeyValueStore.didChangeExternallyNotification, object: kvs, queue: .main) { [weak self] _ in
                if let s = self?.kvString() { self?.web.evaluateJavaScript("window.__remyyKV && window.__remyyKV.changed(\(s))", completionHandler: nil) }
            }
            kvs.synchronize()
        }
        wake.emit = { [weak self] ev in
            guard let self = self, let data = try? JSONSerialization.data(withJSONObject: ev),
                  let json = String(data: data, encoding: .utf8) else { return }
            self.web.evaluateJavaScript("window.__remyySR && window.__remyySR.native(\(json))", completionHandler: nil)
        }
        web = WKWebView(frame: .zero, configuration: config)
        web.navigationDelegate = self
        web.uiDelegate = self
        if #available(macOS 13.3, *) { web.isInspectable = true }   // Safari > Develop > Remyy 2 for debugging
        let blue = NSColor(red: 0.16, green: 0.24, blue: 0.46, alpha: 1)
        if #available(macOS 12.0, *) { web.underPageBackgroundColor = blue }

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1280, height: 800),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],   // the page fills the title bar area too, so it fades with the slider
                          backing: .buffered, defer: false)
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden
        window.backgroundColor = blue
        window.collectionBehavior = [.fullScreenPrimary]
        window.contentView = web
        let strip = DragStrip()
        strip.translatesAutoresizingMaskIntoConstraints = false
        web.addSubview(strip)
        NSLayoutConstraint.activate([
            strip.topAnchor.constraint(equalTo: web.topAnchor),
            strip.leadingAnchor.constraint(equalTo: web.leadingAnchor),
            strip.trailingAnchor.constraint(equalTo: web.trailingAnchor),
            strip.heightAnchor.constraint(equalToConstant: 20)
        ])
        window.delegate = self
        window.center()
        window.setFrameAutosaveName("Remyy2Main")      // remembers the window size and position
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    // MARK: menu
    func buildMenu() {
        let main = NSMenu()
        func add(_ menu: NSMenu, _ title: String, _ action: Selector?, _ key: String,
                 _ mods: NSEvent.ModifierFlags = .command, target: AnyObject? = nil) {
            let i = NSMenuItem(title: title, action: action, keyEquivalent: key)
            i.keyEquivalentModifierMask = mods
            i.target = target
            menu.addItem(i)
        }
        func submenu(_ title: String) -> NSMenu {
            let holder = NSMenuItem(); main.addItem(holder)
            let m = NSMenu(title: title); holder.submenu = m
            return m
        }
        let app = submenu("Remyy 2")
        add(app, "About Remyy 2", #selector(NSApplication.orderFrontStandardAboutPanel(_:)), "")
        app.addItem(.separator())
        add(app, "Hide Remyy 2", #selector(NSApplication.hide(_:)), "h")
        app.addItem(.separator())
        add(app, "Quit Remyy 2", #selector(NSApplication.terminate(_:)), "q")

        let edit = submenu("Edit")
        add(edit, "Undo", Selector(("undo:")), "z")
        add(edit, "Redo", Selector(("redo:")), "z", [.command, .shift])
        edit.addItem(.separator())
        add(edit, "Cut", #selector(NSText.cut(_:)), "x")
        add(edit, "Copy", #selector(NSText.copy(_:)), "c")
        add(edit, "Paste", #selector(NSText.paste(_:)), "v")
        add(edit, "Select All", #selector(NSText.selectAll(_:)), "a")

        let view = submenu("View")
        add(view, "Reload", #selector(reloadPage), "r", target: self)
        add(view, "Enter Full Screen", #selector(NSWindow.toggleFullScreen(_:)), "f", [.command, .control])

        let win = submenu("Window")
        add(win, "Minimize", #selector(NSWindow.performMiniaturize(_:)), "m")
        add(win, "Zoom", #selector(NSWindow.performZoom(_:)), "")
        NSApp.windowsMenu = win
        NSApp.mainMenu = main
    }

    @objc func reloadPage() {
        if web.url == nil { web.load(URLRequest(url: pageURL)) } else { web.reload() }
    }

    // MARK: web view
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard isOwnPage(message.frameInfo.request.url),
              let body = message.body as? [String: Any], let cmd = body["cmd"] as? String else { return }
        if message.name == "remyyInput" {
            runInput(body)
            return
        }
        if message.name == "remyyAX" {
            // Remyy 2's helper clicks and types for you. macOS only lists an app under Privacy & Security > Accessibility
            // (and Screen Recording) once it has asked, so ask here, once per launch, when control is switched on.
            if !askedPermissions || (body["force"] as? Bool) == true {
                askedPermissions = true
                let opts = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
                _ = AXIsProcessTrustedWithOptions(opts)
                if !CGPreflightPostEventAccess() { _ = CGRequestPostEventAccess() }      // macOS 27: control of other apps is "System & App Protection Override"
                if (body["force"] as? Bool) == true, let u = URL(string: "x-apple.systempreferences:com.apple.preference.security") { NSWorkspace.shared.open(u) }
                if !CGPreflightScreenCaptureAccess() { _ = CGRequestScreenCaptureAccess() }
            }
            return
        }
        if message.name == "remyyKV", iCloudOn {
            let kvs = NSUbiquitousKeyValueStore.default
            if cmd == "get" {
                let arg = kvString() ?? "null"
                web.evaluateJavaScript("window.__remyyKV && window.__remyyKV.got(\(arg))", completionHandler: nil)
            } else if cmd == "set", let str = body["data"] as? String, str.utf8.count < 200_000 {
                kvs.set(Data(str.utf8), forKey: kvKey)
                kvs.synchronize()
            }
            return
        }
        guard message.name == "remyySR" else { return }
        if cmd == "start" { wake.start() } else if cmd == "stop" { wake.stop() }
    }

    // MARK: clicking and typing, done by the app itself
    // macOS grants "control of other apps" to the app you added in System & App Protection Override, so the app (not the
    // Python helper) posts the clicks and keys. It first asks the helper to confirm the one-time grant that the page got
    // after you clicked Allow on the exact action; without it nothing happens.
    func runInput(_ body: [String: Any]) {
        guard let id = body["id"] as? Int, let action = body["action"] as? String else { return }
        let args = body["args"] as? [String: Any] ?? [:]
        let verify = body["verify"] as? String ?? ""
        DispatchQueue.global().async {
            var result: [String: Any]
            if action == "control_status" {
                result = ["ok": true, "by": "app", "accessibility": AXIsProcessTrusted(), "post_event": CGPreflightPostEventAccess(),
                          "screen_recording": CGPreflightScreenCaptureAccess()]
            } else if !["click_screen", "type_text", "press_key", "move_window"].contains(action) {
                result = ["ok": false, "error": "Unknown action"]
            } else if action == "move_window" {         // only moves a window to another display: needs no click-by-click approval
                result = self.moveWindow(args)
            } else if !self.consumeGrant(verify) {
                result = ["ok": false, "error": "This needs the user's approval first."]
            } else {
                result = self.performInput(action, args)
            }
            let data = (try? JSONSerialization.data(withJSONObject: result)) ?? Data("{}".utf8)
            let js = String(data: data, encoding: .utf8) ?? "{}"
            DispatchQueue.main.async {
                self.web.evaluateJavaScript("window.__remyyInput && window.__remyyInput.done(\(id), \(js))", completionHandler: nil)
            }
        }
    }

    func consumeGrant(_ body: String) -> Bool {
        guard !body.isEmpty, let url = URL(string: "http://127.0.0.1:\(port)/api/mac") else { return false }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = Data(body.utf8)
        req.timeoutInterval = 5
        var ok = false
        let sem = DispatchSemaphore(value: 0)
        URLSession.shared.dataTask(with: req) { data, _, _ in
            if let d = data, let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any], (j["ok"] as? Bool) == true { ok = true }
            sem.signal()
        }.resume()
        sem.wait()
        return ok
    }

    // MARK: displays and window placement
    // Display 1 is the main display (the one with the menu bar); the others follow left to right.
    // Rectangles are global points with the origin at the top-left of the main display, like clicks and window positions.
    struct Disp { let number: Int; let frame: CGRect; let visible: CGRect }

    func displayList() -> [Disp] {
        let screens = DispatchQueue.main.sync { NSScreen.screens }
        guard let first = screens.first else { return [] }
        let mh = first.frame.height
        func top(_ r: CGRect) -> CGRect { CGRect(x: r.minX, y: mh - r.maxY, width: r.width, height: r.height) }
        let items = screens.map { (top($0.frame), top($0.visibleFrame)) }
        let rest = items.dropFirst().sorted { ($0.0.minX, $0.0.minY) < ($1.0.minX, $1.0.minY) }
        return ([items[0]] + rest).enumerated().map { Disp(number: $0.offset + 1, frame: $0.element.0, visible: $0.element.1) }
    }

    func moveWindow(_ a: [String: Any]) -> [String: Any] {
        if !AXIsProcessTrusted() {
            return ["ok": false, "error": "Allow Remyy 2 under System Settings > Privacy & Security > System & App Protection Override, then restart Remyy 2."]
        }
        let name = (a["app"] as? String)?.trimmingCharacters(in: .whitespaces) ?? ""
        guard name.range(of: "^[\\w .&+\\-()']{1,60}$", options: .regularExpression) != nil else { return ["ok": false, "error": "Invalid application name"] }
        let ds = displayList()
        guard let dn = (a["display"] as? NSNumber)?.intValue, dn >= 1, dn <= ds.count else {
            return ["ok": false, "error": "Say which display to use, 1 to \(ds.count)"]
        }
        let area = ds[dn - 1].visible
        let n = name.lowercased()
        func names(_ x: NSRunningApplication) -> (String, String) {
            ((x.localizedName ?? "").lowercased(), (x.bundleURL?.deletingPathExtension().lastPathComponent ?? "").lowercased())
        }
        var win: AXUIElement?
        var appFound = false
        for _ in 0..<30 {                       // the app may still be starting, so wait up to 6 s for a window
            let apps = DispatchQueue.main.sync { NSWorkspace.shared.runningApplications.filter { $0.activationPolicy == .regular } }
            let hit = apps.first { names($0).0 == n || names($0).1 == n } ?? apps.first { names($0).0.contains(n) || names($0).1.contains(n) }
            if let app = hit {
                appFound = true
                let ax = AXUIElementCreateApplication(app.processIdentifier)
                var w: CFTypeRef?
                if AXUIElementCopyAttributeValue(ax, kAXFocusedWindowAttribute as CFString, &w) == .success, let f = w {
                    win = (f as! AXUIElement); break
                }
                var ws: CFTypeRef?
                if AXUIElementCopyAttributeValue(ax, kAXWindowsAttribute as CFString, &ws) == .success, let arr = ws as? [AXUIElement], let first = arr.first {
                    win = first; break
                }
            }
            Thread.sleep(forTimeInterval: 0.2)
        }
        guard let window = win else {
            return ["ok": false, "error": appFound ? "\(name) has no window to move" : "\(name) is not running. Open it first."]
        }
        func setPos(_ p: CGPoint) -> Bool {
            var pt = p
            guard let v = AXValueCreate(.cgPoint, &pt) else { return false }
            return AXUIElementSetAttributeValue(window, kAXPositionAttribute as CFString, v) == .success
        }
        func setSize(_ s: CGSize) {
            var sz = s
            if let v = AXValueCreate(.cgSize, &sz) { _ = AXUIElementSetAttributeValue(window, kAXSizeAttribute as CFString, v) }
        }
        func currentSize() -> CGSize {
            var sv: CFTypeRef?
            var sz = CGSize.zero
            if AXUIElementCopyAttributeValue(window, kAXSizeAttribute as CFString, &sv) == .success, let v = sv { AXValueGetValue(v as! AXValue, .cgSize, &sz) }
            return sz
        }
        func currentPos() -> CGPoint {
            var pv: CFTypeRef?
            var pt = CGPoint.zero
            if AXUIElementCopyAttributeValue(window, kAXPositionAttribute as CFString, &pv) == .success, let v = pv { AXValueGetValue(v as! AXValue, .cgPoint, &pt) }
            return pt
        }
        let fill = (a["fill"] as? Bool) == true
        var size = currentSize()
        if fill || size.width <= 0 || size.height <= 0 { size = area.size }
        size = CGSize(width: min(size.width, area.width), height: min(size.height, area.height))
        let origin = fill ? area.origin : CGPoint(x: area.minX + (area.width - size.width) / 2, y: area.minY + (area.height - size.height) / 2)
        if !setPos(origin) {
            return ["ok": false, "error": "\(name) would not let its window move (it may be full screen; leave full screen first)"]
        }
        setSize(size)
        _ = setPos(origin)                      // some apps shift the window when it resizes, so place it once more
        _ = AXUIElementPerformAction(window, kAXRaiseAction as CFString)
        let at = currentPos(), now = currentSize()
        return ["ok": true, "moved": name, "display": dn, "x": Int(at.x), "y": Int(at.y), "width": Int(now.width), "height": Int(now.height)]
    }

    func performInput(_ action: String, _ a: [String: Any]) -> [String: Any] {
        if !AXIsProcessTrusted() {
            return ["ok": false, "error": "Allow Remyy 2 under System Settings > Privacy & Security > System & App Protection Override, then restart Remyy 2."]
        }
        // Pick where the input goes: the app named, or else the app that was in front before Remyy 2. Never Remyy 2 itself.
        let me = ProcessInfo.processInfo.processIdentifier
        let front: () -> NSRunningApplication? = { DispatchQueue.main.sync { NSWorkspace.shared.frontmostApplication } }
        let name = (a["app"] as? String)?.trimmingCharacters(in: .whitespaces) ?? ""
        if !name.isEmpty {
            guard name.range(of: "^[\\w .&+\\-()']{1,60}$", options: .regularExpression) != nil else { return ["ok": false, "error": "Invalid application name"] }
            let p = Process()                      // open -a launches it if needed and brings it to the front
            p.executableURL = URL(fileURLWithPath: "/usr/bin/open")
            p.arguments = ["-a", name]
            try? p.run()
            p.waitUntilExit()
            if p.terminationStatus != 0 { return ["ok": false, "error": "Could not find an app called \(name)"] }
            var up = false
            for _ in 0..<40 {          // wait up to 8 s for it to really be in front (a fresh launch takes a moment)
                if let f = front(), f.processIdentifier != me {
                    let n = name.lowercased(), shown = (f.localizedName ?? "").lowercased()
                    let file = (f.bundleURL?.deletingPathExtension().lastPathComponent ?? "").lowercased()
                    if shown == n || file == n || shown.contains(n) || file.contains(n) || (!shown.isEmpty && n.contains(shown)) { up = true; break }
                }
                Thread.sleep(forTimeInterval: 0.2)
            }
            if !up { return ["ok": false, "error": "\(name) did not come to the front, so nothing was typed or clicked"] }
            Thread.sleep(forTimeInterval: 0.5)
        } else if front()?.processIdentifier == me {
            guard let prev = lastOtherApp, !prev.isTerminated else {
                return ["ok": false, "error": "Remyy 2 is in front. Say which app to use (the app argument)."]
            }
            _ = DispatchQueue.main.sync { prev.activate(options: [.activateAllWindows]) }
            Thread.sleep(forTimeInterval: 0.3)
            if front()?.processIdentifier != prev.processIdentifier, let bid = prev.bundleIdentifier {
                let p = Process()
                p.executableURL = URL(fileURLWithPath: "/usr/bin/open")
                p.arguments = ["-b", bid]
                try? p.run()
                p.waitUntilExit()
            }
            for _ in 0..<20 {
                if front()?.processIdentifier == prev.processIdentifier { break }
                Thread.sleep(forTimeInterval: 0.1)
            }
            Thread.sleep(forTimeInterval: 0.3)
        }
        guard let target = front(), target.processIdentifier != me else {
            return ["ok": false, "error": "Remyy 2 is still in front, so nothing was typed or clicked. Say which app to use."]
        }
        let into = target.localizedName ?? "the front app"
        let pid = target.processIdentifier
        let axApp = AXUIElementCreateApplication(pid)
        func focusedValue() -> String? {        // the text of the field that has the keyboard focus in the target app, if it shows one
            var el: CFTypeRef?
            guard AXUIElementCopyAttributeValue(axApp, kAXFocusedUIElementAttribute as CFString, &el) == .success, let e = el else { return nil }
            var v: CFTypeRef?
            guard AXUIElementCopyAttributeValue(e as! AXUIElement, kAXValueAttribute as CFString, &v) == .success else { return nil }
            return v as? String
        }
        if action == "type_text" {              // wait for a window to type into (a new document can take a moment to open)
            var hasWin = false
            for _ in 0..<30 {
                var w: CFTypeRef?
                if AXUIElementCopyAttributeValue(axApp, kAXFocusedWindowAttribute as CFString, &w) == .success, w != nil { hasWin = true; break }
                Thread.sleep(forTimeInterval: 0.1)
            }
            if !hasWin { return ["ok": false, "error": "\(into) has no window open to type into. Open a new document first (for example cmd+n in that app)."] }
            Thread.sleep(forTimeInterval: 0.2)
        }
        let tap = CGEventTapLocation.cghidEventTap
        switch action {
        case "click_screen":
            guard let x = (a["x"] as? NSNumber)?.doubleValue, let y = (a["y"] as? NSNumber)?.doubleValue, x >= 0, x <= 1000, y >= 0, y <= 1000 else {
                return ["ok": false, "error": "x and y are 0 to 1000 across the display"]
            }
            var b = CGDisplayBounds(CGMainDisplayID())
            if let dn = (a["display"] as? NSNumber)?.intValue {
                let ds = displayList()
                guard dn >= 1, dn <= ds.count else { return ["ok": false, "error": "There is no display \(dn); this Mac has \(ds.count)"] }
                b = ds[dn - 1].frame
            }
            let pt = CGPoint(x: b.minX + x / 1000 * b.width, y: b.minY + y / 1000 * b.height)
            let right = (a["button"] as? String)?.lowercased() == "right"
            let btn: CGMouseButton = right ? .right : .left
            let types: [CGEventType] = right ? [.rightMouseDown, .rightMouseUp] : [.leftMouseDown, .leftMouseUp]
            CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: btn)?.post(tap: tap)
            Thread.sleep(forTimeInterval: 0.05)
            let clicks = (a["double"] as? Bool) == true ? 2 : 1
            for n in 1...clicks {
                for t in types {
                    let ev = CGEvent(mouseEventSource: nil, mouseType: t, mouseCursorPosition: pt, mouseButton: btn)
                    ev?.setIntegerValueField(.mouseEventClickState, value: Int64(n))
                    ev?.post(tap: tap)
                }
                Thread.sleep(forTimeInterval: 0.05)
            }
            return ["ok": true, "clicked": [Int(pt.x), Int(pt.y)], "app_in_front": into]
        case "type_text":
            let text = String((a["text"] as? String ?? "").prefix(500))
            if text.isEmpty { return ["ok": false, "error": "Nothing to type"] }
            let before = focusedValue()
            for (i, line) in text.components(separatedBy: "\n").enumerated() {
                if i > 0 {
                    for d in [true, false] { CGEvent(keyboardEventSource: nil, virtualKey: 36, keyDown: d)?.postToPid(pid) }
                }
                let units = Array(line.utf16)
                var start = 0
                while start < units.count {
                    let chunk = Array(units[start..<min(start + 16, units.count)])
                    for d in [true, false] {
                        if let ev = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: d) {
                            chunk.withUnsafeBufferPointer { buf in
                                ev.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: buf.baseAddress)
                            }
                            ev.postToPid(pid)
                        }
                    }
                    start += 16
                    Thread.sleep(forTimeInterval: 0.01)
                }
            }
            Thread.sleep(forTimeInterval: 0.3)
            if let b0 = before, let after = focusedValue(), after == b0 {
                return ["ok": false, "error": "The keys were sent to \(into) but the text did not appear in the focused field. A dialog may be open there, or nothing that takes text is selected."]
            }
            return ["ok": true, "typed_chars": text.count, "typed_into": into, "checked": before != nil]
        case "press_key":
            let codes: [String: CGKeyCode] = [
                "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14,
                "r": 15, "y": 16, "t": 17, "o": 31, "u": 32, "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
                "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26, "8": 28, "0": 29,
                "return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "backspace": 51, "escape": 53, "esc": 53,
                "left": 123, "right": 124, "down": 125, "up": 126, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
                "forwarddelete": 117]
            let key = (a["key"] as? String ?? "").lowercased().trimmingCharacters(in: .whitespaces)
            guard let code = codes[key] else {
                return ["ok": false, "error": "Unknown key. Use a letter, digit, return, tab, space, delete, escape, an arrow, home, end, pageup or pagedown."]
            }
            var flags = CGEventFlags()
            for m in (a["modifiers"] as? [String]) ?? [] {
                switch m.lowercased() {
                case "cmd", "command": flags.insert(.maskCommand)
                case "shift": flags.insert(.maskShift)
                case "option", "alt": flags.insert(.maskAlternate)
                case "ctrl", "control": flags.insert(.maskControl)
                default: return ["ok": false, "error": "Modifiers can be cmd, shift, option or ctrl"]
                }
            }
            for d in [true, false] {
                let ev = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: d)
                if !flags.isEmpty { ev?.flags = flags }
                ev?.postToPid(pid)
            }
            Thread.sleep(forTimeInterval: 0.5)       // give the app a moment to react (a new window, a dialog) before the next step
            return ["ok": true, "pressed": key, "sent_to": into]
        default:
            return ["ok": false, "error": "Unknown action"]
        }
    }

    /// The iCloud memory blob as a JavaScript string literal (nil when there is none).
    func kvString() -> String? {
        guard let d = NSUbiquitousKeyValueStore.default.data(forKey: kvKey), let str = String(data: d, encoding: .utf8),
              let j = try? JSONSerialization.data(withJSONObject: str, options: [.fragmentsAllowed]) else { return nil }
        return String(data: j, encoding: .utf8)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        // The page paints its own backdrop (so its transparency slider can fade it), so the window itself is see-through.
        window.isOpaque = false
        window.backgroundColor = .clear
        if web.responds(to: NSSelectorFromString("_setDrawsBackground:")) { web.setValue(false, forKey: "drawsBackground") }
        if #available(macOS 12.0, *) { web.underPageBackgroundColor = .clear }
        if !enteredFullScreen {                       // start full screen, like the Chrome version, unless "Start in a window" is ticked
            enteredFullScreen = true
            web.evaluateJavaScript("(function(){try{return localStorage.getItem('remyy_startwin')==='1'}catch(e){return false}})()") { [weak self] v, _ in
                if (v as? Bool) == true { return }
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) {
                    guard let w = self?.window, !w.styleMask.contains(.fullScreen) else { return }
                    w.toggleFullScreen(nil)
                }
            }
        }
    }

    /// True only for Remyy 2's own page: http on localhost or 127.0.0.1 at Remyy 2's port.
    func isOwnPage(_ url: URL?) -> Bool {
        guard let u = url, u.scheme == "http", let h = u.host, h == "localhost" || h == "127.0.0.1" else { return false }
        return u.port == port
    }

    func isLocal(_ url: URL?) -> Bool {
        guard let h = url?.host else { return true }
        return h == "localhost" || h == "127.0.0.1"
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if navigationAction.shouldPerformDownload { decisionHandler(.download); return }
        if let u = navigationAction.request.url, let s = u.scheme, s.hasPrefix("http"), !isLocal(u) {
            NSWorkspace.shared.open(u)                // links to other sites open in your normal browser
            decisionHandler(.cancel); return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        decisionHandler(navigationResponse.canShowMIMEType ? .allow : .download)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { download.delegate = self }
    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { download.delegate = self }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let u = navigationAction.request.url, u.scheme?.hasPrefix("http") == true { NSWorkspace.shared.open(u) }
        return nil
    }

    // microphone and camera: allowed for Remyy's own page only
    func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                 initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType,
                 decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        decisionHandler((origin.host == "localhost" || origin.host == "127.0.0.1") && origin.port == port && origin.protocol == "http" ? .grant : .deny)
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let a = NSAlert(); a.messageText = "Remyy 2"; a.informativeText = message; a.runModal(); completionHandler()
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let a = NSAlert(); a.messageText = "Remyy 2"; a.informativeText = message
        a.addButton(withTitle: "OK"); a.addButton(withTitle: "Cancel")
        completionHandler(a.runModal() == .alertFirstButtonReturn)
    }

    // MARK: downloads (the conversation log export) go to ~/Downloads
    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let dir = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask)[0]
        let base = (suggestedFilename as NSString).deletingPathExtension
        let ext = (suggestedFilename as NSString).pathExtension
        var url = dir.appendingPathComponent(suggestedFilename)
        var n = 2
        while FileManager.default.fileExists(atPath: url.path) {
            url = dir.appendingPathComponent(ext.isEmpty ? "\(base) \(n)" : "\(base) \(n).\(ext)")
            n += 1
        }
        lastDownload = url
        completionHandler(url)
    }

    func downloadDidFinish(_ download: WKDownload) {
        if let u = lastDownload { NSWorkspace.shared.activateFileViewerSelecting([u]) }
    }

    // MARK: helpers
    func shell(_ path: String, _ args: [String]) -> String {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: path)
        p.arguments = args
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = Pipe()
        do { try p.run() } catch { return "" }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        return String(decoding: data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    func fail(_ message: String) {
        quitting = true
        helper?.terminate()
        let a = NSAlert()
        a.messageText = "Remyy 2"
        a.informativeText = message
        a.runModal()
        NSApp.terminate(nil)
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()

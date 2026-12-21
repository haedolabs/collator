// The Collator app for the Mac: starts the page from the copy of Collator inside the app, which opens it in the
// person's browser. Nothing leaves the computer.
//
// The app holds the page's standard input. The page stops when that closes, so it ends with the app however the
// app ends, and a line "open" on it opens the page in the browser again. The page's key stays with the page.
// Closing the window quits the app.
//
// Built by mac/package.py, which puts Collator in Resources/engine and a Python to run it in Resources/python.
// Built with -D CHECK, it is the page's process with no window, for the tests: <program> ENGINE [open] [stop].

import AppKit

/// The page, as a process of the engine inside the app.
final class Page {
    private let process = Process()
    private let asks = Pipe()
    /// Called on the main queue once the page answers.
    var ready: () -> Void = {}
    /// Called on the main queue once the page is gone, with what it last said was wrong.
    var ended: (String) -> Void = { _ in }

    func start(_ engine: URL) throws {
        let says = Pipe(), problems = Pipe()
        process.executableURL = engine
        process.arguments = ["page", "--until-input-closes"]
        process.standardInput = asks
        process.standardOutput = says
        process.standardError = problems
        try process.run()
        // The page prints one line when it answers. Only a whole line counts.
        Thread.detachNewThread { [self] in
            var answered = false
            while true {
                let heard = says.fileHandleForReading.availableData
                if heard.isEmpty { break }
                if !answered && heard.contains(0x0A) {
                    answered = true
                    DispatchQueue.main.async { self.ready() }
                }
            }
        }
        // Everything the page says is wrong is read before its end is reported, so the reason is never lost.
        Thread.detachNewThread { [self] in
            var last = Data()
            while true {
                let heard = problems.fileHandleForReading.availableData
                if heard.isEmpty { break }
                last = Data((last + heard).suffix(4096))
            }
            process.waitUntilExit()
            let reason = Page.reason(String(decoding: last, as: UTF8.self))
            DispatchQueue.main.async { self.ended(reason) }
        }
    }

    /// Opens the page in the browser again.
    func open() {
        try? asks.fileHandleForWriting.write(contentsOf: Data("open\n".utf8))
    }

    /// Lets go of the page, which then stops by itself, and waits a moment for it.
    func stop() {
        try? asks.fileHandleForWriting.close()
        let deadline = Date().addingTimeInterval(3)
        while process.isRunning && Date() < deadline { usleep(50_000) }
        if process.isRunning { process.terminate() }
    }

    /// The last problem among what the page said: its last line marked as an error, or else its last line.
    static func reason(_ said: String) -> String {
        let lines = said.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        let last = lines.last(where: { $0.hasPrefix("error: ") }) ?? lines.last ?? ""
        return last.hasPrefix("error: ") ? String(last.dropFirst("error: ".count)) : last
    }
}

signal(SIGPIPE, SIG_IGN)  // asking a page that is gone fails quietly

#if CHECK

let page = Page()
let asked = CommandLine.arguments.dropFirst(2)
page.ready = {
    print("ready")
    if asked.contains("open") { page.open() }
    if asked.contains("stop") { page.stop() }
}
page.ended = { reason in
    print("ended: \(reason)")
    exit(0)
}
try page.start(URL(fileURLWithPath: CommandLine.arguments[1]))
dispatchMain()

#else

final class AppDelegate: NSObject, NSApplicationDelegate {
    private let name = Bundle.main.object(forInfoDictionaryKey: "CFBundleName") as? String ?? "Collator"
    private let page = Page()
    private var window: NSWindow?
    private let status = NSTextField(wrappingLabelWithString: "Starting…")
    private lazy var openButton = NSButton(title: "Open \(name)", target: self, action: #selector(openPage))
    private var quitting = false

    func applicationDidFinishLaunching(_ note: Notification) {
        NSApp.mainMenu = menu()
        window = statusWindow()
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        start()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        window?.makeKeyAndOrderFront(nil)
        return true
    }

    func applicationWillTerminate(_ note: Notification) {
        quitting = true
        page.stop()
    }

    @objc private func openPage() {
        page.open()
    }

    private func start() {
        guard let engine = Bundle.main.resourceURL?.appendingPathComponent("engine/bin/collator"),
              FileManager.default.isExecutableFile(atPath: engine.path) else {
            return stop("This copy of \(name) is incomplete. Download it again.")
        }
        page.ready = { [weak self] in
            self?.status.stringValue = "Open in your browser, on this computer only. Close this window to stop it."
            self?.openButton.isEnabled = true
        }
        page.ended = { [weak self] reason in
            guard let self, !self.quitting else { return }
            self.stop(reason.isEmpty ? "\(self.name) stopped." : reason)
        }
        do {
            try page.start(engine)
        } catch {
            stop("\(name) could not start: \(error.localizedDescription)")
        }
    }

    private func stop(_ message: String) {
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = "\(name) is not running"
        alert.informativeText = message
        alert.addButton(withTitle: "Quit")
        alert.runModal()
        quitting = true
        NSApp.terminate(nil)
    }

    private func statusWindow() -> NSWindow {
        let title = NSTextField(labelWithString: name)
        title.font = .systemFont(ofSize: 22, weight: .semibold)
        let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ""
        let maker = NSTextField(labelWithString: "\(version) · By Haedo Labs™")
        maker.font = .systemFont(ofSize: 11)
        maker.textColor = .secondaryLabelColor
        status.textColor = .secondaryLabelColor
        status.preferredMaxLayoutWidth = 312
        openButton.keyEquivalent = "\r"
        openButton.isEnabled = false
        let stack = NSStackView(views: [title, maker, status, openButton])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 8
        stack.setCustomSpacing(16, after: maker)
        stack.setCustomSpacing(16, after: status)
        stack.edgeInsets = NSEdgeInsets(top: 24, left: 24, bottom: 24, right: 24)
        let made = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 360, height: 190),
                            styleMask: [.titled, .closable, .miniaturizable], backing: .buffered, defer: false)
        made.title = name
        made.contentView = stack
        made.isReleasedWhenClosed = false
        made.center()
        return made
    }

    private func menu() -> NSMenu {
        let bar = NSMenu()
        let app = NSMenu()
        app.addItem(withTitle: "About \(name)", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        app.addItem(.separator())
        app.addItem(withTitle: "Hide \(name)", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        app.addItem(withTitle: "Quit \(name)", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let windows = NSMenu(title: "Window")
        windows.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windows.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        for submenu in [app, windows] {
            let item = NSMenuItem()
            item.submenu = submenu
            bar.addItem(item)
        }
        NSApp.windowsMenu = windows
        return bar
    }
}

let delegate = AppDelegate()
NSApplication.shared.delegate = delegate
NSApplication.shared.setActivationPolicy(.regular)
NSApplication.shared.run()

#endif

import AppKit
import AVFoundation
import Foundation
import WebKit

// The team and desktop servers use separate endpoints. Only load our loopback UI here.
@MainActor
final class DesktopWindow: NSObject, NSApplicationDelegate, NSWindowDelegate, WKUIDelegate,
                           WKNavigationDelegate, WKDownloadDelegate, WKScriptMessageHandlerWithReply {
    private var window: NSWindow!
    private let mic = Microphone()
    private var browser: WKWebView!
    private var service: Process?
    private var banner: NSTextField!
    private var downloads = Set<WKDownload>()
    private var terminating = false
    private var canQuit = false
    private var attempts = 0
    private var launches = 0
    private let instance = UUID().uuidString
    private let environment = ProcessInfo.processInfo.environment
    private lazy var appVersion = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ""
    private lazy var port: Int = Int(environment["CREWLOOM_PORT"] ?? "") ?? 47861
    private lazy var url = URL(string: "http://127.0.0.1:\(port)/")!

    func applicationDidFinishLaunching(_ notification: Notification) {
        menu()
        let configuration = WKWebViewConfiguration()
        configuration.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "chooseSource")
        configuration.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "groupAudio")
        configuration.mediaTypesRequiringUserActionForPlayback = []
        browser = WKWebView(frame: .zero, configuration: configuration)
        browser.uiDelegate = self
        browser.navigationDelegate = self
        let available = NSScreen.main?.visibleFrame.size ?? NSSize(width: 1460, height: 930)
        let rect = NSRect(x: 0, y: 0, width: min(1560, available.width * 0.94), height: min(1020, available.height * 0.91))
        window = NSWindow(contentRect: rect, styleMask: [.titled,.closable,.resizable,.miniaturizable], backing: .buffered, defer: false)
        window.title = "Crewloom"
        window.minSize = NSSize(width: 680, height: 510)
        window.delegate = self
        window.isReleasedWhenClosed = false
        window.center()
        window.setFrameAutosaveName("CrewloomMainFrame")
        window.contentView = browser
        banner = NSTextField(labelWithString: "正在连接 Crewloom…")
        banner.translatesAutoresizingMaskIntoConstraints = false
        banner.textColor = .secondaryLabelColor
        browser.addSubview(banner)
        NSLayoutConstraint.activate([banner.centerXAnchor.constraint(equalTo: browser.centerXAnchor),
                                     banner.centerYAnchor.constraint(equalTo: browser.centerYAnchor)])
        window.makeKeyAndOrderFront(nil)
        launch()
        connect()
    }

    private func menu() {
        let bar = NSMenu()
        let appItem = NSMenuItem()
        appItem.submenu = NSMenu(title: "Crewloom")
        appItem.submenu?.addItem(withTitle: "关于 Crewloom", action: #selector(about), keyEquivalent: "")
        appItem.submenu?.addItem(.separator())
        appItem.submenu?.addItem(withTitle: "隐藏 Crewloom", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appItem.submenu?.addItem(withTitle: "退出 Crewloom", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        bar.addItem(appItem)
        let edit = NSMenu(title: "编辑")
        for (title, selector, key) in [("撤销", "undo:", "z"), ("重做", "redo:", "Z"), ("剪切", "cut:", "x"),
                                       ("复制", "copy:", "c"), ("粘贴", "paste:", "v"), ("全选", "selectAll:", "a")] {
            edit.addItem(withTitle: title, action: Selector(selector), keyEquivalent: key)
        }
        let editItem = NSMenuItem()
        editItem.submenu = edit
        bar.addItem(editItem)
        let actions = NSMenu(title: "窗口")
        actions.addItem(withTitle: "显示主窗口", action: #selector(show), keyEquivalent: "1")
        actions.addItem(withTitle: "搜索群消息", action: #selector(search), keyEquivalent: "k")
        actions.addItem(withTitle: "重新加载", action: #selector(reload), keyEquivalent: "r")
        actions.addItem(withTitle: "最小化", action: #selector(NSWindow.miniaturize(_:)), keyEquivalent: "m")
        actions.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        let viewItem = NSMenuItem()
        viewItem.submenu = actions
        bar.addItem(viewItem)
        NSApp.mainMenu = bar
    }

    @objc private func show() {
        if window.isMiniaturized { window.deminiaturize(nil) }
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc private func about() {
        show()
        browser.evaluateJavaScript("import('/core.js').then(m=>m.act('about'));void 0")
    }

    @objc private func search() {
        show()
        browser.evaluateJavaScript("document.querySelector('[data-action=search]')?.click()")
    }

    @objc private func reload() {
        browser.evaluateJavaScript("!!window.crewloomRecording") { [weak self] recording, _ in
            if recording as? Bool != true { self?.browser.reload() }
        }
    }

    private func connect() {
        guard !terminating else { return }
        attempts += 1
        let check = URLRequest(url: url.appendingPathComponent("health"), cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 1)
        let expectedVersion = appVersion
        URLSession.shared.dataTask(with: check) { [weak self] data, _, _ in
            let response = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            let valid = response?["app"] as? String == "Crewloom" && response?["version"] as? String == expectedVersion
            DispatchQueue.main.async {
                guard let self = self, !self.terminating else { return }
                if valid && response?["instance"] as? String == self.instance && self.service?.isRunning == true {
                    self.browser.load(URLRequest(url: self.url))
                    return
                }
                if self.attempts >= 60 || (self.launches >= 4 && self.service == nil) {
                    self.banner.stringValue = "无法启动团队服务。请检查端口 \(self.port) 后，退出并重新打开 Crewloom。"
                    return
                }
                if self.service == nil { self.launch() }
                DispatchQueue.main.asyncAfter(deadline: .now()+0.22) { self.connect() }
            }
        }.resume()
    }

    private func launch() {
        guard let resources = Bundle.main.resourceURL else { return }
        launches += 1
        let worker = Process()
        worker.executableURL = resources.appendingPathComponent("server/crewloom-server")
        var arguments = ["--serve", "--parent", String(ProcessInfo.processInfo.processIdentifier), "--port", String(port)]
        if let folder = environment["CREWLOOM_DATA"], !folder.isEmpty {
            arguments += ["--data", folder]
        }
        worker.arguments = arguments
        worker.environment = environment.merging(["CREWLOOM_INSTANCE": instance]) { _, value in value }
        worker.standardInput = FileHandle.nullDevice
        worker.standardOutput = FileHandle.nullDevice
        worker.standardError = FileHandle.nullDevice
        service = worker
        worker.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async {
                guard let self = self, !self.terminating else { return }
                self.service = nil
                guard self.browser.url != nil && self.banner.isHidden else { return }
                self.attempts = 0
                self.launches = 0
                self.banner.isHidden = false
                self.launch()
                self.connect()
            }
        }
        do { try worker.run() } catch {
            service = nil
            banner.stringValue = "本机服务无法启动，请检查应用完整性。"
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        show()
        return true
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if canQuit || browser == nil { return .terminateNow }
        browser.evaluateJavaScript("!!window.crewloomRecording") { [weak self] value, _ in
            guard let self = self else { sender.reply(toApplicationShouldTerminate: true); return }
            if value as? Bool == true {
                self.show()
                let alert = NSAlert()
                alert.messageText = "请先保存群录音"
                alert.informativeText = "在群会议中暂停或结束录制，等待本机片段同步后再退出。"
                alert.runModal()
                sender.reply(toApplicationShouldTerminate: false)
            } else {
                self.canQuit = true
                sender.reply(toApplicationShouldTerminate: true)
            }
        }
        return .terminateLater
    }

    func applicationWillTerminate(_ notification: Notification) {
        terminating = true
        _ = mic.stop()
        if service?.isRunning == true { service?.terminate() }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) { banner.isHidden = true }
    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) { _ = mic.stop() }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        _ = mic.stop()
        browser.reload()
    }

    private func trusted(_ origin: WKSecurityOrigin) -> Bool {
        origin.protocol == "http" && origin.host == "127.0.0.1" && origin.port == port
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let target = action.request.url else { decisionHandler(.cancel); return }
        if action.shouldPerformDownload, target.scheme == "blob" {
            decisionHandler(.download)
        } else if target.scheme == "http", target.host == "127.0.0.1", target.port == port, action.targetFrame != nil {
            decisionHandler(.allow)
        } else if action.targetFrame?.isMainFrame == false && target.scheme == "about" {
            decisionHandler(.allow)
        } else {
            if ["http", "https"].contains(target.scheme ?? ""), action.navigationType == .linkActivated { NSWorkspace.shared.open(target) }
            decisionHandler(.cancel)
        }
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        downloads.insert(download)
        download.delegate = self
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = (suggestedFilename as NSString).lastPathComponent
        panel.beginSheetModal(for: window) { status in
            completionHandler(status == .OK ? panel.url : nil)
            if status != .OK { self.downloads.remove(download) }
        }
    }

    func downloadDidFinish(_ download: WKDownload) { downloads.remove(download) }
    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        downloads.remove(download)
        if (error as NSError).code != NSURLErrorCancelled { NSAlert(error: error).runModal() }
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        guard frame.isMainFrame && trusted(frame.securityOrigin) else { completionHandler(nil); return }
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.beginSheetModal(for: window) { status in completionHandler(status == .OK ? panel.urls : nil) }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage,
                               replyHandler: @escaping (Any?, String?) -> Void) {
        guard message.frameInfo.isMainFrame, trusted(message.frameInfo.securityOrigin),
              let type = message.body as? String else {
            replyHandler(nil, "无效的本机请求"); return
        }
        if message.name == "groupAudio" {
            switch type {
            case "authorize":
                AVCaptureDevice.requestAccess(for: .audio) { granted in
                    DispatchQueue.main.async { replyHandler(granted, nil) }
                }
            case "start":
                do {
                    try mic.start(onSamples: { [weak self] encoded in
                        self?.browser.callAsyncJavaScript("window.crewloomSamples?.(encoded)", arguments: ["encoded": encoded], in: nil, in: .page, completionHandler: nil)
                    }, onLoss: { [weak self] in
                        self?.browser.evaluateJavaScript("window.crewloomInputLost?.();void 0")
                    })
                    replyHandler(true, nil)
                } catch {
                    replyHandler(nil, "无法使用本机麦克风，请检查输入设备和录音权限。")
                }
            case "stop": replyHandler(mic.stop(), nil)
            default: replyHandler(nil, "不支持此操作")
            }
            return
        }
        guard message.name == "chooseSource" else { replyHandler(nil, "无效操作"); return }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = type != "sqlite"
        panel.canChooseFiles = type == "sqlite"
        panel.allowsMultipleSelection = false
        panel.prompt = "选择"
        panel.message = ["code": "选择项目工作目录", "library": "选择个人资料目录", "git": "选择资料仓库根目录", "sqlite": "选择只读数据库文件"][type]
        panel.beginSheetModal(for: window) { status in replyHandler(status == .OK ? panel.url?.path ?? "" : "", nil) }
    }

    func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                 initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType,
                 decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        guard type == .microphone && frame.isMainFrame && trusted(origin) else { decisionHandler(.deny); return }
        decisionHandler(.prompt)
    }
}

@main
struct Crewloom {
    @MainActor static func main() {
        let app = NSApplication.shared
        let controller = DesktopWindow()
        app.setActivationPolicy(.regular)
        app.delegate = controller
        withExtendedLifetime(controller) { app.run() }
    }
}

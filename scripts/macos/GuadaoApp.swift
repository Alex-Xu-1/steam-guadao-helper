// 挂刀助手 · 原生 macOS 外壳
//
// 一个很薄的 Cocoa 程序：启动本地 Python 服务（python3 -m guadao.app --no-window），
// 读到它打印的地址后，在系统自带的 WKWebView 窗口里打开界面。
// 这样 App 有自己的程序坞图标、⌘Q 退出、关闭窗口即退出，并且不依赖 Chrome。
//
// 编译：bash scripts/build_mac_app.sh（会把它编进 挂刀助手.app/Contents/MacOS/）

import Cocoa
import WebKit

struct LaunchConfig: Decodable {
    let python: String
    let root: String
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate {
    var window: NSWindow!
    var webView: WKWebView!
    var server: Process?
    var appURL: URL?
    var logHandle: FileHandle?
    var outputBuffer = Data()          // 按字节累积，汉字被切在两块之间也不会丢
    var config: LaunchConfig?
    var quitting = false
    let statusLabel = NSTextField(labelWithString: "正在启动挂刀助手…")
    let restartButton = NSButton(title: "重新启动服务", target: nil, action: nil)

    // ---------- 生命周期 ----------

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        buildWindow()
        startServer()
        NSApp.activate(ignoringOtherApps: true)
    }

    // 关掉窗口不退出：后台服务继续跑，到点提醒解锁、挂单成交、愿望单降价。⌘Q 才是真正退出。
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    // 第一次关窗口时说明一下，之后不再提示
    func windowShouldClose(_ sender: NSWindow) -> Bool {
        let key = "GuadaoCloseHintShown"
        if !UserDefaults.standard.bool(forKey: key) {
            UserDefaults.standard.set(true, forKey: key)
            let alert = NSAlert()
            alert.messageText = "挂刀助手会继续在后台运行"
            alert.informativeText = "关掉窗口后，程序仍会按时提醒交易保护解锁、挂单成交和愿望单降价。点程序坞里的图标可以重新打开窗口；要完全退出，请按 ⌘Q。"
            alert.addButton(withTitle: "知道了")
            alert.runModal()
        }
        return true
    }

    @objc func showMainWindow() {
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func applicationWillTerminate(_ notification: Notification) {
        quitting = true
        // 只结束自己启动的服务；如果连上的是已经在运行的实例，就不去动它
        if let p = server, p.isRunning { p.terminate() }
    }

    // 从程序坞点图标时，如果窗口被关了就重新显示
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag { window.makeKeyAndOrderFront(nil) }
        return true
    }

    // ---------- 界面 ----------

    func buildWindow() {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .default()
        webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.setValue(false, forKey: "drawsBackground")

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1280, height: 860),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "挂刀助手"
        window.minSize = NSSize(width: 760, height: 520)
        window.center()
        window.setFrameAutosaveName("GuadaoMainWindow")  // 记住窗口位置和大小
        window.isReleasedWhenClosed = false  // 关闭只是隐藏，之后还能重新显示同一个窗口
        window.delegate = self

        let container = NSView()
        statusLabel.alignment = .center
        statusLabel.textColor = .secondaryLabelColor
        statusLabel.font = .systemFont(ofSize: 14)
        statusLabel.translatesAutoresizingMaskIntoConstraints = false
        webView.translatesAutoresizingMaskIntoConstraints = false
        webView.isHidden = true
        restartButton.target = self
        restartButton.action = #selector(restartServer)
        restartButton.bezelStyle = .rounded
        restartButton.isHidden = true
        restartButton.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(webView)
        container.addSubview(statusLabel)
        container.addSubview(restartButton)
        NSLayoutConstraint.activate([
            webView.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            webView.topAnchor.constraint(equalTo: container.topAnchor),
            webView.bottomAnchor.constraint(equalTo: container.bottomAnchor),
            statusLabel.centerXAnchor.constraint(equalTo: container.centerXAnchor),
            statusLabel.centerYAnchor.constraint(equalTo: container.centerYAnchor),
            statusLabel.widthAnchor.constraint(lessThanOrEqualTo: container.widthAnchor, constant: -80),
            restartButton.centerXAnchor.constraint(equalTo: container.centerXAnchor),
            restartButton.topAnchor.constraint(equalTo: statusLabel.bottomAnchor, constant: 16),
        ])
        window.contentView = container
        window.makeKeyAndOrderFront(nil)
    }

    func buildMenu() {
        let main = NSMenu()

        let appItem = NSMenuItem()
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "关于挂刀助手", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "隐藏挂刀助手", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "退出挂刀助手", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        main.addItem(appItem)

        // 编辑菜单：没有它，网页里的 ⌘C / ⌘V / ⌘A 不起作用
        let editItem = NSMenuItem()
        let edit = NSMenu(title: "编辑")
        edit.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "Z")
        edit.addItem(.separator())
        edit.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit
        main.addItem(editItem)

        let viewItem = NSMenuItem()
        let view = NSMenu(title: "显示")
        view.addItem(withTitle: "重新载入", action: #selector(reloadPage), keyEquivalent: "r")
        let restart = NSMenuItem(title: "重新启动后台服务", action: #selector(restartServer), keyEquivalent: "R")
        view.addItem(restart)
        view.addItem(.separator())
        view.addItem(withTitle: "打开数据文件夹", action: #selector(openDataFolder), keyEquivalent: "")
        view.addItem(withTitle: "查看日志", action: #selector(openLog), keyEquivalent: "")
        viewItem.submenu = view
        main.addItem(viewItem)

        let winItem = NSMenuItem()
        let win = NSMenu(title: "窗口")
        win.addItem(withTitle: "最小化", action: #selector(NSWindow.miniaturize(_:)), keyEquivalent: "m")
        win.addItem(withTitle: "关闭", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        win.addItem(.separator())
        win.addItem(withTitle: "显示主窗口", action: #selector(showMainWindow), keyEquivalent: "0")
        winItem.submenu = win
        main.addItem(winItem)
        NSApp.windowsMenu = win

        NSApp.mainMenu = main
    }

    @objc func reloadPage() {
        if let u = appURL { webView.load(URLRequest(url: u)) }
    }

    func showError(_ message: String, canRestart: Bool = true) {
        statusLabel.stringValue = message
        statusLabel.isHidden = false
        restartButton.isHidden = !canRestart
        webView.isHidden = true
    }

    @objc func openDataFolder() {
        if let root = config?.root { NSWorkspace.shared.open(URL(fileURLWithPath: root + "/data")) }
    }

    @objc func openLog() {
        // 详细运行日志在 data/logs/（guadao.log）；app.log 只是外壳记下的启动输出
        guard let root = config?.root else { return }
        let dir = root + "/data/logs"
        try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
        NSWorkspace.shared.open(URL(fileURLWithPath: dir))
    }

    // 服务退出或连不上时，从头再启动一次（会自动请旧版本的服务退出）
    @objc func restartServer() {
        if let p = server, p.isRunning { p.terminate() }
        server = nil
        appURL = nil
        outputBuffer = Data()
        statusLabel.stringValue = "正在重新启动后台服务…"
        statusLabel.isHidden = false
        restartButton.isHidden = true
        webView.isHidden = true
        startServer()
    }

    // ---------- 启动 Python 服务 ----------

    func loadConfig() -> LaunchConfig? {
        guard let url = Bundle.main.url(forResource: "launch", withExtension: "json"),
              let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(LaunchConfig.self, from: data)
    }

    func startServer() {
        guard let cfg = loadConfig() else {
            showError("找不到启动配置。请在项目目录运行：bash scripts/build_mac_app.sh", canRestart: false)
            return
        }
        config = cfg
        guard FileManager.default.fileExists(atPath: cfg.root + "/guadao/app.py") else {
            showError("找不到项目文件夹：\(cfg.root)\n项目移动过的话，请在新位置重新运行 bash scripts/build_mac_app.sh",
                      canRestart: false)
            return
        }
        let dataDir = cfg.root + "/data"
        try? FileManager.default.createDirectory(atPath: dataDir, withIntermediateDirectories: true)
        let logPath = dataDir + "/app.log"
        // 外壳的启动输出一直追加；超过 1 MB 就换成 app.log.1，免得越积越大
        if let attrs = try? FileManager.default.attributesOfItem(atPath: logPath),
           let size = attrs[.size] as? NSNumber, size.intValue > 1_000_000 {
            try? FileManager.default.removeItem(atPath: logPath + ".1")
            try? FileManager.default.moveItem(atPath: logPath, toPath: logPath + ".1")
        }
        if !FileManager.default.fileExists(atPath: logPath) {
            FileManager.default.createFile(atPath: logPath, contents: nil)
        }
        logHandle = FileHandle(forWritingAtPath: logPath)
        logHandle?.seekToEndOfFile()

        let p = Process()
        p.executableURL = URL(fileURLWithPath: cfg.python)
        p.arguments = ["-m", "guadao.app", "--no-window"]
        p.currentDirectoryURL = URL(fileURLWithPath: cfg.root)
        var env = ProcessInfo.processInfo.environment
        env["PYTHONUNBUFFERED"] = "1"
        p.environment = env
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        pipe.fileHandleForReading.readabilityHandler = { [weak self] h in
            let d = h.availableData
            if d.isEmpty {
                h.readabilityHandler = nil  // 管道已关闭：必须摘掉回调，否则会被反复调用、空转占满 CPU
                return
            }
            self?.logHandle?.write(d)
            DispatchQueue.main.async { self?.handleOutput(d) }
        }
        p.terminationHandler = { [weak self] proc in
            DispatchQueue.main.async {
                guard let self = self, !self.quitting, self.server === proc else { return }
                if self.appURL == nil {
                    self.showError("后台服务没能启动（退出码 \(proc.terminationStatus)）。\n详细信息见 \(logPath)")
                } else if !self.connectedToExisting {
                    // 自己启动的服务中途退出了：提示并提供重启按钮，而不是停在“连接中断”
                    self.showError("后台服务意外退出了（退出码 \(proc.terminationStatus)）。\n可以点下面的按钮重新启动，详细信息见 \(logPath)")
                }
            }
        }
        do {
            try p.run()
            server = p
        } catch {
            showError("无法运行 Python：\(cfg.python)\n\(error.localizedDescription)")
        }
    }

    var connectedToExisting = false

    func handleOutput(_ data: Data) {
        guard appURL == nil else { return }
        outputBuffer.append(data)
        // 地址只含 ASCII，整体按 UTF-8 宽松解码（坏字节变成替换符，不会让整块丢失）
        let text = String(decoding: outputBuffer, as: UTF8.self)
        connectedToExisting = text.contains("已经在运行")
        // app.py 会打印“挂刀助手已启动： http://127.0.0.1:端口/?t=令牌”或“已经在运行，打开窗口： …”
        let pattern = "http://127\\.0\\.0\\.1:[0-9]+/\\?t=[A-Za-z0-9_\\-]+"
        if let r = text.range(of: pattern, options: .regularExpression),
           let url = URL(string: String(text[r])) {
            appURL = url
            statusLabel.isHidden = true
            restartButton.isHidden = true
            webView.isHidden = false
            webView.load(URLRequest(url: url))
        }
    }

    // ---------- 网页内的导航 ----------

    // 只允许在窗口里打开本机界面；其他链接交给默认浏览器（你在那里登录了 Steam、装了脚本）
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        // 只允许本 App 自己的服务（同一个主机和端口）；外部链接由程序通过 /api/open 按白名单打开，这里一律拦下
        let own = url.scheme == "http" && url.host == "127.0.0.1" && appURL != nil && url.port == appURL?.port
        if own || url.scheme == "about" {
            decisionHandler(.allow)
        } else {
            decisionHandler(.cancel)
        }
    }

    // target=_blank / window.open：同样交给默认浏览器
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        // 新窗口（target=_blank / window.open）一律不开：界面里的外部链接都走 /api/open
        return nil
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        showError("界面加载失败：\(error.localizedDescription)\n可以按 ⌘R 重新载入。")
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        showError("连接不上后台服务：\(error.localizedDescription)\n可以按 ⌘R 重新载入。")
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()

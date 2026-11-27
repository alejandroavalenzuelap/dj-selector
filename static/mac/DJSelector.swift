// Ventana propia de DJ Selector para macOS.
// La compila la propia app en tu Mac (swiftc de las herramientas de Apple).
// Muestra http://localhost:8765 en una ventana nativa con su ícono en el Dock.

import Cocoa
import WebKit

let appURL = URL(string: "http://localhost:8765/")!

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate {
    var window: NSWindow!
    var webView: WKWebView!
    var retries = 0

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()

        let config = WKWebViewConfiguration()
        config.mediaTypesRequiringUserActionForPlayback = []
        webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 1320, height: 860), configuration: config)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.allowsBackForwardNavigationGestures = false

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1320, height: 860),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "DJ Selector"
        window.appearance = NSAppearance(named: .darkAqua)
        window.backgroundColor = NSColor(calibratedRed: 0.027, green: 0.027, blue: 0.047, alpha: 1)
        window.minSize = NSSize(width: 900, height: 600)
        window.contentView = webView
        window.center()
        window.setFrameAutosaveName("DJSelectorMain")   // recuerda tamaño y posición
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        load()
    }

    func load() {
        webView.load(URLRequest(url: appURL))
    }

    // Si el servidor aún está arrancando, reintentar
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        retries += 1
        if retries < 30 {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.0) { self.load() }
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        retries = 0
    }

    // Enlaces externos (y el PDF, que se abre en ventana nueva) van al navegador
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = navigationAction.request.url {
            NSWorkspace.shared.open(url)
        }
        return nil
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let url = navigationAction.request.url, let host = url.host,
           host != "localhost" && host != "127.0.0.1" {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let alert = NSAlert()
        alert.messageText = message
        alert.runModal()
        completionHandler()
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancelar")
        completionHandler(alert.runModal() == .alertFirstButtonReturn)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return true
    }

    @objc func reloadPage(_ sender: Any?) {
        webView.reload()
    }

    @objc func openInBrowser(_ sender: Any?) {
        NSWorkspace.shared.open(appURL)
    }

    @objc func zoomIn(_ sender: Any?) {
        webView.magnification = min(webView.magnification + 0.1, 2.0)
    }

    @objc func zoomOut(_ sender: Any?) {
        webView.magnification = max(webView.magnification - 0.1, 0.6)
    }

    @objc func zoomReset(_ sender: Any?) {
        webView.magnification = 1.0
    }

    func item(_ title: String, _ action: Selector, _ key: String, target: AnyObject? = nil) -> NSMenuItem {
        let i = NSMenuItem(title: title, action: action, keyEquivalent: key)
        i.target = target
        return i
    }

    func buildMenu() {
        let main = NSMenu()

        let appMenu = NSMenu(title: "DJ Selector")
        appMenu.addItem(item("Acerca de DJ Selector", #selector(NSApplication.orderFrontStandardAboutPanel(_:)), ""))
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(item("Ocultar DJ Selector", #selector(NSApplication.hide(_:)), "h"))
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(item("Salir de DJ Selector", #selector(NSApplication.terminate(_:)), "q"))
        let appItem = NSMenuItem()
        appItem.submenu = appMenu
        main.addItem(appItem)

        let edit = NSMenu(title: "Edición")
        edit.addItem(item("Deshacer", Selector(("undo:")), "z"))
        edit.addItem(item("Rehacer", Selector(("redo:")), "Z"))
        edit.addItem(NSMenuItem.separator())
        edit.addItem(item("Cortar", #selector(NSText.cut(_:)), "x"))
        edit.addItem(item("Copiar", #selector(NSText.copy(_:)), "c"))
        edit.addItem(item("Pegar", #selector(NSText.paste(_:)), "v"))
        edit.addItem(item("Seleccionar todo", #selector(NSText.selectAll(_:)), "a"))
        let editItem = NSMenuItem()
        editItem.submenu = edit
        main.addItem(editItem)

        let view = NSMenu(title: "Ver")
        view.addItem(item("Recargar", #selector(reloadPage(_:)), "r", target: self))
        view.addItem(NSMenuItem.separator())
        view.addItem(item("Aumentar tamaño", #selector(zoomIn(_:)), "+", target: self))
        view.addItem(item("Reducir tamaño", #selector(zoomOut(_:)), "-", target: self))
        view.addItem(item("Tamaño real", #selector(zoomReset(_:)), "0", target: self))
        view.addItem(NSMenuItem.separator())
        view.addItem(item("Abrir en el navegador", #selector(openInBrowser(_:)), "", target: self))
        let viewItem = NSMenuItem()
        viewItem.submenu = view
        main.addItem(viewItem)

        let win = NSMenu(title: "Ventana")
        win.addItem(item("Minimizar", #selector(NSWindow.performMiniaturize(_:)), "m"))
        win.addItem(item("Zoom", #selector(NSWindow.performZoom(_:)), ""))
        let winItem = NSMenuItem()
        winItem.submenu = win
        main.addItem(winItem)

        NSApp.mainMenu = main
        NSApp.windowsMenu = win
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()

import AppKit
import ApplicationServices

struct Control: Decodable {
    let path: [Int]
    let role, label, action, id: String
}
struct Request: Decodable {
    let app, action: String
    let windowId, text: String?
    let item: Control?
}

func attribute(_ node: AXUIElement, _ key: String) -> CFTypeRef? {
    var result: CFTypeRef?
    guard AXUIElementCopyAttributeValue(node, key as CFString, &result) == .success else { return nil }
    return result
}
func string(_ node: AXUIElement, _ key: String) -> String {
    String((attribute(node, key) as? String ?? "").prefix(120))
}
func children(_ node: AXUIElement) -> [AXUIElement] {
    attribute(node, kAXChildrenAttribute) as? [AXUIElement] ?? []
}
func describe(_ node: AXUIElement) -> (role: String, label: String, action: String, id: String)? {
    let role = string(node, kAXRoleAttribute)
    guard string(node, kAXSubroleAttribute) != "AXSecureTextField" else { return nil }
    var label = string(node, kAXTitleAttribute)
    if label.isEmpty { label = string(node, kAXDescriptionAttribute) }
    var action = "read"
    switch role {
    case "AXStaticText": label = string(node, kAXValueAttribute)
    case "AXTextField", "AXTextArea", "AXComboBox":
        action = "fill"
        if label.isEmpty { label = string(node, "AXPlaceholderValue") }
        if label.isEmpty { label = "文本框" }
    case "AXButton", "AXLink", "AXRadioButton", "AXCheckBox", "AXPopUpButton": action = "click"
    default: return nil
    }
    guard !label.isEmpty, attribute(node, kAXEnabledAttribute) as? Bool != false else { return nil }
    return (role, label, action, string(node, kAXIdentifierAttribute))
}

func operate(_ request: Request) -> [String: Any] {
    guard AXIsProcessTrusted() else { return ["error":"permission"] }
    let matches = NSWorkspace.shared.runningApplications.filter {
        $0.activationPolicy == .regular && ($0.localizedName == request.app || $0.bundleIdentifier == request.app)
    }
    guard matches.count == 1, let app = matches.first else { return ["error":"missing"] }
    let root = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(root, 1)
    guard let windows = attribute(root, kAXWindowsAttribute) as? [AXUIElement], let window = windows.first else {
        return ["error":"missing"]
    }
    let title = string(window, kAXTitleAttribute)
    let identity = "\(app.processIdentifier):\(string(window, kAXIdentifierAttribute)):\(title)"
    guard request.windowId == nil || request.windowId == identity else { return ["error":"changed"] }
    if let control = request.item {
        var node = window
        for index in control.path {
            let list = children(node)
            guard list.indices.contains(index) else { return ["error":"changed"] }
            node = list[index]
        }
        guard let current = describe(node), current == (control.role, control.label, request.action, control.id) else {
            return ["error":"changed"]
        }
        let result: AXError
        if request.action == "fill", let text = request.text {
            result = AXUIElementSetAttributeValue(node, kAXValueAttribute as CFString, text as CFString)
        } else if request.action == "click" {
            result = AXUIElementPerformAction(node, kAXPressAction as CFString)
        } else { return ["error":"changed"] }
        guard result == .success else { return ["error":"failed"] }
        return ["windowId":identity]
    }
    var controls: [[String:Any]] = []
    var lines: [String] = []
    var remaining = 480
    func visit(_ node: AXUIElement, path: [Int]) {
        if remaining <= 0 || controls.count >= 80 || path.count > 18 { return }
        remaining -= 1
        if string(node, kAXSubroleAttribute) == "AXSecureTextField" { return }
        if let info = describe(node) {
            if info.action == "read" { lines.append(info.label) }
            else { controls.append(["path":path,"label":info.label,"role":info.role,"action":info.action,"id":info.id]) }
        }
        for (index, child) in children(node).prefix(80).enumerated() { visit(child, path:path + [index]) }
    }
    visit(window, path:[])
    return ["windowId":identity,"title":title,"text":String(lines.joined(separator:"\n").prefix(6000)),
            "controls":controls,"truncated":remaining <= 0 || controls.count >= 80]
}
let request = try JSONDecoder().decode(Request.self, from:FileHandle.standardInput.readDataToEndOfFile())
FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject:operate(request)))

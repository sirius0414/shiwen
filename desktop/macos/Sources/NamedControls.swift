import AppKit
import SwiftUI

@MainActor
struct NamedEntry: NSViewRepresentable {
    let label: String
    @Binding var text: String
    let prompt: String
    let secure: Bool
    let submit: @MainActor () -> Void
    @Environment(\.isEnabled) private var enabled
    @Environment(\.dynamicTypeSize) private var typeSize

    init(_ label: String, text: Binding<String>, prompt: String, secure: Bool = false,
         submit: @escaping @MainActor () -> Void) {
        self.label = label
        _text = text
        self.prompt = prompt
        self.secure = secure
        self.submit = submit
    }

    @MainActor final class Coordinator: NSObject, NSTextFieldDelegate {
        var binding: Binding<String>
        var submit: @MainActor () -> Void

        init(_ binding: Binding<String>, submit: @escaping @MainActor () -> Void) {
            self.binding = binding
            self.submit = submit
        }

        func control(_ control: NSControl, textView: NSTextView, doCommandBy selector: Selector) -> Bool {
            guard selector == #selector(NSResponder.insertNewline(_:)),
                  control.isEnabled, !textView.hasMarkedText() else { return false }
            if binding.wrappedValue != control.stringValue { binding.wrappedValue = control.stringValue }
            submit()
            return true
        }

        func controlTextDidBeginEditing(_ notification: Notification) {
            guard let field = notification.object as? NSTextField,
                let editor = field.currentEditor() as? NSTextView
            else { return }
            // Neither an origin nor a pairing code should be autocorrected.
            editor.isAutomaticSpellingCorrectionEnabled = false
            editor.isAutomaticQuoteSubstitutionEnabled = false
            editor.isAutomaticDashSubstitutionEnabled = false
            editor.isAutomaticTextReplacementEnabled = false
            editor.isContinuousSpellCheckingEnabled = false
            if field is NSSecureTextField { editor.allowsUndo = false }
        }

        func controlTextDidChange(_ notification: Notification) {
            guard let field = notification.object as? NSTextField,
                (field.currentEditor() as? NSTextView)?.hasMarkedText() != true
            else { return }
            if binding.wrappedValue != field.stringValue { binding.wrappedValue = field.stringValue }
        }

        func controlTextDidEndEditing(_ notification: Notification) {
            controlTextDidChange(notification)
        }
    }

    func makeCoordinator() -> Coordinator { Coordinator($text, submit: submit) }

    func makeNSView(context: Context) -> NSTextField {
        let field = secure ? NSSecureTextField() : NSTextField()
        field.delegate = context.coordinator
        field.isBezeled = true
        field.bezelStyle = .roundedBezel
        field.controlSize = .large
        field.cell?.usesSingleLineMode = true
        field.cell?.isScrollable = true
        field.setContentHuggingPriority(.defaultLow, for: .horizontal)
        field.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        return field
    }

    func updateNSView(_ field: NSTextField, context: Context) {
        context.coordinator.binding = $text
        context.coordinator.submit = submit
        let font = typeSize.isAccessibilitySize
            ? NSFont.preferredFont(forTextStyle: .title2)
            : NSFont.systemFont(ofSize: NSFont.systemFontSize(for: .large))
        if field.font != font { field.font = font }
        field.setAccessibilityLabel(label)
        // AppKit can expose the cell instead of the enclosing field to assistive apps.
        field.cell?.setAccessibilityLabel(label)
        field.placeholderString = prompt
        field.isEnabled = enabled
        // Avoid resetting the selection or committing marked text on a language change.
        if field.stringValue != text && (field.currentEditor() as? NSTextView)?.hasMarkedText() != true {
            field.stringValue = text
        }
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView field: NSTextField,
                      context: Context) -> CGSize? {
        guard let width = proposal.width, width.isFinite, let font = field.font else { return nil }
        return CGSize(width: width, height: max(field.intrinsicContentSize.height,
            ceil(font.ascender - font.descender + font.leading) + 8))
    }

    static func dismantleNSView(_ field: NSTextField, coordinator: Coordinator) {
        field.delegate = nil
        if field is NSSecureTextField {
            field.abortEditing()
            field.stringValue = ""
        }
    }
}

@MainActor
struct NamedToggle: View {
    let label: String
    let help: String?
    @Binding var isOn: Bool
    @Environment(\.isEnabled) private var enabled

    init(_ label: String, help: String? = nil, isOn: Binding<Bool>) {
        self.label = label
        self.help = help
        _isOn = isOn
    }

    var body: some View {
        HStack {
            Text(label)
                .accessibilityHidden(true)
                .onTapGesture { if enabled { isOn.toggle() } }
            Spacer(minLength: 8)
            Control(label: label, help: help, isOn: $isOn).fixedSize()
        }
    }

    @MainActor private struct Control: NSViewRepresentable {
        let label: String
        let help: String?
        @Binding var isOn: Bool
        @Environment(\.isEnabled) private var enabled

        @MainActor final class Coordinator: NSObject {
            var value: Binding<Bool>
            init(_ value: Binding<Bool>) { self.value = value }
            @objc func changed(_ sender: NSSwitch) {
                guard sender.isEnabled else { return }
                value.wrappedValue = sender.state == .on
                sender.state = value.wrappedValue ? .on : .off
            }
        }

        func makeCoordinator() -> Coordinator { Coordinator($isOn) }

        func makeNSView(context: Context) -> NSSwitch {
            let control = NSSwitch()
            control.controlSize = .large
            control.target = context.coordinator
            control.action = #selector(Coordinator.changed(_:))
            return control
        }

        func updateNSView(_ control: NSSwitch, context: Context) {
            context.coordinator.value = $isOn
            control.setAccessibilityLabel(label)
            control.setAccessibilityHelp(help)
            control.isEnabled = enabled
            control.state = isOn ? .on : .off
        }
    }
}

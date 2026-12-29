import AppKit

@main
enum Application {
    @MainActor
    static func main() {
        let app = NSApplication.shared
        let platform = SystemPlatform()
        let lease: InstanceLock
        do {
            let root = try FileManager.default.url(
                for: .applicationSupportDirectory, in: .userDomainMask, appropriateFor: nil, create: true)
            lease = try InstanceLock(folder: root.appendingPathComponent("Shiwen"))
        } catch InstanceLock.Failure.running {
            return
        } catch {
            let text = Copy(platform.language)
            let alert = NSAlert()
            alert.messageText = text("无法启动拾问", "Can’t start Shiwen")
            alert.informativeText = text.problem("storage")
            alert.runModal()
            return
        }
        let collector = BundledCollector(codexSelection: { platform.codexSelection })
        let desktop = Desktop(collector: collector, timer: CheckTimer(), platform: platform)
        let delegate = MenuController(desktop: desktop)
        app.delegate = delegate
        app.setActivationPolicy(.accessory)
        withExtendedLifetime((lease, delegate)) { app.run() }
    }
}

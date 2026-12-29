import AppKit
import ImageIO
import UniformTypeIdentifiers

// Convert the shared brand artwork to the native icon sizes during packaging.
@main
enum Icon {
    @MainActor
    static func main() throws {
        guard CommandLine.arguments.count == 3,
            let image = NSImage(contentsOfFile: CommandLine.arguments[1])
        else {
            throw CocoaError(.fileReadCorruptFile)
        }
        let output = URL(fileURLWithPath: CommandLine.arguments[2])
        let sizes = [16, 32, 64, 128, 256, 512, 1024]
        guard
            let target = CGImageDestinationCreateWithURL(
                output as CFURL, UTType.icns.identifier as CFString, sizes.count, nil
            )
        else { throw CocoaError(.fileWriteUnknown) }
        for pixels in sizes {
            guard
                let bitmap = NSBitmapImageRep(
                    bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels,
                    bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                    colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 32
                ), let context = NSGraphicsContext(bitmapImageRep: bitmap)
            else {
                throw CocoaError(.fileWriteUnknown)
            }
            NSGraphicsContext.saveGraphicsState()
            NSGraphicsContext.current = context
            let space = (CGFloat(pixels) * 0.09).rounded()
            let rect = CGRect(x: 0, y: 0, width: pixels, height: pixels)
            image.draw(in: rect.insetBy(dx: space, dy: space))
            NSGraphicsContext.restoreGraphicsState()
            guard let cgImage = bitmap.cgImage else { throw CocoaError(.fileWriteUnknown) }
            CGImageDestinationAddImage(target, cgImage, nil)
        }
        guard CGImageDestinationFinalize(target), NSImage(contentsOf: output) != nil
        else { throw CocoaError(.fileWriteUnknown) }
    }
}

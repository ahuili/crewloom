import AppKit

// The same three interlocking strokes as the workspace wordmark.
let destination = URL(fileURLWithPath: CommandLine.arguments[1])
let webMark = URL(fileURLWithPath: CommandLine.arguments[2])
try FileManager.default.createDirectory(at: destination, withIntermediateDirectories: true)

func drawIcon(_ size: Int) throws -> Data {
    let image = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: size, pixelsHigh: size,
                                 bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                                 colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: image)
    let canvas = NSGraphicsContext.current!.cgContext
    canvas.scaleBy(x: CGFloat(size) / 1024, y: CGFloat(size) / 1024)
    let tile = NSBezierPath(roundedRect: NSRect(x: 102, y: 102, width: 820, height: 820), xRadius: 185, yRadius: 185)
    canvas.saveGState()
    canvas.setShadow(offset: CGSize(width: 0, height: -12), blur: 26, color: NSColor.black.withAlphaComponent(0.19).cgColor)
    NSColor.white.setFill()
    tile.fill()
    canvas.restoreGState()
    NSGradient(starting: NSColor.white, ending: NSColor(srgbRed: 0.91, green: 0.92, blue: 1, alpha: 1))!.draw(in: tile, angle: -60)
    for (position, length, start, end) in [
        (CGPoint(x: 323, y: 448), 338.0, 0x3B396B, 0x202048),
        (CGPoint(x: 512, y: 512), 462.0, 0x8F7DFF, 0x5441DF),
        (CGPoint(x: 701, y: 576), 338.0, 0x6CDBCE, 0x2BA69D)
    ] {
        func color(_ n: Int) -> NSColor {
            NSColor(srgbRed: CGFloat(n >> 16) / 255, green: CGFloat(n >> 8 & 255) / 255,
                    blue: CGFloat(n & 255) / 255, alpha: 1)
        }
        canvas.saveGState()
        canvas.translateBy(x: position.x, y: position.y)
        canvas.concatenate(CGAffineTransform(a: 1, b: 0, c: 0.30, d: 1, tx: 0, ty: 0))
        let bar = NSBezierPath(roundedRect: NSRect(x: -68, y: -length / 2, width: 136, height: length), xRadius: 47, yRadius: 47)
        NSGradient(starting: color(start), ending: color(end))!.draw(in: bar, angle: -75)
        canvas.restoreGState()
    }
    NSGraphicsContext.restoreGraphicsState()
    return image.representation(using: .png, properties: [:])!
}
for width in [16, 32, 128, 256, 512] {
    for factor in [1, 2] {
        let name = "icon_\(width)x\(width)" + (factor == 2 ? "@2x.png" : ".png")
        let data = try drawIcon(width * factor)
        try data.write(to: destination.appendingPathComponent(name))
        if width == 32 && factor == 2 { try data.write(to: webMark) }
    }
}

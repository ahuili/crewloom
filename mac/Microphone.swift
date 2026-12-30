import AVFoundation
import Foundation

/// Downsample the physical input format to the 16 kHz PCM used by both recognizers.
final class MonoPCM {
    private let converter: AVAudioConverter
    private let output: AVAudioFormat

    init?(from input: AVAudioFormat) {
        guard input.channelCount > 0, input.sampleRate > 0,
              let target = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: false),
              let worker = AVAudioConverter(from: input, to: target) else { return nil }
        output = target
        converter = worker
    }

    func convert(_ buffer: AVAudioPCMBuffer) -> Data? {
        let frames = AVAudioFrameCount(ceil(Double(buffer.frameLength) * output.sampleRate / buffer.format.sampleRate)) + 32
        guard let result = AVAudioPCMBuffer(pcmFormat: output, frameCapacity: frames) else { return nil }
        var read = false
        var error: NSError?
        let status = converter.convert(to: result, error: &error) { _, state in
            if read {
                state.pointee = .noDataNow
                return nil
            }
            read = true
            state.pointee = .haveData
            return buffer
        }
        guard status != .error, let data = result.int16ChannelData, result.frameLength > 0 else { return nil }
        return Data(bytes: data[0], count: Int(result.frameLength) * MemoryLayout<Int16>.size)
    }
}

@MainActor
final class Microphone {
    private var engine: AVAudioEngine?
    private var token: UUID?
    private var observer: NSObjectProtocol?
    private var pending = Data()

    func start(onSamples: @escaping (String) -> Void, onLoss: @escaping () -> Void) throws {
        guard engine == nil, AVCaptureDevice.authorizationStatus(for: .audio) == .authorized else {
            throw CocoaError(.fileReadNoPermission)
        }
        let audio = AVAudioEngine()
        let node = audio.inputNode
        let format = node.outputFormat(forBus: 0)
        guard let converter = MonoPCM(from: format) else { throw CocoaError(.featureUnsupported) }
        let id = UUID()
        token = id
        engine = audio
        node.installTap(onBus: 0, bufferSize: 8192, format: format) { [weak self] buffer, _ in
            guard let bytes = converter.convert(buffer) else { return }
            DispatchQueue.main.async {
                guard let self = self, self.token == id else { return }
                self.pending.append(bytes)
                while self.pending.count >= 6400 {
                    onSamples(self.pending.prefix(6400).base64EncodedString())
                    self.pending.removeFirst(6400)
                }
            }
        }
        do {
            audio.prepare()
            try audio.start()
        } catch {
            _ = stop()
            throw error
        }
        observer = NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: audio, queue: .main) { _ in
            DispatchQueue.main.async { [weak self] in
                if self?.token == id { onLoss() }
            }
        }
    }

    func stop() -> String {
        token = nil
        if let observer { NotificationCenter.default.removeObserver(observer) }
        observer = nil
        engine?.inputNode.removeTap(onBus: 0)
        engine?.stop()
        engine = nil
        let rest = pending.base64EncodedString()
        pending.removeAll(keepingCapacity: false)
        return rest
    }
}

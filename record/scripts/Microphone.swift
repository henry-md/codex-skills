import AVFoundation
import CoreMedia
import Foundation

// One independent process per active mic. Use the host clock so device startup
// latency, interruptions and the display's first frame share a single timeline.
final class Microphone: NSObject, AVCaptureAudioDataOutputSampleBufferDelegate {
  let session = AVCaptureSession()
  let queue = DispatchQueue(label: "record.microphone")
  let file: FileHandle
  var first: Double?
  var written = 0
  static let rate = 24000

  init(deviceID: String, path: String) throws {
    guard let device = AVCaptureDevice(uniqueID: deviceID), device.hasMediaType(.audio) else {
      throw Failure("Microphone unavailable")
    }
    let fd = open(path, O_WRONLY | O_CREAT | O_EXCL, 0o600)
    guard fd >= 0 else { throw Failure("Cannot create audio file") }
    file = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    super.init()
    let input = try AVCaptureDeviceInput(device: device)
    let output = AVCaptureAudioDataOutput()
    guard session.canAddInput(input) else { throw Failure("Cannot add microphone") }
    session.addInput(input)
    guard session.canAddOutput(output) else { throw Failure("Cannot add audio output") }
    session.addOutput(output)
    output.audioSettings = [
      AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: Self.rate,
      AVNumberOfChannelsKey: 1, AVLinearPCMBitDepthKey: 16, AVLinearPCMIsFloatKey: false,
      AVLinearPCMIsBigEndianKey: false, AVLinearPCMIsNonInterleaved: false,
    ]
    output.setSampleBufferDelegate(self, queue: queue)
  }

  func captureOutput(
    _ output: AVCaptureOutput, didOutput sample: CMSampleBuffer,
    from connection: AVCaptureConnection
  ) {
    guard let clock = session.synchronizationClock,
      let block = CMSampleBufferGetDataBuffer(sample),
      let format = CMSampleBufferGetFormatDescription(sample),
      let desc = CMAudioFormatDescriptionGetStreamBasicDescription(format)?.pointee
    else { return }
    guard desc.mSampleRate == Double(Self.rate), desc.mChannelsPerFrame == 1,
      desc.mBitsPerChannel == 16,
      desc.mFormatID == kAudioFormatLinearPCM
    else {
      report(["event": "error", "message": "Unexpected microphone format"])
      exit(1)
    }
    let timestamp = CMSyncConvertTime(
      CMSampleBufferGetPresentationTimeStamp(sample), from: clock, to: CMClockGetHostTimeClock()
    ).seconds
    guard timestamp.isFinite else { return }
    let length = CMBlockBufferGetDataLength(block)
    guard length > 0 else { return }
    var data = Data(count: length)
    let status = data.withUnsafeMutableBytes {
      CMBlockBufferCopyDataBytes(
        block, atOffset: 0, dataLength: length, destination: $0.baseAddress!)
    }
    guard status == noErr else { return }
    if first == nil {
      first = timestamp
      report(["event": "started", "clock": timestamp])
    }
    // Ignore sub-frame jitter. Preserve holes instead of sliding later words forward.
    let delta = Int(((timestamp - first!) * Double(Self.rate)).rounded()) - written
    do {
      if abs(delta) > Self.rate * 3 { throw Failure("Audio clock jumped") }
      if delta > Self.rate / 100 {
        try file.write(contentsOf: Data(count: delta * 2))
        written += delta
      } else if delta < -Self.rate / 100 {
        data.removeFirst(min(-delta * 2, length))
      }
      try file.write(contentsOf: data)
      written += data.count / 2
    } catch {
      report(["event": "error", "message": String(describing: error)])
      exit(1)
    }
  }
}

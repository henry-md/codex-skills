import AVFoundation
import CoreGraphics
import CoreMedia
import CoreVideo
import Darwin
import Foundation
import ScreenCaptureKit

// Both screen streams keep their original host timestamps. Microphones run separately
// so a headset change cannot force a display capture restart.

final class DirectRecorder: NSObject, SCStreamDelegate, SCStreamOutput {
  var stream: SCStream?
  var writer: AVAssetWriter!
  var video: AVAssetWriterInput!
  var audio: AVAssetWriterInput!

  var pixels: AVAssetWriterInputPixelBufferAdaptor!
  let queue = DispatchQueue(label: "direct-recorder.samples", autoreleaseFrequency: .workItem)
  let lock = NSLock()
  let finished = AsyncStream<Int>.makeStream()
  var counts: [String: Int] = [:]
  var signals: [DispatchSourceSignal] = []
  var timer: DispatchSourceTimer?
  var started = false
  var closing = false
  var origin = CMTime.zero
  var heldImage: CVPixelBuffer?
  var lastPTS = CMTime.zero
  var path = ""
  var returnCode = 0
  var levels: [String: Float] = [:]
  var latest: [String: Double] = [:]
  var largestGaps: [String: Double] = [:]
  func track(_ key: String, _ pts: CMTime) {
    let t = CMTimeGetSeconds(pts - origin)
    if let previous = latest[key] { largestGaps[key] = max(largestGaps[key] ?? 0, t - previous) }
    latest[key] = t
  }
  func meter(_ key: String, _ sample: CMSampleBuffer) {
    guard let buffer = CMSampleBufferGetDataBuffer(sample),
      let fmt = CMSampleBufferGetFormatDescription(sample),
      let desc = CMAudioFormatDescriptionGetStreamBasicDescription(fmt)?.pointee
    else { return }
    var p: UnsafeMutablePointer<Int8>?
    var n = 0
    guard
      CMBlockBufferGetDataPointer(
        buffer, atOffset: 0, lengthAtOffsetOut: &n, totalLengthOut: nil, dataPointerOut: &p)
        == noErr, let q = p, n > 0
    else { return }
    var peak = Float(0)
    let ptr = UnsafeRawPointer(q)
    if desc.mBitsPerChannel == 32 && (desc.mFormatFlags & kAudioFormatFlagIsFloat) != 0 {
      let f = ptr.assumingMemoryBound(to: Float.self)
      for i in stride(from: 0, to: n / 4, by: 4) { peak = max(peak, abs(f[i])) }
    } else if desc.mBitsPerChannel == 16 {
      let f = ptr.assumingMemoryBound(to: Int16.self)
      for i in stride(from: 0, to: n / 2, by: 4) { peak = max(peak, abs(Float(f[i]) / 32768)) }
    }
    if peak.isFinite { levels[key] = max(peak, levels[key] ?? 0) }
  }

  func log(_ event: String, _ values: [String: Any] = [:]) {
    var values = values
    values["event"] = event
    values["time"] = ISO8601DateFormatter().string(from: Date())
    if let data = try? JSONSerialization.data(withJSONObject: values, options: [.sortedKeys]) {
      FileHandle.standardOutput.write(data + Data([10]))
    }
  }
  func start(path: String, backup: Bool) async throws {
    self.path = path
    guard !FileManager.default.fileExists(atPath: path) else {
      throw NSError(
        domain: "DirectRecorder", code: 1, userInfo: [NSLocalizedDescriptionKey: "Output exists"])
    }
    let content = try await SCShareableContent.excludingDesktopWindows(
      false, onScreenWindowsOnly: true)
    guard
      let display = content.displays.first(where: { $0.displayID == CGMainDisplayID() })
        ?? content.displays.first
    else { throw NSError(domain: "DirectRecorder", code: 3) }
    let width = backup ? 1024 : 1280
    let height =
      Int((Double(display.height) / Double(display.width) * Double(width) / 2).rounded()) * 2
    writer = try AVAssetWriter(outputURL: URL(fileURLWithPath: path), fileType: .mov)
    writer.movieFragmentInterval = CMTime(seconds: 4, preferredTimescale: 600)
    video = AVAssetWriterInput(
      mediaType: .video,
      outputSettings: [
        AVVideoCodecKey: backup ? AVVideoCodecType.h264 : AVVideoCodecType.hevc,
        AVVideoWidthKey: width, AVVideoHeightKey: height,
        AVVideoCompressionPropertiesKey: [
          AVVideoAverageBitRateKey: backup ? 900_000 : 1_500_000,
          AVVideoExpectedSourceFrameRateKey: backup ? 12 : 30,
          AVVideoMaxKeyFrameIntervalKey: backup ? 24 : 60, AVVideoAllowFrameReorderingKey: false,
        ],
      ])
    audio = AVAssetWriterInput(
      mediaType: .audio,
      outputSettings: [
        AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: 48000, AVNumberOfChannelsKey: 2,
        AVEncoderBitRateKey: 96000,
      ])
    for input in [video!, audio!] {
      input.expectsMediaDataInRealTime = true
      guard writer.canAdd(input) else { throw NSError(domain: "DirectRecorder", code: 4) }
      writer.add(input)
    }
    pixels = AVAssetWriterInputPixelBufferAdaptor(
      assetWriterInput: video,
      sourcePixelBufferAttributes: [
        kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
        kCVPixelBufferWidthKey as String: width, kCVPixelBufferHeightKey as String: height,
        kCVPixelBufferIOSurfacePropertiesKey as String: [:],
      ])
    let config = SCStreamConfiguration()
    config.width = width
    config.height = height
    config.pixelFormat = kCVPixelFormatType_32BGRA
    config.minimumFrameInterval = CMTime(value: 1, timescale: backup ? 12 : 30)
    config.queueDepth = 5
    config.capturesAudio = true
    config.captureMicrophone = false
    config.excludesCurrentProcessAudio = true
    config.sampleRate = 48000
    config.channelCount = 2
    let capture = SCStream(
      filter: SCContentFilter(display: display, excludingWindows: []), configuration: config,
      delegate: self)
    for type in [SCStreamOutputType.screen, .audio] {
      try capture.addStreamOutput(self, type: type, sampleHandlerQueue: queue)
    }
    stream = capture
    for sig in [SIGINT, SIGTERM, SIGHUP] {
      signal(sig, SIG_IGN)
      let source = DispatchSource.makeSignalSource(signal: sig, queue: .main)
      source.setEventHandler { [weak self] in Task { await self?.stop() } }
      source.resume()
      signals.append(source)
    }
    log(
      "configuration",
      [
        "output": path, "width": width, "height": height, "fps": backup ? 12 : 30,
        "audio_tracks": 1,
      ])
    try await capture.startCapture()
    log("capture_started")
    let beat = DispatchSource.makeTimerSource(queue: queue)
    beat.schedule(deadline: .now() + 1, repeating: 1)
    beat.setEventHandler { [weak self] in
      guard let self else { return }
      self.log(
        "recording",
        [
          "latest": self.latest, "maxGap": self.largestGaps, "peak": self.levels,
          "samples": self.counts, "bytes": self.fileSize(),
          "duration": self.started ? CMTimeGetSeconds(self.lastPTS - self.origin) : 0,
        ])
      self.levels.removeAll()
    }
    beat.resume()
    timer = beat
  }
  func fileSize() -> Int64 {
    (try? FileManager.default.attributesOfItem(atPath: path)[.size] as? NSNumber)?.int64Value ?? 0
  }
  func beginStop() -> Bool {
    lock.lock()
    defer { lock.unlock() }
    if closing { return false }
    closing = true
    return true
  }
  func stop() async {
    guard beginStop() else { return }
    timer?.cancel()
    log("stopping")
    do { try await stream?.stopCapture() } catch {
      log("capture_stop_error", ["message": error.localizedDescription])
    }
    await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
      queue.async {
        if self.started, let audioEnd = self.latest["system_audio"], let frame = self.heldImage {
          let endPTS = self.origin + CMTime(seconds: audioEnd, preferredTimescale: 48000)
          if (endPTS - self.lastPTS).seconds > 0.08 && self.video.isReadyForMoreMediaData {
            _ = self.pixels.append(frame, withPresentationTime: endPTS)
          }
        }
        for input in [self.video!, self.audio!] { input.markAsFinished() }
        self.writer.finishWriting {
          let ok = self.writer.status == .completed
          self.log(
            ok ? "finished" : "writer_error",
            [
              "message": self.writer.error?.localizedDescription ?? "", "samples": self.counts,
              "bytes": self.fileSize(),
              "duration": self.started ? CMTimeGetSeconds(self.lastPTS - self.origin) : 0,
            ])
          self.finished.continuation.yield(ok ? self.returnCode : 1)
          self.finished.continuation.finish()
          continuation.resume()
        }
      }
    }
  }
  func stream(
    _ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType
  ) {
    autoreleasepool {
      guard CMSampleBufferIsValid(sample), CMSampleBufferDataIsReady(sample) else { return }
      let pts = CMSampleBufferGetPresentationTimeStamp(sample)
      if type == .screen {
        guard let image = CMSampleBufferGetImageBuffer(sample) else { return }
        if !started {
          guard writer.startWriting() else {
            log("writer_error", ["message": writer.error?.localizedDescription ?? "start failed"])
            return
          }
          writer.startSession(atSourceTime: pts)
          origin = pts
          started = true
          log("started", ["clock": CMTimeGetSeconds(pts), "wall": Date().timeIntervalSince1970])
        }
        guard CMTimeCompare(pts, lastPTS) > 0 else { return }
        guard video.isReadyForMoreMediaData, let pool = pixels.pixelBufferPool else {
          counts["video_dropped", default: 0] += 1
          return
        }
        var copied: CVPixelBuffer?
        guard CVPixelBufferPoolCreatePixelBuffer(nil, pool, &copied) == kCVReturnSuccess, let copied
        else { return }
        CVPixelBufferLockBaseAddress(image, .readOnly)
        CVPixelBufferLockBaseAddress(copied, [])
        if let src = CVPixelBufferGetBaseAddress(image),
          let dst = CVPixelBufferGetBaseAddress(copied)
        {
          let sr = CVPixelBufferGetBytesPerRow(image)
          let dr = CVPixelBufferGetBytesPerRow(copied)
          for row in 0..<min(CVPixelBufferGetHeight(image), CVPixelBufferGetHeight(copied)) {
            memcpy(dst.advanced(by: row * dr), src.advanced(by: row * sr), min(sr, dr))
          }
        }
        CVPixelBufferUnlockBaseAddress(copied, [])
        CVPixelBufferUnlockBaseAddress(image, .readOnly)
        if pixels.append(copied, withPresentationTime: pts) {
          heldImage = copied
          counts["video", default: 0] += 1
          lastPTS = pts
          track("video", pts)
        } else {
          counts["video_dropped", default: 0] += 1
        }
      } else {
        guard started, CMTimeCompare(pts, origin) >= 0 else { return }
        // An unchanged screen can stop producing images while the audio continues.
        // Extend the last frame rather than bouncing both streams on a still slide.
        if let frame = heldImage, (pts - lastPTS).seconds > 1, video.isReadyForMoreMediaData {
          let repeatAt = pts - CMTime(seconds: 0.2, preferredTimescale: 600)
          if pixels.append(frame, withPresentationTime: repeatAt) {
            lastPTS = repeatAt
            counts["held", default: 0] += 1
          }
        }
        let input = audio!
        let key = "system_audio"
        if input.isReadyForMoreMediaData, input.append(sample) {
          counts[key, default: 0] += 1
          track(key, pts)
          meter(key, sample)
        } else {
          counts[key + "_dropped", default: 0] += 1
        }
      }
    }
  }
  func stream(_ stream: SCStream, didStopWithError error: Error) {
    let e = error as NSError
    log("stream_error", ["message": e.localizedDescription, "domain": e.domain, "code": e.code])
    returnCode = 1
    Task { await self.stop() }
  }
}

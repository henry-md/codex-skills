import AVFoundation
import CoreGraphics
import Foundation

struct Failure: Error, CustomStringConvertible {
  let description: String
  init(_ message: String) { description = message }
}

@main struct Capture {
  static func main() async {
    let a = CommandLine.arguments
    do {
      guard a.count >= 2 else { throw Failure("Expected check, devices, screen, backup or mic") }
      if a[1] == "check" {
        let status = AVCaptureDevice.authorizationStatus(for: .audio)
        report([
          "screen": CGPreflightScreenCaptureAccess(), "microphone": status == .authorized,
          "micUndecided": status == .notDetermined,
          "builtIn": (snapshot()["devices"] as? [[String: Any]])?.contains {
            $0["builtin"] as? Bool == true
          } ?? false,
        ])
        return
      }
      if a[1] == "devices" {
        report(snapshot())
        return
      }
      if a[1] == "authorize" {
        let allowed =
          AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined
          ? await AVCaptureDevice.requestAccess(for: .audio)
          : AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
        guard allowed else { throw Failure("Allow Microphone access in Privacy & Security") }
        guard CGPreflightScreenCaptureAccess() || CGRequestScreenCaptureAccess() else {
          throw Failure("Allow Screen & System Audio Recording in Privacy & Security, then retry")
        }
        return
      }
      guard a.count >= 3 else { throw Failure("Missing output path") }
      // End capture if the Python supervisor dies, including after a forced session close.
      let parent = getppid()
      guard parent > 1 else { throw Failure("No supervisor") }
      let watchdog = DispatchSource.makeTimerSource(queue: .global())
      watchdog.schedule(deadline: .now() + 1, repeating: 1)
      watchdog.setEventHandler { if getppid() != parent { Darwin.kill(getpid(), SIGTERM) } }
      watchdog.resume()
      defer { watchdog.cancel() }
      if a[1] == "mic", a.count == 4 {
        let microphone = try Microphone(deviceID: a[3], path: a[2])
        microphone.session.startRunning()
        guard microphone.session.isRunning else { throw Failure("Microphone did not start") }
        while microphone.session.isRunning {
          try await Task.sleep(nanoseconds: 500_000_000)
        }
        throw Failure("Microphone session ended")
      } else if a[1] == "screen" || a[1] == "backup" {
        let recorder = DirectRecorder()
        try await recorder.start(path: a[2], backup: a[1] == "backup")
        for await code in recorder.finished.stream { exit(Int32(code)) }
      } else {
        throw Failure("Invalid capture arguments")
      }
    } catch {
      report(["event": "error", "message": String(describing: error)])
      exit(1)
    }
  }
}

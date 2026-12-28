import AVFoundation
import CoreAudio
import CoreGraphics
import Foundation

private typealias ID = AudioObjectID
private let system = ID(kAudioObjectSystemObject)
private let global = kAudioObjectPropertyScopeGlobal
private let inputScope = kAudioObjectPropertyScopeInput

private func property(
  _ selector: AudioObjectPropertySelector, _ scope: AudioObjectPropertyScope = global
) -> AudioObjectPropertyAddress {
  AudioObjectPropertyAddress(
    mSelector: selector, mScope: scope, mElement: kAudioObjectPropertyElementMain)
}
private func scalar(_ id: ID, _ key: AudioObjectPropertySelector) -> UInt32 {
  var a = property(key)
  var value: UInt32 = 0
  var size: UInt32 = 4
  guard AudioObjectGetPropertyData(id, &a, 0, nil, &size, &value) == noErr else { return 0 }
  return value
}
private func string(_ id: ID, _ key: AudioObjectPropertySelector) -> String {
  var a = property(key)
  var value: Unmanaged<CFString>?
  var size = UInt32(MemoryLayout.size(ofValue: value))
  guard AudioObjectGetPropertyData(id, &a, 0, nil, &size, &value) == noErr, let v = value else {
    return ""
  }
  return v.takeRetainedValue() as String
}
private func list(
  _ id: ID, _ key: AudioObjectPropertySelector, _ scope: AudioObjectPropertyScope = global
) -> [ID] {
  var a = property(key, scope)
  var size: UInt32 = 0
  guard AudioObjectGetPropertyDataSize(id, &a, 0, nil, &size) == noErr, size > 0 else { return [] }
  var values = [ID](repeating: 0, count: Int(size) / 4)
  guard AudioObjectGetPropertyData(id, &a, 0, nil, &size, &values) == noErr else { return [] }
  return Array(values.prefix(Int(size) / 4))
}
func report(_ row: [String: Any]) {
  if let data = try? JSONSerialization.data(withJSONObject: row) {
    FileHandle.standardOutput.write(data + Data([10]))
  }
}
func uid(_ id: AudioObjectID) -> String { string(id, kAudioDevicePropertyDeviceUID) }

func snapshot() -> [String: Any] {
  let devices = list(system, kAudioHardwarePropertyDevices).compactMap { id -> [String: Any]? in
    guard !list(id, kAudioDevicePropertyStreams, inputScope).isEmpty, !uid(id).isEmpty else {
      return nil
    }
    return [
      "uid": uid(id), "name": string(id, kAudioObjectPropertyName),
      "builtin": scalar(id, kAudioDevicePropertyTransportType) == kAudioDeviceTransportTypeBuiltIn,
    ]
  }
  let apps = list(system, kAudioHardwarePropertyProcessObjectList).compactMap {
    id -> [String: Any]? in
    guard scalar(id, kAudioProcessPropertyIsRunningInput) != 0 else { return nil }
    return [
      "bundle": string(id, kAudioProcessPropertyBundleID),
      "inputs": list(id, kAudioProcessPropertyDevices, inputScope).map(uid),
    ]
  }
  return [
    "devices": devices, "apps": apps,
    "default": uid(scalar(system, kAudioHardwarePropertyDefaultInputDevice)),
  ]
}

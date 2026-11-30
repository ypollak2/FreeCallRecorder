// setvol "<device name>" [0.0-1.0]  — get or set a specific device's output volume.
//
// Why this exists: while recording, system output is the "Call Capture" aggregate, and an
// aggregate device exposes NO volume control — the volume keys do nothing and even
// `osascript -e "set volume output volume 40"` returns "missing value". The real speakers
// underneath still have their own volume, so we reach past the aggregate and set that.
import CoreAudio
import Foundation

func addr(_ selector: AudioObjectPropertySelector,
          _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeOutput,
          _ element: AudioObjectPropertyElement = kAudioObjectPropertyElementMain)
    -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(mSelector: selector, mScope: scope, mElement: element)
}

func name(_ id: AudioObjectID) -> String? {
    var a = addr(kAudioObjectPropertyName, kAudioObjectPropertyScopeGlobal)
    var size = UInt32(MemoryLayout<CFString?>.size)
    var out: CFString?
    let st = withUnsafeMutablePointer(to: &out) {
        AudioObjectGetPropertyData(id, &a, 0, nil, &size, $0)
    }
    return st == noErr ? out as String? : nil
}

func devices() -> [AudioObjectID] {
    var a = addr(kAudioHardwarePropertyDevices, kAudioObjectPropertyScopeGlobal)
    var size: UInt32 = 0
    AudioObjectGetPropertyDataSize(AudioObjectID(kAudioObjectSystemObject), &a, 0, nil, &size)
    var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &a, 0, nil, &size, &ids)
    return ids
}

func getVolume(_ dev: AudioObjectID) -> Float32? {
    // ponytail: some devices answer on the main element, others only per-channel. Try both
    // rather than reporting "no volume" on hardware that plainly has a volume knob.
    for element: AudioObjectPropertyElement in [kAudioObjectPropertyElementMain, 1] {
        var a = addr(kAudioDevicePropertyVolumeScalar, kAudioObjectPropertyScopeOutput, element)
        guard AudioObjectHasProperty(dev, &a) else { continue }
        var vol: Float32 = 0
        var size = UInt32(MemoryLayout<Float32>.size)
        if AudioObjectGetPropertyData(dev, &a, 0, nil, &size, &vol) == noErr { return vol }
    }
    return nil
}

@discardableResult
func setVolume(_ dev: AudioObjectID, _ value: Float32) -> Bool {
    let v = max(0, min(1, value))
    var ok = false
    for element: AudioObjectPropertyElement in [kAudioObjectPropertyElementMain, 1, 2] {
        var a = addr(kAudioDevicePropertyVolumeScalar, kAudioObjectPropertyScopeOutput, element)
        guard AudioObjectHasProperty(dev, &a) else { continue }
        var settable: DarwinBoolean = false
        guard AudioObjectIsPropertySettable(dev, &a, &settable) == noErr, settable.boolValue else { continue }
        var vol = v
        if AudioObjectSetPropertyData(dev, &a, 0, nil, UInt32(MemoryLayout<Float32>.size), &vol) == noErr {
            ok = true
        }
    }
    return ok
}

let args = CommandLine.arguments
guard args.count > 1 else {
    print("usage: setvol \"<device name>\" [0.0-1.0 | +0.1 | -0.1]")
    exit(1)
}
let wanted = args[1]
guard let dev = devices().first(where: { name($0) == wanted }) else {
    FileHandle.standardError.write("no device named '\(wanted)'\n".data(using: .utf8)!)
    exit(1)
}

guard args.count > 2 else {                       // read
    if let v = getVolume(dev) { print(String(format: "%.2f", v)); exit(0) }
    FileHandle.standardError.write("'\(wanted)' has no volume control\n".data(using: .utf8)!)
    exit(1)
}

let arg = args[2]
var target: Float32
if arg.hasPrefix("+") || arg.hasPrefix("-") {     // relative
    guard let delta = Float32(arg) else { print("bad delta: \(arg)"); exit(1) }
    target = (getVolume(dev) ?? 0.5) + delta
} else {
    guard let v = Float32(arg) else { print("bad volume: \(arg)"); exit(1) }
    target = v
}

if setVolume(dev, target) {
    print(String(format: "%.2f", getVolume(dev) ?? target))
} else {
    FileHandle.standardError.write("could not set volume on '\(wanted)'\n".data(using: .utf8)!)
    exit(1)
}

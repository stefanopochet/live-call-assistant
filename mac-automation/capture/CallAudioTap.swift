// Captures the call audio (system output via a Core Audio process tap + the microphone) as 16 kHz mono s16le, never sitting in the output path; it follows device, sample-rate and Bluetooth-profile changes by itself.
import Foundation
import CoreAudio
import AudioToolbox
import AVFoundation

let outRate: Double = 16000
let outFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: outRate, channels: 1, interleaved: true)!
let standardRates: [Double] = [8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 88200, 96000]
let clockFormatter: DateFormatter = { let f = DateFormatter(); f.dateFormat = "HH:mm:ss"; return f }()

func log(_ s: String) { FileHandle.standardError.write("[call-audio-tap \(clockFormatter.string(from: Date()))] \(s)\n".data(using: .utf8)!) }
func fail(_ s: String, _ code: Int32 = 1) -> Never { log("ERROR: " + s); exit(code) }
func now() -> Double { CFAbsoluteTimeGetCurrent() }
func snapRate(_ r: Double) -> Double { standardRates.min(by: { abs($0 - r) < abs($1 - r) })! }
func describe(_ f: AVAudioFormat) -> String { "\(Int(f.sampleRate)) Hz \(f.channelCount) ch\(f.isInterleaved ? "" : " planar")" }

// MARK: Sink

// Converts any PCM input to 16 kHz mono s16le and writes it on its own queue, so the audio callback never blocks.
final class Sink {
    let name: String
    let handle: FileHandle
    let queue: DispatchQueue
    var onRateMismatch: ((Double) -> Void)?
    private var inFormat: AVAudioFormat?
    private var converter: AVAudioConverter?
    private var winStart = 0.0, winFrames = 0.0, badWindows = 0
    private var lastAt = 0.0
    private var bytes = 0

    init(name: String, handle: FileHandle) {
        self.name = name
        self.handle = handle
        self.queue = DispatchQueue(label: "sink.\(name)")
    }

    // Called only while the producer is stopped: the next buffer starts a new converter and a new rate window.
    func reset() { inFormat = nil; converter = nil; winStart = 0; winFrames = 0; badWindows = 0 }

    func lastBufferAt() -> Double { queue.sync { lastAt } }
    func bytesWritten() -> Int { queue.sync { bytes } }

    func push(_ buffer: AVAudioPCMBuffer) {
        let t = now()
        queue.async { self.lastAt = t }
        if converter == nil || !(inFormat.map { buffer.format.isEqual($0) } ?? false) {
            if let old = inFormat { log("\(name): input format \(describe(old)) -> \(describe(buffer.format))") }
            guard let c = AVAudioConverter(from: buffer.format, to: outFormat) else { log("\(name): no converter for \(buffer.format)"); return }
            c.downmix = true
            converter = c
            inFormat = buffer.format
            winStart = 0; winFrames = 0; badWindows = 0
        }
        checkRate(Double(buffer.frameLength), declared: buffer.format.sampleRate, at: t)
        guard let converter, buffer.frameLength > 0 else { return }
        let cap = AVAudioFrameCount(Double(buffer.frameLength) * outRate / buffer.format.sampleRate + 64)
        guard let out = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: cap) else { return }
        var fed = false
        var err: NSError?
        let status = converter.convert(to: out, error: &err) { _, st in
            if fed { st.pointee = .noDataNow; return nil }
            fed = true; st.pointee = .haveData; return buffer
        }
        if status == .error { log("\(name): convert error \(String(describing: err))"); return }
        let n = Int(out.frameLength)
        guard n > 0, let p = out.int16ChannelData?[0] else { return }
        let data = Data(bytes: p, count: n * 2)
        queue.async {
            do { try self.handle.write(contentsOf: data); self.bytes += data.count }
            catch { fail("\(self.name): reader gone (\(error))", 3) }
        }
    }

    // A device can deliver at a rate other than the one it declares (a Bluetooth headset switching to its call profile): two 3-second windows off by more than 15% call onRateMismatch with the real rate.
    private func checkRate(_ frames: Double, declared: Double, at t: Double) {
        guard onRateMismatch != nil else { return }
        if winStart == 0 || t - winStart > 10 { winStart = t; winFrames = 0; return }
        winFrames += frames
        let elapsed = t - winStart
        guard elapsed >= 3 else { return }
        let measured = winFrames / elapsed
        winStart = t; winFrames = 0
        if measured < 4000 { badWindows = 0; return }
        badWindows = abs(measured - declared) / declared > 0.15 ? badWindows + 1 : 0
        if badWindows >= 2 {
            badWindows = 0
            let real = snapRate(measured)
            log("\(name): declares \(Int(declared)) Hz but delivers ~\(Int(measured)) Hz, rebuilding at \(Int(real)) Hz")
            onRateMismatch?(real)
        }
    }
}

func openOut(_ path: String) -> FileHandle {
    if path == "-" { return FileHandle.standardOutput }
    if path == "/dev/null" { return FileHandle.nullDevice }
    if !FileManager.default.fileExists(atPath: path) { FileManager.default.createFile(atPath: path, contents: nil) }
    guard let h = FileHandle(forWritingAtPath: path) else { fail("cannot open \(path)") }
    return h
}

// MARK: Core Audio helpers

func getProp<T>(_ obj: AudioObjectID, _ sel: AudioObjectPropertySelector, _ initial: T, scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> (OSStatus, T) {
    var addr = AudioObjectPropertyAddress(mSelector: sel, mScope: scope, mElement: kAudioObjectPropertyElementMain)
    var value = initial
    var size = UInt32(MemoryLayout<T>.size)
    let st = AudioObjectGetPropertyData(obj, &addr, 0, nil, &size, &value)
    return (st, value)
}

func deviceString(_ dev: AudioObjectID, _ sel: AudioObjectPropertySelector) -> String {
    var addr = AudioObjectPropertyAddress(mSelector: sel, mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
    var cf: Unmanaged<CFString>?
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    let st = AudioObjectGetPropertyData(dev, &addr, 0, nil, &size, &cf)
    if st != noErr { return "?(\(st))" }
    return cf?.takeRetainedValue() as String? ?? "?"
}

func defaultDevice(_ sel: AudioObjectPropertySelector) -> AudioObjectID {
    getProp(AudioObjectID(kAudioObjectSystemObject), sel, AudioObjectID(kAudioObjectUnknown)).1
}

func objectList(_ obj: AudioObjectID, _ sel: AudioObjectPropertySelector, scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> [AudioObjectID] {
    var addr = AudioObjectPropertyAddress(mSelector: sel, mScope: scope, mElement: kAudioObjectPropertyElementMain)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(obj, &addr, 0, nil, &size) == noErr, size > 0 else { return [] }
    var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    guard AudioObjectGetPropertyData(obj, &addr, 0, nil, &size, &ids) == noErr else { return [] }
    return ids
}

func inputStreams(_ dev: AudioObjectID) -> [AudioStreamID] { objectList(dev, kAudioDevicePropertyStreams, scope: kAudioObjectPropertyScopeInput) }

func streamFormat(_ stream: AudioStreamID) -> AudioStreamBasicDescription? {
    let (st, asbd) = getProp(stream, kAudioStreamPropertyVirtualFormat, AudioStreamBasicDescription())
    return st == noErr && asbd.mSampleRate > 0 ? asbd : nil
}

func transport(_ dev: AudioObjectID) -> String {
    switch getProp(dev, kAudioDevicePropertyTransportType, UInt32(0)).1 {
    case kAudioDeviceTransportTypeBuiltIn: return "builtin"
    case kAudioDeviceTransportTypeBluetooth, kAudioDeviceTransportTypeBluetoothLE: return "bluetooth"
    case kAudioDeviceTransportTypeUSB: return "usb"
    case kAudioDeviceTransportTypeVirtual: return "virtual"
    case kAudioDeviceTransportTypeAggregate: return "aggregate"
    default: return "other"
    }
}

// Waits until the default output's sample rate has been stable for 1 s (max 3 s): a headset changes profile in steps.
func waitOutputSettled() {
    var last = -1.0, stableSince = now()
    let deadline = now() + 3
    while now() < deadline {
        let r = getProp(defaultDevice(kAudioHardwarePropertyDefaultSystemOutputDevice), kAudioDevicePropertyNominalSampleRate, Float64(0)).1
        if r != last { last = r; stableSince = now() } else if now() - stableSince >= 1 { return }
        usleep(100_000)
    }
}

// Runs only the last scheduled action after a short quiet period: one device switch fires many notifications.
final class Debouncer {
    private var item: DispatchWorkItem?
    private let delay: Double
    init(_ delay: Double) { self.delay = delay }
    func schedule(_ f: @escaping () -> Void) {
        item?.cancel()
        let w = DispatchWorkItem(block: f)
        item = w
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: w)
    }
}

final class Listeners {
    private var items: [(AudioObjectID, AudioObjectPropertyAddress, AudioObjectPropertyListenerBlock)] = []
    func add(_ obj: AudioObjectID, _ sel: AudioObjectPropertySelector, _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal, _ block: @escaping AudioObjectPropertyListenerBlock) {
        guard obj != AudioObjectID(kAudioObjectUnknown) else { return }
        var addr = AudioObjectPropertyAddress(mSelector: sel, mScope: scope, mElement: kAudioObjectPropertyElementMain)
        if AudioObjectAddPropertyListenerBlock(obj, &addr, DispatchQueue.main, block) == noErr { items.append((obj, addr, block)) }
    }
    func removeAll() {
        for (obj, addr, block) in items {
            var a = addr
            AudioObjectRemovePropertyListenerBlock(obj, &a, DispatchQueue.main, block)
        }
        items = []
    }
}

// MARK: System audio

enum TapStrategy: String { case tapOnly = "tap-only", withOutput = "with-output" }

// A global process tap (a copy of what every app plays; the output keeps playing untouched) read through a private aggregate device.
final class SystemTap {
    let sink: Sink
    let auto: Bool
    var strategy: TapStrategy
    var rateOverride: Double?
    private(set) var running = false
    private(set) var startedAt = 0.0
    private var tapID = AudioObjectID(kAudioObjectUnknown)
    private var aggID = AudioObjectID(kAudioObjectUnknown)
    private var procID: AudioDeviceIOProcID?
    private let sub = AudioBufferList.allocate(maximumBuffers: 16)
    private let listeners = Listeners()
    private let debounce = Debouncer(0.7)
    private var restarts: [Double] = []

    init(sink: Sink, strategy: String) {
        self.sink = sink
        auto = strategy == "auto"
        self.strategy = TapStrategy(rawValue: strategy) ?? .tapOnly
        sink.onRateMismatch = { [weak self] rate in DispatchQueue.main.async { self?.rateOverride = rate; self?.restart("rate mismatch") } }
    }

    func start() -> Bool {
        let desc = CATapDescription(stereoGlobalTapButExcludeProcesses: [])
        desc.uuid = UUID()
        desc.name = "live-call-capture"
        desc.isPrivate = true
        desc.muteBehavior = .unmuted
        var st = AudioHardwareCreateProcessTap(desc, &tapID)
        if st != noErr { fail("AudioHardwareCreateProcessTap failed (\(st)): System Audio Recording permission missing?", 4) }
        let outDev = defaultDevice(kAudioHardwarePropertyDefaultSystemOutputDevice)
        let outUID = deviceString(outDev, kAudioDevicePropertyDeviceUID)
        // tap-only keeps the output device out of the aggregate, so a headset's mic is never opened by us (that is what forces its call profile)
        var agg: [String: Any] = [
            kAudioAggregateDeviceNameKey: "live-call-capture-tap",
            kAudioAggregateDeviceUIDKey: UUID().uuidString,
            kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceIsStackedKey: false,
            kAudioAggregateDeviceTapAutoStartKey: true,
            kAudioAggregateDeviceTapListKey: [[kAudioSubTapDriftCompensationKey: true, kAudioSubTapUIDKey: desc.uuid.uuidString]],
        ]
        if strategy == .withOutput {
            agg[kAudioAggregateDeviceMainSubDeviceKey] = outUID
            agg[kAudioAggregateDeviceSubDeviceListKey] = [[kAudioSubDeviceUIDKey: outUID]]
        }
        st = AudioHardwareCreateAggregateDevice(agg as CFDictionary, &aggID)
        if st != noErr { log("aggregate [\(strategy.rawValue)] failed (\(st))"); stop(); return false }
        // the tap's stream is the aggregate's last input stream: the output device's own inputs (a headset mic) come first
        let streams = inputStreams(aggID)
        guard let tapStream = streams.last, var asbd = streamFormat(tapStream) else { log("aggregate [\(strategy.rawValue)]: no input stream"); stop(); return false }
        let nominal = getProp(aggID, kAudioDevicePropertyNominalSampleRate, Float64(0)).1
        let declared = asbd.mSampleRate
        if let r = rateOverride { asbd.mSampleRate = r } else if nominal > 0, abs(nominal - asbd.mSampleRate) > 1 { asbd.mSampleRate = nominal }
        guard let fmt = AVAudioFormat(streamDescription: &asbd) else { log("bad tap stream format"); stop(); return false }
        let tapFmt = getProp(tapID, kAudioTapPropertyFormat, AudioStreamBasicDescription()).1
        let forced = rateOverride.map { " (rate forced to \(Int($0)) Hz)" } ?? ""
        log("system tap [\(strategy.rawValue)] on \(deviceString(outDev, kAudioObjectPropertyName)) (\(transport(outDev))): \(streams.count) input stream(s), aggregate \(Int(nominal)) Hz, stream declares \(Int(declared)) Hz, tap declares \(Int(tapFmt.mSampleRate)) Hz \(tapFmt.mChannelsPerFrame) ch -> reading \(describe(fmt))\(forced)")
        let need = fmt.isInterleaved ? 1 : Int(fmt.channelCount)
        let perBuffer: UInt32 = fmt.isInterleaved ? fmt.channelCount : 1
        guard need <= 16 else { log("too many channels (\(need))"); stop(); return false }
        sink.reset()
        let sink = self.sink, sub = self.sub
        var flagged = false
        st = AudioDeviceCreateIOProcIDWithBlock(&procID, aggID, nil) { [weak self] _, inData, _, _, _ in
            let abl = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: inData))
            guard abl.count >= need else { return }
            sub.count = need
            for i in 0..<need { sub[i] = abl[abl.count - need + i] }
            if sub[0].mNumberChannels != perBuffer {
                if !flagged { flagged = true; DispatchQueue.main.async { self?.restart("buffer layout changed") } }
                return
            }
            guard let buf = AVAudioPCMBuffer(pcmFormat: fmt, bufferListNoCopy: sub.unsafePointer, deallocator: nil) else { return }
            sink.push(buf)
        }
        if st != noErr { log("AudioDeviceCreateIOProcIDWithBlock failed (\(st))"); stop(); return false }
        st = AudioDeviceStart(aggID, procID)
        if st != noErr { log("AudioDeviceStart failed (\(st))"); stop(); return false }
        running = true
        startedAt = now()
        func change(_ what: String) -> AudioObjectPropertyListenerBlock { { [weak self] _, _ in self?.restart("\(what) changed") } }
        listeners.add(aggID, kAudioDevicePropertyNominalSampleRate, kAudioObjectPropertyScopeGlobal, change("aggregate rate"))
        listeners.add(aggID, kAudioDevicePropertyStreamConfiguration, kAudioObjectPropertyScopeInput, change("aggregate streams"))
        listeners.add(tapID, kAudioTapPropertyFormat, kAudioObjectPropertyScopeGlobal, change("tap format"))
        // tap-only does not read the output device, so its profile switches (our own mic opening a headset) must not rebuild it: that ping-pongs with the mic
        if strategy == .withOutput {
            listeners.add(outDev, kAudioDevicePropertyNominalSampleRate, kAudioObjectPropertyScopeGlobal, change("output rate"))
            listeners.add(outDev, kAudioDevicePropertyStreamConfiguration, kAudioObjectPropertyScopeOutput, change("output streams"))
            listeners.add(outDev, kAudioDevicePropertyDeviceIsAlive, kAudioObjectPropertyScopeGlobal, change("output device"))
        }
        return true
    }

    func startBest() -> Bool {
        if start() { return true }
        guard auto, strategy == .tapOnly else { return false }
        strategy = .withOutput
        log("falling back to the with-output aggregate")
        return start()
    }

    func stop() {
        listeners.removeAll()
        if aggID != AudioObjectID(kAudioObjectUnknown) {
            if let p = procID { AudioDeviceStop(aggID, p); AudioDeviceDestroyIOProcID(aggID, p) }
            AudioHardwareDestroyAggregateDevice(aggID)
        }
        if tapID != AudioObjectID(kAudioObjectUnknown) { AudioHardwareDestroyProcessTap(tapID) }
        aggID = AudioObjectID(kAudioObjectUnknown)
        tapID = AudioObjectID(kAudioObjectUnknown)
        procID = nil
        running = false
    }

    // Rebuilds tap and aggregate after a change; more than 8 rebuilds in a minute hand the job to the supervisor (exit 10).
    func restart(_ reason: String, clearOverride: Bool = false) {
        debounce.schedule { [weak self] in
            guard let self else { return }
            if clearOverride { self.rateOverride = nil }
            self.restarts = self.restarts.filter { now() - $0 < 60 } + [now()]
            if self.restarts.count > 8 { log("system tap: \(self.restarts.count) rebuilds in a minute, handing over to the supervisor"); exit(10) }
            log("system tap: rebuilding (\(reason))")
            self.stop()
            waitOutputSettled()
            if !self.startBest() { log("system tap could not restart, handing over to the supervisor"); exit(10) }
        }
    }
}

// MARK: Microphone

// The default input device, followed through device and format changes.
final class MicCapture {
    let sink: Sink
    private var engine: AVAudioEngine?
    private var observer: NSObjectProtocol?
    private let debounce = Debouncer(2.0)  // a headset profile switch fires several reconfigurations over ~2 s: act once, after it settles
    private var restarts: [Double] = []
    private var device = AudioObjectID(kAudioObjectUnknown)
    private(set) var startedAt = 0.0

    init(sink: Sink) {
        self.sink = sink
        sink.onRateMismatch = { [weak self] _ in DispatchQueue.main.async { self?.restart("rate mismatch") } }
    }

    func start() -> Bool {
        startedAt = now()
        let e = AVAudioEngine()
        let input = e.inputNode
        let fmt = input.outputFormat(forBus: 0)
        guard fmt.sampleRate > 0, fmt.channelCount > 0 else { log("mic: no input format (no device or no permission?)"); return false }
        sink.reset()
        let sink = self.sink
        input.installTap(onBus: 0, bufferSize: 4096, format: nil) { buf, _ in sink.push(buf) }
        do { try e.start() } catch { log("mic: engine start failed (\(error))"); input.removeTap(onBus: 0); return false }
        engine = e
        observer = NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: e, queue: .main) { [weak self] _ in self?.restart("audio engine reconfigured") }
        device = defaultDevice(kAudioHardwarePropertyDefaultInputDevice)
        log("mic running (input device: \(deviceString(device, kAudioObjectPropertyName)) (\(transport(device))), \(describe(fmt)))")
        return true
    }

    // Same device, new format: re-tap and restart the SAME engine without releasing the mic; releasing a headset mic flips its profile and fires another reconfiguration, forever.
    private func reconfigure() -> Bool {
        guard let e = engine else { return start() }
        startedAt = now()
        let input = e.inputNode
        input.removeTap(onBus: 0)
        let fmt = input.outputFormat(forBus: 0)
        guard fmt.sampleRate > 0, fmt.channelCount > 0 else { log("mic: no input format after a reconfiguration"); return false }
        sink.reset()
        let sink = self.sink
        input.installTap(onBus: 0, bufferSize: 4096, format: nil) { buf, _ in sink.push(buf) }
        if !e.isRunning {
            do { try e.start() } catch { log("mic: engine restart failed (\(error))"); return false }
        }
        log("mic re-tapped on the same device (\(describe(fmt)))")
        return true
    }

    func stop() {
        if let o = observer { NotificationCenter.default.removeObserver(o) }
        observer = nil
        engine?.inputNode.removeTap(onBus: 0)
        engine?.stop()
        engine = nil
    }

    // At most 6 notification-driven restarts in 30 s; a dead mic (force, from the watchdog) is always restarted, at most every 6 s.
    func restart(_ reason: String, force: Bool = false) {
        debounce.schedule { [weak self] in
            guard let self else { return }
            self.restarts = self.restarts.filter { now() - $0 < 30 }
            if !force && self.restarts.count >= 6 { log("mic: too many restarts, waiting (\(reason))"); return }
            self.restarts.append(now())
            let sameDevice = self.engine != nil && defaultDevice(kAudioHardwarePropertyDefaultInputDevice) == self.device
            if sameDevice && !force && self.reconfigure() { return }
            log("mic: restarting (\(reason))")
            self.stop()
            if !self.start() { log("mic: not running, next try from the watchdog") }
        }
    }
}

// MARK: Default input (fallback to the built-in mic)

func allDevices() -> [AudioObjectID] { objectList(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDevices) }

func inputLine(_ dev: AudioObjectID) -> String { "\(deviceString(dev, kAudioObjectPropertyName))\t\(deviceString(dev, kAudioDevicePropertyDeviceUID))\t\(transport(dev))" }

func setDefaultInput(_ dev: AudioObjectID) -> Bool {
    var addr = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDefaultInputDevice, mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
    var target = dev
    let st = AudioObjectSetPropertyData(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, UInt32(MemoryLayout<AudioObjectID>.size), &target)
    return st == noErr && defaultDevice(kAudioHardwarePropertyDefaultInputDevice) == dev
}

// MARK: Self-tests (no device touched)

func pace(_ sink: Sink, declared: Double, realRate: Double, seconds: Double) {
    let fmt = AVAudioFormat(standardFormatWithSampleRate: declared, channels: 2)!
    let chunk = AVAudioFrameCount(realRate / 100)
    let t0 = now()
    var i = 0.0
    while now() - t0 < seconds {
        let b = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: chunk)!
        b.frameLength = chunk
        sink.push(b)
        i += 1
        let due = t0 + i / 100
        if due > now() { usleep(useconds_t((due - now()) * 1_000_000)) }
    }
}

func selftest(out: FileHandle) {
    let inFmt = AVAudioFormat(standardFormatWithSampleRate: 48000, channels: 2)!
    let sink = Sink(name: "selftest", handle: out)
    let chunk: AVAudioFrameCount = 512
    var phase = 0.0
    for _ in 0..<(48000 * 2 / Int(chunk)) {
        let b = AVAudioPCMBuffer(pcmFormat: inFmt, frameCapacity: chunk)!
        b.frameLength = chunk
        for i in 0..<Int(chunk) {
            let v = Float(0.5 * sin(phase)); phase += 2 * Double.pi * 440 / 48000
            b.floatChannelData![0][i] = v; b.floatChannelData![1][i] = v
        }
        sink.push(b)
    }
    log("selftest wrote \(sink.bytesWritten()) bytes")
}

func selftestRate() -> Bool {
    var ok = true
    let sink = Sink(name: "rate", handle: FileHandle.nullDevice)
    var got: Double?
    sink.onRateMismatch = { got = $0 }
    pace(sink, declared: 48000, realRate: 16000, seconds: 8)
    log("declared 48000, real 16000 -> mismatch reported: \(got.map { String(Int($0)) } ?? "none") (want 16000)")
    ok = ok && got == 16000
    got = nil
    sink.reset()
    pace(sink, declared: 48000, realRate: 48000, seconds: 8)
    log("declared 48000, real 48000 -> mismatch reported: \(got.map { String(Int($0)) } ?? "none") (want none)")
    ok = ok && got == nil
    let before = sink.bytesWritten()
    let mono = AVAudioFormat(standardFormatWithSampleRate: 44100, channels: 1)!
    let b = AVAudioPCMBuffer(pcmFormat: mono, frameCapacity: 44100)!
    b.frameLength = 44100
    sink.push(b)
    let added = sink.bytesWritten() - before
    log("format switch to 44100 Hz mono: wrote \(added) bytes for 1 s (want ~32000)")
    ok = ok && abs(added - 32000) < 2000
    return ok
}

// MARK: main

let args = CommandLine.arguments
func arg(_ name: String) -> String? { if let i = args.firstIndex(of: name), i + 1 < args.count { return args[i + 1] }; return nil }
let mode = args.count > 1 ? args[1] : "help"
signal(SIGPIPE, SIG_IGN)

switch mode {
case "list":
    let o = defaultDevice(kAudioHardwarePropertyDefaultSystemOutputDevice)
    let i = defaultDevice(kAudioHardwarePropertyDefaultInputDevice)
    print("output: \(deviceString(o, kAudioObjectPropertyName)) [\(deviceString(o, kAudioDevicePropertyDeviceUID))] \(transport(o))")
    print("input:  \(deviceString(i, kAudioObjectPropertyName)) [\(deviceString(i, kAudioDevicePropertyDeviceUID))] \(transport(i))")
case "input":
    print(inputLine(defaultDevice(kAudioHardwarePropertyDefaultInputDevice)))
case "set-input":
    let devices = allDevices().filter { !inputStreams($0).isEmpty }
    let target: AudioObjectID?
    if args.contains("--builtin") { target = devices.first { transport($0) == "builtin" } }
    else if let uid = arg("--uid") { target = devices.first { deviceString($0, kAudioDevicePropertyDeviceUID) == uid } }
    else { fail("set-input needs --builtin or --uid <uid>") }
    guard let target else { fail("input device not found", 2) }
    let before = defaultDevice(kAudioHardwarePropertyDefaultInputDevice)
    if before == target { print(inputLine(target)); exit(0) }
    if !setDefaultInput(target) { fail("could not set the default input", 1) }
    print(inputLine(target))
case "selftest":
    selftest(out: openOut(arg("--out") ?? "-"))
case "selftest-rate":
    let ok = selftestRate()
    log(ok ? "selftest-rate PASS" : "selftest-rate FAIL")
    exit(ok ? 0 : 1)
case "run":
    let mePath = arg("--me"), themPath = arg("--them")
    if mePath == nil && themPath == nil { fail("run needs --me <path> and/or --them <path>") }
    if let pf = arg("--pidfile") { try? "\(getpid())\n".write(toFile: pf, atomically: true, encoding: .utf8) }
    // the mic opens first: opening a Bluetooth headset's mic switches its profile, and the system audio is read after that switch
    let mic = mePath.map { MicCapture(sink: Sink(name: "me", handle: openOut($0))) }
    if let mic, !mic.start() { log("mic not started, the watchdog retries") }
    let sys = themPath.map { SystemTap(sink: Sink(name: "them", handle: openOut($0)), strategy: arg("--strategy") ?? "auto") }
    if let sys {
        waitOutputSettled()
        if !sys.startBest() { fail("system tap could not start", 4) }
    }
    let systemListeners = Listeners()
    let system = AudioObjectID(kAudioObjectSystemObject)
    systemListeners.add(system, kAudioHardwarePropertyDefaultSystemOutputDevice) { _, _ in sys?.restart("default output changed", clearOverride: true) }
    systemListeners.add(system, kAudioHardwarePropertyDefaultOutputDevice) { _, _ in sys?.restart("default output changed", clearOverride: true) }
    systemListeners.add(system, kAudioHardwarePropertyDefaultInputDevice) { _, _ in mic?.restart("default input changed") }
    // no buffers for a few seconds = a dead stream: rebuild it (tap-only that never delivers switches to with-output)
    let watchdog = DispatchSource.makeTimerSource(queue: .main)
    watchdog.schedule(deadline: .now() + 2, repeating: 2)
    watchdog.setEventHandler {
        if let sys {
            let idle = now() - max(sys.sink.lastBufferAt(), sys.startedAt)
            if idle > 4 {
                if sys.auto && sys.strategy == .tapOnly { sys.strategy = .withOutput; log("tap-only aggregate delivers nothing: switching to with-output") }
                sys.restart("no buffers for \(Int(idle)) s")
            }
        }
        if let mic {
            let idle = now() - max(mic.sink.lastBufferAt(), mic.startedAt)
            if idle > 6 { mic.restart("no buffers for \(Int(idle)) s", force: true) }
        }
    }
    watchdog.resume()
    var signalSources: [DispatchSourceSignal] = []
    for s in [SIGINT, SIGTERM] {
        signal(s, SIG_IGN)
        let src = DispatchSource.makeSignalSource(signal: s, queue: .main)
        src.setEventHandler { log("stop"); watchdog.cancel(); systemListeners.removeAll(); sys?.stop(); mic?.stop(); exit(0) }
        src.resume()
        signalSources.append(src)
    }
    dispatchMain()
default:
    print("""
    call-audio-tap — audio for the live call assistant (16 kHz mono s16le)
      list                         default input/output devices (reads only)
      input                        default input: name, UID, transport (reads only)
      set-input --builtin | --uid <uid>
                                   sets the default input device (the fallback to the built-in mic, and its restore)
      selftest [--out <path>]      2 s of a 440 Hz sine through the converter (no device touched)
      selftest-rate                rate watchdog and format switch on paced synthetic buffers (no device touched)
      run --them <path|-> --me <path|-> [--pidfile <path>] [--strategy auto|tap-only|with-output]
                                   system audio (global process tap: a copy, the output is untouched) and/or mic
    exit codes: 3 reader gone, 4 no System Audio Recording permission, 10 too many rebuilds (the supervisor restarts it)
    """)
}

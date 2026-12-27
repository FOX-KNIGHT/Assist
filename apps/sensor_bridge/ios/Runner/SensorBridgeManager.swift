import AVFoundation
import CoreImage
import CoreLocation
import CoreMedia
import CoreMotion
import Flutter
import Foundation
import Security
import simd
import UIKit

/// Minimal Keychain wrapper for persisting the wireless shared secret on iOS.
private enum WirelessKeychain {
  private static let service = "com.blindnav.blindSensorBridge.wireless"
  private static let account = "shared_secret"
  private static let enabledKey = "wireless_enabled"

  static func load() -> (enabled: Bool, secret: String?) {
    let enabled = UserDefaults.standard.bool(forKey: enabledKey)
    let query: [String: Any] = [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: service,
      kSecAttrAccount as String: account,
      kSecReturnData as String: true,
      kSecMatchLimit as String: kSecMatchLimitOne,
    ]
    var item: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &item)
    guard status == errSecSuccess, let data = item as? Data,
          let secret = String(data: data, encoding: .utf8), !secret.isEmpty
    else { return (false, nil) }
    return (enabled, secret)
  }

  static func save(enabled: Bool, secret: String) {
    let data = Data(secret.utf8)
    let query: [String: Any] = [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: service,
      kSecAttrAccount as String: account,
    ]
    SecItemDelete(query as CFDictionary)
    var attrs = query
    attrs[kSecValueData as String] = data
    attrs[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
    SecItemAdd(attrs as CFDictionary, nil)
    UserDefaults.standard.set(enabled, forKey: enabledKey)
  }

  static func clear() {
    let query: [String: Any] = [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: service,
      kSecAttrAccount as String: account,
    ]
    SecItemDelete(query as CFDictionary)
    UserDefaults.standard.set(false, forKey: enabledKey)
  }
}

/// Native iOS sensor capture, framing, local .bin logging, and TCP server (:9000 / :9001).
/// Keeps every byte of camera/IMU/GPS/audio off the Flutter platform channel.
final class SensorBridgeManager: NSObject,
  FlutterStreamHandler,
  AVCaptureVideoDataOutputSampleBufferDelegate,
  CLLocationManagerDelegate
{
  static let controlChannelName = "blind_sensor_bridge/control"
  static let statusChannelName = "blind_sensor_bridge/status"
  static let sensorPort: UInt16 = 9000
  static let audioPort: UInt16 = 9001

  static let shared = SensorBridgeManager()

  private let stateLock = NSLock()
  private let captureQueue = DispatchQueue(label: "com.blindnav.sensor_bridge.camera", qos: .userInteractive)
  private let packetQueue = DispatchQueue(label: "com.blindnav.sensor_bridge.mux", qos: .userInteractive)
  private let logQueue = DispatchQueue(label: "com.blindnav.sensor_bridge.log", qos: .utility)
  private let sessionControlQueue = DispatchQueue(label: "com.blindnav.sensor_bridge.session", qos: .userInitiated)
  private let imuQueue: OperationQueue = {
    let q = OperationQueue()
    q.name = "com.blindnav.sensor_bridge.imu"
    q.maxConcurrentOperationCount = 1
    return q
  }()
  private let ciContext = CIContext(options: [.useSoftwareRenderer: false])

  private var audioPlaybackServer: AudioPlaybackServer?

  // Capture session state.
  private var isRunning = false
  private var config = CaptureConfig()
  private var sessionId: String?
  private var startedElapsedNs: UInt64 = 0
  private var sessionHeaderPacket: Packet?
  private var sessionHeaderJson: String?
  private var cameraId: String?
  private var cameraFacing: String = "back"
  private var actualOutputWidth: Int = 640
  private var actualOutputHeight: Int = 480
  private var intrinsicsAvailable = false
  private var intrinsicsDerived = true
  private var warnings: [String] = []
  private var frameCounter: Int64 = 0
  private var lastCameraError: String?
  private var lastAudioError: String?
  private var lastGpsError: String?

  // Subsystems.
  private var captureSession: AVCaptureSession?
  private var videoDevice: AVCaptureDevice?
  private var motionManager: CMMotionManager?
  private var altimeter: CMAltimeter?
  private var locationManager: CLLocationManager?
  private var audioEngine: AVAudioEngine?
  private var deviceStateTimer: DispatchSourceTimer?
  private var imuFlushTimer: DispatchSourceTimer?
  private var observers: [NSObjectProtocol] = []

  // IMU batch buffer (protected by stateLock).
  private var imuBatch: [ImuSample] = []
  private var imuSamplesEmitted: Int64 = 0
  private var imuBatchesEmitted: Int64 = 0

  // Subsystem stats.
  private var cameraFramesEmitted: Int64 = 0
  private var cameraBytesEmitted: Int64 = 0
  private var gpsFixesEmitted: Int64 = 0
  private var lastGpsAccuracyM: Double?
  private var barometerEmitted: Int64 = 0
  private var audioPacketsEmitted: Int64 = 0
  private var audioClockAnchorOk = false
  private var deviceStateEmitted: Int64 = 0
  private var lastBatteryPct: Int?
  private var lastThermalStatus: Int?
  private var lastThermalName: String = "NONE"

  // Exposure limits exposed to CaptureSettings sliders.
  private var exposureMinNs: Int64 = 100_000
  private var exposureMaxNs: Int64 = 100_000_000
  private var isoMin: Int = 50
  private var isoMax: Int = 3200

  // Networking & local log muxer.
  private struct QueuedPacket {
    let type: PacketType
    let encoded: Data
  }

  private var serverFd: Int32 = -1
  private var clientFd: Int32 = -1
  private var clientGeneration: UInt64 = 0
  private var outboundQueue: [QueuedPacket] = []
  private let maxSocketQueue = 512
  private var connectCount: Int64 = 0
  private var disconnectCount: Int64 = 0
  private var packetsSent: Int64 = 0
  private var bytesSent: Int64 = 0
  private var droppedFrames: Int64 = 0
  private var droppedAudio: Int64 = 0
  private var droppedCritical: Int64 = 0
  private var sessionHeaderSent = false
  private var logHandle: FileHandle?
  private var logURL: URL?
  private var finalLogURL: URL?
  private var logBytes: Int64 = 0
  private var logPackets: Int64 = 0
  private var logDropped: Int64 = 0
  private var logPendingCount: Int = 0
  private let maxLogPending = 256
  private var writerThreadActive = false
  private let writerCondition = NSCondition()
  private let serverDone = DispatchGroup()
  private let writerDone = DispatchGroup()

  // Flutter channel state.
  private var statusSink: FlutterEventSink?
  private var statusTimer: Timer?
  private var pendingLocationPermissionCallbacks: [() -> Void] = []

  func attach(messenger: FlutterBinaryMessenger) {
    let saved = WirelessKeychain.load()
    if saved.enabled, let secret = saved.secret, !secret.isEmpty {
      WirelessConfig.shared.configure(enabled: true, sharedSecret: secret)
    }
    startGuidanceAudio()

    let control = FlutterMethodChannel(name: Self.controlChannelName, binaryMessenger: messenger)
    control.setMethodCallHandler { [weak self] call, result in
      self?.handleControlCall(call, result: result)
    }

    let status = FlutterEventChannel(name: Self.statusChannelName, binaryMessenger: messenger)
    status.setStreamHandler(self)
  }

  func startGuidanceAudio() {
    stateLock.lock()
    if audioPlaybackServer != nil {
      stateLock.unlock()
      return
    }
    let server = AudioPlaybackServer(port: Self.audioPort, player: GuidanceAudioPlayer())
    audioPlaybackServer = server
    stateLock.unlock()
    server.start()
  }

  func stopGuidanceAudio() {
    stateLock.lock()
    let server = audioPlaybackServer
    audioPlaybackServer = nil
    stateLock.unlock()
    server?.stop()
  }

  // MARK: - FlutterStreamHandler

  func onListen(withArguments arguments: Any?, eventSink events: @escaping FlutterEventSink) -> FlutterError? {
    statusSink = events
    DispatchQueue.main.async { [weak self] in
      self?.statusTimer?.invalidate()
      self?.statusSink?(self?.statusDictionary() ?? [:])
      self?.statusTimer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in
        guard let self, let sink = self.statusSink else { return }
        sink(self.statusDictionary())
      }
    }
    return nil
  }

  func onCancel(withArguments arguments: Any?) -> FlutterError? {
    statusTimer?.invalidate()
    statusTimer = nil
    statusSink = nil
    return nil
  }

  // MARK: - MethodChannel

  private func handleControlCall(_ call: FlutterMethodCall, result: @escaping FlutterResult) {
    switch call.method {
    case "start":
      let missing = missingPermissions()
      if !missing.isEmpty {
        result(FlutterError(
          code: "permissions",
          message: "Missing runtime permissions: \(missing.joined(separator: ", "))",
          details: missing
        ))
        return
      }
      let nextConfig = CaptureConfig.from(dict: call.arguments as? [String: Any])
      sessionControlQueue.async { [weak self] in
        guard let self else { return }
        do {
          try self.startCapture(config: nextConfig)
          DispatchQueue.main.async { result(true) }
        } catch {
          DispatchQueue.main.async {
            result(FlutterError(code: "start_failed", message: error.localizedDescription, details: nil))
          }
        }
      }

    case "stop":
      sessionControlQueue.async { [weak self] in
        self?.stopCapture()
        DispatchQueue.main.async { result(true) }
      }

    case "status":
      result(statusDictionary())

    case "setConfig":
      let nextConfig = CaptureConfig.from(dict: call.arguments as? [String: Any])
      if updatePendingConfig(nextConfig) {
        result(true)
      } else {
        result(FlutterError(
          code: "running",
          message: "Resolution, frame rate and format cannot change mid-session. Stop capture first.",
          details: nil
        ))
      }

    case "updateExposure":
      let args = call.arguments as? [String: Any]
      let lock = (args?["aeLock"] as? Bool) ?? false
      let exposureNs = (args?["exposureTimeNs"] as? NSNumber)?.int64Value ?? 5_000_000
      let iso = (args?["sensitivityIso"] as? NSNumber)?.intValue ?? 400
      updateExposure(lock: lock, exposureTimeNs: exposureNs, iso: iso)
      result(true)

    case "configureWireless":
      let args = call.arguments as? [String: Any]
      let enabled = (args?["enabled"] as? Bool) ?? false
      let secret = (args?["sharedSecret"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
      if enabled && secret.isEmpty {
        result(FlutterError(
          code: "invalid_secret",
          message: "Wireless mode requires a non-empty shared secret (fail closed).",
          details: nil
        ))
        return
      }
      if enabled {
        WirelessKeychain.save(enabled: true, secret: secret)
        WirelessConfig.shared.configure(enabled: true, sharedSecret: secret)
      } else {
        WirelessKeychain.clear()
        WirelessConfig.shared.configure(enabled: false, sharedSecret: nil)
      }
      // Restart listeners so the new bind address (127.0.0.1 vs 0.0.0.0) takes effect immediately.
      stopGuidanceAudio()
      startGuidanceAudio()
      result(true)

    case "getWirelessStatus":
      let enabled = WirelessConfig.shared.enabled
      let hasSecret = !(WirelessConfig.shared.sharedSecret?.isEmpty ?? true)
      result([
        "enabled": enabled,
        "hasSecret": hasSecret,
        "bindHost": WirelessConfig.shared.bindHost,
      ])

    case "clearWireless":
      WirelessKeychain.clear()
      WirelessConfig.shared.configure(enabled: false, sharedSecret: nil)
      stopGuidanceAudio()
      startGuidanceAudio()
      result(true)

    case "shareLog":
      shareLog(result: result)

    case "sessionHeader":
      stateLock.lock()
      let json = sessionHeaderJson
      stateLock.unlock()
      result(json)

    case "permissionStatus":
      result([
        "granted": grantedPermissions(),
        "missing": missingPermissions(),
      ])

    case "requestPermissions":
      requestPermissions { [weak self] in
        result(self?.missingPermissions().isEmpty ?? false)
      }

    default:
      result(FlutterMethodNotImplemented)
    }
  }

  // MARK: - Permissions

  private func isCameraGranted() -> Bool {
    AVCaptureDevice.authorizationStatus(for: .video) == .authorized
  }

  private func isMicrophoneGranted() -> Bool {
    if #available(iOS 17.0, *) {
      return AVAudioApplication.shared.recordPermission == .granted
    }
    return AVAudioSession.sharedInstance().recordPermission == .granted
  }

  private func locationStatus() -> CLAuthorizationStatus {
    if let mgr = locationManager {
      return mgr.authorizationStatus
    }
    return CLLocationManager().authorizationStatus
  }

  private func isLocationGranted() -> Bool {
    let status = locationStatus()
    return status == .authorizedWhenInUse || status == .authorizedAlways
  }

  private func grantedPermissions() -> [String] {
    var out: [String] = []
    if isCameraGranted() { out.append("camera") }
    if isMicrophoneGranted() { out.append("microphone") }
    if isLocationGranted() { out.append("location") }
    return out
  }

  private func missingPermissions() -> [String] {
    var out: [String] = []
    if !isCameraGranted() { out.append("camera") }
    if !isMicrophoneGranted() { out.append("microphone") }
    if !isLocationGranted() { out.append("location") }
    return out
  }

  private func requestPermissions(completion: @escaping () -> Void) {
    let group = DispatchGroup()

    if !isCameraGranted() {
      group.enter()
      AVCaptureDevice.requestAccess(for: .video) { _ in group.leave() }
    }

    if !isMicrophoneGranted() {
      group.enter()
      if #available(iOS 17.0, *) {
        AVAudioApplication.requestRecordPermission { _ in group.leave() }
      } else {
        AVAudioSession.sharedInstance().requestRecordPermission { _ in group.leave() }
      }
    }

    let locStatus = locationStatus()
    if locStatus == .notDetermined {
      group.enter()
      DispatchQueue.main.async { [weak self] in
        guard let self else {
          group.leave()
          return
        }
        if self.locationManager == nil {
          let mgr = CLLocationManager()
          mgr.delegate = self
          self.locationManager = mgr
        }
        // Guard against already-determined race between check and main queue dispatch.
        if self.locationManager?.authorizationStatus != .notDetermined {
          group.leave()
          return
        }
        self.pendingLocationPermissionCallbacks.append { group.leave() }
        self.locationManager?.requestWhenInUseAuthorization()
      }
    }

    group.notify(queue: .main) {
      completion()
    }
  }

  func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
    if manager.authorizationStatus != .notDetermined {
      let cbs = pendingLocationPermissionCallbacks
      pendingLocationPermissionCallbacks.removeAll()
      cbs.forEach { $0() }
    }
  }

  // MARK: - Capture lifecycle

  private func updatePendingConfig(_ next: CaptureConfig) -> Bool {
    stateLock.lock()
    defer { stateLock.unlock() }
    if isRunning { return false }
    config = next
    return true
  }

  private func startCapture(config nextConfig: CaptureConfig) throws {
    stateLock.lock()
    if isRunning {
      stateLock.unlock()
      return
    }
    config = nextConfig
    isRunning = true
    let sid = UUID().uuidString
    sessionId = sid
    startedElapsedNs = ClockDomain.nowNs()
    warnings = []
    frameCounter = 0
    imuBatch.removeAll()
    imuSamplesEmitted = 0
    imuBatchesEmitted = 0
    cameraFramesEmitted = 0
    cameraBytesEmitted = 0
    gpsFixesEmitted = 0
    lastGpsAccuracyM = nil
    barometerEmitted = 0
    audioPacketsEmitted = 0
    deviceStateEmitted = 0
    packetsSent = 0
    bytesSent = 0
    droppedFrames = 0
    droppedAudio = 0
    droppedCritical = 0
    sessionHeaderSent = false
    logBytes = 0
    logPackets = 0
    logDropped = 0
    logPendingCount = 0
    intrinsicsAvailable = false
    intrinsicsDerived = true
    lastCameraError = nil
    lastAudioError = nil
    lastGpsError = nil
    actualOutputWidth = nextConfig.width
    actualOutputHeight = nextConfig.height
    stateLock.unlock()

    DispatchQueue.main.async {
      UIApplication.shared.isIdleTimerDisabled = true
    }

    do {
      startGuidanceAudio()
      audioPlaybackServer?.player.setRecordingActive(true)
      try openLocalLog(sessionId: sid)
      try startCamera(config: nextConfig)
      let headerPkt = buildSessionHeader(sessionId: sid, config: nextConfig, intrinsics: nil)
      stateLock.lock()
      sessionHeaderPacket = headerPkt
      stateLock.unlock()
      enqueuePacket(headerPkt)
      // Start TCP server AFTER the initial session header is built so connecting clients receive it immediately.
      startTcpServer()
      startImu(config: nextConfig)
      startLocation(config: nextConfig)
      startBarometer()
      startAudio(config: nextConfig)
      startDeviceState(config: nextConfig)
      registerInterruptionObservers()
    } catch {
      stopCapture()
      throw error
    }
  }

  func stopCapture() {
    stateLock.lock()
    if !isRunning && serverFd < 0 && logHandle == nil {
      stateLock.unlock()
      return
    }
    isRunning = false
    let srvFd = serverFd
    serverFd = -1
    let cliFd = clientFd
    clientFd = -1
    clientGeneration &+= 1
    let currentLog = logURL
    let fh = logHandle
    logHandle = nil
    logURL = nil
    if let currentLog { finalLogURL = currentLog }
    stateLock.unlock()

    removeInterruptionObservers()
    audioPlaybackServer?.player.setRecordingActive(false)
    DispatchQueue.main.async {
      UIApplication.shared.isIdleTimerDisabled = false
    }

    deviceStateTimer?.cancel()
    deviceStateTimer = nil
    imuFlushTimer?.cancel()
    imuFlushTimer = nil

    motionManager?.stopDeviceMotionUpdates()
    motionManager = nil
    altimeter?.stopRelativeAltitudeUpdates()
    altimeter = nil
    DispatchQueue.main.async { [weak self] in
      self?.locationManager?.stopUpdatingLocation()
    }
    audioEngine?.inputNode.removeTap(onBus: 0)
    audioEngine?.stop()
    audioEngine = nil

    captureSession?.stopRunning()
    captureSession = nil
    videoDevice = nil

    if srvFd >= 0 {
      shutdown(srvFd, SHUT_RDWR)
      close(srvFd)
    }
    if cliFd >= 0 {
      shutdown(cliFd, SHUT_RDWR)
    }

    writerCondition.lock()
    outboundQueue.removeAll()
    writerCondition.broadcast()
    writerCondition.unlock()

    // Wait briefly for server & writer threads so rapid restart won't see stale writerThreadActive.
    _ = serverDone.wait(timeout: .now() + .seconds(2))
    _ = writerDone.wait(timeout: .now() + .seconds(2))

    // Drain pending local .bin log writes before closing handle so tail IMU samples survive.
    logQueue.sync {
      try? fh?.synchronize()
      try? fh?.close()
    }
  }

  private func registerInterruptionObservers() {
    removeInterruptionObservers()
    let nc = NotificationCenter.default
    observers.append(nc.addObserver(forName: .AVCaptureSessionWasInterrupted, object: nil, queue: .main) { [weak self] note in
      let reason = (note.userInfo?[AVCaptureSessionInterruptionReasonKey] as? Int).map { String($0) } ?? "unknown"
      self?.recordCameraError("Camera interrupted (reason=\(reason))")
    })
    observers.append(nc.addObserver(forName: .AVCaptureSessionInterruptionEnded, object: nil, queue: .main) { [weak self] _ in
      self?.clearCameraError()
      self?.sessionControlQueue.async {
        self?.captureSession?.startRunning()
      }
    })
    observers.append(nc.addObserver(forName: .AVCaptureSessionRuntimeError, object: nil, queue: .main) { [weak self] note in
      let err = (note.userInfo?[AVCaptureSessionErrorKey] as? NSError)?.localizedDescription ?? "runtime error"
      self?.recordCameraError("Camera runtime error: \(err)")
    })
    observers.append(nc.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] note in
      guard let self, let typeVal = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
            let type = AVAudioSession.InterruptionType(rawValue: typeVal)
      else { return }
      if type == .began {
        self.recordAudioError("Audio session interrupted")
      } else if type == .ended {
        try? PosixSocket.ensureAudioSession(recordingActive: self.isSessionRunning())
        if let engine = self.audioEngine, !engine.isRunning {
          try? engine.start()
        }
        self.clearAudioError()
      }
    })
    observers.append(nc.addObserver(forName: AVAudioSession.routeChangeNotification, object: nil, queue: .main) { [weak self] _ in
      guard let self, self.isSessionRunning() else { return }
      try? PosixSocket.ensureAudioSession(recordingActive: true)
    })
  }

  private func removeInterruptionObservers() {
    let nc = NotificationCenter.default
    observers.forEach { nc.removeObserver($0) }
    observers.removeAll()
  }

  private func recordCameraError(_ msg: String) {
    stateLock.lock()
    lastCameraError = msg
    warnings.append(msg)
    stateLock.unlock()
  }

  private func clearCameraError() {
    stateLock.lock()
    lastCameraError = nil
    stateLock.unlock()
  }

  private func recordAudioError(_ msg: String) {
    stateLock.lock()
    lastAudioError = msg
    warnings.append(msg)
    stateLock.unlock()
  }

  private func clearAudioError() {
    stateLock.lock()
    lastAudioError = nil
    stateLock.unlock()
  }

  // MARK: - Local session log

  private func openLocalLog(sessionId: String) throws {
    let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first!
    let dir = docs.appendingPathComponent("sessions", isDirectory: true)
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    let fmt = DateFormatter()
    fmt.locale = Locale(identifier: "en_US_POSIX")
    fmt.dateFormat = "yyyyMMdd-HHmmss"
    let short = String(sessionId.prefix(8))
    let url = dir.appendingPathComponent("session-\(fmt.string(from: Date()))-\(short).bin")
    FileManager.default.createFile(atPath: url.path, contents: nil)
    let handle = try FileHandle(forWritingTo: url)
    stateLock.lock()
    logURL = url
    finalLogURL = url
    logHandle = handle
    stateLock.unlock()
  }

  private func shareLog(result: @escaping FlutterResult) {
    stateLock.lock()
    let url = logURL ?? finalLogURL
    stateLock.unlock()
    guard let fileURL = url, FileManager.default.fileExists(atPath: fileURL.path) else {
      result(FlutterError(code: "no_log", message: "No session log to export yet.", details: nil))
      return
    }
    DispatchQueue.main.async {
      let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
      let activeScene = scenes.first(where: { $0.activationState == .foregroundActive }) ?? scenes.first
      guard let root = activeScene?.windows.first(where: { $0.isKeyWindow })?.rootViewController
              ?? activeScene?.windows.first?.rootViewController
      else {
        result(FlutterError(code: "share_failed", message: "No active view controller.", details: nil))
        return
      }
      let activity = UIActivityViewController(activityItems: [fileURL], applicationActivities: nil)
      if let pop = activity.popoverPresentationController {
        pop.sourceView = root.view
        pop.sourceRect = CGRect(x: root.view.bounds.midX, y: root.view.bounds.midY, width: 1, height: 1)
        pop.permittedArrowDirections = []
      }
      root.present(activity, animated: true)
      result(fileURL.path)
    }
  }

  // MARK: - TCP Packet Server (:9000)

  private func startTcpServer() {
    writerCondition.lock()
    let startWriter = !writerThreadActive
    if startWriter {
      writerThreadActive = true
      writerDone.enter()
    }
    writerCondition.unlock()
    if startWriter {
      let writer = Thread { [weak self] in self?.writerLoop() }
      writer.name = "packet-tcp-writer"
      writer.start()
    }

    serverDone.enter()
    let t = Thread { [weak self] in self?.acceptLoop() }
    t.name = "packet-tcp-server"
    t.start()
  }

  private func acceptLoop() {
    defer { serverDone.leave() }
    while isSessionRunning() {
      let wirelessEnabled = WirelessConfig.shared.enabled
      let wirelessSecret = WirelessConfig.shared.sharedSecret
      if wirelessEnabled && (wirelessSecret?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ?? true) {
        NSLog("[SensorBridge] REFUSING wireless bind on 0.0.0.0 without shared secret; falling back to 127.0.0.1")
      }
      let host = (wirelessEnabled && wirelessSecret != nil) ? "0.0.0.0" : "127.0.0.1"
      let fd = PosixSocket.createListeningSocket(host: host, port: Self.sensorPort)
      if fd < 0 {
        NSLog("[SensorBridge] failed to bind %@:%d; retrying", host, Self.sensorPort)
        Thread.sleep(forTimeInterval: 0.5)
        continue
      }
      stateLock.lock()
      if !isRunning {
        stateLock.unlock()
        close(fd)
        return
      }
      serverFd = fd
      stateLock.unlock()
      NSLog("[SensorBridge] listening on %@:%d", host, Self.sensorPort)

      while isSessionRunning() {
        var clientAddr = sockaddr_storage()
        var addrLen = socklen_t(MemoryLayout<sockaddr_storage>.size)
        let cliFd = withUnsafeMutablePointer(to: &clientAddr) {
          $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
            accept(fd, $0, &addrLen)
          }
        }
        if cliFd < 0 {
          if errno == EINTR && isSessionRunning() { continue }
          break
        }
        PosixSocket.configureClient(fd: cliFd)

        if WirelessConfig.shared.enabled {
          guard let secret = WirelessConfig.shared.sharedSecret,
                !secret.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
          else {
            NSLog("[SensorBridge] rejecting wireless connection: secret missing (fail closed)")
            close(cliFd)
            continue
          }
          PosixSocket.setReceiveTimeout(fd: cliFd, timeoutMs: ConnectionAuthenticator.authTimeoutMs)
          let ok = ConnectionAuthenticator.authenticateServer(
            secret: secret,
            writeAll: { PosixSocket.writeAll(fd: cliFd, data: $0) },
            readExact: { PosixSocket.readExact(fd: cliFd, count: $0) }
          )
          PosixSocket.setReceiveTimeout(fd: cliFd, timeoutMs: 0)
          if !ok {
            NSLog("[SensorBridge] rejected unauthenticated wireless connection")
            close(cliFd)
            continue
          }
        }
        attachClient(fd: cliFd)
      }

      stateLock.lock()
      if serverFd == fd { serverFd = -1 }
      stateLock.unlock()
      close(fd)
    }
  }

  private func attachClient(fd: Int32) {
    stateLock.lock()
    let prev = clientFd
    clientFd = fd
    clientGeneration &+= 1
    connectCount += 1
    let headerPkt = sessionHeaderPacket
    sessionHeaderSent = false
    stateLock.unlock()

    if prev >= 0 {
      shutdown(prev, SHUT_RDWR)
    }

    writerCondition.lock()
    outboundQueue.removeAll()
    if let headerPkt {
      outboundQueue.append(QueuedPacket(type: headerPkt.type, encoded: headerPkt.encode()))
    }
    writerCondition.signal()
    writerCondition.unlock()
  }

  private func enqueuePacket(_ packet: Packet) {
    // Encode once and share the immutable Data between local log and socket lane.
    let wire = packet.encode()

    // Lane 1: bounded local .bin log (independent of socket pressure).
    stateLock.lock()
    let canLog = logHandle != nil && logPendingCount < maxLogPending
    if canLog {
      logPendingCount += 1
    } else if logHandle != nil {
      logDropped += 1
    }
    stateLock.unlock()

    if canLog {
      logQueue.async { [weak self] in
        guard let self else { return }
        self.stateLock.lock()
        let fh = self.logHandle
        self.stateLock.unlock()
        guard let fh else {
          self.stateLock.lock()
          self.logPendingCount = max(0, self.logPendingCount - 1)
          self.stateLock.unlock()
          return
        }
        do {
          try fh.write(contentsOf: wire)
          self.stateLock.lock()
          self.logBytes += Int64(wire.count)
          self.logPackets += 1
          self.logPendingCount = max(0, self.logPendingCount - 1)
          self.stateLock.unlock()
        } catch {
          self.stateLock.lock()
          self.logDropped += 1
          self.logPendingCount = max(0, self.logPendingCount - 1)
          self.stateLock.unlock()
        }
      }
    }

    // Lane 2: bounded TCP outbound queue with DropTier backpressure shedding.
    writerCondition.lock()
    stateLock.lock()
    let hasClient = clientFd >= 0
    stateLock.unlock()
    if !hasClient {
      writerCondition.unlock()
      return
    }
    if outboundQueue.count >= maxSocketQueue {
      let tier = DropTier.of(packet.type)
      if let dropIdx = outboundQueue.firstIndex(where: { DropTier.of($0.type) == .first }) {
        outboundQueue.remove(at: dropIdx)
        stateLock.lock()
        droppedFrames += 1
        stateLock.unlock()
      } else if tier == .first {
        stateLock.lock()
        droppedFrames += 1
        stateLock.unlock()
        writerCondition.unlock()
        return
      } else if let audioIdx = outboundQueue.firstIndex(where: { DropTier.of($0.type) == .lastResort }) {
        outboundQueue.remove(at: audioIdx)
        stateLock.lock()
        droppedAudio += 1
        stateLock.unlock()
      } else if tier == .lastResort {
        stateLock.lock()
        droppedAudio += 1
        stateLock.unlock()
        writerCondition.unlock()
        return
      } else {
        // Queue is completely full of .never packets; shed oldest non-header critical packet
        // (stay strictly bounded instead of growing unboundedly).
        if let oldestIdx = outboundQueue.firstIndex(where: { $0.type != .sessionHeader }) {
          outboundQueue.remove(at: oldestIdx)
        } else {
          stateLock.lock()
          droppedCritical += 1
          stateLock.unlock()
          writerCondition.unlock()
          return
        }
        stateLock.lock()
        droppedCritical += 1
        stateLock.unlock()
      }
    }
    outboundQueue.append(QueuedPacket(type: packet.type, encoded: wire))
    writerCondition.signal()
    writerCondition.unlock()
  }

  private func writerLoop() {
    defer {
      writerCondition.lock()
      writerThreadActive = false
      writerCondition.unlock()
      writerDone.leave()
    }
    while true {
      writerCondition.lock()
      while outboundQueue.isEmpty && isSessionRunning() {
        writerCondition.wait()
      }
      if !isSessionRunning() && outboundQueue.isEmpty {
        writerCondition.unlock()
        return
      }
      let pkt = outboundQueue.removeFirst()
      writerCondition.unlock()

      stateLock.lock()
      let fd = clientFd
      let gen = clientGeneration
      stateLock.unlock()
      if fd < 0 { continue }

      if PosixSocket.writeAll(fd: fd, data: pkt.encoded) {
        stateLock.lock()
        packetsSent += 1
        bytesSent += Int64(pkt.encoded.count)
        if pkt.type == .sessionHeader { sessionHeaderSent = true }
        stateLock.unlock()
      } else {
        stateLock.lock()
        if clientFd == fd && clientGeneration == gen {
          clientFd = -1
          disconnectCount += 1
          stateLock.unlock()
          close(fd)
        } else {
          stateLock.unlock()
        }
      }
    }
  }

  private func isSessionRunning() -> Bool {
    stateLock.lock()
    defer { stateLock.unlock() }
    return isRunning
  }

  // MARK: - Timestamp Conversion Helpers

  /// Converts a `mach_absolute_time` (seconds) sample timestamp to `mach_continuous_time` ns.
  private static func hostTimeSecondsToContinuousNs(_ hostTimeSec: Double) -> UInt64 {
    let nowUp = Double(ClockDomain.uptimeNs())
    let nowCont = Double(ClockDomain.nowNs())
    let sampleUp = hostTimeSec * 1e9
    let delta = nowUp - sampleUp
    if delta >= 0 && delta <= nowCont {
      return UInt64(nowCont - delta)
    }
    return ClockDomain.nowNs()
  }

  private static func machTicksToContinuousNs(_ machTicks: UInt64) -> UInt64 {
    var info = mach_timebase_info_data_t()
    mach_timebase_info(&info)
    let numer = UInt64(info.numer)
    let denom = UInt64(info.denom)
    let sampleUpNs: UInt64
    if denom == 0 {
      sampleUpNs = machTicks
    } else {
      let (hi, lo) = machTicks.multipliedFullWidth(by: numer)
      sampleUpNs = denom == 1 ? lo : (hi == 0 ? lo / denom : (machTicks / denom) * numer)
    }
    let nowUp = ClockDomain.uptimeNs()
    let nowCont = ClockDomain.nowNs()
    if nowUp >= sampleUpNs {
      let delta = nowUp - sampleUpNs
      return nowCont >= delta ? nowCont - delta : nowCont
    }
    return nowCont
  }

  // MARK: - Camera capture

  private func startCamera(config: CaptureConfig) throws {
    let session = AVCaptureSession()
    session.beginConfiguration()
    session.sessionPreset = selectPreset(width: config.width, height: config.height)

    guard let device = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .back)
      ?? AVCaptureDevice.default(for: .video)
    else {
      throw NSError(domain: "SensorBridge", code: 1, userInfo: [NSLocalizedDescriptionKey: "No camera available"])
    }

    let input = try AVCaptureDeviceInput(device: device)
    guard session.canAddInput(input) else {
      throw NSError(domain: "SensorBridge", code: 2, userInfo: [NSLocalizedDescriptionKey: "Cannot attach camera input"])
    }
    session.addInput(input)

    let output = AVCaptureVideoDataOutput()
    output.alwaysDiscardsLateVideoFrames = true
    output.videoSettings = [
      kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarFullRange,
    ]
    output.setSampleBufferDelegate(self, queue: captureQueue)
    guard session.canAddOutput(output) else {
      throw NSError(domain: "SensorBridge", code: 3, userInfo: [NSLocalizedDescriptionKey: "Cannot attach video output"])
    }
    session.addOutput(output)

    if let connection = output.connection(with: .video), connection.isCameraIntrinsicMatrixDeliverySupported {
      connection.isCameraIntrinsicMatrixDeliveryEnabled = true
    }

    try device.lockForConfiguration()
    let minExpNs = Int64(max(1000.0, CMTimeGetSeconds(device.activeFormat.minExposureDuration) * 1e9))
    let maxExpNs = Int64(max(Double(minExpNs), CMTimeGetSeconds(device.activeFormat.maxExposureDuration) * 1e9))
    let minIso = Int(device.activeFormat.minISO)
    let maxIso = Int(max(device.activeFormat.minISO, device.activeFormat.maxISO))
    let clampedFps = max(15, min(60, config.targetFps))
    let fpsDuration = CMTime(value: 1, timescale: CMTimeScale(clampedFps))
    if device.activeFormat.videoSupportedFrameRateRanges.contains(where: {
      $0.minFrameRate <= Double(clampedFps) && Double(clampedFps) <= $0.maxFrameRate
    }) {
      device.activeVideoMinFrameDuration = fpsDuration
      device.activeVideoMaxFrameDuration = fpsDuration
    }
    device.unlockForConfiguration()

    let dims = CMVideoFormatDescriptionGetDimensions(device.activeFormat.formatDescription)
    session.commitConfiguration()

    stateLock.lock()
    cameraId = device.uniqueID
    cameraFacing = device.position == .front ? "front" : "back"
    videoDevice = device
    captureSession = session
    exposureMinNs = minExpNs
    exposureMaxNs = maxExpNs
    isoMin = minIso
    isoMax = maxIso
    // Report the ACTUAL active preset output dimensions (e.g. 640x480 when 320x240 falls back to .vga640x480).
    actualOutputWidth = Int(dims.width)
    actualOutputHeight = Int(dims.height)
    if actualOutputWidth != config.width || actualOutputHeight != config.height {
      warnings.append("Requested \(config.width)x\(config.height); iOS AVCapture preset emits \(actualOutputWidth)x\(actualOutputHeight)")
    }
    stateLock.unlock()

    updateExposure(lock: config.aeLock, exposureTimeNs: config.exposureTimeNs, iso: config.sensitivityIso)
    session.startRunning()
  }

  private func selectPreset(width: Int, height: Int) -> AVCaptureSession.Preset {
    switch (width, height) {
    case (320, 240), (640, 480): return .vga640x480
    case (1280, 720): return .hd1280x720
    case (1920, 1080): return .hd1920x1080
    default: return .vga640x480
    }
  }

  private func updateExposure(lock: Bool, exposureTimeNs: Int64, iso: Int) {
    stateLock.lock()
    config.aeLock = lock
    config.exposureTimeNs = exposureTimeNs
    config.sensitivityIso = iso
    guard let device = videoDevice else {
      stateLock.unlock()
      return
    }
    stateLock.unlock()

    do {
      try device.lockForConfiguration()
      if lock && device.isExposureModeSupported(.custom) {
        let sec = Double(exposureTimeNs) / 1e9
        let clampedSec = max(
          CMTimeGetSeconds(device.activeFormat.minExposureDuration),
          min(CMTimeGetSeconds(device.activeFormat.maxExposureDuration), sec)
        )
        let clampedIso = max(device.activeFormat.minISO, min(device.activeFormat.maxISO, Float(iso)))
        device.setExposureModeCustom(
          duration: CMTime(seconds: clampedSec, preferredTimescale: 1_000_000_000),
          iso: clampedIso
        )
      } else if device.isExposureModeSupported(.continuousAutoExposure) {
        device.exposureMode = .continuousAutoExposure
      }
      device.unlockForConfiguration()
    } catch {
      NSLog("[SensorBridge] exposure update failed: %@", error.localizedDescription)
    }
  }

  private static func aeStateName(_ device: AVCaptureDevice?) -> String {
    guard let device else { return "UNKNOWN" }
    if device.isAdjustingExposure { return "SEARCHING" }
    switch device.exposureMode {
    case .locked, .custom: return "LOCKED"
    case .autoExpose, .continuousAutoExposure: return "CONVERGED"
    @unknown default: return "UNKNOWN"
    }
  }

  private static func afStateName(_ device: AVCaptureDevice?) -> String {
    guard let device else { return "UNKNOWN" }
    if device.isAdjustingFocus { return "ACTIVE_SCAN" }
    switch device.focusMode {
    case .locked: return "FOCUSED_LOCKED"
    case .autoFocus, .continuousAutoFocus: return "PASSIVE_FOCUSED"
    @unknown default: return "UNKNOWN"
    }
  }

  func captureOutput(
    _ output: AVCaptureOutput,
    didOutput sampleBuffer: CMSampleBuffer,
    from connection: AVCaptureConnection
  ) {
    guard isSessionRunning(), let pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }

    // Hardware presentation timestamp anchored to mach_continuous_time.
    let pts = CMSampleBufferGetPresentationTimeStamp(sampleBuffer)
    let tsNs: UInt64 = pts.isValid && pts.isNumeric
      ? Self.hostTimeSecondsToContinuousNs(CMTimeGetSeconds(pts))
      : ClockDomain.nowNs()

    let width = CVPixelBufferGetWidth(pixelBuffer)
    let height = CVPixelBufferGetHeight(pixelBuffer)

    stateLock.lock()
    actualOutputWidth = width
    actualOutputHeight = height
    let needIntrinsics = !intrinsicsAvailable
    stateLock.unlock()

    // Adopt calibrated intrinsics from the first frame that delivers them (safe unaligned copy).
    if needIntrinsics {
      if let matrixData = CMGetAttachment(
        sampleBuffer,
        key: kCMSampleBufferAttachmentKey_CameraIntrinsicMatrix,
        attachmentModeOut: nil
      ) as? Data, matrixData.count >= MemoryLayout<matrix_float3x3>.size {
        var matrix = matrix_float3x3()
        _ = withUnsafeMutableBytes(of: &matrix) { dst in
          matrixData.copyBytes(to: dst, count: MemoryLayout<matrix_float3x3>.size)
        }
        stateLock.lock()
        let sid = sessionId ?? UUID().uuidString
        let cfg = config
        intrinsicsAvailable = true
        intrinsicsDerived = false
        let updated = buildSessionHeader(
          sessionId: sid,
          config: cfg,
          intrinsics: (
            fx: Double(matrix.columns.0.x),
            fy: Double(matrix.columns.1.y),
            cx: Double(matrix.columns.2.x),
            cy: Double(matrix.columns.2.y),
            derived: false,
            source: "LENS_INTRINSIC_CALIBRATION"
          )
        )
        sessionHeaderPacket = updated
        stateLock.unlock()
        enqueuePacket(updated)
      }
    }

    stateLock.lock()
    let cfg = config
    frameCounter += 1
    let frameNum = frameCounter
    let device = videoDevice
    stateLock.unlock()

    let payload: Data?
    let formatName: String
    if cfg.useJpeg {
      formatName = "JPEG"
      let ciImage = CIImage(cvPixelBuffer: pixelBuffer)
      let colorSpace = CGColorSpaceCreateDeviceRGB()
      let quality = max(0.1, min(1.0, Double(cfg.jpegQuality) / 100.0))
      if let rawJpeg = ciContext.jpegRepresentation(
        of: ciImage,
        colorSpace: colorSpace,
        options: [kCGImageDestinationLossyCompressionQuality as CIImageRepresentationOption: quality]
      ) {
        payload = cfg.stripJpegMetadata ? WireEncoders.jpegStripAppSegments(rawJpeg) : rawJpeg
      } else {
        payload = nil
      }
    } else {
      formatName = "I420"
      payload = packNV12ToI420(pixelBuffer)
    }

    guard let frameBytes = payload, !frameBytes.isEmpty else { return }

    let exif = CMGetAttachment(sampleBuffer, key: kCGImagePropertyExifDictionary, attachmentModeOut: nil) as? [String: Any]
    let exposureNs = (exif?[kCGImagePropertyExifExposureTime as String] as? Double).map { Int64($0 * 1e9) }
      ?? device.map { Int64(CMTimeGetSeconds($0.exposureDuration) * 1e9) }
    let isoVal = (exif?[kCGImagePropertyExifISOSpeedRatings as String] as? [Int])?.first
      ?? device.map { Int($0.iso) }
    let fNumber = (exif?[kCGImagePropertyExifFNumber as String] as? Double)
      ?? device.map { Double($0.lensAperture) }
    let focalMm = exif?[kCGImagePropertyExifFocalLength as String] as? Double
    let duration = CMSampleBufferGetDuration(sampleBuffer)
    let frameDurNs: Int64? = duration.isValid && duration.isNumeric && CMTimeGetSeconds(duration) > 0
      ? Int64(CMTimeGetSeconds(duration) * 1e9)
      : device.map { Int64(CMTimeGetSeconds($0.activeVideoMinFrameDuration) * 1e9) }

    let meta: [String: Any?] = [
      "timestamp_ns": tsNs,
      "frame_number": frameNum,
      "exposure_ns": exposureNs,
      "iso": isoVal,
      "frame_duration_ns": frameDurNs,
      "rolling_shutter_skew_ns": nil,
      "focal_length_mm": focalMm,
      "aperture": fNumber,
      "focus_distance": device.map { Double($0.lensPosition) },
      "ae_state": Self.aeStateName(device),
      "af_state": Self.afStateName(device),
      "ae_locked": device.map { $0.exposureMode == .locked || $0.exposureMode == .custom } ?? cfg.aeLock,
      "format": formatName,
      "width": width,
      "height": height,
      "payload_bytes": frameBytes.count,
    ]
    if let metaJson = try? JSONSerialization.data(withJSONObject: meta.mapValues { $0 ?? NSNull() }) {
      enqueuePacket(Packet(type: .frameMetadata, timestampNs: tsNs, payload: metaJson))
    }
    enqueuePacket(Packet(type: .cameraFrame, timestampNs: tsNs, payload: frameBytes))

    stateLock.lock()
    cameraFramesEmitted += 1
    cameraBytesEmitted += Int64(frameBytes.count)
    stateLock.unlock()
  }

  private func packNV12ToI420(_ pixelBuffer: CVPixelBuffer) -> Data? {
    CVPixelBufferLockBaseAddress(pixelBuffer, .readOnly)
    defer { CVPixelBufferUnlockBaseAddress(pixelBuffer, .readOnly) }

    guard CVPixelBufferGetPlaneCount(pixelBuffer) >= 2,
          let yBase = CVPixelBufferGetBaseAddressOfPlane(pixelBuffer, 0),
          let uvBase = CVPixelBufferGetBaseAddressOfPlane(pixelBuffer, 1)
    else { return nil }

    let w = CVPixelBufferGetWidth(pixelBuffer)
    let h = CVPixelBufferGetHeight(pixelBuffer)
    let yStride = CVPixelBufferGetBytesPerRowOfPlane(pixelBuffer, 0)
    let uvStride = CVPixelBufferGetBytesPerRowOfPlane(pixelBuffer, 1)
    let cw = w / 2
    let ch = h / 2

    var out = Data(count: w * h + 2 * cw * ch)
    out.withUnsafeMutableBytes { rawOut in
      guard let dst = rawOut.bindMemory(to: UInt8.self).baseAddress else { return }
      let ySrc = yBase.assumingMemoryBound(to: UInt8.self)
      for row in 0..<h {
        memcpy(dst.advanced(by: row * w), ySrc.advanced(by: row * yStride), w)
      }
      let uvSrc = uvBase.assumingMemoryBound(to: UInt8.self)
      let uDst = dst.advanced(by: w * h)
      let vDst = uDst.advanced(by: cw * ch)
      for row in 0..<ch {
        let srcRow = uvSrc.advanced(by: row * uvStride)
        let uRow = uDst.advanced(by: row * cw)
        let vRow = vDst.advanced(by: row * cw)
        for col in 0..<cw {
          uRow[col] = srcRow[col * 2]
          vRow[col] = srcRow[col * 2 + 1]
        }
      }
    }
    return out
  }

  // MARK: - IMU, GPS, Barometer, Audio, DeviceState

  private func startImu(config: CaptureConfig) {
    let mgr = CMMotionManager()
    motionManager = mgr
    guard mgr.isDeviceMotionAvailable else {
      stateLock.lock()
      warnings.append("CoreMotion deviceMotion unavailable on this device")
      stateLock.unlock()
      return
    }
    // Note: CoreMotion deviceMotion caps hardware delivery at 100 Hz on iOS.
    let hz = max(50, min(100, max(config.gyroHz, config.accelHz)))
    mgr.deviceMotionUpdateInterval = 1.0 / Double(hz)
    let gravity = 9.80665

    mgr.startDeviceMotionUpdates(using: .xArbitraryCorrectedZVertical, to: imuQueue) { [weak self] dm, _ in
      guard let self, let dm, self.isSessionRunning() else { return }
      let ts = Self.hostTimeSecondsToContinuousNs(dm.timestamp)
      let r = dm.rotationRate
      let a = dm.userAcceleration
      let g = dm.gravity
      let q = dm.attitude.quaternion

      var flushSamples: [ImuSample]?
      self.stateLock.lock()
      self.imuBatch.append(ImuSample(
        sensorId: ImuSample.gyroId,
        timestampNs: ts,
        x: Float(r.x), y: Float(r.y), z: Float(r.z)
      ))
      // Negate CoreMotion (gravity + userAcceleration) to match Android TYPE_ACCELEROMETER specific force
      // (device face-up resting on a table reads ~+9.81 m/s^2 on +Z).
      self.imuBatch.append(ImuSample(
        sensorId: ImuSample.accelId,
        timestampNs: ts,
        x: Float(-(a.x + g.x) * gravity),
        y: Float(-(a.y + g.y) * gravity),
        z: Float(-(a.z + g.z) * gravity)
      ))
      self.imuBatch.append(ImuSample(
        sensorId: ImuSample.rotationVectorId,
        timestampNs: ts,
        x: Float(q.x), y: Float(q.y), z: Float(q.z), w: Float(q.w)
      ))
      if self.imuBatch.count >= self.config.imuBatchSamples {
        flushSamples = self.imuBatch
        self.imuBatch.removeAll(keepingCapacity: true)
      }
      self.stateLock.unlock()

      if let batch = flushSamples {
        self.emitImuBatch(batch)
      }
    }

    let timer = DispatchSource.makeTimerSource(queue: packetQueue)
    let intervalMs = max(20, config.imuBatchIntervalMs)
    timer.schedule(deadline: .now() + .milliseconds(intervalMs), repeating: .milliseconds(intervalMs))
    timer.setEventHandler { [weak self] in
      guard let self, self.isSessionRunning() else { return }
      self.stateLock.lock()
      let batch = self.imuBatch.isEmpty ? nil : self.imuBatch
      if batch != nil { self.imuBatch.removeAll(keepingCapacity: true) }
      self.stateLock.unlock()
      if let batch { self.emitImuBatch(batch) }
    }
    timer.resume()
    imuFlushTimer = timer
  }

  private func emitImuBatch(_ samples: [ImuSample]) {
    let payload = WireEncoders.imuBatch(samples)
    enqueuePacket(Packet(type: .imuBatch, timestampNs: ClockDomain.nowNs(), payload: payload))
    stateLock.lock()
    imuSamplesEmitted += Int64(samples.count)
    imuBatchesEmitted += 1
    stateLock.unlock()
  }

  private func startLocation(config: CaptureConfig) {
    DispatchQueue.main.async { [weak self] in
      guard let self else { return }
      let mgr = self.locationManager ?? CLLocationManager()
      mgr.delegate = self
      mgr.desiredAccuracy = kCLLocationAccuracyBestForNavigation
      mgr.distanceFilter = kCLDistanceFilterNone
      mgr.allowsBackgroundLocationUpdates = true
      mgr.pausesLocationUpdatesAutomatically = false
      self.locationManager = mgr
      mgr.startUpdatingLocation()
    }
  }

  func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
    stateLock.lock()
    lastGpsError = error.localizedDescription
    stateLock.unlock()
  }

  func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
    guard isSessionRunning() else { return }
    let nowCont = ClockDomain.nowNs()
    for loc in locations {
      let ageSec = max(0.0, min(60.0, -loc.timestamp.timeIntervalSinceNow))
      let ageNs = UInt64(ageSec * 1e9)
      let ts = nowCont > ageNs ? nowCont - ageNs : nowCont

      let alt: Double? = loc.verticalAccuracy >= 0 ? loc.altitude : nil
      let acc: Float? = loc.horizontalAccuracy >= 0 ? Float(loc.horizontalAccuracy) : nil
      let bearing: Float? = loc.course >= 0 ? Float(loc.course) : nil
      let speed: Float? = loc.speed >= 0 ? Float(loc.speed) : nil

      let payload = WireEncoders.gpsFix(
        latitudeDeg: loc.coordinate.latitude,
        longitudeDeg: loc.coordinate.longitude,
        altitudeM: alt,
        accuracyM: acc,
        bearingDeg: bearing,
        speedMps: speed
      )
      enqueuePacket(Packet(type: .gpsFix, timestampNs: ts, payload: payload))
      stateLock.lock()
      gpsFixesEmitted += 1
      lastGpsAccuracyM = loc.horizontalAccuracy >= 0 ? loc.horizontalAccuracy : nil
      lastGpsError = nil
      stateLock.unlock()
    }
  }

  private func startBarometer() {
    guard CMAltimeter.isRelativeAltitudeAvailable() else { return }
    let alt = CMAltimeter()
    altimeter = alt
    alt.startRelativeAltitudeUpdates(to: imuQueue) { [weak self] data, _ in
      guard let self, let data, self.isSessionRunning() else { return }
      let ts = Self.hostTimeSecondsToContinuousNs(data.timestamp)
      let hpa = Float(data.pressure.doubleValue * 10.0) // kPa -> hPa
      let payload = WireEncoders.barometer(pressureHpa: hpa)
      self.enqueuePacket(Packet(type: .barometer, timestampNs: ts, payload: payload))
      self.stateLock.lock()
      self.barometerEmitted += 1
      self.stateLock.unlock()
    }
  }

  private func startAudio(config: CaptureConfig) {
    do {
      try PosixSocket.ensureAudioSession(recordingActive: true)

      let engine = AVAudioEngine()
      let inputNode = engine.inputNode
      let inputFormat = inputNode.outputFormat(forBus: 0)
      guard let targetFormat = AVAudioFormat(
        commonFormat: .pcmFormatInt16,
        sampleRate: Double(config.audioSampleRate),
        channels: 1,
        interleaved: true
      ), let converter = AVAudioConverter(from: inputFormat, to: targetFormat) else {
        recordAudioError("Unable to initialize 16kHz mono PCM audio converter")
        return
      }

      let chunkSamples = max(1, (config.audioSampleRate * config.audioPacketMs) / 1000)
      let chunkBytes = chunkSamples * MemoryLayout<Int16>.size
      let packetDurationNs = UInt64(config.audioPacketMs) * 1_000_000
      var pendingBytes = Data()
      var nextChunkAnchorNs: UInt64?

      inputNode.installTap(onBus: 0, bufferSize: 1024, format: inputFormat) { [weak self] buffer, when in
        guard let self, self.isSessionRunning() else { return }
        let ratio = targetFormat.sampleRate / max(1.0, inputFormat.sampleRate)
        let outCapacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio + 64)
        guard let outBuf = AVAudioPCMBuffer(pcmFormat: targetFormat, frameCapacity: outCapacity) else { return }

        var error: NSError?
        var provided = false
        converter.convert(to: outBuf, error: &error) { _, status in
          if provided {
            status.pointee = .noDataNow
            return nil
          }
          provided = true
          status.pointee = .haveData
          return buffer
        }
        guard error == nil, outBuf.frameLength > 0, let int16Ptr = outBuf.int16ChannelData?[0] else { return }
        let byteCount = Int(outBuf.frameLength) * MemoryLayout<Int16>.size
        pendingBytes.append(Data(bytes: int16Ptr, count: byteCount))

        let anchorOk = when.isHostTimeValid
        let tapStartNs: UInt64 = anchorOk
          ? Self.machTicksToContinuousNs(when.hostTime)
          : {
              let now = ClockDomain.nowNs()
              let durNs = UInt64(Double(buffer.frameLength) / max(1.0, inputFormat.sampleRate) * 1e9)
              return now > durNs ? now - durNs : now
            }()
        if nextChunkAnchorNs == nil || !anchorOk {
          nextChunkAnchorNs = tapStartNs
        }
        self.stateLock.lock()
        self.audioClockAnchorOk = anchorOk
        self.stateLock.unlock()

        while pendingBytes.count >= chunkBytes {
          let chunk = pendingBytes.prefix(chunkBytes)
          pendingBytes.removeFirst(chunkBytes)
          let ts = nextChunkAnchorNs ?? tapStartNs
          nextChunkAnchorNs = ts + packetDurationNs
          self.enqueuePacket(Packet(type: .audio, timestampNs: ts, payload: Data(chunk)))
          self.stateLock.lock()
          self.audioPacketsEmitted += 1
          self.stateLock.unlock()
        }
      }

      engine.prepare()
      try engine.start()
      audioEngine = engine
    } catch {
      recordAudioError("Audio capture failed: \(error.localizedDescription)")
    }
  }

  private func startDeviceState(config: CaptureConfig) {
    DispatchQueue.main.async {
      UIDevice.current.isBatteryMonitoringEnabled = true
    }
    let timer = DispatchSource.makeTimerSource(queue: packetQueue)
    let intervalMs = max(1000, config.deviceStateIntervalMs)
    timer.schedule(deadline: .now(), repeating: .milliseconds(intervalMs))
    timer.setEventHandler { [weak self] in
      self?.emitDeviceState()
    }
    timer.resume()
    deviceStateTimer = timer
  }

  private func emitDeviceState() {
    guard isSessionRunning() else { return }
    DispatchQueue.main.async { [weak self] in
      guard let self, self.isSessionRunning() else { return }
      let level = UIDevice.current.batteryLevel
      let batteryPct: Int = level >= 0 ? Int((level * 100.0).rounded()) : 0
      // Map Apple's thermalState onto Android PowerManager scale so Rust's >=3 (SEVERE/85C)
      // throttle fires on `.serious` rather than only `.critical`.
      let thermal: UInt8
      let thermalName: String
      switch ProcessInfo.processInfo.thermalState {
      case .nominal: thermal = 0; thermalName = "NONE"
      case .fair: thermal = 1; thermalName = "LIGHT"
      case .serious: thermal = 3; thermalName = "SEVERE"
      case .critical: thermal = 4; thermalName = "CRITICAL"
      @unknown default: thermal = 0; thermalName = "NONE"
      }
      let payload = WireEncoders.deviceState(batteryPct: batteryPct, thermalStatus: thermal, cpuTempC: .nan)
      self.enqueuePacket(Packet(type: .deviceState, timestampNs: ClockDomain.nowNs(), payload: payload))
      self.stateLock.lock()
      self.lastBatteryPct = level >= 0 ? batteryPct : nil
      self.lastThermalStatus = Int(thermal)
      self.lastThermalName = thermalName
      self.deviceStateEmitted += 1
      self.stateLock.unlock()
    }
  }

  // MARK: - Session header & status (canonical v1 schema matching SessionHeaderBuilder.kt)

  private func buildSessionHeader(
    sessionId: String,
    config: CaptureConfig,
    intrinsics: (fx: Double, fy: Double, cx: Double, cy: Double, derived: Bool, source: String)?
  ) -> Packet {
    let nowMs = Int64(Date().timeIntervalSince1970 * 1000.0)
    let nowNs = ClockDomain.nowNs()
    let iso = ISO8601DateFormatter().string(from: Date())
    let device = UIDevice.current
    let appVersion = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "1.0.0"
    let appBuild = Bundle.main.infoDictionary?["CFBundleVersion"] as? String ?? "1"
    let outW = actualOutputWidth > 0 ? actualOutputWidth : config.width
    let outH = actualOutputHeight > 0 ? actualOutputHeight : config.height

    let resolvedIntrinsics: (fx: Double, fy: Double, cx: Double, cy: Double, derived: Bool, source: String)?
    if let intrinsics {
      resolvedIntrinsics = intrinsics
    } else if let cam = videoDevice {
      let fovDeg = Double(cam.activeFormat.videoFieldOfView)
      if fovDeg > 0 && fovDeg < 180 {
        let halfRad = (fovDeg * .pi / 180.0) / 2.0
        let fx = (Double(outW) / 2.0) / tan(halfRad)
        resolvedIntrinsics = (fx: fx, fy: fx, cx: Double(outW) / 2.0, cy: Double(outH) / 2.0,
                              derived: true, source: "AVCAPTURE_FOV_ESTIMATE")
      } else {
        resolvedIntrinsics = nil
      }
    } else {
      resolvedIntrinsics = nil
    }

    let intrDict: [String: Any]
    let intrOutDict: [String: Any]
    if let i = resolvedIntrinsics {
      intrDict = [
        "fx": i.fx,
        "fy": i.fy,
        "cx": i.cx,
        "cy": i.cy,
        "skew": 0.0,
        "derived": i.derived,
        "source": i.source,
        "reference_frame": "output",
      ]
      intrOutDict = [
        "valid": true,
        "fx": i.fx,
        "fy": i.fy,
        "cx": i.cx,
        "cy": i.cy,
        "skew": 0.0,
        "width": outW,
        "height": outH,
        "scale": ["x": 1.0, "y": 1.0],
        "crop_from_reference": ["x": 0, "y": 0, "width": outW, "height": outH],
        "aspect_match": true,
        "derived": i.derived,
        "source": i.source,
        "reference_frame": "output",
      ]
    } else {
      intrDict = [
        "fx": NSNull(),
        "fy": NSNull(),
        "cx": NSNull(),
        "cy": NSNull(),
        "skew": NSNull(),
        "derived": true,
        "source": "unavailable",
        "reference_frame": "output",
      ]
      intrOutDict = [
        "valid": false,
        "fx": NSNull(),
        "fy": NSNull(),
        "cx": NSNull(),
        "cy": NSNull(),
        "skew": NSNull(),
        "width": outW,
        "height": outH,
        "scale": NSNull(),
        "crop_from_reference": NSNull(),
        "aspect_match": false,
        "derived": true,
        "source": "unavailable",
        "reference_frame": "output",
      ]
    }

    let sensorsDict: [String: Any] = [
      "gyro": ["available": motionManager?.isDeviceMotionAvailable ?? false, "requested_hz": min(100, config.gyroHz)],
      "accel": ["available": motionManager?.isDeviceMotionAvailable ?? false, "requested_hz": min(100, config.accelHz)],
      "rotation_vector": ["available": motionManager?.isDeviceMotionAvailable ?? false, "requested_hz": min(100, config.rotationVectorHz)],
      "barometer": ["available": CMAltimeter.isRelativeAltitudeAvailable(), "requested_hz": config.barometerHz],
    ]

    let root: [String: Any] = [
      "protocol": [
        "version": 1,
        "endian": "little",
        "packet_header_bytes": Packet.headerBytes,
        "timestamp_domain": "mach_continuous_time_ns",
      ],
      "session": [
        "id": sessionId,
        "session_id": sessionId,
        "wall_clock_utc_ms": nowMs,
        "wall_clock_utc_iso": iso,
        "elapsed_realtime_ns": nowNs,
        "timezone": TimeZone.current.identifier,
      ],
      "device": [
        "platform": "ios",
        "manufacturer": "Apple",
        "model": device.model,
        "os_version": device.systemVersion,
        "android_release": NSNull(),
        "sdk_int": NSNull(),
        "device": device.name,
        "hardware": "apple",
        "package": Bundle.main.bundleIdentifier ?? "com.blindnav.blindSensorBridge",
        "app_version": appVersion,
        "app_build": appBuild,
      ],
      "clock": [
        "camera_timestamp_source": "CM_HOST_TIME_TO_CONTINUOUS",
        "sensor_timestamp_domain": "mach_continuous_time_ns",
        "camera_matches_sensors": true,
        "realtime_minus_uptime_ns": ClockDomain.realtimeMinusUptimeNs(),
      ],
      "camera": [
        "id": cameraId ?? "unknown",
        "lens_facing": cameraFacing,
        "sensor_orientation": 90,
        "hardware_level": "AVCAPTURE",
        "active_array_size": ["width": outW, "height": outH],
        "pre_correction_active_array_size": NSNull(),
        "pixel_array_size": ["width": outW, "height": outH],
        "physical_size_mm": NSNull(),
        "available_focal_lengths_mm": NSNull(),
        "configured_output": [
          "width": outW,
          "height": outH,
          "target_fps": config.targetFps,
          "format": config.outputFormat,
        ],
      ],
      "intrinsics": intrDict,
      "intrinsics_output": intrOutDict,
      "distortion": NSNull(),
      "sensors": sensorsDict,
      "warnings": warnings,
    ]

    let data = (try? JSONSerialization.data(withJSONObject: root)) ?? Data("{}".utf8)
    sessionHeaderJson = String(data: data, encoding: .utf8)
    return Packet(type: .sessionHeader, timestampNs: nowNs, payload: data)
  }

  func statusDictionary() -> [String: Any?] {
    writerCondition.lock()
    let qDepth = outboundQueue.count
    writerCondition.unlock()

    stateLock.lock()
    defer { stateLock.unlock() }

    let elapsedMs: Int64 = (isRunning && startedElapsedNs > 0)
      ? Int64((ClockDomain.nowNs() - startedElapsedNs) / 1_000_000)
      : 0
    let audioRunning = audioPlaybackServer?.isRunning ?? false
    let cameraMap: [String: Any?] = isRunning || cameraFramesEmitted > 0 ? [
      "frames": cameraFramesEmitted,
      "bytes": cameraBytesEmitted,
      "width": actualOutputWidth,
      "height": actualOutputHeight,
      "format": config.outputFormat,
      "alive": cameraFramesEmitted > 0 && lastCameraError == nil,
      "error": lastCameraError,
      "exposureMinNs": exposureMinNs,
      "exposureMaxNs": exposureMaxNs,
      "isoMin": isoMin,
      "isoMax": isoMax,
    ] : [:]
    let imuMap: [String: Any] = imuSamplesEmitted > 0 ? [
      "samples": imuSamplesEmitted,
      "batches": imuBatchesEmitted,
      "barometer": barometerEmitted,
    ] : [:]
    let gpsMap: [String: Any?] = gpsFixesEmitted > 0 || lastGpsError != nil ? [
      "fixes": gpsFixesEmitted,
      "accuracyM": lastGpsAccuracyM,
      "error": lastGpsError,
    ] : [:]
    let audioMap: [String: Any?] = audioPacketsEmitted > 0 || lastAudioError != nil ? [
      "packets": audioPacketsEmitted,
      "audioClock": audioClockAnchorOk,
      "error": lastAudioError,
    ] : [:]
    var deviceStateMap: [String: Any] = [:]
    if let bat = lastBatteryPct { deviceStateMap["batteryPct"] = bat }
    if let th = lastThermalStatus {
      deviceStateMap["thermalStatus"] = th
      deviceStateMap["thermalName"] = lastThermalName
    }
    if deviceStateEmitted > 0 { deviceStateMap["emitted"] = deviceStateEmitted }

    return [
      "running": isRunning,
      "port": Int(Self.sensorPort),
      "sessionId": sessionId ?? "",
      "elapsedMs": elapsedMs,
      "config": config.toDict(),

      "cameraId": cameraId,
      "headerBuilt": sessionHeaderPacket != nil,
      "headerSent": sessionHeaderSent,
      "headerBytes": sessionHeaderPacket?.payload.count ?? 0,
      "intrinsicsAvailable": intrinsicsAvailable,
      "intrinsicsDerived": intrinsicsDerived,
      "timestampSourceRealtime": true,
      "timestampSource": "CM_HOST_TIME_TO_CONTINUOUS",
      "warnings": warnings,

      "guidanceAudioRunning": audioRunning,
      "guidanceAudioPort": Int(Self.audioPort),

      "clientConnected": clientFd >= 0,
      "connectCount": connectCount,
      "disconnectCount": disconnectCount,
      "packetsSent": packetsSent,
      "bytesSent": bytesSent,
      "droppedFrames": droppedFrames,
      "droppedAudio": droppedAudio,
      "droppedCritical": droppedCritical,
      "socketQueueDepth": qDepth,
      "logQueueDepth": logPendingCount,

      "imu": imuMap,
      "camera": cameraMap,
      "gps": gpsMap,
      "audio": audioMap,
      "deviceState": deviceStateMap,

      "logPath": (logURL ?? finalLogURL)?.path,
      "logBytes": logBytes,
      "logPackets": logPackets,
      "logDropped": logDropped,
    ]
  }
}

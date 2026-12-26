import AVFoundation
import CoreImage
import CoreLocation
import CoreMedia
import CoreMotion
import Flutter
import Foundation
import UIKit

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
  private let imuQueue: OperationQueue = {
    let q = OperationQueue()
    q.name = "com.blindnav.sensor_bridge.imu"
    q.maxConcurrentOperationCount = 1
    return q
  }()
  private let ciContext = CIContext(options: [.useSoftwareRenderer: false])

  // Audio playback (:9001) lives for the entire app lifetime (AUDIO-12).
  private var audioPlaybackServer: AudioPlaybackServer?

  // Capture session state.
  private var isRunning = false
  private var config = CaptureConfig()
  private var sessionId: String?
  private var startedElapsedNs: UInt64 = 0
  private var sessionHeaderPacket: Packet?
  private var sessionHeaderJson: String?
  private var cameraId: String?
  private var intrinsicsAvailable = false
  private var intrinsicsDerived = true
  private var warnings: [String] = []
  private var frameCounter: Int64 = 0

  // Subsystems.
  private var captureSession: AVCaptureSession?
  private var videoDevice: AVCaptureDevice?
  private var motionManager: CMMotionManager?
  private var altimeter: CMAltimeter?
  private var locationManager: CLLocationManager?
  private var audioEngine: AVAudioEngine?
  private var deviceStateTimer: DispatchSourceTimer?
  private var imuFlushTimer: DispatchSourceTimer?

  // IMU batch buffer (protected by stateLock).
  private var imuBatch: [ImuSample] = []
  private var imuSamplesEmitted: Int64 = 0
  private var imuBatchesEmitted: Int64 = 0

  // Subsystem stats.
  private var cameraFramesEmitted: Int64 = 0
  private var gpsFixesEmitted: Int64 = 0
  private var barometerEmitted: Int64 = 0
  private var audioPacketsEmitted: Int64 = 0
  private var audioClockAnchorOk = false
  private var deviceStateEmitted: Int64 = 0
  private var lastBatteryPct: Int?
  private var lastThermalStatus: Int?

  // Exposure limits exposed to CaptureSettings sliders.
  private var exposureMinNs: Int64 = 100_000
  private var exposureMaxNs: Int64 = 100_000_000
  private var isoMin: Int = 50
  private var isoMax: Int = 3200

  // Networking & local log muxer.
  private var serverFd: Int32 = -1
  private var acceptThread: Thread?
  private var clientFd: Int32 = -1
  private var outboundQueue: [Packet] = []
  private let maxSocketQueue = 128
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
  private var writerThreadActive = false
  private let writerCondition = NSCondition()

  // Flutter channel state.
  private var statusSink: FlutterEventSink?
  private var statusTimer: Timer?
  private var pendingLocationPermissionCallback: (() -> Void)?

  func attach(messenger: FlutterBinaryMessenger) {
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
      do {
        try startCapture(config: nextConfig)
        result(true)
      } catch {
        result(FlutterError(code: "start_failed", message: error.localizedDescription, details: nil))
      }

    case "stop":
      stopCapture()
      result(true)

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

  private func isLocationGranted() -> Bool {
    let status: CLAuthorizationStatus
    if let mgr = locationManager {
      status = mgr.authorizationStatus
    } else {
      status = CLLocationManager().authorizationStatus
    }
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

    if !isLocationGranted() {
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
        self.pendingLocationPermissionCallback = { group.leave() }
        self.locationManager?.requestWhenInUseAuthorization()
      }
    }

    group.notify(queue: .main) {
      completion()
    }
  }

  func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
    let status = manager.authorizationStatus
    if status != .notDetermined, let cb = pendingLocationPermissionCallback {
      pendingLocationPermissionCallback = nil
      cb()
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
    gpsFixesEmitted = 0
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
    intrinsicsAvailable = false
    intrinsicsDerived = true
    stateLock.unlock()

    do {
      startGuidanceAudio()
      try openLocalLog(sessionId: sid)
      startTcpServer()
      try startCamera(config: nextConfig)
      let headerPkt = buildSessionHeader(sessionId: sid, config: nextConfig, intrinsics: nil)
      stateLock.lock()
      sessionHeaderPacket = headerPkt
      stateLock.unlock()
      enqueuePacket(headerPkt)
      startImu(config: nextConfig)
      startLocation(config: nextConfig)
      startBarometer()
      startAudio(config: nextConfig)
      startDeviceState(config: nextConfig)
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
    let currentLog = logURL
    let fh = logHandle
    logHandle = nil
    logURL = nil
    if let currentLog { finalLogURL = currentLog }
    stateLock.unlock()

    deviceStateTimer?.cancel()
    deviceStateTimer = nil
    imuFlushTimer?.cancel()
    imuFlushTimer = nil

    motionManager?.stopDeviceMotionUpdates()
    motionManager = nil
    altimeter?.stopRelativeAltitudeUpdates()
    altimeter = nil
    locationManager?.stopUpdatingLocation()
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
      close(cliFd)
    }
    try? fh?.synchronize()
    try? fh?.close()

    writerCondition.lock()
    outboundQueue.removeAll()
    writerCondition.broadcast()
    writerCondition.unlock()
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
      guard let scene = UIApplication.shared.connectedScenes.first as? UIWindowScene,
            let root = scene.windows.first(where: { $0.isKeyWindow })?.rootViewController
      else {
        result(FlutterError(code: "share_failed", message: "No active view controller.", details: nil))
        return
      }
      let activity = UIActivityViewController(activityItems: [fileURL], applicationActivities: nil)
      activity.popoverPresentationController?.sourceView = root.view
      root.present(activity, animated: true)
      result(fileURL.path)
    }
  }

  // MARK: - TCP Packet Server (:9000)

  private func startTcpServer() {
    writerCondition.lock()
    let startWriter = !writerThreadActive
    writerThreadActive = true
    writerCondition.unlock()
    if startWriter {
      let writer = Thread { [weak self] in self?.writerLoop() }
      writer.name = "packet-tcp-writer"
      writer.start()
    }

    let t = Thread { [weak self] in self?.acceptLoop() }
    t.name = "packet-tcp-server"
    acceptThread = t
    t.start()
  }

  private func acceptLoop() {
    while isSessionRunning() {
      let host = WirelessConfig.shared.bindHost
      let fd = PosixSocket.createListeningSocket(host: host, port: Self.sensorPort)
      if fd < 0 {
        NSLog("[SensorBridge] failed to bind %@:%d; retrying", host, Self.sensorPort)
        Thread.sleep(forTimeInterval: 0.5)
        continue
      }
      stateLock.lock()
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

        if WirelessConfig.shared.enabled, let secret = WirelessConfig.shared.sharedSecret {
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
    connectCount += 1
    let headerPkt = sessionHeaderPacket
    sessionHeaderSent = false
    stateLock.unlock()

    if prev >= 0 {
      shutdown(prev, SHUT_RDWR)
      close(prev)
    }

    writerCondition.lock()
    outboundQueue.removeAll()
    if let headerPkt {
      outboundQueue.append(headerPkt)
    }
    writerCondition.signal()
    writerCondition.unlock()
  }

  private func enqueuePacket(_ packet: Packet) {
    // Lane 1: local .bin log (independent of socket pressure).
    let wire = packet.encode()
    packetQueue.async { [weak self] in
      guard let self else { return }
      self.stateLock.lock()
      let fh = self.logHandle
      self.stateLock.unlock()
      guard let fh else { return }
      do {
        try fh.write(contentsOf: wire)
        self.stateLock.lock()
        self.logBytes += Int64(wire.count)
        self.logPackets += 1
        self.stateLock.unlock()
      } catch {
        self.stateLock.lock()
        self.logDropped += 1
        self.stateLock.unlock()
      }
    }

    // Lane 2: TCP outbound queue with DropTier backpressure shedding.
    writerCondition.lock()
    if clientFd < 0 {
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
        stateLock.lock()
        droppedCritical += 1
        stateLock.unlock()
      }
    }
    outboundQueue.append(packet)
    writerCondition.signal()
    writerCondition.unlock()
  }

  private func writerLoop() {
    while true {
      writerCondition.lock()
      while outboundQueue.isEmpty && isSessionRunning() {
        writerCondition.wait()
      }
      if !isSessionRunning() && outboundQueue.isEmpty {
        writerThreadActive = false
        writerCondition.unlock()
        return
      }
      let pkt = outboundQueue.removeFirst()
      writerCondition.unlock()

      stateLock.lock()
      let fd = clientFd
      stateLock.unlock()
      if fd < 0 { continue }

      let data = pkt.encode()
      if PosixSocket.writeAll(fd: fd, data: data) {
        stateLock.lock()
        packetsSent += 1
        bytesSent += Int64(data.count)
        if pkt.type == .sessionHeader { sessionHeaderSent = true }
        stateLock.unlock()
      } else {
        stateLock.lock()
        if clientFd == fd {
          clientFd = -1
          disconnectCount += 1
        }
        stateLock.unlock()
        close(fd)
      }
    }
  }

  private func isSessionRunning() -> Bool {
    stateLock.lock()
    defer { stateLock.unlock() }
    return isRunning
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

    session.commitConfiguration()

    stateLock.lock()
    cameraId = device.uniqueID
    videoDevice = device
    captureSession = session
    exposureMinNs = minExpNs
    exposureMaxNs = maxExpNs
    isoMin = minIso
    isoMax = maxIso
    stateLock.unlock()

    updateExposure(lock: config.aeLock, exposureTimeNs: config.exposureTimeNs, iso: config.sensitivityIso)
    session.startRunning()
  }

  private func selectPreset(width: Int, height: Int) -> AVCaptureSession.Preset {
    switch (width, height) {
    case (320, 240): return .vga640x480
    case (640, 480): return .vga640x480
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

  func captureOutput(
    _ output: AVCaptureOutput,
    didOutput sampleBuffer: CMSampleBuffer,
    from connection: AVCaptureConnection
  ) {
    guard isSessionRunning(), let pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }

    let tsNs = ClockDomain.nowNs()
    let width = CVPixelBufferGetWidth(pixelBuffer)
    let height = CVPixelBufferGetHeight(pixelBuffer)

    // Adopt calibrated intrinsics from the first frame that delivers them.
    if !intrinsicsAvailable {
      if let matrixData = CMGetAttachment(
        sampleBuffer,
        key: kCMSampleBufferAttachmentKey_CameraIntrinsicMatrix,
        attachmentModeOut: nil
      ) as? Data, matrixData.count >= MemoryLayout<matrix_float3x3>.size {
        let matrix = matrixData.withUnsafeBytes { $0.load(as: matrix_float3x3.self) }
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
      payload = ciContext.jpegRepresentation(
        of: ciImage,
        colorSpace: colorSpace,
        options: [kCGImageDestinationLossyCompressionQuality as CIImageRepresentationOption: quality]
      )
    } else {
      formatName = "I420"
      payload = packNV12ToI420(pixelBuffer)
    }

    guard let frameBytes = payload, !frameBytes.isEmpty else { return }

    let meta: [String: Any?] = [
      "frame_number": frameNum,
      "exposure_ns": device.map { Int64(CMTimeGetSeconds($0.exposureDuration) * 1e9) },
      "iso": device.map { Int($0.iso) },
      "frame_duration_ns": device.map { Int64(CMTimeGetSeconds($0.activeVideoMinFrameDuration) * 1e9) },
      "rolling_shutter_skew_ns": nil,
      "focal_length_mm": nil,
      "aperture": device.map { Double($0.lensAperture) },
      "focus_distance": device.map { Double($0.lensPosition) },
      "ae_state": device?.exposureMode.rawValue,
      "af_state": device?.focusMode.rawValue,
      "ae_locked": cfg.aeLock,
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
    stateLock.unlock()
  }

  /// Packs iOS NV12 (`420f`) into tightly packed I420 (Y, then U, then V) with no row padding.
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
    let hz = max(50, min(200, max(config.gyroHz, config.accelHz)))
    mgr.deviceMotionUpdateInterval = 1.0 / Double(hz)
    let gravity = 9.80665

    mgr.startDeviceMotionUpdates(using: .xArbitraryCorrectedZVertical, to: imuQueue) { [weak self] dm, _ in
      guard let self, let dm, self.isSessionRunning() else { return }
      let ts = ClockDomain.nowNs()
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
      self.imuBatch.append(ImuSample(
        sensorId: ImuSample.accelId,
        timestampNs: ts,
        x: Float((a.x + g.x) * gravity),
        y: Float((a.y + g.y) * gravity),
        z: Float((a.z + g.z) * gravity)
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

  func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
    guard isSessionRunning() else { return }
    for loc in locations {
      let ageSec = max(0.0, -loc.timestamp.timeIntervalSinceNow)
      let now = ClockDomain.nowNs()
      let ageNs = UInt64(ageSec * 1e9)
      let ts = now > ageNs ? now - ageNs : now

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
      stateLock.unlock()
    }
  }

  private func startBarometer() {
    guard CMAltimeter.isRelativeAltitudeAvailable() else { return }
    let alt = CMAltimeter()
    altimeter = alt
    alt.startRelativeAltitudeUpdates(to: imuQueue) { [weak self] data, _ in
      guard let self, let data, self.isSessionRunning() else { return }
      let hpa = Float(data.pressure.doubleValue * 10.0) // kPa -> hPa
      let payload = WireEncoders.barometer(pressureHpa: hpa)
      self.enqueuePacket(Packet(type: .barometer, timestampNs: ClockDomain.nowNs(), payload: payload))
      self.stateLock.lock()
      self.barometerEmitted += 1
      self.stateLock.unlock()
    }
  }

  private func startAudio(config: CaptureConfig) {
    do {
      let session = AVAudioSession.sharedInstance()
      try session.setCategory(
        .playAndRecord,
        mode: .voiceChat,
        options: [.allowBluetooth, .defaultToSpeaker, .duckOthers]
      )
      try session.setActive(true)

      let engine = AVAudioEngine()
      let inputNode = engine.inputNode
      let inputFormat = inputNode.outputFormat(forBus: 0)
      guard let targetFormat = AVAudioFormat(
        commonFormat: .pcmFormatInt16,
        sampleRate: Double(config.audioSampleRate),
        channels: 1,
        interleaved: true
      ), let converter = AVAudioConverter(from: inputFormat, to: targetFormat) else {
        stateLock.lock()
        warnings.append("Unable to initialize 16kHz mono PCM audio converter")
        stateLock.unlock()
        return
      }

      let chunkSamples = max(1, (config.audioSampleRate * config.audioPacketMs) / 1000)
      var pendingBytes = Data()
      var packetDurationNs = UInt64(config.audioPacketMs) * 1_000_000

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

        let chunkBytes = chunkSamples * MemoryLayout<Int16>.size
        let baseNow = ClockDomain.nowNs()
        let anchorOk = when.isHostTimeValid
        self.stateLock.lock()
        self.audioClockAnchorOk = anchorOk
        self.stateLock.unlock()

        while pendingBytes.count >= chunkBytes {
          let chunk = pendingBytes.prefix(chunkBytes)
          pendingBytes.removeFirst(chunkBytes)
          let ts = baseNow > packetDurationNs ? baseNow - packetDurationNs : baseNow
          packetDurationNs = UInt64(config.audioPacketMs) * 1_000_000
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
      stateLock.lock()
      warnings.append("Audio capture failed: \(error.localizedDescription)")
      stateLock.unlock()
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
    let level = UIDevice.current.batteryLevel
    let batteryPct: Int = level >= 0 ? Int((level * 100.0).rounded()) : 0
    let thermal: UInt8
    switch ProcessInfo.processInfo.thermalState {
    case .nominal: thermal = 0
    case .fair: thermal = 1
    case .serious: thermal = 2
    case .critical: thermal = 3
    @unknown default: thermal = 0
    }
    let payload = WireEncoders.deviceState(batteryPct: batteryPct, thermalStatus: thermal, cpuTempC: .nan)
    enqueuePacket(Packet(type: .deviceState, timestampNs: ClockDomain.nowNs(), payload: payload))
    stateLock.lock()
    lastBatteryPct = level >= 0 ? batteryPct : nil
    lastThermalStatus = Int(thermal)
    deviceStateEmitted += 1
    stateLock.unlock()
  }

  // MARK: - Session header & status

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

    let resolvedIntrinsics: (fx: Double, fy: Double, cx: Double, cy: Double, derived: Bool, source: String)?
    if let intrinsics {
      resolvedIntrinsics = intrinsics
    } else if let cam = videoDevice {
      let fovDeg = Double(cam.activeFormat.videoFieldOfView)
      if fovDeg > 0 && fovDeg < 180 {
        let halfRad = (fovDeg * .pi / 180.0) / 2.0
        let fx = (Double(config.width) / 2.0) / tan(halfRad)
        resolvedIntrinsics = (fx: fx, fy: fx, cx: Double(config.width) / 2.0, cy: Double(config.height) / 2.0,
                              derived: true, source: "AVCAPTURE_FOV_ESTIMATE")
      } else {
        resolvedIntrinsics = nil
      }
    } else {
      resolvedIntrinsics = nil
    }

    let intrDict: [String: Any]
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
    }

    let root: [String: Any] = [
      "protocol": [
        "version": 1,
        "endianness": "little",
        "header_size": Packet.headerBytes,
        "timestamp_domain": "mach_continuous_time_ns",
      ],
      "session": [
        "id": sessionId,
        "start_wall_ms": nowMs,
        "start_iso": iso,
        "elapsed_realtime_ns": nowNs,
        "timezone": TimeZone.current.identifier,
      ],
      "device": [
        "manufacturer": "Apple",
        "model": device.model,
        "os_version": device.systemVersion,
        "platform": "iOS",
        "app_version": appVersion,
        "app_build": appBuild,
      ],
      "clock": [
        "camera_timestamp_source": "MACH_CONTINUOUS",
        "matches_sensor_clock": true,
        "realtime_minus_uptime_ns": ClockDomain.realtimeMinusUptimeNs(),
      ],
      "camera": [
        "id": cameraId ?? "unknown",
        "facing": "back",
        "width": config.width,
        "height": config.height,
        "target_fps": config.targetFps,
        "format": config.outputFormat,
      ],
      "intrinsics": intrDict,
      "intrinsics_output": intrDict.merging(["aspect_match": true]) { _, new in new },
      "warnings": warnings,
    ]

    let data = (try? JSONSerialization.data(withJSONObject: root)) ?? Data("{}".utf8)
    sessionHeaderJson = String(data: data, encoding: .utf8)
    return Packet(type: .sessionHeader, timestampNs: nowNs, payload: data)
  }

  func statusDictionary() -> [String: Any?] {
    stateLock.lock()
    defer { stateLock.unlock() }

    let elapsedMs: Int64 = (isRunning && startedElapsedNs > 0)
      ? Int64((ClockDomain.nowNs() - startedElapsedNs) / 1_000_000)
      : 0
    let audioRunning = audioPlaybackServer?.isRunning ?? false
    let cameraMap: [String: Any] = isRunning || cameraFramesEmitted > 0 ? [
      "frames": cameraFramesEmitted,
      "exposureMinNs": exposureMinNs,
      "exposureMaxNs": exposureMaxNs,
      "isoMin": isoMin,
      "isoMax": isoMax,
    ] : [:]
    let imuMap: [String: Any] = imuSamplesEmitted > 0 ? [
      "samples": imuSamplesEmitted,
      "batches": imuBatchesEmitted,
    ] : [:]
    let gpsMap: [String: Any] = gpsFixesEmitted > 0 ? ["fixes": gpsFixesEmitted] : [:]
    let audioMap: [String: Any] = audioPacketsEmitted > 0 ? [
      "packets": audioPacketsEmitted,
      "audioClock": audioClockAnchorOk,
    ] : [:]
    var deviceStateMap: [String: Any] = [:]
    if let bat = lastBatteryPct { deviceStateMap["batteryPct"] = bat }
    if let th = lastThermalStatus { deviceStateMap["thermalStatus"] = th }
    if deviceStateEmitted > 0 { deviceStateMap["emitted"] = deviceStateEmitted }

    return [
      "running": isRunning,
      "port": Int(Self.sensorPort),
      "sessionId": sessionId,
      "elapsedMs": elapsedMs,
      "config": config.toDict(),

      "cameraId": cameraId,
      "headerBuilt": sessionHeaderPacket != nil,
      "headerSent": sessionHeaderSent,
      "headerBytes": sessionHeaderPacket?.payload.count ?? 0,
      "intrinsicsAvailable": intrinsicsAvailable,
      "intrinsicsDerived": intrinsicsDerived,
      "timestampSourceRealtime": true,
      "timestampSource": "MACH_CONTINUOUS",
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
      "socketQueueDepth": outboundQueue.count,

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

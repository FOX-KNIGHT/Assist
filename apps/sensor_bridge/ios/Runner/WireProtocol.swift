import CryptoKit
import Foundation
import Security

/// Wire packet types. Byte values are frozen — see docs/PROTOCOL.md.
public enum PacketType: UInt8 {
  case cameraFrame = 0
  case imuBatch = 1
  case gpsFix = 2
  case barometer = 3
  case audio = 4
  case deviceState = 5
  case sessionHeader = 6
  case frameMetadata = 7
}

/// Drop policy under outbound socket backpressure.
public enum DropTier: Int {
  case never = 0
  case lastResort = 1
  case first = 2

  public static func of(_ type: PacketType) -> DropTier {
    switch type {
    case .cameraFrame, .frameMetadata:
      return .first
    case .audio:
      return .lastResort
    case .imuBatch, .gpsFix, .barometer, .deviceState, .sessionHeader:
      return .never
    }
  }
}

/// Monotonic device clock in nanoseconds (elapsedRealtimeNanos / CLOCK_BOOTTIME equivalent).
public enum ClockDomain {
  private static let timebase: mach_timebase_info_data_t = {
    var info = mach_timebase_info_data_t()
    mach_timebase_info(&info)
    return info
  }()

  public static func nowNs() -> UInt64 {
    let ticks = mach_continuous_time()
    let numer = UInt64(timebase.numer)
    let denom = UInt64(timebase.denom)
    guard denom > 0 else { return ticks }
    let (hi, lo) = ticks.multipliedFullWidth(by: numer)
    return denom == 1 ? lo : (hi == 0 ? lo / denom : ticks / denom * numer)
  }

  public static func uptimeNs() -> UInt64 {
    let ticks = mach_absolute_time()
    let numer = UInt64(timebase.numer)
    let denom = UInt64(timebase.denom)
    guard denom > 0 else { return ticks }
    let (hi, lo) = ticks.multipliedFullWidth(by: numer)
    return denom == 1 ? lo : (hi == 0 ? lo / denom : ticks / denom * numer)
  }

  public static func realtimeMinusUptimeNs() -> Int64 {
    let cont = nowNs()
    let up = uptimeNs()
    return cont >= up ? Int64(clamping: cont - up) : -Int64(clamping: up - cont)
  }
}

/// One framed packet: [u8 type][u64 timestamp_ns LE][u32 payload_length LE][payload].
public struct Packet {
  public static let headerBytes = 13

  public let type: PacketType
  public let timestampNs: UInt64
  public let payload: Data

  public var wireSize: Int { Packet.headerBytes + payload.count }

  public init(type: PacketType, timestampNs: UInt64, payload: Data) {
    self.type = type
    self.timestampNs = timestampNs
    self.payload = payload
  }

  public func encodeHeader() -> Data {
    var buf = PayloadBuffer(initialCapacity: Packet.headerBytes)
    buf.appendU8(type.rawValue)
    buf.appendU64(timestampNs)
    buf.appendU32(UInt32(payload.count))
    return buf.build()
  }

  public func encode() -> Data {
    var out = Data(capacity: wireSize)
    out.append(encodeHeader())
    out.append(payload)
    return out
  }
}

/// Little-endian binary payload builder matching Protocol.kt / docs/PROTOCOL.md.
public struct PayloadBuffer {
  private var data: Data

  public var count: Int { data.count }

  public init(initialCapacity: Int = 256) {
    data = Data(capacity: initialCapacity)
  }

  public mutating func appendU8(_ value: UInt8) {
    data.append(value)
  }

  public mutating func appendU16(_ value: UInt16) {
    var le = value.littleEndian
    withUnsafeBytes(of: &le) { data.append(contentsOf: $0) }
  }

  public mutating func appendU32(_ value: UInt32) {
    var le = value.littleEndian
    withUnsafeBytes(of: &le) { data.append(contentsOf: $0) }
  }

  public mutating func appendU64(_ value: UInt64) {
    var le = value.littleEndian
    withUnsafeBytes(of: &le) { data.append(contentsOf: $0) }
  }

  public mutating func appendF32(_ value: Float) {
    appendU32(value.bitPattern)
  }

  public mutating func appendF64(_ value: Double) {
    appendU64(value.bitPattern)
  }

  public mutating func appendBytes(_ bytes: Data) {
    data.append(bytes)
  }

  public func build() -> Data { data }
}

/// IMU sample encoded into PacketType.imuBatch.
/// sensorId: 0 = gyro (rad/s), 1 = accel (m/s^2), 2 = rotation_vector (x, y, z, w).
public struct ImuSample {
  public static let gyroId: UInt8 = 0
  public static let accelId: UInt8 = 1
  public static let rotationVectorId: UInt8 = 2

  public let sensorId: UInt8
  public let timestampNs: UInt64
  public let x: Float
  public let y: Float
  public let z: Float
  public let w: Float?

  public init(sensorId: UInt8, timestampNs: UInt64, x: Float, y: Float, z: Float, w: Float? = nil) {
    self.sensorId = sensorId
    self.timestampNs = timestampNs
    self.x = x
    self.y = y
    self.z = z
    self.w = w
  }
}

public enum WireEncoders {
  public static func imuBatch(_ samples: [ImuSample]) -> Data {
    let clampedCount = min(samples.count, Int(UInt16.max))
    var buf = PayloadBuffer(initialCapacity: 2 + clampedCount * 25)
    buf.appendU16(UInt16(clampedCount))
    for i in 0..<clampedCount {
      let s = samples[i]
      buf.appendU8(s.sensorId)
      buf.appendU64(s.timestampNs)
      buf.appendF32(s.x)
      buf.appendF32(s.y)
      buf.appendF32(s.z)
      if s.sensorId == ImuSample.rotationVectorId {
        buf.appendF32(s.w ?? 1.0)
      }
    }
    return buf.build()
  }

  /// Type 2 — GPS fix (36 bytes LE). Missing optional components MUST be NaN, never zero.
  public static func gpsFix(
    latitudeDeg: Double,
    longitudeDeg: Double,
    altitudeM: Double?,
    accuracyM: Float?,
    bearingDeg: Float?,
    speedMps: Float?
  ) -> Data {
    var buf = PayloadBuffer(initialCapacity: 36)
    buf.appendF64(latitudeDeg)
    buf.appendF64(longitudeDeg)
    buf.appendF64(altitudeM ?? .nan)
    buf.appendF32(accuracyM ?? .nan)
    buf.appendF32(bearingDeg ?? .nan)
    buf.appendF32(speedMps ?? .nan)
    return buf.build()
  }

  /// Type 3 — Barometer (4 bytes LE, hPa).
  public static func barometer(pressureHpa: Float) -> Data {
    var buf = PayloadBuffer(initialCapacity: 4)
    buf.appendF32(pressureHpa)
    return buf.build()
  }

  /// Type 5 — Device state (6 bytes LE).
  public static func deviceState(batteryPct: Int, thermalStatus: UInt8, cpuTempC: Float = .nan) -> Data {
    let clampedBattery = UInt8(max(0, min(100, batteryPct)))
    var buf = PayloadBuffer(initialCapacity: 6)
    buf.appendU8(clampedBattery)
    buf.appendU8(thermalStatus)
    buf.appendF32(cpuTempC)
    return buf.build()
  }

  /// Guidance audio framing header on :9001: [u8 format][u32 BE length].
  public static func audioFrameHeader(format: UInt8, length: UInt32) -> Data {
    var out = Data(capacity: 5)
    out.append(format)
    var be = length.bigEndian
    withUnsafeBytes(of: &be) { out.append(contentsOf: $0) }
    return out
  }

  public static func jpegStripAppSegments(_ jpeg: Data) -> Data {
    guard jpeg.count >= 4, jpeg[jpeg.startIndex] == 0xFF, jpeg[jpeg.startIndex + 1] == 0xD8 else {
      return jpeg
    }
    var out = Data(capacity: jpeg.count)
    out.append(0xFF)
    out.append(0xD8)
    var idx = jpeg.startIndex + 2
    while idx + 1 < jpeg.endIndex {
      guard jpeg[idx] == 0xFF else {
        out.append(contentsOf: jpeg[idx..<jpeg.endIndex])
        break
      }
      let marker = jpeg[idx + 1]
      if marker == 0xDA || marker == 0xD9 {
        out.append(contentsOf: jpeg[idx..<jpeg.endIndex])
        break
      }
      if marker == 0x00 || (marker >= 0xD0 && marker <= 0xD7) || marker == 0x01 {
        out.append(0xFF)
        out.append(marker)
        idx += 2
        continue
      }
      guard idx + 3 < jpeg.endIndex else { break }
      let segLen = Int(jpeg[idx + 2]) << 8 | Int(jpeg[idx + 3])
      let nextIdx = idx + 2 + segLen
      guard segLen >= 2 && nextIdx <= jpeg.endIndex else {
        out.append(contentsOf: jpeg[idx..<jpeg.endIndex])
        break
      }
      // Strip APP1..APP15 (EXIF/XMP/GPS/ICC) and COM segments; keep APP0 (JFIF).
      let strip = (marker >= 0xE1 && marker <= 0xEF) || marker == 0xFE
      if !strip {
        out.append(contentsOf: jpeg[idx..<nextIdx])
      }
      idx = nextIdx
    }
    return out
  }

  public static func readBigEndianU32(_ bytes: Data, offset: Int = 0) -> UInt32 {
    precondition(bytes.count >= offset + 4)
    let b0 = UInt32(bytes[bytes.startIndex + offset])
    let b1 = UInt32(bytes[bytes.startIndex + offset + 1])
    let b2 = UInt32(bytes[bytes.startIndex + offset + 2])
    let b3 = UInt32(bytes[bytes.startIndex + offset + 3])
    return (b0 << 24) | (b1 << 16) | (b2 << 8) | b3
  }
}

/// Guidance audio wire format constants matching GuidanceAudioPlayer.kt.
public enum GuidanceAudioFormat {
  public static let wav: UInt8 = 0
  public static let mp3: UInt8 = 1
  public static let cancel: UInt8 = 2
  public static let maxClipBytes = 5 * 1024 * 1024
  public static let maxClipPlayMs = 15_000
}

/// Wireless configuration and authentication matching WirelessConfig.kt.
public final class WirelessConfig {
  public static let shared = WirelessConfig()

  private let lock = NSLock()
  private var _enabled = false
  private var _sharedSecret: String?

  public var enabled: Bool {
    lock.lock()
    defer { lock.unlock() }
    return _enabled
  }

  public var sharedSecret: String? {
    lock.lock()
    defer { lock.unlock() }
    return _sharedSecret
  }

  public func configure(enabled: Bool, sharedSecret: String?) {
    lock.lock()
    defer { lock.unlock() }
    _enabled = enabled
    if let s = sharedSecret, !s.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
      _sharedSecret = s
    } else {
      _sharedSecret = nil
    }
  }

  public var bindHost: String {
    guard enabled, let secret = sharedSecret,
          !secret.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    else { return "127.0.0.1" }
    return "0.0.0.0"
  }
}

/// Nonce-echo SHA-256 authentication matching ConnectionAuthenticator in WirelessConfig.kt.
public enum ConnectionAuthenticator {
  public static let authTimeoutMs = 3000
  public static let nonceLength = 16
  public static let digestLength = 32

  public static func randomNonce() -> Data {
    var bytes = [UInt8](repeating: 0, count: nonceLength)
    _ = SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes)
    return Data(bytes)
  }

  public static func clientResponseFor(nonce: Data, secret: String) -> Data {
    var combined = Data(capacity: nonce.count + secret.utf8.count)
    combined.append(nonce)
    combined.append(contentsOf: secret.utf8)
    let digest = SHA256.hash(data: combined)
    return Data(digest)
  }

  public static func constantTimeEqual(_ lhs: Data, _ rhs: Data) -> Bool {
    guard lhs.count == rhs.count else { return false }
    var diff: UInt8 = 0
    for (a, b) in zip(lhs, rhs) {
      diff |= (a ^ b)
    }
    return diff == 0
  }

  /// Server-side handshake over any byte read/write transport (real socket or test double).
  public static func authenticateServer(
    secret: String,
    nonce: Data = randomNonce(),
    writeAll: (Data) -> Bool,
    readExact: (Int) -> Data?
  ) -> Bool {
    var challenge = Data(capacity: 4 + nonce.count)
    var lenBe = UInt32(nonce.count).bigEndian
    withUnsafeBytes(of: &lenBe) { challenge.append(contentsOf: $0) }
    challenge.append(nonce)
    guard writeAll(challenge) else { return false }

    guard let respLenBytes = readExact(4), respLenBytes.count == 4 else { return false }
    let respLen = Int(WireEncoders.readBigEndianU32(respLenBytes))
    guard respLen == digestLength else { return false }

    guard let response = readExact(respLen), response.count == digestLength else { return false }
    let expected = clientResponseFor(nonce: nonce, secret: secret)
    return constantTimeEqual(expected, response)
  }
}

/// Capture configuration matching CaptureConfig.kt defaults and dictionary keys.
public struct CaptureConfig {
  public var cameraId: String?
  public var width: Int = 640
  public var height: Int = 480
  public var targetFps: Int = 30
  public var useJpeg: Bool = true
  public var jpegQuality: Int = 85
  public var stripJpegMetadata: Bool = true
  public var aeLock: Bool = false
  public var exposureTimeNs: Int64 = 5_000_000
  public var sensitivityIso: Int = 400
  public var gyroHz: Int = 200
  public var accelHz: Int = 200
  public var rotationVectorHz: Int = 100
  public var barometerHz: Int = 5
  public var imuBatchSamples: Int = 20
  public var imuBatchIntervalMs: Int = 100
  public var gpsIntervalMs: Int = 1000
  public var audioSampleRate: Int = 16000
  public var audioPacketMs: Int = 20
  public var deviceStateIntervalMs: Int = 5000

  public init() {}

  public var outputFormat: String { useJpeg ? "JPEG" : "YUV_420_888" }

  public static func from(dict: [String: Any]?) -> CaptureConfig {
    var cfg = CaptureConfig()
    guard let map = dict else { return cfg }
    func intVal(_ key: String, _ fallback: Int) -> Int {
      (map[key] as? NSNumber)?.intValue ?? fallback
    }
    func i64Val(_ key: String, _ fallback: Int64) -> Int64 {
      (map[key] as? NSNumber)?.int64Value ?? fallback
    }
    func boolVal(_ key: String, _ fallback: Bool) -> Bool {
      (map[key] as? Bool) ?? fallback
    }
    cfg.cameraId = map["cameraId"] as? String
    cfg.width = intVal("width", cfg.width)
    cfg.height = intVal("height", cfg.height)
    cfg.targetFps = intVal("targetFps", cfg.targetFps)
    cfg.useJpeg = boolVal("useJpeg", cfg.useJpeg)
    cfg.jpegQuality = intVal("jpegQuality", cfg.jpegQuality)
    cfg.stripJpegMetadata = boolVal("stripJpegMetadata", cfg.stripJpegMetadata)
    cfg.aeLock = boolVal("aeLock", cfg.aeLock)
    cfg.exposureTimeNs = i64Val("exposureTimeNs", cfg.exposureTimeNs)
    cfg.sensitivityIso = intVal("sensitivityIso", cfg.sensitivityIso)
    cfg.gyroHz = intVal("gyroHz", cfg.gyroHz)
    cfg.accelHz = intVal("accelHz", cfg.accelHz)
    cfg.rotationVectorHz = intVal("rotationVectorHz", cfg.rotationVectorHz)
    cfg.barometerHz = intVal("barometerHz", cfg.barometerHz)
    cfg.imuBatchSamples = intVal("imuBatchSamples", cfg.imuBatchSamples)
    cfg.imuBatchIntervalMs = intVal("imuBatchIntervalMs", cfg.imuBatchIntervalMs)
    cfg.gpsIntervalMs = intVal("gpsIntervalMs", cfg.gpsIntervalMs)
    cfg.audioSampleRate = intVal("audioSampleRate", cfg.audioSampleRate)
    cfg.audioPacketMs = intVal("audioPacketMs", cfg.audioPacketMs)
    cfg.deviceStateIntervalMs = intVal("deviceStateIntervalMs", cfg.deviceStateIntervalMs)
    return cfg
  }

  public func toDict() -> [String: Any?] {
    [
      "cameraId": cameraId,
      "width": width,
      "height": height,
      "targetFps": targetFps,
      "useJpeg": useJpeg,
      "jpegQuality": jpegQuality,
      "stripJpegMetadata": stripJpegMetadata,
      "aeLock": aeLock,
      "exposureTimeNs": exposureTimeNs,
      "sensitivityIso": sensitivityIso,
      "gyroHz": gyroHz,
      "accelHz": accelHz,
      "rotationVectorHz": rotationVectorHz,
      "barometerHz": barometerHz,
      "imuBatchSamples": imuBatchSamples,
      "imuBatchIntervalMs": imuBatchIntervalMs,
      "gpsIntervalMs": gpsIntervalMs,
      "audioSampleRate": audioSampleRate,
      "audioPacketMs": audioPacketMs,
      "deviceStateIntervalMs": deviceStateIntervalMs,
    ]
  }
}

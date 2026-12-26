import Foundation

@main
struct WireProtocolTestRunner {
  static var passed = 0
  static var failed = 0

  static func check(_ condition: Bool, _ name: String) {
    if condition {
      passed += 1
      print("[PASS] \(name)")
    } else {
      failed += 1
      print("[FAIL] \(name)")
    }
  }

  static func main() {
    // 1. 13-byte LE packet header matching ProtocolTest.kt
    let pkt = Packet(type: .sessionHeader, timestampNs: 1_000, payload: Data([0x68, 0x69]))
    let expectedHeader = Data([
      0x06,
      0xE8, 0x03, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
      0x02, 0x00, 0x00, 0x00,
      0x68, 0x69,
    ])
    check(Packet.headerBytes == 13 && pkt.encode() == expectedHeader, "13-byte LE header + payload")

    // 2. Wire size and empty payload
    let empty = Packet(type: .barometer, timestampNs: 0, payload: Data())
    check(empty.wireSize == 13 && empty.encode().count == 13 && empty.encode()[0] == 0x03, "empty barometer packet header")

    // 3. Little-endian payload buffer matching ProtocolTest.kt
    var buf = PayloadBuffer(initialCapacity: 4)
    buf.appendU16(1)
    buf.appendU8(0xAB)
    buf.appendU32(0x01020304)
    buf.appendF32(1.0)
    check(
      buf.build() == Data([0x01, 0x00, 0xAB, 0x04, 0x03, 0x02, 0x01, 0x00, 0x00, 0x80, 0x3F]),
      "payload buffer LE encoding"
    )

    // 4. IMU batch layout: 2 (count) + 21 (gyro) + 25 (rotation vector) = 48 bytes
    let imu = WireEncoders.imuBatch([
      ImuSample(sensorId: ImuSample.gyroId, timestampNs: 1_900, x: 0.01, y: -0.02, z: 0.03),
      ImuSample(sensorId: ImuSample.rotationVectorId, timestampNs: 1_980, x: 0.1, y: 0.2, z: 0.3, w: 0.927),
    ])
    check(imu.count == 48 && imu[0] == 2 && imu[2] == 0 && imu[23] == 2, "IMU batch 21B/25B offsets")

    // 5. GPS fix: 36 bytes, absent components encoded as NaN
    let gps = WireEncoders.gpsFix(
      latitudeDeg: 12.9716,
      longitudeDeg: 77.5946,
      altitudeM: nil,
      accuracyM: nil,
      bearingDeg: nil,
      speedMps: nil
    )
    let altBits = gps.subdata(in: 16..<24).withUnsafeBytes { $0.load(as: UInt64.self) }
    let accBits = gps.subdata(in: 24..<28).withUnsafeBytes { $0.load(as: UInt32.self) }
    let brgBits = gps.subdata(in: 28..<32).withUnsafeBytes { $0.load(as: UInt32.self) }
    let spdBits = gps.subdata(in: 32..<36).withUnsafeBytes { $0.load(as: UInt32.self) }
    check(
      gps.count == 36
        && Double(bitPattern: UInt64(littleEndian: altBits)).isNaN
        && Float(bitPattern: UInt32(littleEndian: accBits)).isNaN
        && Float(bitPattern: UInt32(littleEndian: brgBits)).isNaN
        && Float(bitPattern: UInt32(littleEndian: spdBits)).isNaN,
      "GPS 36B NaN semantics"
    )

    // 6. Barometer (4B) & DeviceState (6B)
    let baro = WireEncoders.barometer(pressureHpa: 1013.25)
    let ds = WireEncoders.deviceState(batteryPct: 142, thermalStatus: 2, cpuTempC: .nan)
    let cpuBits = ds.subdata(in: 2..<6).withUnsafeBytes { $0.load(as: UInt32.self) }
    check(
      baro.count == 4 && ds.count == 6 && ds[0] == 100 && ds[1] == 2
        && Float(bitPattern: UInt32(littleEndian: cpuBits)).isNaN,
      "Barometer 4B & DeviceState 6B"
    )

    // 7. Audio frame header (1B format + 4B big-endian length)
    let ah = WireEncoders.audioFrameHeader(format: GuidanceAudioFormat.wav, length: 0x01020304)
    check(
      ah == Data([0x00, 0x01, 0x02, 0x03, 0x04]) && WireEncoders.readBigEndianU32(ah, offset: 1) == 0x01020304,
      "Guidance audio big-endian header"
    )

    // 8. DropTier policy
    check(
      DropTier.of(.cameraFrame) == .first
        && DropTier.of(.frameMetadata) == .first
        && DropTier.of(.audio) == .lastResort
        && DropTier.of(.imuBatch) == .never
        && DropTier.of(.sessionHeader) == .never,
      "DropTier backpressure policy"
    )

    // 9. Wireless SHA-256 auth accept & reject
    let nonce = Data((0..<16).map { UInt8($0) })
    let secret = "blindnav-ci-secret"
    let good = ConnectionAuthenticator.clientResponseFor(nonce: nonce, secret: secret)
    var goodMsg = Data([0x00, 0x00, 0x00, 0x20])
    goodMsg.append(good)
    var offset = 0
    var challenge = Data()
    let authOk = ConnectionAuthenticator.authenticateServer(
      secret: secret,
      nonce: nonce,
      writeAll: { challenge.append($0); return true },
      readExact: { n in
        guard offset + n <= goodMsg.count else { return nil }
        defer { offset += n }
        return goodMsg.subdata(in: offset..<(offset + n))
      }
    )
    check(authOk && challenge.count == 20 && WireEncoders.readBigEndianU32(challenge, offset: 0) == 16, "Wireless SHA-256 auth accept")

    var badMsg = goodMsg
    badMsg[badMsg.count - 1] ^= 0xFF
    offset = 0
    let authBad = ConnectionAuthenticator.authenticateServer(
      secret: secret,
      nonce: nonce,
      writeAll: { _ in true },
      readExact: { n in
        guard offset + n <= badMsg.count else { return nil }
        defer { offset += n }
        return badMsg.subdata(in: offset..<(offset + n))
      }
    )
    check(!authBad, "Wireless SHA-256 auth reject wrong digest")

    // 10. CaptureConfig round-trip
    let cfg = CaptureConfig.from(dict: ["width": 1280, "height": 720, "useJpeg": false, "targetFps": 60])
    check(cfg.width == 1280 && cfg.height == 720 && !cfg.useJpeg && cfg.outputFormat == "YUV_420_888" && cfg.targetFps == 60, "CaptureConfig parsing")

    print("SWIFT_WIRE_TESTS: \(passed) passed, \(failed) failed")
    exit(failed == 0 ? 0 : 1)
  }
}

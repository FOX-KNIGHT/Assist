import Foundation
import XCTest

@testable import Runner

class RunnerTests: XCTestCase {

  func testPacketHeaderIs13LittleEndianBytes() {
    let packet = Packet(type: .sessionHeader, timestampNs: 1_000, payload: Data([0x68, 0x69]))
    let expected = Data([
      0x06,
      0xE8, 0x03, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
      0x02, 0x00, 0x00, 0x00,
      0x68, 0x69,
    ])
    XCTAssertEqual(packet.encode(), expected)
    XCTAssertEqual(Packet.headerBytes, 13)
  }

  func testImuBatchOffsetsMatchProtocolSpec() {
    let batch = WireEncoders.imuBatch([
      ImuSample(sensorId: ImuSample.gyroId, timestampNs: 1_900, x: 0.01, y: -0.02, z: 0.03),
      ImuSample(
        sensorId: ImuSample.rotationVectorId, timestampNs: 1_980, x: 0.1, y: 0.2, z: 0.3, w: 0.927),
    ])
    XCTAssertEqual(batch.count, 48)
    XCTAssertEqual(batch[0], 2)
    XCTAssertEqual(batch[2], 0)
    XCTAssertEqual(batch[23], 2)
  }

  func testGpsFixEncodesMissingValuesAsNaN() {
    let gps = WireEncoders.gpsFix(
      latitudeDeg: 12.9716,
      longitudeDeg: 77.5946,
      altitudeM: nil,
      accuracyM: nil,
      bearingDeg: nil,
      speedMps: nil
    )
    XCTAssertEqual(gps.count, 36)
    var altBits: UInt64 = 0
    _ = withUnsafeMutableBytes(of: &altBits) { dst in
      gps.copyBytes(to: dst, from: (gps.startIndex + 16)..<(gps.startIndex + 24))
    }
    XCTAssertTrue(Double(bitPattern: UInt64(littleEndian: altBits)).isNaN)
  }

  func testWirelessAuthMatchesSha256Handshake() {
    let nonce = Data((0..<16).map { UInt8($0) })
    let secret = "test-secret"
    let validDigest = ConnectionAuthenticator.clientResponseFor(nonce: nonce, secret: secret)
    var sent = Data()
    var readOffset = 0
    var inbound = Data([0x00, 0x00, 0x00, 0x20])
    inbound.append(validDigest)

    let ok = ConnectionAuthenticator.authenticateServer(
      secret: secret,
      nonce: nonce,
      writeAll: {
        sent.append($0)
        return true
      },
      readExact: { count in
        guard readOffset + count <= inbound.count else { return nil }
        defer { readOffset += count }
        return inbound.subdata(in: readOffset..<(readOffset + count))
      }
    )
    XCTAssertTrue(ok)
    XCTAssertEqual(sent.count, 20)
  }
}

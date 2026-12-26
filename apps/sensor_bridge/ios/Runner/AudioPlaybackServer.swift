import AVFoundation
import Darwin
import Foundation

/// Low-level POSIX socket helpers shared by TcpPacketServer and AudioPlaybackServer.
enum PosixSocket {
  static func createListeningSocket(host: String, port: UInt16, backlog: Int32 = 4) -> Int32 {
    let fd = socket(AF_INET, SOCK_STREAM, 0)
    guard fd >= 0 else { return -1 }

    var reuse: Int32 = 1
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &reuse, socklen_t(MemoryLayout<Int32>.size))
    var noSigPipe: Int32 = 1
    setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &noSigPipe, socklen_t(MemoryLayout<Int32>.size))

    var addr = sockaddr_in()
    addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
    addr.sin_family = sa_family_t(AF_INET)
    addr.sin_port = port.bigEndian
    if inet_pton(AF_INET, host, &addr.sin_addr) != 1 {
      close(fd)
      return -1
    }

    let bindResult = withUnsafePointer(to: &addr) {
      $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
        bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
      }
    }
    guard bindResult == 0, listen(fd, backlog) == 0 else {
      close(fd)
      return -1
    }
    return fd
  }

  static func setReceiveTimeout(fd: Int32, timeoutMs: Int) {
    var tv = timeval(
      tv_sec: timeoutMs / 1000,
      tv_usec: __darwin_suseconds_t((timeoutMs % 1000) * 1000)
    )
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
  }

  static func writeAll(fd: Int32, data: Data) -> Bool {
    return data.withUnsafeBytes { raw in
      guard let base = raw.baseAddress else { return true }
      var offset = 0
      while offset < raw.count {
        let written = send(fd, base.advanced(by: offset), raw.count - offset, 0)
        if written <= 0 {
          if errno == EINTR { continue }
          return false
        }
        offset += written
      }
      return true
    }
  }

  static func readExact(fd: Int32, count: Int) -> Data? {
    guard count > 0 else { return Data() }
    var buf = [UInt8](repeating: 0, count: count)
    var offset = 0
    while offset < count {
      let n = buf.withUnsafeMutableBytes { raw -> Int in
        guard let base = raw.baseAddress else { return -1 }
        return recv(fd, base.advanced(by: offset), count - offset, 0)
      }
      if n == 0 { return nil }
      if n < 0 {
        if errno == EINTR { continue }
        return nil
      }
      offset += n
    }
    return Data(buf)
  }

  static func configureClient(fd: Int32) {
    var noSigPipe: Int32 = 1
    setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &noSigPipe, socklen_t(MemoryLayout<Int32>.size))
    var noDelay: Int32 = 1
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &noDelay, socklen_t(MemoryLayout<Int32>.size))
  }
}

/// Guidance audio playback engine matching GuidanceAudioPlayer.kt.
/// Wire format: [u8 format (0=WAV, 1=MP3, 2=CANCEL)][u32 BE length][N bytes clip].
final class GuidanceAudioPlayer: NSObject, AVAudioPlayerDelegate {
  private let lock = NSLock()
  private let queueCondition = NSCondition()
  private var clipQueue: [(UInt8, Data)] = []
  private var running = true
  private var currentPlayer: AVAudioPlayer?
  private var activeDone: DispatchSemaphore?
  private var activeClientFd: Int32 = -1
  private var readerGeneration: UInt64 = 0
  private var workerStarted = false

  func start() {
    lock.lock()
    running = true
    let startWorker = !workerStarted
    workerStarted = true
    lock.unlock()

    if startWorker {
      let thread = Thread { [weak self] in self?.playWorker() }
      thread.name = "guidance-audio-player"
      thread.start()
    }
  }

  func stop() {
    lock.lock()
    running = false
    let fd = activeClientFd
    activeClientFd = -1
    readerGeneration &+= 1
    lock.unlock()

    if fd >= 0 {
      shutdown(fd, SHUT_RDWR)
      close(fd)
    }
    clearQueueAndCancelCurrent()
    queueCondition.lock()
    queueCondition.broadcast()
    queueCondition.unlock()
  }

  func handleClient(fd: Int32) {
    start()
    clearQueueAndCancelCurrent()

    lock.lock()
    let prevFd = activeClientFd
    activeClientFd = fd
    readerGeneration &+= 1
    let gen = readerGeneration
    lock.unlock()

    if prevFd >= 0 {
      shutdown(prevFd, SHUT_RDWR)
      close(prevFd)
    }

    let reader = Thread { [weak self] in
      self?.readLoop(fd: fd, generation: gen)
    }
    reader.name = "guidance-audio-reader"
    reader.start()
  }

  private func clearQueueAndCancelCurrent() {
    queueCondition.lock()
    clipQueue.removeAll()
    queueCondition.unlock()

    lock.lock()
    let player = currentPlayer
    currentPlayer = nil
    let sem = activeDone
    activeDone = nil
    lock.unlock()

    player?.stop()
    sem?.signal()
  }

  private func readLoop(fd: Int32, generation: UInt64) {
    defer {
      lock.lock()
      if activeClientFd == fd && readerGeneration == generation {
        activeClientFd = -1
      }
      lock.unlock()
      close(fd)
    }

    while isActive(generation: generation) {
      guard let header = PosixSocket.readExact(fd: fd, count: 5) else { break }
      let formatByte = header[header.startIndex]
      let length = Int(WireEncoders.readBigEndianU32(header, offset: 1))

      if formatByte == GuidanceAudioFormat.cancel {
        if length > 0 && length <= GuidanceAudioFormat.maxClipBytes {
          _ = PosixSocket.readExact(fd: fd, count: length)
        }
        clearQueueAndCancelCurrent()
        continue
      }

      guard length > 0 && length <= GuidanceAudioFormat.maxClipBytes else {
        NSLog("[GuidanceAudio] rejecting clip with implausible length %d", length)
        break
      }
      guard let payload = PosixSocket.readExact(fd: fd, count: length) else { break }

      queueCondition.lock()
      clipQueue.append((formatByte, payload))
      queueCondition.signal()
      queueCondition.unlock()
    }
  }

  private func isActive(generation: UInt64) -> Bool {
    lock.lock()
    defer { lock.unlock() }
    return running && readerGeneration == generation
  }

  private func playWorker() {
    while true {
      queueCondition.lock()
      while clipQueue.isEmpty && isRunning() {
        queueCondition.wait()
      }
      if !isRunning() && clipQueue.isEmpty {
        queueCondition.unlock()
        return
      }
      let (format, payload) = clipQueue.removeFirst()
      queueCondition.unlock()

      playClipAndWait(format: format, data: payload)
    }
  }

  private func isRunning() -> Bool {
    lock.lock()
    defer { lock.unlock() }
    return running
  }

  private func playClipAndWait(format: UInt8, data: Data) {
    do {
      let session = AVAudioSession.sharedInstance()
      try session.setCategory(.playback, mode: .spokenAudio, options: [.duckOthers])
      try session.setActive(true)

      let ext: String
      switch format {
      case GuidanceAudioFormat.mp3:
        ext = "mp3"
      default:
        ext = "wav"
      }
      let tempURL = FileManager.default.temporaryDirectory
        .appendingPathComponent("blind-guidance-\(UUID().uuidString).\(ext)")
      try data.write(to: tempURL, options: .atomic)
      defer { try? FileManager.default.removeItem(at: tempURL) }

      let player = try AVAudioPlayer(contentsOf: tempURL)
      let done = DispatchSemaphore(value: 0)
      player.delegate = self
      player.prepareToPlay()

      lock.lock()
      currentPlayer = player
      activeDone = done
      lock.unlock()

      if player.play() {
        _ = done.wait(timeout: .now() + .milliseconds(GuidanceAudioFormat.maxClipPlayMs))
      }

      lock.lock()
      if currentPlayer === player {
        currentPlayer = nil
        activeDone = nil
      }
      lock.unlock()
      player.stop()
    } catch {
      NSLog("[GuidanceAudio] playback error: %@", error.localizedDescription)
    }
  }

  func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
    lock.lock()
    let sem = currentPlayer === player ? activeDone : nil
    lock.unlock()
    sem?.signal()
  }

  func audioPlayerDecodeErrorDidOccur(_ player: AVAudioPlayer, error: Error?) {
    NSLog("[GuidanceAudio] decode error: %@", error?.localizedDescription ?? "unknown")
    lock.lock()
    let sem = currentPlayer === player ? activeDone : nil
    lock.unlock()
    sem?.signal()
  }
}

/// TCP server on :9001 with lifecycle independent of capture (AUDIO-12).
final class AudioPlaybackServer {
  private let port: UInt16
  private let player: GuidanceAudioPlayer
  private let lock = NSLock()
  private var _running = false
  private var serverFd: Int32 = -1
  private var thread: Thread?

  var isRunning: Bool {
    lock.lock()
    defer { lock.unlock() }
    return _running
  }

  init(port: UInt16, player: GuidanceAudioPlayer) {
    self.port = port
    self.player = player
  }

  func start() {
    lock.lock()
    if _running {
      lock.unlock()
      return
    }
    _running = true
    lock.unlock()

    player.start()
    let t = Thread { [weak self] in self?.acceptLoop() }
    t.name = "audio-playback-tcp-server"
    thread = t
    t.start()
  }

  func stop() {
    lock.lock()
    _running = false
    let fd = serverFd
    serverFd = -1
    lock.unlock()

    if fd >= 0 {
      shutdown(fd, SHUT_RDWR)
      close(fd)
    }
    player.stop()
    thread = nil
  }

  private func acceptLoop() {
    while isRunning {
      let host = WirelessConfig.shared.bindHost
      let fd = PosixSocket.createListeningSocket(host: host, port: port)
      if fd < 0 {
        NSLog("[AudioPlaybackServer] bind failed on %@:%d; retrying", host, port)
        Thread.sleep(forTimeInterval: 0.5)
        continue
      }
      lock.lock()
      serverFd = fd
      lock.unlock()
      NSLog("[AudioPlaybackServer] listening on %@:%d", host, port)

      while isRunning {
        var clientAddr = sockaddr_storage()
        var addrLen = socklen_t(MemoryLayout<sockaddr_storage>.size)
        let clientFd = withUnsafeMutablePointer(to: &clientAddr) {
          $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
            accept(fd, $0, &addrLen)
          }
        }
        if clientFd < 0 {
          if errno == EINTR && isRunning { continue }
          break
        }
        PosixSocket.configureClient(fd: clientFd)

        if WirelessConfig.shared.enabled, let secret = WirelessConfig.shared.sharedSecret {
          PosixSocket.setReceiveTimeout(fd: clientFd, timeoutMs: ConnectionAuthenticator.authTimeoutMs)
          let ok = ConnectionAuthenticator.authenticateServer(
            secret: secret,
            writeAll: { PosixSocket.writeAll(fd: clientFd, data: $0) },
            readExact: { PosixSocket.readExact(fd: clientFd, count: $0) }
          )
          PosixSocket.setReceiveTimeout(fd: clientFd, timeoutMs: 0)
          if !ok {
            NSLog("[AudioPlaybackServer] rejected unauthenticated wireless audio client")
            close(clientFd)
            continue
          }
        }
        player.handleClient(fd: clientFd)
      }

      lock.lock()
      if serverFd == fd { serverFd = -1 }
      lock.unlock()
      close(fd)
    }
  }
}

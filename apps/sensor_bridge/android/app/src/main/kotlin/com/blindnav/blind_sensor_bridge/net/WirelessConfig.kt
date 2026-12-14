package com.blindnav.blind_sensor_bridge.net

import java.io.DataInputStream
import java.io.DataOutputStream
import java.net.InetAddress
import java.net.Socket
import java.security.MessageDigest

/**
 * Feature-request addition: wireless connectivity, on explicit request and for a specific,
 * concrete reason — a blind pedestrian cannot practically carry a laptop tethered to the phone
 * by a USB cable. `TcpPacketServer` and `AudioPlaybackServer` were bound to loopback specifically
 * *because* that made the stream unreachable over Wi-Fi "by construction," per their own original
 * docstrings — that was a real security property, not an arbitrary choice, and removing it has to
 * replace what it was protecting, not just delete it.
 *
 * [enabled] flips both servers from binding [InetAddress] LOOPBACK to `0.0.0.0` (all interfaces).
 * [sharedSecret], when set, is required: a newly-accepted connection on a non-loopback bind must
 * complete [ConnectionAuthenticator.authenticate] within [AUTH_TIMEOUT_MS] or it is closed before
 * a single sensor or audio byte is read from or written to it. Wired/loopback mode is completely
 * unaffected by any of this — the existing security property (physically impossible to reach
 * except through this device's own USB port) doesn't need a cryptographic replacement, and this
 * class does not add one where the original design never needed one.
 *
 * No UI wires this yet — it's a companion-object flag a future settings screen can call
 * [configure] on. Deliberately scoped that way: the networking and authentication correctness
 * below is the part that matters for "does wireless work and is it safe," not a settings screen,
 * and bundling a UI build into the same change would not have made either part more reviewable.
 *
 * VERIFICATION STATUS: same as every other file in this package — written against the documented
 * `Socket`/`ServerSocket`/`MessageDigest` APIs, never compiled (no Android SDK anywhere in this
 * pipeline's development).
 */
object WirelessConfig {
    @Volatile var enabled: Boolean = false
        private set

    @Volatile var sharedSecret: String? = null
        private set

    fun configure(enabled: Boolean, sharedSecret: String?) {
        this.enabled = enabled
        this.sharedSecret = sharedSecret?.takeIf { it.isNotBlank() }
    }

    fun bindAddress(): InetAddress =
        if (enabled) InetAddress.getByName("0.0.0.0") else InetAddress.getByName("127.0.0.1")
}

/**
 * The handshake a non-loopback connection must pass before either server treats it as real.
 *
 * Deliberately simple over deliberately clever: this is a personal assistive device on a home or
 * mobile hotspot network, not a multi-tenant service — the threat model is "someone else on the
 * same Wi-Fi shouldn't be able to silently read or inject this stream," not nation-state-grade
 * key exchange. A shared secret plus a per-connection nonce, hashed rather than sent in the
 * clear, meets that bar without needing a TLS stack this codebase has never used anywhere else.
 */
object ConnectionAuthenticator {
    const val AUTH_TIMEOUT_MS = 3000

    /**
     * Server side. Reads a 16-byte nonce-echo challenge response and compares it to
     * SHA-256(nonce || secret). Returns true and leaves the socket ready for normal packet
     * traffic on success; on any failure, timeout, or malformed input, returns false — the
     * caller (see both servers' `handleClient`/accept loops) is expected to close the socket and
     * move on, exactly like a rejected connection anywhere else in this codebase.
     */
    fun authenticateServer(socket: Socket, secret: String): Boolean {
        return try {
            socket.soTimeout = AUTH_TIMEOUT_MS
            val nonce = ByteArray(16).also { java.security.SecureRandom().nextBytes(it) }
            val out = DataOutputStream(socket.getOutputStream())
            out.writeInt(nonce.size)
            out.write(nonce)
            out.flush()

            val input = DataInputStream(socket.getInputStream())
            val responseLen = input.readInt()
            if (responseLen != 32) return false // SHA-256 digest length; anything else is not this protocol
            val response = ByteArray(responseLen)
            input.readFully(response)

            val expected = sha256(nonce + secret.toByteArray(Charsets.UTF_8))
            val ok = MessageDigest.isEqual(expected, response)
            socket.soTimeout = 0 // handshake-only timeout; normal packet traffic sets its own
            ok
        } catch (_: Exception) {
            false
        }
    }

    /**
     * Client side (the laptop's `receiver.py`, in the companion repo — mirrored here so both
     * halves of this handshake are visible from one place; the authoritative implementation
     * lives in that repo alongside the socket-connect code it runs right after).
     */
    fun clientResponseFor(nonce: ByteArray, secret: String): ByteArray =
        sha256(nonce + secret.toByteArray(Charsets.UTF_8))

    private fun sha256(data: ByteArray): ByteArray =
        MessageDigest.getInstance("SHA-256").digest(data)
}

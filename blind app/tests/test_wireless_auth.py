"""Feature-request addition: real, executed tests for the wireless-mode authentication
handshake — both the pure hashing function and the client half against an actual socket server
standing in for AudioPlaybackServer/TcpPacketServer's Kotlin-side authenticateServer(). The
Kotlin side itself cannot be run here (no Android SDK, per every other verification-status note
in this pass); this is what actually can be, and is.

    py -m unittest discover -s tests
"""
from __future__ import annotations

import hashlib
import os
import socket
import struct
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from receiver import ConnectionAuthenticator, SocketSource  # noqa: E402


class FakeAuthenticatingServer:
    """Stands in for ConnectionAuthenticator.kt's authenticateServer(): issues a nonce, checks
    the SHA-256(nonce || secret) response, accepts or rejects. A real server, a real socket —
    not a mock of SocketSource's own logic, which would prove nothing about whether the two
    sides actually agree on a wire format.
    """

    def __init__(self, secret: str, send_correct_response: bool = True):
        self.secret = secret
        self.send_correct_response = send_correct_response
        self.accepted = False
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.bind(("127.0.0.1", 0))
        self.port = self._server.getsockname()[1]
        self._server.listen(1)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        self._server.settimeout(3.0)
        try:
            conn, _ = self._server.accept()
        except socket.timeout:
            return
        with conn:
            nonce = os.urandom(16)
            conn.sendall(struct.pack(">I", len(nonce)) + nonce)
            try:
                resp_len = struct.unpack(">I", self._recv_exact(conn, 4))[0]
                response = self._recv_exact(conn, resp_len)
            except (ConnectionError, struct.error):
                return
            expected = hashlib.sha256(nonce + self.secret.encode("utf-8")).digest()
            self.accepted = (response == expected)

    @staticmethod
    def _recv_exact(conn, n):
        buf = b""
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("closed mid-handshake")
            buf += chunk
        return buf

    def join(self):
        self._thread.join(timeout=3.0)

    def close(self):
        self._server.close()


class TestConnectionAuthenticatorPureFunction(unittest.TestCase):
    def test_response_is_sha256_of_nonce_and_secret(self):
        nonce = b"\x01" * 16
        response = ConnectionAuthenticator.response_for(nonce, "correct-horse-battery-staple")
        self.assertEqual(response, hashlib.sha256(nonce + b"correct-horse-battery-staple").digest())
        self.assertEqual(len(response), 32)

    def test_different_secrets_give_different_responses(self):
        nonce = b"\x02" * 16
        a = ConnectionAuthenticator.response_for(nonce, "secret-a")
        b = ConnectionAuthenticator.response_for(nonce, "secret-b")
        self.assertNotEqual(a, b)

    def test_different_nonces_give_different_responses(self):
        secret = "same-secret"
        a = ConnectionAuthenticator.response_for(b"\x00" * 16, secret)
        b = ConnectionAuthenticator.response_for(b"\xff" * 16, secret)
        self.assertNotEqual(a, b)


class TestSocketSourceAuthenticatesAgainstARealServer(unittest.TestCase):
    def test_correct_secret_is_accepted(self):
        server = FakeAuthenticatingServer(secret="shared-secret-123")
        try:
            with SocketSource(host="127.0.0.1", port=server.port,
                               shared_secret="shared-secret-123") as src:
                self.assertIsNotNone(src._sock)
            server.join()
            self.assertTrue(server.accepted)
        finally:
            server.close()

    def test_wrong_secret_is_rejected_by_the_server(self):
        """SocketSource itself doesn't learn the server rejected it until the next read fails
        (the server just closes without a valid packet stream) — what this proves is narrower
        and just as important: two sides with DIFFERENT secrets do not produce matching
        responses, so the server's own accept/reject logic actually discriminates.
        """
        server = FakeAuthenticatingServer(secret="real-secret")
        try:
            with SocketSource(host="127.0.0.1", port=server.port,
                               shared_secret="wrong-guess") as src:
                self.assertIsNotNone(src._sock)
            server.join()
            self.assertFalse(server.accepted)
        finally:
            server.close()

    def test_no_secret_configured_skips_handshake_entirely(self):
        """Wired-mode behaviour must be completely unchanged: no secret means no handshake
        attempt at all, not a handshake with an empty secret.
        """
        plain_server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        plain_server.bind(("127.0.0.1", 0))
        port = plain_server.getsockname()[1]
        plain_server.listen(1)
        accepted = threading.Event()

        def accept_once():
            conn, _ = plain_server.accept()
            accepted.set()
            conn.close()

        t = threading.Thread(target=accept_once, daemon=True)
        t.start()
        try:
            with SocketSource(host="127.0.0.1", port=port) as src:  # no shared_secret at all
                self.assertIsNotNone(src._sock)
            self.assertTrue(accepted.wait(timeout=2.0))
        finally:
            plain_server.close()


if __name__ == "__main__":
    unittest.main()

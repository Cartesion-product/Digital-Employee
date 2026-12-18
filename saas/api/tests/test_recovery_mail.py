"""SMTP relay authentication over a locally trusted STARTTLS session."""

import base64
import ipaddress
import ssl
import socketserver
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from saas_api.auth.recovery import RecoveryMail


class AuthenticatedSMTPHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"220 localhost ESMTP test relay\r\n")
        while line := self.rfile.readline():
            command = line.decode("ascii").rstrip("\r\n")
            verb, _, argument = command.partition(" ")
            verb = verb.upper()
            self.server.protocol.append(verb)
            if verb == "EHLO":
                self.wfile.write(b"250-localhost\r\n")
                if not isinstance(self.connection, ssl.SSLSocket):
                    self.wfile.write(b"250-STARTTLS\r\n250 SIZE 1000000\r\n")
                else:
                    self.wfile.write(b"250-AUTH PLAIN\r\n250 SIZE 1000000\r\n")
            elif verb == "STARTTLS":
                self.wfile.write(b"220 Ready to start TLS\r\n")
                self.connection = self.server.ssl_context.wrap_socket(self.connection, server_side=True)
                self.rfile = self.connection.makefile("rb")
                self.wfile = self.connection.makefile("wb", buffering=0)
            elif verb == "AUTH" and argument.startswith("PLAIN "):
                fields = base64.b64decode(argument.partition(" ")[2]).split(b"\0")
                self.server.credentials.append((fields[-2].decode(), fields[-1].decode()))
                self.wfile.write(b"235 2.7.0 Authentication successful\r\n")
            elif verb == "MAIL":
                if not self.server.credentials:
                    self.wfile.write(b"530 5.7.0 Authentication required\r\n")
                else:
                    self.server.commands.append("MAIL")
                    self.wfile.write(b"250 2.1.0 Sender accepted\r\n")
            elif verb == "RCPT":
                self.server.commands.append("RCPT")
                self.wfile.write(b"250 2.1.5 Recipient accepted\r\n")
            elif verb == "DATA":
                self.server.commands.append("DATA")
                self.wfile.write(b"354 End data with <CR><LF>.<CR><LF>\r\n")
                content = []
                while data_line := self.rfile.readline():
                    if data_line == b".\r\n":
                        break
                    content.append(data_line)
                self.server.messages.append(b"".join(content).decode("utf-8"))
                self.wfile.write(b"250 2.0.0 Message accepted\r\n")
            elif verb == "QUIT":
                self.wfile.write(b"221 2.0.0 Bye\r\n")
                return
            else:
                self.wfile.write(b"250 2.0.0 OK\r\n")


class AuthenticatedSMTPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, handler, ssl_context):
        super().__init__(address, handler)
        self.ssl_context = ssl_context
        self.credentials = []
        self.commands = []
        self.messages = []
        self.protocol = []


@pytest.fixture
def smtp_relay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(UTC) - timedelta(minutes=1))
        .not_valid_after(datetime.now(UTC) + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([
            x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        ]), critical=False)
        .sign(key, hashes.SHA256())
    )
    certificate_path = tmp_path / "smtp-cert.pem"
    key_path = tmp_path / "smtp-key.pem"
    certificate_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ))
    monkeypatch.setenv("SSL_CERT_FILE", str(certificate_path))
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(certificate_path, key_path)
    server = AuthenticatedSMTPServer(("127.0.0.1", 0), AuthenticatedSMTPHandler, server_context)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("SAAS_SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SAAS_SMTP_PORT", str(server.server_address[1]))
    monkeypatch.setenv("SAAS_SMTP_STARTTLS", "1")
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_smtp_authentication_uses_verified_starttls_before_delivering(smtp_relay, monkeypatch):
    monkeypatch.setenv("SAAS_SMTP_USERNAME", "zeroth-relay@example.test")
    monkeypatch.setenv("SAAS_SMTP_PASSWORD", "relay-secret")

    mail = RecoveryMail.from_env()
    assert mail is not None
    mail.send("person@example.test", "one-time-token")

    assert smtp_relay.credentials == [("zeroth-relay@example.test", "relay-secret")]
    assert smtp_relay.commands == ["MAIL", "RCPT", "DATA"]
    assert smtp_relay.protocol.index("STARTTLS") < smtp_relay.protocol.index("AUTH")
    assert "To: person@example.test" in smtp_relay.messages[0]
    assert "one-time-token" in smtp_relay.messages[0]
    assert "relay-secret" not in smtp_relay.messages[0]
    assert "relay-secret" not in repr(mail)


def test_smtp_authentication_rejects_incomplete_credentials(monkeypatch):
    monkeypatch.setenv("SAAS_SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SAAS_SMTP_USERNAME", "zeroth-relay@example.test")
    monkeypatch.delenv("SAAS_SMTP_PASSWORD", raising=False)

    with pytest.raises(RuntimeError, match="both SAAS_SMTP_USERNAME and SAAS_SMTP_PASSWORD"):
        RecoveryMail.from_env()


def test_smtp_authentication_requires_starttls(monkeypatch):
    monkeypatch.setenv("SAAS_SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SAAS_SMTP_USERNAME", "zeroth-relay@example.test")
    monkeypatch.setenv("SAAS_SMTP_PASSWORD", "relay-secret")
    monkeypatch.setenv("SAAS_SMTP_STARTTLS", "0")

    with pytest.raises(RuntimeError, match="SMTP AUTH requires STARTTLS"):
        RecoveryMail.from_env()

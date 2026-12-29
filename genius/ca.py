"""The door's own certificate, trusted only inside the assistant's computer."""

from __future__ import annotations

import datetime as dt
import os
import ssl
import tempfile
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

PEM = serialization.Encoding.PEM


def _pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def _name(text: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])


class Authority:
    """The key stays in `private`, and only `ca.pem` goes to `shared`."""

    def __init__(self, private: Path, shared: Path) -> None:
        key_file, cert_file = private / "ca.key", shared / "ca.pem"
        if key_file.exists() and cert_file.exists():
            loaded = serialization.load_pem_private_key(key_file.read_bytes(), None)
            assert isinstance(loaded, ec.EllipticCurvePrivateKey)
            self.key, self.cert = loaded, x509.load_pem_x509_certificate(cert_file.read_bytes())
        else:
            self.key = ec.generate_private_key(ec.SECP256R1())
            self.cert = self._sign(_name("Genius door"), self.key.public_key(), None, 3650)
            handle = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(handle, "wb") as file:
                file.write(_pem(self.key))
            cert_file.write_bytes(self.cert.public_bytes(PEM))
        self._contexts: dict[str, ssl.SSLContext] = {}

    def _sign(
        self, subject: x509.Name, public: ec.EllipticCurvePublicKey, host: str | None, days: int
    ) -> x509.Certificate:
        now = dt.datetime.now(dt.UTC)
        issuer = subject if host is None else self.cert.subject
        made = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(public)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=days))
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(public), False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()), False)
        )
        if host is None:
            made = made.add_extension(x509.BasicConstraints(True, None), True).add_extension(
                x509.KeyUsage(True, False, False, False, False, True, True, False, False), True
            )
        else:
            made = made.add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), False)
        return made.sign(self.key, hashes.SHA256())

    def context(self, host: str) -> ssl.SSLContext:
        if host not in self._contexts:
            key = ec.generate_private_key(ec.SECP256R1())
            cert = self._sign(_name(host[:60]), key.public_key(), host, 30)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.set_alpn_protocols(["http/1.1"])
            with tempfile.NamedTemporaryFile(suffix=".pem") as file:
                file.write(_pem(key) + cert.public_bytes(PEM))
                file.flush()
                context.load_cert_chain(file.name)
            self._contexts[host] = context
        return self._contexts[host]

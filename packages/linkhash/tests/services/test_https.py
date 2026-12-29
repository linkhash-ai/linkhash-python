"""An https address is reached over TLS, and only a service whose certificate this machine trusts is sent anything: a
request carries the enrollment token, the instance's JWT or a decision token. Each against a stand-in service on this
machine that keeps what it receives."""

import datetime

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from support.http_service import HttpService

from linkhash.core.errors import EngineUnavailable
from linkhash.core.services.protocol import http_sender

HEADERS = {"Authorization": "Bearer the-instance-s-jwt"}


@pytest.fixture
def certificate(tmp_path) -> str:
    """A PEM file with a certificate for localhost that nobody but itself vouches for, and its key."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now, day = datetime.datetime.now(datetime.UTC), datetime.timedelta(days=1)
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - day)
        .not_valid_after(now + day)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    path = tmp_path / "service.pem"
    path.write_bytes(
        made.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return str(path)


@pytest.fixture
def service(certificate, monkeypatch):
    for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR"):
        monkeypatch.delenv(name, raising=False)
    running = HttpService(certificate=certificate)
    yield running
    running.stop()


def test_a_service_whose_certificate_isn_t_trusted_is_sent_nothing(service):
    """Catches a certificate left unchecked: whoever answers at the address would be handed the token."""
    with pytest.raises(EngineUnavailable, match="SSLCertVerificationError"):
        http_sender(service.url, 5)("POST", "/v1/answer", b"{}", HEADERS)
    assert service.received == [] and service.authorized == []


def test_a_service_whose_certificate_is_trusted_is_reached(service, certificate, monkeypatch):
    """The other half: the refusal above is the certificate's, and https works. Its name counts too: the same
    certificate isn't 127.0.0.1's."""
    monkeypatch.setenv("SSL_CERT_FILE", certificate)  # what this machine trusts, as OpenSSL reads it
    assert http_sender(service.url, 5)("POST", "/v1/answer", b"{}", HEADERS) == (200, {"n": 1})
    assert service.authorized == [HEADERS["Authorization"]]
    with pytest.raises(EngineUnavailable, match="SSLCertVerificationError"):
        http_sender(f"https://127.0.0.1:{service.port}", 5)("POST", "/v1/answer", b"{}", HEADERS)
    assert service.received == ["/v1/answer"]


def test_an_https_address_is_never_spoken_to_in_the_clear():
    """The service here speaks plain HTTP, so it can read whatever isn't encrypted. Catches a request to an https
    address sent without TLS: this service would have the token, and would have answered."""
    plain = HttpService()
    try:
        with pytest.raises(EngineUnavailable, match="SSL"):
            http_sender(plain.url.replace("http://", "https://"), 5)("POST", "/v1/answer", b"{}", HEADERS)
        assert plain.received == [] and plain.authorized == []
    finally:
        plain.stop()

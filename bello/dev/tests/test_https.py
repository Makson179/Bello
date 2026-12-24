"""Bello's HTTPS: Python's CA certificates first, else the operating system's trust store; never unverified.

Offline: urllib's urlopen is replaced and answers by the context it is given,
except in the last tests, which make real TLS handshakes with a local server
and a made-up certificate authority generated for the test.
"""

from __future__ import annotations

import datetime
import http.server
import ipaddress
import ssl
import sys
import threading
import urllib.error
import urllib.request

import pytest

from supervisor import https

URL = "https://downloads.example.test/made-up/file.bin"


def _verify_failure(message="unable to get local issuer certificate"):
    error = ssl.SSLCertVerificationError(1, f"[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: {message}")
    error.verify_code, error.verify_message = 20, message
    return error


class Opener:
    """Stands in for urllib.request.urlopen: answers by context, records which context each attempt used."""

    def __init__(self, monkeypatch, *, default, system):
        self.outcomes = {"default": default, "system": system}
        self.attempts: list[str] = []
        self.system = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        monkeypatch.setattr(https.urllib.request, "urlopen", self)
        monkeypatch.setattr(https, "_system_context", lambda: self.system)

    def __call__(self, request, *, timeout, context):
        # Verification is never turned off, whichever context is used.
        assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
        assert request.full_url == URL and timeout == 7
        kind = "system" if context is self.system else "default"
        self.attempts.append(kind)
        outcome = self.outcomes[kind]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _open():
    return https.urlopen(urllib.request.Request(URL), timeout=7)


@pytest.fixture
def certificates(monkeypatch):
    """Whether Python's default context has CA certificates."""
    def set(present):
        monkeypatch.setattr(https, "_has_ca_certificates", lambda context: present)
    return set


def test_pythons_own_certificates_come_first(monkeypatch, certificates):
    certificates(True)
    opener = Opener(monkeypatch, default="response", system=AssertionError("not needed"))
    assert _open() == "response"
    assert opener.attempts == ["default"]


def test_without_ca_certificates_the_operating_systems_trust_store_is_used(monkeypatch, certificates):
    certificates(False)
    opener = Opener(monkeypatch, default=AssertionError("no certificates to verify with"), system="response")
    assert _open() == "response"
    assert opener.attempts == ["system"]


def test_a_failed_verification_is_retried_with_the_operating_systems_trust_store(monkeypatch, certificates):
    certificates(True)
    opener = Opener(monkeypatch, default=urllib.error.URLError(_verify_failure()), system="response")
    assert _open() == "response"
    assert opener.attempts == ["default", "system"]


@pytest.mark.parametrize("failure", [
    urllib.error.URLError("temporary failure in name resolution"),
    urllib.error.URLError(ConnectionRefusedError(61, "Connection refused")),
    urllib.error.URLError(ssl.SSLError(1, "[SSL: WRONG_VERSION_NUMBER] wrong version number")),
    urllib.error.HTTPError(URL, 404, "Not Found", {}, None),
    TimeoutError(),
], ids=["dns", "refused", "other-tls-error", "http-404", "timeout"])
def test_other_failures_are_urllibs_own_and_not_retried(monkeypatch, certificates, failure):
    certificates(True)
    opener = Opener(monkeypatch, default=failure, system="response")
    with pytest.raises(type(failure)) as caught:
        _open()
    assert caught.value is failure and not isinstance(caught.value, https.CertificateError)
    assert opener.attempts == ["default"]


@pytest.mark.parametrize("present", [True, False], ids=["python-certificates", "no-python-certificates"])
def test_a_certificate_neither_trust_store_verifies_is_named_with_its_fix(monkeypatch, certificates, present):
    certificates(present)
    system_failure = _verify_failure("certificate is not trusted")
    opener = Opener(monkeypatch, default=urllib.error.URLError(_verify_failure()),
                    system=urllib.error.URLError(system_failure))
    with pytest.raises(https.CertificateError) as caught:
        _open()
    error = caught.value
    assert opener.attempts == (["default", "system"] if present else ["system"])
    assert isinstance(error, urllib.error.URLError) and error.reason is system_failure
    assert error.host == "downloads.example.test" and error.detail == "certificate is not trusted"
    version = f"{sys.version_info[0]}.{sys.version_info[1]}"
    assert str(error) == (
        "certificate problem: the HTTPS certificate of downloads.example.test could not be verified "
        "(certificate is not trusted); to fix it, run \"Install Certificates.command\" for a python.org Python "
        f"(in /Applications/Python {version} on macOS), or set SSL_CERT_FILE to a file of trusted CA certificates")
    assert "region" not in str(error)


def test_without_truststore_pythons_own_failure_is_named_as_a_certificate_problem(monkeypatch):
    monkeypatch.setitem(sys.modules, "truststore", None)  # import truststore -> ImportError
    assert https._system_context() is None
    for present in (True, False):
        monkeypatch.setattr(https, "_has_ca_certificates", lambda context: present)
        attempts = []

        def fail(request, *, timeout, context):
            assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
            attempts.append(context)
            raise urllib.error.URLError(_verify_failure())

        monkeypatch.setattr(https.urllib.request, "urlopen", fail)
        with pytest.raises(https.CertificateError, match="unable to get local issuer certificate"):
            _open()
        assert len(attempts) == 1  # Python's own context, once


def test_the_operating_systems_context_is_truststores_and_verifies():
    truststore = pytest.importorskip("truststore")
    context = https._system_context()
    assert isinstance(context, truststore.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


def test_ca_certificates_are_counted_or_found_in_a_ca_directory(monkeypatch):
    empty = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    paths = ssl.get_default_verify_paths()
    monkeypatch.setattr(https.ssl, "get_default_verify_paths", lambda: paths._replace(capath=None))
    assert not https._has_ca_certificates(empty)
    monkeypatch.setattr(https.ssl, "get_default_verify_paths", lambda: paths._replace(capath="/made-up/certs"))
    assert https._has_ca_certificates(empty)


def test_the_truststore_dependency_covers_every_python_bello_supports():
    from pathlib import Path
    import tomllib

    from packaging.markers import default_environment
    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet

    project = tomllib.loads((Path(__file__).resolve().parents[2] / "pyproject.toml").read_text(encoding="utf-8"))
    found = [Requirement(raw) for raw in project["project"]["dependencies"] if Requirement(raw).name == "truststore"]
    assert len(found) == 1 and str(found[0].specifier) == ">=0.10.5"
    # truststore 0.10.5 requires Python >= 3.10, and its marker says exactly that.
    assert str(found[0].marker) == 'python_version >= "3.10"'
    supported = SpecifierSet(project["project"]["requires-python"])
    classifiers = [c.rsplit(" :: ", 1)[1] for c in project["project"]["classifiers"]
                   if c.startswith("Programming Language :: Python :: 3.")]
    assert classifiers and all(version in supported for version in classifiers)
    for version in [*classifiers, "3.15"]:
        for sys_platform, machine in (("darwin", "arm64"), ("darwin", "x86_64"), ("linux", "x86_64"),
                                      ("linux", "aarch64"), ("win32", "AMD64"), ("win32", "ARM64")):
            environment = {**default_environment(), "python_version": version, "python_full_version": f"{version}.0",
                           "sys_platform": sys_platform, "platform_machine": machine}
            assert found[0].marker.evaluate(environment)


# Real handshakes with a local server: a made-up certificate authority, generated here.

def _authority(tmp_path):
    pytest.importorskip("cryptography")
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.datetime.now(datetime.timezone.utc)
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Made-up Test Authority")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number())
          .not_valid_before(now - datetime.timedelta(hours=1)).not_valid_after(now + datetime.timedelta(hours=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                       data_encipherment=False, key_agreement=False, key_cert_sign=True,
                                       crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
          .sign(ca_key, hashes.SHA256()))
    leaf = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])).issuer_name(ca_name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(hours=1)).not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                           critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                         crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    (tmp_path / "authority.pem").write_bytes(ca.public_bytes(pem))
    (tmp_path / "server.pem").write_bytes(leaf.public_bytes(pem) + key.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return tmp_path / "authority.pem", tmp_path / "server.pem"


@pytest.fixture
def server(tmp_path, monkeypatch):
    authority, chain = _authority(tmp_path)
    # Straight to this local server, whatever proxy the environment or the system settings name.
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setenv("NO_PROXY", "*")

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"made-up payload\n"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    class Server(http.server.ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            pass  # the refused handshakes are the point

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(chain)
    httpd = Server(("127.0.0.1", 0), Handler)
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"https://127.0.0.1:{httpd.server_address[1]}/file.bin", authority
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


def test_a_real_untrusted_certificate_is_refused_by_both_trust_stores(server, monkeypatch):
    pytest.importorskip("truststore")
    url, _ = server
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    contexts = []
    real = urllib.request.urlopen

    def recording(request, *, timeout, context):
        contexts.append(type(context).__module__)
        return real(request, timeout=timeout, context=context)

    monkeypatch.setattr(https.urllib.request, "urlopen", recording)
    with pytest.raises(https.CertificateError) as caught:
        https.urlopen(urllib.request.Request(url), timeout=10)
    assert caught.value.host == "127.0.0.1" and "certificate problem" in str(caught.value)
    assert contexts[-1].startswith("truststore")  # the operating system had its say too


def test_a_real_certificate_from_ssl_cert_file_verifies_with_pythons_context(server, monkeypatch):
    url, authority = server
    monkeypatch.setenv("SSL_CERT_FILE", str(authority))
    monkeypatch.setattr(https, "_system_context", lambda: pytest.fail("Python's own context verifies this"))
    with https.urlopen(urllib.request.Request(url), timeout=10) as response:
        assert response.read() == b"made-up payload\n"

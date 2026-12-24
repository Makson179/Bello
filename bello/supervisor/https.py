"""HTTPS for Bello's downloads and update check, with every server certificate verified.

Python's default SSL context comes first: the CA certificates of SSL_CERT_FILE,
of the OpenSSL build, or of Windows' certificate stores. python.org's macOS
Python has none of its own until its "Install Certificates.command" runs. Where
that context has no CA certificates, or a certificate fails verification with
it, the operating system's trust store verifies the connection instead, through
the pure-Python ``truststore`` package (the macOS keychain, Windows' certificate
store, the system CA bundle on Linux). Verification is never turned off, and
Bello carries no certificates of its own. Callers keep their own size and
SHA-256 checks of what they download.
"""

from __future__ import annotations

import ssl
import sys
from typing import Iterator
import urllib.error
import urllib.request
from urllib.parse import urlsplit


CERTIFICATE_FIX = (
    'run "Install Certificates.command" for a python.org Python '
    f"(in /Applications/Python {sys.version_info[0]}.{sys.version_info[1]} on macOS), "
    "or set SSL_CERT_FILE to a file of trusted CA certificates"
)


class CertificateError(urllib.error.URLError):
    """A server certificate that failed verification, with the operating system's trust store too where available."""

    def __init__(self, host: str, reason: ssl.SSLCertVerificationError):
        super().__init__(reason)
        self.host = host

    @property
    def detail(self) -> str:
        """How verification failed, in OpenSSL's or the operating system's words."""
        return getattr(self.reason, "verify_message", None) or str(self.reason)

    def __str__(self) -> str:
        return (f"certificate problem: the HTTPS certificate of {self.host} could not be verified ({self.detail}); "
                f"to fix it, {CERTIFICATE_FIX}")


def urlopen(request: urllib.request.Request, *, timeout: float):
    """urllib's urlopen with Python's CA certificates, else the operating system's (see the module docstring).

    A certificate that neither verifies raises CertificateError; every other error is urllib's own.
    """
    failure = None
    for context in _contexts():
        try:
            return urllib.request.urlopen(request, timeout=timeout, context=context)
        except urllib.error.URLError as error:
            if not isinstance(error.reason, ssl.SSLCertVerificationError):
                raise
            failure = error
    raise CertificateError(urlsplit(request.full_url).hostname or request.full_url, failure.reason) from failure


def _contexts() -> Iterator[ssl.SSLContext]:
    """Python's default context where it has CA certificates, then the operating system's trust store."""
    default = ssl.create_default_context()
    has_certificates = _has_ca_certificates(default)
    if has_certificates:
        yield default
    system = _system_context()
    if system is not None:
        yield system
    elif not has_certificates:
        # Nothing else to verify with: Python's context fails, and that is reported as a certificate problem.
        yield default


def _has_ca_certificates(context: ssl.SSLContext) -> bool:
    # A CA directory's certificates are read only when needed, so they are not counted yet.
    return context.cert_store_stats()["x509_ca"] > 0 or ssl.get_default_verify_paths().capath is not None


def _system_context() -> ssl.SSLContext | None:
    """A context verifying with the operating system's trust store; None where truststore is not installed."""
    try:
        import truststore
    except ImportError:
        return None
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)

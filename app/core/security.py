import hashlib
import hmac
from urllib.parse import urlsplit

from starlette.types import ASGIApp, Message, Receive, Scope, Send


def hash_ip(ip_address: str | None, secret: str) -> str:
    """Return a keyed digest; never retain or log the source address."""
    return hmac.new(secret.encode("utf-8"), (ip_address or "unknown").encode("utf-8"), hashlib.sha256).hexdigest()


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp, analytics_script_url: str | None = None, analytics_api_origin: str | None = None):
        self.app = app
        self.script_origin = self._origin(analytics_script_url)
        self.api_origin = self._origin(analytics_api_origin)

    @staticmethod
    def _origin(url: str | None) -> str | None:
        if not url:
            return None
        parsed = urlsplit(url)
        return f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme == "https" and parsed.netloc else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_headers(message: Message) -> None:
            if scope["type"] == "http" and message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                state = scope.get("state") or {}
                nonce = state.get("csp_nonce")
                script_sources = ["'self'"]
                if nonce:
                    script_sources.append(f"'nonce-{nonce}'")
                if self.script_origin:
                    script_sources.append(self.script_origin)
                connect_sources = ["'self'"]
                if self.api_origin:
                    connect_sources.append(self.api_origin)
                csp = (
                    "default-src 'self'; script-src " + " ".join(script_sources) +
                    "; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                    "font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; connect-src " +
                    " ".join(connect_sources) +
                    "; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
                )
                headers.extend([
                    (b"content-security-policy", csp.encode("ascii")),
                    (b"strict-transport-security", b"max-age=31536000; includeSubDomains"),
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"strict-origin-when-cross-origin"),
                    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
                ])
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)

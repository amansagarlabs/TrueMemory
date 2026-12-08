"""Small production runtime guards kept independent of app initialization."""
from urllib.parse import urlsplit


def validate_cors_origins(environment: str, origins: list[str]) -> None:
    if environment not in {"prod", "production", "staging"}:
        return
    if not origins:
        raise RuntimeError("production CORS_ORIGINS requires explicit HTTPS origins")
    for origin in origins:
        try:
            parsed = urlsplit(origin)
            valid = (
                parsed.scheme == "https" and bool(parsed.hostname)
                and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
                and "*" not in origin and not parsed.path and not parsed.query
                and not parsed.fragment and parsed.username is None
                and parsed.password is None
            )
            parsed.port  # Reject malformed or out-of-range ports.
        except ValueError:
            valid = False
        if not valid:
            # Do not echo a malformed origin, which may contain credentials.
            raise RuntimeError("production CORS_ORIGINS must contain only explicit HTTPS origins without paths")


def require_postgres_for_production(settings, *, postgres_available: bool) -> None:
    if settings.environment in {"production", "staging"} and not postgres_available:
        raise RuntimeError(
            "PostgreSQL is unavailable in production; refusing local SQLite fallback."
        )

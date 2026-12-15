import hashlib

from django.core.cache import cache
from django.core.exceptions import ValidationError

from .identifiers import parse_identifier

MAX_ATTEMPTS = 5
WINDOW_SECONDS = 15 * 60


def _key(identifier, request):
    try:
        kind, value = parse_identifier(identifier)
        canonical = f"{kind}:{value}"
    except ValidationError:
        canonical = (identifier or "").strip().lower()
    ip = (request.META.get("REMOTE_ADDR") if request is not None else None) or "unknown"
    digest = hashlib.sha256(f"{canonical}|{ip}".encode()).hexdigest()
    return f"pfms-login-fail:{digest}"


def is_blocked(identifier, request):
    return cache.get(_key(identifier, request), 0) >= MAX_ATTEMPTS


def register_failure(identifier, request):
    key = _key(identifier, request)
    cache.add(key, 0, WINDOW_SECONDS)
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, WINDOW_SECONDS)


def clear(identifier, request):
    cache.delete(_key(identifier, request))

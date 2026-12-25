"""Atomic, first-request-anchored fixed-window counters (Redis 7)."""
from dataclasses import dataclass
import hashlib
import ipaddress
from typing import Literal, Protocol

Policy = Literal["rag", "login", "register", "refresh"]
POLICIES = frozenset(("rag", "login", "register", "refresh"))
PREFIX = "cybershield:ratelimit:v1"

# No user data is interpolated into Lua. The first request creates a key
# with an expiration atomically; subsequent accepted requests increment it.
# Denied attempts never increment or extend the window.
SCRIPT = """
local key = KEYS[1]
local limit = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local raw = redis.call('GET', key)
if not raw then
    redis.call('SET', key, '1', 'PX', window)
    return {1, limit - 1, window}
end
local count = tonumber(raw)
local ttl = redis.call('PTTL', key)
if not count or count < 1 or math.floor(count) ~= count or ttl < 0 then
    return redis.error_reply('invalid rate limiter state')
end
if count >= limit then
    return {0, 0, ttl}
end
count = redis.call('INCR', key)
return {1, limit - count, ttl}
"""


class RedisEvaluator(Protocol):
    def eval(self, script: str, numkeys: int, *keys_and_args): ...


@dataclass(frozen=True)
class RateDecision:
    allowed: bool
    remaining: int
    retry_after_seconds: int


def rate_key(policy: Policy, identity: str) -> str:
    if policy not in POLICIES or not identity or len(identity) > 256:
        raise ValueError("Invalid rate-limit key input")
    # Hashing avoids cleartext IPs/user IDs in key names; not anonymization.
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return f"{PREFIX}:{policy}:{digest}"


def peer_identity(host: str | None) -> str:
    """Canonical socket peer, not arbitrary X-Forwarded-For headers."""
    if host is None:
        return "unknown-peer"
    try:
        ip = ipaddress.ip_address(host)
        if isinstance(ip, ipaddress.IPv6Address):
            if ip.ipv4_mapped is not None:
                return str(ip.ipv4_mapped)
            # Aggregate IPv6 privacy addresses within the same /64.
            return str(ipaddress.ip_network((ip, 64), strict=False))
        return str(ip)
    except ValueError:
        return "unknown-peer"


def consume(client: RedisEvaluator, policy: Policy, identity: str,
            *, limit: int, window_seconds: int) -> RateDecision:
    if not 1 <= limit <= 10000 or not 1 <= window_seconds <= 86400:
        raise ValueError("Invalid rate limit policy")
    reply = client.eval(SCRIPT, 1, rate_key(policy, identity), limit, window_seconds * 1000)
    if (not isinstance(reply, (tuple, list)) or len(reply) != 3
            or any(type(value) is not int for value in reply)):
        raise ValueError("Invalid rate limiter response")
    allowed, remaining, ttl = reply
    if (allowed not in (0, 1) or not 0 <= remaining < limit
            or not 0 <= ttl <= 86400000 or (not allowed and remaining != 0)):
        raise ValueError("Invalid rate limiter response")
    return RateDecision(bool(allowed), remaining, max(1, (ttl + 999) // 1000))

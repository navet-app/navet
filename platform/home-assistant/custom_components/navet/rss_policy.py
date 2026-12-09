from __future__ import annotations

from collections.abc import Iterable
import ipaddress


def is_public_address(address: str) -> bool:
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    parsed = getattr(parsed, "ipv4_mapped", None) or parsed
    return (
        parsed.is_global
        and not parsed.is_multicast
        and not getattr(parsed, "is_site_local", False)
    )


def is_blocked_hostname(hostname: str) -> bool:
    normalized = hostname.lower().removesuffix(".")
    if ":" in normalized or normalized.replace(".", "").isdigit():
        return not is_public_address(normalized)
    return normalized == "localhost" or normalized.endswith((".localhost", ".local"))


def require_public_addresses(addresses: Iterable[str]) -> None:
    if not all(is_public_address(address) for address in addresses):
        raise OSError("Private feed hosts are not allowed")

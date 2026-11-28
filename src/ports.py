from __future__ import annotations

RESERVED_RANGES = ((8000, 9200),)
RESERVED_PORTS = {13333}
DEFAULT_INTEGRATION_PORT = 9311
DEFAULT_HTTP_PORT = 9312


def validate_port(port: int | str, *, name: str = "port", allow_reserved: bool = False) -> int:
    try:
        value = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if not 1 <= value <= 65535:
        raise ValueError(f"{name} must be between 1 and 65535")
    if not allow_reserved and (value in RESERVED_PORTS or any(start <= value <= end for start, end in RESERVED_RANGES)):
        raise ValueError(f"{name} {value} is reserved by Unfolded Circle")
    return value


def resolve_integration_port(assigned_port: str | None) -> int:
    """Honor the Core-managed API port, but validate standalone defaults normally.

    UC_INTEGRATION_HTTP_PORT is the runtime override provided by the Core
    supervisor for installed integrations. The independent web server must
    continue to reject UC-reserved ports.
    """
    if assigned_port is not None:
        return validate_port(assigned_port, name="Integration API port", allow_reserved=True)
    return validate_port(DEFAULT_INTEGRATION_PORT, name="Integration API port")

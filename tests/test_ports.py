import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from ports import resolve_integration_port, validate_port


def test_default_ports_are_allowed():
    assert validate_port(9311) == 9311
    assert validate_port(9312) == 9312


@pytest.mark.parametrize("port", [8000, 8500, 9200, 13333])
def test_uc_reserved_ports_are_rejected(port):
    with pytest.raises(ValueError, match="reserved by Unfolded Circle"):
        validate_port(port)


def test_adjacent_non_reserved_port_is_allowed():
    assert validate_port(9201) == 9201


def test_default_integration_api_port():
    assert resolve_integration_port(None) == 9311


@pytest.mark.parametrize("port", ["9001", "9002", "9311"])
def test_core_assigned_integration_api_port_is_honored(port):
    assert resolve_integration_port(port) == int(port)


@pytest.mark.parametrize("port", ["", "not-a-port", "0", "65536", "-1"])
def test_invalid_core_assigned_api_port_is_rejected(port):
    with pytest.raises(ValueError):
        resolve_integration_port(port)


def test_web_server_still_rejects_core_assigned_port():
    with pytest.raises(ValueError, match="reserved by Unfolded Circle"):
        validate_port(9001, name="HTTP port")

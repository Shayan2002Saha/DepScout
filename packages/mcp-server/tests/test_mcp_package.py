import depscout_core
import depscout_mcp


def test_version_is_set() -> None:
    assert depscout_mcp.__version__


def test_core_is_importable_from_server() -> None:
    assert depscout_core.__version__

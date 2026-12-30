import inspect

from llt.protocol_rules import final_status, validate_request
from llt.user_paths import resolve_paths


def _params(fn):
    return list(inspect.signature(fn).parameters)


def test_resolve_paths_params():
    assert _params(resolve_paths) == ["platform", "env", "home"]


def test_validate_request_params():
    assert _params(validate_request) == ["obj"]


def test_final_status_params():
    assert _params(final_status) == [
        "cancelled", "unavailable", "infeasible", "sealed", "blocked"]

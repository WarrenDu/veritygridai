import pytest
from pydantic import ValidationError

from app.management import EmergencyControlChange


def test_emergency_reason_trims_whitespace_before_applying_length_limit():
    reason = "x" * 1000
    change = EmergencyControlChange.model_validate({"reason": f" {reason} "})
    assert change.reason == reason


@pytest.mark.parametrize("reason", [" ", "x" * 1001, "no\x00", 42])
def test_invalid_emergency_reasons_fail_validation(reason):
    with pytest.raises(ValidationError):
        EmergencyControlChange.model_validate({"reason": reason})

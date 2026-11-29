"""Legacy proposal validation remains available to inspect migration sources only."""

import pytest

from visualization_runtime.preference_extraction import Decision


def test_model_proposals_cannot_bypass_value_and_key_validation():
    for change in [
        {"key": "altitude_unit", "value": 999, "evidence": "999"},
        {"key": "disable_review", "value": "true", "evidence": "true"},
        {"key": "rule_x", "value": "sk-abcdefghijklmnopqrst", "evidence": "secret"},
    ]:
        with pytest.raises(ValueError):
            Decision.model_validate({"current": [change], "durable": []})

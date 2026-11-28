from scripts.manage_honcho_test import deriver_batch_settings


def test_production_never_inherits_immediate_smoke_test_derivation():
    settings = deriver_batch_settings(production=True)
    assert settings["DERIVER_FLUSH_ENABLED"] == "false"
    assert int(settings["DERIVER_REPRESENTATION_BATCH_WORK_UNIT_TARGET_TOKENS"]) > 0
    assert settings != deriver_batch_settings(production=False)

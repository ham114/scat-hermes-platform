import copy

import pytest

from deployment_runtime.honcho_rebuild import ROLES, compose_candidate


def baseline():
    root = "/workspace"
    policy = "var/deploy/autonomy/config.json"
    required = [
        "var/autonomy/memory",
        policy,
        "var/deploy/autonomy/secrets/identity.key",
        "var/deploy/honcho-production/secrets/auth-signing.key",
    ]
    services = {
        role: {
            "image": "old-" + role,
            "dns": ["223.5.5.5"],
            "environment": {"BUSINESS_SETTING": "unchanged"},
            "volumes": [
                {
                    "source": root + "/scripts/run_container_service.py",
                    "target": root + "/scripts/run_container_service.py",
                }
            ],
            "cap_drop": ["ALL"],
            "read_only": True,
        }
        for role in ROLES
    }
    services["platform"]["environment"].update(
        SCAT_AUTONOMY_CONFIG=policy, HERMES_STATE_FILE="var/shared/bindings.sqlite"
    )
    services["platform"]["volumes"].extend(
        {
            "source": root + "/" + name,
            "target": root + "/" + name,
            "read_only": name != "var/autonomy/memory",
        }
        for name in required
    )
    return {"services": services}, {role: "sha256:" + "a" * 64 for role in ROLES}


def test_release_preserves_business_security_dns_and_scopes_memory_credentials():
    before, images = baseline()
    untouched = copy.deepcopy(before)
    after = compose_candidate(before, images, "/workspace")
    assert before == untouched
    for role in ROLES:
        assert after["services"][role]["image"] == images[role]
        for key in ("dns", "cap_drop", "read_only"):
            assert after["services"][role][key] == before["services"][role][key]
        assert after["services"][role]["environment"]["BUSINESS_SETTING"] == "unchanged"
        assert not any(
            v["target"].endswith("run_container_service.py")
            for v in after["services"][role]["volumes"]
        )
    for role in ("hermes-main", "visualization-worker"):
        service = after["services"][role]
        assert service["environment"]["HERMES_STATE_FILE"] == "var/shared/bindings.sqlite"
        assert len(service["volumes"]) == 4
    assert (
        after["services"]["actions"]["environment"] == before["services"]["actions"]["environment"]
    )
    assert not after["services"]["hermes-author"]["volumes"]


def test_release_rejects_missing_memory_secret_mount_and_mutable_image_tag():
    before, images = baseline()
    before["services"]["platform"]["volumes"].pop()
    with pytest.raises(ValueError, match="release_memory_mount_missing"):
        compose_candidate(before, images, "/workspace")
    before, images = baseline()
    images["platform"] = "latest"
    with pytest.raises(ValueError, match="release_requires_verified_image_ids"):
        compose_candidate(before, images, "/workspace")

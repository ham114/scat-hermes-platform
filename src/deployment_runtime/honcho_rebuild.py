"""Compose changes for the reviewed Honcho rebuild; no implicit service mutations."""

import copy
import re
from pathlib import PurePosixPath

ROLES = (
    "platform",
    "actions",
    "hermes-main",
    "visualization-worker",
    "worker",
    "hermes-worker",
    "hermes-author",
    "author-api",
)


def compose_candidate(before, images, root):
    root = PurePosixPath(root)
    if not root.is_absolute() or any(role not in before["services"] for role in ROLES):
        raise ValueError("release_roles_missing")
    if any(not re.fullmatch(r"sha256:[0-9a-f]{64}", images.get(role, "")) for role in ROLES):
        raise ValueError("release_requires_verified_image_ids")
    after = copy.deepcopy(before)
    platform = after["services"]["platform"]
    policy = platform["environment"]["SCAT_AUTONOMY_CONFIG"]
    required = {
        str(root / "var/autonomy/memory"),
        str(root / policy),
        str(root / "var/deploy/autonomy/secrets/identity.key"),
        str(root / "var/deploy/honcho-production/secrets/auth-signing.key"),
    }
    mounts = {v["target"]: v for v in platform["volumes"]}
    if not required <= mounts.keys():
        raise ValueError("release_memory_mount_missing")
    for role in ROLES:
        service = after["services"][role]
        service["image"] = images[role]
        # Some older roles bind an old entrypoint over the immutable image copy.
        service["volumes"] = [
            v
            for v in service["volumes"]
            if v["target"] != str(root / "scripts/run_container_service.py")
        ]
    for role in ("actions", "hermes-main", "visualization-worker"):
        service = after["services"][role]
        service.setdefault("environment", {})["SCAT_AUTONOMY_CONFIG"] = policy
        service["environment"]["HERMES_STATE_FILE"] = platform["environment"]["HERMES_STATE_FILE"]
        present = {v["target"] for v in service["volumes"]}
        service["volumes"].extend(
            copy.deepcopy(mounts[target]) for target in sorted(required - present)
        )
    return after

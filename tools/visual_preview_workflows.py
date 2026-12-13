"""Reviewed workflow identities. No remote mutations; v1 manifests unchanged."""
from tools import visual_preview as vp

LEGACY_ID = 437666506
LEGACY_PATH = ".github/workflows/browser-e2e.yml"
SUCCESSOR_PATH = ".github/workflows/browser-e2e-v2.yml"
SUCCESSOR_NAME = "browser-e2e-v2.yml"
LEGACY_RECEIPTS = frozenset({
    (46974443492, 1, 143797861726, 15655962430,
     "41fb736cbcb6b68f88c9fc94acf859882f5a7f16",
     "a5cde71013da94eb6f8ed730d254ced258cb1393",
     "acffb841f8f7d2f0b730828bc96f63065eee0b6fad0adc4a41cc1dac47cdd752",
     "sha256:ce22a53a23a89a3a50b711f2726002bb869466211d220e1a7efde19c95e61cdd"),
})


def receipt_key(row, artifact):
    c, s = row["capture"], row["source"]
    return (c["run_id"], c["run_attempt"], c["job_id"], artifact["id"],
            c["source_sha"], s["workflow_sha"], row["manifest_sha256"],
            artifact["digest"])


def valid_successor(value):
    return vp.positive(value) and value != LEGACY_ID


def env_successor(env):
    raw = env.get("PREVIEW_SUCCESSOR_WORKFLOW_ID", "")
    vp.require(isinstance(raw, str) and raw.isascii() and raw.isdecimal()
               and len(raw) <= 18 and valid_successor(int(raw)),
               "missing independently approved successor workflow ID")
    return int(raw)


def registry(api, successor_id=None, *, publishing=False):
    old = api.get(f"actions/workflows/{LEGACY_ID}")
    vp.require(old.get("id") == LEGACY_ID and old.get("path") == LEGACY_PATH
               and old.get("state") in ("active", "disabled_manually"),
               "legacy workflow identity/state differs")
    state = old["state"]
    if publishing:
        vp.require(state == "disabled_manually", "legacy workflow is not disabled")
        vp.require(valid_successor(successor_id), "successor ID not approved")
    new_state = None
    if successor_id is not None:
        vp.require(valid_successor(successor_id), "invalid successor ID")
        new = api.get("actions/workflows/" + SUCCESSOR_NAME)
        vp.require(new.get("id") == successor_id and new.get("path") == SUCCESSOR_PATH
                   and new.get("state") in ("active", "disabled_manually"),
                   "successor identity/state differs")
        new_state = new["state"]
        if publishing:
            vp.require(new_state == "active", "successor not active")
    return state, successor_id, new_state

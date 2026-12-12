"""C3B metadata and synthetic loss-mask contract. No runtime, tokenizer or training."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from packaging.specifiers import SpecifierSet
from packaging.version import Version

REVISION = "a10cc1512eabd3dde888204e902eca88bddb4951"
METADATA_SHA = "6c28ca76843af4faca53e6a12110c9d3cc4f84c9aa9a40ff3b4fdfa3f4204d6f"
DATASET_SHA = "973b1b3f6841270fad457475559acc0b239bec1c9bd0165d0e55f93f536ef9a4"
SUBSET_IDS = ("uci-format-train-0042", "uci-format-train-0229", "uci-format-train-0341")
SUBSET_SHA = "92bb5f8dcaba8f30eeb849b7dd5cbb99f7f25c6d72b7caac33e27adae2d5f2ac"
SEED = 618
MAX_LENGTH = 512
IGNORE_INDEX = -100


class CandidateError(ValueError):
    """Fixed diagnostic codes."""


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def canonical_ids(ids):
    return json.dumps(list(ids), ensure_ascii=True, separators=(",", ":")).encode("ascii")


def select_subset(raw: bytes) -> tuple[str, ...]:
    if type(raw) is not bytes or digest(raw) != DATASET_SHA:
        raise CandidateError("DATASET_DIGEST")
    rows = [json.loads(line) for line in raw.splitlines()]
    train = [r for r in rows if r["split"] == "train"]
    ranked = sorted(train, key=lambda r: (digest(f"{SEED}:{r['id']}".encode()), r["id"]))
    selected, groups = [], set()
    for r in ranked:
        if r["source_group"] not in groups:
            if r["variant"] != "elimination" or r["best_move"] not in r["legal_moves"]:
                raise CandidateError("DATASET_ROW")
            selected.append(r["id"])
            groups.add(r["source_group"])
        if len(selected) == 3:
            break
    ids = tuple(selected)
    if ids != SUBSET_IDS or digest(canonical_ids(ids)) != SUBSET_SHA:
        raise CandidateError("SUBSET_DIGEST")
    return ids


def check_selected_dependencies(metadata: dict) -> int:
    """Check only the recorded Python ranges and selected package edges.
    Not a dependency solver, full lock, or provider compatibility proof.
    """
    r = metadata["runtime"]
    if r["full_lock"] is not False or r["compatibility_verified"] is not False:
        raise CandidateError("RUNTIME_UNQUALIFIED")
    packages = r["selected_dependencies"]
    expected = {"torch", "transformers", "peft", "gradio", "huggingface-hub",
                "accelerate", "spaces", "tokenizers", "safetensors", "kernels",
                "gradio-client", "hf-gradio"}
    if set(packages) != expected:
        raise CandidateError("DEPENDENCY_SET")
    try:
        python = Version(r["python_candidate"])
        if python.release[:2] != (3, 12):
            raise CandidateError("PYTHON_CANDIDATE")
        checks = 0
        for item in packages.values():
            if python not in SpecifierSet(item["python"]):
                raise CandidateError("PYTHON_RANGE")
            Version(item["version"])
            checks += 1
            for name, spec in item["edges"].items():
                if name not in packages or Version(packages[name]["version"]) not in SpecifierSet(spec):
                    raise CandidateError("DEPENDENCY_RANGE")
                checks += 1
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, CandidateError):
            raise
        raise CandidateError("DEPENDENCY_METADATA") from None
    return checks


def validate_candidate(profile: dict, metadata_raw: bytes, dataset_raw: bytes) -> int:
    """Only candidate provenance and consistency; never live admission."""
    # Closed, exact-type schema for this immutable candidate version.
    types = {
        "schema_version": int, "profile_id": str, "status": str,
        "training_enabled": bool, "model_id": str, "model_revision": str,
        "tokenizer_revision": str, "dataset_id": str, "dataset_sha256": str,
        "split": str, "max_seq_length": int, "truncation_policy": str,
        "precision": str, "lora_r": int, "lora_alpha": int, "lora_dropout": float,
        "load_in_4bit": bool, "batch_size": int, "max_optimizer_steps": int,
        "hardware": str, "allocations": int, "work_seconds": int,
        "reserve_seconds": int, "learning_rate": float, "target_modules": list,
        "subset": list, "seed": int, "runtime_lock": type(None), "optimizer": str,
        "subset_sha256": str, "runtime_compatibility_verified": bool,
        "live_allowed": bool, "metadata_sha256": str,
    }
    if (type(profile) is not dict or any(type(k) is not str for k in profile)
        or profile.keys() != types.keys()
        or any(type(profile[k]) is not t for k, t in types.items())
        or any(type(v) is not str for k in ("target_modules", "subset") for v in profile[k])):
        raise CandidateError("PROFILE_SCHEMA")
    if (profile.get("schema_version") != 2 or profile.get("status") != "DRAFT"
        or profile.get("profile_id") != "smollm2-uci-zerogpu-p1-v2-candidate"
        or profile.get("training_enabled") is not False
        or profile.get("runtime_lock") is not None
        or profile.get("runtime_compatibility_verified") is not False
        or profile.get("live_allowed") is not False
        or profile.get("model_revision") != REVISION or profile.get("tokenizer_revision") != REVISION
        or profile.get("model_id") != "HuggingFaceTB/SmolLM2-360M-Instruct"
        or profile.get("dataset_id") != "uci-format-only-v2"
        or profile.get("dataset_sha256") != DATASET_SHA or profile.get("split") != "train"
        or profile.get("seed") != SEED or profile.get("subset") != list(SUBSET_IDS)
        or profile.get("subset_sha256") != SUBSET_SHA
        or profile.get("learning_rate") != 0.0002 or profile.get("target_modules") != ["q_proj", "v_proj"]
        or profile.get("optimizer") != "AdamW"):
        raise CandidateError("PROFILE_CANDIDATE")
    fixed = {"max_seq_length": 512, "truncation_policy": "reject", "precision": "bf16",
             "lora_r": 8, "lora_alpha": 16, "lora_dropout": 0.05, "load_in_4bit": False,
             "batch_size": 1, "max_optimizer_steps": 3, "hardware": "large",
             "allocations": 1, "work_seconds": 90, "reserve_seconds": 30}
    if any(type(profile.get(k)) is not type(v) or profile.get(k) != v for k,v in fixed.items()):
        raise CandidateError("PROFILE_LIMIT")
    if (type(metadata_raw) is not bytes or digest(metadata_raw) != METADATA_SHA
        or profile.get("metadata_sha256") != METADATA_SHA):
        raise CandidateError("METADATA_DIGEST")
    metadata = json.loads(metadata_raw)
    model = metadata["model"]
    if (metadata.get("schema_version") != 1 or metadata.get("status") != "PUBLIC_METADATA_ONLY"
        or model["revision"] != REVISION or model["repo"] != profile["model_id"]
        or model["lineage_status"] != "review_required" or model["weights"]["bytes_verified"] is not False
        or model["tokenizer"]["actual_tokenization_verified"] is not False):
        raise CandidateError("METADATA_AUTHORITY")
    select_subset(dataset_raw)
    return check_selected_dependencies(metadata)


@dataclass(frozen=True)
class SyntheticMask:
    labels: tuple[int, ...]
    attention_mask: tuple[int, ...]

    @property
    def live_allowed(self):
        return False

    @property
    def evidence_origin(self):
        return "SYNTHETIC_FIXTURE"


def synthetic_assistant_mask(*, prefix: tuple[int, ...], target: tuple[int, ...],
                             suffix: tuple[int, ...], eos: int, pad: int,
                             full: tuple[int, ...], attention: tuple[int, ...]) -> SyntheticMask:
    """Validate an explicit fixture alignment, not an actual tokenizer boundary.
    Prefix includes assistant header; suffix is template-only text after EOS.
    PAD may equal EOS. Positions, never token equality, determine padding.
    Reject mismatched re-tokenization, truncation, or ambiguous supplied spans.
    """
    def token(t):
        return type(t) is int and 0 <= t < 49152

    if (not token(eos) or not token(pad)
        or any(type(seq) is not tuple or not all(token(t) for t in seq)
               for seq in (prefix, target, suffix, full))
        or not prefix or not target or eos in target or pad in target
        or type(attention) is not tuple or any(type(t) is not int or t not in (0,1) for t in attention)
        or len(full) != len(attention) or not 1 <= len(full) <= MAX_LENGTH):
        raise CandidateError("MASK_INPUT")
    active = prefix + target + (eos,) + suffix
    padding = len(full) - len(active)
    if padding < 0 or full != active + (pad,) * padding or attention != (1,) * len(active) + (0,) * padding:
        raise CandidateError("MASK_ALIGNMENT")
    labels = ((IGNORE_INDEX,) * len(prefix) + target + (eos,)
              + (IGNORE_INDEX,) * (len(suffix) + padding))
    return SyntheticMask(labels, attention)

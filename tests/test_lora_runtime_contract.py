from copy import deepcopy
import json
from pathlib import Path

import pytest

from lora_runtime_contract import (
    CandidateError, DATASET_SHA, SUBSET_IDS, SUBSET_SHA, canonical_ids,
    check_selected_dependencies, digest, select_subset, synthetic_assistant_mask,
    validate_candidate,
)

ROOT = Path(__file__).resolve().parents[1]
META = (ROOT / "configs/issue-618/runtime-metadata-v1.json").read_bytes()
PROFILE = json.loads((ROOT / "configs/issue-618/pilot-p1-v2-candidate.json").read_bytes())
DATASET = (ROOT / "datasets/uci_format_only/dataset.jsonl").read_bytes()


def test_candidate_only():
    assert validate_candidate(PROFILE, META, DATASET) == 31
    assert PROFILE["runtime_lock"] is None
    assert not PROFILE["training_enabled"] and not PROFILE["live_allowed"]
    assert not PROFILE["runtime_compatibility_verified"]
    old = json.loads((ROOT / "configs/issue-450/pilot-p1-v1.json").read_bytes())
    assert old["status"] == "DRAFT" and old["training_enabled"] is False
    for name in ("model_revision", "tokenizer_revision", "learning_rate",
                 "target_modules", "subset", "seed", "runtime_lock"):
        assert old[name] is None


def test_subset_and_logical_messages():
    from scripts.build_uci_format_dataset import prompt_messages
    ids = select_subset(DATASET)
    assert ids == SUBSET_IDS and digest(canonical_ids(ids)) == SUBSET_SHA
    assert digest(DATASET) == DATASET_SHA
    rows = {r["id"]: r for r in map(json.loads, DATASET.splitlines())}
    assert len({rows[i]["source_group"] for i in ids}) == 3
    for i in ids:
        r = rows[i]
        assert r["split"] == "train"
        m = prompt_messages(r)
        assert [x["role"] for x in m] == ["system", "user", "assistant"]
        assert m[-1]["content"] == r["best_move"]
        assert json.loads(m[1]["content"])["legal_moves"] == r["legal_moves"]


@pytest.mark.parametrize("data", [b"", DATASET + b"\n", DATASET.replace(b'"train"', b'"test"', 1)])
def test_wrong_dataset_rejected(data):
    with pytest.raises(CandidateError, match="DATASET_DIGEST"):
        select_subset(data)


@pytest.mark.parametrize("key,value", [
    ("schema_version", True), ("schema_version", 1), ("profile_id", "other"),
    ("training_enabled", True), ("live_allowed", True), ("status", "READY"),
    ("runtime_lock", "pretend-lock"), ("runtime_compatibility_verified", True),
    ("model_revision", "main"), ("tokenizer_revision", "main"),
    ("model_id", "other"), ("dataset_id", "other"), ("dataset_sha256", "0"*64),
    ("split", "validation"), ("seed", 619), ("subset", list(reversed(SUBSET_IDS))),
    ("subset_sha256", "0"*64), ("learning_rate", 0.001), ("target_modules", ["k_proj"]),
    ("optimizer", "SGD"), ("max_seq_length", 513), ("truncation_policy", "truncate"),
    ("precision", "fp32"), ("lora_r", 16), ("lora_alpha", 32),
    ("lora_dropout", 0.1), ("load_in_4bit", 0), ("batch_size", 2),
    ("max_optimizer_steps", 4), ("hardware", "xlarge"), ("allocations", True),
    ("work_seconds", 100), ("reserve_seconds", 29),
])
def test_candidate_change_requires_requalification(key, value):
    with pytest.raises(CandidateError):
        validate_candidate({**PROFILE, key:value}, META, DATASET)


def test_manifest_cannot_be_substituted_even_with_new_digest():
    d = json.loads(META)
    d["runtime"]["selected_dependencies"]["torch"]["version"] = "2.0.0"
    raw = json.dumps(d).encode()
    with pytest.raises(CandidateError, match="METADATA_DIGEST"):
        validate_candidate({**PROFILE, "metadata_sha256":digest(raw)}, raw, DATASET)


@pytest.mark.parametrize("name,version", [
    ("huggingface-hub", "2.3.0"), ("torch", "2.5.0"), ("tokenizers", "0.24.0"),
    ("safetensors", "0.7.0"), ("gradio-client", "2.7.1"),
    ("kernels", "0.19.0"), ("accelerate", "0.20.0"),
])
def test_selected_constraint_conflict(name, version):
    d = json.loads(META)
    d["runtime"]["selected_dependencies"][name]["version"] = version
    with pytest.raises(CandidateError, match="DEPENDENCY_RANGE"):
        check_selected_dependencies(d)


def test_python_not_provider_candidate():
    d = json.loads(META); d["runtime"]["python_candidate"] = "3.13.1"
    with pytest.raises(CandidateError, match="PYTHON_CANDIDATE"):
        check_selected_dependencies(d)


@pytest.mark.parametrize("field", ["full_lock","compatibility_verified"])
def test_claim_not_accepted(field):
    d = json.loads(META); d["runtime"][field] = True
    with pytest.raises(CandidateError, match="RUNTIME_UNQUALIFIED"):
        check_selected_dependencies(d)


def fixture(**changes):
    args = dict(prefix=(1,2,9,3),target=(4,5),suffix=(6,),eos=9,pad=9,
                full=(1,2,9,3,4,5,9,6,9,9),attention=(1,)*8+(0,)*2)
    args.update(changes)
    return synthetic_assistant_mask(**args)


def test_pad_eos_positions_and_prompt_eos():
    m = fixture()
    assert m.labels == (-100,-100,-100,-100,4,5,9,-100,-100,-100)
    assert m.attention_mask == (1,)*8+(0,)*2
    assert m.evidence_origin == "SYNTHETIC_FIXTURE" and not m.live_allowed


def test_no_pad_or_suffix():
    m=synthetic_assistant_mask(prefix=(1,),target=(2,),suffix=(),eos=9,pad=0,
                              full=(1,2,9),attention=(1,1,1))
    assert m.labels == (-100,2,9)


def test_exact_length_and_reject_truncation():
    p=(1,)*509
    m=synthetic_assistant_mask(prefix=p,target=(2,3),suffix=(),eos=9,pad=9,
                               full=p+(2,3,9),attention=(1,)*512)
    assert len(m.labels)==512 and m.labels[-3:]==(2,3,9)
    with pytest.raises(CandidateError):
        synthetic_assistant_mask(prefix=p+(1,),target=(2,3),suffix=(),eos=9,pad=9,
                                 full=p+(1,2,3,9),attention=(1,)*513)
    with pytest.raises(CandidateError):
        synthetic_assistant_mask(prefix=p,target=(2,3),suffix=(),eos=9,pad=9,
                                 full=p+(2,3),attention=(1,)*511)


@pytest.mark.parametrize("changes", [
    {"prefix":()}, {"target":()}, {"target":(9,)}, {"target":(True,)},
    {"target":(49152,)}, {"target":(-1,)}, {"target":[4,5]}, {"eos":True},
    {"pad":-1}, {"full":(1,2,9,3,4,5,9,6,9,8)},
    {"full":(1,2,9,3,5,4,9,6,9,9)}, {"full":(1,2,9,3,4,5,6,9,9)},
    {"attention":(1,)*10}, {"attention":(1,)*7+(0,)*3},
    {"attention":(0,)+(1,)*7+(0,)*2}, {"attention":(True,)*8+(0,)*2},
    {"attention":(1,)*9}, {"suffix":(7,)},
])
def test_mask_rejects_bad_alignment(changes):
    with pytest.raises(CandidateError):
        fixture(**changes)


@pytest.mark.parametrize("key", sorted(PROFILE))
def test_closed_schema_requires_every_field(key):
    candidate = {k: v for k, v in PROFILE.items() if k != key}
    with pytest.raises(CandidateError, match="PROFILE_SCHEMA"):
        validate_candidate(candidate, META, DATASET)


@pytest.mark.parametrize("key,value", [
    ("gradient_accumulation_steps", 8),
    ("unknown", None),
    ("hf_jobs_enabled", False),
    (123, False),
])
def test_closed_schema_rejects_additional_fields(key, value):
    with pytest.raises(CandidateError, match="PROFILE_SCHEMA"):
        validate_candidate({**PROFILE, key: value}, META, DATASET)


class _StringSubclass(str):
    pass


class _ListSubclass(list):
    pass


class _DictSubclass(dict):
    pass


@pytest.mark.parametrize("key,value", [
    ("seed", 618.0),
    ("schema_version", 2.0),
    ("batch_size", 1.0),
    ("allocations", True),
    ("training_enabled", 0),
    ("learning_rate", "0.0002"),
    ("lora_dropout", "0.05"),
    ("model_revision", _StringSubclass(PROFILE["model_revision"])),
    ("target_modules", _ListSubclass(PROFILE["target_modules"])),
    ("subset", tuple(PROFILE["subset"])),
    ("target_modules", [_StringSubclass("q_proj"), "v_proj"]),
    ("subset", [_StringSubclass(PROFILE["subset"][0]), *PROFILE["subset"][1:]]),
    ("runtime_lock", False),
    ("metadata_sha256", _StringSubclass(PROFILE["metadata_sha256"])),
])
def test_closed_schema_requires_exact_types(key, value):
    with pytest.raises(CandidateError, match="PROFILE_SCHEMA"):
        validate_candidate({**PROFILE, key: value}, META, DATASET)


def test_closed_schema_rejects_noncanonical_mapping_and_keys():
    for candidate in (_DictSubclass(PROFILE), {_StringSubclass(k): v for k,v in PROFILE.items()}):
        with pytest.raises(CandidateError, match="PROFILE_SCHEMA"):
            validate_candidate(candidate, META, DATASET)

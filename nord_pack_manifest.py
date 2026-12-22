"""#869 E2: the one identity of the pinned Qwen4 nord pack (r13, text only).

The pack has eleven files, so Arena cannot name it by one GGUF digest. Its
identity is the SHA-256 of a canonical manifest built from the pins below.
The Android Worker builds the same text from its own copy of the pins
(android_nord_engine.rs PACK_FILES); a test keeps the two lists equal.
Changing any pin is a new model version, never a silent update.
"""
from __future__ import annotations

import hashlib

REPO_ID = 'off-grid-ai/qwen4-35b-a3b-phone'
REVISION = '6bf182da8b0b9516ac30a249721630d3e9245f40'
ENGINE_SOURCE_COMMIT = '1dab7b50e9cab87e40d03f0a99d724f884309c66'
RUNTIME = 'nord'
SOURCE_PATH = 'nord-pack-r13'
FILES = (
    ('trunk-slim.gguf', 13_370_067_872, '0cefc2cb346852a1e694b6333670d3e0afee85253728286ac26460ed98327873'),
    ('qwen4-experts-nvq2-v3hi.nvq', 8_635_026_256, 'da952de1b3d184cc645ccda35a4991c098fe526ae3b953b032356faa0e746871'),
    ('vocab-qwen4.gguf', 10_948_256, 'cbd095fac98a2b8fb3e2783a84ddcab122ad81bf474d1837ed016ee0f9173588'),
    ('router-e256.gguf', 83_888_768, '193edf638defdd0fcc010dbd45659c5700b60186fa1c1c18a47ce5bf03a736d5'),
    ('d-qkv-iq4.gguf', 424_675_360, '64a4686ae8615c739b8de4f3e9be95d99f07c4f6e9adea5b8b2f6ccd2ee31ae3'),
    ('d4-hc.gguf', 190_229_152, '3e73d55435e96eef0873a08bfb07f9cec14b5609523922a214fbde6b48c7bedd'),
    ('dense-qkv.gguf', 412_878_880, '089e3ef74a1d0e6c8beab25c6075aca180b056fc38bc12265c3a58711fb1fbb0'),
    ('mtp2-exp-q2r.gguf', 251_658_528, 'dba7f870fc81709aa46c73889251bce7cffc2ca28d2ccba32e09780f029cfa5b'),
    ('nord-draft-vocab.bin', 131_072, '42f4176da9c43e2795bedabee9e71819c9c3d0686685a775224596b3313b5ff4'),
    ('nord-mtp-h4s300.gguf', 509_894_432, '4472a8bf69b83f153dfa81c591003b8488f465a00262275605a8e0d6215ccc80'),
    ('nvq-rank-chat.bin', 40_968, '84f6402265f37352d34b2c1853bbd4a6c6ee8ac8108b3b9ed42f4db2f53a6653'),
)


def canonical_manifest() -> bytes:
    """ASCII text: header lines, then one `name size sha256` line per file, sorted by name."""
    lines = ['arena-nord-pack-v1', REPO_ID, REVISION]
    lines += [f'{name} {size} {sha}' for name, size, sha in sorted(FILES)]
    return ('\n'.join(lines) + '\n').encode('ascii')


MANIFEST_SHA256 = hashlib.sha256(canonical_manifest()).hexdigest()
TOTAL_BYTES = sum(size for _, size, _ in FILES)


def artifact_pin(version_id: int) -> dict:
    """The admission pin of the pack, same shape as a GGUF pin."""
    return {'version_id': version_id, 'source_path': SOURCE_PATH,
            'sha256': MANIFEST_SHA256, 'size_bytes': TOTAL_BYTES}

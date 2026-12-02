//! #295 B: bounded GGUF payload analysis, never an allocation authorization.
//! Only the existing joined, SHA-verified preparation readback calls this
//! producer. No model/context initialization, download, sampling or new cache.
use crate::android_model_source::ApprovedGguf;
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::fs::{File, Metadata};
use std::io::{BufReader, Read, Seek, SeekFrom};

const PIN: &str = "b1b770d90d94cad9e9ea5b993bdbc383a522fb28";
const BRIDGE_SHA: &str = "0bbf96dc321aacda6bf7ed9d623df983ceab1308f5f530a1e52e30fe063b25d7";
const RECIPE_SHA: &str = "1e8626e320236f6ebc9c265cb39a9e9dd5e0f4f6c7c6653eab55453451305995";
const BRIDGE: &[u8] = include_bytes!("../../android/arena_llama_bridge.cpp");
const RECIPE: &[u8] = include_bytes!("../../android/build_embedded_llama.sh");
// Parser support quotas, NOT model memory estimates or defaults.
const METADATA_CAP: u64 = 16 * 1024 * 1024;
const MAX_TENSORS: u64 = 8192;
const MAX_KEYS: u64 = 4096;
const MAX_ARRAY_ELEMENTS: u64 = 1_000_000;
const MAX_STRING: u64 = 1024 * 1024;
const ALIGNMENT: u64 = 32;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Unknown {
    RuntimeAllocationBoundUnavailable,
    UnsupportedConfiguration,
    UnsupportedMetadata,
    MalformedMetadata,
    ParserBudgetExceeded,
    ArithmeticOverflow,
    ReadbackChanged,
}
type Parsed<T> = Result<T, Unknown>;

#[derive(Debug, Serialize)]
struct RequestedPolicy {
    source_commit: &'static str,
    bridge_source_sha256: &'static str,
    build_recipe_sha256: &'static str,
    // These are reviewed source-policy inputs, not an observed build identity.
    build_identity: Option<String>,
    backend: &'static str,
    gpu_layers: u32,
    context_tokens: u32,
    batch_tokens: u32,
    micro_batch_tokens: u32,
    threads: u32,
    batch_threads: u32,
    sequences: u32,
    kv_unified: bool,
    key_type: &'static str,
    value_type: &'static str,
    flash_attention: &'static str,
    load_mode: &'static str,
    lazy_mode: &'static str,
    extra_buffers: bool,
    offload_kqv: bool,
    op_offload: bool,
    swa_full: bool,
    load_mtp: bool,
    no_alloc: bool,
    vocab_only: bool,
}
impl RequestedPolicy {
    fn reviewed(bridge: &[u8], recipe: &[u8]) -> Option<Self> {
        if format!("{:x}", Sha256::digest(bridge)) != BRIDGE_SHA
            || format!("{:x}", Sha256::digest(recipe)) != RECIPE_SHA
        {
            return None;
        }
        Some(Self {
            source_commit: PIN,
            bridge_source_sha256: BRIDGE_SHA,
            build_recipe_sha256: RECIPE_SHA,
            build_identity: None,
            backend: "compiled_cpu_policy",
            gpu_layers: 0,
            context_tokens: 2048,
            batch_tokens: 1024,
            micro_batch_tokens: 1024,
            threads: 2,
            batch_threads: 2,
            sequences: 1,
            kv_unified: false,
            key_type: "f16",
            value_type: "f16",
            flash_attention: "auto",
            load_mode: "auto",
            lazy_mode: "auto",
            extra_buffers: true,
            offload_kqv: true,
            op_offload: true,
            swa_full: true,
            load_mtp: false,
            no_alloc: false,
            vocab_only: false,
        })
    }
}

// Conditional tensor payloads, intentionally NOT the RAM upper-bound fields.
// Extra buffers, mapped pages, allocator padding and temporary copies are not
// included; no double counting or fictional zero overhead is possible.
#[derive(Debug, PartialEq, Eq, Serialize)]
struct Payloads {
    tensor_payload_bytes: u64,
    nominal_kv_tensor_payload_bytes: u64,
    layers: u32,
    kv_heads: u32,
    key_head_dimension: u32,
    value_head_dimension: u32,
}

#[derive(Debug, Serialize)]
pub(crate) struct MemoryEstimate {
    schema_version: u32,
    state: &'static str,
    reason: Unknown,
    model_id: u64,
    version_id: u64,
    decision_id: u64,
    sha256: String,
    size_bytes: u64,
    requested_policy: Option<RequestedPolicy>,
    partial_payloads: Option<Payloads>,
    scope: &'static str,
    // #399 consumes these as additional peak RAM components, not payloads.
    weights_bytes: Option<u64>,
    kv_cache_bytes: Option<u64>,
    runtime_overhead_bytes: Option<u64>,
    additional_peak_bytes: Option<u64>,
    resource_sample_id: Option<String>,
}
impl MemoryEstimate {
    pub(crate) fn readback_changed(&self) -> bool {
        self.reason == Unknown::ReadbackChanged
    }

    fn unknown(
        approved: &ApprovedGguf,
        policy: Option<RequestedPolicy>,
        result: Parsed<Payloads>,
    ) -> Self {
        let (reason, partial_payloads) = match result {
            Ok(payloads) => (Unknown::RuntimeAllocationBoundUnavailable, Some(payloads)),
            Err(reason) => (reason, None),
        };
        Self {
            schema_version: 1,
            state: "unknown",
            reason,
            model_id: approved.model_id,
            version_id: approved.version_id,
            decision_id: approved.decision_id,
            sha256: approved.sha256.clone(),
            size_bytes: approved.size_bytes,
            requested_policy: policy,
            partial_payloads,
            scope: "verified_file_metadata_only_not_ram_bound",
            weights_bytes: None,
            kv_cache_bytes: None,
            runtime_overhead_bytes: None,
            additional_peak_bytes: None,
            resource_sample_id: None,
        }
    }
}

// A fixed-size streaming reader; never allocate proportional to declared
// tensor sizes, string/array counts, or file length. All skips are bounded.
struct Budget<R> {
    reader: R,
    offset: u64,
    limit: u64,
    elements: u64,
}
impl<R: Read> Budget<R> {
    fn new(reader: R, size: u64) -> Self {
        Self {
            reader,
            offset: 0,
            limit: size.min(METADATA_CAP),
            elements: 0,
        }
    }
    fn bytes(&mut self, out: &mut [u8]) -> Parsed<()> {
        let end = add(self.offset, out.len() as u64)?;
        if end > self.limit {
            return Err(Unknown::ParserBudgetExceeded);
        }
        self.reader
            .read_exact(out)
            .map_err(|_| Unknown::MalformedMetadata)?;
        self.offset = end;
        Ok(())
    }
    fn u32(&mut self) -> Parsed<u32> {
        let mut b = [0; 4];
        self.bytes(&mut b)?;
        Ok(u32::from_le_bytes(b))
    }
    fn u64(&mut self) -> Parsed<u64> {
        let mut b = [0; 8];
        self.bytes(&mut b)?;
        Ok(u64::from_le_bytes(b))
    }
    fn skip(&mut self, mut count: u64) -> Parsed<()> {
        if add(self.offset, count)? > self.limit {
            return Err(Unknown::ParserBudgetExceeded);
        }
        let mut buf = [0u8; 4096];
        while count > 0 {
            let n = count.min(buf.len() as u64) as usize;
            self.bytes(&mut buf[..n])?;
            count -= n as u64;
        }
        Ok(())
    }
    fn text(&mut self, max: u64) -> Parsed<String> {
        let n = self.u64()?;
        if n == 0 || n > max {
            return Err(Unknown::UnsupportedMetadata);
        }
        if add(self.offset, n)? > self.limit {
            return Err(Unknown::ParserBudgetExceeded);
        }
        let mut buf = vec![0u8; n as usize];
        self.bytes(&mut buf)?;
        let text = String::from_utf8(buf).map_err(|_| Unknown::MalformedMetadata)?;
        if !text.bytes().all(|b| b.is_ascii_graphic()) {
            return Err(Unknown::UnsupportedMetadata);
        }
        Ok(text)
    }
    fn skip_string(&mut self) -> Parsed<()> {
        let n = self.u64()?;
        if n > MAX_STRING {
            return Err(Unknown::ParserBudgetExceeded);
        }
        self.skip(n)
    }
    fn skip_scalar(&mut self, kind: u32) -> Parsed<()> {
        match kind {
            8 => self.skip_string(),
            7 => {
                let mut b = [0];
                self.bytes(&mut b)?;
                if b[0] > 1 {
                    return Err(Unknown::MalformedMetadata);
                }
                Ok(())
            }
            _ => self.skip(scalar_width(kind)?),
        }
    }
    fn skip_value(&mut self, kind: u32) -> Parsed<()> {
        if kind != 9 {
            return self.skip_scalar(kind);
        }
        let element = self.u32()?;
        let n = self.u64()?;
        self.elements = add(self.elements, n)?;
        if self.elements > MAX_ARRAY_ELEMENTS {
            return Err(Unknown::ParserBudgetExceeded);
        }
        match element {
            7 | 8 => {
                for _ in 0..n {
                    self.skip_scalar(element)?;
                }
                Ok(())
            }
            _ => self.skip(mul(n, scalar_width(element)?)?),
        }
    }
}
fn scalar_width(kind: u32) -> Parsed<u64> {
    match kind {
        0 | 1 | 7 => Ok(1),
        2 | 3 => Ok(2),
        4 | 5 | 6 => Ok(4),
        10..=12 => Ok(8),
        _ => Err(Unknown::UnsupportedMetadata),
    }
}
fn add(a: u64, b: u64) -> Parsed<u64> {
    a.checked_add(b).ok_or(Unknown::ArithmeticOverflow)
}
fn mul(a: u64, b: u64) -> Parsed<u64> {
    a.checked_mul(b).ok_or(Unknown::ArithmeticOverflow)
}
fn align(n: u64) -> Parsed<u64> {
    Ok(add(n, ALIGNMENT - 1)? & !(ALIGNMENT - 1))
}

// Pinned ggml.c type traits and ggml-common.h block layout. Only these
// six encodings are supported, and the innermost row must be block-aligned.
fn tensor_bytes(kind: u32, dims: &[u64]) -> Parsed<u64> {
    let (block, bytes) = match kind {
        0 => (1, 4),
        1 => (1, 2),
        2 => (32, 18),
        8 => (32, 34),
        12 => (256, 144),
        14 => (256, 210),
        _ => return Err(Unknown::UnsupportedMetadata),
    };
    if dims.is_empty()
        || dims.len() > 4
        || dims.iter().any(|&v| v == 0 || v > i64::MAX as u64)
        || dims[0] % block != 0
    {
        return Err(Unknown::MalformedMetadata);
    }
    // ggml dimensions are signed; reject overflow even if quantization could
    // make the eventual byte count smaller than the element count.
    let elements = dims.iter().try_fold(1u64, |acc, &v| mul(acc, v))?;
    if elements > i64::MAX as u64 {
        return Err(Unknown::ArithmeticOverflow);
    }
    mul(elements / block, bytes)
}

const NUMERIC_KEYS: &[&str] = &[
    "llama.context_length",
    "llama.embedding_length",
    "llama.block_count",
    "llama.attention.head_count",
    "llama.attention.head_count_kv",
    "llama.attention.key_length",
    "llama.attention.value_length",
    "llama.feed_forward_length",
    "llama.rope.dimension_count",
    "llama.vocab_size",
];

fn inspect<R: Read>(reader: R, size: u64, policy: &RequestedPolicy) -> Parsed<Payloads> {
    let mut r = Budget::new(reader, size);
    let mut magic = [0; 4];
    r.bytes(&mut magic)?;
    if &magic != b"GGUF" || r.u32()? != 3 {
        return Err(Unknown::UnsupportedMetadata);
    }
    let count = r.u64()?;
    let keys = r.u64()?;
    if count == 0 || count > MAX_TENSORS || keys > MAX_KEYS {
        return Err(Unknown::ParserBudgetExceeded);
    }
    let mut seen = HashSet::new();
    let mut nums = HashMap::new();
    let mut llama = false;
    for _ in 0..keys {
        let key = r.text(256)?;
        if !seen.insert(key.clone()) {
            return Err(Unknown::MalformedMetadata);
        }
        let kind = r.u32()?;
        match key.as_str() {
            "general.architecture" => {
                if kind != 8 || r.text(64)? != "llama" {
                    return Err(Unknown::UnsupportedMetadata);
                }
                llama = true;
            }
            "general.type" => {
                if kind != 8 || r.text(64)? != "model" {
                    return Err(Unknown::UnsupportedMetadata);
                }
            }
            "general.alignment" => {
                if kind != 4 || r.u32()? != ALIGNMENT as u32 {
                    return Err(Unknown::UnsupportedMetadata);
                }
            }
            "llama.attention.causal" => {
                let mut b = [0];
                if kind != 7 {
                    return Err(Unknown::UnsupportedMetadata);
                }
                r.bytes(&mut b)?;
                if b[0] != 1 {
                    return Err(Unknown::UnsupportedMetadata);
                }
            }
            "llama.rope.freq_base" | "llama.attention.layer_norm_rms_epsilon" => {
                if kind != 6 {
                    return Err(Unknown::UnsupportedMetadata);
                }
                let f = f32::from_bits(r.u32()?);
                if !f.is_finite() || f <= 0.0 {
                    return Err(Unknown::MalformedMetadata);
                }
            }
            k if NUMERIC_KEYS.contains(&k) => {
                // No per-layer arrays, unknown architecture keys or MoE/SWA/MTP.
                if kind != 4 {
                    return Err(Unknown::UnsupportedMetadata);
                }
                let value = r.u32()?;
                if value == 0 {
                    return Err(Unknown::MalformedMetadata);
                }
                nums.insert(key, value);
            }
            // Only reviewed descriptive/general fields; special tensor
            // transforms and other loader controls are outside this subset.
            "general.name"
            | "general.author"
            | "general.version"
            | "general.description"
            | "general.basename"
            | "general.size_label"
            | "general.finetune"
            | "general.license"
            | "general.license.name"
            | "general.license.link"
            | "general.url"
            | "general.source.url"
            | "general.source.huggingface.repository"
            | "general.file_type"
            | "general.quantization_version" => r.skip_value(kind)?,
            // Tokenizer data is traversed only to reach the tensor descriptors.
            // This does not validate tokenizer semantics or prove a loadable model.
            k if k.starts_with("tokenizer.") => r.skip_value(kind)?,
            _ => return Err(Unknown::UnsupportedMetadata),
        }
    }
    if !llama {
        return Err(Unknown::UnsupportedMetadata);
    }
    let get = |k: &str| nums.get(k).copied().ok_or(Unknown::UnsupportedMetadata);
    let layers = get("llama.block_count")?;
    let embed = get("llama.embedding_length")?;
    let heads = get("llama.attention.head_count")?;
    let kv_heads = nums
        .get("llama.attention.head_count_kv")
        .copied()
        .unwrap_or(heads);
    if layers > 512
        || heads > 256
        || embed > 65536
        || embed % heads != 0
        || kv_heads > heads
        || heads % kv_heads != 0
        || get("llama.context_length")? < policy.context_tokens
    {
        return Err(Unknown::UnsupportedMetadata);
    }
    let key = nums
        .get("llama.attention.key_length")
        .copied()
        .unwrap_or(embed / heads);
    let value = nums
        .get("llama.attention.value_length")
        .copied()
        .unwrap_or(embed / heads);
    if key == 0
        || value == 0
        || key > 1024
        || value > 1024
        || nums
            .get("llama.rope.dimension_count")
            .is_some_and(|&n| n != key)
    {
        return Err(Unknown::UnsupportedMetadata);
    }
    let mut names = HashSet::new();
    let mut payload = 0u64;
    let mut expected_offset = 0u64;
    for _ in 0..count {
        let name = r.text(256)?;
        if !names.insert(name) {
            return Err(Unknown::MalformedMetadata);
        }
        let n = r.u32()? as usize;
        if !(1..=4).contains(&n) {
            return Err(Unknown::MalformedMetadata);
        }
        let mut dims = [0u64; 4];
        for d in &mut dims[..n] {
            *d = r.u64()?;
        }
        let kind = r.u32()?;
        let offset = r.u64()?;
        if offset != expected_offset {
            return Err(Unknown::MalformedMetadata);
        }
        let bytes = tensor_bytes(kind, &dims[..n])?;
        payload = add(payload, bytes)?;
        expected_offset = add(offset, align(bytes)?)?;
        if expected_offset > size {
            return Err(Unknown::MalformedMetadata);
        }
    }
    // Match pinned GGUF contiguous padded layout; no split/trailing blobs.
    let data_start = align(r.offset)?;
    if add(data_start, expected_offset)? != size {
        return Err(Unknown::MalformedMetadata);
    }
    // F16 K and V in one stream, fixed 2048 context already 256-aligned.
    // These are nominal payload bytes, not the backend allocated buffer size.
    let per_cell = mul(mul(kv_heads as u64, add(key as u64, value as u64)?)?, 2)?;
    let kv = mul(mul(per_cell, layers as u64)?, policy.context_tokens as u64)?;
    Ok(Payloads {
        tensor_payload_bytes: payload,
        nominal_kv_tensor_payload_bytes: kv,
        layers,
        kv_heads,
        key_head_dimension: key,
        value_head_dimension: value,
    })
}

fn unchanged(before: &Metadata, after: &Metadata) -> bool {
    if !before.is_file()
        || !after.is_file()
        || before.len() != after.len()
        || before
            .modified()
            .ok()
            .zip(after.modified().ok())
            .is_none_or(|(a, b)| a != b)
    {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if before.dev() != after.dev()
            || before.ino() != after.ino()
            || before.ctime() != after.ctime()
            || before.ctime_nsec() != after.ctime_nsec()
            || before.mtime() != after.mtime()
            || before.mtime_nsec() != after.mtime_nsec()
        {
            return false;
        }
    }
    true
}

// Called with the SAME descriptor after existing full SHA/size/magic check.
// This is not a cache validity lease. No extra hash or reopen; no positive
// RAM bound even for a supported model. Metadata change drops partial data.
pub(crate) fn after_verified_readback(
    file: &mut File,
    before: &Metadata,
    approved: &ApprovedGguf,
) -> MemoryEstimate {
    let policy = RequestedPolicy::reviewed(BRIDGE, RECIPE);
    let result = match &policy {
        None => Err(Unknown::UnsupportedConfiguration),
        Some(p)
            if before.len() == approved.size_bytes
                && file.metadata().is_ok_and(|m| unchanged(before, &m)) =>
        {
            if file.seek(SeekFrom::Start(0)).is_err() {
                Err(Unknown::MalformedMetadata)
            } else {
                inspect(
                    BufReader::new((&mut *file).take(approved.size_bytes.min(METADATA_CAP))),
                    approved.size_bytes,
                    p,
                )
            }
        }
        Some(_) => Err(Unknown::ReadbackChanged),
    };
    let result = if file.metadata().is_ok_and(|m| unchanged(before, &m)) {
        result
    } else {
        Err(Unknown::ReadbackChanged)
    };
    MemoryEstimate::unknown(approved, policy, result)
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use std::io::{Cursor, Write};
    type Entry = (String, u32, Vec<u8>);
    type Tensor = (String, Vec<u64>, u32, u64);
    fn text(s: &str) -> Vec<u8> {
        let mut b = (s.len() as u64).to_le_bytes().to_vec();
        b.extend(s.as_bytes());
        b
    }
    fn field(k: &str, v: u32) -> Entry {
        (k.into(), 4, v.to_le_bytes().to_vec())
    }
    fn string(k: &str, v: &str) -> Entry {
        (k.into(), 8, text(v))
    }
    fn fields() -> Vec<Entry> {
        let mut tokens = 8u32.to_le_bytes().to_vec();
        tokens.extend(2u64.to_le_bytes());
        tokens.extend(text(""));
        tokens.extend(text(" synthetic token"));
        vec![
            string("general.architecture", "llama"),
            string("general.type", "model"),
            field("general.alignment", 32),
            field("llama.context_length", 4096),
            field("llama.embedding_length", 512),
            field("llama.block_count", 4),
            field("llama.attention.head_count", 8),
            field("llama.attention.head_count_kv", 2),
            field("llama.feed_forward_length", 1024),
            ("tokenizer.ggml.tokens".into(), 9, tokens),
        ]
    }
    fn tensors() -> Vec<Tensor> {
        // Offsets independently calculated from GGML block layouts.
        vec![
            ("a".into(), vec![8, 4], 0, 0),
            ("b".into(), vec![256, 2], 12, 128),
            ("c".into(), vec![256], 14, 416),
            ("d".into(), vec![32, 2], 8, 640),
            ("e".into(), vec![32], 2, 736),
            ("f".into(), vec![16, 3], 1, 768),
        ]
    }
    fn fixture(entries: &[Entry], tensors: &[Tensor], data_size: usize) -> Vec<u8> {
        let mut b = b"GGUF".to_vec();
        b.extend(3u32.to_le_bytes());
        b.extend((tensors.len() as u64).to_le_bytes());
        b.extend((entries.len() as u64).to_le_bytes());
        for (k, t, v) in entries {
            b.extend(text(k));
            b.extend(t.to_le_bytes());
            b.extend(v);
        }
        for (name, dims, t, offset) in tensors {
            b.extend(text(name));
            b.extend((dims.len() as u32).to_le_bytes());
            for n in dims {
                b.extend(n.to_le_bytes());
            }
            b.extend(t.to_le_bytes());
            b.extend(offset.to_le_bytes());
        }
        let padded = (b.len() + 31) & !31;
        b.resize(padded + data_size, 0);
        b
    }
    pub(crate) fn supported_fixture() -> Vec<u8> {
        fixture(&fields(), &tensors(), 864)
    }
    fn policy() -> RequestedPolicy {
        RequestedPolicy::reviewed(BRIDGE, RECIPE).unwrap()
    }
    fn parse(b: &[u8]) -> Parsed<Payloads> {
        inspect(Cursor::new(b), b.len() as u64, &policy())
    }
    fn approved(b: &[u8]) -> ApprovedGguf {
        ApprovedGguf {
            model_id: 1,
            version_id: 2,
            decision_id: 3,
            sha256: format!("{:x}", Sha256::digest(b)),
            size_bytes: b.len() as u64,
            source_url: "not exposed by estimate".into(),
        }
    }
    #[test]
    fn exact_pinned_policy_or_unknown() {
        let p = policy();
        assert_eq!(p.context_tokens, 2048);
        assert_eq!(
            (
                p.batch_tokens,
                p.micro_batch_tokens,
                p.threads,
                p.batch_threads,
                p.sequences
            ),
            (1024, 1024, 2, 2, 1)
        );
        assert_eq!(
            (p.key_type, p.value_type, p.load_mode, p.lazy_mode),
            ("f16", "f16", "auto", "auto")
        );
        assert!(p.build_identity.is_none());
        assert!(RequestedPolicy::reviewed(b"changed bridge", RECIPE).is_none());
        assert!(RequestedPolicy::reviewed(BRIDGE, b"changed recipe").is_none());
    }
    #[test]
    fn exact_tensor_payload_and_nominal_dense_gqa_kv() {
        let p = parse(&supported_fixture()).unwrap();
        assert_eq!(p.tensor_payload_bytes, 808);
        assert_eq!(p.nominal_kv_tensor_payload_bytes, 4_194_304);
        assert_eq!(
            (
                p.layers,
                p.kv_heads,
                p.key_head_dimension,
                p.value_head_dimension
            ),
            (4, 2, 64, 64)
        );
        let mut f = fields();
        f.push(field("llama.attention.key_length", 32));
        f.push(field("llama.attention.value_length", 64));
        f.push(field("llama.rope.dimension_count", 32));
        assert_eq!(
            parse(&fixture(&f, &tensors(), 864))
                .unwrap()
                .nominal_kv_tensor_payload_bytes,
            3_145_728
        );
        f.retain(|(k, _, _)| k != "llama.attention.head_count_kv");
        assert_eq!(
            parse(&fixture(&f, &tensors(), 864))
                .unwrap()
                .nominal_kv_tensor_payload_bytes,
            12_582_912
        );
    }
    #[test]
    fn weight_encodings_and_checked_shape() {
        for (ty, dim, bytes) in [
            (0, 1, 4),
            (1, 1, 2),
            (2, 32, 18),
            (8, 32, 34),
            (12, 256, 144),
            (14, 256, 210),
        ] {
            assert_eq!(tensor_bytes(ty, &[dim, 2]).unwrap(), bytes * 2);
        }
        for dims in [
            vec![],
            vec![0],
            vec![1, 1, 1, 1, 1],
            vec![i64::MAX as u64, 3],
            vec![u64::MAX],
        ] {
            assert!(tensor_bytes(0, &dims).is_err());
        }
        assert!(tensor_bytes(12, &[255]).is_err());
        assert!(tensor_bytes(999, &[32]).is_err());
        assert!(align(u64::MAX).is_err());
        assert!(mul(u64::MAX, 2).is_err());
        assert!(add(u64::MAX, 1).is_err());
    }
    #[test]
    fn unsupported_architecture_split_moe_swa_and_scalar_array_are_unknown() {
        for entry in [
            string("general.architecture", "qwen2"),
            field("split.count", 2),
            field("llama.expert_count", 4),
            field("llama.attention.sliding_window", 1024),
            field("llama.nextn_predict_layers", 1),
            field("general.tensor_extra.prec_a4", 1),
            field("prism.hadamard.version", 1),
            field("llama.context_length", 1024),
            field("llama.attention.head_count_kv", 3),
            field("llama.attention.head_count", 0),
            field("general.alignment", 64),
            string("general.type", "adapter"),
            ("llama.block_count".into(), 9, vec![]),
        ] {
            let mut f = fields();
            f.retain(|(k, _, _)| k != &entry.0);
            f.push(entry);
            assert!(
                parse(&fixture(&f, &tensors(), 864)).is_err(),
                "{:?}",
                f.last().unwrap().0
            );
        }
    }
    #[test]
    fn duplicate_keys_names_offsets_truncated_and_trailing_bytes_are_rejected() {
        let mut f = fields();
        f.push(field("llama.block_count", 9));
        assert!(parse(&fixture(&f, &tensors(), 864)).is_err());
        let mut t = tensors();
        t[1].0 = t[0].0.clone();
        assert!(parse(&fixture(&fields(), &t, 864)).is_err());
        let mut t = tensors();
        t[1].3 = 96;
        assert!(parse(&fixture(&fields(), &t, 864)).is_err());
        let mut t = tensors();
        t[1].3 = u64::MAX;
        assert!(parse(&fixture(&fields(), &t, 864)).is_err());
        let mut b = supported_fixture();
        b.pop();
        assert!(parse(&b).is_err());
        let mut b = supported_fixture();
        b.push(0);
        assert!(parse(&b).is_err());
        let mut b = supported_fixture();
        b[4..8].copy_from_slice(&2u32.to_le_bytes());
        assert!(parse(&b).is_err());
        let mut b = supported_fixture();
        b.truncate(20);
        assert!(parse(&b).is_err());
    }
    #[test]
    fn hostile_counts_and_lengths_fail_before_large_allocations() {
        let mut b = supported_fixture();
        b[8..16].copy_from_slice(&u64::MAX.to_le_bytes());
        assert_eq!(parse(&b), Err(Unknown::ParserBudgetExceeded));
        let mut b = supported_fixture();
        b[16..24].copy_from_slice(&u64::MAX.to_le_bytes());
        assert_eq!(parse(&b), Err(Unknown::ParserBudgetExceeded));
        let mut b = supported_fixture();
        b[24..32].copy_from_slice(&u64::MAX.to_le_bytes());
        assert!(parse(&b).is_err());
        let mut arr = 8u32.to_le_bytes().to_vec();
        arr.extend(u64::MAX.to_le_bytes());
        let mut f = fields();
        f.push(("tokenizer.too_many".into(), 9, arr));
        assert_eq!(
            parse(&fixture(&f, &tensors(), 864)),
            Err(Unknown::ArithmeticOverflow)
        );
        let mut arr = 8u32.to_le_bytes().to_vec();
        arr.extend(MAX_ARRAY_ELEMENTS.to_le_bytes());
        let mut f = fields();
        f.push(("tokenizer.too_many".into(), 9, arr));
        assert_eq!(
            parse(&fixture(&f, &tensors(), 864)),
            Err(Unknown::ParserBudgetExceeded)
        );
        let mut nested = 9u32.to_le_bytes().to_vec();
        nested.extend(1u64.to_le_bytes());
        let mut f = fields();
        f.push(("tokenizer.nested".into(), 9, nested));
        assert!(parse(&fixture(&f, &tensors(), 864)).is_err());
        // A declared string cannot bypass the cumulative metadata cap.
        let mut r = Budget::new(Cursor::new(vec![]), u64::MAX);
        assert_eq!(r.skip(METADATA_CAP + 1), Err(Unknown::ParserBudgetExceeded));
        assert_eq!(r.offset, 0);
    }
    #[test]
    fn verified_descriptor_payload_never_becomes_a_ram_bound_and_changed_bytes_drop_data() {
        let bytes = supported_fixture();
        let approved = approved(&bytes);
        let path = std::env::temp_dir().join(format!(
            "arena295-metadata-{}",
            crate::android_update_coordinator::random_nonce().unwrap()
        ));
        let mut file = std::fs::OpenOptions::new()
            .read(true)
            .write(true)
            .create_new(true)
            .open(&path)
            .unwrap();
        file.write_all(&bytes).unwrap();
        file.seek(SeekFrom::Start(0)).unwrap();
        let before = file.metadata().unwrap();
        assert!(crate::android_model_cache::verify_model(
            &mut file,
            approved.size_bytes,
            &approved.sha256
        )
        .unwrap());
        let m = after_verified_readback(&mut file, &before, &approved);
        let value = serde_json::to_value(m).unwrap();
        assert_eq!(value["state"], "unknown");
        assert_eq!(value["reason"], "runtime_allocation_bound_unavailable");
        assert_eq!(value["partial_payloads"]["tensor_payload_bytes"], 808);
        assert_eq!(value["sha256"], approved.sha256);
        assert_eq!(
            (
                value["model_id"].as_u64(),
                value["version_id"].as_u64(),
                value["decision_id"].as_u64()
            ),
            (Some(1), Some(2), Some(3))
        );
        for field in [
            "weights_bytes",
            "kv_cache_bytes",
            "runtime_overhead_bytes",
            "additional_peak_bytes",
            "resource_sample_id",
        ] {
            assert!(value[field].is_null(), "{field}");
        }
        assert!(value["requested_policy"]["build_identity"].is_null());
        assert!(!value.to_string().contains("not exposed"));
        file.seek(SeekFrom::End(0)).unwrap();
        file.write_all(b"changed").unwrap();
        let m = after_verified_readback(&mut file, &before, &approved);
        assert!(m.readback_changed());
        assert!(m.partial_payloads.is_none());
        drop(file);
        std::fs::remove_file(path).unwrap();
    }
}

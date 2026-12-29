"""Read-only native diagnostic UI contract and asynchronous behavior."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "remote_worker_gui/public/index.html"

def test_native_diagnostic_ipc_is_read_only():
    source = HTML.read_text()
    rust = (ROOT / "remote_worker_gui/src-tauri/src/lib.rs").read_text()
    for command in ("inspect_phone_model_storage", "inspect_embedded_llama_engine", "inspect_phone_quic_protocol"):
        assert f"async fn {command}(" in rust
        assert f"invoke('{command}')" in source
    assert "initializeNativeDiagnostics" not in source
    executor = (ROOT / "remote_worker_gui/src-tauri/src/android_native_executor.rs").read_text()
    assert "const NATIVE_DISPATCH_ENABLED: bool = true;" in executor
    assert "const SUPERVISOR_HANDOFF_ENABLED: bool = false;" in executor
    assert '"native_dispatch_enabled": android_native_executor::NATIVE_DISPATCH_ENABLED' in rust
    assert 'id="nativeDiagnostics" hidden' in source

def test_native_diagnostics_success_failure_and_duplicate_click():
    subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync(process.argv[1], 'utf8');
const a = html.indexOf('const diagnosticText=');
const b = html.indexOf('const phoneStartButton=', a);
assert.ok(a >= 0 && b > a);
const elements = new Map(), pending = [], calls = [];
const get = id => {
 if (!elements.has(id)) elements.set(id,{textContent:'',disabled:false,addEventListener(){},replaceChildren(...nodes){this.children=nodes;}});
 return elements.get(id);
};
const ctx = vm.createContext({document:{getElementById:get,createElement(){return {textContent:''};}},window:{__TAURI__:{core:{invoke(name){
 calls.push(name); return new Promise((resolve,reject)=>pending.push({resolve,reject}));
}}}}});
vm.runInContext(html.slice(a,b),ctx);
const run = s => vm.runInContext(s,ctx);
(async()=>{
 assert.equal(calls.length,0);
 let work=run('inspectNativeDiagnostics()');
 assert.equal(get('checkNativeDiagnostics').disabled,true);
 await run('inspectNativeDiagnostics()');
 assert.equal(calls.length,2);
 pending[0].resolve({abi_available:true,legacy_generation_active:true,native_runtime_phase:"loaded"});
 pending[1].resolve({free_bytes:2147483648,reserve_bytes:1073741824,available_for_models_bytes:1073741824,cached_models:2,cached_bytes:536870912});
 await work;
 assert.equal(get('nativeRuntimeStatus').textContent,'Model załadowany');
 assert.equal(get('ggufFree').textContent,'2.00 GiB');
 assert.equal(get('ggufInventory').textContent,'2 modeli · 0.50 GiB');
 assert.equal(get('checkNativeDiagnostics').disabled,false);
 work=run('inspectNativeDiagnostics()');
 pending[2].reject(Error('private path'));
 pending[3].resolve({free_bytes:-1,cached_models:-1});
 await work;
 assert.equal(get('ggufFree').textContent,'Nieznane');
 assert.equal(get('ggufInventory').textContent,'Nieznane');
 assert.equal(get('nativeRuntimeStatus').textContent,'Nieznany');
 assert.equal(get('checkNativeDiagnostics').disabled,false);
 for(const [protocol,label] of [['h3','QUIC / HTTP3'],['h2','HTTPS / HTTP2'],['http/1.1','HTTPS / HTTP1.1'],['invalid','Nieznany protokół']]){
  work=run('inspectQuicProtocol()');
  const count=calls.length;
  await run('inspectQuicProtocol()');
  assert.equal(calls.length,count);
  pending.at(-1).resolve(protocol);await work;
  assert.equal(get('quicStatus').textContent,label);
  assert.equal(get('checkQuicProtocol').disabled,false);
 }
 work=run('inspectQuicProtocol()');pending.at(-1).reject(Error('network'));await work;
 assert.equal(get('quicStatus').textContent,'Próba niedostępna / błąd sieci');
 assert.equal(get('checkQuicProtocol').disabled,false);
 assert.ok(calls.every(c=>['inspect_embedded_llama_engine','inspect_phone_model_storage','inspect_phone_quic_protocol'].includes(c)));
})().catch(e=>{console.error(e);process.exitCode=1;});
""", str(HTML)], check=True)


def _write_native_bridge_mock_header(tmp_path):
    (tmp_path / "llama.h").write_text(r'''
#pragma once
#include <atomic>
#include <cstdint>
#include <cstring>
#include <cstdio>
#include <cstdlib>
#include <thread>
struct llama_model {};
struct llama_context {};
struct llama_vocab {};
struct llama_sampler {};
using llama_token = int;
struct llama_model_params {int n_gpu_layers; bool (*progress_callback)(float, void *);};
struct llama_context_params {
    int n_ctx, n_batch, n_ubatch, n_threads, n_threads_batch;
    bool (*abort_callback)(void *);
};
inline std::atomic<int> gate{0};
inline std::atomic<bool> entered{false};
inline llama_model model;
inline llama_context context;
inline llama_vocab vocab;
inline llama_sampler sampler;
inline void pause_when(int phase) {
    if (gate.load() != phase) return;
    entered.store(true);
    while (gate.load() == phase) std::this_thread::yield();
}
// Injected sizing results only for the synthetic ABI test. Every existing
// execution test traps if any production path attempts to call the planner.
inline bool sizing_enabled = false;
inline size_t sizing_slot = 0, sizing_graph = 0, sizing_capacity = 0;
inline unsigned sizing_calls = 0;
inline size_t ggml_tensor_overhead() {
    if (!sizing_enabled) std::abort();
    ++sizing_calls; return sizing_slot;
}
inline size_t ggml_graph_overhead_custom(size_t capacity, bool grads) {
    if (!sizing_enabled || grads) std::abort();
    ++sizing_calls; sizing_capacity = capacity; return sizing_graph;
}
// The CPU backend is absent until the bridge loads it from its own directory.
enum ggml_backend_dev_type { GGML_BACKEND_DEVICE_TYPE_CPU };
struct ggml_backend_device {};
inline ggml_backend_device cpu_device;
inline bool cpu_loadable = true, cpu_loaded = false;
inline int cpu_load_calls = 0;
inline ggml_backend_device * ggml_backend_dev_by_type(ggml_backend_dev_type) {
    return cpu_loaded ? &cpu_device : nullptr;
}
inline void ggml_backend_load_all_from_path(const char * dir) {
    if (dir == nullptr || dir[0] != '/') std::abort();
    ++cpu_load_calls;
    cpu_loaded = cpu_loadable;
}
inline void llama_backend_init() { if (!cpu_loaded) std::abort(); }
inline llama_model_params llama_model_default_params() {return {};}
inline llama_model * llama_model_load_from_file(const char *path, llama_model_params params) {
    pause_when(1);
    if (!params.progress_callback(0.5f, nullptr)) return nullptr;
    return std::strcmp(path, "/invalid") == 0 ? nullptr : &model;
}
inline FILE * borrowed_stream = nullptr;
inline llama_model * llama_model_load_from_file_ptr(FILE *file, llama_model_params params) {
    pause_when(1);
    if (!params.progress_callback(0.5f, nullptr)) return nullptr;
    if (std::fgetc(file) != 'G') return nullptr;
    borrowed_stream = file;
    return &model;
}
inline void llama_model_free(llama_model *) {
    pause_when(4);
    if (borrowed_stream) {
        // The stream must still be valid when the model is destroyed.
        if (std::fseek(borrowed_stream, 0, SEEK_SET) != 0 ||
            std::fgetc(borrowed_stream) != 'G') std::abort();
        borrowed_stream = nullptr;
    }
}
inline llama_context_params llama_context_default_params() {return {};}
inline std::atomic<bool> fail_context{false};
inline llama_context * llama_init_from_model(llama_model *, llama_context_params) {
    return fail_context.load() ? nullptr : &context;
}
inline void llama_free(llama_context *) {}
// Deliberately different effective values: prove the bridge reads getters
// rather than echoing the configured defaults.
inline uint32_t llama_n_ctx(const llama_context *) { return 2112; }
inline uint32_t llama_n_batch(const llama_context *) { return 512; }
inline uint32_t llama_n_ubatch(const llama_context *) { return 256; }
inline int32_t llama_n_threads(llama_context *) { return 3; }
inline int32_t llama_n_threads_batch(llama_context *) { return 4; }

inline const llama_vocab * llama_model_get_vocab(llama_model *) {return &vocab;}
inline int llama_tokenize(const llama_vocab *, const char *, int, llama_token *out, int, bool, bool) {
    *out = 1;
    return 1;
}
using llama_pos = int32_t;
struct llama_batch_ext { int size = 0; llama_pos next = 0; bool positioned = false, output = false; };
enum llama_process_type { LLAMA_PROCESS_TYPE_ENCODE, LLAMA_PROCESS_TYPE_DECODE };
inline int live_batches = 0;
inline llama_batch_ext * llama_batch_ext_init(llama_context *) { ++live_batches; return new llama_batch_ext; }
inline void llama_batch_ext_free(llama_batch_ext *batch) { --live_batches; delete batch; }
inline void llama_batch_ext_clear(llama_batch_ext *batch) {
    batch->size = 0;
    batch->positioned = batch->output = false;
}
inline int32_t llama_batch_ext_add_token(llama_batch_ext *batch, int32_t seq, llama_token) {
    if (seq != 0) std::abort();
    return batch->size++;
}
inline bool llama_batch_ext_set_pos(llama_batch_ext *batch, int32_t, const llama_pos *pos) {
    // Positions must continue across calls without gaps or repeats.
    if (*pos != batch->next++) std::abort();
    return batch->positioned = true;
}
inline bool llama_batch_ext_set_output_logits(llama_batch_ext *batch, int32_t idx, bool value) {
    if (idx != batch->size - 1) std::abort();
    return batch->output = value;
}
inline int32_t llama_process(llama_context *, llama_process_type type, llama_batch_ext *batch) {
    if (type != LLAMA_PROCESS_TYPE_DECODE || !batch->positioned || !batch->output) std::abort();
    pause_when(3);
    return 0;
}
inline llama_sampler * llama_sampler_init_greedy() {return &sampler;}
inline void llama_sampler_free(llama_sampler *) {}
inline llama_token llama_sampler_sample(llama_sampler *, llama_context *, int) {return 0;}
inline std::atomic<bool> benchmark_tokens{false};
inline bool llama_vocab_is_eog(const llama_vocab *, llama_token) {return !benchmark_tokens.load();}
// Answers for the constrained route. The most probable text is never legal:
// SmolLM2-135M copied a piece of the FEN here and stopped tournament #10.
struct mock_piece { const char * text; float logit; };
inline const mock_piece pieces[] = {
    {"", 0.0f}, {"A7a5", 9.0f}, {" a7a5", 8.0f}, {"e", 1.0f}, {"a7", 5.0f}, {"a7a5 because", 7.0f},
    {"a", 2.0f}, {"6", 3.0f}, {"5", 2.5f}, {"8", 2.0f}, {"q", 1.0f}, {"n", 1.5f}, {"\n", 6.0f},
};
constexpr int piece_count = sizeof(pieces) / sizeof(pieces[0]);
inline int llama_token_to_piece(const llama_vocab *, llama_token token, char *out, int size, int, bool) {
    const int length = static_cast<int>(std::strlen(pieces[token].text));
    if (length > size) return -length;
    std::memcpy(out, pieces[token].text, length);
    return length;
}
inline int32_t llama_vocab_n_tokens(const llama_vocab *) {return piece_count;}
inline float * llama_get_logits_ith(llama_context *, int32_t) {
    static float logits[piece_count];
    for (int i = 0; i < piece_count; ++i) logits[i] = pieces[i].logit;
    return logits;
}
''')

def _build_bridge_program(tmp_path, source):
    import shutil
    import pytest

    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("C++ compiler unavailable")
    _write_native_bridge_mock_header(tmp_path)
    program = tmp_path / "program.cpp"
    program.write_text(source)
    binary = tmp_path / "program"
    bridge = ROOT / "remote_worker_gui/android/arena_llama_bridge.cpp"
    subprocess.run([compiler, "-std=c++17", "-pthread", "-I", str(tmp_path), str(bridge),
                    str(program), "-o", str(binary)], check=True, timeout=20)
    return binary


def test_bridge_chooses_only_among_legal_moves(tmp_path):
    binary = _build_bridge_program(tmp_path, r'''
#include <cassert>
#include <cstdint>
#include <string>
#include "llama.h"
extern "C" int arena_llama_begin_session() noexcept;
extern "C" int arena_llama_model_open(const char *) noexcept;
extern "C" void arena_llama_model_close() noexcept;
extern "C" int arena_llama_generate_legal_v1(const char *, int, int, const char *, int, char *, int, uint64_t *, int) noexcept;

static int run(const std::string & legal, std::string & move, int tokens = 16) {
    char output[128] = {};
    uint64_t metrics[9] = {};
    const int n = arena_llama_generate_legal_v1("x", 1, tokens, legal.data(), static_cast<int>(legal.size()),
                                                output, sizeof(output), metrics, 9);
    move = output;
    if (n > 0) assert(metrics[4] >= 1 && metrics[1] + 1 == metrics[4]);
    else for (auto value : metrics) assert(value == 0);
    return n;
}
int main() {
    benchmark_tokens.store(true); // the mock's tokens are ordinary text, not end-of-answer
    assert(arena_llama_begin_session() == 0);
    assert(arena_llama_model_open("/synthetic") == 0);
    std::string move;
    // The most probable legal continuation wins: "a7", "a", then "6" over "5".
    assert(run("a7a5 a7a6 e7e5", move) == 4 && move == "a7a6");
    assert(run("a7a5", move) == 4 && move == "a7a5");
    // Promotion needs its fifth character, chosen by the model as well.
    assert(run("a7a8q a7a8n", move) == 5 && move == "a7a8n");
    // No token can spell the move, too few tokens, or a malformed list: no answer.
    assert(run("h2h4", move) < 0);
    assert(run("a7a5", move, 1) < 0);
    for (const char * bad : {"", "a7", "a7a5  a7a6", "a7a5 ", "a7a5qq"}) assert(run(bad, move) < 0);
    assert(live_batches == 0);
    arena_llama_model_close();
}
''')
    subprocess.run([str(binary)], check=True, timeout=8)


def test_bridge_phase_can_be_read_while_the_engine_mutex_is_held(tmp_path):
    import shutil
    import pytest

    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("C++ compiler unavailable")
    _write_native_bridge_mock_header(tmp_path)
    program = tmp_path / "test_phase.cpp"
    program.write_text(r'''
#include <cassert>
#include <cstdint>
#include <cerrno>
#include <fcntl.h>
#include <unistd.h>
#include "llama.h"
extern "C" int arena_llama_begin_session() noexcept;
extern "C" int arena_llama_model_open(const char *) noexcept;
extern "C" int arena_llama_model_open_fd(int) noexcept;
extern "C" void arena_llama_model_close() noexcept;
extern "C" int arena_llama_runtime_phase() noexcept;
extern "C" int arena_llama_runtime_observation_v1(uint64_t *, int) noexcept;
extern "C" const char * arena_llama_build_identity_v1() noexcept;

extern "C" int arena_llama_request_stop() noexcept;
extern "C" int arena_llama_inference_quiesced() noexcept;
extern "C" int arena_llama_generate_greedy(const char *, int, int, char *, int) noexcept;
extern "C" int arena_llama_benchmark(uint64_t *, int) noexcept;
extern "C" int arena_llama_benchmark_v1(uint64_t *, int) noexcept;
extern "C" int arena_llama_generate_measured_v1(const char *, int, int, char *, int, uint64_t *, int) noexcept;

template<class Operation> void expect_phase(int phase, Operation operation, bool stop = false) {
    entered.store(false);
    gate.store(phase);
    std::thread thread(operation);
    while (!entered.load()) std::this_thread::yield();
    assert(arena_llama_runtime_phase() == phase);
    uint64_t observation[9] = {};
    assert(arena_llama_runtime_observation_v1(observation, 9) == 0);
    assert(observation[0] == static_cast<uint64_t>(phase));
    if (phase == 3) {
        assert(observation[1] == 1 && observation[2] == 2112 && observation[3] == 512);
        assert(observation[4] == 256 && observation[5] == 3 && observation[6] == 4);
        assert(observation[7] > 0 && observation[8] % 2 == 0);
    }

    if (stop) {
        assert(arena_llama_request_stop() == 0);
        assert(arena_llama_inference_quiesced() == 0);
    }
    gate.store(0);
    thread.join();
}
int main() {
    uint64_t observation[9] = {};
    assert(arena_llama_runtime_observation_v1(observation, 6) < 0);
    assert(arena_llama_runtime_observation_v1(nullptr, 9) < 0);
    assert(arena_llama_runtime_observation_v1(observation, 9) == 0);
    assert(observation[0] == 0 && observation[1] == 0);
    assert(std::strcmp(arena_llama_build_identity_v1(), "") == 0); // prototype: unknown
    assert(arena_llama_runtime_phase() == 0);
    assert(arena_llama_begin_session() == 0);
    assert(arena_llama_request_stop() == 0);
    assert(arena_llama_model_open("/synthetic") < 0);
    assert(arena_llama_begin_session() == 0);
    // No usable CPU library: refuse before touching the model, then recover.
    cpu_loadable = false;
    assert(arena_llama_model_open("/synthetic") == -5);
    assert(arena_llama_runtime_phase() == 0);
    cpu_loadable = true;
    expect_phase(1, []{ assert(arena_llama_model_open("/synthetic") < 0); }, true);
    assert(cpu_load_calls == 2);
    assert(arena_llama_inference_quiesced() == 1);
    assert(arena_llama_begin_session() == 0);
    assert(arena_llama_model_open("/invalid") < 0);
    assert(arena_llama_runtime_phase() == 0);
    expect_phase(1, []{ assert(arena_llama_model_open("/synthetic") == 0); });
    assert(arena_llama_runtime_phase() == 2);
    uint64_t metrics[4] = {};
    benchmark_tokens.store(true);
    assert(arena_llama_benchmark(metrics, 4) == 0);
    assert(metrics[0] == 1 && metrics[1] == 32 && metrics[2] > 0 && metrics[3] > 0);
    uint64_t full[9] = {};
    assert(arena_llama_benchmark_v1(full, 8) < 0);
    assert(arena_llama_benchmark_v1(full, 9) == 0);
    assert(full[0] == 1 && full[1] == 32 && full[4] == 32);
    assert(full[2] + full[3] + full[5] + full[6] + full[7] <= full[8]);
    benchmark_tokens.store(false);
    char measured_output[8] = {};
    assert(arena_llama_generate_measured_v1("x", 1, 1, measured_output, 8, full, 9) == 0);
    assert(full[0] == 1 && full[1] == 0 && full[4] == 1 && full[3] == 0);
    assert(arena_llama_runtime_observation_v1(observation, 9) == 0);
    assert(observation[0] == 2 && observation[1] == 1);
    const auto context_time = observation[7];
    const auto context_revision = observation[8];
    assert(context_time > 0);
    assert(arena_llama_runtime_observation_v1(observation, 9) == 0);
    assert(observation[7] == context_time && observation[8] == context_revision);
    fail_context.store(true);
    assert(arena_llama_generate_measured_v1("x", 1, 1, measured_output, 8, full, 9) < 0);
    assert(arena_llama_runtime_observation_v1(observation, 9) == 0);
    assert(observation[0] == 2 && observation[1] == 0);
    for (int i = 2; i < 8; ++i) assert(observation[i] == 0);
    for (auto v : full) assert(v == 0);
    fail_context.store(false);
    benchmark_tokens.store(true);
    expect_phase(3, [&]{ assert(arena_llama_benchmark_v1(full, 9) < 0); }, true);
    for (auto value : full) assert(value == 0);
    assert(arena_llama_benchmark(metrics, 4) < 0);
    assert(metrics[0] == 0 && metrics[1] == 0);
    arena_llama_model_close();
    assert(arena_llama_runtime_observation_v1(observation, 9) == 0);
    for (int i = 0; i < 8; ++i) assert(observation[i] == 0);
    assert(observation[8] % 2 == 0);
    assert(arena_llama_begin_session() == 0);
    assert(arena_llama_model_open("/synthetic") == 0);
    benchmark_tokens.store(false);
    expect_phase(3, []{
        char output[8];
        assert(arena_llama_generate_greedy("x", 1, 1, output, sizeof(output)) == 0);
    });
    assert(arena_llama_runtime_phase() == 2);
    expect_phase(3, []{
        char output[8];
        assert(arena_llama_generate_greedy("x", 1, 1, output, sizeof(output)) < 0);
    }, true);
    assert(arena_llama_inference_quiesced() == 0);
    assert(arena_llama_begin_session() < 0);
    assert(arena_llama_runtime_phase() == 2);
    assert(live_batches == 0);
    expect_phase(4, []{ arena_llama_model_close(); });
    assert(arena_llama_runtime_phase() == 0);
    assert(arena_llama_inference_quiesced() == 1);
    assert(arena_llama_begin_session() == 0);
    assert(arena_llama_model_open("/synthetic") == 0);
    arena_llama_model_close();

    // The descriptor route must share the same sticky STOP and owner gates.
    char path[] = "/tmp/arena-bridge-fd-XXXXXX";
    int writable = mkstemp(path);
    assert(writable >= 0);
    assert(write(writable, "GGUF", 4) == 4);
    int readonly = open(path, O_RDONLY | O_CLOEXEC);
    assert(readonly >= 0);
    assert(unlink(path) == 0); // isolated executor cannot reopen the path
    int pipefd[2];
    assert(pipe(pipefd) == 0);
    assert(arena_llama_begin_session() == 0);
    assert(arena_llama_model_open_fd(-1) < 0);
    assert(arena_llama_model_open_fd(writable) < 0);
    assert(arena_llama_model_open_fd(pipefd[0]) < 0);
    close(pipefd[0]);
    close(pipefd[1]);
    close(writable);
    assert(lseek(readonly, 4, SEEK_SET) == 4);
    expect_phase(1, [&]{ assert(arena_llama_model_open_fd(readonly) < 0); }, true);
    assert(arena_llama_inference_quiesced() == 1);
    assert(arena_llama_model_open_fd(readonly) < 0);
    assert(arena_llama_begin_session() == 0);
    assert(arena_llama_model_open_fd(readonly) == 0);
    const auto offset = lseek(readonly, 0, SEEK_CUR);
    assert(arena_llama_model_open_fd(readonly) < 0);
    assert(lseek(readonly, 0, SEEK_CUR) == offset);
    assert(arena_llama_model_open("/synthetic") < 0);
    assert(arena_llama_begin_session() < 0);
    int held = fileno(borrowed_stream);
    assert(held != readonly);
    assert((fcntl(held, F_GETFD) & FD_CLOEXEC) != 0);
    close(readonly);
    assert(fcntl(held, F_GETFD) >= 0);
    char output[128] = {};
    assert(arena_llama_generate_measured_v1("x", 1, 1, output, sizeof(output), full, 9) == 0);
    assert(arena_llama_request_stop() == 0);
    assert(arena_llama_generate_measured_v1("x", 1, 1, output, sizeof(output), full, 9) < 0);
    arena_llama_model_close();
    assert(arena_llama_inference_quiesced() == 1);
    assert(fcntl(held, F_GETFD) == -1 && errno == EBADF);
    assert(arena_llama_begin_session() == 0);
    assert(arena_llama_model_open_fd(held) < 0);
}
''')
    binary = tmp_path / "bridge_test"
    bridge = ROOT / "remote_worker_gui/android/arena_llama_bridge.cpp"
    subprocess.run([compiler, "-std=c++17", "-pthread", "-I", str(tmp_path), str(bridge),
                    str(program), "-o", str(binary)], check=True, timeout=20)
    subprocess.run([str(binary)], check=True, timeout=8)

def test_planner_metadata_abi_is_partial_bounded_and_fail_closed(tmp_path):
    import shutil
    import pytest
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("C++ compiler unavailable")
    _write_native_bridge_mock_header(tmp_path)
    program = tmp_path / "sizing_only.cpp"
    program.write_text(r'''
#include <cassert>
#include <cstdint>
#include <initializer_list>
#include "llama.h"
extern "C" int arena_llama_planner_metadata_v1(uint32_t, uint32_t, uint64_t *, int) noexcept;
extern "C" int arena_llama_runtime_phase() noexcept;
int main() {
    uint64_t out[5] = {11,12,13,14,15};
    assert(arena_llama_planner_metadata_v1(1,1,nullptr,4) == -1);
    for (int n : {-1,0,3,5}) {
        assert(arena_llama_planner_metadata_v1(1,1,out,n) == -1);
        assert(out[0]==11 && out[1]==12 && out[2]==13 && out[3]==14 && out[4]==15);
    }
    for (uint32_t n : {0u,8193u,UINT32_MAX}) {
        assert(arena_llama_planner_metadata_v1(n,1,out,4) == -1);
        assert(arena_llama_planner_metadata_v1(1,n,out,4) == -1);
        assert(out[0]==0 && out[1]==0 && out[2]==0 && out[3]==0 && out[4]==15);
    }
    assert(sizing_calls==0); // invalid inputs never enter upstream sizing
    sizing_enabled=true;
    sizing_slot=368; sizing_graph=330192;
    assert(arena_llama_planner_metadata_v1(8192,8192,out,4) == 1);
    assert(sizing_calls==2 && sizing_capacity==8192);
    assert(out[0]==368 && out[1]==3014656 && out[2]==330192 && out[3]==3344848 && out[4]==15);
    sizing_slot=0;
    assert(arena_llama_planner_metadata_v1(1,1,out,4) == -1);
    sizing_slot=1; sizing_graph=0;
    assert(arena_llama_planner_metadata_v1(1,1,out,4) == -1);
    sizing_slot=UINT64_MAX; sizing_graph=1;
    assert(arena_llama_planner_metadata_v1(2,1,out,4) == -1); // multiply overflow
    assert(arena_llama_planner_metadata_v1(1,1,out,4) == -1); // addition overflow
    assert(out[0]==0 && out[1]==0 && out[2]==0 && out[3]==0 && out[4]==15);
    assert(arena_llama_runtime_phase()==0); // no model/context/graph entry
}
''')
    binary = tmp_path / "sizing_only"
    bridge = ROOT / "remote_worker_gui/android/arena_llama_bridge.cpp"
    subprocess.run([compiler, "-std=c++17", "-pthread", "-I", str(tmp_path), str(bridge),
                    str(program), "-o", str(binary)], check=True, timeout=20)
    subprocess.run([str(binary)], check=True, timeout=3)

def test_measurement_runtime_parameters_match_native_bridge():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "remote_worker_gui"
    bridge = (root / "android/arena_llama_bridge.cpp").read_text()
    lifecycle = (root / "src-tauri/src/android_model_lifecycle.rs").read_text()
    import re
    for native, sample in (
        ("n_ctx", "context_tokens"), ("n_batch", "batch_tokens"),
        ("n_ubatch", "micro_batch_tokens"), ("n_threads", "threads"),
        ("n_threads_batch", "batch_threads"), ("n_gpu_layers", "gpu_layers"),
    ):
        value = re.search(r"params\." + native + r"\s*=\s*(\d+)\s*;", bridge)
        actual = re.search(r"\b" + sample + r":\s*(\d+)\b", lifecycle)
        assert value and actual and value.group(1) == actual.group(1), (native, sample)
    assert 'sampling: "greedy"' in lifecycle
    assert "llama_sampler_init_greedy()" in bridge

def test_native_owner_observation_uses_existing_opt_in_foreground_and_cadence():
    src = ROOT / "remote_worker_gui/src-tauri/src"
    collector = (src / "android_resource_snapshot.rs").read_text()
    for name in ("android_native_executor.rs", "android_llama_runtime.rs"):
        owner = (src / name).read_text()
        assert "android_resource_snapshot::sample(true, true).ok().flatten()" in owner
        assert "ObservedOwner::new(engine" in owner
        assert "sample.observe_owner(owner_observations.snapshot(), resources)" in owner
    assert "opted_in: false" in collector
    assert "if !state.opted_in || !foreground" in collector
    assert "in_foreground(env) != Some(true)" in collector
    assert "sample_is_fresh(active.unwrap_or(false)," in collector
    assert "active: Option<bool>" in collector
    assert "sample_with_activity(foreground, Some(active))" in collector
    assert "observed_runtime_phase().ok().map" in collector
    assert "active," in collector
    assert "15_000" in collector and "60_000" in collector


def test_manual_benchmark_ipc_and_native_entry_fail_closed_before_side_effects():
    src = ROOT / "remote_worker_gui/src-tauri/src"
    lib = (src / "lib.rs").read_text()
    runtime = (src / "android_llama_runtime.rs").read_text()
    assert "const MANUAL_NATIVE_BENCHMARK_ENABLED: bool = false;" in lib
    gate = lib.split("fn require_manual_native_benchmark()", 1)[1].split("// Explicit manual command", 1)[0]
    assert "if !MANUAL_NATIVE_BENCHMARK_ENABLED" in gate
    assert 'Err("Benchmark natywny wyłączony".into())' in gate
    assert "NATIVE_DISPATCH_ENABLED" not in gate
    command = lib.split("async fn benchmark_reserved_phone_gguf(", 1)[1].split("#[tauri::command]", 1)[0]
    assert command.split("{", 1)[1].lstrip().startswith("require_manual_native_benchmark()?;")
    assert command.index("require_manual_native_benchmark()?;") < command.index("run_reserved_benchmark(")
    entry = runtime.split("pub(crate) async fn run_reserved_benchmark(", 1)[1]
    assert entry.split("{", 1)[1].lstrip().startswith("crate::require_manual_native_benchmark()?;")
    for effect in ("acquire_native_generation()", "fetch_resource_reservation(&base", "load_verified_embedded_model("):
        assert entry.index("require_manual_native_benchmark()?;") < entry.index(effect)
    assert lib.count("android_llama_runtime::run_reserved_benchmark(") == 1


def test_preparation_keeps_separate_reservation_and_retains_hold():
    src = ROOT / "remote_worker_gui/src-tauri/src"
    lib = (src / "lib.rs").read_text()
    quic = (src / "android_model_quic.rs").read_text()
    command = lib.split("async fn prepare_reserved_phone_gguf(", 1)[1].split("const MANUAL_NATIVE_BENCHMARK_ENABLED", 1)[0]
    assert "download_reserved_preparation(" in command
    assert "prepared_local_hold_retained" in command
    entry = quic.split("pub(crate) async fn download_reserved_preparation", 1)[1].split("pub(crate) fn probe_protocol", 1)[0]
    assert entry.index("acquire_local_operation()?") < entry.index("fetch_resource_reservation(")
    assert entry.index("credential_use_permit()?") < entry.index("fetch_resource_reservation(")
    assert 'reserved_operation_gate("prepare_gguf"' in entry
    assert "check_local_resource_clearance()?" in entry
    assert "authorization.check_reserved(" in entry
    assert "begin_exclusive_update()?" in entry
    assert "after_joined_success(" in entry
    assert "load_verified_embedded_model(" not in entry
    assert "reconcile(" not in entry
    # #295 B: only the already verified preparation readback produces the
    # local metadata result. It cannot grant an allocation or release hold.
    lifecycle = (src / "android_model_lifecycle.rs").read_text()
    readback = lifecycle.split("pub(crate) fn after_joined_success(", 1)[1].split("pub(crate) fn matches(", 1)[0]
    assert readback.index("verify_joined_readback(") < readback.index("after_verified_readback(")
    cache_observation = (src / "android_cache_observation.rs").read_text()
    verified = cache_observation.split("fn verify_readback", 1)[1].split("fn discard_if_same", 1)[0]
    assert verified.index("verify_model(file, approved.size_bytes, &approved.sha256)") < verified.index("let observation = CacheObservation")
    assert readback.count("verify_joined_readback(") == 1
    assert entry.rindex("?(true, disk)?") < entry.index("observation.publish(_gate.cache_mutation())")
    assert "window.cache_mutation()" in readback
    assert "verify_model(" not in cache_observation.split("fn read_at", 1)[1].split("pub(crate) struct Mutation", 1)[0]
    assert 'estimate.readback_changed()' in readback
    assert "memory_estimate" in command
    assert "memory_estimate" in entry
    assert entry.index("after_joined_success(") < entry.rindex("?(true, disk)?")
    estimator = (src / "android_memory_estimate.rs").read_text()
    for field in ("weights_bytes", "kv_cache_bytes", "runtime_overhead_bytes", "additional_peak_bytes", "resource_sample_id"):
        assert f"{field}: None" in estimator
    assert 'state: "unknown"' in estimator
    gate = (src / "android_resource_gate.rs").read_text()
    # #295 practical path: pre-start free-RAM check for small models only.
    assert "memory_unknown:" in gate and "MAX_SMALL_MODEL_BYTES" in gate
    for forbidden in ("reqwest::", "llama_model_load", "llama_init_from_model", "android_telemetry::", "set_enabled("):
        assert forbidden not in estimator

def test_resource_revisions_are_local_history_and_never_admission():
    src = ROOT / "remote_worker_gui/src-tauri/src"
    gate = (src / "android_resource_gate.rs").read_text()
    prefs = (src / "android_resource_preferences.rs").read_text()
    observation = (src / "android_runtime_observation.rs").read_text()
    quic = (src / "android_model_quic.rs").read_text()
    assert "resource_revisions: crate::android_resource_gate::RevisionView" in observation
    assert "applied_revision: None" in gate and 'applied_state: "unknown"' in gate
    assert "applied_revision = " not in gate
    assert "self.revision == other.revision" in prefs and "self.generation == other.generation" in prefs
    assert "self.forced_energy = None;" in gate
    assert "if force && matches!(operation, Operation::Prepare | Operation::Reuse)" in gate
    assert "let energy = self.forced_energy.take()?" in gate
    assert "verify_execution(&self.preferences, false).ok()?" in gate
    assert gate.count("crate::android_resource_snapshot::safety_energy(operation.works_in_background())?") == 1
    entry = quic.split("pub(crate) async fn download_reserved_preparation", 1)[1].split("pub(crate) fn probe_protocol", 1)[0]
    assert entry.index("PreparationRevisionScope::begin(&_operation)") < entry.index("fetch_resource_reservation(")
    assert entry.index("authorization.check_reserved(") < entry.index("gate.checked_preparation(")
    assert "?(force, None).map(|_| ())" in entry
    assert entry.index("after_joined_success(") < entry.index("let usable_bytes =") < entry.index("?(true, disk)?") < entry.index("preparation_revision.complete(checked)")
    assert entry.count("android_private_free_bytes()?") == 1
    assert 'owner_kind: "preparation_operation"' in gate
    assert "preparation_epoch" in observation and "state.try_lock()" in observation
    scope = observation.split("impl Scope<'_>", 1)[1].split("static STORE:", 1)[0]
    assert "resource_revisions" not in scope and "preparation_epoch" not in scope
    assert "state.lock()" not in scope
    assert 'return check_memory(limits, memory);' in gate
    for term in ("android_telemetry::", "release_reservation(", "send_ack("):
        assert term not in gate

def test_c3_projection_uses_only_existing_manual_diagnostic_and_separate_evidence():
    source=HTML.read_text()
    src=ROOT / "remote_worker_gui/src-tauri/src"
    runtime=(src / "android_runtime_observation.rs").read_text()
    cache=(src / "android_cache_observation.rs").read_text()
    read=runtime.split("pub(crate) fn read_runtime_snapshot(",1)[1].split("#[cfg(all(test, unix))]",1)[0]
    attach=runtime.split("fn attach_cache_observation(",1)[1].split("#[cfg(all(test, any",1)[0]
    assert read.count("android_cache_observation::latest(&root)")==1
    assert "proof.valid_at_wall(time)" in attach
    assert "snapshot.cache_observed_at_ms = now;" in attach
    assert "current_session" not in attach and "verified_digest" not in attach
    assert "applied_revision" not in attach and "coordinator_readiness" not in attach
    assert "self.valid_until_ms.checked_sub(self.verified_at_ms) == Some(VALID_MS)" in cache
    assert source.count("invoke('inspect_embedded_llama_engine')")==1
    assert source.count("void inspectNativeDiagnostics();")==1
    assert source.count("renderResourceEvidence(")==2
    render=source.split("function renderResourceEvidence(",1)[1].split("function renderRuntimeSnapshot(",1)[0]
    for forbidden in ("invoke(", "fetch(", "setTimeout(", "setInterval(", "innerHTML", "localStorage", "sessionStorage"):
        assert forbidden not in render
    assert "h.checked_revision===desired" in render
    assert "r.applied_revision===null" in render
    assert "now<c.valid_until_ms" in render
    assert "c.valid_until_ms-c.verified_at_ms===15000" in render
    assert "c.verified_at_ms,now" in render
    assert "c.sha256" in render and "h.owner.sha256" in render
    assert "snapshot.current_session" not in render
    assert "renderEvidenceRows('runtimeCacheValues',valid?" in render

def test_c3_ui_freshness_identity_and_history_boundaries():
    subprocess.run(["node","-e",r"""
const assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
const html=fs.readFileSync(process.argv[1],'utf8');
const elements=new Map(), get=id=>{
 if(!elements.has(id))elements.set(id,{textContent:'',hidden:true,addEventListener(){},replaceChildren(...nodes){this.children=nodes;}});
 return elements.get(id);
};
const now=1796216400000;
class Clock extends Date{static now(){return now;}}
const ctx=vm.createContext({Date:Clock,document:{getElementById:get,createElement(){return {textContent:''};}},window:{}});
vm.runInContext(html.slice(html.indexOf('const diagnosticText='),html.indexOf('const phoneStartButton=')),ctx);
const render=s=>{ctx.fixture=s;vm.runInContext('renderRuntimeSnapshot(fixture)',ctx);};
const rows=id=>Object.fromEntries((get(id).children||[]).reduce((a,v,i,arr)=>i%2?a:[...a,[v.textContent,arr[i+1].textContent]],[]));
const rev='a'.repeat(32),reserve=1000000000;
const artifact={model_id:1,version_id:2,decision_id:3,sha256:'b'.repeat(64),size_bytes:4096};
const configured=value=>({state:'configured',value}),limit=(state,desired,observed)=>({state,desired,observed});
const base={schema_version:1,scope:'app_process',observed_at_ms:now,
 resource_revisions:{schema_version:1,scope:'local_preparation_history',desired_revision:rev,checked_revision:rev,
  checked_state:'recent_preparation_history',applied_revision:null,applied_state:'unknown',observed_at_ms:now,
  last_preparation_check:{schema_version:1,policy_version:1,owner_kind:'preparation_operation',
   owner:{...artifact,session_id:'c'.repeat(32)},operation:'prepare',checked_revision:rev,
   checked_at_ms:now-1,energy_observed_at_ms:now-2,disk:{state:'checked',effective_reserve_bytes:reserve,
   additional_bytes:0,required_bytes:reserve,usable_bytes:reserve,observed_at_ms:now-3},desired_disk_reserve_bytes:configured(reserve),
   min_battery_percent:limit('checked',configured(0),0),max_thermal_status:limit('not_configured',{state:'not_configured'},null),
   require_charging:limit('not_required',configured(false),null),ram_reserve_bytes:limit('not_applicable',configured(0),null),
   max_execution_ram_bytes:limit('not_applicable',{state:'unknown'},null),
   max_context_size:limit('not_applicable',{state:'not_configured'},null),max_threads:limit('not_applicable',configured(3),null)}},
 cache_observed_at_ms:now,cache_observation:{...artifact,model_id:9,schema_version:1,state:'verified_local',
  scope:'app_process_cache_observation',verification_method:'sha256_size_gguf_magic',verification_id:'d'.repeat(32),
  process_session_id:'e'.repeat(32),cache_generation:1,verified_at_ms:now-14999,valid_until_ms:now+1}};
const good=()=>structuredClone(base);
render(good());
assert.equal(rows('runtimeRevisionValues')['Sprawdzona (checked) przy odczycie'],rev);
assert.equal(rows('runtimeRevisionValues')['Zastosowana (applied)'],'Nieznana — brak dowodu wykonania');
assert.equal(rows('runtimePreparationValues')['Model / wersja / decyzja'],'1 / 2 / 3');
assert.equal(rows('runtimeCacheValues')['Model / wersja / decyzja'],'9 / 2 / 3');
assert.equal(rows('runtimePreparationValues').Bateria,'Sprawdzono · odczyt: 0% · żądane: 0%');
assert.equal(rows('runtimeCacheValues')['Zweryfikowano'],new Date(now-14999).toLocaleString('pl-PL'));
for(const mutate of [
 s=>{s.cache_observation.verified_at_ms=now-15000;s.cache_observation.valid_until_ms=now;},
 s=>{s.cache_observation.verified_at_ms=now+1;s.cache_observation.valid_until_ms=now+15001;},
 s=>{s.cache_observation.valid_until_ms+=1;},
 s=>{s.cache_observed_at_ms=now+1;},
 s=>{s.cache_observation.cache_generation=0;},
 s=>{s.cache_observation.decision_id=0;},
 s=>{s.cache_observation.size_bytes=17179869185;},
 s=>{s.cache_observation.process_session_id='bad';},
 s=>{s.cache_observation.scope='remote_attestation';},
 s=>{s.cache_observation.schema_version=2;}
]){
 const s=good();mutate(s);render(s);
 assert.equal(get('runtimeCacheValues').hidden,true);
 assert.match(get('runtimeCacheStatus').textContent,/Brak ważnego dowodu/);
 assert.equal(rows('runtimeRevisionValues')['Sprawdzona (checked) przy odczycie'],rev);
}
for(const mutate of [
 r=>r.checked_revision='f'.repeat(32),
 r=>r.desired_revision='f'.repeat(32),
 r=>r.checked_state='unknown',
 r=>r.last_preparation_check.disk.observed_at_ms=now-15000
]){
 const s=good();mutate(s.resource_revisions);render(s);
 assert.equal(rows('runtimeRevisionValues')['Sprawdzona (checked) przy odczycie'],'Nieznana / nieaktualna');
 assert.equal(rows('runtimePreparationValues')['Rewizja historyczna'],rev);
}
for(const mutate of [
 h=>h.checked_at_ms=now+1,
 h=>h.disk.required_bytes=reserve-1,
 h=>h.disk.usable_bytes=reserve-1,
 h=>h.min_battery_percent.observed=101,
 h=>h.max_threads.state='checked',
 h=>h.owner.sha256='bad'
]){
 const s=good();mutate(s.resource_revisions.last_preparation_check);render(s);
 assert.equal(get('runtimePreparationValues').hidden,true);
 assert.equal(rows('runtimeRevisionValues')['Sprawdzona (checked) przy odczycie'],'Nieznana / nieaktualna');
}
const s=good();s.resource_revisions.applied_revision=rev;s.resource_revisions.applied_state='applied';render(s);
assert.equal(get('runtimeRevisionValues').hidden,true);
assert.equal(get('runtimePreparationValues').hidden,true);
render(null);
for(const id of ['runtimeRevisionValues','runtimePreparationValues','runtimeCacheValues']){
 assert.equal(get(id).hidden,true);assert.equal(get(id).children.length,0);
}
""",str(HTML)],check=True)

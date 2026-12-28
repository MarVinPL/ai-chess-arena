// App-private bridge to the exact pinned llama.cpp ABI used by CI.
//
// This library exports no user-controlled HTTP, UI or scheduling interface.
// Only the trusted executor may call it after independently verifying the
// GGUF bytes and acquiring its exclusive model-session ownership. The bridge
// supports exactly one model at a time. A return code is NOT lease approval.
// Rust owns the execution lifetime and validates the resulting chess move.
#include "llama.h"
#include <mutex>
#include <atomic>
#include <cstring>
#include <vector>
#include <string>
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <dlfcn.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

namespace {
std::mutex engine_mutex;
llama_model * loaded_model = nullptr;
FILE * loaded_file = nullptr; // Own the duplicate until model destruction.
bool backend_initialized = false;
// The CPU backend is a separate library per instruction set. Load the best one
// for this phone, only from the app-private directory that holds this bridge.
bool load_cpu_backend() {
    if (ggml_backend_dev_by_type(GGML_BACKEND_DEVICE_TYPE_CPU) != nullptr) return true;
    static const char anchor = 0;
    Dl_info self{};
    if (dladdr(&anchor, &self) == 0 || self.dli_fname == nullptr) return false;
    const std::string path(self.dli_fname);
    const auto slash = path.rfind('/');
    if (path.front() != '/' || slash == std::string::npos) return false;
    ggml_backend_load_all_from_path(path.substr(0, slash).c_str());
    return ggml_backend_dev_by_type(GGML_BACKEND_DEVICE_TYPE_CPU) != nullptr;
}
// STOP may be raised while generation holds engine_mutex. It remains sticky
// until the old model is destroyed; a new invocation must not clear it.
std::atomic<bool> stop_requested{false};
// Speed test of the test app only; 0 keeps the Arena settings. Cleared on model close.
std::atomic<int> speed_test_threads{0};
std::atomic<bool> inference_active{false};
enum class RuntimePhase : int { NoModel, Loading, Loaded, Generating, Unloading };
std::atomic<RuntimePhase> runtime_phase{RuntimePhase::NoModel};
// The engine mutex already serializes writers. Observation readers use a
// bounded atomic sequence check, never the engine mutex or a live context.
static_assert(std::atomic<uint64_t>::is_always_lock_free, "Runtime observation requires lock-free u64");
std::atomic<uint64_t> observation_revision{0};
std::atomic<uint64_t> context_observation[5]{};
std::atomic<bool> context_observed{false};
std::atomic<uint64_t> context_observed_at_ms{0};
void observe_phase(RuntimePhase phase) {
    observation_revision.fetch_add(1); // odd: writer in progress
    if (phase == RuntimePhase::NoModel || phase == RuntimePhase::Loading ||
        phase == RuntimePhase::Generating) {
        for (auto &value : context_observation) value.store(0);
        context_observed.store(false);
        context_observed_at_ms.store(0);
    }
    runtime_phase.store(phase);
    observation_revision.fetch_add(1); // even: complete observation
}
void observe_context(llama_context * ctx) {
    const auto threads = llama_n_threads(ctx);
    const auto batch_threads = llama_n_threads_batch(ctx);
    const uint64_t values[] = {llama_n_ctx(ctx), llama_n_batch(ctx), llama_n_ubatch(ctx),
        threads > 0 ? static_cast<uint64_t>(threads) : 0,
        batch_threads > 0 ? static_cast<uint64_t>(batch_threads) : 0};
    const bool valid = std::all_of(values, values + 5, [](uint64_t v) { return v > 0; });
    observation_revision.fetch_add(1);
    for (size_t i = 0; i < 5; ++i) context_observation[i].store(valid ? values[i] : 0);
    const auto now_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
    context_observed_at_ms.store(valid && now_ms > 0 ? static_cast<uint64_t>(now_ms) : 0);
    context_observed.store(valid);
    observation_revision.fetch_add(1);
}

}

// Called under the Rust executor permit before starting the owner thread.
extern "C" __attribute__((visibility("default")))
int arena_llama_begin_session() noexcept {
    std::lock_guard<std::mutex> guard(engine_mutex);
    if (loaded_model != nullptr) return -1;
    stop_requested.store(false, std::memory_order_release);
    return 0;
}

// Both entry points share exactly the same model lifecycle and generation loop.
// A supplied descriptor must already have been verified by the trusted caller.
static int open_model(const char * path, FILE * file) noexcept {
    std::lock_guard<std::mutex> guard(engine_mutex);
    if (loaded_model != nullptr) return -2;
    if (stop_requested.load(std::memory_order_acquire)) return -4;
    // Do not touch the shared file offset when an existing owner rejects us.
    if (file != nullptr && fseeko(file, 0, SEEK_SET) != 0) return -1;
    observe_phase(RuntimePhase::Loading);
    if (!backend_initialized) {
        if (!load_cpu_backend()) {
            observe_phase(RuntimePhase::NoModel);
            return -5;
        }
        llama_backend_init();
        backend_initialized = true;
    }
    llama_model_params params = llama_model_default_params();
    params.n_gpu_layers = 0;  // CPU-only until Android GPU backend is verified
    params.progress_callback = [](float, void *) {
        return !stop_requested.load(std::memory_order_acquire);
    };
    llama_model *model = file != nullptr
        ? llama_model_load_from_file_ptr(file, params)
        : llama_model_load_from_file(path, params);
    if (model != nullptr && stop_requested.load(std::memory_order_acquire)) {
        llama_model_free(model);
        model = nullptr;
    }
    if (model == nullptr) {
        observe_phase(RuntimePhase::NoModel);
        return -3;
    }
    loaded_model = model;
    loaded_file = file;
    observe_phase(RuntimePhase::Loaded);
    return 0;
}

extern "C" __attribute__((visibility("default")))
int arena_llama_model_open(const char * private_gguf_path) noexcept {
    if (private_gguf_path == nullptr || private_gguf_path[0] != '/') return -1;
    if (std::strlen(private_gguf_path) > 4096) return -1;
    return open_model(private_gguf_path, nullptr);
}

// Borrow a read-only regular-file descriptor. No path reopening is needed in
// an isolated Android service. The caller must not seek or mutate the backing
// file during this exclusive session; dup shares the original file offset.
extern "C" __attribute__((visibility("default")))
int arena_llama_model_open_fd(int verified_fd) noexcept {
    if (verified_fd < 0) return -1;
    const int fd = fcntl(verified_fd, F_DUPFD_CLOEXEC, 0);
    if (fd < 0) return -1;
    const int flags = fcntl(fd, F_GETFL);
    struct stat info {};
    if (flags < 0 || (flags & O_ACCMODE) != O_RDONLY ||
        fstat(fd, &info) != 0 || !S_ISREG(info.st_mode) || info.st_size < 4) {
        close(fd);
        return -1;
    }
    FILE * file = fdopen(fd, "rb");
    if (file == nullptr) {
        close(fd);
        return -1;
    }
    const int result = open_model(nullptr, file);
    if (result != 0) fclose(file);
    return result;
}

extern "C" __attribute__((visibility("default")))
void arena_llama_model_close() noexcept {
    // Cancel first; mutex acquisition waits for in-flight generation to exit.
    stop_requested.store(true, std::memory_order_release);
    std::lock_guard<std::mutex> guard(engine_mutex);
    speed_test_threads.store(0, std::memory_order_release);
    if (loaded_model != nullptr) {
        observe_phase(RuntimePhase::Unloading);
        llama_model_free(loaded_model);
        loaded_model = nullptr;
    }
    if (loaded_file != nullptr) {
        fclose(loaded_file);
        loaded_file = nullptr;
    }
    observe_phase(RuntimePhase::NoModel);
}

extern "C" __attribute__((visibility("default")))
int arena_llama_request_stop() noexcept {
    stop_requested.store(true, std::memory_order_release);
    // This is an instruction, NOT a verified STOP/ACK.
    return 0;
}

extern "C" __attribute__((visibility("default")))
int arena_llama_inference_quiesced() noexcept {
    // No generation may begin after a sticky STOP on the current model.
    // This local signal alone is insufficient for coordinator ACK.
    return stop_requested.load(std::memory_order_acquire) &&
           !inference_active.load(std::memory_order_acquire) &&
           runtime_phase.load(std::memory_order_acquire) == RuntimePhase::NoModel ? 1 : 0;
}

extern "C" __attribute__((visibility("default")))
int arena_llama_model_is_open() noexcept {
    std::lock_guard<std::mutex> guard(engine_mutex);
    return loaded_model == nullptr ? 0 : 1;
}

extern "C" __attribute__((visibility("default")))
int arena_llama_runtime_phase() noexcept {
    // Diagnostics must never wait for model loading or a generation holding engine_mutex.
    return static_cast<int>(runtime_phase.load(std::memory_order_acquire));
}


// The build pipeline supplies an identity of the pinned source and packaged
// library inputs. A prototype compiled without provenance reports unknown.
#ifndef ARENA_LLAMA_BUILD_ID
#define ARENA_LLAMA_BUILD_ID ""
#endif
extern "C" __attribute__((visibility("default")))
const char * arena_llama_build_identity_v1() noexcept { return ARENA_LLAMA_BUILD_ID; }

// #295 B3b: static metadata sizing for a SYNTHETIC arena only.
// No graph/context/model is constructed, no backend initialized, no heap,
// locks or execution state accessed. Not a real graph capacity proof.
// The caller owns a valid writable, aligned array of exactly four u64s.
// Return 1 = PARTIAL sizes, never admission success; -1 = refused.
// Fields: per tensor slot, requested tensor arena, requested graph object,
// sum of the two arena requests. Excludes context/allocator/OS overhead.
extern "C" __attribute__((visibility("default")))
int arena_llama_planner_metadata_v1(uint32_t tensor_slots, uint32_t graph_capacity,
                                   uint64_t * out, int out_len) noexcept {
    if (out == nullptr || out_len != 4) return -1;
    out[0] = out[1] = out[2] = out[3] = 0;
    // Synthetic support quota only: not a claim about a Llama graph.
    constexpr uint32_t max_count = 8192;
    if (tensor_slots == 0 || tensor_slots > max_count ||
        graph_capacity == 0 || graph_capacity > max_count) return -1;
    // Pinned ggml.c: sizeof(object)+sizeof(tensor), and graph_nbytes.
    // Hash table selection is a bounded binary search over 32 primes.
    const uint64_t slot = ggml_tensor_overhead();
    const uint64_t graph = ggml_graph_overhead_custom(graph_capacity, false);
    if (slot == 0 || graph == 0 || slot > UINT64_MAX / tensor_slots) return -1;
    const uint64_t tensors = slot * tensor_slots;
    if (graph > UINT64_MAX - tensors) return -1;
    out[0] = slot;
    out[1] = tensors;
    out[2] = graph;
    out[3] = tensors + graph;
    return 1;
}


// v1: phase, context-observed flag, effective ctx/batch/ubatch/threads/
// batch-threads, original context wall-clock ms (0 unknown), revision. Last observed context for this loaded model, not a live
// context pointer or guarantee of availability. Cleared on every new
// generation, load and close. A racing writer yields unknown.
extern "C" __attribute__((visibility("default")))
int arena_llama_runtime_observation_v1(uint64_t * out, int len) noexcept {
    if (out == nullptr || len != 9) return -1;
    std::fill_n(out, 9, uint64_t{0});
    const auto before = observation_revision.load();
    if (before & 1) return -2;
    uint64_t value[9] = {};
    value[0] = static_cast<uint64_t>(runtime_phase.load());
    value[1] = context_observed.load() ? 1 : 0;
    if (value[1]) for (size_t i = 0; i < 5; ++i) value[i + 2] = context_observation[i].load();
    value[7] = context_observed_at_ms.load();
    value[8] = before;
    if (before != observation_revision.load()) return -2;
    std::copy_n(value, 9, out);
    return 0;
}


// Upper bound for one chess position; UCI moves have 4 or 5 characters.
constexpr size_t max_legal_moves = 256;

// Split the caller's space-separated move list. Empty result means invalid.
static std::vector<std::string> split_legal_moves(const char * list, int length) {
    std::vector<std::string> moves;
    if (list == nullptr || length < 4 || length > static_cast<int>(max_legal_moves * 6)) return moves;
    std::string move;
    for (int i = 0; i <= length; i++) {
        if (i < length && list[i] != ' ') { move += list[i]; continue; }
        if (move.size() < 4 || move.size() > 5 || moves.size() == max_legal_moves) return {};
        moves.push_back(move);
        move.clear();
    }
    return moves;
}

// The most probable token that continues at least one legal move, or -1.
// The same rule as the GBNF grammar on the Arena server: the model still
// chooses, but only among moves that exist in this position.
static llama_token best_legal_token(
    const llama_vocab * vocab, const float * logits,
    const std::vector<std::string> & legal, const std::string & written
) {
    std::vector<std::string> rests;
    for (const auto & move : legal) {
        if (move.size() > written.size() && move.compare(0, written.size(), written) == 0)
            rests.push_back(move.substr(written.size()));
    }
    llama_token best = -1;
    const int32_t count = llama_vocab_n_tokens(vocab);
    for (llama_token id = 0; id < count; id++) {
        if (best >= 0 && !(logits[id] > logits[best])) continue;
        char piece[8];
        // A piece longer than any move is reported as a negative length.
        const int bytes = llama_token_to_piece(vocab, id, piece, static_cast<int>(sizeof(piece)), 0, false);
        if (bytes < 1 || bytes > 5) continue;
        for (const auto & rest : rests) {
            if (rest.compare(0, static_cast<size_t>(bytes), piece, static_cast<size_t>(bytes)) == 0) {
                best = id;
                break;
            }
        }
    }
    return best;
}

// Bounded CPU-only experimental text generation. This routine is internal:
// neither the JS webview nor the remote-worker dispatch can call it yet.
// Returns negative on model/ABI/tokenization/decode errors; output buffer is
// always NUL-terminated on success. Caller validates exact UCI + legal list.
static int generate_greedy(
    const char * prompt, int prompt_len, int max_tokens,
    char * output, int output_capacity, uint64_t * metrics = nullptr, bool benchmark = false,
    const std::vector<std::string> * legal = nullptr
) noexcept {
    if (prompt == nullptr || output == nullptr ||
        prompt_len < 1 || prompt_len > 8192 ||
        max_tokens < 1 || max_tokens > 64 ||
        output_capacity < 2 || output_capacity > 4096) return -1;
    std::lock_guard<std::mutex> guard(engine_mutex);
    if (loaded_model == nullptr) return -2;
    inference_active.store(true, std::memory_order_release);
    observe_phase(RuntimePhase::Generating);
    struct ActivityCleanup {
        ~ActivityCleanup() {
            inference_active.store(false, std::memory_order_release);
            observe_phase(RuntimePhase::Loaded);
        }
    } activity_cleanup;
    if (stop_requested.load(std::memory_order_acquire)) return -11;
    output[0] = '\0';

    using Clock = std::chrono::steady_clock;
    const auto ns = [](Clock::duration d) { return static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(d).count()); };
    const auto total_start = Clock::now();
    const auto context_start = Clock::now();
    llama_context_params params = llama_context_default_params();
    params.n_ctx = 2048;
    params.n_batch = 1024;
    params.n_ubatch = 1024;
    params.n_threads = 2;
    params.n_threads_batch = 2;
    if (const int threads = speed_test_threads.load(std::memory_order_acquire)) {
        params.n_threads = threads;
        params.n_threads_batch = threads;
    }
    params.abort_callback = [](void *) {
        return stop_requested.load(std::memory_order_acquire);
    };
    llama_context * ctx = llama_init_from_model(loaded_model, params);
    const auto context_ns = ns(Clock::now() - context_start);
    if (ctx == nullptr) return -3;
    observe_context(ctx);
    struct ContextCleanup {
        llama_context * ptr;
        ~ContextCleanup() { llama_free(ptr); }
    } context_cleanup{ctx};
    const llama_vocab * vocab = llama_model_get_vocab(loaded_model);
    if (vocab == nullptr) return -4;
    std::vector<llama_token> tokens(1024);
    const auto tokenize_start = Clock::now();
    int n = llama_tokenize(vocab, prompt, prompt_len,
                           tokens.data(), static_cast<int>(tokens.size()),
                           true, false);
    if (n < 1 || n > 1024 || n + max_tokens >= 2048) return -5;
    const auto tokenize_ns = ns(Clock::now() - tokenize_start);
    tokens.resize(static_cast<size_t>(n));
    if (stop_requested.load(std::memory_order_acquire)) return -11;
    llama_batch_ext * batch = llama_batch_ext_init(ctx);
    if (batch == nullptr) return -6;
    struct BatchCleanup {
        llama_batch_ext * ptr;
        ~BatchCleanup() { llama_batch_ext_free(ptr); }
    } batch_cleanup{batch};
    llama_pos next_pos = 0;
    // One sequence, consecutive positions, logits only for the last token.
    // Positions advance only after a successful decode.
    const auto decode = [&](const llama_token * ids, int count) {
        llama_batch_ext_clear(batch);
        int32_t last = -1;
        for (int i = 0; i < count; i++) {
            last = llama_batch_ext_add_token(batch, 0, ids[i]);
            const llama_pos pos = next_pos + i;
            if (last < 0 || !llama_batch_ext_set_pos(batch, last, &pos)) return -1;
        }
        if (!llama_batch_ext_set_output_logits(batch, last, true)) return -1;
        const int32_t status = llama_process(ctx, LLAMA_PROCESS_TYPE_DECODE, batch);
        if (status == 0) next_pos += count;
        return static_cast<int>(status);
    };
    const auto prompt_start = std::chrono::steady_clock::now();
    if (decode(tokens.data(), n) != 0) return -6;
    const auto prompt_end = std::chrono::steady_clock::now();
    if (stop_requested.load(std::memory_order_acquire)) return -11;

    llama_sampler * sampler = llama_sampler_init_greedy();
    if (sampler == nullptr) return -7;
    struct SamplerCleanup {
        llama_sampler * ptr;
        ~SamplerCleanup() { llama_sampler_free(ptr); }
    } sampler_cleanup{sampler};

    int used = 0;
    uint64_t decoded = 0, generated = 0, decode_ns = 0, sampling_ns = 0;
    const auto decode_one = [&](llama_token next) {
        const auto start = Clock::now();
        const int status = decode(&next, 1);
        decode_ns += ns(Clock::now() - start);
        if (status == 0) ++decoded;
        return status;
    };
    for (int step = 0; step < max_tokens; step++) {
        if (stop_requested.load(std::memory_order_acquire)) return -11;
        const auto sampling_start = Clock::now();
        llama_token next = -1;
        if (legal == nullptr) {
            next = llama_sampler_sample(sampler, ctx, -1);
        } else {
            const float * logits = llama_get_logits_ith(ctx, -1);
            if (logits != nullptr) next = best_legal_token(vocab, logits, *legal, output);
            if (next < 0) return -12;
        }
        sampling_ns += ns(Clock::now() - sampling_start);
        ++generated; // Includes sampled EOG; decoded counts successful evals only.
        if (llama_vocab_is_eog(vocab, next)) break;
        if (benchmark) {
            if (decode_one(next) != 0) return -10;
            continue;
        }
        char piece[256];
        int bytes = llama_token_to_piece(vocab, next, piece,
                                        static_cast<int>(sizeof(piece)), 0, false);
        if (bytes < 0 || bytes > static_cast<int>(sizeof(piece))) return -8;
        if (used + bytes >= output_capacity) return -9;
        bool newline = false;
        for (int i = 0; i < bytes; i++) {
            if (piece[i] == '\n' || piece[i] == '\r') {
                newline = true;
                break;
            }
            output[used++] = piece[i];
        }
        output[used] = '\0';
        if (newline) break;
        // A complete legal move ends the answer; nothing more to decode.
        if (legal != nullptr && std::find(legal->begin(), legal->end(), output) != legal->end()) break;
        if (stop_requested.load(std::memory_order_acquire)) return -11;
        if (decode_one(next) != 0) return -10;
    }
    if (stop_requested.load(std::memory_order_acquire)) return -11;
    if (legal != nullptr && std::find(legal->begin(), legal->end(), output) == legal->end()) return -12;
    if (metrics != nullptr) {
        metrics[0] = static_cast<uint64_t>(n);
        metrics[1] = decoded;
        metrics[2] = ns(prompt_end - prompt_start);
        metrics[3] = decode_ns;
        metrics[4] = generated;
        metrics[5] = sampling_ns;
        metrics[6] = context_ns;
        metrics[7] = tokenize_ns;
        metrics[8] = ns(Clock::now() - total_start);
    }
    return used;
}

extern "C" __attribute__((visibility("default")))
int arena_llama_speed_test_threads_v1(int threads) noexcept {
    if (threads < 1 || threads > 8) return -1;
    speed_test_threads.store(threads, std::memory_order_release);
    return 0;
}

// Keep the existing inference ABI unchanged.
extern "C" __attribute__((visibility("default")))
int arena_llama_generate_greedy(const char * prompt, int prompt_len, int max_tokens,
                                char * output, int output_capacity) noexcept {
    return generate_greedy(prompt, prompt_len, max_tokens, output, output_capacity);
}

// Fixed workload, actual decoded token counts, no generated text exposed.
// Metrics are published only on complete, non-cancelled generation.
extern "C" __attribute__((visibility("default")))
int arena_llama_benchmark(uint64_t * metrics, int metrics_len) noexcept {
    if (metrics == nullptr || metrics_len != 4) return -1;
    std::fill_n(metrics, 4, uint64_t{0});
    constexpr char prompt[] = "Explain the rules of chess in a short paragraph.";
    char unused[2] = {};
    uint64_t full[9] = {};
    const int result = generate_greedy(prompt, sizeof(prompt) - 1, 32, unused, sizeof(unused), full, true);
    if (result == 0) std::copy_n(full, 4, metrics);
    return result;
}

// Versioned metrics ABI shared by the same generation loop. No partial samples.
extern "C" __attribute__((visibility("default")))
int arena_llama_generate_measured_v1(const char * prompt, int prompt_len, int max_tokens,
    char * output, int output_capacity, uint64_t * metrics, int metrics_len) noexcept {
    if (metrics == nullptr || metrics_len != 9) return -1;
    std::fill_n(metrics, 9, uint64_t{0});
    return generate_greedy(prompt, prompt_len, max_tokens, output, output_capacity, metrics);
}
// One chess move: the answer is always one of the space-separated legal moves.
extern "C" __attribute__((visibility("default")))
int arena_llama_generate_legal_v1(const char * prompt, int prompt_len, int max_tokens,
    const char * legal_moves, int legal_len,
    char * output, int output_capacity, uint64_t * metrics, int metrics_len) noexcept {
    if (metrics == nullptr || metrics_len != 9) return -1;
    std::fill_n(metrics, 9, uint64_t{0});
    const auto legal = split_legal_moves(legal_moves, legal_len);
    if (legal.empty()) return -1;
    return generate_greedy(prompt, prompt_len, max_tokens, output, output_capacity, metrics, false, &legal);
}
extern "C" __attribute__((visibility("default")))
int arena_llama_benchmark_v1(uint64_t * metrics, int metrics_len) noexcept {
    if (metrics == nullptr || metrics_len != 9) return -1;
    std::fill_n(metrics, 9, uint64_t{0});
    constexpr char prompt[] = "Explain the rules of chess in a short paragraph.";
    char unused[2] = {};
    return generate_greedy(prompt, sizeof(prompt) - 1, 32, unused, sizeof(unused), metrics, true);
}

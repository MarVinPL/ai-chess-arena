// JNI adapter for the same bridge used by the Worker, not a second runtime.
#include <atomic>
#include <cstdint>
#include <jni.h>

extern "C" int arena_llama_begin_session() noexcept;
extern "C" int arena_llama_model_open_fd(int) noexcept;
extern "C" int arena_llama_generate_measured_v1(
    const char *, int, int, char *, int, uint64_t *, int) noexcept;
extern "C" void arena_llama_model_close() noexcept;

namespace {
std::atomic<int> decode_status{0};
constexpr char prompt[] =
    "You are playing chess. Output only ONE move from the legal list in UCI notation. "
    "FEN: rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1\n"
    "Legal UCI moves: e2e4, d2d4\nUCI:";
}

extern "C" JNIEXPORT jboolean JNICALL
Java_pl_arena_stopprobe_ProbeExecutorService_openLlama(JNIEnv *, jclass, jint verified_fd) {
    // SHA-256 verification was performed inside this isolated process.
    if (arena_llama_begin_session() != 0) return JNI_FALSE;
    return arena_llama_model_open_fd(verified_fd) == 0 ? JNI_TRUE : JNI_FALSE;
}

extern "C" JNIEXPORT void JNICALL
Java_pl_arena_stopprobe_ProbeExecutorService_runLlama(JNIEnv *, jclass) {
    // The test workload uses the production greedy generation and metrics ABI.
    // The output is not submitted to Arena; exact Binder death is the STOP proof.
    for (;;) {
        char output[128] = {};
        uint64_t metrics[9] = {};
        const int result = arena_llama_generate_measured_v1(
            prompt, sizeof(prompt) - 1, 16, output, sizeof(output), metrics, 9);
        if (result < 0 || metrics[0] == 0) break;
        decode_status.store(1, std::memory_order_release);
    }
    arena_llama_model_close();
    decode_status.store(-1, std::memory_order_release);
}

extern "C" JNIEXPORT jint JNICALL
Java_pl_arena_stopprobe_ProbeExecutorService_decodeStatus(JNIEnv *, jclass) {
    return decode_status.load(std::memory_order_acquire);
}

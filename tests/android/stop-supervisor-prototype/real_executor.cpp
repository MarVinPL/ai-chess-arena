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
// No fixed prompt in native code; the typed workload crosses Binder.
}

extern "C" JNIEXPORT jboolean JNICALL
Java_pl_arena_stopprobe_ProbeExecutorService_openLlama(JNIEnv *, jclass, jint verified_fd) {
    // SHA-256 verification was performed inside this isolated process.
    if (arena_llama_begin_session() != 0) return JNI_FALSE;
    return arena_llama_model_open_fd(verified_fd) == 0 ? JNI_TRUE : JNI_FALSE;
}

extern "C" JNIEXPORT void JNICALL
Java_pl_arena_stopprobe_ProbeExecutorService_runLlama(
        JNIEnv * env, jclass, jstring input, jint max_tokens, jboolean repeat) {
    if (input == nullptr || max_tokens < 1 || max_tokens > 16) {
        arena_llama_model_close();
        decode_status.store(-1, std::memory_order_release);
        return;
    }
    const jsize length = env->GetStringUTFLength(input);
    const char * prompt = length > 0 && length <= 8192
        ? env->GetStringUTFChars(input, nullptr) : nullptr;
    bool ok = false;
    if (prompt != nullptr) {
        do {
            char output[128] = {};
            uint64_t metrics[9] = {};
            const int result = arena_llama_generate_measured_v1(
                prompt, length, max_tokens, output, sizeof(output), metrics, 9);
            ok = result >= 0 && metrics[0] != 0;
            if (ok) decode_status.store(1, std::memory_order_release);
        } while (ok && repeat == JNI_TRUE);
        env->ReleaseStringUTFChars(input, prompt);
    }
    // A real assignment is executed once, never a repeated synthetic workload.
    // The output stays private and is discarded; only Binder death proves STOP.
    arena_llama_model_close();
    decode_status.store(ok ? 1 : -1, std::memory_order_release);
}

extern "C" JNIEXPORT jint JNICALL
Java_pl_arena_stopprobe_ProbeExecutorService_decodeStatus(JNIEnv *, jclass) {
    return decode_status.load(std::memory_order_acquire);
}

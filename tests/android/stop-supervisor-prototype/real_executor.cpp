// JNI adapter for the same bridge used by the Worker, not a second runtime.
#include <atomic>
#include <cstdint>
#include <cstring>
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

extern "C" JNIEXPORT jbyteArray JNICALL
Java_pl_arena_stopprobe_ProbeExecutorService_runLlama(
        JNIEnv * env, jclass, jstring input, jint max_tokens, jboolean repeat) {
    if (input == nullptr || max_tokens < 1 || max_tokens > 16) {
        arena_llama_model_close();
        decode_status.store(-1, std::memory_order_release);
        return nullptr;
    }
    const jsize length = env->GetStringUTFLength(input);
    const char * prompt = length > 0 && length <= 8192
        ? env->GetStringUTFChars(input, nullptr) : nullptr;
    bool ok = false;
    char output[128] = {};
    int written = -1;
    if (prompt != nullptr) {
        do {
            std::memset(output, 0, sizeof(output));
            uint64_t metrics[9] = {};
            written = arena_llama_generate_measured_v1(
                prompt, length, max_tokens, output, sizeof(output), metrics, 9);
            ok = written >= 0 && written < static_cast<int>(sizeof(output)) && metrics[0] != 0;
            if (ok && repeat == JNI_TRUE) decode_status.store(1, std::memory_order_release);
        } while (ok && repeat == JNI_TRUE);
        env->ReleaseStringUTFChars(input, prompt);
    }
    // One shot for the assigned generation. No bytes leave the executor until
    // the shared bridge has closed its model and all native generation returned.
    arena_llama_model_close();
    decode_status.store(ok ? 1 : -1, std::memory_order_release);
    if (!ok || repeat == JNI_TRUE) return nullptr;
    jbyteArray result = env->NewByteArray(written);
    if (result != nullptr && written > 0) {
        env->SetByteArrayRegion(result, 0, written, reinterpret_cast<const jbyte *>(output));
    }
    return result;
}

extern "C" JNIEXPORT jint JNICALL
Java_pl_arena_stopprobe_ProbeExecutorService_decodeStatus(JNIEnv *, jclass) {
    return decode_status.load(std::memory_order_acquire);
}

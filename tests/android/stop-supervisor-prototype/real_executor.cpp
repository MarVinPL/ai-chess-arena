#include "llama.h"

#include <atomic>
#include <cstdio>
#include <jni.h>
#include <unistd.h>

namespace {
llama_model * model = nullptr;
llama_context * context = nullptr;
std::atomic<int> decode_status{0};
constexpr char prompt[] = "Choose a legal chess move from the starting position.";
}

extern "C" JNIEXPORT jboolean JNICALL
Java_pl_arena_stopprobe_ProbeExecutorService_openLlama(JNIEnv *, jclass, jint verified_fd) {
    // The isolated process received a read-only descriptor and verified its SHA-256.
    // Rewind the duplicate because the digest pass consumed the file.
    int fd = dup(verified_fd);
    if (fd < 0) return JNI_FALSE;
    FILE * file = fdopen(fd, "rb");
    if (file == nullptr) {
        close(fd);
        return JNI_FALSE;
    }
    if (fseeko(file, 0, SEEK_SET) != 0) {
        fclose(file);
        return JNI_FALSE;
    }

    llama_backend_init();
    llama_model_params model_params = llama_model_default_params();
    model_params.n_gpu_layers = 0;
    model = llama_model_load_from_file_ptr(file, model_params);
    fclose(file);
    if (model == nullptr) {
        llama_backend_free();
        return JNI_FALSE;
    }

    llama_context_params context_params = llama_context_default_params();
    context_params.n_ctx = 128;
    context_params.n_batch = 128;
    context_params.n_threads = 2;
    context_params.n_threads_batch = 2;
    context = llama_init_from_model(model, context_params);
    if (context == nullptr) {
        llama_model_free(model);
        model = nullptr;
        llama_backend_free();
        return JNI_FALSE;
    }
    // Success transfers the model and context to the single-use service process.
    return JNI_TRUE;
}

extern "C" JNIEXPORT void JNICALL
Java_pl_arena_stopprobe_ProbeExecutorService_runLlama(JNIEnv *, jclass) {
    llama_token tokens[128];
    int count = llama_tokenize(llama_model_get_vocab(model), prompt, sizeof(prompt) - 1,
                               tokens, 128, true, false);
    if (count > 0) {
        for (;;) {
            llama_memory_clear(llama_get_memory(context), false);
            if (llama_decode(context, llama_batch_get_one(tokens, count)) != 0) break;
            decode_status.store(1, std::memory_order_release);
        }
    }
    decode_status.store(-1, std::memory_order_release);
}

extern "C" JNIEXPORT jint JNICALL
Java_pl_arena_stopprobe_ProbeExecutorService_decodeStatus(JNIEnv *, jclass) {
    return decode_status.load(std::memory_order_acquire);
}

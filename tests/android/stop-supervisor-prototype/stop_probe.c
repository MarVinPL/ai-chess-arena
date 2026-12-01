#include <fcntl.h>
#include <jni.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>

static void * pinned_header;
static const size_t header_size = 4;

JNIEXPORT jboolean JNICALL Java_pl_arena_stopprobe_ProbeExecutorService_pinGgufHeader(
    JNIEnv *env, jclass type, jint fd) {
    (void)env;
    (void)type;
    struct stat info;
    int flags = fcntl(fd, F_GETFL);
    if (flags == -1 || (flags & O_ACCMODE) != O_RDONLY ||
        fstat(fd, &info) == -1 || !S_ISREG(info.st_mode) ||
        info.st_size < (off_t)header_size) {
        return JNI_FALSE;
    }
    void *header = mmap(NULL, header_size, PROT_READ, MAP_PRIVATE, fd, 0);
    if (header == MAP_FAILED) {
        return JNI_FALSE;
    }
    if (memcmp(header, "GGUF", header_size) != 0) {
        munmap(header, header_size);
        return JNI_FALSE;
    }
    // A verified mapping belongs to this single-use process until OS teardown.
    pinned_header = header;
    return JNI_TRUE;
}

JNIEXPORT void JNICALL Java_pl_arena_stopprobe_ProbeExecutorService_unpinGgufHeader(
    JNIEnv *env, jclass type) {
    (void)env;
    (void)type;
    munmap(pinned_header, header_size);
    pinned_header = NULL;
}

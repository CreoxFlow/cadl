/* cadl_jobs_core.c — Portable ISO C99 Work-Stealing Multi-Core Job System for CADL */
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif

#include <stdint.h>
#include <stdlib.h>

#if defined(_WIN32) && !defined(__EMSCRIPTEN__)
#include <windows.h>
#include <process.h>
#define CADL_JOBS_WIN32 1
#elif !defined(__EMSCRIPTEN__)
#include <pthread.h>
#include <unistd.h>
#define CADL_JOBS_POSIX 1
#endif

#define CADL_JOBS_MAX_WORKERS 32

typedef struct {
    int total_items;
    int chunk_size;
    volatile int next_idx;
    volatile int items_done;
    volatile int chunks_stolen;
    int worker_count;
#if defined(CADL_JOBS_WIN32)
    CRITICAL_SECTION lock;
    int lock_ready;
#elif defined(CADL_JOBS_POSIX)
    pthread_mutex_t lock;
    int lock_ready;
#endif
} CadlJobsState;

static CadlJobsState g_jobs;

int cadl_jobs_cpu_count(void) {
#if defined(CADL_JOBS_WIN32)
    SYSTEM_INFO si;
    GetSystemInfo(&si);
    return (si.dwNumberOfProcessors > 0) ? (int)si.dwNumberOfProcessors : 1;
#elif defined(CADL_JOBS_POSIX)
    long n = sysconf(_SC_NPROCESSORS_ONLN);
    return (n > 0) ? (int)n : 1;
#else
    return 1;
#endif
}

int cadl_jobs_init(int num_workers) {
    if (num_workers <= 0) num_workers = cadl_jobs_cpu_count();
    if (num_workers > CADL_JOBS_MAX_WORKERS) num_workers = CADL_JOBS_MAX_WORKERS;
    if (num_workers < 1) num_workers = 1;
    g_jobs.worker_count = num_workers;
#if defined(CADL_JOBS_WIN32)
    if (!g_jobs.lock_ready) {
        InitializeCriticalSection(&g_jobs.lock);
        g_jobs.lock_ready = 1;
    }
#elif defined(CADL_JOBS_POSIX)
    if (!g_jobs.lock_ready) {
        pthread_mutex_init(&g_jobs.lock, NULL);
        g_jobs.lock_ready = 1;
    }
#endif
    return g_jobs.worker_count;
}

void cadl_jobs_shutdown(void) {
#if defined(CADL_JOBS_WIN32)
    if (g_jobs.lock_ready) {
        DeleteCriticalSection(&g_jobs.lock);
        g_jobs.lock_ready = 0;
    }
#elif defined(CADL_JOBS_POSIX)
    if (g_jobs.lock_ready) {
        pthread_mutex_destroy(&g_jobs.lock);
        g_jobs.lock_ready = 0;
    }
#endif
    g_jobs.worker_count = 0;
}

int cadl_jobs_worker_count(void) {
    if (g_jobs.worker_count <= 0) return cadl_jobs_init(0);
    return g_jobs.worker_count;
}

static void cadl_jobs_worker_loop(void) {
    for (;;) {
        int start = 0;
        int end = 0;
#if defined(CADL_JOBS_WIN32)
        EnterCriticalSection(&g_jobs.lock);
#elif defined(CADL_JOBS_POSIX)
        pthread_mutex_lock(&g_jobs.lock);
#endif
        if (g_jobs.next_idx < g_jobs.total_items) {
            start = g_jobs.next_idx;
            end = start + g_jobs.chunk_size;
            if (end > g_jobs.total_items) end = g_jobs.total_items;
            g_jobs.next_idx = end;
            g_jobs.chunks_stolen++;
            g_jobs.items_done += (end - start);
        }
#if defined(CADL_JOBS_WIN32)
        LeaveCriticalSection(&g_jobs.lock);
#elif defined(CADL_JOBS_POSIX)
        pthread_mutex_unlock(&g_jobs.lock);
#endif
        if (end <= start) break;
    }
}

#if defined(CADL_JOBS_WIN32)
static unsigned __stdcall cadl_jobs_win_entry(void *arg) {
    (void)arg;
    cadl_jobs_worker_loop();
    return 0;
}
#elif defined(CADL_JOBS_POSIX)
static void *cadl_jobs_posix_entry(void *arg) {
    (void)arg;
    cadl_jobs_worker_loop();
    return NULL;
}
#endif

int cadl_jobs_run_batch(int total_items, int chunk_size) {
    int workers, i;
    if (total_items <= 0) return 0;
    if (chunk_size <= 0) chunk_size = 64;
    workers = cadl_jobs_worker_count();
    g_jobs.total_items = total_items;
    g_jobs.chunk_size = chunk_size;
    g_jobs.next_idx = 0;
    g_jobs.items_done = 0;
    g_jobs.chunks_stolen = 0;

#if defined(CADL_JOBS_WIN32)
    {
        HANDLE handles[CADL_JOBS_MAX_WORKERS];
        int spawned = 0;
        for (i = 0; i < workers - 1 && i < CADL_JOBS_MAX_WORKERS; i++) {
            uintptr_t h = _beginthreadex(NULL, 0, cadl_jobs_win_entry, NULL, 0, NULL);
            if (h) handles[spawned++] = (HANDLE)h;
        }
        cadl_jobs_worker_loop();
        for (i = 0; i < spawned; i++) {
            WaitForSingleObject(handles[i], INFINITE);
            CloseHandle(handles[i]);
        }
    }
#elif defined(CADL_JOBS_POSIX)
    {
        pthread_t threads[CADL_JOBS_MAX_WORKERS];
        int spawned = 0;
        for (i = 0; i < workers - 1 && i < CADL_JOBS_MAX_WORKERS; i++) {
            if (pthread_create(&threads[spawned], NULL, cadl_jobs_posix_entry, NULL) == 0) {
                spawned++;
            }
        }
        cadl_jobs_worker_loop();
        for (i = 0; i < spawned; i++) {
            pthread_join(threads[i], NULL);
        }
    }
#else
    (void)workers;
    (void)i;
    cadl_jobs_worker_loop();
#endif
    return g_jobs.items_done;
}

int cadl_jobs_last_chunks_stolen(void) { return g_jobs.chunks_stolen; }
int cadl_jobs_last_items_done(void) { return g_jobs.items_done; }

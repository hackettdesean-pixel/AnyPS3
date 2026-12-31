/* Microbenchmarks for the AnyPS3 native library C ABI.
 * Build against libanyps3.a (or .so) and run with answer42.elf:
 *   cc -std=c11 -O2 -I build-libs -c benchmarks/bench_lib.c -o build-libs/bench.o
 *   c++ build-libs/bench.o build-libs/libanyps3.a -pthread -o build-libs/bench
 *   ./build-libs/bench answer42.elf [calls]
 */
#define _POSIX_C_SOURCE 200809L
#include "anyps3_lib.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static double now_s(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

int main(int argc, char** argv) {
    if (anyps3_lib_abi_version() != ANYPS3_LIB_ABI_VERSION) {
        fprintf(stderr, "ABI version mismatch\n");
        return 10;
    }
    if (argc < 2) {
        fprintf(stderr, "usage: %s answer42.elf [calls]\n", argv[0]);
        return 2;
    }
    const char* elf = argv[1];
    const int loops = argc > 2 ? atoi(argv[2]) : 500000;

    double t0 = now_s();
    Anyps3LibMachine* m = anyps3_lib_create();
    double t1 = now_s();
    if (!m) return 11;
    if (anyps3_lib_load_image(m, elf)) {
        fprintf(stderr, "load: %s\n", anyps3_lib_last_error(m));
        anyps3_lib_destroy(m);
        return 12;
    }
    double t2 = now_s();

    uint64_t args[8] = {11, 22, 33, 44, 55, 66, 77, 88};
    uint64_t r3 = 0, steps = 0;
    for (int i = 0; i < 1000; i++) {
        if (anyps3_lib_call(m, 0x10000, 0x20080, args, &r3, &steps)) return 13;
    }
    double t3 = now_s();
    for (int i = 0; i < loops; i++) {
        if (anyps3_lib_call(m, 0x10000, 0x20080, args, &r3, &steps)) return 14;
    }
    double t4 = now_s();
    if (r3 != 42) return 15;

    if (anyps3_lib_map(m, 0x30000, 0x10000, 6)) return 16;
    const uint32_t mem_loops = 1000000;
    volatile uint32_t sink = 0;
    int ok = 0;
    double t5 = now_s();
    for (uint32_t i = 0; i < mem_loops; i++) {
        uint64_t addr = 0x30000 + (uint64_t)(i & 0x3ffc);
        if (anyps3_lib_guest_store_u32(m, addr, i) ||
            (sink ^= anyps3_lib_guest_load_u32(m, addr, &ok)) == 0xdeadbeefu) {
            return 17;
        }
    }
    double t6 = now_s();

    uint8_t buf[4096];
    memset(buf, 0x5a, sizeof buf);
    const uint32_t byte_loops = 10000;
    double t7 = now_s();
    for (uint32_t i = 0; i < byte_loops; i++) {
        if (anyps3_lib_write_bytes(m, 0x38000, buf, sizeof buf)) return 18;
        if (anyps3_lib_read_bytes(m, 0x38000, buf, sizeof buf)) return 19;
    }
    double t8 = now_s();

    anyps3_lib_destroy(m);
    double t9 = now_s();

    printf("host=%s guest=%s abi=%u\n",
           anyps3_lib_host_architecture(), anyps3_lib_guest_cpu(), anyps3_lib_abi_version());
    printf("create: %.3f ms\n", (t1 - t0) * 1e3);
    printf("load_image: %.3f ms\n", (t2 - t1) * 1e3);
    printf("call: %d loops, %.1f ns/call, %.3f M calls/s, %.1f M guest-instr/s (r3=%" PRIu64 " steps=%" PRIu64 ")\n",
           loops, (t4 - t3) * 1e9 / loops, loops / (t4 - t3) / 1e6,
           (double)loops * (double)steps / (t4 - t3) / 1e6, r3, steps);
    printf("guest_u32 round-trip: %u loops, %.1f ns/op-pair, %.2f M pairs/s (sink=%u)\n",
           mem_loops, (t6 - t5) * 1e9 / mem_loops, mem_loops / (t6 - t5) / 1e6, sink);
    printf("guest_bytes 4KiB copy: %u loops, %.1f MB/s each way\n",
           byte_loops, (double)byte_loops * 4096.0 / (t8 - t7) / 1e6);
    printf("destroy: %.3f ms\n", (t9 - t8) * 1e3);
    return 0;
}

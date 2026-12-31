# Native libraries (`libs`)

AnyPS3 is a static recompiler: a PS3 ELF/PRX is translated ahead of time into
C++ and compiled for the host CPU. The `libs` target packages that generated
runtime and translated code as a normal host library, analogous to AnyPS5's
`libs` target, while keeping the Cell guest ABI separate from the host ABI.

## What is built

```bash
python3 -m anyps3 demo -o answer42.elf
python3 -m anyps3 libs --demo --shared -o build-libs
# or, from an existing AnyPS3 bundle produced by anyps3.build_game:
python3 -m anyps3 libs --bundle /path/to/bundle --shared -o build-libs
```

The output directory contains:

- `libanyps3.a` — static archive with all generated helpers localized except
  the documented C ABI.
- `libanyps3.so` (with `--shared`) — shared object whose dynamic symbol table
  is restricted to the same C ABI by a linker version script.
- `anyps3_lib.h` — the stable C header.
- `libs.json` — build identity: host architecture, compiler, API version,
  source units and SHA-256 of every artifact.

The target builds for the host architecture natively. `ubuntu-latest` produces
x86-64; `ubuntu-24.04-arm` produces AArch64 Linux; the Android job invokes the
same code through the AArch64 NDK toolchain and links 16 KiB-page-compatible
binaries.

## Guest/host boundary

No PS3 calling convention crosses the library boundary. Host code calls C
functions with ordinary host types; guest code keeps PPC64 big-endian
registers, memory and stack inside `PpuState`/`GuestMemory`. The small C API
provides machine creation, ELF loading, guest RAM mapping, raw and big-endian
guest word access, and a `call` entry that accepts guest `r3..r10`, `code` and
`toc` and returns the guest `r3`.

The `flags` argument to `anyps3_lib_map` uses PS3 ELF `p_flags`: `1` execute,
`2` write, `4` read (so a normal writable mapping is `6`). Guest execute+write
is rejected as self-modifying code, matching the core runtime.

Two machines are fully independent. Inside one library all non-API symbols are
localized, so a host application can link another copy of AnyPS3 or its own
symbols with the same internal names without collisions.

## Example

[`examples/lib_host_demo.c`](../examples/lib_host_demo.c) links against
`libanyps3.a`, loads the synthetic PPU ELF and calls the translated guest
function:

```bash
cc -std=c11 -O2 -I build-libs -c examples/lib_host_demo.c -o build-libs/host.o
c++ build-libs/host.o build-libs/libanyps3.a -pthread -o build-libs/host
./build-libs/host answer42.elf
```

The guest function returns `r3=42` over four statically translated PPU
instructions. The library contains no PS3 firmware, keys or game data;
real bundles are produced locally from legally obtained inputs by the existing
AnyPS3 bundle builder.

## Benchmarks

`benchmarks/bench_lib.c` measures the C ABI around the synthetic four-instruction
demo: machine creation, image load, calls into the translated guest function,
big-endian guest u32 round-trips and 4 KiB raw guest-memory copies. CI runs it
against both `libanyps3.a` and `libanyps3.so` on GitHub-hosted runners
(commit `4016c4f`, run `52921865110`):

| Operation | Linux x86-64 (Xeon 6975P-C) | Linux AArch64 |
|---|---|---|
| guest call (4 PPU instructions) | 9.4 ns/call, 106.0 M calls/s | 14.5 ns/call, 69.0 M calls/s |
| translated guest instructions | 423.9 M instr/s | 276.2 M instr/s |
| guest big-endian u32 load+store | 6.1 ns/pair, 163.4 M pairs/s | 10.4 ns/pair, 96.1 M pairs/s |
| 4 KiB guest byte copy | 242 MB/s each way | 161 MB/s each way |
| machine create / destroy | 0.96 / 0.48 ms | 1.16 / 0.67 ms |
| shared-library call | 10.3 ns/call | 14.8 ns/call |

These are ABI and generated-code microbenchmarks on a trivial function, not
game-frame performance; no real game was measured.

## Platform support

| Platform | Status | Notes |
|---|---|---|
| Linux x86-64 | Built, tested and benchmarked (release artifacts) | `ubuntu-latest` CI job |
| Linux AArch64 | Built, tested and benchmarked (release artifacts) | `ubuntu-24.04-arm` CI job |
| Android AArch64 | Static/shared libraries cross-compiled with the NDK and 16 KiB-page aligned; CI passes (`android-libs` job). No APK/UI wrapper yet — the libraries are portable and can be bundled into an app via the NDK build system. |
| Windows x86-64 | Cross-compiled from Linux using MinGW-w64 toolchain (CI job added). Produces `libanyps3.a`/`.so` for Windows; no GUI/Window integration yet — the library can be linked from a MinGW-based Windows application. |
| macOS | Not supported yet | POSIX-layer would need adaptation; same source code should compile with Clang. |
| iOS | Not supported yet | Additional entitlements and SDK requirements. |

### Using the libraries on each platform

**Linux (x86-64 or AArch64):**
```bash
python3 -m anyps3 libs --demo --shared -o build-libs
# link: cc -std=c11 -O2 -I build-libs example.c -o example build-libs/libanyps3.a -pthread
# or with shared: -Lbuild-libs -lanyps3 -Wl,-rpath,"\$ORIGIN" -pthread
```

**Android AArch64:**
```bash
# From the CI job, the NDK build produces:
#   build-android/libanyps3.a
#   build-android/libanyps3.so
#   build-android/anyps3_lib.h
#   build-android/libs.json
# These are compatible with the Android NDK toolchain (aarch64-linux-android24).
# To use them in an app, add the following to your jni/CMakeLists.txt:
#   add_library(native-lib SHARED
#     IMPORTED
#   )
#   set_target_properties(native-lib PROPERTIES
#     IMPORTED_LOCATION
#     ${ANDROID_PROJECT_DIR}/app/src/main/jni/libanyps3.so
# )
#   target_link_libraries(your-app native-lib android -lm)
# The synthetic demo can be exercised from Java/Kotlin via JNI (see anyps3_lib.h).
```

**Windows x86-64:**
```bash
# Cross-compiled from the GitHub Actions Windows job:
#   build-windows/libanyps3.a
#   build-windows/libanyps3.so
#   build-windows/anyps3_lib.h
#   build-windows/libs.json
# Use the x86_64-w64-mingw32 toolchain:
#   g++ -std=c11 -O2 -I build-windows example.cpp -o example.exe build-windows/libanyps3.a -lpthread
# Or with shared:
#   g++ -std=c11 -O2 -I example.cpp -o example.exe -Lbuild-windows -lanyps3 -lws2_32 -lpthread
```

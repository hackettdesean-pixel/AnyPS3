"""Build isolated native AnyPS3 runtime libraries for the host CPU.

AnyPS5's ``libs`` target builds replacement system libraries as PRX modules.
AnyPS3 is a static recompiler, so its equivalent is packaging the generated
native runtime and system-service layer as a host library with an explicit
guest-CPU ABI boundary.  Guest code and host callers never share a calling
convention: host callers enter through the small C ABI below, passing Cell
PPU register arguments and guest addresses, while translated code keeps its
big-endian guest state in PpuState/GuestMemory.

The library is compiled for the host architecture (x86-64 or AArch64 Linux,
or Android AArch64 with the NDK) from an existing AnyPS3 bundle, or from the
synthetic PPU demo when no game/firmware data is available.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from .demo import make_demo
from .elf import ElfImage
from .errors import AnyPS3Error
from .native_build import write_units
from .program import Program, compile_program

API_HEADER = r'''#ifndef ANYPS3_LIB_H
#define ANYPS3_LIB_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

#define ANYPS3_LIB_ABI_VERSION 1
typedef struct Anyps3LibMachine Anyps3LibMachine;

/* Identity: ABI version, guest CPU contract, and the host CPU this archive
 * was compiled for. Returned strings are static and valid for process life. */
uint32_t anyps3_lib_abi_version(void);
const char* anyps3_lib_guest_cpu(void);
const char* anyps3_lib_host_architecture(void);

/* Machine lifetime. One machine owns one isolated PpuState and GuestMemory;
 * calls on the same machine must be externally serialized. */
Anyps3LibMachine* anyps3_lib_create(void);
void anyps3_lib_destroy(Anyps3LibMachine* machine);

/* Load the verified ELF image into guest memory (byte order stays guest-side). */
int anyps3_lib_load_image(Anyps3LibMachine* machine, const char* path);

/* Map zeroed guest RAM. flags use PS3 ELF p_flags: 1=execute, 2=write,
 * 4=read (a readable+writable mapping is 6). Execute+write is rejected as
 * self-modifying guest code. */
int anyps3_lib_map(Anyps3LibMachine* machine, uint64_t base, uint64_t size, uint32_t flags);

/* Raw guest byte access. Each byte is copied through guest memory dispatch. */
int anyps3_lib_read_bytes(Anyps3LibMachine* machine, uint64_t address, void* out, uint64_t size);
int anyps3_lib_write_bytes(Anyps3LibMachine* machine, uint64_t address, const void* in, uint64_t size);

/* Big-endian guest scalar helpers (Cell/PowerPC byte order). */
uint32_t anyps3_lib_guest_load_u32(Anyps3LibMachine* machine, uint64_t address, int* ok);
int anyps3_lib_guest_store_u32(Anyps3LibMachine* machine, uint64_t address, uint32_t value);

/* Call a translated PPU function. code/toc are guest addresses; args[0..7]
 * become r3..r10, and on success *out_r3 receives the returned r3. The call
 * returns to the host through the guest LR sentinel, exactly as translated
 * game code returns to a translated caller. */
int anyps3_lib_call(Anyps3LibMachine* machine, uint64_t code, uint64_t toc,
                    const uint64_t args[8], uint64_t* out_r3, uint64_t* out_steps);

/* Last error text for this machine, or NULL if none. */
const char* anyps3_lib_last_error(const Anyps3LibMachine* machine);

#ifdef __cplusplus
}
#endif
#endif
'''

API_SYMBOLS = (
    'anyps3_lib_abi_version',
    'anyps3_lib_guest_cpu',
    'anyps3_lib_host_architecture',
    'anyps3_lib_create',
    'anyps3_lib_destroy',
    'anyps3_lib_load_image',
    'anyps3_lib_map',
    'anyps3_lib_read_bytes',
    'anyps3_lib_write_bytes',
    'anyps3_lib_guest_load_u32',
    'anyps3_lib_guest_store_u32',
    'anyps3_lib_call',
    'anyps3_lib_last_error',
)

FACADE_CPP = r'''#include "anyps3_lib.h"
#include "anyps3.hpp"
#include <cstring>
#include <exception>
#include <memory>
#include <string>

// Defined in program.cpp from the translation bundle.
void anyps3_entry(PpuState& state, bool trace);

struct Anyps3LibMachine {
    PpuState state;
    std::string error;
    bool loaded = false;
};

namespace {
void clear_error(Anyps3LibMachine* machine) {
    if (machine) machine->error.clear();
}
int fail(Anyps3LibMachine* machine, const char* message) {
    if (machine) machine->error = message ? message : "unknown error";
    return 1;
}
int fail(Anyps3LibMachine* machine, const std::exception& error) {
    return fail(machine, error.what());
}
}

extern "C" uint32_t anyps3_lib_abi_version(void) {
    return ANYPS3_LIB_ABI_VERSION;
}

extern "C" const char* anyps3_lib_guest_cpu(void) {
    return "Cell PPU/SPU (PowerPC64 big-endian guest; static AOT translation)";
}

extern "C" const char* anyps3_lib_host_architecture(void) {
#if defined(__aarch64__)
    return "aarch64";
#elif defined(__x86_64__)
    return "x86_64";
#elif defined(__i386__)
    return "i386";
#else
    return "unknown";
#endif
}

extern "C" Anyps3LibMachine* anyps3_lib_create(void) {
    try {
        return new Anyps3LibMachine();
    } catch (...) {
        return nullptr;
    }
}

extern "C" void anyps3_lib_destroy(Anyps3LibMachine* machine) {
    delete machine;
}

extern "C" int anyps3_lib_load_image(Anyps3LibMachine* machine, const char* path) {
    if (!machine || !path) return fail(machine, "null machine or path");
    clear_error(machine);
    try {
        load_image(machine->state.memory, path);
        machine->loaded = true;
        return 0;
    } catch (const std::exception& error) {
        return fail(machine, error);
    } catch (...) {
        return fail(machine, "unknown exception while loading image");
    }
}

extern "C" int anyps3_lib_map(Anyps3LibMachine* machine, uint64_t base, uint64_t size, uint32_t flags) {
    if (!machine) return 1;
    clear_error(machine);
    try {
        if (size > UINT64_MAX || size > (uint64_t)SIZE_MAX) return fail(machine, "mapping size overflow");
        machine->state.memory.map(base, (std::size_t)size, flags & 7u, nullptr, 0);
        return 0;
    } catch (const std::exception& error) {
        return fail(machine, error);
    } catch (...) {
        return fail(machine, "unknown exception while mapping guest memory");
    }
}

extern "C" int anyps3_lib_read_bytes(Anyps3LibMachine* machine, uint64_t address, void* out, uint64_t size) {
    if (!machine || (!out && size)) return fail(machine, "null buffer or machine");
    clear_error(machine);
    try {
        auto* bytes = static_cast<std::uint8_t*>(out);
        for (uint64_t i = 0; i < size; ++i)
            bytes[i] = static_cast<std::uint8_t>(machine->state.memory.load(address + i, 1));
        return 0;
    } catch (const std::exception& error) {
        return fail(machine, error);
    } catch (...) {
        return fail(machine, "unknown exception while reading guest memory");
    }
}

extern "C" int anyps3_lib_write_bytes(Anyps3LibMachine* machine, uint64_t address, const void* in, uint64_t size) {
    if (!machine || (!in && size)) return fail(machine, "null buffer or machine");
    clear_error(machine);
    try {
        const auto* bytes = static_cast<const std::uint8_t*>(in);
        for (uint64_t i = 0; i < size; ++i)
            machine->state.memory.store(address + i, 1, bytes[i]);
        return 0;
    } catch (const std::exception& error) {
        return fail(machine, error);
    } catch (...) {
        return fail(machine, "unknown exception while writing guest memory");
    }
}

extern "C" uint32_t anyps3_lib_guest_load_u32(Anyps3LibMachine* machine, uint64_t address, int* ok) {
    if (ok) *ok = 0;
    if (!machine) return 0;
    clear_error(machine);
    try {
        const auto value = static_cast<std::uint32_t>(machine->state.memory.load(address, 4));
        if (ok) *ok = 1;
        return value;
    } catch (const std::exception& error) {
        fail(machine, error);
        return 0;
    } catch (...) {
        fail(machine, "unknown exception while loading guest word");
        return 0;
    }
}

extern "C" int anyps3_lib_guest_store_u32(Anyps3LibMachine* machine, uint64_t address, uint32_t value) {
    if (!machine) return 1;
    clear_error(machine);
    try {
        machine->state.memory.store(address, 4, value);
        return 0;
    } catch (const std::exception& error) {
        return fail(machine, error);
    } catch (...) {
        return fail(machine, "unknown exception while storing guest word");
    }
}

extern "C" int anyps3_lib_call(Anyps3LibMachine* machine, uint64_t code, uint64_t toc,
                               const uint64_t args[8], uint64_t* out_r3, uint64_t* out_steps) {
    if (!machine) return 1;
    clear_error(machine);
    try {
        auto& state = machine->state;
        state.returned = false;
        state.ppu_block_pending = false;
        state.reschedule = false;
        state.steps = 0;
        state.pc = static_cast<std::uint32_t>(code);
        state.r[1] = UINT64_C(0xd00fff00);
        state.r[2] = toc;
        state.lr = RETURN_SENTINEL;
        for (unsigned i = 0; i < 8; ++i) state.r[3 + i] = args ? args[i] : 0;
        anyps3_entry(state, false);
        if (out_r3) *out_r3 = state.r[3];
        if (out_steps) *out_steps = state.steps;
        return 0;
    } catch (const std::exception& error) {
        return fail(machine, error);
    } catch (...) {
        return fail(machine, "unknown exception while calling translated guest code");
    }
}

extern "C" const char* anyps3_lib_last_error(const Anyps3LibMachine* machine) {
    return machine && !machine->error.empty() ? machine->error.c_str() : nullptr;
}
'''

EXPORT_MAP = '''{
  global:
%s
  local: *;
};
'''


def _clean_target(value: str) -> str:
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', value)


def _run(command: list[str], *, cwd: Path | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True)
    if result.returncode:
        text = (result.stdout + result.stderr).decode('utf-8', 'replace')
        raise AnyPS3Error(f'Command failed ({result.returncode}): {" ".join(command)}\n{text[-4000:]}')
    return result


def demo_bundle(destination: Path, *, units: int = 8, max_steps: int = 1_000_000) -> dict:
    """Write a bundle for the synthetic PPU demo and return its report."""
    image = ElfImage.parse(make_demo())
    program = compile_program(image, entry_kind='descriptor')
    output = program.cpp_units(max_steps=max_steps, units=units)
    destination.mkdir(parents=True, exist_ok=True)
    write_units(destination, output)
    report = program.report()
    (destination.parent / 'bundle-report.json').write_text(json.dumps(report, indent=2) + '\n')
    return report


def build_library(bundle: Path, output: Path, *, jobs: int | None = None, shared: bool = False,
                  cxx: str | None = None, ar: str | None = None, objcopy: str | None = None,
                  extra_flags: list[str] | None = None) -> dict:
    """Compile a bundle's native runtime/library layer into an isolated archive.

    The result contains ``libanyps3.a``, optionally ``libanyps3.so``, the C
    header and ``libs.json`` with hashes and the compiler identity.
    """
    bundle = bundle.resolve()
    output = output.resolve()
    if not (bundle / 'units.json').is_file():
        raise AnyPS3Error(f'Not an AnyPS3 bundle (missing units.json): {bundle}')
    manifest = json.loads((bundle / 'units.json').read_text())
    sources = [bundle / name for name in sorted(manifest['units']) if name.endswith('.cpp')]
    if not sources or not (bundle / 'anyps3.hpp').is_file():
        raise AnyPS3Error('Bundle lacks anyps3.hpp or translated C++ units.')
    cxx = cxx or os.environ.get('CXX') or 'c++'
    ar = ar or os.environ.get('AR') or 'ar'
    objcopy = objcopy or os.environ.get('OBJCOPY') or 'objcopy'
    if not shutil.which(cxx) and not Path(cxx).is_file():
        raise AnyPS3Error(f'C++ compiler not found: {cxx}')
    if not shutil.which(objcopy) and not Path(objcopy).is_file():
        raise AnyPS3Error(f'objcopy not found: {objcopy}')
    output.mkdir(parents=True, exist_ok=True)
    objects = output / 'objects'
    if objects.exists():
        shutil.rmtree(objects)
    objects.mkdir()

    facade = output / 'anyps3_lib.cpp'
    facade.write_text(FACADE_CPP)
    (output / 'anyps3_lib.h').write_text(API_HEADER)

    # The generated program's main() is renamed so the translation unit can be
    # archived and linked into a host application; the C ABI above is the only
    # public entry surface.
    flags = ['-std=c++17', '-D_GNU_SOURCE', '-O2', '-fPIC', '-ffunction-sections', '-fdata-sections',
             '-fvisibility=hidden', '-pthread', '-I', str(bundle), '-I', str(output),
             *(extra_flags or [])]
    compile_items: list[tuple[Path, str, list[str]]] = []
    for source in sources:
        extra = ['-Dmain=anyps3_embedded_program_main'] if source.name == 'program.cpp' else []
        compile_items.append((source, source.name, extra))
    # The facade defines the public C ABI; keep its symbols default-visible so
    # the version-script shared link can export them. All other generated
    # symbols stay hidden and are localized in the combined object below.
    compile_items.append((facade, 'anyps3_lib.cpp', ['-fvisibility=default']))

    def compile_one(item: tuple[Path, str, list[str]]) -> tuple[Path, Path]:
        source, name, extra = item
        target = objects / (Path(name).stem + '.o')
        _run([cxx, *flags, *extra, '-c', str(source), '-o', str(target)])
        return source, target

    with ThreadPoolExecutor(max_workers=jobs or os.cpu_count() or 1) as pool:
        built = list(pool.map(compile_one, compile_items))
    object_paths = [str(path) for _, path in built]

    # Relocate all objects into one object and localize every symbol except the
    # documented C ABI. This keeps a linked game/application from colliding with
    # generated runtime symbols (the static-library analogue of hidden
    # visibility on a shared object).
    keep = output / 'api-symbols.txt'
    keep.write_text('\n'.join(API_SYMBOLS) + '\n')
    combined = output / 'anyps3_combined.o'
    _run([cxx, '-nostdlib', '-no-pie', '-Wl,-r', '-o', str(combined), *object_paths])
    localized = output / 'anyps3_lib.o'
    _run([objcopy, '--keep-global-symbols=' + str(keep), str(combined), str(localized)])

    static = output / 'libanyps3.a'
    if static.exists():
        static.unlink()
    _run([ar, 'rcs', str(static), str(localized)])

    artifacts = [static, output / 'anyps3_lib.h']
    if shared:
        exports = output / 'anyps3_lib.map'
        exports.write_text(EXPORT_MAP % '\n'.join('    ' + name + ';' for name in API_SYMBOLS))
        so = output / 'libanyps3.so'
        link = [cxx, '-shared', '-Wl,--gc-sections', '-Wl,--version-script=' + str(exports),
                '-Wl,-z,noexecstack', '-o', str(so), str(localized), '-pthread']
        # Android 15+ supports 16 KiB pages; harmless on other ELF linkers.
        if os.environ.get('ANYPS3_ANDROID_PAGE_SIZE_16K', '') == '1':
            link.insert(3, '-Wl,-z,max-page-size=16384')
        _run(link)
        artifacts.append(so)

    compiler = _run([cxx, '--version']).stdout.decode('utf-8', 'replace').splitlines()[0]
    machine = _run([cxx, '-dumpmachine']).stdout.decode('utf-8', 'replace').strip()
    report = {
        'schema_version': 1,
        'kind': 'anyps3-native-lib',
        'guest_cpu': 'Cell PPU/SPU (PowerPC64 big-endian)',
        'host_architecture': machine,
        'compiler': compiler,
        'cxx': cxx,
        'source_bundle_units': sorted(manifest['units']),
        'api_version': 1,
        'api_symbols': list(API_SYMBOLS),
        'shared_built': shared,
        'isolation': 'all non-API defined symbols localized; shared exports restricted by version script',
        'artifacts': {},
    }
    for path in artifacts:
        data = path.read_bytes()
        report['artifacts'][path.name] = {
            'size': len(data),
            'sha256': hashlib.sha256(data).hexdigest(),
        }
    (output / 'libs.json').write_text(json.dumps(report, indent=2) + '\n')
    # Internal intermediate files are reproducible build state, not deliverables.
    for path in (combined, keep, output / 'anyps3_combined.o'):
        if path.exists():
            path.unlink()
    return report


def exported_symbols(library: Path, nm: str = 'nm') -> list[str]:
    """Return defined global symbols from an ELF archive/shared object via nm."""
    shared = library.suffix == '.so' or '.so.' in library.name
    args = [nm, '-D', '--defined-only', str(library)] if shared else [nm, '-g', '--defined-only', str(library)]
    result = _run(args)
    names = []
    for line in result.stdout.decode('utf-8', 'replace').splitlines():
        fields = line.split()
        if len(fields) >= 3 and fields[-2] in ('T', 't', 'D', 'd', 'R', 'r', 'B', 'b', 'W', 'w'):
            names.append(fields[-1])
    return sorted(set(names))


def add_build_arguments(build: argparse.ArgumentParser) -> None:
    source = build.add_mutually_exclusive_group(required=True)
    source.add_argument('--bundle', type=Path, help='Existing bundle directory containing units.json, anyps3.hpp and *.cpp.')
    source.add_argument('--demo', action='store_true', help='Generate the synthetic PPU demo bundle, then build it.')
    build.add_argument('-o', '--output', required=True, type=Path, help='Output directory for libanyps3.a/.so, header and libs.json.')
    build.add_argument('--shared', action='store_true', help='Also link libanyps3.so with a version-script export surface.')
    build.add_argument('-j', '--jobs', type=int, default=None)
    build.add_argument('--cxx', default=None, help='C++ compiler (default: $CXX or c++).')
    build.add_argument('--ar', default=None, help='Archiver (default: $AR or ar).')
    build.add_argument('--objcopy', default=None, help='objcopy (default: $OBJCOPY or objcopy).')
    build.add_argument('--extra-flags', default='', help='Additional compiler flags.')


def run_build(args: argparse.Namespace) -> int:
    try:
        extra = args.extra_flags.split() if args.extra_flags else []
        if args.bundle:
            report = build_library(args.bundle, args.output, jobs=args.jobs, shared=args.shared,
                                   cxx=args.cxx, ar=args.ar, objcopy=args.objcopy, extra_flags=extra)
        else:
            with tempfile.TemporaryDirectory(prefix='anyps3-libs-bundle-') as scratch:
                bundle = Path(scratch) / 'bundle'
                demo_bundle(bundle)
                report = build_library(bundle, args.output, jobs=args.jobs, shared=args.shared,
                                       cxx=args.cxx, ar=args.ar, objcopy=args.objcopy, extra_flags=extra)
        print(json.dumps({k: report[k] for k in ('host_architecture', 'compiler', 'shared_built', 'artifacts')}, indent=2))
        return 0
    except (AnyPS3Error, OSError) as exc:
        print(f'anyps3 libs: {exc}', flush=True)
        return 1


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest='command', required=True)
    build = commands.add_parser('build', help='Compile an AnyPS3 bundle (or the synthetic demo) into host native libraries.')
    add_build_arguments(build)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    return run_build(args)


if __name__ == '__main__':
    raise SystemExit(main())

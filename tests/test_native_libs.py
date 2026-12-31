"""Build the native AnyPS3 library target and call guest PPU code through its C ABI."""
from pathlib import Path
import ctypes
import platform
import shutil
import subprocess
import tempfile
import unittest

from anyps3 import native_libs
from anyps3.demo import CODE_ADDRESS, DESCRIPTOR_ADDRESS, make_demo


@unittest.skipUnless(shutil.which('c++') and shutil.which('objcopy') and shutil.which('nm'),
                     'Requires a native C++ toolchain')
class NativeLibsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        cls.bundle = root / 'bundle'
        cls.output = root / 'libs'
        cls.demo = root / 'answer42.elf'
        cls.demo.write_bytes(make_demo())
        native_libs.demo_bundle(cls.bundle, units=8)
        cls.report = native_libs.build_library(cls.bundle, cls.output, jobs=2, shared=True)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_report_and_isolated_exports(self):
        self.assertEqual(self.report['kind'], 'anyps3-native-lib')
        self.assertEqual(self.report['api_symbols'], list(native_libs.API_SYMBOLS))
        self.assertTrue(self.report['shared_built'])
        self.assertIn('libanyps3.a', self.report['artifacts'])
        self.assertIn('libanyps3.so', self.report['artifacts'])
        self.assertTrue((self.output / 'anyps3_lib.h').is_file())
        static = native_libs.exported_symbols(self.output / 'libanyps3.a')
        shared = native_libs.exported_symbols(self.output / 'libanyps3.so')
        self.assertEqual(static, sorted(native_libs.API_SYMBOLS))
        self.assertEqual(shared, sorted(native_libs.API_SYMBOLS))

    def test_host_links_static_library_and_calls_guest_ppu(self):
        host = Path(self._tmp.name) / 'host.cpp'
        host.write_text(r'''
#include "anyps3_lib.h"
#include <cstdint>
#include <cstdio>
#include <cstring>
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #x); return 1; } } while (0)
int main(int argc, char** argv) {
    CHECK(argc == 2);
    CHECK(anyps3_lib_abi_version() == ANYPS3_LIB_ABI_VERSION);
    CHECK(anyps3_lib_guest_cpu() && std::strstr(anyps3_lib_guest_cpu(), "PowerPC"));
    CHECK(anyps3_lib_host_architecture() && std::strlen(anyps3_lib_host_architecture()));
    Anyps3LibMachine* machine = anyps3_lib_create();
    CHECK(machine);
    CHECK(anyps3_lib_load_image(machine, argv[1]) == 0);
    uint64_t args[8] = {11, 22, 33, 44, 55, 66, 77, 88};
    uint64_t r3 = 0, steps = 0;
    CHECK(anyps3_lib_call(machine, 0x10000, 0x20080, args, &r3, &steps) == 0);
    CHECK(r3 == 42 && steps == 4);
    CHECK(anyps3_lib_call(machine, 0x10000, 0x20080, args, &r3, &steps) == 0);
    CHECK(r3 == 42 && steps == 4);
    CHECK(anyps3_lib_map(machine, 0x30000, 0x1000, 3) == 0);
    const std::uint8_t be[4] = {0x12, 0x34, 0x56, 0x78};
    CHECK(anyps3_lib_write_bytes(machine, 0x30000, be, 4) == 0);
    int ok = 0;
    CHECK(anyps3_lib_guest_load_u32(machine, 0x30000, &ok) == 0x12345678u && ok == 1);
    CHECK(anyps3_lib_guest_store_u32(machine, 0x30004, 0xA1B2C3D4u) == 0);
    std::uint8_t out[4] = {};
    CHECK(anyps3_lib_read_bytes(machine, 0x30004, out, 4) == 0);
    CHECK(out[0] == 0xA1 && out[1] == 0xB2 && out[2] == 0xC3 && out[3] == 0xD4);
    anyps3_lib_destroy(machine);
    Anyps3LibMachine* bad = anyps3_lib_create();
    CHECK(bad);
    CHECK(anyps3_lib_load_image(bad, "/definitely/missing/answer42.elf") != 0);
    CHECK(anyps3_lib_last_error(bad) != nullptr);
    anyps3_lib_destroy(bad);
    return 0;
}
''')
        exe = Path(self._tmp.name) / 'host'
        build = subprocess.run(['c++', '-std=c++17', '-O2', '-pthread',
                                '-I', str(self.output), str(host),
                                str(self.output / 'libanyps3.a'), '-o', str(exe)],
                               capture_output=True, text=True, timeout=120)
        self.assertEqual(build.returncode, 0, build.stderr)
        run = subprocess.run([str(exe), str(self.demo)], capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_shared_library_loads_through_ctypes(self):
        lib = ctypes.CDLL(str(self.output / 'libanyps3.so'))
        lib.anyps3_lib_abi_version.restype = ctypes.c_uint32
        self.assertEqual(lib.anyps3_lib_abi_version(), 1)
        lib.anyps3_lib_host_architecture.restype = ctypes.c_char_p
        machine = platform.machine()
        expected = 'aarch64' if machine in ('aarch64', 'arm64') else machine
        self.assertEqual(lib.anyps3_lib_host_architecture().decode(), expected)
        lib.anyps3_lib_create.restype = ctypes.c_void_p
        lib.anyps3_lib_destroy.argtypes = [ctypes.c_void_p]
        lib.anyps3_lib_load_image.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        lib.anyps3_lib_load_image.restype = ctypes.c_int
        lib.anyps3_lib_call.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.c_uint64,
                                        ctypes.POINTER(ctypes.c_uint64),
                                        ctypes.POINTER(ctypes.c_uint64),
                                        ctypes.POINTER(ctypes.c_uint64)]
        lib.anyps3_lib_call.restype = ctypes.c_int
        machine_ptr = lib.anyps3_lib_create()
        self.assertTrue(machine_ptr)
        try:
            self.assertEqual(lib.anyps3_lib_load_image(machine_ptr, str(self.demo).encode()), 0)
            args = (ctypes.c_uint64 * 8)()
            r3 = ctypes.c_uint64()
            steps = ctypes.c_uint64()
            self.assertEqual(lib.anyps3_lib_call(machine_ptr, CODE_ADDRESS,
                                                 DESCRIPTOR_ADDRESS + 0x80, args,
                                                 ctypes.byref(r3), ctypes.byref(steps)), 0)
            self.assertEqual((r3.value, steps.value), (42, 4))
        finally:
            lib.anyps3_lib_destroy(machine_ptr)


if __name__ == '__main__':
    unittest.main()

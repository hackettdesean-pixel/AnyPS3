/* Link against the AnyPS3 native library built by:
 *   python3 -m anyps3 libs --demo --shared -o build-libs
 * The guest PPU function and the host caller keep separate ABIs: the guest
 * function is called with Cell PPU registers/guest addresses through the C ABI.
 */
#include "anyps3_lib.h"
#include <inttypes.h>
#include <stdio.h>
#include <string.h>

int main(int argc, char** argv) {
    if (argc != 2) {
        fprintf(stderr, "usage: %s answer42.elf\n", argv[0]);
        return 2;
    }
    if (anyps3_lib_abi_version() != ANYPS3_LIB_ABI_VERSION) {
        fprintf(stderr, "ABI version mismatch\n");
        return 3;
    }
    Anyps3LibMachine* machine = anyps3_lib_create();
    if (!machine) return 4;
    if (anyps3_lib_load_image(machine, argv[1])) {
        fprintf(stderr, "load: %s\n", anyps3_lib_last_error(machine));
        anyps3_lib_destroy(machine);
        return 5;
    }
    uint64_t args[8] = {0, 0, 0, 0, 0, 0, 0, 0};
    uint64_t r3 = 0, steps = 0;
    /* Demo code starts at 0x10000; the OPD TOC is 0x20080. */
    if (anyps3_lib_call(machine, 0x10000, 0x20080, args, &r3, &steps)) {
        fprintf(stderr, "call: %s\n", anyps3_lib_last_error(machine));
        anyps3_lib_destroy(machine);
        return 6;
    }
    printf("host=%s guest=%s r3=%" PRIu64 " steps=%" PRIu64 "\n",
           anyps3_lib_host_architecture(), anyps3_lib_guest_cpu(), r3, steps);
    anyps3_lib_destroy(machine);
    return r3 == 42 ? 0 : 7;
}

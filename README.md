# AnyPS3 Native

Static PS3 recompilation and native host libraries for PC and Android/Linux.

This fork of [AnyPS3](https://github.com/maceeek/AnyPS3) translates PS3
PowerPC/PPU code ahead of time into C++ and compiles it for the host CPU. It is
not an emulator: no instruction decoding happens at runtime.

## What this fork adds

- `python3 -m anyps3 libs` builds the translated runtime as a host library
  (`libanyps3.a`, optional `libanyps3.so`) with a small C ABI.
- Guest Cell PPU registers, big-endian memory and stack stay separated from the
  host ABI, and all internal generated symbols are localized so libraries do
  not collide with host or game code.
- Builds are checked on x86-64 Linux, ARM64 Linux and Android AArch64 (NDK).
- ARM64 support includes AArch64 fault-frame decoding and portable runtime
  spin/signal handling.

## Quick start

```bash
python3 -m anyps3 demo -o answer42.elf
python3 -m anyps3 libs --demo --shared -o build-libs
```

Link a C host program against the archive:

```bash
cc -std=c11 -O2 -I build-libs -c examples/lib_host_demo.c -o build-libs/host.o
c++ build-libs/host.o build-libs/libanyps3.a -pthread -o build-libs/host
./build-libs/host answer42.elf
```

Or build from an existing AnyPS3 translation bundle:

```bash
python3 -m anyps3 libs --bundle /path/to/bundle --shared -o build-libs
```

See [docs/libs.md](docs/libs.md) for the C ABI, guest/host boundary and Android
NDK build command.

## PS3 inputs

This repository contains no PS3 firmware, keys, game data or system libraries.
Producing a library from a real PS3 game or firmware module requires legally
dumped inputs handled by the existing AnyPS3 bundle builder. The synthetic
demo uses original code and exists to verify the translation and library
pipeline without copyrighted data.

GTA 5 on PS3 is not currently supported by the upstream translation profiles,
and GTA 6 is not a PS3 title. Running any real game requires its own profile,
legally dumped game/firmware files and the respective game translation work.

## Documentation

- [Architecture](docs/architecture.md): how translation and the runtime work
- [Native libraries](docs/libs.md): library target and guest-CPU ABI
- [Development](docs/development.md): tests and demo without a game
- [Legal](docs/legal.md): disclaimers and prior art

## License

GPL-2.0-only, without warranty. This fork is not affiliated with or endorsed by
Sony Interactive Entertainment, Insomniac Games or any other rights holder.

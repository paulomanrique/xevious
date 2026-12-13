"""Build the Mega Drive port of Xevious.

Usage: py build_md.py [debug] [tate]
- assembles core + megadrive OSD layer with the SGDK m68k-elf toolchain
- links with src/megadrive/megadrive.x, extracts binary, pads + checksums
Output: bin/xevious_md-<VERSION>.bin (+ xevious_md.map, listings in obj/md)
tate: the vertical-monitor build (TATE=1, graphics from src/megadrive/tate,
made by convert_graphics_md.py --tate and make_namco_logo.py --tate):
bin/xevious_md_tate-<VERSION>.bin, objects in obj/md_tate

The game core is linked in once src/megadrive/graphics_md.68k has been
generated (M2+); before that the skeleton platform layer builds alone.
debug: defines DEBUG=1 (skip splash etc. via OPT_* overrides in megadrive.68k)
"""
import os, subprocess, sys

if os.name == "nt":
    SGDK_BIN = r"C:\Games\Sega - Mega Drive\SGDK\bin"
    AS = os.path.join(SGDK_BIN, "as.exe")
    LD = os.path.join(SGDK_BIN, "ld.exe")
    OBJCOPY = os.path.join(SGDK_BIN, "objcopy.exe")
else:
    # any m68k-elf binutils on PATH, else marsdev's under /opt/toolchains/mars
    import shutil
    _bin = os.path.dirname(shutil.which("m68k-elf-as") or
                           "/opt/toolchains/mars/m68k-elf/bin/m68k-elf-as")
    AS = os.path.join(_bin, "m68k-elf-as")
    LD = os.path.join(_bin, "m68k-elf-ld")
    OBJCOPY = os.path.join(_bin, "m68k-elf-objcopy")

VERSION = "alpha-0.05"

DEBUG = "debug" in sys.argv[1:]
TATE = "tate" in sys.argv[1:]

ROOT = os.path.dirname(os.path.abspath(__file__))
OBJ = os.path.join(ROOT, "obj", "md_tate" if TATE else "md")
BIN = os.path.join(ROOT, "bin")
ROM = os.path.join(BIN, "xevious_md%s-%s.bin" % ("_tate" if TATE else "", VERSION))

COMMON_FLAGS = [
    "-m68000", "--register-prefix-optional",
    # tate: the tate graphics shadow the normal ones (searched first)
    *(["-I", "src/megadrive/tate"] if TATE else []),
    "-I", "src", "-I", "src/megadrive",
    "--defsym", "__megadrive__=1",
    "--defsym", "RELEASE=1",
]
if DEBUG:
    COMMON_FLAGS += ["--defsym", "DEBUG=1"]
if TATE:
    COMMON_FLAGS += ["--defsym", "TATE=1"]
# pass through extra assembler symbols: py build_md.py [debug] --defsym NAME=V ...
_args = sys.argv[1:]
for _i, _a in enumerate(_args):
    if _a == "--defsym" and _i + 1 < len(_args):
        COMMON_FLAGS += ["--defsym", _args[_i + 1]]

PLATFORM_SOURCES = [
    ("src/megadrive/header.68k", []),
    ("src/megadrive/startup.68k", []),
    ("src/megadrive/megadrive.68k", []),
    ("src/megadrive/pcm4.68k", []),
]
CORE_SOURCES = [
    ("src/xevious_main.68k", []),
    ("src/xevious_sub.68k", ["--defsym", "NO68020=1"]),
    ("src/xevious_ram.68k", []),
    ("src/map_rom.68k", []),
]
# graphics_md.68k is .include'd by megadrive.68k; sounds_md.68k links separately
GENERATED_SOURCES = [
    ("src/megadrive/sounds_md.68k", []),
]
# pcm4.68k references md_sound_table from sounds_md.68k, so the sound data
# must be present for a full link (it always is after convert_sounds_md.py)

def run(cmd):
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        print(" ".join(cmd))
        print(r.stdout)
        print(r.stderr)
        sys.exit(1)
    return r

def main():
    os.makedirs(OBJ, exist_ok=True)
    os.makedirs(BIN, exist_ok=True)

    sources = list(PLATFORM_SOURCES)
    if os.path.exists(os.path.join(ROOT, "src/megadrive/graphics_md.68k")):
        sources += CORE_SOURCES
        sources += [s for s in GENERATED_SOURCES
                    if os.path.exists(os.path.join(ROOT, s[0]))]

    objs = []
    for src, extra in sources:
        name = os.path.splitext(os.path.basename(src))[0]
        obj = os.path.join(OBJ, name + ".o")
        lst = os.path.join(OBJ, name + ".lst")
        run([AS, f"-a={lst}"] + COMMON_FLAGS + extra + [src, "-o", obj])
        objs.append(obj)
        print(f"as  {src}")

    elf = os.path.join(OBJ, "xevious_md.elf")
    run([LD, "-T", "src/megadrive/megadrive.x", "-N",
         "-Map=" + os.path.join(OBJ, "xevious_md.map"), "-o", elf] + objs)
    print("ld  -> xevious_md.elf")

    run([OBJCOPY, "-O", "binary", elf, ROM])
    run([sys.executable, "tools/fix_header.py", ROM])

if __name__ == "__main__":
    main()

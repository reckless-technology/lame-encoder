#!/usr/bin/env python3
# Check the library and the command-line program that build.py made.
#
# This script is free software; you can redistribute it and/or modify it under the terms of the GNU Library General
# Public License as published by the Free Software Foundation; either version 2 of the License, or (at your option) any
# later version (see COPYING).
#
#   python3 check.py [--directory DIR] [--only NAME]        every check, or one
#   python3 check.py reproducible --directory DIR --other DIR2

import argparse
import array
import gzip
import math
import re
import shutil
import subprocess
import sys
import tarfile
import wave
import zipfile
from pathlib import Path

import build

# The names an encoding program calls: LAME's encoder, its settings, the tag frame and the ID3 tag functions.
NEEDED_NAMES = """
    lame_init lame_init_params lame_close get_lame_version
    lame_encode_buffer_ieee_double lame_encode_flush lame_get_lametag_frame
    lame_set_in_samplerate lame_set_out_samplerate lame_set_num_channels lame_set_mode lame_set_quality lame_set_brate
    lame_set_VBR lame_set_VBR_q lame_set_VBR_quality lame_set_bWriteVbrTag lame_get_encoder_delay
    lame_get_encoder_padding lame_set_write_id3tag_automatic lame_get_id3v2_tag
    id3tag_init id3tag_add_v2 id3tag_v2_only id3tag_set_title id3tag_set_artist id3tag_set_album id3tag_set_year
    id3tag_set_comment id3tag_set_track id3tag_set_genre id3tag_set_fieldvalue id3tag_set_albumart
    id3tag_set_textinfo_utf16 id3tag_set_comment_utf16
""".split()
GLIBC_MAXIMUM = (2, 38)
# A program that fetches these archives refuses one that unpacks to more.
UNPACKED_LIMIT = 16 * 1024 * 1024
SAMPLE_RATE = 44100
SAMPLES_PER_FRAME = 1152
# MPEG-1 Layer III, by the header's index.
BIT_RATES = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
SAMPLE_RATES = (44100, 48000, 32000, 0)


def output_of(command):
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def exported(system, library, architecture):
    if system == "macos":
        text = output_of(["nm", "-gUj", "-arch", architecture, str(library)])
        return {name[1:] for name in text.split()}
    if system == "linux":
        return {line.split()[-1].split("@")[0] for line in output_of(["nm", "-D", "--defined-only", str(library)])
                .splitlines() if line.split()[-2] != "A"}
    text = output_of(["dumpbin", "/nologo", "/exports", str(library)])
    return set(re.findall(r"^\s+\d+\s+[0-9A-F]+\s+[0-9A-F]{8}\s+(\S+)", text, re.MULTILINE))


def architectures(system):
    return build.MACOS_ARCHITECTURES if system == "macos" else ("x86_64",)


def check_source(system, directory):
    build.verify_source(directory / build.SOURCE_NAME)


def listed_names(directory):
    # LAME's own list of exported names, read from the release archive.
    with tarfile.open(directory / build.SOURCE_NAME) as archive:
        listed = archive.extractfile(f"lame-{build.LAME_VERSION}/include/libmp3lame.sym")
        return set(listed.read().decode().split())


def check_exports(system, library, directory):
    build.verify_source(directory / build.SOURCE_NAME)
    listed = listed_names(directory)
    for architecture in architectures(system):
        names = exported(system, library, architecture)
        unlisted = sorted(names - listed)
        if unlisted:
            fail(f"{architecture}: {len(unlisted)} names outside LAME's list are exported: {' '.join(unlisted[:8])}")
        decoding = sorted(name for name in names if build.DECODING_NAME.match(name))
        missing = sorted(set(NEEDED_NAMES) - names)
        if decoding:
            fail(f"{architecture}: decoding names are exported: {' '.join(decoding)}")
        if missing:
            fail(f"{architecture}: needed names are not exported: {' '.join(missing)}")
        print(f"  {architecture}: {len(names)} names, {len(NEEDED_NAMES)} needed ones present, no decoding name")


def each_file(check, paths):
    # Every file is checked, so that one file's failure does not hide another's.
    failures = []
    for path in paths:
        print(f"  {path.name}:")
        try:
            check(path)
        except Failed as failure:
            failures.append(f"{path.name}: {failure}")
    if failures:
        fail("\n  ".join(failures))


def check_floors(system, path):
    if system == "macos":
        found = output_of(["lipo", "-archs", str(path)]).split()
        if sorted(found) != sorted(build.MACOS_ARCHITECTURES):
            fail(f"holds {found}, not {list(build.MACOS_ARCHITECTURES)}")
        for architecture in build.MACOS_ARCHITECTURES:
            text = output_of(["vtool", "-show-build", "-arch", architecture, str(path)])
            minimum = re.search(r"minos (\S+)", text).group(1)
            if minimum != build.MACOS_MINIMUM:
                fail(f"{architecture}: the oldest macOS is {minimum}, not {build.MACOS_MINIMUM}")
            print(f"    {architecture}: oldest macOS {minimum}")
    elif system == "linux":
        text = output_of(["objdump", "-T", str(path)])
        versions = [tuple(int(part) for part in found.split(".")) for found in re.findall(r"GLIBC_([0-9.]+)", text)]
        if not versions:
            fail("no glibc symbol version found")
        highest = max(versions)
        shown = ".".join(map(str, highest))
        if highest > GLIBC_MAXIMUM:
            fail(f"a symbol needs glibc {shown}, above {'.'.join(map(str, GLIBC_MAXIMUM))}")
        print(f"    highest glibc version needed: {shown}")
    else:
        text = output_of(["dumpbin", "/nologo", "/headers", str(path)])
        if "8664 machine (x64)" not in text:
            fail("is not x64")
        version = re.search(r"([0-9.]+) subsystem version", text).group(1)
        if float(version) > 10.0:
            fail(f"asks for Windows {version}")
        if path.suffix == ".exe" and "Windows CUI" not in text:
            fail("is not a console program")
        print(f"    x64, subsystem version {version}")


def check_dependencies(system, path):
    is_library = path.name == build.library_name(system)
    if system == "windows":
        text = output_of(["dumpbin", "/nologo", "/dependents", str(path)])
        found = re.findall(r"^\s+(\S+\.dll)\s*$", text, re.MULTILINE | re.IGNORECASE)
        allowed = {"kernel32.dll"}
    elif system == "linux":
        text = output_of(["objdump", "-p", str(path)])
        found = re.findall(r"NEEDED\s+(\S+)", text)
        # All glibc's: libmvec is its vector math library, which gcc calls under LAME's own -ffast-math.
        allowed = {"libc.so.6", "libm.so.6", "libmvec.so.1"}
        if is_library:
            soname = re.search(r"SONAME\s+(\S+)", text).group(1)
            if soname != build.library_name(system):
                fail(f"names itself {soname}")
        elif re.search(r"^\s+(RPATH|RUNPATH)\s", text, re.MULTILINE):
            fail("has an rpath")
    else:
        found = []
        for architecture in build.MACOS_ARCHITECTURES:
            lines = output_of(["otool", "-arch", architecture, "-L", str(path)]).splitlines()[1:]
            names = [line.split()[0] for line in lines]
            if is_library:
                if names[0] != f"@rpath/{build.library_name(system)}":
                    fail(f"{architecture}: names itself {names[0]}")
                names = names[1:]
            elif "LC_RPATH" in output_of(["otool", "-arch", architecture, "-l", str(path)]):
                fail(f"{architecture}: has an rpath")
            found += names
        allowed = {"/usr/lib/libSystem.B.dylib"}
        if not is_library:
            # The system's own iconv, with which the program reads the text of tags.
            allowed.add("/usr/lib/libiconv.2.dylib")
    if not is_library:
        own = sorted({name for name in found if "libmp3lame" in name.lower()})
        if own:
            fail(f"refers to libmp3lame: {' '.join(own)}")
    others = sorted({name for name in found if name.lower() not in {name.lower() for name in allowed}})
    if others:
        fail(f"needs more than the system's own: {' '.join(others)}")
    print(f"    needs only {' '.join(sorted(set(found))) or 'nothing'}")


def check_load(system, library, directory, fault):
    source = str(build.ROOT / "tests" / "smoke.c")
    for architecture in architectures(system):
        program = directory / "work" / f"smoke-{architecture}"
        program.parent.mkdir(parents=True, exist_ok=True)
        if system == "windows":
            program = program.with_suffix(".exe")
            command = ["cl", "/nologo", "/std:c17", "/W4", "/WX", "/permissive-", "/O2", "/MT", source,
                       f"/Fo{program.with_suffix('.obj')}", f"/Fe{program}"]
        else:
            compiler = ["clang", "-arch", architecture, f"-mmacosx-version-min={build.MACOS_MINIMUM}"] \
                if system == "macos" else ["gcc"]
            command = [*compiler, "-std=c17", "-D_DEFAULT_SOURCE", "-Wall", "-Wextra", "-Wpedantic", "-Werror", "-O2",
                       source, "-o", str(program), "-lm"] + (["-ldl"] if system == "linux" else [])
        subprocess.run(command, check=True)
        arguments = [str(program), str(library)] + ([fault] if fault else [])
        result = subprocess.run(arguments, capture_output=True, text=True)
        print(f"  {architecture}: {(result.stdout + result.stderr).strip()}")
        if result.returncode != 0:
            fail(f"{architecture}: the encoding check failed")


def generated_wave(path, samples):
    # One second, or what is asked for, of two tones in 16-bit stereo.
    values = array.array("h")
    for index in range(samples):
        phase = 2.0 * math.pi * index / SAMPLE_RATE
        values.append(int(16000 * math.sin(440.0 * phase)))
        values.append(int(16000 * math.sin(660.0 * phase)))
    if sys.byteorder == "big":
        values.byteswap()
    with wave.open(str(path), "wb") as file:
        file.setnchannels(2)
        file.setsampwidth(2)
        file.setframerate(SAMPLE_RATE)
        file.writeframes(values.tobytes())


def walk_frames(data, tag_name):
    # As tests/smoke.c does: every frame valid, the last one whole, the LAME tag first, and the length it implies.
    frames = 0
    offset = 0
    while offset < len(data):
        if offset + 4 > len(data):
            fail("a partial frame header ends the stream")
        if data[offset] != 0xff or data[offset + 1] & 0xfe != 0xfa:
            fail("not an MPEG-1 Layer III frame header")
        bit_rate = BIT_RATES[data[offset + 2] >> 4]
        sample_rate = SAMPLE_RATES[(data[offset + 2] >> 2) & 3]
        if bit_rate == 0 or sample_rate != SAMPLE_RATE:
            fail("a frame's bit rate or sample rate is wrong")
        length = 144000 * bit_rate // sample_rate + ((data[offset + 2] >> 1) & 1)
        if offset + length > len(data):
            fail("the last frame is cut short")
        offset += length
        frames += 1
    # The tag sits after the header and a stereo frame's side information. Its four flags say that it holds the frame
    # count, the byte count, the seek table and the quality, after which LAME's own tag begins.
    if data[36:40] != tag_name or data[43] != 0x0f:
        fail(f"the first frame is not the {tag_name.decode()} tag")
    delays = int.from_bytes(data[177:180], "big")
    delay, padding = delays >> 12, delays & 0xfff
    if delay <= 0 or padding >= 2 * SAMPLES_PER_FRAME:
        fail("implausible delay or padding")
    if (frames - 1) * SAMPLES_PER_FRAME != delay + SAMPLE_RATE + padding:
        fail(f"wrong length: {frames - 1} audio frames for delay {delay} and padding {padding}")
    return f"{frames - 1} audio frames and the {tag_name.decode()} tag, delay {delay}, padding {padding}"


def run_program(command, arguments):
    try:
        return subprocess.run([*command, *arguments], capture_output=True, text=True, errors="replace", timeout=120)
    except (OSError, subprocess.TimeoutExpired) as error:
        fail(f"{' '.join(command)} does not run: {error}")


def check_program(system, program, directory, fault):
    for architecture in architectures(system):
        command = (["arch", f"-{architecture}"] if system == "macos" else []) + [str(program)]
        work = directory / "work" / f"program-check-{architecture}"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        result = run_program(command, ["--version"])
        if result.returncode != 0:
            fail(f"{architecture}: does not run: exit {result.returncode} {result.stderr.strip()[:200]}")
        version = re.search(r"version (\S+)", result.stdout + result.stderr)
        if not version or version.group(1) != build.LAME_VERSION:
            said = (result.stdout + result.stderr).strip().splitlines()[:1]
            fail(f"{architecture}: the version is not {build.LAME_VERSION}: {said}")

        source = work / "tones.wav"
        generated_wave(source, SAMPLE_RATE // 2 if fault == "half-length" else SAMPLE_RATE)
        for name, options, tag_name in (("constant", ["-b", "192"], b"Info"), ("variable", ["-V", "2"], b"Xing")):
            encoded = work / f"{name}.mp3"
            result = run_program(command, ["--silent", *options, str(source), str(encoded)])
            if result.returncode != 0 or not encoded.exists():
                fail(f"{architecture}: {name} bit rate encoding failed: {result.stderr.strip()[:200]}")
            data = encoded.read_bytes()
            if fault == "truncated":
                data = data[:-10]
            print(f"  {architecture}, {name} bit rate: {walk_frames(data, tag_name)}, {len(data)} bytes")

        # There is no decoder: asked for one, it must say so and fail. The fault hands it an ordinary encoding instead.
        arguments = ["--silent", str(source), str(work / "accepted.mp3")] if fault == "decoding-accepted" else \
            ["--decode", str(work / "constant.mp3"), str(work / "decoded.wav")]
        result = run_program(command, arguments)
        if result.returncode == 0:
            fail(f"{architecture}: it did not refuse to decode an MP3")
        if "decoding" not in result.stderr:
            fail(f"{architecture}: decoding failed without saying why: {result.stderr.strip()[:200]}")
        print(f"  {architecture}: version {build.LAME_VERSION}, and it refuses to decode")


def archive_members(path):
    # Each member as (name, whether it is an ordinary file, its mode, its bytes), in order and with any repeats.
    if path.name.endswith(".zip"):
        with zipfile.ZipFile(path) as archive:
            members = []
            for entry in archive.infolist():
                mode = entry.external_attr >> 16
                is_file = not entry.is_dir() and mode & 0o170000 == 0o100000
                members.append((entry.filename, is_file, mode & 0o7777, archive.read(entry)))
            return members
    with tarfile.open(path) as archive:
        members = []
        for member in archive.getmembers():
            data = archive.extractfile(member).read() if member.isreg() else b""
            members.append((member.name, member.isreg(), member.mode, data))
        return members


def check_package(system, directory):
    stage = directory / "stage"
    path = directory / "dist" / build.archive_name(system)
    members = archive_members(path)
    executables = (build.library_name(system), build.program_name(system))
    expected = sorted([*executables, "BUILD.txt", *build.LICENSE_FILES])
    # A program that fetches these archives takes each file by its bare name, from the root.
    names = sorted(name for name, _, _, _ in members)
    if names != expected:
        fail(f"{path.name} holds {names}, not {expected}")
    for name, is_file, mode, _ in members:
        if not is_file:
            fail(f"{path.name}: {name} is not an ordinary file")
        wanted = 0o755 if name in executables else 0o644
        if mode != wanted:
            fail(f"{path.name}: {name} has mode {mode:o}, not {wanted:o}")
    contents = {name: data for name, _, _, data in members}
    for name, data in contents.items():
        if data != (stage / name).read_bytes():
            fail(f"{path.name}: {name} is not the staged file")
    if system == "linux":
        unpacked = len(gzip.decompress(path.read_bytes()))
        if unpacked >= UNPACKED_LIMIT:
            fail(f"{path.name} unpacks to {unpacked} bytes, not under {UNPACKED_LIMIT}")
    if contents["COPYING"] != (build.ROOT / "COPYING").read_bytes():
        fail("COPYING is not, byte for byte, the one in this repository, which is LAME's")
    text = contents["BUILD.txt"].decode()
    if system == "windows":
        commands = ("cl ", "rc ", "/OUT:lame.exe")
    else:
        commands = ("configure", "--disable-dynamic-frontends")
    for part in (build.SOURCE_NAME, build.SOURCE_URL, build.SOURCE_SHA256, *commands, "no decoder", "Compiler:",
                 "commit", "compiled without change by Reckless"):
        if part not in text:
            fail(f"BUILD.txt does not give: {part}")
    print(f"  {path.name}: {path.stat().st_size} bytes, holds {' '.join(sorted(contents))}")


class Failed(Exception):
    pass


def fail(message):
    raise Failed(message)


def reproducible(directory, other):
    system = build.system_name()
    differ = []
    for name in (build.library_name(system), build.program_name(system)):
        one, two = build.sha256(directory / "stage" / name), build.sha256(other / "stage" / name)
        print(f"{name}\n{one}  first build\n{two}  second build")
        if one != two:
            differ.append(name)
    if differ:
        sys.exit(f"FAILED reproducible: two builds of {' and '.join(differ)} differ")
    print("passed reproducible: two builds of this commit gave the same library and program")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", nargs="?", choices=["reproducible"])
    parser.add_argument("--directory", type=Path, default=build.ROOT / "build")
    parser.add_argument("--other", type=Path)
    parser.add_argument("--only",
                        choices=["source", "exports", "floors", "dependencies", "load", "program", "package"])
    parser.add_argument("--smoke-fault", choices=["truncated", "half-length"])
    parser.add_argument("--program-fault", choices=["truncated", "half-length", "decoding-accepted"])
    parser.add_argument("--library", type=Path, help="check this file instead of the staged library")
    parser.add_argument("--program", type=Path, help="check this file instead of the staged program")
    arguments = parser.parse_args()
    directory = arguments.directory.resolve()
    if arguments.action == "reproducible":
        reproducible(directory, arguments.other.resolve())
        return
    system = build.system_name()
    library = arguments.library or directory / "stage" / build.library_name(system)
    library = library.resolve()
    program = (arguments.program or directory / "stage" / build.program_name(system)).resolve()
    checks = {
        "source": lambda: check_source(system, directory),
        "exports": lambda: check_exports(system, library, directory),
        "floors": lambda: each_file(lambda path: check_floors(system, path), (library, program)),
        "dependencies": lambda: each_file(lambda path: check_dependencies(system, path), (library, program)),
        "load": lambda: check_load(system, library, directory, arguments.smoke_fault),
        "program": lambda: check_program(system, program, directory, arguments.program_fault),
        "package": lambda: check_package(system, directory),
    }
    failures = 0
    for name, check in checks.items():
        if arguments.only and name != arguments.only:
            continue
        print(f"{name}:", flush=True)
        try:
            check()
            print(f"passed {name}", flush=True)
        except Failed as failure:
            print(f"FAILED {name}: {failure}", flush=True)
            failures += 1
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()

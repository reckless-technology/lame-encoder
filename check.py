#!/usr/bin/env python3
# Check the library that build.py made.
#
# This script is free software; you can redistribute it and/or modify it under the terms of the GNU Library General
# Public License as published by the Free Software Foundation; either version 2 of the License, or (at your option) any
# later version (see COPYING).
#
#   python3 check.py [--directory DIR] [--only NAME]        every check, or one
#   python3 check.py reproducible --directory DIR --other DIR2

import argparse
import io
import os
import re
import subprocess
import sys
import tarfile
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


def check_floors(system, library):
    if system == "macos":
        found = output_of(["lipo", "-archs", str(library)]).split()
        if sorted(found) != sorted(build.MACOS_ARCHITECTURES):
            fail(f"the library holds {found}, not {list(build.MACOS_ARCHITECTURES)}")
        for architecture in build.MACOS_ARCHITECTURES:
            text = output_of(["vtool", "-show-build", "-arch", architecture, str(library)])
            minimum = re.search(r"minos (\S+)", text).group(1)
            if minimum != build.MACOS_MINIMUM:
                fail(f"{architecture}: the oldest macOS is {minimum}, not {build.MACOS_MINIMUM}")
            print(f"  {architecture}: oldest macOS {minimum}")
    elif system == "linux":
        text = output_of(["objdump", "-T", str(library)])
        versions = [tuple(int(part) for part in found.split(".")) for found in re.findall(r"GLIBC_([0-9.]+)", text)]
        if not versions:
            fail("no glibc symbol version found")
        highest = max(versions)
        shown = ".".join(map(str, highest))
        if highest > GLIBC_MAXIMUM:
            fail(f"a symbol needs glibc {shown}, above {'.'.join(map(str, GLIBC_MAXIMUM))}")
        print(f"  highest glibc version needed: {shown}")
    else:
        text = output_of(["dumpbin", "/nologo", "/headers", str(library)])
        if "8664 machine (x64)" not in text:
            fail("the library is not x64")
        subsystem = re.search(r"([0-9.]+) subsystem version", text).group(1)
        if float(subsystem) > 10.0:
            fail(f"the library asks for Windows {subsystem}")
        print(f"  x64, subsystem version {subsystem}")


def check_dependencies(system, library):
    if system == "windows":
        text = output_of(["dumpbin", "/nologo", "/dependents", str(library)])
        found = re.findall(r"^\s+(\S+\.dll)\s*$", text, re.MULTILINE | re.IGNORECASE)
        allowed = {"kernel32.dll"}
    elif system == "linux":
        text = output_of(["objdump", "-p", str(library)])
        found = re.findall(r"NEEDED\s+(\S+)", text)
        # All glibc's: libmvec is its vector math library, which gcc calls under LAME's own -ffast-math.
        allowed = {"libc.so.6", "libm.so.6", "libmvec.so.1"}
        soname = re.search(r"SONAME\s+(\S+)", text).group(1)
        if soname != build.library_name(system):
            fail(f"the library names itself {soname}")
    else:
        found = []
        for architecture in build.MACOS_ARCHITECTURES:
            lines = output_of(["otool", "-arch", architecture, "-L", str(library)]).splitlines()[1:]
            names = [line.split()[0] for line in lines]
            if names[0] != f"@rpath/{build.library_name(system)}":
                fail(f"{architecture}: the library names itself {names[0]}")
            found += names[1:]
        allowed = {"/usr/lib/libSystem.B.dylib"}
    others = sorted({name for name in found if name.lower() not in {name.lower() for name in allowed}})
    if others:
        fail(f"the library needs more than the system's own: {' '.join(others)}")
    print(f"  needs only {' '.join(sorted(set(found))) or 'nothing'}")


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


def archive_contents(path):
    if path.name.endswith(".zip"):
        with zipfile.ZipFile(path) as archive:
            return {name: archive.read(name) for name in archive.namelist()}
    with tarfile.open(path) as archive:
        return {member.name: archive.extractfile(member).read() for member in archive.getmembers()}


def check_package(system, directory):
    stage = directory / "stage"
    path = directory / "dist" / build.archive_name(system)
    contents = archive_contents(path)
    expected = {build.library_name(system), "BUILD.txt", *build.LICENSE_FILES}
    if set(contents) != expected:
        fail(f"{path.name} holds {sorted(contents)}, not {sorted(expected)}")
    for name, data in contents.items():
        if data != (stage / name).read_bytes():
            fail(f"{path.name}: {name} is not the staged file")
    if contents["COPYING"] != (build.ROOT / "COPYING").read_bytes():
        fail("COPYING is not, byte for byte, the one in this repository, which is LAME's")
    text = contents["BUILD.txt"].decode()
    command = "cl " if system == "windows" else "configure"
    for part in (build.SOURCE_NAME, build.SOURCE_URL, build.SOURCE_SHA256, command, "Compiler:", "commit",
                 "compiled without change by Reckless"):
        if part not in text:
            fail(f"BUILD.txt does not give: {part}")
    print(f"  {path.name}: {path.stat().st_size} bytes, holds {' '.join(sorted(contents))}")


class Failed(Exception):
    pass


def fail(message):
    raise Failed(message)


def reproducible(directory, other):
    name = build.library_name(build.system_name())
    first, second = directory / "stage" / name, other / "stage" / name
    one, two = build.sha256(first), build.sha256(second)
    print(f"{one}  first build\n{two}  second build")
    if one != two:
        sys.exit(f"FAILED reproducible: two builds of {name} differ")
    print("passed reproducible: two builds of this commit gave the same library")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", nargs="?", choices=["reproducible"])
    parser.add_argument("--directory", type=Path, default=build.ROOT / "build")
    parser.add_argument("--other", type=Path)
    parser.add_argument("--only", choices=["source", "exports", "floors", "dependencies", "load", "package"])
    parser.add_argument("--smoke-fault", choices=["truncated", "half-length"])
    parser.add_argument("--library", type=Path, help="check this file instead of the staged library")
    arguments = parser.parse_args()
    directory = arguments.directory.resolve()
    if arguments.action == "reproducible":
        reproducible(directory, arguments.other.resolve())
        return
    system = build.system_name()
    library = arguments.library or directory / "stage" / build.library_name(system)
    library = library.resolve()
    checks = {
        "source": lambda: check_source(system, directory),
        "exports": lambda: check_exports(system, library, directory),
        "floors": lambda: check_floors(system, library),
        "dependencies": lambda: check_dependencies(system, library),
        "load": lambda: check_load(system, library, directory, arguments.smoke_fault),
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

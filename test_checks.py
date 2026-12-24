#!/usr/bin/env python3
# Show that each check of check.py can fail: plant its fault, and require the failure it should give. Run after
# "build.py build" and "build.py package", with the same Python on the same system.
#
# This script is free software; you can redistribute it and/or modify it under the terms of the GNU Library General
# Public License as published by the Free Software Foundation; either version 2 of the License, or (at your option) any
# later version (see COPYING).

import shutil
import subprocess
import sys

import build

FAULTS = build.ROOT / "build" / "faults"
MAIN = build.ROOT / "build"
results = []


def expect_failure(title, command, message):
    result = subprocess.run([sys.executable, *command], capture_output=True, text=True, cwd=build.ROOT)
    said = result.stdout + result.stderr
    caught = result.returncode != 0 and message in said
    lines = [line for line in said.splitlines() if message in line]
    print(f"{'caught' if caught else 'MISSED'}  {title}: {lines[0].strip()[:240] if lines else said.strip()[-2000:]}",
          flush=True)
    results.append(caught)


def fresh(name):
    directory = FAULTS / name
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True)
    # The fault builds compile the archive already fetched and checked.
    shutil.copyfile(MAIN / build.SOURCE_NAME, directory / build.SOURCE_NAME)
    return directory


def planted_build(fault, check, message):
    directory = fresh(fault)
    made = subprocess.run([sys.executable, "build.py", "build", "--directory", str(directory), "--fault", fault],
                          capture_output=True, text=True, cwd=build.ROOT)
    if made.returncode != 0:
        print(f"MISSED  {fault}: the faulty build itself failed\n{(made.stdout + made.stderr)[-3000:]}")
        results.append(False)
        return
    expect_failure(fault, ["check.py", "--directory", str(directory), "--only", check], message)


def main():
    system = build.system_name()
    directory = fresh("altered-source")
    expect_failure("altered source, refused by build.py",
                   ["build.py", "build", "--directory", str(directory), "--fault", "altered-source"], "refused:")
    expect_failure("altered source, seen by check.py",
                   ["check.py", "--directory", str(directory), "--only", "source"], "refused:")
    planted_build("decoder-exports", "exports", "decoding names are exported")
    planted_build("missing-name", "exports", "needed names are not exported")
    for smoke_fault, message in (("truncated", "cut short"), ("half-length", "wrong length")):
        expect_failure(f"{smoke_fault} stream", ["check.py", "--only", "load", "--smoke-fault", smoke_fault], message)

    # A download whose license text is not LAME's.
    directory = fresh("license")
    shutil.copytree(MAIN / "stage", directory / "stage")
    with open(directory / "stage" / "COPYING", "ab") as file:
        file.write(b"\n")
    subprocess.run([sys.executable, "build.py", "package", "--directory", str(directory)], check=True, cwd=build.ROOT)
    expect_failure("altered license", ["check.py", "--directory", str(directory), "--only", "package"],
                   "COPYING is not")

    if system != "windows":
        planted_build("export-everything", "exports", "outside LAME's list")

    if system == "macos":
        planted_build("wrong-floor", "floors", "the oldest macOS is")
        planted_build("one-architecture", "floors", "the library holds")
    elif system == "linux":
        # A library calling a function that glibc gained in 2.39, one version above the floor.
        directory = fresh("glibc")
        (directory / "probe.c").write_text(
            "#define _GNU_SOURCE\n#include <sys/pidfd.h>\npid_t probe(int fd) { return pidfd_getpid(fd); }\n")
        library = directory / "probe.so"
        subprocess.run(["gcc", "-shared", "-fPIC", str(directory / "probe.c"), "-o", str(library)], check=True)
        expect_failure("newer glibc symbol",
                       ["check.py", "--only", "floors", "--library", str(library)], "above 2.38")
    else:
        planted_build("shared-runtime", "dependencies", "needs more than the system's own")

    print(f"{sum(results)} of {len(results)} planted faults caught")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()

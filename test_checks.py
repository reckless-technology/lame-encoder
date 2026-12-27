#!/usr/bin/env python3
# Show that each check of check.py can fail: plant its fault, and require the failure it should give. Run after
# "build.py build" and "build.py package", with the same Python on the same system.
#
# This script is free software; you can redistribute it and/or modify it under the terms of the GNU Library General
# Public License as published by the Free Software Foundation; either version 2 of the License, or (at your option) any
# later version (see COPYING).

import io
import shutil
import subprocess
import sys
import tarfile
import zipfile

import build

FAULTS = build.ROOT / "build" / "faults"
MAIN = build.ROOT / "build"
results = []


def expect_failure(title, command, *messages):
    result = subprocess.run([sys.executable, *command], capture_output=True, text=True, cwd=build.ROOT)
    said = result.stdout + result.stderr
    caught = result.returncode != 0 and all(message in said for message in messages)
    lines = [next((line.strip()[:240] for line in said.splitlines() if message.splitlines()[0] in line), "")
             for message in messages]
    print(f"{'caught' if caught else 'MISSED'}  {title}: {' | '.join(lines) if caught else said.strip()[-2000:]}",
          flush=True)
    results.append(caught)


def fresh(name):
    directory = FAULTS / name
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True)
    # The fault builds compile the archive already fetched and checked.
    shutil.copyfile(MAIN / build.SOURCE_NAME, directory / build.SOURCE_NAME)
    return directory


def planted_build(fault, check, *messages):
    directory = fresh(fault)
    made = subprocess.run([sys.executable, "build.py", "build", "--directory", str(directory), "--fault", fault],
                          capture_output=True, text=True, cwd=build.ROOT)
    if made.returncode != 0:
        print(f"MISSED  {fault}: the faulty build itself failed\n{(made.stdout + made.stderr)[-3000:]}")
        results.append(False)
        return
    expect_failure(fault, ["check.py", "--directory", str(directory), "--only", check], *messages)


def compiled(directory, name, code, libraries=()):
    # A small program of our own to stand where LAME's goes.
    source = directory / f"{name}.c"
    source.write_text(code)
    if build.system_name() == "windows":
        program = directory / f"{name}.exe"
        command = ["cl", "/nologo", "/MT", str(source), f"/Fo{directory / name}.obj", f"/Fe{program}",
                   *map(str, libraries)]
    else:
        program = directory / name
        compiler = ["clang", "-arch", "arm64", "-arch", "x86_64", f"-mmacosx-version-min={build.MACOS_MINIMUM}"] \
            if build.system_name() == "macos" else ["gcc"]
        command = [*compiler, str(source), *map(str, libraries), "-o", str(program)]
    subprocess.run(command, check=True)
    return program


def check_stand_in(title, program, check, message):
    expect_failure(title, ["check.py", "--only", check, "--program", str(program)], f"{program.name}: {message}")


def program_faults(system):
    directory = fresh("program")
    # The library's import library, which only Windows links with.
    library = MAIN / "work" / "windows" / "libmp3lame.lib" if system == "windows" else \
        MAIN / "stage" / build.library_name(system)
    linked = compiled(directory, "linked", "extern const char *get_lame_version(void);\n"
                      "int main(void) { return get_lame_version() == 0; }\n", [library])
    check_stand_in("program linked to the library", linked, "dependencies", "refers to libmp3lame")

    old = compiled(directory, "old", '#include <stdio.h>\nint main(void) { puts("LAME version 3.100"); return 0; }\n')
    expect_failure("program of another version", ["check.py", "--only", "program", "--program", str(old)],
                   "the version is not")
    broken = compiled(directory, "broken", "int main(void) { return 3; }\n")
    expect_failure("program that fails to run", ["check.py", "--only", "program", "--program", str(broken)],
                   "does not run: exit 3")
    absent = directory / build.program_name(system)
    expect_failure("no program", ["check.py", "--only", "program", "--program", str(absent)], "does not run")
    for fault, message in (("truncated", "cut short"), ("half-length", "wrong length"),
                           ("decoding-accepted", "did not refuse to decode")):
        expect_failure(f"{fault} program stream", ["check.py", "--only", "program", "--program-fault", fault], message)


def rewrite_archive(path, change):
    # The archive again, its members as change() leaves a list of [name, kind, mode, bytes]; kind is "file" or "link".
    system = build.system_name()
    if system == "linux":
        with tarfile.open(path) as archive:
            members = [[member.name, "file", member.mode, archive.extractfile(member).read()]
                       for member in archive.getmembers()]
    else:
        with zipfile.ZipFile(path) as archive:
            members = [[entry.filename, "file", (entry.external_attr >> 16) & 0o777, archive.read(entry)]
                       for entry in archive.infolist()]
    change(members)
    if system == "linux":
        with tarfile.open(path, "w:gz") as archive:
            for name, kind, mode, data in members:
                entry = tarfile.TarInfo(name)
                entry.mode = mode
                if kind == "link":
                    entry.type, entry.linkname = tarfile.SYMTYPE, "COPYING"
                    archive.addfile(entry)
                else:
                    entry.size = len(data)
                    archive.addfile(entry, io.BytesIO(data))
    else:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, kind, mode, data in members:
                entry = zipfile.ZipInfo(name)
                entry.create_system = 3
                entry.external_attr = ((0o120000 if kind == "link" else 0o100000) | mode) << 16
                archive.writestr(entry, data)


def archive_faults(system):
    name = build.program_name(system)

    def find(members, wanted):
        return next(member for member in members if member[0] == wanted)

    def missing(members):
        members.remove(find(members, name))

    def twice(members):
        members.append(list(find(members, name)))

    def in_folder(members):
        find(members, name)[0] = f"./{name}"

    def link(members):
        find(members, "README")[1] = "link"

    def not_executable(members):
        find(members, name)[2] = 0o644

    def too_large(members):
        # The staged file is grown too, so that only the size is wrong.
        find(members, "README")[3] = bytes(16 * 1024 * 1024)

    faults = [("program not in the archive", missing, "holds"), ("program in the archive twice", twice, "holds"),
              ("program under a folder", in_folder, "holds"), ("a link in the archive", link, "not an ordinary file"),
              ("program not executable", not_executable, "has mode 644")]
    if system == "linux":
        faults.append(("archive too large unpacked", too_large, "unpacks to"))
    for title, change, message in faults:
        directory = fresh(title.replace(" ", "-"))
        shutil.copytree(MAIN / "stage", directory / "stage")
        shutil.copytree(MAIN / "dist", directory / "dist")
        if change is too_large:
            (directory / "stage" / "README").write_bytes(bytes(16 * 1024 * 1024))
        rewrite_archive(directory / "dist" / build.archive_name(system), change)
        expect_failure(title, ["check.py", "--directory", str(directory), "--only", "package"], message)


def main():
    system = build.system_name()
    directory = fresh("altered-source")
    expect_failure("altered source, refused by build.py",
                   ["build.py", "build", "--directory", str(directory), "--fault", "altered-source"], "refused:")
    expect_failure("altered source, seen by check.py",
                   ["check.py", "--directory", str(directory), "--only", "source"], "refused:")
    program_faults(system)
    archive_faults(system)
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
        planted_build("wrong-floor", "floors", "libmp3lame.dylib: x86_64: the oldest macOS is",
                      "lame: x86_64: the oldest macOS is")
        planted_build("one-architecture", "floors", "libmp3lame.dylib: holds", "lame: holds")
    elif system == "linux":
        # A library calling a function that glibc gained in 2.39, one version above the floor.
        directory = fresh("glibc")
        (directory / "probe.c").write_text(
            "#define _GNU_SOURCE\n#include <sys/pidfd.h>\npid_t probe(int fd) { return pidfd_getpid(fd); }\n")
        library = directory / "probe.so"
        subprocess.run(["gcc", "-shared", "-fPIC", str(directory / "probe.c"), "-o", str(library)], check=True)
        expect_failure("newer glibc symbol in the library and the program",
                       ["check.py", "--only", "floors", "--library", str(library), "--program", str(library)],
                       "probe.so: a symbol needs glibc 2.39, above 2.38\n  probe.so: a symbol needs")
    else:
        planted_build("shared-runtime", "dependencies", "libmp3lame.dll: needs more than the system's own",
                      "lame.exe: needs more than the system's own")

    print(f"{sum(results)} of {len(results)} planted faults caught")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()

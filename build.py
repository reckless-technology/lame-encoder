#!/usr/bin/env python3
# Compile libmp3lame, the library of the LAME MP3 encoder, from the LAME project's official release archive, unmodified.
# LAME is the work of the LAME project (https://lame.sourceforge.io), not of the authors of this script.
#
# This script is free software; you can redistribute it and/or modify it under the terms of the GNU Library General
# Public License as published by the Free Software Foundation; either version 2 of the License, or (at your option) any
# later version (see COPYING). It comes with no warranty.
#
#   python3 build.py build   [--directory DIR] [--fault NAME]   fetch, check, compile, stage the download's files
#   python3 build.py package [--directory DIR]                  the archive of the staged files (after any signing)
#   python3 build.py sums FOLDER                                SHA256SUMS over every file in FOLDER
#
# The system built is the one this runs on: Linux x64, Windows x64 (from a Visual Studio developer environment) or
# macOS, universal. --fault breaks the build on purpose, so that test_checks.py can show that check.py notices.

import argparse
import datetime
import gzip
import hashlib
import io
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

LAME_VERSION = "4.1"
BUILD_NUMBER = "1"
TAG = f"{LAME_VERSION}-{BUILD_NUMBER}"
SOURCE_NAME = f"lame-{LAME_VERSION}.tar.gz"
SOURCE_URL = f"https://downloads.sourceforge.net/project/lame/lame/{LAME_VERSION}/{SOURCE_NAME}"
SOURCE_SHA256 = "9e429838b6f7d222c1c8b13aba22adf51a3dbb5e85ef835a1a9dc3d17967bb11"
REPOSITORY = "https://github.com/reckless-technology/lame-encoder"
MACOS_MINIMUM = "13.3"
MACOS_ARCHITECTURES = ("arm64", "x86_64")
LICENSE_FILES = ("COPYING", "LICENSE", "README")
# Names of the decoding interface, which this library has no decoder behind.
DECODING_NAME = re.compile(r"^_?(hip_|lame_decode)")
CONFIGURE_OPTIONS = ["--disable-static", "--enable-shared", "--disable-decoder", "--disable-frontend",
                     "--disable-gtktest"]
ROOT = Path(__file__).resolve().parent


def system_name():
    names = {"Linux": "linux", "Darwin": "macos", "Windows": "windows"}
    return names[platform.system()]


def library_name(system):
    return {"linux": "libmp3lame.so.0", "macos": "libmp3lame.dylib", "windows": "libmp3lame.dll"}[system]


def archive_name(system):
    suffix = {"linux": "linux-x64.tar.gz", "macos": "macos-universal.zip", "windows": "windows-x64.zip"}[system]
    return f"libmp3lame-{TAG}-{suffix}"


def run(command, cwd=None, environment=None, record=None):
    quote = subprocess.list2cmdline if os.name == "nt" else shlex.join
    printable = quote(command)
    if record is not None:
        record.append(printable)
    print("+", printable, flush=True)
    subprocess.run(command, cwd=cwd, env=environment, check=True)


def output_of(command):
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verify_source(path, expected=SOURCE_SHA256):
    found = sha256(path)
    if found != expected:
        sys.exit(f"refused: {Path(path).name} has SHA-256 {found}, not {expected}")
    print(f"{Path(path).name}: SHA-256 {found}, as written in build.py")


def fetch_source(directory, fault):
    archive = directory / SOURCE_NAME
    if not archive.exists() or fault == "altered-source":
        run(["curl", "--fail", "--silent", "--show-error", "--location", "--retry", "3", "--output", str(archive),
             SOURCE_URL])
    if fault == "altered-source":
        data = bytearray(archive.read_bytes())
        data[len(data) // 2] ^= 1
        archive.write_bytes(data)
    verify_source(archive)
    return archive


def extract_source(archive, directory):
    source = directory / "source"
    shutil.rmtree(source, ignore_errors=True)
    with tarfile.open(archive) as tar:
        if hasattr(tarfile, "data_filter"):
            tar.extractall(source, filter="data")
        else:
            tar.extractall(source)
    return source / f"lame-{LAME_VERSION}"


def export_names(source, fault):
    # LAME's own list of exported names, less the decoding ones.
    names = (source / "include" / "libmp3lame.sym").read_text().split()
    if fault != "decoder-exports":
        names = [name for name in names if not DECODING_NAME.match(name)]
    if fault == "missing-name":
        names.remove("lame_encode_flush")
    return names


def build_unix(source, directory, system, architecture, fault, record):
    work = directory / "work" / (architecture or system)
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    exports = directory / "work" / "exports.sym"
    exports.write_text("".join(f"{name}\n" for name in export_names(source, fault)))
    environment = dict(os.environ)
    options = list(CONFIGURE_OPTIONS)
    settings = []
    if system == "macos":
        # Each half is configured as a cross build, so that neither depends on the machine's own processor or system.
        minimum = f" -mmacosx-version-min={MACOS_MINIMUM}"
        environment.pop("MACOSX_DEPLOYMENT_TARGET", None)
        if fault == "wrong-floor" and architecture == "x86_64":
            minimum = ""
        compiler = f"clang -arch {architecture}{minimum}"
        host = "aarch64" if architecture == "arm64" else architecture
        options += [f"--host={host}-apple-darwin", "--build=aarch64-apple-darwin"]
        settings.append(f"CC={compiler}")
    configure = os.path.relpath(source / "configure", work).replace(os.sep, "/")
    run(["sh", configure, *options, *settings], cwd=work, environment=environment, record=record)

    # LAME's own link line, with our list of exported names where it puts its own. LAME's configure leaves its list
    # out where its trial link fails, as it does against a macOS 13.3 floor with a current linker, and the library
    # would then export every symbol: ours goes in whatever that trial said.
    makefile = (work / "libmp3lame" / "Makefile").read_text()
    flags = re.search(r"^libmp3lame_la_LDFLAGS = ((?:.*\\\n)*.*)$", makefile, re.MULTILINE).group(1)
    flags = " ".join(flags.replace("\\\n", " ").split())
    ours = "" if fault == "export-everything" else "-export-symbols ../../exports.sym"
    if flags.count("$(export_list_flags)") != 1:
        sys.exit(f"no place for the export list in LAME's link line: {flags}")
    flags = " ".join(flags.replace("$(export_list_flags)", ours).split())
    jobs = os.environ.get("BUILD_JOBS", "2")
    run(["make", f"-j{jobs}", f"libmp3lame_la_LDFLAGS={flags}"], cwd=work, environment=environment, record=record)

    built = work / "libmp3lame" / ".libs"
    library = built / ("libmp3lame.0.dylib" if system == "macos" else "libmp3lame.so.0")
    result = work / library_name(system)
    shutil.copyfile(library.resolve(), result)
    result.chmod(0o755)
    if system == "macos":
        run(["install_name_tool", "-id", f"@rpath/{result.name}", result.name], cwd=work, record=record)
    return result


def windows_sources(source):
    # The files LAME's own Visual Studio projects compile into libmp3lame.
    listed = (source / "vc_solution" / "vs_libmp3lame_files.props").read_text(encoding="utf-8-sig")
    return re.findall(r'<ClCompile Include="\.\.\\(libmp3lame\\[^"]+\.c)"', listed)


def build_windows(source, directory, fault, record):
    work = directory / "work" / "windows"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    shutil.copyfile(source / "configMS.h", work / "config.h")
    relative = os.path.relpath(source, work)
    runtime = "/MD" if fault == "shared-runtime" else "/MT"
    # Optimization and hardening as in LAME's vs_libmp3lame_files.props and vs_lame_config.props.
    compile_command = [
        "cl", "/nologo", "/c", "/O2", "/Ob2", "/Oi", "/Ot", "/GF", "/Gy", "/GS", "/guard:cf", "/guard:ehcont",
        runtime, "/Brepro", "/DNDEBUG", "/D_WINDOWS", "/DWIN32", "/DHAVE_CONFIG_H", "/I.", f"/I{relative}",
        f"/I{relative}\\include", f"/I{relative}\\libmp3lame"]
    listed = windows_sources(source)
    run(compile_command + [f"{relative}\\{name}" for name in listed], cwd=work, record=record)
    definitions = "LIBRARY libmp3lame\nEXPORTS\n" + "".join(f"    {name}\n" for name in export_names(source, fault))
    (work / "libmp3lame.def").write_text(definitions)
    objects = [name.split("\\")[-1][:-2] + ".obj" for name in listed]
    run(["link", "/nologo", "/DLL", "/Brepro", "/MACHINE:X64", "/INCREMENTAL:NO", "/OPT:REF", "/OPT:ICF",
         "/guard:cf", "/guard:ehcont", "/CETCOMPAT", "/DYNAMICBASE", "/NXCOMPAT",
         "/DEF:libmp3lame.def", "/OUT:libmp3lame.dll", *objects], cwd=work, record=record)
    return work / "libmp3lame.dll"


def compiler_description(system):
    if system == "windows":
        banner = subprocess.run(["cl"], capture_output=True, text=True).stderr.splitlines()[0]
        return f"{banner} (Visual C++ tools {os.environ.get('VCToolsVersion', '?').strip(chr(92))})"
    if system == "macos":
        sdk = output_of(["xcrun", "--sdk", "macosx", "--show-sdk-version"]).strip()
        return f"{output_of(['clang', '--version']).splitlines()[0]}, macOS SDK {sdk}"
    return output_of(["gcc", "--version"]).splitlines()[0]


def build_text(system, commit, compiler, commands):
    lines = [
        f"LAME {LAME_VERSION}, build {BUILD_NUMBER}, {system}",
        "",
        "This is the work of the LAME project (https://lame.sourceforge.io), compiled without change by Reckless",
        "Technology, which is not connected with the project.",
        "",
        f"Source archive: {SOURCE_NAME}",
        f"Address:        {SOURCE_URL}",
        f"SHA-256:        {SOURCE_SHA256}",
        f"Build script:   {REPOSITORY} at commit {commit}",
        f"Compiler:       {compiler}",
        "",
        "Exported names: LAME's include/libmp3lame.sym without those beginning hip_ or lame_decode.",
        "",
        "Commands, each run in the build's own folder:",
    ]
    lines += [f"    {command}" for command in commands]
    if system != "linux":
        kind = "Authenticode" if system == "windows" else "Developer ID"
        lines += ["", f"A released library is then signed ({kind}), which adds a signature to the file."]
    return "\n".join(lines) + "\n"


def build(directory, fault):
    system = system_name()
    directory.mkdir(parents=True, exist_ok=True)
    archive = fetch_source(directory, fault)
    source = extract_source(archive, directory)
    stage = directory / "stage"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir()
    record = []
    library = stage / library_name(system)
    if system == "windows":
        shutil.copyfile(build_windows(source, directory, fault, record), library)
    elif system == "linux":
        shutil.copyfile(build_unix(source, directory, system, None, fault, record), library)
    else:
        architectures = MACOS_ARCHITECTURES[:1] if fault == "one-architecture" else MACOS_ARCHITECTURES
        halves = []
        for architecture in architectures:
            record.append(f"# {architecture}")
            halves.append(build_unix(source, directory, system, architecture, fault, record))
        record.append("# both")
        run(["lipo", "-create", *[str(half) for half in halves], "-output", str(library)])
        record.append(f"lipo -create {' '.join(f'{name}/libmp3lame.dylib' for name in architectures)} "
                      f"-output libmp3lame.dylib")
    library.chmod(0o755)
    for name in LICENSE_FILES:
        shutil.copyfile(source / name, stage / name)
    commit = output_of(["git", "-C", str(ROOT), "rev-parse", "HEAD"]).strip()
    text = build_text(system, commit, compiler_description(system), record)
    (stage / "BUILD.txt").write_bytes(text.encode())
    print(text)
    print(f"{library.name}: {library.stat().st_size} bytes, SHA-256 {sha256(library)}")


def package(directory):
    system = system_name()
    stage = directory / "stage"
    names = sorted([library_name(system), "BUILD.txt", *LICENSE_FILES])
    distribution = directory / "dist"
    distribution.mkdir(parents=True, exist_ok=True)
    archive = distribution / archive_name(system)
    # Times come from the commit, so that the same files make the same archive.
    time = int(output_of(["git", "-C", str(ROOT), "log", "-1", "--format=%ct"]).strip())
    mode = {name: 0o755 if name == library_name(system) else 0o644 for name in names}
    if system == "linux":
        with open(archive, "wb") as file, gzip.GzipFile(filename="", mode="wb", fileobj=file, mtime=time) as stream:
            with tarfile.open(fileobj=stream, mode="w", format=tarfile.USTAR_FORMAT) as tar:
                for name in names:
                    data = (stage / name).read_bytes()
                    entry = tarfile.TarInfo(name)
                    entry.size, entry.mtime, entry.mode = len(data), time, mode[name]
                    tar.addfile(entry, io.BytesIO(data))
    else:
        stamp = datetime.datetime.fromtimestamp(time, datetime.timezone.utc).timetuple()[:6]
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zipped:
            for name in names:
                entry = zipfile.ZipInfo(name, stamp)
                entry.create_system = 3
                entry.external_attr = (0o100000 | mode[name]) << 16
                zipped.writestr(entry, (stage / name).read_bytes(), zipfile.ZIP_DEFLATED)
    print(f"{archive.name}: {archive.stat().st_size} bytes, SHA-256 {sha256(archive)}")


def sums(folder):
    files = sorted(path for path in folder.iterdir() if path.is_file() and path.name != "SHA256SUMS")
    text = "".join(f"{sha256(path)}  {path.name}\n" for path in files)
    (folder / "SHA256SUMS").write_bytes(text.encode())
    print(text, end="")


def main():
    parser = argparse.ArgumentParser(description="Compile libmp3lame from the LAME project's release.")
    parser.add_argument("action", choices=["build", "package", "sums"])
    parser.add_argument("folder", nargs="?", type=Path, help="for sums")
    parser.add_argument("--directory", type=Path, default=ROOT / "build", help="the build tree")
    parser.add_argument("--fault", choices=["altered-source", "decoder-exports", "export-everything", "missing-name", "wrong-floor",
                                            "one-architecture", "shared-runtime"])
    arguments = parser.parse_args()
    if arguments.action == "build":
        build(arguments.directory.resolve(), arguments.fault)
    elif arguments.action == "package":
        package(arguments.directory.resolve())
    else:
        sums(arguments.folder)


if __name__ == "__main__":
    main()

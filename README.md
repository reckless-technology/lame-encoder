# LAME, compiled

This repository compiles **`libmp3lame`**, the library of the [LAME](https://lame.sourceforge.io) MP3 encoder, and
LAME's command-line program **`lame`**, for Windows, macOS and Linux, and publishes the result.

**LAME is the work of the LAME project.** Reckless Technology did not write it, does not change it and is not connected
with the project: this repository holds a script that compiles an official release, unmodified, and the workflow that
runs it. For LAME itself, its documentation and its development, go to the project's own site.

- The source is the project's own release archive, checked against a SHA-256 written in the script. The same archive is
  attached to each release here.
- LAME's MP3 decoder is left out of the build, of the library and of the program.
- Each download holds the library, the program, LAME's license, and the options and compiler they were built with.

LAME is distributed under the GNU Library General Public License, version 2 or later. The scripts here are under the
same license ([COPYING](COPYING), the text as LAME's archive holds it).

## What is built

| System | Files | The oldest they run on | Signed |
|---|---|---|---|
| Windows x64 | `libmp3lame.dll`, `lame.exe` | Windows 10; the C runtime is compiled in | Authenticode |
| macOS, universal | `libmp3lame.dylib`, `lame` | macOS 13.3, on Apple silicon and Intel | Developer ID, notarized |
| Linux x64 | `libmp3lame.so.0`, `lame` | glibc 2.38 | no: check the sums |

The library exports the names in LAME's own `include/libmp3lame.sym` except those beginning `hip_` or `lame_decode`,
which are the decoder's interface and have no decoder behind them here.

## Using the program

The encoder is linked into `lame`, so it needs no file beside it. It reads WAV, AIFF and raw samples (`-r`, for a raw
file not named `.raw`), and it does not read MP3 or decode one.

```sh
lame -V 2 input.wav output.mp3
```

## Building it

Python 3 and the system's C toolchain: gcc and make on Linux, Apple's command line tools and Rosetta 2 on macOS, and a
Visual Studio x64 developer prompt on Windows (where the command is `python`).

```sh
python3 build.py build      # fetch the release, check its SHA-256, compile
python3 build.py package    # the download, in build/dist
python3 check.py            # exports, oldest system, dependencies, an encoded second of sound from each, the archive
python3 test_checks.py      # plant a fault for each check and require it to fail
```

The builds are on the [releases page](https://github.com/reckless-technology/lame-encoder/releases).

#!/bin/sh
# Stable release published 2026-11-30; SHA-256 pinned for CI.
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
case "$(uname -s)-$(uname -m)" in
    Darwin-arm64)
        platform=darwin-arm64
        digest=c48343ca3eceef25b4dcd5a6c6dfc068a63fdeca2eea0c66d74024cd9c9b408e ;;
    Linux-x86_64)
        platform=linux-x86_64
        digest=2c824414f968d72180fdbfd3cfa7f4afcf9f9c89d92bd9d70a853cd7187016d5 ;;
    *) echo "Supported release hosts: macOS arm64 and Linux x86_64" >&2; exit 1 ;;
esac
archive="mc6809-toolchain-1.1.0-$platform.tar.xz"
mkdir -p "$root/build/downloads/llvm"
cd "$root/build/downloads/llvm"
if [ ! -f "$archive" ]; then
    curl --fail --location --retry 3 "https://github.com/markrvmurray/llvm-mc6809/releases/download/RELEASE_1.1.0/$archive" -o "$archive"
fi
python3 - "$archive" "$digest" <<'PY'
import hashlib, pathlib, sys
if hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest() != sys.argv[2]:
    raise SystemExit('LLVM release checksum mismatch')
PY
# Install a complete bundle so files from an older release cannot linger.
staging=$(mktemp -d "$root/build/llvm-install.XXXXXX")
tar -xf "$archive" -C "$staging" --strip-components=1
if [ -d "$root/build/llvm" ]; then
    previous=$(mktemp -d "$root/build/llvm-previous.XXXXXX")
    mv "$root/build/llvm" "$previous/toolchain"
fi
mv "$staging" "$root/build/llvm"
"$root/build/llvm/bin/mc6809-clang" --version

# Rebuild the merged canonical OS-call provider and its matching picolibc layer.
python3 "$root/tools/build-llvm-os9-runtime.py"

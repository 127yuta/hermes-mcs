#!/usr/bin/env bash
# このフォルダーの実行物を、固定した commit の speech.cpp と静的に結んで1ファイルずつにする。
# 段の実行物 chibi_asr_engine と、合否に使わない計測用の chibi_stream_probe を同じ設定で作る。
# CPU のみ（Metal・BLAS・OpenMP なし）。GitHub の macOS（arm64）ランナー用。
set -euo pipefail

SPEECH_REPO=https://github.com/nyosegawa/speech.cpp
SPEECH_COMMIT=438ef299b01cb8637c0aa6447a09e2af0ebaf81f # v0.21.0
GGML_COMMIT=2e0321200c448d94b3528ff69e432125967a8430   # その commit の ggml submodule

if [ "$#" -ne 2 ]; then
  echo "usage: $0 <output-dir> <work-dir>" >&2
  exit 2
fi
here="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$1" "$2"
outdir="$(cd "$1" && pwd)"
work="$(cd "$2" && pwd)"
src="$work/speech.cpp"
build="$work/build"
wrapper="$work/wrapper"

on_exit() {
  status=$?
  if [ "$status" -ne 0 ]; then
    echo "--- build failed (status $status): static libraries" >&2
    find "$build" -name '*.a' >&2 2>/dev/null || true
    echo "--- build failed: CMake cache" >&2
    grep -E '^(GGML_|BUILD_SHARED_LIBS|CMAKE_BUILD_TYPE|CMAKE_OSX)' "$build/CMakeCache.txt" >&2 2>/dev/null || true
  fi
}
trap on_exit EXIT

git init -q "$src"
git -C "$src" fetch -q --depth 1 "$SPEECH_REPO" "$SPEECH_COMMIT"
git -C "$src" checkout -q --detach FETCH_HEAD
git -C "$src" submodule update --init --recursive --depth 1

verify_commit() {
  got="$(git -C "$1" rev-parse HEAD)"
  if [ "$got" != "$2" ]; then
    echo "commit mismatch in $1: expected $2, got $got" >&2
    exit 1
  fi
  echo "$(basename "$1") $got"
}
verify_commit "$src" "$SPEECH_COMMIT"
verify_commit "$src/ggml" "$GGML_COMMIT"

# 上流の speech-static が持つ依存（全ファミリー・speechcommon・ggml・Accelerate）を CMake に解かせる。
mkdir -p "$wrapper"
cat >"$wrapper/CMakeLists.txt" <<'CMAKE'
cmake_minimum_required(VERSION 3.20)
project(mcs_chibi_asr_engine LANGUAGES C CXX)
add_subdirectory("${SPEECH_CPP_DIR}" speech EXCLUDE_FROM_ALL)
foreach(name chibi_asr_engine chibi_stream_probe)
  add_executable(${name} "${SOURCE_DIR}/${name}.cpp")
  set_target_properties(${name} PROPERTIES CXX_STANDARD 17 CXX_STANDARD_REQUIRED ON)
  target_link_libraries(${name} PRIVATE speech-static)
endforeach()
CMAKE

cmake -S "$wrapper" -B "$build" \
  -DSPEECH_CPP_DIR="$src" \
  -DSOURCE_DIR="$here" \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_OSX_ARCHITECTURES=arm64 \
  -DBUILD_SHARED_LIBS=OFF \
  -DGGML_METAL=OFF \
  -DGGML_BLAS=OFF \
  -DGGML_OPENMP=OFF \
  -DGGML_NATIVE=OFF \
  -DGGML_CCACHE=OFF
check_linked() {
  local linked outside
  linked="$(otool -L "$1")" || return 1
  printf '%s\n' "$linked"
  # 隔離で読めるのは /usr/lib と /System/Library だけ。ほかの場所の動的ライブラリは使えない。
  outside="$(printf '%s\n' "$linked" | tail -n +2 | awk '{print $1}' | grep -vE '^(/usr/lib/|/System/Library/)' || true)"
  if [ -n "$outside" ]; then
    echo "dynamic libraries outside the system paths:" >&2
    printf '%s\n' "$outside" >&2
    return 1
  fi
}

build_one() {
  cmake --build "$build" --config Release --target "$1" -j "$(sysctl -n hw.logicalcpu)" &&
    cp "$build/$1" "$outdir/$1" &&
    chmod 755 "$outdir/$1" &&
    check_linked "$outdir/$1"
}

build_one chibi_asr_engine
# 計測用は合否に使わない。作れなくても実行物の検証は続ける。
if ! build_one chibi_stream_probe; then
  echo "::warning::計測用の chibi_stream_probe を作れませんでした"
  rm -f "$outdir/chibi_stream_probe"
fi

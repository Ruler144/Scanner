#!/bin/sh
set -eu
for pkg in whisper.cpp-1.9.6 llama.cpp-1.2.0; do
    cmake -S "$pkg" -B "$pkg/out" -DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DGGML_CCACHE=OFF -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_FLAGS_RELEASE="-O2 -DNDEBUG" -DWHISPER_BUILD_SERVER=OFF -DWHISPER_BUILD_TESTS=OFF -DWHISPER_CURL=OFF -DLLAMA_BUILD_COMMON=OFF -DLLAMA_BUILD_APP=OFF -DLLAMA_BUILD_SERVER=OFF -DLLAMA_BUILD_TOOLS=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF
    case "$pkg" in
        whisper*) cmake --build "$pkg/out" --target whisper-cli -j 2 ;;
        llama*) cmake --build "$pkg/out" --target llama -j 2 ;;
    esac
done
ll=llama.cpp-1.2.0
c++ -std=c++17 -O2 select.cpp -o relay-select -I"$ll/include" -I"$ll/ggml/include" \
    -Wl,--start-group "$ll"/out/src/libllama.a "$ll"/out/ggml/src/libggml*.a \
    -Wl,--end-group -ldl -pthread

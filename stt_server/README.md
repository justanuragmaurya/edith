# Local STT Server (`whisper.cpp` + Vulkan)

Build and run `whisper-server` locally with Vulkan acceleration so Pipecat's `OpenAISTTService` can call `http://127.0.0.1:8890/v1/audio/transcriptions` unchanged.

## Build (Linux)

```bash
git clone https://github.com/ggml-org/whisper.cpp
cd whisper.cpp
cmake -B build -DGGML_VULKAN=1
cmake --build build -j --config Release
sh ./models/download-ggml-model.sh large-v3-turbo-q5_0
```

## Run

```bash
./build/bin/whisper-server \
  --host 127.0.0.1 \
  --port 8890 \
  --model models/ggml-large-v3-turbo-q5_0.bin \
  --inference-path /v1/audio/transcriptions \
  --language en
```

Keep bound to `127.0.0.1` (no auth). Faster fallback models: `base.en` or `small.en`.

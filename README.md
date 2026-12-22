# Local Story Studio

A local-only Windows app: enter a title, and Ollama writes a short story with recurring character descriptions. ComfyUI and Stable Diffusion 1.5 generate one character illustration for each scene. FFmpeg gives each image gentle camera movement and assembles the images with offline spoken narration into a standard 720p H.264/AAC MP4.

## What this makes

The video has **visible illustrated characters**, spoken narration, and camera movement. It does **not** add title cards, on-screen text, subtitles, captions, lyrics, or music.

This is not full AI character animation: the characters are generated as still images, and the camera moves across each image. The detected RTX 3050 Ti has 4 GB VRAM, so full character-video models are not a practical default. Image generation runs one 640x384 image at a time with ComfyUI's low-VRAM mode; it can take several minutes per scene, and character identity may vary slightly between images.

Generated files stay in `output\<story-name-date>\`, including the MP4, scene artwork, and story text.

## ✨ Improvements (Latest Version)

- **📺 Better Video Quality**: Enhanced video encoding (22-24 CRF), smoother camera movements, and improved scene pacing
- **🌍 Multi-Language Support**: Generate stories in English, Azerbaijani, Turkish, Russian, or French
- **🎤 High-Quality Audio**: Optional Voicevox TTS integration for professional-grade narration (192 kbps audio)
- **⚙️ Smart TTS Fallback**: Automatically falls back to Windows TTS if Voicevox isn't available

See [IMPROVEMENTS.md](IMPROVEMENTS.md) for detailed feature documentation and [SETUP_VOICEVOX.md](SETUP_VOICEVOX.md) for audio enhancement setup.

## Requirements

**Core Requirements:**
- Windows 10/11, Python 3.10 or newer, Git
- NVIDIA GPU with a current driver; tested target here is the detected RTX 3050 Ti (4 GB)
- Ollama with `qwen3.5:4b` (setup downloads it if missing; approximately 3.3 GB)
- ComfyUI v0.3.28 (pinned official release), PyTorch 2.6.0 with CUDA 12.4, and the FP16 Stable Diffusion 1.5 checkpoint (approximately 2 GB)
- FFmpeg and an installed Windows offline speech voice
- Internet during setup for GitHub, PyTorch wheels, Python packages, Hugging Face model weights, and—if needed—winget installers

**Optional for Better Audio Quality:**
- Voicevox (free, open-source TTS engine) for professional-grade narration. See [SETUP_VOICEVOX.md](SETUP_VOICEVOX.md) for setup instructions.

The studio binds to `127.0.0.1:8765`, ComfyUI to `127.0.0.1:8189`, Ollama to `127.0.0.1:11434`, and Voicevox to `127.0.0.1:50021` (if used). No cloud inference service, custom node, or cloud fallback is configured. Model prompts and generated files stay local during generation.

## Install and run

Open PowerShell in this folder:

```powershell
.\setup.ps1
.\start.ps1
```

Open <http://127.0.0.1:8765> and enter a title. Setup uses separate `.venv` environments for the studio and ComfyUI; clones official ComfyUI only when its folder is absent; installs the CUDA PyTorch build; and downloads the official Comfy-Org Stable Diffusion 1.5 FP16 checkpoint only if it is missing. It checks free disk space before the checkpoint download and verifies CUDA, ComfyUI, Ollama, and the app dependencies. Press Ctrl+C in the PowerShell window to stop the studio; it stops only the ComfyUI process that this start script launched.

Setup can take a while because it downloads PyTorch, ComfyUI dependencies, and model weights. ComfyUI is pinned to official release `v0.3.28` (`a14c2fc3565277dfe8ab0ecb22a86c1d0a1f72cf`), whose frontend package pin is available from PyPI, and avoids newer dependencies that target newer CUDA/driver combinations. It also explicitly installs `requests`, which this release's server imports but omits from its requirements file. If the previous failed setup left a clean `v0.3.27` checkout, setup advances that known revision to `v0.3.28`; it refuses to switch a checkout with tracked local changes. Setup does not install video models, modify system security settings, or overwrite an existing non-Git `ComfyUI` folder.

## Offline use

After setup and downloads have completed, generation uses local Ollama, local ComfyUI, the local SD 1.5 checkpoint, Windows speech synthesis, and FFmpeg. Disconnecting from the internet does not disable these inference and rendering steps.

## Troubleshooting

- If setup reports insufficient disk space or any install command fails, resolve that error before rerunning it.
- If PyTorch does not detect CUDA, check the NVIDIA driver and rerun setup; the script intentionally does not silently fall back to CPU rendering.
- If ComfyUI fails to start, inspect the timestamped files under `logs\`.
- If ComfyUI reports a missing checkpoint, verify `ComfyUI\models\checkpoints\v1-5-pruned-emaonly-fp16.safetensors`, then restart the studio.
- If Ollama is unavailable, start Ollama and run `.\setup.ps1`.
- If narration fails, make sure an offline Windows speech voice is installed and available to `System.Speech`. For better quality, see [SETUP_VOICEVOX.md](SETUP_VOICEVOX.md).
- If non-English story generation fails, ensure your selected Ollama model supports the target language (Qwen models do).
- If Voicevox TTS fails, ensure Voicevox is running on port 50021. The app automatically falls back to Windows TTS.
- To check setup without starting the web app: `.\.venv\Scripts\python.exe .\app.py --check`

Each project saves `story.md`, `story.json`, the scene `*.jpg` artwork, and `video.mp4`.

## Model and implementation sources

- [Official ComfyUI repository](https://github.com/Comfy-Org/ComfyUI) and [manual installation documentation](https://docs.comfy.org/installation/manual_install)
- [ComfyUI server API documentation](https://docs.comfy.org/development/comfyui-server/comms_routes)
- [ComfyUI SD 1.5 image generation tutorial](https://docs.comfy.org/get_started/first_generation)
- [Stable Diffusion 1.5 FP16 checkpoint used by the tutorial](https://huggingface.co/Comfy-Org/stable-diffusion-v1-5-archive/blob/main/v1-5-pruned-emaonly-fp16.safetensors)

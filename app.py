from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
import wave
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
OUTPUT_DIR = ROOT / "output"
OLLAMA_URL = "http://127.0.0.1:11434"
COMFY_URL = "http://127.0.0.1:8189"
VOICEVOX_URL = "http://127.0.0.1:50021"
VIDEO_MODEL = "wan2.1_vace_1.3B_fp16.safetensors"
TEXT_ENCODER = "umt5_xxl_fp8_e4m3fn_scaled.safetensors"
VAE_MODEL = "wan_2.1_vae.safetensors"
MOTION_LORA = "Wan21_CausVid_bidirect2_T2V_1_3B_lora_rank32.safetensors"
MODEL_FILES = (
    ("diffusion_models", VIDEO_MODEL),
    ("text_encoders", TEXT_ENCODER),
    ("vae", VAE_MODEL),
    ("loras", MOTION_LORA),
)
HOST = "127.0.0.1"
PORT = 8765
DEFAULT_MODEL = "qwen3.5:4b"
# Better at Azerbaijani/Turkish than the 4B default; used first when installed.
PREFERRED_MODELS = ("gemma4:latest", DEFAULT_MODEL)
WIDTH = 1280
HEIGHT = 720
CLIP_WIDTH = 832
CLIP_HEIGHT = 480
CLIP_FRAMES = 81  # 5 seconds at 16 fps; Wan needs 4n+1 frames.
CLIP_FPS = 16
STEPS = 8
CFG = 1.0
LORA_STRENGTH = 0.6
SHIFT = 8.0
DEFAULT_SHOTS = 6
FPS = 32
MAX_REQUEST_BYTES = 16_384
JOBS: dict[str, dict[str, Any]] = {}
GENERATION_LOCK = threading.Lock()

LANGUAGES = {
    "az": {"name": "Azerbaijani", "tts": "azj-script_latin"},
    "tr": {"name": "Turkish", "tts": "tur"},
    "en": {"name": "English", "tts": None},
    "ru": {"name": "Russian", "tts": "rus"},
    "fr": {"name": "French", "tts": "fra"},
}

HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Local Story Studio</title>
  <style>
    :root { color-scheme: dark; font-family: "Segoe UI", sans-serif; background: #10131d; color: #eef0f7; }
    body { max-width: 860px; margin: 0 auto; padding: 48px 20px; }
    h1 { margin-bottom: 8px; font-size: 2rem; }
    p { color: #b6bdcc; line-height: 1.55; }
    .panel { background: #191e2b; border: 1px solid #30384a; border-radius: 14px; padding: 24px; }
    label { display: block; margin: 18px 0 8px; font-weight: 600; }
    input, select, button { box-sizing: border-box; width: 100%; padding: 12px 14px; border-radius: 8px; border: 1px solid #414b61; background: #111621; color: #f5f6fa; font: inherit; }
    button { margin-top: 20px; border: 0; background: #7065e8; font-weight: 700; cursor: pointer; }
    button:disabled { opacity: .6; cursor: wait; }
    #status { min-height: 1.5em; margin-top: 18px; color: #c6cbe0; }
    video { display: block; width: 100%; margin-top: 22px; border-radius: 10px; background: #080a0f; }
    .links { display: flex; gap: 20px; margin-top: 14px; }
    a { color: #aaa4ff; }
    .note { font-size: .9rem; }
  </style>
</head>
<body>
  <h1>Local Story Studio</h1>
  <p>Enter a title. A local Ollama model writes the script, a local video model (Wan 2.1) films every shot with real movement, and the app adds narration.</p>
  <section class="panel">
    <form id="form">
      <label for="title">Story title</label>
      <input id="title" name="title" maxlength="160" required placeholder="The Last Train at Dawn">
      <label for="language">Language</label>
      <select id="language" name="language">
        <option value="az">Azerbaijani (Azərbaycanca)</option>
        <option value="tr">Turkish (Türkçe)</option>
        <option value="en">English</option>
        <option value="ru">Russian (Русский)</option>
        <option value="fr">French (Français)</option>
      </select>
      <label for="shots">Number of shots (5 seconds each)</label>
      <select id="shots" name="shots">
        <option value="3">3</option>
        <option value="6" selected>6</option>
        <option value="9">9</option>
        <option value="12">12</option>
      </select>
      <label for="model">Local Ollama model</label>
      <select id="model" name="model"><option value="qwen3.5:4b">qwen3.5:4b</option></select>
      <button id="submit" type="submit">Create my video</button>
    </form>
    <div id="status" role="status"></div>
    <div id="result"></div>
  </section>
  <p class="note">Everything runs locally and works offline. Each 5-second shot takes several minutes on a 4 GB GPU. Keep this window open.</p>
  <script>
    const form = document.querySelector("#form");
    const button = document.querySelector("#submit");
    const statusBox = document.querySelector("#status");
    const result = document.querySelector("#result");
    const modelBox = document.querySelector("#model");
    const languageBox = document.querySelector("#language");

    fetch("/api/models").then(r => r.json()).then(data => {
      if (data.models && data.models.length) {
        modelBox.replaceChildren(...data.models.map(name => {
          const option = document.createElement("option");
          option.value = name;
          option.textContent = name;
          return option;
        }));
        const best = ["gemma4:latest", "qwen3.5:4b"].find(name => data.models.includes(name));
        if (best) modelBox.value = best;
      }
    }).catch(() => {});

    form.addEventListener("submit", async event => {
      event.preventDefault();
      button.disabled = true;
      result.replaceChildren();
      statusBox.textContent = "Starting...";
      try {
        const response = await fetch("/api/generate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ title: document.querySelector("#title").value, model: modelBox.value, language: languageBox.value, shots: Number(document.querySelector("#shots").value) })
        });
        let data = await response.json();
        if (!response.ok) throw new Error(data.error || "Video generation failed.");
        const jobUrl = `/api/status/${data.job_id}`;
        while (true) {
          await new Promise(resolve => setTimeout(resolve, 3000));
          data = await (await fetch(jobUrl)).json();
          if (data.state === "error") throw new Error(data.error);
          if (data.state === "done") break;
          statusBox.textContent = data.message;
        }
        const video = document.createElement("video");
        video.controls = true;
        video.src = data.video_url;
        const links = document.createElement("div");
        links.className = "links";
        const storyLink = document.createElement("a");
        storyLink.href = data.story_url;
        storyLink.textContent = "Read the generated story";
        storyLink.download = "";
        links.append(storyLink);
        result.append(video, links);
        statusBox.textContent = `Finished: ${data.title}`;
      } catch (error) {
        statusBox.textContent = error.message;
      } finally {
        button.disabled = false;
      }
    });
  </script>
</body>
</html>
"""


def _read_json(url: str, payload: dict[str, Any] | None = None, timeout: int = 20) -> dict[str, Any]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="GET" if payload is None else "POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            "Could not reach the local Ollama API at 127.0.0.1:11434. "
            "Start Ollama and try again."
        ) from exc
    if not isinstance(result, dict):
        raise RuntimeError("Ollama returned an unexpected response.")
    return result


def installed_models() -> list[str]:
    result = _read_json(f"{OLLAMA_URL}/api/tags")
    models = result.get("models", [])
    if not isinstance(models, list):
        raise RuntimeError("Ollama returned an invalid model list.")
    return [model["name"] for model in models if isinstance(model, dict) and isinstance(model.get("name"), str)]


def _required_text(data: dict[str, Any], key: str, max_length: int) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Story response is missing its {key}.")
    return value.strip()[:max_length]


def validate_story(raw: str, requested_title: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("The model did not return valid story JSON. Please try again.") from exc
    if not isinstance(data, dict):
        raise ValueError("The model returned an invalid story.")

    raw_characters = data.get("characters")
    if not isinstance(raw_characters, list) or not 1 <= len(raw_characters) <= 5:
        raise ValueError("The model must return between 1 and 5 named characters. Please try again.")
    characters = []
    for index, character in enumerate(raw_characters, start=1):
        if not isinstance(character, dict):
            raise ValueError(f"Character {index} is invalid.")
        characters.append(
            {
                "name": _required_text(character, "name", 80),
                "appearance": _required_text(character, "appearance", 500),
            }
        )

    raw_scenes = data.get("scenes")
    if not isinstance(raw_scenes, list) or not 3 <= len(raw_scenes) <= 12:
        raise ValueError("The model must return between 3 and 12 story scenes. Please try again.")

    scenes = []
    for index, scene in enumerate(raw_scenes, start=1):
        if not isinstance(scene, dict):
            raise ValueError(f"Scene {index} is invalid.")
        scenes.append(
            {
                "heading": _required_text(scene, "heading", 100),
                "visual": _required_text(scene, "visual", 500),
                "voiceover": _required_text(scene, "voiceover", 600),
            }
        )

    return {
        "title": requested_title,
        "logline": _required_text(data, "logline", 500),
        "characters": characters,
        "scenes": scenes,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def generate_story(title: str, model: str, language: str = "az", shots: int = DEFAULT_SHOTS) -> dict[str, Any]:
    name = LANGUAGES[language]["name"]
    text = {"type": "string"}
    schema = {
        "type": "object",
        "properties": {
            "logline": text,
            "characters": {
                "type": "array", "minItems": 1, "maxItems": 2,
                "items": {"type": "object", "properties": {"name": text, "appearance": text}, "required": ["name", "appearance"]},
            },
            "scenes": {
                "type": "array", "minItems": shots, "maxItems": shots,
                "items": {
                    "type": "object",
                    "properties": {"heading": text, "visual": text, "voiceover": text},
                    "required": ["heading", "visual", "voiceover"],
                },
            },
        },
        "required": ["logline", "characters", "scenes"],
    }
    prompt = f"""You are a film director. Write a live-action short film with the title: {title}

First work out what the title means in {name}; the story and every shot must clearly be about that subject.

Return JSON.
- characters: the main character first. "appearance" MUST be in English: age, gender, face, hair, exact clothing and colors.
- scenes: exactly {shots} consecutive shots of 5 seconds that continue one another like a real movie.
- "visual" MUST be in English, 30 to 50 words: what the character physically does with big, continuous movement (running, jumping, turning, grabbing, throwing), what else moves around them, the location, the light, and the camera movement (tracking shot, orbit, handheld follow, close-up). Say "the man" or "the woman", never the name. Never describe a still pose.
- "voiceover": one short natural sentence in correct {name} (do not mix in words from a related language), at most 10 words.
- "logline" and "heading" in {name}."""
    result = _read_json(
        f"{OLLAMA_URL}/api/generate",
        {
            "model": model,
            "prompt": prompt,
            "stream": False,
            "think": False,
            "format": schema,
            "keep_alive": 0,  # free the 4 GB GPU for the video model
            "options": {"temperature": 0.7, "num_ctx": 4096, "num_predict": 3000},
        },
        timeout=900,
    )
    response_text = result.get("response")
    if not isinstance(response_text, str) or not response_text.strip():
        raise RuntimeError("The local model returned no story text. Try another installed model.")
    return validate_story(response_text, title)


def build_video_workflow(
    story: dict[str, Any],
    scene: dict[str, str] | None,
    index: int,
    reference: str | None = None,
) -> dict[str, Any]:
    """Wan 2.1 VACE graph. Without a scene it renders one character portrait used as identity reference."""
    hero = story["characters"][0]["appearance"]
    style = "Photorealistic live-action movie, real human actor, 35mm film, natural skin texture, cinematic lighting. "
    if scene is None:
        prompt = f"{style}{hero}. Full body, facing the camera, standing, plain white studio background."
        width, height, length = CLIP_WIDTH, CLIP_HEIGHT, 1
    else:
        prompt = f"{style}{hero}. {scene['visual']} Fast, energetic, natural motion, moving camera."
        width, height, length = CLIP_WIDTH, CLIP_HEIGHT, CLIP_FRAMES
    negative = (
        "cartoon, anime, illustration, painting, 3d render, static, still image, frozen, slow motion, "
        "text, subtitles, watermark, logo, deformed, extra fingers, extra limbs, blurry, low quality"
    )
    digest = hashlib.sha256(story["title"].encode("utf-8")).digest()
    seed = int.from_bytes(digest[:4], "big")
    workflow: dict[str, Any] = {
        "unet": {"class_type": "UNETLoader", "inputs": {"unet_name": VIDEO_MODEL, "weight_dtype": "default"}},
        "lora": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["unet", 0], "lora_name": MOTION_LORA, "strength_model": LORA_STRENGTH}},
        "model": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["lora", 0], "shift": SHIFT}},
        "clip": {"class_type": "CLIPLoader", "inputs": {"clip_name": TEXT_ENCODER, "type": "wan", "device": "cpu"}},
        "positive": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["clip", 0]}},
        "negative": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["clip", 0]}},
        "vae": {"class_type": "VAELoader", "inputs": {"vae_name": VAE_MODEL}},
        "vace": {
            "class_type": "WanVaceToVideo",
            "inputs": {
                "positive": ["positive", 0], "negative": ["negative", 0], "vae": ["vae", 0],
                "width": width, "height": height, "length": length, "batch_size": 1, "strength": 1.0,
            },
        },
        "sample": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["model", 0], "positive": ["vace", 0], "negative": ["vace", 1], "latent_image": ["vace", 2],
                "seed": seed + index + 1, "steps": STEPS, "cfg": CFG,
                "sampler_name": "uni_pc", "scheduler": "simple", "denoise": 1.0,
            },
        },
        "trim": {"class_type": "TrimVideoLatent", "inputs": {"samples": ["sample", 0], "trim_amount": ["vace", 3]}},
        "decode": {
            "class_type": "VAEDecodeTiled",
            "inputs": {"samples": ["trim", 0], "vae": ["vae", 0], "tile_size": 256, "overlap": 64, "temporal_size": 32, "temporal_overlap": 8},
        },
        "save": {"class_type": "SaveImage", "inputs": {"images": ["decode", 0], "filename_prefix": f"story_studio_{seed}_{index + 1:02d}"}},
    }
    if reference:
        workflow["reference"] = {"class_type": "LoadImage", "inputs": {"image": reference}}
        workflow["vace"]["inputs"]["reference_image"] = ["reference", 0]
    return workflow


def _comfy_json(path: str, payload: dict[str, Any] | None = None, timeout: int = 20) -> dict[str, Any]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        f"{COMFY_URL}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="GET" if payload is None else "POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:2000]
        raise RuntimeError(f"ComfyUI rejected the video workflow: {detail or exc.reason}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            "Could not reach local ComfyUI at 127.0.0.1:8189. Run setup.ps1, then start with start.ps1."
        ) from exc
    if not isinstance(result, dict):
        raise RuntimeError("ComfyUI returned an unexpected response.")
    return result


def _generate_frames(workflow: dict[str, Any], label: str, folder: Path) -> list[Path]:
    response = _comfy_json("/prompt", {"prompt": workflow})
    if response.get("error"):
        raise RuntimeError(f"ComfyUI rejected the video workflow: {response['error']}")
    prompt_id = response.get("prompt_id")
    if not isinstance(prompt_id, str) or not prompt_id:
        raise RuntimeError(f"ComfyUI did not queue {label}.")

    deadline = datetime.now().timestamp() + 3600
    while datetime.now().timestamp() < deadline:
        # ComfyUI can stall its HTTP thread while loading a model, so allow a generous timeout.
        history = _comfy_json(f"/history/{urllib.parse.quote(prompt_id)}", timeout=300)
        candidate = history.get(prompt_id)
        if isinstance(candidate, dict):
            status = candidate.get("status", {})
            if isinstance(status, dict) and status.get("status_str") == "error":
                raise RuntimeError(f"ComfyUI failed to generate {label}: {status.get('messages', [])}"[:2000])
            saved = (candidate.get("outputs") or {}).get("save", {}).get("images", [])
            if saved:
                folder.mkdir(parents=True, exist_ok=True)
                frames = []
                for number, info in enumerate(saved):
                    query = urllib.parse.urlencode(
                        {key: info.get(key, "") for key in ("filename", "subfolder", "type")}
                    )
                    frame = folder / f"{number:04d}.png"
                    try:
                        with urllib.request.urlopen(f"{COMFY_URL}/view?{query}", timeout=120) as image_response:
                            frame.write_bytes(image_response.read())
                    except (urllib.error.URLError, TimeoutError) as exc:
                        raise RuntimeError(f"Could not download the frames of {label}.") from exc
                    frames.append(frame)
                return frames
        threading.Event().wait(2)
    raise RuntimeError(f"ComfyUI did not finish {label} within 60 minutes.")


def _upload_reference(image: Path, name: str) -> str:
    import requests

    with image.open("rb") as handle:
        response = requests.post(
            f"{COMFY_URL}/upload/image",
            files={"image": (name, handle, "image/png")},
            data={"overwrite": "true"},
            timeout=300,
        )
    response.raise_for_status()
    return response.json()["name"]


def synthesize_voice(text: str, wav_path: Path, text_path: Path, language: str = "az") -> None:
    text_path.write_text(text, encoding="utf-8")
    voice = LANGUAGES[language]["tts"]
    if voice:
        model_dir = ROOT / "tts_models" / voice
        if not (model_dir / "model.safetensors").is_file():
            raise RuntimeError(f"The offline voice model is missing: {model_dir}. Run setup.ps1.")
        command = [str(ROOT / "ComfyUI" / ".venv" / "Scripts" / "python.exe"), str(ROOT / "tts.py"), str(model_dir), str(text_path), str(wav_path)]
    else:
        ps_quote = lambda value: "'" + str(value).replace("'", "''") + "'"
        command = [
            "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
            "$ErrorActionPreference='Stop'; Add-Type -AssemblyName System.Speech; "
            "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$s.SetOutputToWaveFile({ps_quote(wav_path)}); "
            f"$s.Speak([System.IO.File]::ReadAllText({ps_quote(text_path)})); $s.Dispose()",
        ]
    result = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=300, check=False)
    if result.returncode != 0 or not wav_path.is_file():
        raise RuntimeError(f"Offline narration failed: {result.stderr.strip()[-1500:]}")


def _wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as audio:
        return audio.getnframes() / audio.getframerate()


def _run_ffmpeg(arguments: list[str], label: str) -> None:
    ffmpeg = shutil_which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg was not found. Run setup.ps1 again after installing it.")
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *arguments]
    result = subprocess.run(command, capture_output=True, text=True, errors="replace", check=False)
    if result.returncode != 0:
        raise RuntimeError(f"FFmpeg could not {label}: {result.stderr[-1500:]}")


def _concat_quote(path: Path) -> str:
    return str(path.resolve()).replace("\\", "/").replace("'", "'\\''")


def encode_shot(frames: Path, voice: Path, clip: Path) -> None:
    """Turn generated frames into a smooth 720p clip whose narration starts and ends with it."""
    motion = len(list(frames.glob("*.png"))) / CLIP_FPS
    # If narration is longer than the footage, stretch the footage instead of freezing it.
    duration = max(motion, _wav_duration(voice) + 0.4)
    video_filter = (
        f"setpts={duration / motion:.4f}*PTS,"
        f"minterpolate=fps={FPS}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1,"
        f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={WIDTH}:{HEIGHT},unsharp=5:5:0.6,format=yuv420p"
    )
    _run_ffmpeg(
        [
            "-framerate", str(CLIP_FPS), "-i", str(frames / "%04d.png"), "-i", str(voice),
            "-vf", video_filter, "-af", "aresample=48000,apad", "-t", f"{duration:.3f}",
            "-c:v", "libx264", "-preset", "medium", "-crf", "18",
            "-c:a", "aac", "-b:a", "192k", "-ac", "2", str(clip),
        ],
        "encode a shot",
    )


def render_video(story: dict[str, Any], project_dir: Path, language: str = "az", progress: Any = print) -> Path:
    total = len(story["scenes"])
    with tempfile.TemporaryDirectory(prefix="story-render-") as temp_name:
        temp = Path(temp_name)
        # Narration first: it is quick, so a missing voice fails before hours of video work.
        voices = []
        for index, scene in enumerate(story["scenes"]):
            voice = temp / f"voice-{index:02d}.wav"
            progress(f"Recording narration {index + 1}/{total}...")
            synthesize_voice(scene["voiceover"], voice, temp / f"voice-{index:02d}.txt", language)
            voices.append(voice)

        progress("Creating the main character...")
        portrait = _generate_frames(build_video_workflow(story, None, -1), "the character", project_dir / "character")[0]
        reference = _upload_reference(portrait, f"{project_dir.name}.png")

        clips = []
        for index, scene in enumerate(story["scenes"]):
            progress(f"Filming shot {index + 1}/{total} (several minutes per shot)...")
            frames = project_dir / f"shot-{index + 1:02d}"
            _generate_frames(build_video_workflow(story, scene, index, reference), f"shot {index + 1}", frames)
            clip = project_dir / f"shot-{index + 1:02d}.mp4"
            encode_shot(frames, voices[index], clip)
            clips.append(clip)

        progress("Assembling the film...")
        concat_path = temp / "clips.txt"
        concat_path.write_text("".join(f"file '{_concat_quote(clip)}'\n" for clip in clips), encoding="utf-8")
        video_path = project_dir / "video.mp4"
        _run_ffmpeg(
            ["-f", "concat", "-safe", "0", "-i", str(concat_path), "-c", "copy", "-movflags", "+faststart", str(video_path)],
            "assemble the final video",
        )
        return video_path


def shutil_which(command: str) -> str | None:
    import shutil

    return shutil.which(command)


def write_story_files(story: dict[str, Any], project_dir: Path) -> None:
    (project_dir / "story.json").write_text(
        json.dumps(story, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    lines = [f"# {story['title']}", "", story["logline"], "", "## Characters", ""]
    for character in story["characters"]:
        lines.extend([f"- **{character['name']}:** {character['appearance']}"])
    lines.append("")
    for index, scene in enumerate(story["scenes"], start=1):
        lines.extend(
            [
                f"## Scene {index}: {scene['heading']}",
                "",
                f"**Visual:** {scene['visual']}",
                "",
                f"**Narration:** {scene['voiceover']}",
                "",
            ]
        )
    (project_dir / "story.md").write_text("\n".join(lines), encoding="utf-8")


def create_project(
    title: str, model: str, language: str = "az", shots: int = DEFAULT_SHOTS, progress: Any = print
) -> tuple[str, dict[str, Any]]:
    """The caller must hold GENERATION_LOCK."""
    require_video_generator()
    if model not in installed_models():
        raise RuntimeError(f"Model '{model}' is not installed in Ollama.")
    progress("Writing the script with Ollama...")
    story = generate_story(title, model, language, shots)
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48] or "story"
    project_id = f"{slug}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    project_dir = OUTPUT_DIR / project_id
    project_dir.mkdir(parents=True, exist_ok=False)
    write_story_files(story, project_dir)
    render_video(story, project_dir, language, progress)
    return project_id, story


def run_job(job_id: str, title: str, model: str, language: str, shots: int) -> None:
    job = JOBS[job_id]
    try:
        project_id, story = create_project(title, model, language, shots, lambda message: job.update(message=message))
        job.update(
            state="done",
            title=story["title"],
            video_url=f"/files/{project_id}/video.mp4",
            story_url=f"/files/{project_id}/story.md",
        )
    except Exception as exc:  # the page must always learn why a job stopped
        job.update(state="error", error=str(exc))
        print(f"Job failed: {exc}")
    finally:
        GENERATION_LOCK.release()


def missing_model_files() -> list[Path]:
    models = ROOT / "ComfyUI" / "models"
    return [models / folder / name for folder, name in MODEL_FILES if not (models / folder / name).is_file()]


def check_setup() -> int:
    print(f"Python: {sys.version.split()[0]}")
    print(f"FFmpeg: {shutil_which('ffmpeg') or 'MISSING'}")
    print(f"Output directory: {OUTPUT_DIR}")
    try:
        models = installed_models()
    except RuntimeError as exc:
        print(f"Ollama: ERROR - {exc}")
        return 1
    print("Ollama: connected at 127.0.0.1:11434")
    print("Models: " + (", ".join(models) if models else "none"))
    if DEFAULT_MODEL not in models:
        print(f"Required default model missing: {DEFAULT_MODEL}")
        return 1
    if not shutil_which("ffmpeg"):
        return 1
    for path in missing_model_files():
        print(f"Video model missing: {path}")
    if missing_model_files():
        return 1
    try:
        stats = _comfy_json("/system_stats")
    except RuntimeError as exc:
        print(f"ComfyUI: ERROR - {exc}")
        return 1
    devices = stats.get("devices", [])
    cuda_devices = [
        device
        for device in devices
        if isinstance(device, dict)
        and device.get("type") == "cuda"
        and isinstance(device.get("vram_total"), (int, float))
        and device["vram_total"] > 0
    ]
    if not cuda_devices:
        print("ComfyUI is running, but it does not report an available CUDA GPU.")
        return 1
    print(f"ComfyUI: connected; CUDA device {cuda_devices[0].get('name', 'NVIDIA GPU')}")
    print(f"Video model: {VIDEO_MODEL}")
    return 0


def require_video_generator() -> None:
    if missing_model_files():
        raise RuntimeError(f"Video model files are missing: {missing_model_files()}. Run setup.ps1 first.")
    stats = _comfy_json("/system_stats")
    devices = stats.get("devices", [])
    if not any(
        isinstance(device, dict)
        and device.get("type") == "cuda"
        and isinstance(device.get("vram_total"), (int, float))
        and device["vram_total"] > 0
        for device in devices
    ):
        raise RuntimeError("ComfyUI is online but has no usable CUDA GPU. Check the NVIDIA driver and ComfyUI setup.")


class StudioHandler(BaseHTTPRequestHandler):
    server_version = "LocalStoryStudio/1.0"

    def _send_json(self, status: int, data: dict[str, Any]) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/":
            body = HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; media-src 'self'")
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/api/models":
            try:
                self._send_json(200, {"models": installed_models()})
            except RuntimeError as exc:
                self._send_json(503, {"error": str(exc), "models": []})
            return
        if self.path.startswith("/api/status/"):
            job = JOBS.get(self.path.rsplit("/", 1)[1])
            if job:
                self._send_json(200, job)
            else:
                self._send_json(404, {"state": "error", "error": "Unknown job."})
            return
        match = re.fullmatch(r"/files/([a-z0-9-]+)/((?:video\.mp4)|(?:story\.md))", self.path)
        if match:
            file_path = OUTPUT_DIR / match.group(1) / match.group(2)
            if file_path.is_file():
                body = file_path.read_bytes()
                content_type = "video/mp4" if file_path.suffix == ".mp4" else "text/markdown; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)
                return
        self.send_error(404)

    def do_POST(self) -> None:
        if self.path != "/api/generate":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_REQUEST_BYTES:
                self._send_json(400, {"error": "Request must contain a title and be under 16 KB."})
                return
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("Request body must be a JSON object.")
            title = data.get("title")
            model = data.get("model", DEFAULT_MODEL)
            language = data.get("language", "az")
            if not isinstance(title, str) or not title.strip() or len(title.strip()) > 160:
                raise ValueError("Enter a story title between 1 and 160 characters.")
            if not isinstance(model, str) or len(model) > 160:
                raise ValueError("Select an installed local model.")
            if not isinstance(language, str) or language not in LANGUAGES:
                language = "az"
            shots = data.get("shots", DEFAULT_SHOTS)
            if not isinstance(shots, int) or not 3 <= shots <= 12:
                raise ValueError("Choose between 3 and 12 shots.")
            if not GENERATION_LOCK.acquire(blocking=False):
                raise RuntimeError("A video is already being created. Please wait until it finishes.")
            job_id = uuid.uuid4().hex
            JOBS[job_id] = {"state": "running", "message": "Starting..."}
            threading.Thread(target=run_job, args=(job_id, title.strip(), model, language, shots), daemon=True).start()
            self._send_json(202, {"job_id": job_id})
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
        except RuntimeError as exc:
            self._send_json(503, {"error": str(exc)})
        except (urllib.error.URLError, OSError) as exc:
            self._send_json(500, {"error": f"Local video generation failed: {exc}"})

    def log_message(self, format_string: str, *args: Any) -> None:
        print(f"[{self.log_date_time_string()}] {format_string % args}")


def main() -> int:
    if "--check" in sys.argv:
        return check_setup()
    OUTPUT_DIR.mkdir(exist_ok=True)
    server = ThreadingHTTPServer((HOST, PORT), StudioHandler)
    print(f"Local Story Studio is running at http://{HOST}:{PORT}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Local Story Studio.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

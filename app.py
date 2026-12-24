from __future__ import annotations

import hashlib
import http.client
import json
import re
import shutil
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
from pathlib import Path
from typing import Any

from studio.common import slugify
from studio.gpu import gpu_turn


ROOT = Path(__file__).resolve().parent
OUTPUT_DIR = ROOT / "output"
OLLAMA_URL = "http://127.0.0.1:11434"
COMFY_URL = "http://127.0.0.1:8189"
VIDEO_MODEL = "wan2.1_vace_1.3B_fp16.safetensors"
TEXT_ENCODER = "umt5_xxl_fp8_e4m3fn_scaled.safetensors"
VAE_MODEL = "wan_2.1_vae.safetensors"
MOTION_LORA = "Wan21_CausVid_bidirect2_T2V_1_3B_lora_rank32.safetensors"
VACE_NODE = "StudioWanVace"  # comfy_nodes/studio_fast.py, installed by start.ps1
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
STEPS = 4  # CausVid is a distilled LoRA: 4 steps at full strength
CFG = 1.0
LORA_STRENGTH = 1.0
SHIFT = 8.0
DEFAULT_SHOTS = 6
QUALITY = {
    "draft": {"width": 576, "height": 320, "frames": 49},  # about 3x faster
    "fast": {"width": 640, "height": 368, "frames": CLIP_FRAMES},  # about 2x faster, same length
    "standard": {"width": CLIP_WIDTH, "height": CLIP_HEIGHT, "frames": CLIP_FRAMES},
}
FPS = 32

LANGUAGES = {
    "az": {"name": "Azerbaijani", "tts": "azj-script_latin"},
    "tr": {"name": "Turkish", "tts": "tur"},
    "en": {"name": "English", "tts": None},
    "ru": {"name": "Russian", "tts": "rus"},
    "fr": {"name": "French", "tts": "fra"},
}

def _request_json(url: str, payload: dict[str, Any] | None, timeout: int, service: str, hint: str) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=None if payload is None else json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="GET" if payload is None else "POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:  # the service is up, but refused: its own explanation matters
        detail = exc.read().decode("utf-8", errors="replace")[:2000]
        raise RuntimeError(f"{service} rejected the request: {detail or exc.reason}") from exc
    except (OSError, http.client.HTTPException, ValueError) as exc:  # URLError and timeouts are OSErrors
        raise RuntimeError(f"Could not reach {service}. {hint}") from exc
    if not isinstance(result, dict):
        raise RuntimeError(f"{service} returned an unexpected response.")
    return result


def _read_json(url: str, payload: dict[str, Any] | None = None, timeout: int = 20) -> dict[str, Any]:
    return _request_json(url, payload, timeout, "Ollama at 127.0.0.1:11434", "Start Ollama and try again.")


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
    quality: str = "standard",
    lora: tuple[str, float] | None = None,
    vertical: bool = False,
) -> dict[str, Any]:
    """Wan 2.1 VACE graph. Without a scene it renders one character portrait used as identity reference."""
    hero = story["characters"][0]["appearance"]
    style = "Photorealistic live-action movie, real human actor, 35mm film, natural skin texture, cinematic lighting. "
    size = QUALITY[quality]
    width, height, length = size["width"], size["height"], size["frames"]
    if vertical:
        width, height = height, width
    if scene is None:
        prompt = f"{style}{hero}. Full body, facing the camera, standing, plain white studio background."
        length = 1
    else:
        prompt = f"{style}{hero}. {scene['visual']} Fast, energetic, natural motion, moving camera."
    prompt = scene.get("prompt", prompt) if scene else prompt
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
        "clip": {"class_type": "StudioTextEncoder", "inputs": {"clip_name": TEXT_ENCODER}},
        "positive": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["clip", 0]}},
        # At CFG 1.0 the sampler never uses the negative prompt, so do not spend ~17 s encoding it.
        "negative": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["positive", 0]}} if CFG == 1.0
        else {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["clip", 0]}},
        "vae": {"class_type": "VAELoader", "inputs": {"vae_name": VAE_MODEL}},
        "vace": {
            "class_type": VACE_NODE,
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
            "inputs": {"samples": ["trim", 0], "vae": ["vae", 0], "tile_size": 384, "overlap": 64, "temporal_size": 4096, "temporal_overlap": 8},
        },
        "save": {"class_type": "SaveImage", "inputs": {"images": ["decode", 0], "filename_prefix": f"story_studio_{seed}_{index + 1:02d}"}},
    }
    if reference:
        workflow["reference"] = {"class_type": "LoadImage", "inputs": {"image": reference}}
        workflow["vace"]["inputs"]["reference_image"] = ["reference", 0]
    if lora:
        workflow["trained"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["lora", 0], "lora_name": lora[0], "strength_model": lora[1]}}
        workflow["model"]["inputs"]["model"] = ["trained", 0]
    return workflow


def _comfy_json(path: str, payload: dict[str, Any] | None = None, timeout: int = 20) -> dict[str, Any]:
    return _request_json(
        f"{COMFY_URL}{path}", payload, timeout, "ComfyUI at 127.0.0.1:8189", "Run setup.ps1, then start with start.ps1."
    )


def split_workflow(workflow: dict[str, Any], latent_file: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """One prompt that samples and one that decodes, so the video model can leave the GPU in between."""
    sampling = {name: node for name, node in workflow.items() if name not in ("decode", "save")}
    sampling["latent"] = {"class_type": "SaveLatent", "inputs": {"samples": workflow["decode"]["inputs"]["samples"], "filename_prefix": "latents/studio"}}
    decoding = {
        "vae": workflow["vae"],
        "load": {"class_type": "LoadLatent", "inputs": {"latent": latent_file}},
        "decode": {**workflow["decode"], "inputs": {**workflow["decode"]["inputs"], "samples": ["load", 0]}},
        "save": workflow["save"],
    }
    return sampling, decoding


def _run_prompt(workflow: dict[str, Any], label: str, node: str, key: str) -> list[dict[str, str]]:
    """Queue one ComfyUI prompt and return the files that `node` saved."""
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
            saved = (candidate.get("outputs") or {}).get(node, {}).get(key, [])
            if saved:
                return saved
            if isinstance(status, dict) and status.get("completed"):
                raise RuntimeError(f"ComfyUI finished {label} without saving any files.")
        threading.Event().wait(2)
    raise RuntimeError(f"ComfyUI did not finish {label} within 60 minutes.")


def _free_comfy_memory() -> None:
    request = urllib.request.Request(
        f"{COMFY_URL}/free",
        data=json.dumps({"unload_models": True, "free_memory": True}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        urllib.request.urlopen(request, timeout=60).close()  # replies with an empty body
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError("Could not ask ComfyUI to free the GPU before decoding.") from exc
    threading.Event().wait(3)


def _generate_frames(workflow: dict[str, Any], label: str, folder: Path) -> list[Path]:
    # Sampling, /free and decoding stay in one turn, so /free never hits another job's render.
    with gpu_turn():
        return _render_frames(workflow, label, folder)


def _render_frames(workflow: dict[str, Any], label: str, folder: Path) -> list[Path]:
    latent_name = f"studio_{uuid.uuid4().hex}.latent"
    sampling, decoding = split_workflow(workflow, latent_name)
    info = _run_prompt(sampling, label, "latent", "latents")[0]
    saved_latent = ROOT / "ComfyUI" / "output" / info.get("subfolder", "") / info["filename"]
    loaded_latent = ROOT / "ComfyUI" / "input" / latent_name
    try:
        shutil.copyfile(saved_latent, loaded_latent)
        _free_comfy_memory()
        images = _run_prompt(decoding, label, "save", "images")
    finally:
        saved_latent.unlink(missing_ok=True)
        loaded_latent.unlink(missing_ok=True)

    folder.mkdir(parents=True, exist_ok=True)
    frames = []
    for number, info in enumerate(images):
        query = urllib.parse.urlencode({key: info.get(key, "") for key in ("filename", "subfolder", "type")})
        frame = folder / f"{number:04d}.png"
        try:
            with urllib.request.urlopen(f"{COMFY_URL}/view?{query}", timeout=120) as image_response:
                frame.write_bytes(image_response.read())
        except (urllib.error.URLError, TimeoutError) as exc:
            raise RuntimeError(f"Could not download the frames of {label}.") from exc
        frames.append(frame)
    # The project folder has its own copy now; without this ComfyUI/output grows with every shot.
    for info in images:
        if info.get("type") == "output":
            (ROOT / "ComfyUI" / "output" / info.get("subfolder", "") / info["filename"]).unlink(missing_ok=True)
    return frames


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


def synthesize_voice(
    text: str, wav_path: Path, text_path: Path, language: str = "az", voice_dir: Path | None = None, seed: int = 0
) -> None:
    text_path.write_text(text, encoding="utf-8")
    voice = LANGUAGES[language]["tts"]
    if voice_dir or voice:
        model_dir = voice_dir or ROOT / "tts_models" / voice
        if not (model_dir / "model.safetensors").is_file():
            raise RuntimeError(f"The offline voice model is missing: {model_dir}. Run setup.ps1.")
        command = [str(ROOT / "ComfyUI" / ".venv" / "Scripts" / "python.exe"), str(ROOT / "tts.py"), str(model_dir), str(text_path), str(wav_path), str(seed)]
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
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg was not found. Run setup.ps1 again after installing it.")
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *arguments]
    result = subprocess.run(command, capture_output=True, text=True, errors="replace", check=False)
    if result.returncode != 0:
        raise RuntimeError(f"FFmpeg could not {label}: {result.stderr[-1500:]}")


def _concat_quote(path: Path) -> str:
    return str(path.resolve()).replace("\\", "/").replace("'", "'\\''")


def draw_caption(text: str, target: Path, width: int, height: int) -> None:
    """A transparent picture with the narration, placed above the area that TikTok covers with its own text."""
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(image)
    size = min(width, height) // 15
    try:
        font = ImageFont.truetype("segoeuib.ttf", size)
    except OSError:
        font = ImageFont.load_default(size)
    lines = [""]
    for word in text.split():
        longer = f"{lines[-1]} {word}".strip()
        if lines[-1] and draw.textlength(longer, font=font) > width * 0.8:
            lines.append(word)
        else:
            lines[-1] = longer
    draw.multiline_text((width // 2, int(height * (0.7 if height > width else 0.92))), "\n".join(lines), font=font, anchor="md",
                        align="center", fill="white", stroke_width=max(size // 12, 2), stroke_fill="black")
    image.save(target)


def encode_shot(frames: Path, voice: Path, clip: Path, vertical: bool = False, caption: Path | None = None) -> None:
    """Turn generated frames into a smooth 720p clip whose narration starts and ends with it."""
    width, height = (HEIGHT, WIDTH) if vertical else (WIDTH, HEIGHT)
    motion = len(list(frames.glob("*.png"))) / CLIP_FPS
    # If narration is longer than the footage, stretch the footage instead of freezing it.
    duration = max(motion, _wav_duration(voice) + 0.4)
    video_filter = (
        f"[0:v]setpts={duration / motion:.4f}*PTS,"
        f"minterpolate=fps={FPS}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1,"
        f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={width}:{height},unsharp=5:5:0.6"
        + ("[film];[film][2:v]overlay=0:0,format=yuv420p[out]" if caption else ",format=yuv420p[out]")
    )
    _run_ffmpeg(
        [
            "-framerate", str(CLIP_FPS), "-i", str(frames / "%04d.png"), "-i", str(voice),
            *(["-i", str(caption)] if caption else []),
            "-filter_complex", video_filter, "-map", "[out]", "-map", "1:a", "-af", "aresample=48000,apad", "-t", f"{duration:.3f}",
            "-c:v", "libx264", "-preset", "medium", "-crf", "18",
            "-c:a", "aac", "-b:a", "192k", "-ac", "2", str(clip),
        ],
        "encode a shot",
    )


def render_video(
    story: dict[str, Any], project_dir: Path, language: str = "az", progress: Any = print,
    quality: str = "standard", voice_dir: Path | None = None, lora: tuple[str, float] | None = None,
    trigger: str = "", vertical: bool = False, captions: bool = False,
) -> Path:
    total = len(story["scenes"])
    with tempfile.TemporaryDirectory(prefix="story-render-") as temp_name:
        temp = Path(temp_name)
        # Narration first: it is quick, so a missing voice fails before hours of video work.
        voices = []
        for index, scene in enumerate(story["scenes"]):
            voice = temp / f"voice-{index:02d}.wav"
            progress(f"Recording narration {index + 1}/{total}...")
            synthesize_voice(scene["voiceover"], voice, temp / f"voice-{index:02d}.txt", language, voice_dir)
            voices.append(voice)

        progress("Creating the main character...")
        portrait = _generate_frames(build_video_workflow(story, None, -1, quality=quality, lora=lora, vertical=vertical), "the character", project_dir / "character")[0]
        reference = _upload_reference(portrait, f"{project_dir.name}.png")

        clips = []
        for index, scene in enumerate(story["scenes"]):
            progress(f"Filming shot {index + 1}/{total} (several minutes per shot)...")
            frames = project_dir / f"shot-{index + 1:02d}"
            _generate_frames(build_video_workflow(story, {**scene, "visual": f"{trigger} {scene['visual']}".strip()}, index, reference, quality, lora, vertical), f"shot {index + 1}", frames)
            clip = project_dir / f"shot-{index + 1:02d}.mp4"
            caption = temp / f"caption-{index:02d}.png" if captions else None
            if caption:
                draw_caption(scene["voiceover"], caption, *((HEIGHT, WIDTH) if vertical else (WIDTH, HEIGHT)))
            encode_shot(frames, voices[index], clip, vertical, caption)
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
    title: str, model: str, language: str = "az", shots: int = DEFAULT_SHOTS, progress: Any = print, **options: Any
) -> tuple[str, dict[str, Any]]:
    require_video_generator()
    if model not in installed_models():
        raise RuntimeError(f"Model '{model}' is not installed in Ollama.")
    progress("Writing the script with Ollama...")
    with gpu_turn():
        for attempt in range(3):  # small models sometimes return an incomplete script
            try:
                story = generate_story(title, model, language, shots)
                break
            except ValueError:
                if attempt == 2:
                    raise
                progress("The script was incomplete; writing it again...")
    project_id = f"{slugify(title, 'story')}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    project_dir = OUTPUT_DIR / project_id
    project_dir.mkdir(parents=True, exist_ok=False)
    write_story_files(story, project_dir)
    render_video(story, project_dir, language, progress, **options)
    return project_id, story


def missing_model_files() -> list[Path]:
    models = ROOT / "ComfyUI" / "models"
    return [models / folder / name for folder, name in MODEL_FILES if not (models / folder / name).is_file()]


def check_setup() -> int:
    print(f"Python: {sys.version.split()[0]}")
    print(f"FFmpeg: {shutil.which('ffmpeg') or 'MISSING'}")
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
    if not shutil.which("ffmpeg"):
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
    if VACE_NODE not in _comfy_json(f"/object_info/{VACE_NODE}"):
        raise RuntimeError(f"ComfyUI was started without the studio's {VACE_NODE} node. Close ComfyUI, then run start.ps1.")


def main() -> int:
    if "--check" in sys.argv:
        return check_setup()
    from studio.server import serve

    return serve(HOST, PORT)


if __name__ == "__main__":
    raise SystemExit(main())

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
import wave
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from PIL import Image


ROOT = Path(__file__).resolve().parent
OUTPUT_DIR = ROOT / "output"
OLLAMA_URL = "http://127.0.0.1:11434"
COMFY_URL = "http://127.0.0.1:8189"
VOICEVOX_URL = "http://127.0.0.1:50021"
CHECKPOINT = "v1-5-pruned-emaonly-fp16.safetensors"
HOST = "127.0.0.1"
PORT = 8765
DEFAULT_MODEL = "qwen3.5:4b"
WIDTH = 1280
HEIGHT = 720
IMAGE_WIDTH = 640
IMAGE_HEIGHT = 384
FPS = 24
MAX_REQUEST_BYTES = 16_384
GENERATION_LOCK = threading.Lock()

LANGUAGES = {
    "en": {"name": "English", "voicevox_id": 2, "voicevox_speed": 1.0, "win_culture": "en-US"},
    "az": {"name": "Azerbaijani", "voicevox_id": 2, "voicevox_speed": 0.95, "win_culture": "az-AZ"},
    "tr": {"name": "Turkish", "voicevox_id": 2, "voicevox_speed": 0.95, "win_culture": "tr-TR"},
    "ru": {"name": "Russian", "voicevox_id": 2, "voicevox_speed": 0.95, "win_culture": "ru-RU"},
    "fr": {"name": "French", "voicevox_id": 2, "voicevox_speed": 0.95, "win_culture": "fr-FR"},
}

LANGUAGE_PROMPTS = {
    "en": "Create a concise, emotionally engaging short-film storyboard for the title",
    "az": "Başlıq üçün qısa, emosional cəlbedici bir qısa-film storyboard-u yaradın",
    "tr": "Başlık için özlü, duygusal olarak ilgi çekici bir kısa film storyboard'u oluşturun",
    "ru": "Создайте лаконичный, эмоционально привлекательный раскадровку короткого фильма для названия",
    "fr": "Créez un scénario court-métrage concis et émotionnellement captivant pour le titre",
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
  <p>Enter a title. The local language model creates a five-scene story and character descriptions. Local AI image generation illustrates each scene, then the app adds cinematic camera movement and spoken narration.</p>
  <section class="panel">
    <form id="form">
      <label for="title">Story title</label>
      <input id="title" name="title" maxlength="160" required placeholder="The Last Train at Dawn">
      <label for="language">Language</label>
      <select id="language" name="language">
        <option value="en">English</option>
        <option value="az">Azerbaijani (Azərbaycanca)</option>
        <option value="tr">Turkish (Türkçe)</option>
        <option value="ru">Russian (Русский)</option>
        <option value="fr">French (Français)</option>
      </select>
      <label for="model">Local Ollama model</label>
      <select id="model" name="model"><option value="qwen3.5:4b">qwen3.5:4b</option></select>
      <button id="submit" type="submit">Create my video</button>
    </form>
    <div id="status" role="status"></div>
    <div id="result"></div>
  </section>
  <p class="note">Everything runs locally. The video contains character artwork and spoken narration only: no title cards, subtitles, captions, lyrics, or music. These are illustrated scenes with camera movement, not fully animated character footage.</p>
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
        if (data.models.includes("qwen3.5:4b")) modelBox.value = "qwen3.5:4b";
      }
    }).catch(() => {});

    form.addEventListener("submit", async event => {
      event.preventDefault();
      button.disabled = true;
      result.replaceChildren();
      statusBox.textContent = "Writing the story, generating character artwork, and recording narration. On this GPU, each scene image may take several minutes.";
      try {
        const response = await fetch("/api/generate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ title: document.querySelector("#title").value, model: modelBox.value, language: languageBox.value })
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || "Video generation failed.");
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
    if not isinstance(raw_scenes, list) or not 3 <= len(raw_scenes) <= 7:
        raise ValueError("The model must return between 3 and 7 story scenes. Please try again.")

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


def generate_characters(title: str, model: str, language: str = "en") -> list[dict[str, Any]]:
    """Generate only characters for the story."""
    lang_prefix = LANGUAGE_PROMPTS.get(language, LANGUAGE_PROMPTS["en"])
    prompt = f"""{lang_prefix}: {title}

FIRST, generate ONLY the characters needed. Return ONLY valid JSON with this exact shape:
{{
  "characters": [
    {{"name": "character name", "appearance": "distinctive, repeatable physical appearance, clothing, hair, and age"}}
  ]
}}

Create between 1 and 3 main characters for this story. Make appearances very distinctive and memorable so they will be consistent across all scenes. Write everything in {LANGUAGES.get(language, {}).get("name", "English")}."""

    result = _read_json(
        f"{OLLAMA_URL}/api/generate",
        {
            "model": model,
            "prompt": prompt,
            "stream": False,
            "think": False,
            "format": "json",
            "options": {"temperature": 0.7, "num_ctx": 2048, "num_predict": 800},
        },
        timeout=300,
    )
    response_text = result.get("response")
    if not isinstance(response_text, str) or not response_text.strip():
        raise RuntimeError("The local model returned no character text. Try another installed model.")

    text = response_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("The model did not return valid character JSON.") from exc

    if not isinstance(data, dict):
        raise ValueError("The model returned invalid character data.")

    raw_characters = data.get("characters")
    if not isinstance(raw_characters, list) or not 1 <= len(raw_characters) <= 3:
        raise ValueError("The model must return between 1 and 3 characters.")

    characters = []
    for index, character in enumerate(raw_characters, start=1):
        if not isinstance(character, dict):
            raise ValueError(f"Character {index} is invalid.")
        characters.append({
            "name": _required_text(character, "name", 80),
            "appearance": _required_text(character, "appearance", 500),
        })

    return characters


def generate_story(title: str, model: str, language: str = "en") -> dict[str, Any]:
    # First generate characters
    characters = generate_characters(title, model, language)

    # Then generate scenes using those characters
    lang_prefix = LANGUAGE_PROMPTS.get(language, LANGUAGE_PROMPTS["en"])
    character_descriptions = "; ".join(
        f"{character['name']}: {character['appearance']}" for character in characters
    )
    prompt = f"""{lang_prefix}: {title}

You MUST use these exact characters in every scene:
{character_descriptions}

Return ONLY valid JSON with this exact shape:
{{
  "logline": "one sentence",
  "scenes": [
    {{"heading": "short scene heading", "visual": "one clear cinematic image with the named character(s) visibly acting", "voiceover": "15 to 25 spoken words narrating this scene"}}
  ]
}}

Write exactly 5 scenes. Keep the plot complete and coherent. Do not include markdown or extra keys. Write everything in {LANGUAGES.get(language, {}).get("name", "English")}."""

    result = _read_json(
        f"{OLLAMA_URL}/api/generate",
        {
            "model": model,
            "prompt": prompt,
            "stream": False,
            "think": False,
            "format": "json",
            "options": {"temperature": 0.7, "num_ctx": 4096, "num_predict": 2000},
        },
        timeout=600,
    )
    response_text = result.get("response")
    if not isinstance(response_text, str) or not response_text.strip():
        raise RuntimeError("The local model returned no story text. Try another installed model.")

    text = response_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("The model did not return valid story JSON. Please try again.") from exc

    if not isinstance(data, dict):
        raise ValueError("The model returned an invalid story.")

    raw_scenes = data.get("scenes")
    if not isinstance(raw_scenes, list) or not 3 <= len(raw_scenes) <= 7:
        raise ValueError("The model must return between 3 and 7 story scenes. Please try again.")

    scenes = []
    for index, scene in enumerate(raw_scenes, start=1):
        if not isinstance(scene, dict):
            raise ValueError(f"Scene {index} is invalid.")
        scenes.append({
            "heading": _required_text(scene, "heading", 100),
            "visual": _required_text(scene, "visual", 500),
            "voiceover": _required_text(scene, "voiceover", 600),
        })

    return {
        "title": title,
        "logline": _required_text(data, "logline", 500),
        "characters": characters,
        "scenes": scenes,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    result = _read_json(
        f"{OLLAMA_URL}/api/generate",
        {
            "model": model,
            "prompt": prompt,
            "stream": False,
            "think": False,
            "format": "json",
            "options": {"temperature": 0.7, "num_ctx": 4096, "num_predict": 2200},
        },
        timeout=600,
    )
    response_text = result.get("response")
    if not isinstance(response_text, str) or not response_text.strip():
        raise RuntimeError("The local model returned no story text. Try another installed model.")
    return validate_story(response_text, title)


def build_image_workflow(story: dict[str, Any], scene: dict[str, str], index: int) -> dict[str, Any]:
    character_descriptions = "; ".join(
        f"{character['name']}: {character['appearance']}" for character in story["characters"]
    )
    prompt = (
        "Cinematic hand-painted storybook illustration, widescreen composition. "
        f"Show the same recurring characters: {character_descriptions}. "
        f"Scene action and setting: {scene['visual']}. "
        "Expressive faces and natural pose, clear foreground and background, rich cinematic lighting, "
        "coherent professional animated-film concept art. "
        "No text, no writing, no letters, no subtitles, no captions, no logo, no watermark."
    )
    negative = (
        "text, subtitles, captions, words, letters, typography, logo, watermark, lyrics, "
        "multiple panels, storyboard layout, contact sheet, duplicate characters, extra limbs, "
        "deformed hands, blurry, low quality"
    )
    seed = int.from_bytes(hashlib.sha256(story["title"].encode("utf-8")).digest()[:4], "big")
    output_prefix = f"story_studio_{seed}_{index + 1:02d}"
    return {
        "1": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": CHECKPOINT},
        },
        "2": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": prompt, "clip": ["1", 1]},
        },
        "3": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": negative, "clip": ["1", 1]},
        },
        "4": {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": IMAGE_WIDTH, "height": IMAGE_HEIGHT, "batch_size": 1},
        },
        "5": {
            "class_type": "KSampler",
            "inputs": {
                "seed": seed,
                "steps": 20,
                "cfg": 7.0,
                "sampler_name": "euler",
                "scheduler": "normal",
                "denoise": 1.0,
                "model": ["1", 0],
                "positive": ["2", 0],
                "negative": ["3", 0],
                "latent_image": ["4", 0],
            },
        },
        "6": {
            "class_type": "VAEDecode",
            "inputs": {"samples": ["5", 0], "vae": ["1", 2]},
        },
        "7": {
            "class_type": "SaveImage",
            "inputs": {"filename_prefix": output_prefix, "images": ["6", 0]},
        },
    }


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
        raise RuntimeError(f"ComfyUI rejected the image workflow: {detail or exc.reason}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            "Could not reach local ComfyUI at 127.0.0.1:8189. Run setup.ps1, then start with start.ps1."
        ) from exc
    if not isinstance(result, dict):
        raise RuntimeError("ComfyUI returned an unexpected response.")
    return result


def _generate_scene_image(story: dict[str, Any], scene: dict[str, str], index: int, path: Path) -> None:
    response = _comfy_json("/prompt", {"prompt": build_image_workflow(story, scene, index)})
    if response.get("error"):
        raise RuntimeError(f"ComfyUI rejected the image workflow: {response['error']}")
    prompt_id = response.get("prompt_id")
    if not isinstance(prompt_id, str) or not prompt_id:
        raise RuntimeError(f"ComfyUI did not queue scene {index + 1}.")

    deadline = datetime.now().timestamp() + 900
    while datetime.now().timestamp() < deadline:
        history = _comfy_json(f"/history/{urllib.parse.quote(prompt_id)}", timeout=30)
        candidate = history.get(prompt_id)
        if isinstance(candidate, dict):
            status = candidate.get("status", {})
            if isinstance(status, dict) and status.get("status_str") == "error":
                messages = status.get("messages", [])
                raise RuntimeError(f"ComfyUI failed to generate scene {index + 1}: {messages}")
            outputs = candidate.get("outputs")
            if isinstance(outputs, dict):
                saved = outputs.get("7", {}).get("images", []) if isinstance(outputs.get("7"), dict) else []
                if saved and isinstance(saved[0], dict):
                    image_info = saved[0]
                    query = urllib.parse.urlencode(
                        {
                            "filename": image_info.get("filename", ""),
                            "subfolder": image_info.get("subfolder", ""),
                            "type": image_info.get("type", "output"),
                        }
                    )
                    try:
                        with urllib.request.urlopen(f"{COMFY_URL}/view?{query}", timeout=60) as image_response:
                            image_bytes = image_response.read()
                    except (urllib.error.URLError, TimeoutError) as exc:
                        raise RuntimeError(f"Could not download the local image for scene {index + 1}.") from exc
                    try:
                        from io import BytesIO

                        with Image.open(BytesIO(image_bytes)) as generated:
                            generated.convert("RGB").save(path, format="JPEG", quality=94)
                    except OSError as exc:
                        raise RuntimeError(f"ComfyUI returned an invalid image for scene {index + 1}.") from exc
                    return
        threading.Event().wait(2)
    raise RuntimeError(f"ComfyUI did not return a result for scene {index + 1} within 15 minutes.")


def _try_voicevox_synthesis(text: str, wav_path: Path, language: str) -> bool:
    try:
        import requests
        lang_config = LANGUAGES.get(language, LANGUAGES["en"])
        speaker_id = lang_config.get("voicevox_id", 2)
        speed = lang_config.get("voicevox_speed", 1.0)

        query_url = f"{VOICEVOX_URL}/audio_query?text={urllib.parse.quote(text)}&speaker={speaker_id}"
        query_resp = requests.post(query_url, timeout=30)
        if query_resp.status_code != 200:
            return False

        query_data = query_resp.json()
        query_data["speedScale"] = speed

        synthesis_url = f"{VOICEVOX_URL}/synthesis?speaker={speaker_id}"
        synthesis_resp = requests.post(synthesis_url, json=query_data, timeout=60)
        if synthesis_resp.status_code != 200:
            return False

        wav_path.write_bytes(synthesis_resp.content)
        return True
    except Exception:
        return False


def synthesize_voice(text: str, wav_path: Path, text_path: Path, language: str = "en") -> None:
    if _try_voicevox_synthesis(text, wav_path, language):
        return
    text_path.write_text(text, encoding="utf-8")
    ps_quote = lambda value: "'" + str(value).replace("'", "''") + "'"

    lang_config = LANGUAGES.get(language, LANGUAGES["en"])
    culture = lang_config.get("win_culture", "en-US")

    command = (
        "$ErrorActionPreference='Stop'; "
        "Add-Type -AssemblyName System.Speech; "
        "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SetOutputToWaveFile({ps_quote(wav_path)}); "
        f"$culture=[System.Globalization.CultureInfo]'{culture}'; "
        "$installedVoices = $s.GetInstalledVoices($culture); "
        "if ($installedVoices.Count -gt 0) { $s.SelectVoice($installedVoices[0].VoiceInfo.Name); } "
        f"$t=[System.IO.File]::ReadAllText({ps_quote(text_path)}); "
        "$s.Speak($t); $s.Dispose()"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("Could not start offline speech synthesis (Voicevox and Windows TTS unavailable).") from exc
    if result.returncode != 0 or not wav_path.is_file():
        detail = result.stderr.strip() or "No offline speech synthesis available."
        raise RuntimeError(f"Offline narration failed: {detail}")


def _wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as audio:
        return audio.getnframes() / audio.getframerate()


def _combine_wavs(paths: list[Path], destination: Path, pause_seconds: float = 0.55) -> None:
    with wave.open(str(paths[0]), "rb") as first:
        params = first.getparams()
        chunks = [first.readframes(first.getnframes())]
    silence_frames = int(params.framerate * pause_seconds)
    silence = b"\x00" * silence_frames * params.nchannels * params.sampwidth
    for path in paths[1:]:
        with wave.open(str(path), "rb") as audio:
            if audio.getparams()[:3] != params[:3]:
                raise RuntimeError("Windows speech generated incompatible audio formats.")
            chunks.extend((silence, audio.readframes(audio.getnframes())))
    with wave.open(str(destination), "wb") as output:
        output.setparams(params)
        output.writeframes(b"".join(chunks))


def _concat_quote(path: Path) -> str:
    return str(path.resolve()).replace("\\", "/").replace("'", "'\\''")


def render_video(story: dict[str, Any], project_dir: Path, language: str = "en") -> Path:
    ffmpeg = shutil_which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg was not found. Run setup.ps1 again after installing it.")

    with tempfile.TemporaryDirectory(prefix="story-render-") as temp_name:
        temp = Path(temp_name)
        wavs: list[Path] = []
        clips: list[Path] = []

        for index, scene in enumerate(story["scenes"]):
            artwork = project_dir / f"scene-{index + 1:02d}.jpg"
            voice = temp / f"scene-{index + 1:02d}.wav"
            clip = temp / f"scene-{index + 1:02d}.mp4"
            clip_with_fade = temp / f"scene-{index + 1:02d}-fade.mp4"
            voice_text = scene["voiceover"]
            _generate_scene_image(story, scene, index, artwork)
            synthesize_voice(voice_text, voice, temp / f"scene-{index + 1:02d}.txt", language)
            duration = max(5.0, _wav_duration(voice) + 1.5)
            frames = max(1, round(duration * FPS))

            zoom_factor = "min(zoom+0.0002,1.12)"
            command = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-loop", "1", "-framerate", str(FPS), "-i", str(artwork),
                "-frames:v", str(frames),
                "-vf", (
                    f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
                    f"crop={WIDTH}:{HEIGHT},"
                    f"zoompan=z='{zoom_factor}':d=1:s={WIDTH}x{HEIGHT}:fps={FPS},"
                    "format=yuv420p"
                ),
                "-an", "-c:v", "libx264", "-preset", "medium", "-crf", "21",
                "-r", str(FPS), str(clip),
            ]
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            if result.returncode != 0:
                raise RuntimeError(f"FFmpeg could not render scene {index + 1}: {result.stderr[-1500:]}")

            fade_duration = 0.5
            fade_frames = int(fade_duration * FPS)
            fade_vf = (
                f"fade=t=out:st={duration - fade_duration}:d={fade_duration}:color=black"
                if index < len(story["scenes"]) - 1
                else "fade=t=out:st=0:d=0"
            )
            fade_command = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(clip),
                "-vf", fade_vf,
                "-c:v", "libx264", "-preset", "fast", "-crf", "21",
                str(clip_with_fade),
            ]
            result = subprocess.run(fade_command, capture_output=True, text=True, check=False)
            if result.returncode == 0:
                clip_with_fade.replace(clip)

            wavs.append(voice)
            clips.append(clip)

        audio_path = temp / "narration.wav"
        _combine_wavs(wavs, audio_path)
        concat_path = temp / "clips.txt"
        concat_path.write_text(
            "".join(f"file '{_concat_quote(path)}'\n" for path in clips),
            encoding="utf-8",
        )
        video_path = project_dir / "video.mp4"
        command = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "concat", "-safe", "0", "-i", str(concat_path),
            "-i", str(audio_path),
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "libx264", "-preset", "medium", "-crf", "20",
            "-c:a", "aac", "-b:a", "256k", "-q:a", "4",
            "-movflags", "+faststart", "-shortest", str(video_path),
        ]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise RuntimeError(f"FFmpeg could not assemble the final video: {result.stderr[-1500:]}")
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


def create_project(title: str, model: str, language: str = "en") -> tuple[str, dict[str, Any]]:
    if not GENERATION_LOCK.acquire(blocking=False):
        raise RuntimeError("A video is already being created. Please wait until it finishes.")
    try:
        if language not in LANGUAGES:
            language = "en"
        require_image_generator()
        models = installed_models()
        if model not in models:
            raise RuntimeError(f"Model '{model}' is not installed in Ollama.")
        story = generate_story(title, model, language)
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48] or "story"
        project_id = f"{slug}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        project_dir = OUTPUT_DIR / project_id
        project_dir.mkdir(parents=True, exist_ok=False)
        write_story_files(story, project_dir)
        render_video(story, project_dir, language)
        return project_id, story
    finally:
        GENERATION_LOCK.release()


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
    checkpoint_path = ROOT / "ComfyUI" / "models" / "checkpoints" / CHECKPOINT
    if not checkpoint_path.is_file():
        print(f"Image model missing: {checkpoint_path}")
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
    print(f"Checkpoint: {checkpoint_path.name}")
    return 0


def require_image_generator() -> None:
    checkpoint_path = ROOT / "ComfyUI" / "models" / "checkpoints" / CHECKPOINT
    if not checkpoint_path.is_file():
        raise RuntimeError("The Stable Diffusion image model is missing. Run setup.ps1 first.")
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
            language = data.get("language", "en")
            if not isinstance(title, str) or not title.strip() or len(title.strip()) > 160:
                raise ValueError("Enter a story title between 1 and 160 characters.")
            if not isinstance(model, str) or len(model) > 160:
                raise ValueError("Select an installed local model.")
            if not isinstance(language, str) or language not in LANGUAGES:
                language = "en"
            project_id, story = create_project(title.strip(), model, language)
            self._send_json(
                200,
                {
                    "title": story["title"],
                    "video_url": f"/files/{project_id}/video.mp4",
                    "story_url": f"/files/{project_id}/story.md",
                },
            )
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

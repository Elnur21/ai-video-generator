"""What each kind of job does."""
from __future__ import annotations

import base64
import json
import re
import shutil
import urllib.request
from pathlib import Path
from typing import Any

import app as studio_video

from . import registry
from .common import COMFY_ROOT, DATASETS, ROOT, SPEECH, ffmpeg, read_json, slugify, write_json
from .gpu import gpu_turn
from .jobs import Job

VISION_MODELS = ("qwen3.5:4b", "gemma4:latest")


def free_gpu() -> None:
    """Ask ComfyUI and Ollama to let go of GPU memory before training or transcription."""
    def post(url: str, payload: dict[str, Any]) -> None:
        request = urllib.request.Request(url, json.dumps(payload).encode(), {"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(request, timeout=30).close()
        except OSError:
            pass

    post(f"{studio_video.COMFY_URL}/free", {"unload_models": True, "free_memory": True})
    try:
        running = studio_video._read_json(f"{studio_video.OLLAMA_URL}/api/ps").get("models", [])
    except RuntimeError:
        return
    for model in running:
        post(f"{studio_video.OLLAMA_URL}/api/generate", {"model": model["name"], "keep_alive": 0})


def vision(model: str, prompt: str, images: list[Path]) -> str:
    result = studio_video._read_json(
        f"{studio_video.OLLAMA_URL}/api/generate",
        {
            "model": model, "prompt": prompt, "stream": False, "think": False, "keep_alive": "2m",
            "images": [base64.b64encode(p.read_bytes()).decode() for p in images],
            "options": {"temperature": 0.2, "num_ctx": 4096, "num_predict": 200},
        },
        timeout=600,
    )
    return str(result.get("response", "")).strip()


# --- datasets -----------------------------------------------------------------

@gpu_turn()
def prepare(job: Job, dataset_id: str, whisper: str, vision_model: str) -> dict[str, Any]:
    folder = DATASETS / dataset_id
    free_gpu()
    job.worker("prepare.py", str(folder), whisper)
    if read_json(folder / "dataset.json")["kind"] == "videos":
        items = read_json(folder / "items.json", [])
        waiting = [i for i in items if not i["text"]]
        for number, item in enumerate(waiting):
            job.update(f"Describing clip {number + 1}/{len(waiting)} with {vision_model}", number / len(waiting))
            text = vision(
                vision_model,
                "This is one frame of a short video clip. Describe it in one English sentence of 20 to 35 words for a "
                "video generation model: who or what is visible, clothing, action, place, light and camera view. "
                "Reply with the sentence only.",
                [folder / "clips" / f"{item['id']}.jpg"],
            )
            item["text"] = " ".join(text.split())[:400]
            item["understood"] = item["use"] = len(item["text"].split()) >= 6
            write_json(folder / "items.json", items)
        free_gpu()  # unload the vision model before the next job's turn
    return {"dataset": dataset_id}


# --- training -----------------------------------------------------------------

@gpu_turn()
def train_audio(job: Job, settings: dict[str, Any]) -> dict[str, Any]:
    free_gpu()
    config = {**settings, "dataset_dir": str(DATASETS / settings["dataset"])}
    write_json(job.folder / "config.json", config)
    job.worker("train_audio.py", str(job.folder / "config.json"))
    return {"name": settings["name"], "version": job.data["metrics"].get("version"),
            "history": read_json(job.folder / "history.json", [])}


def _preview(job: Job, lora_file: Path, trigger: str, caption: str, vision_model: str, folder: Path) -> dict[str, Any]:
    """Render a short clip with the new weights and ask a vision model whether it shows what was asked."""
    name = registry.comfy_lora(lora_file, f"studio_preview_{job.id}.safetensors")
    try:
        story = {"title": caption, "characters": [{"appearance": ""}]}
        scene = {"visual": caption, "prompt": f"{trigger}. {caption}"}
        workflow = studio_video.build_video_workflow(story, scene, 0, quality="draft", lora=(name, 1.0))
        workflow["vace"]["inputs"].update(width=480, height=272, length=17)
        frames = studio_video._generate_frames(workflow, "the preview", folder / "frames")
        ffmpeg("-framerate", "16", "-i", str(folder / "frames" / "%04d.png"), "-c:v", "libx264", "-pix_fmt", "yuv420p",
               str(folder / "preview.mp4"))
        free_gpu()
        answer = vision(
            vision_model,
            f'Does this picture show the following description? "{caption}" '
            "Rate the match from 0 (unrelated) to 10 (exactly). Reply with the number only.",
            [frames[len(frames) // 2]],
        )
        match = re.search(r"\d+", answer)
        return {"understanding": min(int(match.group()), 10) if match else None}
    finally:
        (COMFY_ROOT / "models" / "loras" / name).unlink(missing_ok=True)


@gpu_turn()
def train_video(job: Job, settings: dict[str, Any]) -> dict[str, Any]:
    name = settings["name"]
    best_dir = registry.latest_dir("videos", name)
    best_meta = read_json(best_dir / "meta.json") if best_dir else None
    config = {
        **settings, "dataset_dir": str(DATASETS / settings["dataset"]),
        "best_lora": str(best_dir / "lora.safetensors") if best_dir else None,
    }
    write_json(job.folder / "config.json", config)
    published, history, best_loss = None, [], None
    try:
        for round_number in range(1, settings["rounds"] + 1):
            job.update(f"Round {round_number}/{settings['rounds']}: training")
            free_gpu()
            job.worker("train_video.py", str(job.folder / "config.json"))
            result = read_json(job.folder / "result.json")
            best_loss = result["best_loss"] if best_loss is None else best_loss
            improved = result["val_loss"] < best_loss * 0.99
            entry = {"round": round_number, "val_loss": result["val_loss"], "improved": improved, "understanding": None}
            history.append(entry)
            verdict = "improved" if improved else "not better yet"
            job.update(f"Round {round_number}: test error {result['val_loss']} (best so far {best_loss}): {verdict}.")
            if not improved:
                continue
            candidate = job.folder / "version"
            shutil.rmtree(candidate, ignore_errors=True)
            candidate.mkdir(parents=True)
            shutil.copy2(job.folder / "candidate.safetensors", candidate / "lora.safetensors")
            try:
                job.update("Rendering a preview to check that the model understands the description...")
                free_gpu()
                entry.update(_preview(job, candidate / "lora.safetensors", settings["trigger"], result["test_caption"],
                                      settings["vision_model"], candidate))
            except RuntimeError as exc:
                job.update(f"Preview skipped: {exc}")
            published = registry.publish("videos", name, candidate, {
                "dataset": settings["dataset"], "trigger": settings["trigger"], "steps": round_number * settings["steps"],
                "clips": result["train_clips"], "metrics": {**result, "understanding": entry["understanding"]},
                "previous_loss": best_loss,
            })
            best_loss = result["val_loss"]
            job.update(f"Saved models/videos/{name}/{published}.", metrics={"version": published})
            if entry["understanding"] is not None and entry["understanding"] >= 6:
                break
            if round_number < settings["rounds"]:
                job.update("The preview does not match well enough yet; training another round.")
    finally:
        (job.folder / "cache.pt").unlink(missing_ok=True)
        shutil.rmtree(job.folder / "frames", ignore_errors=True)
    job.update("Finished." if published else "Finished. No improvement, so no new version was saved.")
    return {"name": name, "version": published, "history": history}


# --- generation ---------------------------------------------------------------

def voice_folder(choice: str | None) -> Path | None:
    """'' means the built-in voice; otherwise 'name/version' from the model registry."""
    if not choice:
        return None
    name, _, version = choice.partition("/")
    return registry.version_dir("audios", slugify(name), version)


def video_style(choice: str | None, strength: float) -> tuple[tuple[str, float] | None, str]:
    if not choice:
        return None, ""
    name, _, version = choice.partition("/")
    name = slugify(name)
    folder = registry.version_dir("videos", name, version)
    lora = registry.comfy_lora(folder / "lora.safetensors", f"studio_{name}_{version}.safetensors")
    return (lora, strength), read_json(folder / "meta.json")["trigger"]


def story(job: Job, settings: dict[str, Any]) -> dict[str, Any]:
    voice_dir = voice_folder(settings["voice"]) if settings["language"] == "az" else None
    lora, trigger = video_style(settings["video_model"], settings["strength"])
    project_id, result = studio_video.create_project(
        settings["title"], settings["model"], settings["language"], settings["shots"], job.update,
        quality=settings["quality"], voice_dir=voice_dir, lora=lora, trigger=trigger,
        vertical=settings["vertical"], captions=settings["captions"],
    )
    return {"video_url": f"/files/{project_id}/video.mp4", "story_url": f"/files/{project_id}/story.md",
            "title": result["title"], "project": project_id}


def clip(job: Job, settings: dict[str, Any]) -> dict[str, Any]:
    studio_video.require_video_generator()
    lora, trigger = video_style(settings["video_model"], settings["strength"])
    project_id = f"clip-{slugify(settings['prompt'])}-{job.id}"
    folder = studio_video.OUTPUT_DIR / project_id
    scene = {"visual": settings["prompt"], "prompt": f"{trigger} {settings['prompt']}".strip()}
    workflow = studio_video.build_video_workflow(
        {"title": project_id, "characters": [{"appearance": ""}]}, scene, 0, quality=settings["quality"], lora=lora,
        vertical=settings["vertical"])
    job.update("Filming the clip (several minutes)...")
    studio_video._generate_frames(workflow, "the clip", folder / "frames")
    job.update("Encoding...", 0.9)
    ffmpeg("-framerate", "16", "-i", str(folder / "frames" / "%04d.png"), "-c:v", "libx264", "-crf", "18",
           "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(folder / "video.mp4"))
    return {"video_url": f"/files/{project_id}/video.mp4", "title": settings["prompt"]}


def speak(text: str, voice: str, seed: int) -> dict[str, Any]:
    """Runs on the CPU in a few seconds, so it does not wait in the GPU queue."""
    import time
    import uuid

    SPEECH.mkdir(parents=True, exist_ok=True)
    stem = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    wav = SPEECH / f"{stem}.wav"
    started = time.perf_counter()
    studio_video.synthesize_voice(text, wav, SPEECH / f"{stem}.txt", "az", voice_folder(voice), seed)
    elapsed = time.perf_counter() - started
    seconds = studio_video._wav_duration(wav)
    return {"audio_url": f"/files/speech/{stem}.wav", "audio_seconds": round(seconds, 2), "took_seconds": round(elapsed, 2)}

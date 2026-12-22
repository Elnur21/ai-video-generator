"""Cut uploads into training items and turn speech into text. Usage: prepare.py <dataset_dir> <whisper size>"""
import sys
from pathlib import Path

from lib import Timer, Whisper, fail_loudly, load_wav

import soundfile
from faster_whisper.vad import VadOptions, get_speech_timestamps

from studio.common import AUDIO_EXT, VIDEO_EXT, emit, ffmpeg, read_json, write_json

RATE = 16000
CLIP_SECONDS = 4.0
MAX_CLIPS_PER_VIDEO = 40
UNSURE = -0.8  # mean log probability below this means the recogniser did not really understand


def to_wav(source: Path, target: Path) -> bool:
    try:
        ffmpeg("-i", str(source), "-vn", "-ac", "1", "-ar", str(RATE), "-af", "highpass=f=60,loudnorm=I=-20:TP=-2", str(target))
    except RuntimeError:
        return False  # the video has no audio track
    return target.stat().st_size > 1000


def speech_chunks(audio):
    """Sentence-sized pieces of 1.5 to 11 seconds, cut at pauses."""
    options = VadOptions(min_silence_duration_ms=350, max_speech_duration_s=11, speech_pad_ms=150)
    spans = get_speech_timestamps(audio, options)
    merged = []
    for span in spans:
        start, end = span["start"], span["end"]
        if merged and end - merged[-1][0] <= 9 * RATE and start - merged[-1][1] < RATE // 2:
            merged[-1][1] = end
        else:
            merged.append([start, end])
    return [(a, b) for a, b in merged if 1.5 * RATE <= b - a <= 12 * RATE]


def understand(whisper, strong, audio):
    """Transcribe; if unsure, try again harder before giving up."""
    text, confidence = whisper.transcribe(audio)
    attempts = 1
    if confidence < UNSURE:
        retry, retry_confidence = (strong or whisper).transcribe(audio, beam=5)
        attempts = 2
        if retry_confidence > confidence:
            text, confidence = retry, retry_confidence
    return text, round(confidence, 3), attempts


def main():
    folder = Path(sys.argv[1])
    size = sys.argv[2]
    info = read_json(folder / "dataset.json")
    kind = info["kind"]
    clips = folder / "clips"
    clips.mkdir(exist_ok=True)
    # Keep what the user already reviewed; only new files are processed.
    items = read_json(folder / "items.json", [])
    done = {item["source"] for item in items}
    extensions = AUDIO_EXT if kind == "audios" else VIDEO_EXT
    sources = [p for p in sorted((folder / "raw").iterdir()) if p.suffix.lower() in extensions and p.name not in done]
    if not sources:
        emit(message="No new files to process.")
        return

    timer = Timer()
    emit(message=f"Loading the speech-to-text model ({size})...")
    whisper = Whisper(size)
    strong = Whisper("large-v3") if size != "large-v3" else None
    seconds_in = 0.0
    used = {item["id"] for item in items}

    def new_id():
        number = len(used) + 1
        while f"{number:04d}" in used:
            number += 1
        used.add(f"{number:04d}")
        return f"{number:04d}"

    for position, source in enumerate(sources):
        emit(message=f"Cutting {source.name} ({position + 1}/{len(sources)})", progress=position / len(sources))
        wav = folder / "temp.wav"
        has_audio = to_wav(source, wav)
        audio = load_wav(wav) if has_audio else None
        if kind == "audios":
            if audio is None:
                emit(message=f"{source.name} has no readable audio and was skipped.")
                continue
            seconds_in += len(audio) / RATE
            chunks = speech_chunks(audio)
            for number, (start, end) in enumerate(chunks):
                item_id = new_id()
                soundfile.write(clips / f"{item_id}.wav", audio[start:end], RATE)
                text, confidence, attempts = understand(whisper, strong, audio[start:end])
                understood = bool(text) and confidence >= UNSURE
                items.append({
                    "id": item_id, "source": source.name, "seconds": round((end - start) / RATE, 2),
                    "text": text, "confidence": confidence, "attempts": attempts,
                    "understood": understood, "use": understood,
                })
                emit(message=f"{source.name}: {text[:80]}", progress=(position + (number + 1) / len(chunks)) / len(sources))
        else:
            frames = clips / "probe"
            for number in range(MAX_CLIPS_PER_VIDEO):
                item_id = new_id()
                clip = clips / f"{item_id}.mp4"
                try:
                    ffmpeg(
                        "-ss", str(number * CLIP_SECONDS), "-t", str(CLIP_SECONDS), "-i", str(source), "-an",
                        "-vf", "scale=832:480:force_original_aspect_ratio=increase,crop=832:480,fps=16",
                        "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", str(clip),
                    )
                    frames.mkdir(exist_ok=True)
                    for old in frames.iterdir():
                        old.unlink()
                    ffmpeg("-i", str(clip), "-vf", "fps=16", str(frames / "%04d.jpg"))
                except RuntimeError:
                    clip.unlink(missing_ok=True)
                    used.discard(item_id)
                    break
                count = len(list(frames.glob("*.jpg")))
                if count < 17:  # past the end of the video
                    clip.unlink(missing_ok=True)
                    used.discard(item_id)
                    break
                ffmpeg("-i", str(frames / f"{count // 2:04d}.jpg"), str(clips / f"{item_id}.jpg"))
                speech, confidence = "", None
                if audio is not None:
                    piece = audio[int(number * CLIP_SECONDS * RATE): int((number + 1) * CLIP_SECONDS * RATE)]
                    if len(piece) > RATE and get_speech_timestamps(piece, VadOptions()):
                        speech, confidence, _ = understand(whisper, strong, piece)
                seconds_in += count / 16
                items.append({
                    "id": item_id, "source": source.name, "seconds": round(count / 16, 2),
                    "text": "", "speech": speech, "confidence": confidence, "understood": False, "use": True,
                })
                emit(message=f"{source.name}: clip {number + 1} cut", progress=(position + 0.5) / len(sources))
            if frames.is_dir():
                for old in frames.iterdir():
                    old.unlink()
                frames.rmdir()
        wav.unlink(missing_ok=True)
        write_json(folder / "items.json", items)

    elapsed = timer.seconds()
    emit(
        message=f"Prepared {len(items)} items.", progress=1.0,
        metrics={"items": len(items), "media_seconds": round(seconds_in, 1), "prepare_seconds": elapsed,
                 "speed_x_realtime": round(seconds_in / max(elapsed, 0.01), 1)},
    )


if __name__ == "__main__":
    fail_loudly(main)

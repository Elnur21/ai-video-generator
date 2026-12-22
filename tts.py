"""Offline speech with MMS / fine-tuned VITS voices. Run with the ComfyUI Python: tts.py <model_dir> <text.txt> <out.wav> [seed]"""
import sys
import wave
from pathlib import Path

import numpy as np
import torch
from transformers import AutoTokenizer, VitsModel

from studio.common import normalize_az

model_dir, text_path, wav_path = sys.argv[1:4]
seed = int(sys.argv[4]) if len(sys.argv) > 4 else 0
with open(text_path, encoding="utf-8") as handle:
    text = handle.read()

parts = Path(model_dir).parts
if any("azj" in part for part in parts) or "audios" in parts:
    text = normalize_az(text)
elif any("tur" in part for part in parts):
    text = text.replace("I", "ı").replace("İ", "i")

tokenizer = AutoTokenizer.from_pretrained(model_dir, local_files_only=True)
model = VitsModel.from_pretrained(model_dir, local_files_only=True).eval()
torch.manual_seed(seed)  # a different seed gives a different delivery of the same sentence
with torch.no_grad():
    audio = model(**tokenizer(text.lower(), return_tensors="pt")).waveform[0].numpy()

audio = audio / max(float(np.abs(audio).max()), 1e-6) * 0.9
with wave.open(wav_path, "wb") as output:
    output.setnchannels(1)
    output.setsampwidth(2)
    output.setframerate(model.config.sampling_rate)
    output.writeframes((audio * 32767).astype(np.int16).tobytes())

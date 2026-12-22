"""Offline narration with Meta MMS voices. Run with the ComfyUI Python: tts.py <model_dir> <text.txt> <out.wav>"""
import sys
import wave

import numpy as np
import torch
from transformers import AutoTokenizer, VitsModel

model_dir, text_path, wav_path = sys.argv[1:4]
with open(text_path, encoding="utf-8") as handle:
    text = handle.read()

tokenizer = AutoTokenizer.from_pretrained(model_dir, local_files_only=True)
model = VitsModel.from_pretrained(model_dir, local_files_only=True).eval()
# MMS vocabularies are lowercase; Azerbaijani/Turkish need the dotted/dotless I rule first.
if any(name in model_dir for name in ("azj", "tur")):
    text = text.replace("I", "ı").replace("İ", "i")
torch.manual_seed(0)
with torch.no_grad():
    audio = model(**tokenizer(text.lower(), return_tensors="pt")).waveform[0].numpy()

audio = audio / max(float(np.abs(audio).max()), 1e-6) * 0.9
with wave.open(wav_path, "wb") as output:
    output.setnchannels(1)
    output.setsampwidth(2)
    output.setframerate(model.config.sampling_rate)
    output.writeframes((audio * 32767).astype(np.int16).tobytes())

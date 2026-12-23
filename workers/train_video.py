"""Train a LoRA on Wan 2.1 VACE 1.3B from captioned clips. Usage: train_video.py <config.json>

Fits a 4 GB GPU by computing text and video latents first, then keeping the VACE side blocks in system RAM
and moving each one to the GPU only while it runs. Quality is measured as denoising error on clips that
were held out from training, with fixed noise, so rounds and versions are directly comparable.
"""
import math
import sys
from pathlib import Path

from lib import ROOT, Timer, fail_loudly

sys.path.insert(0, str(ROOT / "ComfyUI"))

import numpy as np
import torch
from PIL import Image
from safetensors import safe_open
from safetensors.torch import load_file, save_file
from torch.utils.checkpoint import checkpoint

import comfy.model_management
import comfy.sd
import comfy.utils

from studio.common import emit, ffmpeg, read_json, write_json

MODELS_DIR = ROOT / "ComfyUI" / "models"
SHIFT = 3.0
VAL_SIGMAS = (0.3, 0.5, 0.7, 0.9)


def clip_frames(folder, item_id, frames, width, height, work):
    work.mkdir(parents=True, exist_ok=True)
    for old in work.iterdir():
        old.unlink()
    ffmpeg("-i", str(folder / "clips" / f"{item_id}.mp4"),
           "-vf", f"fps=16,scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}",
           "-frames:v", str(frames), str(work / "%03d.png"))
    images = [np.asarray(Image.open(p).convert("RGB"), dtype=np.float32) / 255 for p in sorted(work.glob("*.png"))]
    while len(images) < frames:
        images.append(images[-1])
    return torch.from_numpy(np.stack(images))


@torch.no_grad()
def encode_text(captions):
    clip = comfy.sd.load_clip(
        ckpt_paths=[str(MODELS_DIR / "text_encoders" / "umt5_xxl_fp8_e4m3fn_scaled.safetensors")],
        clip_type=comfy.sd.CLIPType.WAN,
        model_options={"load_device": torch.device("cpu"), "offload_device": torch.device("cpu")},
    )
    encoded = []
    for number, caption in enumerate(captions):
        cond = clip.encode_from_tokens_scheduled(clip.tokenize(caption))[0][0]
        padded = torch.zeros(1, 512, cond.shape[-1])
        padded[:, : min(cond.shape[1], 512)] = cond[:, :512].float()
        encoded.append(padded)
        emit(message=f"Reading captions {number + 1}/{len(captions)}")
    del clip
    comfy.model_management.unload_all_models()
    return encoded


@torch.no_grad()
def encode_video(dataset, rows, frames, width, height, work):
    vae = comfy.sd.VAE(sd=comfy.utils.load_torch_file(str(MODELS_DIR / "vae" / "wan_2.1_vae.safetensors")))
    mean = torch.tensor([-0.7571, -0.7089, -0.9113, 0.1075, -0.1745, 0.9653, -0.1517, 1.5508,
                         0.4134, -0.0715, 0.5517, -0.3632, -0.1922, -0.9497, 0.2503, -0.2921]).view(1, 16, 1, 1, 1)
    std = torch.tensor([2.8184, 1.4541, 2.3275, 2.6558, 1.2196, 1.7708, 2.6052, 2.0743,
                        3.2687, 2.1526, 2.8652, 1.5579, 1.6382, 1.1253, 2.8251, 1.9160]).view(1, 16, 1, 1, 1)

    def encode(pixels):
        return (vae.encode(pixels).float().cpu() - mean) / std

    latents = []
    for number, row in enumerate(rows):
        latents.append(encode(clip_frames(dataset, row["id"], frames, width, height, work)))
        emit(message=f"Encoding clips {number + 1}/{len(rows)}")
    # VACE is conditioned on a neutral grey video with a full mask, exactly as the generator does it.
    grey = encode(torch.full((frames, height, width, 3), 0.5))
    context = torch.cat([grey, grey, torch.ones(1, 64, *grey.shape[2:])], dim=1).unsqueeze(1)
    del vae
    comfy.model_management.unload_all_models()
    return latents, context


class LoraLinear(torch.nn.Module):
    def __init__(self, linear, rank):
        super().__init__()
        self.linear = linear
        self.down = torch.nn.Parameter(torch.empty(rank, linear.weight.shape[1]))
        self.up = torch.nn.Parameter(torch.zeros(linear.weight.shape[0], rank))
        torch.nn.init.kaiming_uniform_(self.down, a=math.sqrt(5))
        self.enabled = True

    def forward(self, x):
        out = self.linear(x)
        if not self.enabled:
            return out
        extra = (x.float() @ self.down.t()) @ self.up.t()  # alpha equals rank
        return out + extra.to(out.dtype)


def checkpointed(block, swap):
    original = block.forward

    def run(*args, **kwargs):
        if swap:
            block.to("cuda")
        result = original(*args, **kwargs)
        if swap:
            block.to("cpu")
        return result

    # VACE blocks take a keyword argument called x, so pass everything through untouched.
    def forward(*args, **kwargs):
        if torch.is_grad_enabled():
            return checkpoint(run, *args, use_reentrant=False, **kwargs)
        return run(*args, **kwargs)

    block.forward = forward


def load_model(rank):
    emit(message="Loading the video model...")
    patcher = comfy.sd.load_diffusion_model(
        str(MODELS_DIR / "diffusion_models" / "wan2.1_vace_1.3B_fp16.safetensors"), model_options={"dtype": torch.float16}
    )
    model = patcher.model.diffusion_model
    model.requires_grad_(False)
    for name, child in model.named_children():
        if name != "vace_blocks":
            child.to("cuda")
    loras = {}
    for index, block in enumerate(model.blocks):
        for attention in ("self_attn", "cross_attn"):
            for key in ("q", "k", "v", "o"):
                parent = getattr(block, attention)
                wrapped = LoraLinear(getattr(parent, key), rank).to("cuda")
                setattr(parent, key, wrapped)
                loras[f"diffusion_model.blocks.{index}.{attention}.{key}"] = wrapped
        checkpointed(block, swap=False)
    for block in model.vace_blocks:
        block.to("cpu")
        checkpointed(block, swap=True)
    return model, loras


def predict(model, noisy, sigma, context, vace):
    return model(
        noisy.to("cuda", torch.float16), torch.tensor([sigma * 1000.0], device="cuda"),
        context=context.to("cuda", torch.float16), vace_context=vace.to("cuda", torch.float16), vace_strength=[1.0],
    ).float()


@torch.no_grad()
def validate(model, samples, vace):
    total = 0.0
    for number, (latent, context) in enumerate(samples):
        latent = latent.to("cuda")
        generator = torch.Generator("cpu").manual_seed(1000 + number)
        noise = torch.randn(latent.shape, generator=generator).to("cuda")
        for sigma in VAL_SIGMAS:
            velocity = predict(model, (1 - sigma) * latent + sigma * noise, sigma, context, vace)
            total += torch.nn.functional.mse_loss(velocity, noise - latent).item()
    return total / (len(samples) * len(VAL_SIGMAS))


def lora_state(loras):
    state = {}
    for name, layer in loras.items():
        state[f"{name}.lora_down.weight"] = layer.down.detach().float().cpu().contiguous()
        state[f"{name}.lora_up.weight"] = layer.up.detach().float().cpu().contiguous()
        state[f"{name}.alpha"] = torch.tensor(float(layer.down.shape[0]))
    return state


def lora_rank(path):
    with safe_open(str(path), framework="pt") as file:
        return next(file.get_slice(key).get_shape()[0] for key in file.keys() if key.endswith(".lora_down.weight"))


def load_lora(loras, path):
    state = load_file(str(path))
    for name, layer in loras.items():
        layer.down.data.copy_(state[f"{name}.lora_down.weight"])
        layer.up.data.copy_(state[f"{name}.lora_up.weight"])


def main():
    config = read_json(Path(sys.argv[1]))
    job_dir = Path(sys.argv[1]).parent
    dataset = Path(config["dataset_dir"])
    width, height, frames = config["width"], config["height"], config["frames"]
    steps = config["steps"]

    rows = [r for r in read_json(dataset / "items.json", []) if r.get("use") and r.get("text", "").strip()]
    if len(rows) < 4:
        raise RuntimeError(f"Only {len(rows)} captioned clips. At least 4 are needed (20 or more works much better).")
    held = max(1, min(len(rows) // 6, 4))
    captions = [f"{config['trigger']}. {r['text'].strip()}" for r in rows]

    cache_path = job_dir / "cache.pt"
    if cache_path.is_file():  # a later round of the same job
        cache = torch.load(cache_path, weights_only=True)
        latents, contexts, vace = cache["latents"], cache["contexts"], cache["vace"]
    else:
        contexts = encode_text(captions)
        latents, vace = encode_video(dataset, rows, frames, width, height, job_dir / "frames")
        torch.save({"latents": latents, "contexts": contexts, "vace": vace}, cache_path)
    train = list(zip(latents[:-held], contexts[:-held]))
    test = list(zip(latents[-held:], contexts[-held:]))

    best_path = config.get("best_lora")
    rank = config["rank"]
    if best_path and lora_rank(best_path) != rank:  # training continues from that version, so its size decides
        rank = lora_rank(best_path)
        emit(message=f"Using rank {rank}, like the version this training continues from.")
    model, loras = load_model(rank)
    emit(message="Measuring the starting quality...")
    for layer in loras.values():
        layer.enabled = False
    base_loss = validate(model, test, vace)
    for layer in loras.values():
        layer.enabled = True
    best_loss = base_loss
    if best_path:
        load_lora(loras, best_path)
        best_loss = validate(model, test, vace)
    resume = job_dir / "candidate.safetensors"
    if resume.is_file():
        load_lora(loras, resume)

    parameters = [p for layer in loras.values() for p in (layer.down, layer.up)]
    for parameter in parameters:
        parameter.requires_grad_(True)
    optimizer = torch.optim.AdamW(parameters, lr=config["learning_rate"], weight_decay=0.01)

    timer, order, recent = Timer(), [], []
    for step in range(1, steps + 1):
        if not order:
            order = torch.randperm(len(train)).tolist()
        latent, context = train[order.pop()]
        latent = latent.to("cuda")
        noise = torch.randn_like(latent)
        u = torch.rand(1).item()
        sigma = SHIFT * u / (1 + (SHIFT - 1) * u)
        noisy = ((1 - sigma) * latent + sigma * noise).requires_grad_(True)
        velocity = predict(model, noisy, sigma, context, vace)
        loss = torch.nn.functional.mse_loss(velocity, noise - latent)
        if not torch.isfinite(loss):
            raise RuntimeError("Training became unstable (loss is not a number). Lower the learning rate.")
        loss.backward()
        torch.nn.utils.clip_grad_norm_(parameters, 1.0)
        optimizer.step()
        optimizer.zero_grad()
        recent = (recent + [loss.item()])[-20:]
        if step % 5 == 0 or step == steps:
            mean = sum(recent) / len(recent)
            emit(message=f"Step {step}/{steps}: loss {mean:.4f}", progress=step / steps,
                 metrics={"loss": round(mean, 4), "seconds_per_step": round(timer.seconds() / step, 2)})

    emit(message="Testing on clips the model has not trained on...")
    val_loss = validate(model, test, vace)
    save_file(lora_state(loras), str(resume))
    write_json(job_dir / "result.json", {
        "val_loss": round(val_loss, 5), "best_loss": round(best_loss, 5), "base_loss": round(base_loss, 5),
        "train_clips": len(train), "test_clips": len(test), "seconds_per_step": round(timer.seconds() / steps, 2),
        "test_caption": rows[-1]["text"],
    })


if __name__ == "__main__":
    fail_loudly(main)

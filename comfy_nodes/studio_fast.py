"""Faster nodes for a small GPU. start.ps1 copies this file into ComfyUI/custom_nodes.

StudioWanVace: without a control video, VACE encodes two identical grey videos for every shot.
The result only depends on their size, so it is encoded once and kept.

StudioTextEncoder: runs the 6.4 GB text model on the GPU. The layers that do not fit stay in system
RAM and are streamed in, which takes about 2 s per prompt instead of 16-19 s on the CPU.
"""
from pathlib import Path

import comfy.model_management
import comfy.sd
import folder_paths
import torch
from comfy_extras.nodes_wan import WanVaceToVideo

_CACHE = {}


class _CachingVAE:
    def __init__(self, vae):
        self.vae = vae

    def encode(self, pixels):
        if not bool((pixels == 0.5).all()):
            return self.vae.encode(pixels)
        key = tuple(pixels.shape)  # not the VAE object: it is reloaded between shots, the weights are the same file
        if key not in _CACHE:
            # Kept on disk too: at 832x480 this overflows 4 GB and takes minutes.
            file = Path(folder_paths.get_user_directory()) / f"studio_blank_{'x'.join(map(str, key))}.pt"
            if file.is_file():
                _CACHE[key] = torch.load(file, map_location="cpu", weights_only=True)
            else:
                _CACHE[key] = self.vae.encode(pixels).cpu().clone()
                partial = file.with_suffix(".tmp")
                torch.save(_CACHE[key], partial)
                partial.replace(file)
        return _CACHE[key].clone()


class StudioWanVace(WanVaceToVideo):
    def encode(self, positive, negative, vae, *args, **kwargs):
        return super().encode(positive, negative, _CachingVAE(vae), *args, **kwargs)


class StudioTextEncoder:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"clip_name": (folder_paths.get_filename_list("text_encoders"),)}}

    RETURN_TYPES = ("CLIP",)
    FUNCTION = "load"
    CATEGORY = "loaders"

    def load(self, clip_name):
        cpu, gpu = torch.device("cpu"), comfy.model_management.get_torch_device()
        clip = comfy.sd.load_clip(
            ckpt_paths=[folder_paths.get_full_path_or_raise("text_encoders", clip_name)],
            clip_type=comfy.sd.CLIPType.WAN,
            model_options={"load_device": gpu, "offload_device": cpu, "initial_device": cpu},
        )
        # ComfyUI computes wherever the word table is, and that table is too big for the GPU.
        # Look the words up there, then continue on the GPU.
        encoder = getattr(clip.cond_stage_model, clip.cond_stage_model.clip)
        look_up = encoder.process_tokens

        def process_tokens(tokens, device):
            embeds, mask, count = look_up(tokens, device)
            return embeds.to(gpu), mask.to(gpu), count

        encoder.process_tokens = process_tokens
        return (clip,)


NODE_CLASS_MAPPINGS = {"StudioWanVace": StudioWanVace, "StudioTextEncoder": StudioTextEncoder}

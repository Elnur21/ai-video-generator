"""WanVaceToVideo that encodes the blank control video once instead of twice per shot.

start.ps1 copies this file into ComfyUI/custom_nodes. Without a control video, VACE encodes
two identical grey videos for every shot; the result only depends on their size.
"""
from comfy_extras.nodes_wan import WanVaceToVideo

_CACHE = {}


class _CachingVAE:
    def __init__(self, vae):
        self.vae = vae

    def encode(self, pixels):
        if not bool((pixels == 0.5).all()):
            return self.vae.encode(pixels)
        key = (tuple(pixels.shape), getattr(self.vae, "patcher", self.vae).__hash__())
        if key not in _CACHE:
            _CACHE.clear()  # the VAE is reloaded for every shot, so older entries are never used again
            _CACHE[key] = self.vae.encode(pixels).cpu()
        return _CACHE[key].clone()


class StudioWanVace(WanVaceToVideo):
    def encode(self, positive, negative, vae, *args, **kwargs):
        return super().encode(positive, negative, _CachingVAE(vae), *args, **kwargs)


NODE_CLASS_MAPPINGS = {"StudioWanVace": StudioWanVace}

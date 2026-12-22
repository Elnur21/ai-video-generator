"""The parts of VITS training that transformers does not ship: discriminator, alignment and losses."""
from __future__ import annotations

import math

import numpy as np
import torch
import torch.nn.functional as F
import torchaudio
from torch import nn
from torch.nn.utils import weight_norm

N_FFT, HOP, RATE = 1024, 256, 16000
SEGMENT_FRAMES = 32  # audio window the decoder is trained on (0.5 s)


class _PeriodDiscriminator(nn.Module):
    def __init__(self, period: int) -> None:
        super().__init__()
        self.period = period
        sizes = [1, 32, 128, 512, 1024, 1024]
        self.convs = nn.ModuleList(
            weight_norm(nn.Conv2d(sizes[i], sizes[i + 1], (5, 1), (3 if i < 4 else 1, 1), (2, 0))) for i in range(5)
        )
        self.conv_post = weight_norm(nn.Conv2d(1024, 1, (3, 1), 1, (1, 0)))

    def forward(self, x):
        batch, channels, length = x.shape
        if length % self.period:
            pad = self.period - length % self.period
            x = F.pad(x, (0, pad), "reflect")
            length += pad
        x = x.view(batch, channels, length // self.period, self.period)
        features = []
        for conv in self.convs:
            x = F.leaky_relu(conv(x), 0.1)
            features.append(x)
        x = self.conv_post(x)
        features.append(x)
        return x.flatten(1), features


class _ScaleDiscriminator(nn.Module):
    def __init__(self) -> None:
        super().__init__()
        layers = [(1, 16, 15, 1, 1, 7), (16, 64, 41, 4, 4, 20), (64, 256, 41, 4, 16, 20),
                  (256, 1024, 41, 4, 64, 20), (1024, 1024, 41, 4, 256, 20), (1024, 1024, 5, 1, 1, 2)]
        self.convs = nn.ModuleList(
            weight_norm(nn.Conv1d(i, o, k, s, groups=g, padding=p)) for i, o, k, s, g, p in layers
        )
        self.conv_post = weight_norm(nn.Conv1d(1024, 1, 3, 1, padding=1))

    def forward(self, x):
        features = []
        for conv in self.convs:
            x = F.leaky_relu(conv(x), 0.1)
            features.append(x)
        x = self.conv_post(x)
        features.append(x)
        return x.flatten(1), features


class Discriminator(nn.Module):
    """Same layout as the original VITS checkpoint, so Meta's published weights load directly."""

    def __init__(self) -> None:
        super().__init__()
        self.discriminators = nn.ModuleList([_ScaleDiscriminator()] + [_PeriodDiscriminator(p) for p in (2, 3, 5, 7, 11)])

    def forward(self, x):
        return [d(x) for d in self.discriminators]


def linear_spectrogram(wave: torch.Tensor) -> torch.Tensor:
    pad = (N_FFT - HOP) // 2
    wave = F.pad(wave.unsqueeze(1), (pad, pad), mode="reflect").squeeze(1)
    spec = torch.stft(wave, N_FFT, HOP, N_FFT, torch.hann_window(N_FFT, device=wave.device), center=False, return_complex=True)
    return torch.sqrt(spec.real**2 + spec.imag**2 + 1e-6)


_MEL: dict[str, torch.Tensor] = {}


def log_mel(spec: torch.Tensor) -> torch.Tensor:
    key = str(spec.device)
    if key not in _MEL:
        _MEL[key] = torchaudio.functional.melscale_fbanks(
            N_FFT // 2 + 1, 0.0, RATE / 2, 80, RATE, norm="slaney", mel_scale="slaney"
        ).T.to(spec.device)
    return torch.log(torch.clamp(_MEL[key] @ spec, min=1e-5))


def monotonic_alignment(score: np.ndarray) -> np.ndarray:
    """Best monotonic path through score[text, frames]; returns how many frames each text token gets."""
    tokens, frames = score.shape
    best = np.full((tokens, frames), -np.inf, dtype=np.float32)
    best[0] = np.cumsum(score[0])
    for t in range(1, frames):
        previous = best[:, t - 1]
        best[1:, t] = score[1:, t] + np.maximum(previous[1:], previous[:-1])
    durations = np.zeros(tokens, dtype=np.float32)
    index = tokens - 1
    for t in range(frames - 1, -1, -1):
        durations[index] += 1
        if t and index and (index == t or best[index - 1, t - 1] > best[index, t - 1]):
            index -= 1
    return durations


def generator_pass(model, input_ids, text_mask, spec, frame_lengths):
    """Training forward pass. Returns decoded segments, their start frames and the KL loss.

    The duration predictor (speech rhythm) is deliberately not trained: on a few minutes of audio, training
    it garbled the speech, while keeping Meta's original weights stayed understandable.
    """
    frames = spec.shape[2]
    mask = (torch.arange(frames, device=spec.device)[None, :] < frame_lengths[:, None]).unsqueeze(1).float()
    text = model.text_encoder(
        input_ids=input_ids, padding_mask=text_mask.unsqueeze(-1).float(), attention_mask=text_mask, return_dict=True
    )
    means, log_std = text.prior_means.transpose(1, 2), text.prior_log_variances.transpose(1, 2)
    latents, _, posterior_log_std = model.posterior_encoder(spec, mask)
    prior = model.flow(latents, mask)

    text_lengths = text_mask.sum(1).long()
    attention = torch.zeros(input_ids.shape[0], input_ids.shape[1], frames, device=spec.device)
    with torch.no_grad():
        inverse = torch.exp(-2 * log_std)
        score = (
            torch.sum(-0.5 * math.log(2 * math.pi) - log_std, 1).unsqueeze(2)
            + torch.matmul((-0.5 * inverse).transpose(1, 2), prior**2)
            + torch.matmul((means * inverse).transpose(1, 2), prior)
            + torch.sum(-0.5 * means**2 * inverse, 1).unsqueeze(2)
        ).cpu().numpy()
        for b in range(input_ids.shape[0]):
            n, t = int(text_lengths[b]), int(frame_lengths[b])
            durations = monotonic_alignment(score[b, :n, :t])
            ends = np.cumsum(durations).astype(int)
            for i, (length, end) in enumerate(zip(durations.astype(int), ends)):
                attention[b, i, end - length : end] = 1

    means = means @ attention
    log_std = log_std @ attention
    kl = log_std - posterior_log_std - 0.5 + 0.5 * (prior - means) ** 2 * torch.exp(-2 * log_std)
    kl_loss = torch.sum(kl * mask) / mask.sum()

    starts = [int(torch.randint(0, max(int(n) - SEGMENT_FRAMES, 0) + 1, (1,))) for n in frame_lengths]
    segments = torch.stack([latents[b, :, s : s + SEGMENT_FRAMES] for b, s in enumerate(starts)])
    return model.decoder(segments), starts, kl_loss


def discriminator_loss(real, fake):
    return sum(torch.mean((1 - r) ** 2) + torch.mean(f**2) for (r, _), (f, _) in zip(real, fake))


def adversarial_losses(real, fake):
    adversarial = sum(torch.mean((1 - f) ** 2) for f, _ in fake)
    matching = sum(
        torch.mean(torch.abs(r.detach() - f)) for (_, rf), (_, ff) in zip(real, fake) for r, f in zip(rf, ff)
    )
    return adversarial, 2 * matching

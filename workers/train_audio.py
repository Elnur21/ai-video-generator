"""Fine-tune the Azerbaijani voice on a dataset. Usage: train_audio.py <config.json>

After every round the voice is tested: it speaks sentences it was not trained on, a speech recogniser
writes down what it hears, and a speaker model compares the voice with the recordings. A new version is
saved only when this score beats the best existing version.
"""
import shutil
import sys
from pathlib import Path

from lib import DEVICE, Speakers, Timer, Whisper, fail_loudly, load_wav

import soundfile
import torch
from transformers import AutoTokenizer, VitsModel

import vits
from studio.common import BASE, BASE_VOICE, emit, error_rate, normalize_az, read_json, write_json
from studio import registry

UNDERSTOOD_CER = 0.25
MIN_GAIN = 0.005
TEST_SENTENCES = [
    "Salam, bu gün hava çox gözəldir.",
    "Azərbaycanın paytaxtı Bakı şəhəridir.",
    "Sabah saat doqquzda iclasımız başlayacaq.",
]


def load_items(folder, tokenizer):
    items = []
    for row in read_json(folder / "items.json", []):
        text = normalize_az(row.get("text", ""))
        if not row.get("use") or not text:
            continue
        audio = torch.from_numpy(load_wav(folder / "clips" / f"{row['id']}.wav"))
        tokens = tokenizer(text, return_tensors="pt").input_ids[0]
        # The alignment needs at least one audio frame per token and a full decoder segment.
        if len(tokens) > 2 and len(audio) // vits.HOP >= max(len(tokens), vits.SEGMENT_FRAMES):
            items.append({"audio": audio, "tokens": tokens, "text": text})
    return items


def make_batch(items):
    audio = torch.nn.utils.rnn.pad_sequence([i["audio"] for i in items], batch_first=True)
    ids = torch.nn.utils.rnn.pad_sequence([i["tokens"] for i in items], batch_first=True)
    mask = torch.nn.utils.rnn.pad_sequence([torch.ones_like(i["tokens"]) for i in items], batch_first=True)
    frames = torch.tensor([len(i["audio"]) // vits.HOP for i in items])
    spec = vits.linear_spectrogram(audio.to(DEVICE))
    return ids.to(DEVICE), mask.to(DEVICE), spec, frames.to(DEVICE), audio.to(DEVICE)


@torch.no_grad()
def speak(model, tokenizer, text):
    model.eval()
    torch.manual_seed(0)
    inputs = tokenizer(normalize_az(text), return_tensors="pt").to(DEVICE)
    wave = model(**inputs).waveform[0].float().cpu()
    return (wave / max(float(wave.abs().max()), 1e-6) * 0.9).numpy()


def evaluate(model, tokenizer, sentences, whisper, speakers, target, sample_dir):
    timer = Timer()
    errors, similarities, spoken, seconds, details = [], [], 0.0, 0.0, []
    for number, sentence in enumerate(sentences):
        started = Timer()
        wave = speak(model, tokenizer, sentence)
        seconds += started.seconds()
        spoken += len(wave) / vits.RATE
        heard, _ = whisper.transcribe(wave)
        errors.append(min(error_rate(sentence, heard), 1.0))
        similarities.append(float(speakers.embed(wave) @ target))
        details.append({"expected": sentence, "heard": heard})
        if sample_dir:
            sample_dir.mkdir(parents=True, exist_ok=True)
            soundfile.write(sample_dir / f"sample-{number + 1}.wav", wave, vits.RATE)
    cer = sum(errors) / len(errors)
    similarity = sum(similarities) / len(similarities)
    return {
        "score": round(0.5 * (1 - cer) + 0.5 * max(similarity, 0), 4),
        "cer": round(cer, 4),
        "similarity": round(similarity, 4),
        "realtime_factor": round(seconds / max(spoken, 0.01), 3),
        "eval_seconds": timer.seconds(),
        "details": details,
    }


def load_voice(folder):
    return VitsModel.from_pretrained(folder, local_files_only=True).to(DEVICE)


def main():
    config = read_json(Path(sys.argv[1]))
    job_dir = Path(sys.argv[1]).parent
    dataset = Path(config["dataset_dir"])
    name = config["name"]
    steps, rounds, batch_size = config["steps"], config["rounds"], config["batch_size"]

    tokenizer = AutoTokenizer.from_pretrained(BASE_VOICE, local_files_only=True)
    items = load_items(dataset, tokenizer)
    if len(items) < 8:
        raise RuntimeError(f"Only {len(items)} usable recordings. At least 8 are needed (50 or more sounds much better).")
    held = max(2, min(len(items) // 8, 8))
    train, test = items[:-held], items[-held:]
    sentences = [i["text"] for i in test] + TEST_SENTENCES
    total_audio = sum(len(i["audio"]) for i in train) / vits.RATE
    emit(message=f"{len(train)} training clips ({total_audio / 60:.1f} min), {held} held out for testing.")

    emit(message="Loading the listening models...")
    whisper = Whisper("turbo")
    speakers = Speakers()
    target = torch.nn.functional.normalize(torch.stack([speakers.embed(i["audio"].numpy()) for i in items[:40]]).mean(0), dim=0)

    base = evaluate(load_voice(BASE_VOICE), tokenizer, sentences, whisper, speakers, target, None)
    best_dir = registry.latest_dir("audios", name)
    start_dir = best_dir or BASE_VOICE
    best = evaluate(load_voice(best_dir), tokenizer, sentences, whisper, speakers, target, None) if best_dir else base
    emit(message=f"Before training: score {best['score']}, CER {best['cer']}, voice similarity {best['similarity']}.")

    model = load_voice(start_dir)
    discriminator = vits.Discriminator()
    saved_d = start_dir / "discriminator.pt"
    if saved_d.is_file():
        discriminator.load_state_dict(torch.load(saved_d, map_location="cpu", weights_only=True))
    else:
        path = BASE / "mms-discriminator" / "full_models" / "azj-script_latin" / "D_100000.pth"
        if not path.is_file():
            raise RuntimeError(f"Discriminator weights are missing: {path}. Run setup_training.ps1.")
        state = torch.load(path, map_location="cpu", weights_only=True)
        discriminator.load_state_dict(state.get("model", state))
    discriminator.to(DEVICE)
    model.duration_predictor.requires_grad_(False)  # see vits.generator_pass

    optimizer_g = torch.optim.AdamW(model.parameters(), lr=config["learning_rate"], betas=(0.8, 0.99), eps=1e-9)
    optimizer_d = torch.optim.AdamW(discriminator.parameters(), lr=config["learning_rate"], betas=(0.8, 0.99), eps=1e-9)

    published, history, order = None, [], []
    total = steps * rounds
    for round_number in range(1, rounds + 1):
        model.train()
        discriminator.train()
        timer = Timer()
        for step in range(1, steps + 1):
            if len(order) < min(batch_size, len(train)):
                order = torch.randperm(len(train)).tolist()
            chosen, order = order[:batch_size], order[batch_size:]
            ids, mask, spec, frames, audio = make_batch([train[i] for i in chosen])
            fake, starts, kl_loss = vits.generator_pass(model, ids, mask, spec, frames)
            length = vits.SEGMENT_FRAMES * vits.HOP
            real = torch.stack([audio[b, s * vits.HOP : s * vits.HOP + length] for b, s in enumerate(starts)]).unsqueeze(1)

            discriminator.requires_grad_(True)
            loss_d = vits.discriminator_loss(discriminator(real), discriminator(fake.detach()))
            optimizer_d.zero_grad()
            loss_d.backward()
            torch.nn.utils.clip_grad_norm_(discriminator.parameters(), 100.0)
            optimizer_d.step()

            discriminator.requires_grad_(False)
            with torch.no_grad():
                real_outputs = discriminator(real)
            adversarial, matching = vits.adversarial_losses(real_outputs, discriminator(fake))
            mel_loss = torch.nn.functional.l1_loss(
                vits.log_mel(vits.linear_spectrogram(fake.squeeze(1))), vits.log_mel(vits.linear_spectrogram(real.squeeze(1)))
            )
            loss_g = adversarial + matching + 45 * mel_loss + kl_loss
            if not torch.isfinite(loss_g):
                raise RuntimeError("Training became unstable (loss is not a number). Lower the learning rate.")
            optimizer_g.zero_grad()
            loss_g.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 100.0)
            optimizer_g.step()

            if step % 10 == 0 or step == steps:
                done = (round_number - 1) * steps + step
                emit(
                    message=f"Round {round_number}/{rounds}, step {step}/{steps}: mel loss {mel_loss.item():.3f}",
                    progress=done / total,
                    metrics={"mel_loss": round(mel_loss.item(), 3), "seconds_per_step": round(timer.seconds() / step, 2)},
                )

        optimizer_g.zero_grad(set_to_none=True)
        optimizer_d.zero_grad(set_to_none=True)
        torch.cuda.empty_cache()
        candidate = job_dir / "candidate"
        shutil.rmtree(candidate, ignore_errors=True)
        emit(message=f"Round {round_number}: testing whether the new voice is understood...")
        result = evaluate(model, tokenizer, sentences, whisper, speakers, target, candidate / "samples")
        improved = result["score"] > best["score"] + MIN_GAIN and result["cer"] <= max(UNDERSTOOD_CER, best["cer"] + 0.02)
        history.append({"round": round_number, "improved": improved, **{k: result[k] for k in ("score", "cer", "similarity")}})
        write_json(job_dir / "history.json", history)
        verdict = "improved" if improved else "not better yet"
        emit(message=f"Round {round_number}: score {result['score']} (best {best['score']}), CER {result['cer']}, "
                     f"similarity {result['similarity']}: {verdict}.")
        if improved:
            model.save_pretrained(candidate)
            tokenizer.save_pretrained(candidate)
            torch.save(discriminator.state_dict(), candidate / "discriminator.pt")
            published = registry.publish("audios", name, candidate, {
                "dataset": config["dataset"], "steps": round_number * steps, "clips": len(train),
                "training_minutes_of_audio": round(total_audio / 60, 2), "metrics": result, "base_metrics": base,
                "previous_score": best["score"],
            })
            best = result
            emit(message=f"Saved models/audios/{name}/{published}.")
        # Stop early only once the voice is both better and clearly understood.
        if published and best["cer"] <= UNDERSTOOD_CER and not config.get("run_all_rounds"):
            break

    shutil.rmtree(job_dir / "candidate", ignore_errors=True)
    message = (f"Finished. New version {published} saved." if published
               else "Finished. No improvement, so no new version was saved. Add more clean recordings or train longer.")
    emit(message=message, progress=1.0, metrics={"score": best["score"], "cer": best["cer"], "similarity": best["similarity"],
                                                  "realtime_factor": best["realtime_factor"], "version": published})


if __name__ == "__main__":
    fail_loudly(main)

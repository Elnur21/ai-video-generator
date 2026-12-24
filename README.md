# Local AI Studio

A local-only Windows admin panel for making videos and for fine-tuning voice and video models on your own recordings. Built for an RTX 3050 Ti with 4 GB VRAM.

## Start

```powershell
.\setup.ps1            # once: ComfyUI, PyTorch, Ollama, FFmpeg, MongoDB
.\setup_training.ps1   # once: speech-to-text, speaker check and voice discriminator (about 6 GB)
.\start.ps1
```

Open <http://127.0.0.1:8765>. The first visit asks you to create the admin password; every later visit needs it.

After an update of the studio, run `.\.venv\Scripts\python.exe -m pip install -r requirements.txt` once.

## The panel

| Page | What it does |
|---|---|
| Dashboard | GPU memory, running job, model versions, and how fast recent jobs were |
| Video generator | Story film, single clip, or a new Azerbaijani voice line, using any trained version |
| Library | Every finished film: watch, edit the post text, send to TikTok or YouTube, delete |
| Autopilot | When and how the daily film is made, and how it is sent |
| Management | On/off switches (all off by default), TikTok and YouTube credentials, log files, admin password, database |
| AI model training | **Video training** and **Audio training** tabs: upload, cut and transcribe, review, train |
| Models | Every saved version with its scores and a sample |
| Jobs | Queue, progress, logs, cancel |

## Autopilot, TikTok and YouTube

Once a day, at a random time in the window you choose, the studio thinks of a new topic, writes the story and films it. The studio must be running; a day when the computer is off is skipped. Everything is off by default. Switches on the **Management** page turn on the daily film, TikTok, YouTube and automatic sending; a switch is refused, with the reason, until what it needs is ready. Without automatic sending the film waits in the Library.

Both need your own free developer app. The steps, with links, are on the **Management** page. In short:

- **YouTube**: Google Cloud project, switch on YouTube Data API v3, user type **Personal**, Desktop client. Google shows the client secret only once. With the user type External, press "Publish app", or the connection ends every 7 days.
- **TikTok**: app in **Sandbox** mode with Login Kit and Content Posting API, redirect address `http://127.0.0.1:8765/tiktok/callback/`, and your account added under Target users. TikTok does not approve apps for private use. Without approval, direct posts are "Only me" and the account must be private; drafts wait in your TikTok inbox until you post them.

**Test connection** on the Management page checks a connection without posting anything. YouTube uploads and direct TikTok posts are labelled as AI-made; for TikTok drafts, switch the label on yourself.

## Database

Switches, autopilot settings and credentials are in MongoDB (database `local_ai_studio`, collection `settings`). `setup_database.ps1` puts a private copy in `mongodb/`; `start.ps1` starts it on 127.0.0.1:27017 and stops it again. Its data is in `data/mongodb/`. If a MongoDB already runs on that port, it is used instead. Another server, such as Atlas, can be entered on the Management page.

Client secrets and sign-ins are encrypted with your Windows account before they are stored. After moving to another computer or Windows account, enter them again. Films, post texts, datasets and job logs stay as files.

## Sign-in

Every page, file and API address needs the admin password, except the sign-in page itself. A sign-in lasts 7 days. Signing out or changing the password ends it in every browser. After 5 wrong passwords in a row the studio waits 30 seconds.

Only a hash of the password is stored, in `data/admin.json`. It is not in MongoDB, because the page that repairs a lost database needs the sign-in too. **Forgotten password:** stop the studio, delete `data/admin.json`, start it and choose a new one. The autopilot works without anyone signed in.

## Log files

The studio writes `logs/info.log` (sign-ins, changes, jobs), `logs/warning.log` (refused requests, wrong passwords, database away) and `logs/error.log` (failed jobs and faults with technical details). Each has an on/off switch on the Management page, on by default and stored in MongoDB (document `logging`: `info`, `warning`, `error`, each true or false). A file is rotated at 5 MB and three old ones are kept. Passwords, keys and sign-in codes are not written.

These switches do not affect the separate logs of ComfyUI and MongoDB in the same folder, or the log of each job in `data/jobs/`.

## Audio training (Azerbaijani)

1. Upload recordings of **one speaker**, without music. 5 minutes is the minimum; 30 minutes or more is much better.
2. Whisper (large-v3 or turbo) cuts the files at pauses and writes the text. Unclear parts are tried a second time, then marked "please check".
3. **Correct the text.** The voice learns exactly what is written.
4. Training fine-tunes Meta's Azerbaijani MMS voice (its sound, not its speaking rhythm). After each round the model speaks held-out sentences, Whisper writes down what it hears (character error rate), and a speaker model compares the voice with your recordings.
5. `score = half understandability + half voice similarity`. A version is saved to `models/audios/<name>/vNNN` only if it beats the best existing one. Otherwise another round runs, up to the limit you set.

## Video training

1. Upload short videos. They are cut into 4-second clips; an Ollama vision model describes each one, and speech in them is transcribed.
2. Correct the descriptions (English works best for the video model).
3. A LoRA is trained on Wan 2.1 VACE 1.3B. A version is saved to `models/videos/<name>/vNNN` only if its error on held-out clips improves. A preview is rendered and a vision model rates how well it matches; a low rating triggers another round.

Put the trigger word in a prompt, or just pick the style in the generator.

## Limits

- 4 GB VRAM means fine-tuning existing models, not training new ones. Up to 5 jobs run at once while at least 8 GB of RAM is free, but they take turns on the GPU.
- Filming takes minutes per shot. Use **Draft** quality to try ideas.
- Video training runs at small resolutions and short clips. It learns a look or subject better than complex motion.
- The Azerbaijani voice is based on Meta MMS, licensed **CC-BY-NC 4.0: non-commercial use only**. Check this before using it at work.
- Only clone voices and faces of people who agreed to it.

## Layout

```
app.py          video generation pipeline
studio/         web server (Flask, run by Waitress), sign-in, logs, job queue, model registry
workers/        transcription and training (run with ComfyUI's Python)
web/            admin panel
data/           your datasets, job logs, database and admin password
logs/           log files
mongodb/        the local database server
models/         audios/ and videos/ versions, _base/ helper models
output/         generated films and speech
```

Everything listens on 127.0.0.1 only and works offline after setup, except TikTok and YouTube, which are off until you connect them.

## Tests

```powershell
$env:PYTHONPATH="."; .\.venv\Scripts\python.exe -m unittest tests/test_app.py tests/test_autopilot.py tests/test_jobs.py tests/test_management.py tests/test_robustness.py tests/test_server.py tests/test_studio.py
```

Browser tests of every page (Playwright with Microsoft Edge). They run on a temporary copy with its own database; AI models, TikTok and YouTube are simulated:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt   # once
$env:PYTHONPATH="."; .\.venv\Scripts\python.exe -m unittest tests.test_browser
```

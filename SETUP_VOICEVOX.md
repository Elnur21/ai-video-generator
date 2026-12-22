# Setting Up Voicevox for Better Audio Quality

## Why Voicevox?
- **Much better voice quality** than Windows built-in TTS
- **Professional-grade** narration
- **Free and open-source**
- **Runs locally** (no internet required after setup)
- **Automatic fallback** - if Voicevox isn't running, Windows TTS is used

## Installation Steps

### Step 1: Download Voicevox
1. Visit: https://voicevox.dev/
2. Click the download button for Windows
3. Download the latest release (e.g., `VOICEVOX-Windows-CPU.zip` or GPU version)

### Step 2: Install Voicevox
1. Extract the ZIP file to a location like `C:\Program Files\VOICEVOX`
2. Run `VOICEVOX.exe`
3. Wait for it to fully load (you should see a window with voice options)

### Step 3: Verify Installation
The app automatically checks for Voicevox on port 50021. When running:
- **Green checkmark** = Voicevox is detected and working
- **Falls back to Windows TTS** = If Voicevox isn't running

## Running Voicevox

### Option A: Manual Start
1. Open `VOICEVOX.exe` before generating videos
2. Keep the window open while the app is running

### Option B: Keep Running in Background
1. Start VOICEVOX and minimize it
2. The app will use it automatically

## Troubleshooting

### "Voicevox not responding"
- Ensure VOICEVOX.exe is running
- Check it started on port 50021
- Restart VOICEVOX.exe if needed

### Audio quality still poor?
- Ensure `requests` library is installed:
  ```
  pip install -r requirements.txt
  ```
- Check that Voicevox completed loading (wait 10-20 seconds after starting)

### Want to use Windows TTS instead?
- Just don't run Voicevox
- The app will automatically use Windows TTS as fallback
- Quality will be lower but it works without additional setup

## Speaker Selection

Currently, all languages use Voicevox speaker ID 2 (default voice). To use different voices:
1. Find the speaker ID in Voicevox UI
2. Update the `LANGUAGES` dictionary in `app.py`
3. Example: Change `"voicevox_id": 2` to your preferred speaker

## Audio Quality Settings

The app now uses:
- **Audio bitrate**: 192 kbps (up from 128 kbps)
- **Audio quality**: High (q:a 4)
- **Voicevox**: Professional voice synthesis

This results in **noticeably better narration quality** compared to the original Windows TTS.

## Performance Impact

- **Voicevox TTS time**: ~2-5 seconds per scene (very fast)
- **Overall video generation**: Still dominated by image generation time (several minutes per scene)
- **Total improvement**: Faster TTS + Better quality audio = Superior final videos

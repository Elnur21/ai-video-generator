# Quick Start Guide - New Features

## 🎬 Generate Your First Video

### Basic Steps (English, Default Audio)
1. Run `.\start.ps1`
2. Open http://127.0.0.1:8765
3. Enter a story title (e.g., "The Lost Key")
4. Click "Create my video"
5. Wait for generation (each scene takes a few minutes)
6. Download your MP4 video!

### With Multi-Language Support
1. Enter your story title
2. **Select your language** from the dropdown:
   - 🇬🇧 English (default)
   - 🇦🇿 Azerbaijani
   - 🇹🇷 Turkish
   - 🇷🇺 Russian
   - 🇫🇷 French
3. Click "Create my video"
4. The entire story will be generated in your chosen language

### For Best Audio Quality (Voicevox)
1. Download and install Voicevox: https://voicevox.dev/
2. Run `VOICEVOX.exe` and wait for it to load
3. Use the app normally - it will automatically use Voicevox
4. Quality improvement: noticeably better narration voice

## 📊 What You Get

Each generated video includes:
- ✅ **5 illustrated scenes** with cinematic camera movement
- ✅ **Professional narration** (Voicevox if running, else Windows TTS)
- ✅ **Character-consistent artwork** across all scenes
- ✅ **1280x720 MP4 video** optimized for playback
- ✅ **Story text files** (JSON and Markdown)
- ✅ **Individual scene artwork** (JPG images)

## 🌍 Language-Specific Features

### English (en)
- Best model support with Qwen
- Professional narration in English
- Use for: Standard storytelling

### Azerbaijani (az)
- Azerbaijani text-to-speech
- Full story in Azerbaijani language
- Use for: Local Azerbaijani audience

### Turkish (tr)
- Turkish narration and story
- Linguistic support for Turkish text
- Use for: Turkish-speaking audience

### Russian (ru)
- Cyrillic support
- Russian language story generation
- Use for: Russian-speaking audience

### French (fr)
- French narration
- Proper French text rendering
- Use for: Francophone audience

## 🎤 Audio Quality Comparison

| Feature | Windows TTS | Voicevox |
|---------|-------------|----------|
| Voice Quality | Basic | Professional |
| Setup | Built-in | Download required |
| Speed | Fast | Very fast |
| Languages | Limited | Good support |
| Bitrate | 128 kbps | 192 kbps |
| Use Case | Quick tests | Professional videos |

## 📁 Output Files

Each video project is saved in `output\<story-name-<date>\`:
```
output/
└── my-story-20240101-120000/
    ├── video.mp4              ← Your final video
    ├── story.md               ← Story as Markdown
    ├── story.json             ← Story as JSON
    ├── scene-01.jpg           ← Scene 1 artwork
    ├── scene-02.jpg           ← Scene 2 artwork
    ├── scene-03.jpg           ← Scene 3 artwork
    ├── scene-04.jpg           ← Scene 4 artwork
    └── scene-05.jpg           ← Scene 5 artwork
```

## ⚡ Performance Tips

### Faster Generation
- Use GPU acceleration (ensure NVIDIA driver is current)
- Smaller Ollama models generate stories faster
- Voicevox TTS is very fast (~2-5 sec per scene)

### Better Quality
- Install Voicevox for professional audio
- Use larger Ollama models for better stories
- Higher CRF values = better quality (but slower)

### Storage
- Each video: ~50-100 MB
- Each scene: ~2-5 MB
- Total per project: ~100-150 MB

## 🐛 Common Issues & Fixes

### "Language not supported by model"
**Solution:** Try a larger Qwen model that supports more languages

### "Voicevox not found, using Windows TTS"
**Solution:** 
1. Download Voicevox from https://voicevox.dev/
2. Run VOICEVOX.exe
3. Try again

### "Story generation failed"
**Solutions:**
1. Ensure Ollama is running: `ollama serve`
2. Check selected model is installed
3. Try a simpler story title
4. Use English if other languages fail

### "Video generation is very slow"
**Normal behavior** - each scene image takes 2-10 minutes depending on GPU
- RTX 3050 Ti: ~5-10 min per scene
- RTX 3080: ~1-3 min per scene
- RTX 4090: ~30 sec per scene

## 🚀 Next Steps

1. ✅ Generate a video in your preferred language
2. ✅ Install Voicevox for better audio
3. ✅ Customize story titles for different genres
4. ✅ Share your videos with others!

## 📚 More Information

- **Detailed improvements:** See [IMPROVEMENTS.md](IMPROVEMENTS.md)
- **Voicevox setup:** See [SETUP_VOICEVOX.md](SETUP_VOICEVOX.md)
- **Full documentation:** See [README.md](README.md)

---

**Happy storytelling! 🎥✨**

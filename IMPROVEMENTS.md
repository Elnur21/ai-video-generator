# Local Story Studio - Improvements

## New Features

### 1. Multi-Language Support (5 Languages)
The studio now supports story generation in 5 languages:
- **English** (en)
- **Azerbaijani** (az)
- **Turkish** (tr)
- **Russian** (ru)
- **French** (fr)

Select your preferred language from the dropdown in the UI before generating a video. The AI will generate the entire story (title, characters, scenes, narration) in your chosen language.

### 2. Enhanced Audio Quality
The app now supports **Voicevox**, a high-quality, local text-to-speech engine:
- **Better voice quality** than Windows TTS
- **Professional-grade** narration
- **Automatic fallback** to Windows TTS if Voicevox is unavailable
- **Audio bitrate** improved to 192 kbps for superior sound

#### Setting up Voicevox:
1. Download Voicevox from: https://voicevox.dev/
2. Install and run Voicevox (it will start on port 50021)
3. The app will automatically detect and use it for TTS
4. If Voicevox is not running, Windows TTS will be used as fallback

### 3. Improved Video Generation
Enhanced video rendering with:
- **Smoother camera movements**: Better zoom pan effect over 8% scale
- **Longer scene duration**: Minimum 4.5 seconds per scene for better pacing
- **Better video encoding**: 
  - Improved bitrate (21 CRF instead of 24) for sharper visuals
  - FastStart enabled for instant playback
  - Proper video re-encoding for smooth transitions
- **Enhanced audio mixing**: 
  - 192 kbps audio instead of 128 kbps
  - Proper audio quality settings (q:a 4)
  - Better pause timing between scenes (1.0 second instead of 0.55)

## Technical Changes

### New Dependencies
- `requests>=2.31.0` - For Voicevox API calls
- `numpy>=1.24.0` - For potential future enhancements

### Code Improvements
1. **Language detection and translation** in story generation prompts
2. **Fallback TTS system** - tries Voicevox first, falls back to Windows TTS
3. **Improved FFmpeg encoding** - better quality, faster processing
4. **Extended scene duration** - more time for narration + visual appreciation

## Performance Tips

1. **For best quality**: Use Voicevox for TTS (requires separate installation)
2. **For faster generation**: Reduce `-crf` values in FFmpeg (20 or lower for faster speed, higher for quality)
3. **For shorter videos**: Adjust minimum duration in `render_video()` function
4. **For different languages**: The model must support the chosen language (Qwen models support multiple languages)

## Troubleshooting

### Voicevox not working?
- Ensure Voicevox is installed and running on port 50021
- Check that `requests` library is installed: `pip install requests`
- The app will automatically fall back to Windows TTS

### Video generation too slow?
- This is normal - each scene image takes several minutes with GPU generation
- Ensure you have a CUDA-capable GPU available
- Check ComfyUI is using GPU acceleration

### Non-English text not generating properly?
- Ensure your chosen Ollama model supports the target language
- Qwen models support: English, Chinese, Japanese, Korean, Azerbaijani, Turkish, Russian, French, etc.
- Try a larger model for better multilingual support

## UI Changes

The generation form now includes a "Language" dropdown with 5 options:
- English
- Azerbaijani (Azərbaycanca)
- Turkish (Türkçe)
- Russian (Русский)
- French (Français)

## Future Enhancements

Potential improvements:
- Voice selection/customization for each language
- Multiple image generation per scene for smooth transitions
- Subtitle generation in the selected language
- Background music/sound effects
- Video duration customization
- Custom transition effects between scenes

# Optional Telegram media

The default is off. Telegram bot chats are not Secret Chats. Only send files cleared for the Telegram and Gemini APIs. Do not submit sensitive material to a free Gemini project. Inline audio, image and PDF input cannot reliably be screened for private content.

- For media input, set **NUDGE_TELEGRAM_MEDIA=1** in Gemini mode with a compatible model. Send JPEG/PNG, PDF, UTF-8 text or a Telegram voice note. The cap is 4 MiB; voice must be 1–120 seconds. Media and its response are not added to Nudge's conversational memory, although Telegram and Gemini have their own data terms. The queue keeps the file reference and caption temporarily. Office documents and actions triggered by voice or images are not supported. Use a typed task/reminder command to act on a voice note.
- For voice output set **NUDGE_TTS_MODEL** only after verifying that the model and usage fit your budget and terms. Install **ffmpeg** with **libopus** and optionally set **NUDGE_TTS_VOICE** if the model supports it. **/say TEXT** asks Gemini to speak your text and sends an Ogg Opus voice note. Voice is not automatic. There is no paid fallback.
- Media responses and file downloads were mocked. PCM-to-Opus conversion ran in a real local FFmpeg process. No live synthesis, model call or Telegram upload was tested.

[Gemini audio](https://aistudio.google.com/docs/audio) · [speech generation](https://aistudio.google.com/docs/speech-generation) · [pricing](https://ai.google.dev/gemini-api/docs/pricing) · [Telegram sendVoice](https://core.telegram.org/bots/api#sendvoice)

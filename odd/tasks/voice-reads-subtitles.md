# voice-reads-subtitles

Objective: with `Nuestra voz`, what is heard is what the subtitles on the screen say, and both go at the speed the viewer picks. Branch `feat/voice-reads-subtitles` from `main` `076cac9`; delivery: one push to `main` once the whole suite passes on Windows. Tests: `.venv/Scripts/python.exe -m pytest` (with `TRADUCTOR_TEST_BASH` for the macOS ones), Node for the extension.

## Specs

- **S1 (same words)** "cuando pongo nuestro voz lee habla pero nodice lo que dicen los subtitulos los dice en partes con palabras similares debria leer lo mismo que tiene el subtitulo". With YouTube's Spanish subtitles on the screen (the video's own, or YouTube's translation), our voice says those words, all of them and in that order, when they are shown.
  - What is not speech is not said: `[Música]`, `♪`, `>>`.
  - Assumption: the subtitles stay YouTube's own (S6 of `spanish-first`), so it is the voice that changes.
  - Assumption: with no Spanish subtitles to read (switched off and never loaded, or a video without any) the voice goes on with the app's own reading and translation, as before; when they appear in the middle of a dub, the voice goes on with them from the next sentence.
  - The voice is still picked after who speaks (S4 of `spanish-first`).
- **S2 (every speed)** "si usamos nuestra voz y ponemos 1,25x dberia acompañar esa velocidad tanto los subtitulos como nuestra voz y asi todas la velocidades". From 0.25x to 2x our voice goes as fast as the video, at its own pitch, also when the speed changes in the middle of a sentence, and stays with the subtitles.

## Tasks

- [ ] **T1** (S2) | Route: inline | The voice at the video's speed below 1x too.
- [ ] **T2** (S1) | Route: inline | Extension: YouTube's subtitles as shown reach the app, and whether they are on.
- [ ] **T3** (S1) | Route: inline | App: sentences made of the subtitles shown, read by our voice; taken up in the middle of a dub.
- [ ] **T4** (S1, S2) | Route: inline | A real video in a real browser at 1x, 1.25x and others; README; publication.

## Log

- **L1** (2026-12-26, user, verbatim): "anda todo vien solo que cuando pongo nuestro voz lee habla pero nodice lo que dicen los subtitulos los dice en partes con palabras similares debria leer lo mismo que tiene el subtitulo se entiende / 2) si usamos nuestra voz y ponemos 1,25x dberia acompañar esa velocidad tanto los subtitulos como nuestra voz y asi todas la velocidades se enteinde"
- **L2** (2026-12-26, cause of S1). The two texts never were the same one: the subtitles are YouTube's reading of the sound and YouTube's translation, while the voice said the app's own reading (Whisper) and its own translation (NLLB). The extension sees YouTube's translated answer go by and dropped it on purpose (`caption_sniffer.js`). Asked by the app itself, YouTube refuses the translation (`IpBlocked`) and gives only tracks that are in Spanish already; an ordinary browser window gets both. The translated answer gives every word its own time.
- **L3** (2026-12-26, cause of S2). Above 1x the voice already goes at the video's speed (`mac-pill` S11); below 1x it kept its own pace on purpose, which this request changes.

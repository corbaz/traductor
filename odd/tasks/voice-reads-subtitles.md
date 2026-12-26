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

- [x] **T1** (S2) | Route: inline | `c2da528` | The voice at the video's speed below 1x too.
- [x] **T2** (S1) | Route: inline | `5e66ac5` | Extension: YouTube's subtitles as shown reach the app, and whether they are on.
- [x] **T3** (S1) | Route: inline | `c2da528` | App: sentences made of the subtitles shown, read by our voice; taken up in the middle of a dub.
- [x] **T4** (S1, S2) | Route: inline | `91cece2` | A real video in a real browser at 1x, 1.25x and others; README; publication.
- [x] **T5** (S1, found on the way) | Route: inline | `91cece2` | An advertisement is never taken for the video.
- [x] **T6** (S1, found on the way) | Route: inline | last commit | Subtitles that YouTube answers with nothing are asked for again.

## Log

- **L1** (2026-12-26, user, verbatim): "anda todo vien solo que cuando pongo nuestro voz lee habla pero nodice lo que dicen los subtitulos los dice en partes con palabras similares debria leer lo mismo que tiene el subtitulo se entiende / 2) si usamos nuestra voz y ponemos 1,25x dberia acompañar esa velocidad tanto los subtitulos como nuestra voz y asi todas la velocidades se enteinde"
- **L2** (2026-12-26, cause of S1). The two texts never were the same one: the subtitles are YouTube's reading of the sound and YouTube's translation, while the voice said the app's own reading (Whisper) and its own translation (NLLB). The extension sees YouTube's translated answer go by and dropped it on purpose (`caption_sniffer.js`). Asked by the app itself, YouTube refuses the translation (`IpBlocked`) and gives only tracks that are in Spanish already; an ordinary browser window gets both. The translated answer gives every word its own time.
- **L3** (2026-12-26, cause of S2). Above 1x the voice already goes at the video's speed (`mac-pill` S11); below 1x it kept its own pace on purpose, which this request changes.
- **L4** (2026-12-26, T1). RED: 8 failed (lengths and places at 0.25x, 0.5x and 0.75x, a change from 1.25x to 0.75x, the message). `speech_at_speed` chains two filters under 0.5x, the slowest one goes. GREEN with every earlier speed test.
- **L5** (2026-12-26, T2, T3). The page script keeps the subtitles as shown and tells them marked as a translation; the app keeps them apart from the captions of the video's own language. Found and fixed: captions in any language but Spanish were stored as English (a German track would have been translated as English). Sentences are made of the lines word by word: on the real Spanish tracks of two videos (594 and 226 lines) the words come out the same and in order, no sentence starts more than 1.2 s late and the voice is sped up 1.23 times at the median. The translator and the reader are loaded only when something has to be translated or read, so a computer that cannot download them can still hear the subtitles read.
- **L6** (2026-12-26, T5, found in the real trial). YouTube plays advertisements in the same `<video>`. In the middle of a dub, or before the next video of a running dub, the app took the advertisement for the video: it stopped it and spoke the first sentences over it. Asked for by hand during one, our voice stopped it and gave up. Now the extension tells the video as stopped where it was, leaves the advertisement to play, and holds the video when it begins; the app gives YouTube its time to load the subtitles once the advertisement is over. RED seen for every check but one.
- **L7** (2026-12-26, real trial). Chromium with the extension and the app's bridge, dub and offline voice on ports of their own, no sound played: `piFzI2TU0eI` at 1x, 1.25x, 0.5x and 2x and `dQZQOSHqdCc` at 1x, 0.75x, 1.5x and 0.25x, the speed changed with the pill's arrows. 19 sentences said, all 19 with the very words of the subtitles, begun within 0.1 s of their time except right after a change of speed (1.6 s of video at most, at 2x). Both waited for advertisements longer than a minute. Neither the reader nor the translator was loaded.
- **L8** (2026-12-26, T6, found in the real trial). On videos in English with automatic captions only, YouTube answered the first request for their translation with 16 bytes and nothing in them (6 videos of 6): the player had asked, without its `pot`, before it was ready. No subtitles were ever shown then, and our voice had none to read. Told to `reload`, the player repeats that very request; its track let go and chosen again, it asks anew and gets them, 1 to 2 s later (6 s on a video of four hours). Asked again after 0.8, 1.5, 3, 6 and 12 s, never more than five times a video.
- **L9** (2026-12-26, real trial with YouTube's translation). `zjkBMFhNj_g` at 1x, 1.25x and 0.75x and `EWvNQjAaOHw` at 1x, 1.75x, 0.5x and 1.25x: 22 sentences said, all 22 with the very words of the translated subtitles, begun within 0.3 s of their time but for three short ones in a row (1.2 s at most). The dub was on 6 s after it was asked for, with neither the reader nor the translator loaded.
- **L10** (limits). An advertisement in the middle of a video, and subtitles that appear in the middle of a dub, were simulated only. No sound was played in the trials. Not run on macOS.

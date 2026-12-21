"""Direct yt-dlp YouTube audio-track loader + rolling full-sentence Whisper transcriber.

Bypasses YouTube timedtext HTTP 429 / IpBlocked completely and enables studio-clean,
clock-synced, full-sentence dubbing even on YouTube videos with zero subtitles!
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import wave

import numpy as np
from platformdirs import user_cache_dir

from traductor.adapters.ml.glossary import extract_video_context
from traductor.adapters.youtube.transcript_fetcher import (
    RawSubtitleCue,
    extract_youtube_video_id,
)

_SENTENCE_END_CHARS = (".", "!", "?")
_CLAUSE_END_CHARS = (",", ";", ":", "—")


@dataclass
class YouTubeAudioTrackSession:
    video_id: str
    title: str
    audio_path: Path
    duration_sec: float
    whisper_prompt: str
    protected_terms: list[str]
    source_lang: str


def build_sentence_cues_from_words(
    words: list[tuple[str, float, float]],
    offset_sec: float = 0.0,
    max_cue_sec: float = 7.6,
    pause_break_sec: float = 0.65,
) -> list[RawSubtitleCue]:
    """Group Whisper word-level timestamps strictly at full sentence boundaries (never mid-clause)."""
    if not words:
        return []

    cues: list[RawSubtitleCue] = []
    buf_words: list[str] = []
    cur_start: float | None = None
    cur_end: float = 0.0

    def _flush() -> None:
        nonlocal buf_words, cur_start
        if not buf_words or cur_start is None:
            return
        text = " ".join(w.strip() for w in buf_words if w.strip())
        text = " ".join(text.split())
        if text:
            s = max(0.0, round(offset_sec + cur_start, 3))
            e = max(s + 0.35, round(offset_sec + cur_end, 3))
            cues.append(RawSubtitleCue(start_sec=s, end_sec=e, text=text))
        buf_words = []
        cur_start = None

    for raw_word, w_start, w_end in words:
        token = raw_word.strip()
        if not token:
            continue
        if cur_start is None:
            cur_start = float(w_start)
        else:
            gap = float(w_start) - cur_end
            if gap >= pause_break_sec and (cur_end - cur_start) >= 1.8:
                _flush()
                cur_start = float(w_start)

        if buf_words and token.startswith(("-", "'", ",", ".", "!", "?", ";", ":")):
            buf_words[-1] = buf_words[-1] + token
        else:
            buf_words.append(token)
        cur_end = max(cur_start + 0.05, float(w_end))
        span = cur_end - cur_start

        if token.endswith(_SENTENCE_END_CHARS):
            _flush()
        elif span >= max_cue_sec * 0.78 and token.endswith(_CLAUSE_END_CHARS):
            _flush()
        elif span >= max_cue_sec and len(buf_words) >= 8:
            _flush()

    _flush()
    return cues


def merge_rolling_cues(
    existing: list[RawSubtitleCue],
    incoming: list[RawSubtitleCue],
    overlap_tol_sec: float = 0.85,
) -> list[RawSubtitleCue]:
    """Merge cues from overlapping rolling ASR windows, discarding duplicated boundary cues."""
    if not existing:
        return list(incoming)
    if not incoming:
        return list(existing)

    merged = list(existing)
    last_end = merged[-1].end_sec
    last_norm = _norm_cmp(merged[-1].text)
    recent_norms = {_norm_cmp(c.text) for c in merged[-4:]}

    for cue in incoming:
        norm = _norm_cmp(cue.text)
        if not norm:
            continue
        if cue.end_sec <= last_end - overlap_tol_sec:
            continue
        if norm == last_norm or norm in recent_norms:
            continue
        if last_norm and (norm.startswith(last_norm[:24]) or last_norm.endswith(norm[-24:])):
            if len(norm) <= len(last_norm) + 8 and cue.start_sec <= last_end + 0.5:
                continue
        if cue.start_sec < last_end - 0.15:
            adjusted_start = round(max(cue.start_sec, last_end), 3)
            if cue.end_sec - adjusted_start < 0.35:
                continue
            cue = RawSubtitleCue(start_sec=adjusted_start, end_sec=cue.end_sec, text=cue.text)
        merged.append(cue)
        last_end = cue.end_sec
        last_norm = norm
        recent_norms.add(norm)
    return merged


def _norm_cmp(text: str) -> str:
    return "".join(ch.lower() for ch in text if ch.isalnum() or ch.isspace()).strip()


def decode_audio_slice_16k(audio_path: Path, start_sec: float, duration_sec: float) -> np.ndarray:
    """Decode [start_sec, start_sec + duration_sec] of any audio file to 16 kHz mono float32 via ffmpeg."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError("ffmpeg is required for direct YouTube audio-track transcription.")

    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, float(start_sec)):.3f}",
        "-t",
        f"{max(0.5, float(duration_sec)):.3f}",
        "-i",
        str(audio_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-f",
        "wav",
        "pipe:1",
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    proc = subprocess.run(cmd, capture_output=True, check=False, timeout=25, creationflags=creationflags)
    if proc.returncode != 0 or len(proc.stdout) <= 44:
        return np.empty(0, dtype=np.float32)

    # Parse WAV bytes safely (ffmpeg may include extra header chunks)
    with wave.open(io.BytesIO(proc.stdout), "rb") as wf:
        raw = wf.readframes(wf.getnframes())
    if not raw:
        return np.empty(0, dtype=np.float32)
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


# The folder of downloaded tracks is held under this size: those used longest ago go first.
CACHE_LIMIT_BYTES = 400 * 1024 * 1024
# A track's file is named after its video and its language; nothing else is ever removed.
_TRACK_STEM_RE = re.compile(r"^[\w-]{11}_(en|es)$")
_UNFINISHED_SUFFIXES = (".part", ".ytdl")


class YoutubeAudioTrackTranscriber:
    """Downloads YouTube's lightweight original audio track (1s) and transcribes rolling windows."""

    def __init__(self, cache_dir: Path | None = None, cache_limit_bytes: int = CACHE_LIMIT_BYTES) -> None:
        base = cache_dir or (Path(user_cache_dir("traductor", appauthor=False)) / "yt_audio")
        try:
            base.mkdir(parents=True, exist_ok=True)
        except OSError:
            base = Path(tempfile.gettempdir()) / "traductor_yt_audio"
            base.mkdir(parents=True, exist_ok=True)
        self._cache_dir = base
        self._cache_limit_bytes = int(cache_limit_bytes)
        self._lock = threading.Lock()
        self._sessions: dict[str, YouTubeAudioTrackSession] = {}
        # One lock per track: whoever asks for a track that is being downloaded waits for it.
        self._fetching: dict[str, threading.Lock] = {}

    def fetch_metadata_and_audio(
        self,
        youtube_url: str,
        source_lang: str = "en",
    ) -> YouTubeAudioTrackSession:
        """Download lightweight original-language audio (~5-6 MB in ~1s) and extract metadata glossary.

        A track is downloaded once: asked for again, or by somebody else while it downloads, the
        same one is handed over. A download that fails is tried again by whoever asks next.
        """
        vid = extract_youtube_video_id(youtube_url)
        if not vid:
            raise ValueError(f"Invalid YouTube URL: {youtube_url}")
        norm_lang = "es" if str(source_lang).lower().startswith("es") else "en"
        key = f"{vid}:{norm_lang}"

        with self._lock:
            fetching = self._fetching.setdefault(key, threading.Lock())
        with fetching:
            with self._lock:
                existing = self._sessions.get(key)
            if existing is not None and existing.audio_path.exists():
                self._used_now(existing.audio_path)
                return existing
            session = self._download(vid, norm_lang)
            with self._lock:
                self._sessions[key] = session
            self._used_now(session.audio_path)
            self._hold_under_size(keep=session.audio_path)
            return session

    @staticmethod
    def _used_now(track: Path) -> None:
        try:
            os.utime(track, None)
        except OSError:
            pass

    def _hold_under_size(self, keep: Path) -> None:
        """Remove the tracks used longest ago while the folder is over its size; never ``keep``.

        Tidying up never fails a fetch: a folder that cannot be looked through is left as it is.
        """
        try:
            found = list(self._cache_dir.iterdir())
        except OSError:
            return
        tracks: list[tuple[float, int, Path]] = []
        for path in found:
            if path.suffix.lower() in _UNFINISHED_SUFFIXES or not _TRACK_STEM_RE.match(path.stem):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            tracks.append((stat.st_mtime, stat.st_size, path))
        held = 0
        for _used_at, size, path in sorted(tracks, key=lambda t: t[0], reverse=True):
            if path == keep or held + size <= self._cache_limit_bytes:
                held += size
                continue
            try:
                path.unlink()
            except OSError:
                pass  # in use right now: it goes another time

    def _download(self, vid: str, norm_lang: str) -> YouTubeAudioTrackSession:
        import yt_dlp

        out_tmpl = str(self._cache_dir / f"{vid}_{norm_lang}.%(ext)s")
        # Prefer lightweight original m4a/opus (~49 kbps) matching source language when available
        fmt_selector = (
            f"worstaudio[language^={norm_lang}][ext=m4a]/"
            f"worstaudio[language^={norm_lang}]/"
            f"139-7/139/worstaudio[ext=m4a]/worstaudio"
        )
        opts = {
            "quiet": True,
            "no_warnings": True,
            "format": fmt_selector,
            "outtmpl": out_tmpl,
            "overwrites": False,
            "noplaylist": True,
            # Dated when it was downloaded, not after the server's copy: the folder is held under
            # its size by removing what was used longest ago.
            "updatetime": False,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=True)

        candidates = sorted(
            self._cache_dir.glob(f"{vid}_{norm_lang}.*"),
            key=lambda p: p.stat().st_size if p.exists() else 0,
            reverse=True,
        )
        candidates = [p for p in candidates if p.suffix.lower() not in (".part", ".ytdl")]
        if not candidates:
            raise RuntimeError(f"Could not download YouTube audio track for '{vid}'.")

        title = str((info or {}).get("title") or "")
        tags = list((info or {}).get("tags") or [])
        chapters = list((info or {}).get("chapters") or [])
        duration = float((info or {}).get("duration") or 0.0)
        prompt, protected = extract_video_context(title=title, tags=tags, chapters=chapters)

        return YouTubeAudioTrackSession(
            video_id=vid,
            title=title,
            audio_path=candidates[0],
            duration_sec=duration,
            whisper_prompt=prompt,
            protected_terms=protected,
            source_lang=norm_lang,
        )

    def fetch_metadata_only(self, youtube_url: str) -> tuple[str, list[str]]:
        """Lightweight metadata-only lookup (no download) returning (whisper_prompt, protected_terms)."""
        vid = extract_youtube_video_id(youtube_url)
        if not vid:
            return "", []
        with self._lock:
            for key, sess in self._sessions.items():
                if key.startswith(f"{vid}:"):
                    return sess.whisper_prompt, list(sess.protected_terms)
        try:
            import yt_dlp

            with yt_dlp.YoutubeDL(
                {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True}
            ) as ydl:
                info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)
            return extract_video_context(
                title=str((info or {}).get("title") or ""),
                tags=list((info or {}).get("tags") or []),
                chapters=list((info or {}).get("chapters") or []),
            )
        except Exception:
            return "", []

    def read_audio(
        self,
        session: YouTubeAudioTrackSession,
        start_sec: float,
        window_sec: float,
    ) -> np.ndarray:
        """The track's sound in [start_sec, start_sec + window_sec]: 16 kHz mono float32."""
        # A dub reads its track for as long as the video lasts: in use, so not one to remove.
        self._used_now(session.audio_path)
        return decode_audio_slice_16k(session.audio_path, start_sec, window_sec)

    def transcribe_window(
        self,
        session: YouTubeAudioTrackSession,
        asr: object,
        start_sec: float,
        window_sec: float = 28.0,
    ) -> list[RawSubtitleCue]:
        """Transcribe [start_sec, start_sec + window_sec] into full-sentence cues."""
        audio_16k = self.read_audio(session, start_sec, window_sec)
        if audio_16k.size < 3200:
            return []
        if hasattr(asr, "transcribe_window_with_timestamps"):
            return asr.transcribe_window_with_timestamps(  # type: ignore[attr-defined]
                audio_16k,
                source_lang=session.source_lang,
                initial_prompt=session.whisper_prompt,
                offset_sec=start_sec,
            )
        return []

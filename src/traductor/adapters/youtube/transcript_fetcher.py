"""Fetches, deduplicates, and coalesces YouTube English transcripts (.srt / timed cues)."""

from __future__ import annotations

from dataclasses import dataclass
import html
from pathlib import Path
import re
import tempfile
import threading
from urllib.parse import parse_qs, urlparse

_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_SRT_TIMING_RE = re.compile(
    r"(?P<sh>\d{1,2}):(?P<sm>\d{2}):(?P<ss>\d{2})[.,](?P<sms>\d{1,3})"
    r"\s*-->\s*"
    r"(?P<eh>\d{1,2}):(?P<em>\d{2}):(?P<es>\d{2})[.,](?P<ems>\d{1,3})"
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_STAGE_NOISE_RE = re.compile(
    r"(\[(?:music|applause|laughter|instrumental|intro|outro|cheering)\]"
    r"|\((?:music|applause|laughter|instrumental)\)"
    r"|[♪♫♬]+)",
    re.IGNORECASE,
)
_MULTI_SPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class RawSubtitleCue:
    start_sec: float
    end_sec: float
    text: str


@dataclass(frozen=True)
class SubtitleSegment:
    index: int
    start_sec: float
    end_sec: float
    english_text: str


def extract_youtube_video_id(url_or_id: str) -> str | None:
    candidate = url_or_id.strip()
    if not candidate:
        return None
    if _YT_ID_RE.match(candidate):
        return candidate

    lowered = candidate.lower()
    if not lowered.startswith(("http://", "https://")) and any(
        lowered.startswith(prefix)
        for prefix in (
            "youtube.com/",
            "www.youtube.com/",
            "m.youtube.com/",
            "music.youtube.com/",
            "youtu.be/",
        )
    ):
        candidate = f"https://{candidate}"

    try:
        parsed = urlparse(candidate)
    except Exception:
        return None

    host = (parsed.netloc or "").lower()
    path = parsed.path or ""

    if "youtu.be" in host:
        vid = path.strip("/").split("/")[0]
        return vid if _YT_ID_RE.match(vid) else None

    if "youtube.com" in host or "youtube-nocookie.com" in host:
        qs = parse_qs(parsed.query)
        if "v" in qs and qs["v"]:
            vid = qs["v"][0]
            if _YT_ID_RE.match(vid):
                return vid
        parts = [p for p in path.strip("/").split("/") if p]
        if len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v"):
            vid = parts[1]
            if _YT_ID_RE.match(vid):
                return vid
    return None


def _clean_cue_text(raw: str) -> str:
    unescaped = html.unescape(raw)
    no_html = _HTML_TAG_RE.sub(" ", unescaped)
    no_stage = _STAGE_NOISE_RE.sub(" ", no_html)
    return _MULTI_SPACE_RE.sub(" ", no_stage).strip()


def _parse_ts(h: str, m: str, s: str, ms: str) -> float:
    millis = int(ms.ljust(3, "0")[:3])
    return int(h) * 3600.0 + int(m) * 60.0 + int(s) + millis / 1000.0


def parse_srt_or_vtt_cues(raw_text: str) -> list[RawSubtitleCue]:
    """Parse standard .srt or WebVTT content into raw timed cues."""
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", normalized)
    cues: list[RawSubtitleCue] = []

    for block in blocks:
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        if not lines or lines[0].upper().startswith("WEBVTT"):
            continue

        timing_idx = -1
        match = None
        for idx, line in enumerate(lines):
            m = _SRT_TIMING_RE.search(line)
            if m is not None:
                timing_idx = idx
                match = m
                break
        if match is None or timing_idx < 0:
            continue

        start_sec = _parse_ts(
            match.group("sh"),
            match.group("sm"),
            match.group("ss"),
            match.group("sms"),
        )
        end_sec = _parse_ts(
            match.group("eh"),
            match.group("em"),
            match.group("es"),
            match.group("ems"),
        )
        text_lines = lines[timing_idx + 1 :]
        if not text_lines:
            continue

        cleaned = _clean_cue_text(" ".join(text_lines))
        if cleaned:
            cues.append(
                RawSubtitleCue(
                    start_sec=start_sec,
                    end_sec=max(start_sec + 0.2, end_sec),
                    text=cleaned,
                )
            )
    return cues


def _strip_rolling_overlap(prev_text: str, next_text: str) -> str:
    """Remove duplicated prefix in next_text caused by YouTube rolling 2-line auto-captions."""
    if not prev_text or not next_text:
        return next_text
    prev_words = prev_text.split()
    next_words = next_text.split()
    max_overlap = min(len(prev_words), len(next_words), 14)
    for k in range(max_overlap, 0, -1):
        if [w.lower() for w in prev_words[-k:]] == [w.lower() for w in next_words[:k]]:
            return " ".join(next_words[k:]).strip()
    return next_text


def coalesce_subtitle_cues(
    raw_cues: list[RawSubtitleCue],
    target_min_seconds: float = 3.0,
    target_max_seconds: float = 8.2,
    silence_break_seconds: float = 0.55,
) -> list[SubtitleSegment]:
    """Clamp overlapping YouTube display durations and merge fragments into whole sentences."""
    if not raw_cues:
        return []

    ordered = sorted(raw_cues, key=lambda c: c.start_sec)
    deduped_raw: list[RawSubtitleCue] = []
    last_full_text = ""

    for cue in ordered:
        cleaned = _clean_cue_text(cue.text)
        if not cleaned:
            continue
        delta_text = _strip_rolling_overlap(last_full_text, cleaned)
        last_full_text = cleaned
        if not delta_text:
            continue
        deduped_raw.append(
            RawSubtitleCue(
                start_sec=cue.start_sec,
                end_sec=max(cue.start_sec + 0.25, cue.end_sec),
                text=delta_text,
            )
        )

    if not deduped_raw:
        return []

    # Crucial fix: YouTube timedtext reports ~4.5s on-screen display duration even when the next
    # spoken fragment starts 1.5s later. Clamp end_sec to next cue's start_sec so true speech
    # durations are used when merging complete grammatical sentences!
    deduped: list[RawSubtitleCue] = []
    for i, cue in enumerate(deduped_raw):
        clamped_end = cue.end_sec
        if i + 1 < len(deduped_raw):
            nxt_start = deduped_raw[i + 1].start_sec
            if nxt_start > cue.start_sec + 0.12:
                clamped_end = min(clamped_end, nxt_start)
        deduped.append(
            RawSubtitleCue(
                start_sec=cue.start_sec,
                end_sec=max(cue.start_sec + 0.20, clamped_end),
                text=cue.text,
            )
        )

    segments: list[SubtitleSegment] = []
    cur_start = deduped[0].start_sec
    cur_end = deduped[0].end_sec
    cur_parts: list[str] = [deduped[0].text]

    def _flush() -> None:
        text = _MULTI_SPACE_RE.sub(" ", " ".join(cur_parts)).strip()
        if text:
            segments.append(
                SubtitleSegment(
                    index=len(segments),
                    start_sec=round(cur_start, 3),
                    end_sec=round(max(cur_start + 0.4, cur_end), 3),
                    english_text=text,
                )
            )

    for nxt in deduped[1:]:
        gap = nxt.start_sec - cur_end
        cur_dur = cur_end - cur_start
        nxt_dur = nxt.end_sec - nxt.start_sec
        joined_so_far = " ".join(cur_parts).strip()
        ends_sentence = joined_so_far.endswith((".", "!", "?"))
        ends_clause = joined_so_far.endswith((",", ";", ":", "—", "-"))

        should_split = (
            gap >= silence_break_seconds
            or (ends_sentence and (cur_dur >= target_min_seconds or gap >= 0.25))
            or (ends_clause and cur_dur >= target_max_seconds * 0.72)
            or (cur_dur + nxt_dur > target_max_seconds and cur_dur >= 2.2)
        )

        if should_split:
            _flush()
            cur_start = nxt.start_sec
            cur_end = nxt.end_sec
            cur_parts = [nxt.text]
        else:
            cur_parts.append(nxt.text)
            cur_end = max(cur_end, nxt.end_sec)

    _flush()
    return segments


class YoutubeTranscriptFetcher:
    """Resolves a YouTube URL or active video title and downloads timed cues with RAM caching."""

    def __init__(self) -> None:
        self._cache_lock = threading.Lock()
        self._cue_cache: dict[tuple[str, str], list[RawSubtitleCue]] = {}

    @staticmethod
    def _ytdlp_lang_list(source_lang: str) -> list[str]:
        # Single canonical language code — NEVER use 'en.*' / 'es.*' wildcards which download
        # multiple tracks (en-orig, en-US, en-GB...) and trigger YouTube HTTP 429 rate limits!
        return ["es"] if str(source_lang).lower().startswith("es") else ["en"]

    def resolve_video_id(
        self,
        url_or_title_query: str,
        expected_duration_sec: float | None = None,
    ) -> str:
        direct_id = extract_youtube_video_id(url_or_title_query)
        if direct_id:
            return direct_id

        query = url_or_title_query.strip()
        if not query:
            raise ValueError(
                "No YouTube URL or active YouTube video title detected. "
                "Copy or paste the YouTube video link."
            )

        import yt_dlp

        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": True,
            "skip_download": True,
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"ytsearch4:{query}", download=False)
            entries = list(info.get("entries") or [])
            if not entries:
                raise ValueError(f"Could not locate YouTube video matching '{query}'.")

            if expected_duration_sec and expected_duration_sec > 5.0:
                best = min(
                    entries,
                    key=lambda e: abs(float(e.get("duration") or 0.0) - expected_duration_sec),
                )
                if best.get("id"):
                    return str(best["id"])

            return str(entries[0]["id"])

    def fetch_cues(
        self,
        youtube_url_or_query: str,
        source_lang: str = "en",
        expected_duration_sec: float | None = None,
    ) -> list[RawSubtitleCue]:
        lang_code = "es" if str(source_lang).lower().startswith("es") else "en"
        video_id = self.resolve_video_id(youtube_url_or_query, expected_duration_sec)

        cache_key = (video_id, lang_code)
        with self._cache_lock:
            cached = self._cue_cache.get(cache_key)
            if cached:
                return list(cached)

        # Primary fast path (~0.6s): youtube-transcript-api
        cues: list[RawSubtitleCue] = []
        try:
            cues = self._fetch_via_transcript_api(video_id, source_lang=lang_code)
        except Exception:
            cues = []

        # Fallback path: yt-dlp single-track subtitle download (.srt / .vtt)
        if not cues:
            cues = self._fetch_via_ytdlp(video_id, source_lang=lang_code)
        if not cues:
            lang_label = "Spanish" if lang_code == "es" else "English"
            raise RuntimeError(
                f"YouTube video '{video_id}' has no {lang_label} subtitles/captions available."
            )

        with self._cache_lock:
            if len(self._cue_cache) >= 64:
                oldest = next(iter(self._cue_cache))
                self._cue_cache.pop(oldest, None)
            self._cue_cache[cache_key] = list(cues)
        return cues

    def fetch_english_cues(
        self,
        youtube_url_or_query: str,
        expected_duration_sec: float | None = None,
    ) -> list[RawSubtitleCue]:
        return self.fetch_cues(
            youtube_url_or_query,
            source_lang="en",
            expected_duration_sec=expected_duration_sec,
        )

    @staticmethod
    def _fetch_via_transcript_api(
        video_id: str,
        source_lang: str = "en",
    ) -> list[RawSubtitleCue]:
        from youtube_transcript_api import YouTubeTranscriptApi

        api = YouTubeTranscriptApi()
        preferred = (
            ("es", "es-419", "es-ES", "es-MX", "es-AR", "es-US")
            if source_lang == "es"
            else ("en", "en-US", "en-GB", "en-CA", "en-AU")
        )
        try:
            fetched = api.fetch(video_id, languages=preferred)
        except Exception:
            t_list = api.list(video_id)
            transcript = next(iter(t_list))
            fetched = transcript.translate(source_lang).fetch()

        cues: list[RawSubtitleCue] = []
        for item in fetched:
            text = _clean_cue_text(str(item.text))
            if not text:
                continue
            start = float(item.start)
            dur = max(0.25, float(item.duration))
            cues.append(RawSubtitleCue(start_sec=start, end_sec=start + dur, text=text))
        return cues

    @staticmethod
    def _fetch_via_ytdlp(video_id: str, source_lang: str = "en") -> list[RawSubtitleCue]:
        import yt_dlp

        url = f"https://www.youtube.com/watch?v={video_id}"
        lang_globs = YoutubeTranscriptFetcher._ytdlp_lang_list(source_lang)
        with tempfile.TemporaryDirectory(prefix="traductor_ytsub_") as tmp_dir:
            out_tmpl = str(Path(tmp_dir) / "%(id)s.%(ext)s")
            opts = {
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "writesubtitles": True,
                "writeautomaticsub": True,
                "subtitleslangs": lang_globs,
                "subtitlesformat": "srt/vtt/best",
                "outtmpl": out_tmpl,
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])

            sub_files = sorted(
                p
                for p in Path(tmp_dir).iterdir()
                if p.suffix.lower() in (".srt", ".vtt")
            )
            if not sub_files:
                return []
            raw_content = sub_files[0].read_text(encoding="utf-8", errors="replace")
            return parse_srt_or_vtt_cues(raw_content)

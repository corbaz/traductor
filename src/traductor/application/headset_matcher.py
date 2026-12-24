"""Pairs headset speaker and microphone endpoints and discovers silent capture sinks."""

from __future__ import annotations

import re
from typing import Iterable

from traductor.domain.models import AudioEndpoint, CaptureSink, HeadsetProfile

_VIRTUAL_SINK_KEYWORDS: tuple[str, ...] = (
    "vb-audio",
    "cable input",
    "cable output",
    "blackhole",
    "soundflower",
    "virtual audio",
    "virtual cable",
    "voicemeeter",
)

_PAREN_HARDWARE_RE = re.compile(r"\(([^()]+)\)\s*$")
_LEADING_INDEX_RE = re.compile(r"^\d+\s*-\s*")
_LOOPBACK_SUFFIX_RE = re.compile(r"\s*\[loopback\]\s*$", re.IGNORECASE)
_ROLE_PREFIX_RE = re.compile(
    r"^(altavoces|auriculares(?:\s+con\s+micr[oó]fono)?|micr[oó]fono|speakers|headphones|headset|microphone|line|salida|entrada)\s*",
    re.IGNORECASE,
)
_MULTI_SPACE_RE = re.compile(r"\s+")
_HEADSET_WORDS = ("headset", "headphone", "auricular", "airpods", "buds")
_SPEAKER_WORDS = ("speaker", "altavoz", "altavoces")


def is_virtual_audio_device(endpoint: AudioEndpoint) -> bool:
    if endpoint.is_virtual_sink:
        return True
    lowered = endpoint.name.lower()
    return any(keyword in lowered for keyword in _VIRTUAL_SINK_KEYWORDS)


def extract_hardware_token(device_name: str) -> str:
    """Extract normalized hardware name shared between output and microphone endpoints."""
    cleaned = _LOOPBACK_SUFFIX_RE.sub("", device_name).strip()
    match = _PAREN_HARDWARE_RE.search(cleaned)
    if match:
        inner = _LEADING_INDEX_RE.sub("", match.group(1).strip())
        inner = _MULTI_SPACE_RE.sub(" ", inner).strip()
        if inner:
            return inner
    stripped = _ROLE_PREFIX_RE.sub("", cleaned).strip(" -()")
    stripped = _LEADING_INDEX_RE.sub("", stripped).strip()
    stripped = _MULTI_SPACE_RE.sub(" ", stripped).strip()
    return stripped or _MULTI_SPACE_RE.sub(" ", cleaned)


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "headset"


def _headset_priority(display_name: str, has_mic: bool) -> tuple[int, str]:
    lowered = display_name.lower()
    headset_hint = any(
        kw in lowered
        for kw in (*_HEADSET_WORDS, "usb", "g432", "gaming")
    )
    score = 0
    if has_mic:
        score -= 2
    if headset_hint:
        score -= 1
    return (score, lowered)


def is_headset(profile: HeadsetProfile) -> bool:
    """Whether this output is worn, not a speaker or a screen, as its names and microphone tell.

    macOS gives a Bluetooth headset's bare name ("MINISO X15PRO"): only its microphone tells it.
    """
    names = f"{profile.display_name} {profile.output_device_name}".lower()
    if any(word in names for word in _HEADSET_WORDS):
        return True
    return profile.has_paired_microphone and not any(word in names for word in _SPEAKER_WORDS)


def match_headset_profiles(endpoints: Iterable[AudioEndpoint]) -> list[HeadsetProfile]:
    """Group physical playback endpoints with their matching microphone endpoints."""
    endpoint_list = list(endpoints)
    outputs = [
        ep
        for ep in endpoint_list
        if ep.is_output and not ep.is_loopback and not is_virtual_audio_device(ep)
    ]
    inputs = [
        ep
        for ep in endpoint_list
        if ep.is_input and not ep.is_loopback and not is_virtual_audio_device(ep)
    ]

    mic_by_token: dict[str, AudioEndpoint] = {}
    for mic in inputs:
        token_key = extract_hardware_token(mic.name).lower()
        if token_key not in mic_by_token:
            mic_by_token[token_key] = mic

    profiles: list[HeadsetProfile] = []
    seen_output_tokens: set[str] = set()

    for out in outputs:
        hw_name = extract_hardware_token(out.name)
        token_key = hw_name.lower()
        if token_key in seen_output_tokens:
            continue
        seen_output_tokens.add(token_key)

        paired_mic = mic_by_token.get(token_key)
        if paired_mic is None:
            # Fuzzy containment match for Bluetooth/USB devices with slight naming suffixes
            for cand_key, cand_mic in mic_by_token.items():
                if len(token_key) >= 4 and (token_key in cand_key or cand_key in token_key):
                    paired_mic = cand_mic
                    break

        profiles.append(
            HeadsetProfile(
                profile_id=_slugify(hw_name),
                display_name=hw_name,
                output_device_id=out.id,
                output_device_name=out.name,
                mic_device_id=paired_mic.id if paired_mic else None,
                mic_device_name=paired_mic.name if paired_mic else None,
                system_output_device_id=out.system_device_id,
            )
        )

    profiles.sort(key=lambda p: _headset_priority(p.display_name, p.has_paired_microphone))
    return profiles


def detect_newly_connected_profile(
    previous: list[HeadsetProfile],
    current: list[HeadsetProfile],
) -> HeadsetProfile | None:
    """Return the first headset profile present in `current` that was absent in `previous`."""
    if not previous or not current:
        return None
    prev_ids = {p.profile_id for p in previous}
    for candidate in current:
        if candidate.profile_id not in prev_ids:
            return candidate
    return None


def _virtual_sink_rank(name: str) -> int:
    lowered = name.lower()
    # Prefer standard stereo 'CABLE Input' over multichannel 'CABLE In 16ch'
    if "cable input" in lowered or "blackhole 2ch" in lowered:
        return 0
    return 1


def _virtual_cable_family(name: str) -> str:
    lowered = name.lower()
    if "vb-audio" in lowered or "cable input" in lowered or "cable output" in lowered:
        match = _PAREN_HARDWARE_RE.search(name)
        return match.group(1).strip().lower() if match else "vb-audio-virtual-cable"
    if "blackhole" in lowered:
        return lowered.strip()
    if "soundflower" in lowered:
        return lowered.strip()
    return extract_hardware_token(name).lower()


def discover_capture_sinks(
    endpoints: Iterable[AudioEndpoint],
    excluded_output_id: str | None = None,
    excluded_output_name: str | None = None,
) -> list[CaptureSink]:
    """Discover silent virtual audio cables first, then secondary WASAPI loopback endpoints."""
    endpoint_list = list(endpoints)
    excluded_token = (
        extract_hardware_token(excluded_output_name).lower() if excluded_output_name else None
    )

    def _is_excluded(out_ep: AudioEndpoint) -> bool:
        if excluded_output_id and out_ep.id == excluded_output_id:
            return True
        if excluded_token and extract_hardware_token(out_ep.name).lower() == excluded_token:
            return True
        return False

    virtual_outputs = sorted(
        [
            ep
            for ep in endpoint_list
            if ep.is_output
            and not ep.is_loopback
            and is_virtual_audio_device(ep)
            and not _is_excluded(ep)
        ],
        key=lambda ep: (_virtual_sink_rank(ep.name), ep.name.lower()),
    )
    virtual_inputs = [
        ep
        for ep in endpoint_list
        if ep.is_input and not ep.is_loopback and is_virtual_audio_device(ep)
    ]

    sinks: list[CaptureSink] = []
    used_output_ids: set[str] = set()

    for v_out in virtual_outputs:
        family = _virtual_cable_family(v_out.name)
        matching_in = next(
            (v_in for v_in in virtual_inputs if _virtual_cable_family(v_in.name) == family),
            None,
        )
        if matching_in is not None:
            sinks.append(
                CaptureSink(
                    sink_output_id=v_out.id,
                    sink_output_name=v_out.name,
                    capture_input_id=matching_in.id,
                    capture_input_name=matching_in.name,
                    mode="virtual_cable",
                    system_sink_output_id=v_out.system_device_id,
                )
            )
            used_output_ids.add(v_out.id)

    # Secondary WASAPI Loopback fallback sinks on Windows (zero-driver silent endpoints)
    loopback_inputs = [ep for ep in endpoint_list if ep.is_input and ep.is_loopback]
    physical_outputs = [
        ep
        for ep in endpoint_list
        if ep.is_output and not ep.is_loopback and ep.id not in used_output_ids and not _is_excluded(ep)
    ]

    for p_out in physical_outputs:
        base_out = _LOOPBACK_SUFFIX_RE.sub("", p_out.name).strip().lower()
        matching_loop = next(
            (
                lb
                for lb in loopback_inputs
                if _LOOPBACK_SUFFIX_RE.sub("", lb.name).strip().lower() == base_out
            ),
            None,
        )
        if matching_loop is not None:
            sinks.append(
                CaptureSink(
                    sink_output_id=p_out.id,
                    sink_output_name=p_out.name,
                    capture_input_id=matching_loop.id,
                    capture_input_name=matching_loop.name,
                    mode="wasapi_loopback",
                    system_sink_output_id=p_out.system_device_id,
                )
            )

    return sinks

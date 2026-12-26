"""Sentences for our voice out of the subtitles on the screen: the same words, at their own time.

A line of subtitles is cut where it fits the screen, not where a sentence ends, and stays there
while the next one is already being said. Read line by line it would sound chopped; here its words
get the time they are said at, and are put together again into sentences. No word is changed, added
or left out, except the marks that nobody says (``[Música]``, ``♪``, ``>>``).
"""

from __future__ import annotations

from collections.abc import Sequence
import re

from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue, SubtitleSegment

_NOT_SPEECH_RE = re.compile(
    r"\[[^\[\]]{0,60}\]|\((?:música|aplausos|risas|music|applause|laughter)\)|[♪♫♬]+|>>+",
    re.IGNORECASE,
)
_INVISIBLE_RE = re.compile("[\u200b-\u200f\u2060\ufeff]")
_DASH_OF_A_SPEAKER_RE = re.compile(r"^[-–—](?=[^\W\d_]|[¿¡\"«“])")
_SENTENCE_END_RE = re.compile(r"[.!?…][\"'»”’)\]]*$")
_CLAUSE_END_RE = re.compile(r"[,;:—][\"'»”’)\]]*$")
# "Sr.", "EE. UU.", "1.": too short to be a sentence, the full stop is the word's own.
_SHORT_WORD_WITH_STOP_RE = re.compile(r"^(?:[A-ZÁÉÍÓÚÑ][A-Za-záéíóúñ]{0,3}|\d{1,2})\.$")
_SHORT_ANSWERS = frozenset({"sí.", "no.", "ya.", "ok.", "bien.", "claro."})

# The longest stretch said in one breath, and the silence that ends one.
_BREATH_SEC = 7.6
_PAUSE_SEC = 0.65
# Nobody speaks slower than this: a line that stays longer on the screen is followed by silence.
_SLOWEST_CHAR_SEC = 0.13
# Words a breath does not end on: they belong with what comes after them.
_LEAN_ON_THE_NEXT = frozenset(
    "a al ante bajo como con cuando de del desde donde el en entre es esa ese esta este ha han hasta "
    "la las lo los más me mi muy ni no nos o para pero por porque que se si sin sobre son su sus te "
    "tu u un una unas unos y ya".split()
)

_Word = tuple[str, float, float]


def _timed_words(cues: Sequence[RawSubtitleCue]) -> list[_Word]:
    """Every word said, with when it begins and ends: each line's time shared out by letters."""
    ordered = sorted(cues, key=lambda cue: cue.start_sec)
    words: list[_Word] = []
    for index, cue in enumerate(ordered):
        said: list[str] = []
        for word in _NOT_SPEECH_RE.sub(" ", _INVISIBLE_RE.sub("", cue.text)).split():
            if not said or _SENTENCE_END_RE.search(said[-1]):
                word = _DASH_OF_A_SPEAKER_RE.sub("", word)  # where somebody begins to speak
            if word not in ("-", "–", "—"):
                said.append(word)
        if not said:
            continue
        letters = sum(len(w) + 1 for w in said)
        end = min(cue.end_sec, cue.start_sec + max(0.6, letters * _SLOWEST_CHAR_SEC))
        if index + 1 < len(ordered) and ordered[index + 1].start_sec > cue.start_sec + 0.12:
            end = min(end, ordered[index + 1].start_sec)
        per_letter = max(0.05, end - cue.start_sec) / letters
        at = cue.start_sec
        for word in said:
            until = at + (len(word) + 1) * per_letter
            words.append((word, at, until))
            at = until
    return words


def _ends_sentence(word: str) -> bool:
    if not _SENTENCE_END_RE.search(word):
        return False
    return not _SHORT_WORD_WITH_STOP_RE.match(word) or word.lower() in _SHORT_ANSWERS


def _end_of_breath(words: Sequence[_Word]) -> int:
    """How many of the words that no longer fit in one breath are said in it: up to the last comma
    of its second half, or else up to a word that does not lean on the next one."""
    for count in range(len(words), len(words) // 2, -1):
        if _CLAUSE_END_RE.search(words[count - 1][0]):
            return count
    for count in range(len(words), len(words) // 2, -1):
        if words[count - 1][0].lower() not in _LEAN_ON_THE_NEXT:
            return count
    return len(words)


def sentences_from_subtitles(cues: Sequence[RawSubtitleCue]) -> list[SubtitleSegment]:
    """What our voice says of these subtitles, sentence by sentence, each at its own time."""
    sentences: list[SubtitleSegment] = []
    breath: list[_Word] = []

    def _say(count: int) -> None:
        said = breath[:count]
        del breath[:count]
        if said:
            sentences.append(
                SubtitleSegment(
                    index=len(sentences),
                    start_sec=round(said[0][1], 3),
                    end_sec=round(max(said[0][1] + 0.35, said[-1][2]), 3),
                    english_text=" ".join(word for word, _, _ in said),
                )
            )

    for word in _timed_words(cues):
        if breath and word[1] - breath[-1][2] >= _PAUSE_SEC:
            _say(len(breath))
        breath.append(word)
        lasted = word[2] - breath[0][1]
        if _ends_sentence(word[0]) or (lasted >= _BREATH_SEC * 0.75 and _CLAUSE_END_RE.search(word[0])):
            _say(len(breath))
        elif lasted >= _BREATH_SEC:
            _say(_end_of_breath(breath))
    _say(len(breath))
    return sentences

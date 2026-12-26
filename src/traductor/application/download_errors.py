"""Tells a download the network's web filter stopped from any other that fails."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager

# Hugging Face, and the network that serves its files, sign every answer with one of these. A page
# without any of them was written by something between this computer and them.
_SIGNATURES = (
    "x-request-id",
    "x-error-code",
    "x-error-message",
    "x-amz-cf-id",
    "x-amz-request-id",
)


class DownloadBlockedError(RuntimeError):
    """The network's web filter does not let the models be downloaded."""


@contextmanager
def naming_a_web_filter() -> Iterator[None]:
    """Run a download; when a web filter refuses it, raise an error that says so.

    huggingface_hub reads that refusal as a token without permissions, which sends whoever reads
    it the wrong way. Every other error passes as it came.
    """
    try:
        yield
    except Exception as exc:
        message = _what_the_filter_did(exc)
        if message is None:
            raise
        raise DownloadBlockedError(message) from exc


def _what_the_filter_did(error: BaseException) -> str | None:
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        refusal = _refusal(current)
        if refusal is not None:
            status, headers, address = refusal
            if status == 403 and _written_by_a_filter(headers):
                return _message(headers, address)
        current = current.__cause__
    return None


def _refusal(error: BaseException) -> tuple[int, Mapping[str, str], str] | None:
    """The status, headers and address of an HTTP refusal, from huggingface_hub or from urllib."""
    response = getattr(error, "response", None)
    if response is not None:
        return response.status_code, response.headers, str(response.url)
    headers = getattr(error, "headers", None)
    if headers is not None:
        return getattr(error, "code", 0), headers, str(getattr(error, "url", ""))
    return None


def _written_by_a_filter(headers: Mapping[str, str]) -> bool:
    is_a_page = str(headers.get("content-type") or "").lower().startswith("text/html")
    return is_a_page and not any(headers.get(name) for name in _SIGNATURES)


def _message(headers: Mapping[str, str], address: str) -> str:
    name = str(headers.get("server") or "").split("/")[0].strip()
    who = f"The web filter of this network ({name})" if name else "The web filter of this network"
    return (
        f"{who} does not let Traductor download its offline models. "
        "Nothing is wrong with Traductor or with your account.\n"
        "Whoever manages this computer or its network can allow huggingface.co and *.hf.co.\n"
        "YouTube's own sound and its Spanish track do not need these models.\n"
        f"Detail: 403 from {address}"
    )

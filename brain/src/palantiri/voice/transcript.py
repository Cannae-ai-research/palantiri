"""Transcript hygiene: noise-tag cleaning, stop words and spoken languages."""

from __future__ import annotations

import re
import unicodedata

_TAGS = re.compile(r"\[[^\[\]]*\]|\([^()]*\)|\*[^*]*\*|[♪♫]+")


def clean(text: str) -> str:
    """Drop `[BLANK_AUDIO]`, `(coughing)`, `*laughs*`, music marks; '' if nothing real is left."""
    if not isinstance(text, str):
        return ""
    s = _TAGS.sub(" ", text)
    if not any(unicodedata.category(c)[0] in "LN" for c in s):
        return ""
    return " ".join(s.split())


def normalize(text: str) -> str:
    s = text.replace("’", "'").lower()
    s = "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")
    s = "".join(" " if unicodedata.category(c).startswith("P") and c not in "'-" else c for c in s)
    return " ".join(s.split()).strip(" '-")


_POLITE = [normalize(w) for w in ("hey", "ok", "okay", "please", "palantiri", "s'il te plait", "por favor",
                                  "bitte", "من فضلك")]

_STOP_WORDS = (
    "stop", "stop it", "stop now", "stop that", "stop stop", "cancel", "cancel that", "cancel it", "abort",
    "halt", "never mind", "nevermind", "freeze",
    "arrête", "arrete", "arrêtez", "arretez", "arrête-toi", "arrête toi", "arrête ça", "stoppe", "annule",
    "annuler",
    "para", "pare", "detente", "alto", "cancela", "basta", "parar",
    "stopp", "abbrechen", "aufhören", "hör auf",
    "توقف", "وقف", "قف", "أوقف", "اوقف", "كفى", "إلغاء", "الغاء", "ألغ", "الغ",
    "रुको", "बंद करो", "रुक जाओ",
    "停", "停止", "停下", "别动", "取消",
    "止めて", "やめて", "ストップ", "止まれ",
    "멈춰", "그만", "정지",
    "стоп", "остановись", "хватит", "отмена",
)
STOP_SET = frozenset(normalize(w) for w in _STOP_WORDS)


def _strip_polite(s: str) -> str:
    changed = True
    while changed and s:
        changed = False
        for w in _POLITE:
            if s.startswith(w + " "):
                s = s[len(w):].strip(" '-")
                changed = True
            elif s.endswith(" " + w):
                s = s[: -len(w)].strip(" '-")
                changed = True
    return s


def is_stop(text: str) -> bool:
    """True if the whole utterance is a stop word ("stop", "please cancel", "arrête ça")."""
    s = _strip_polite(normalize(clean(text)))
    if not s:
        return False
    if s in STOP_SET:
        return True
    toks = s.split()
    return 2 <= len(toks) <= 3 and len(set(toks)) == 1 and toks[0] in STOP_SET


# What Whisper "hears" in noise, breathing or silence (it was trained on
# subtitles). In Live mode a whole utterance that is only one of these is noise.
_HALLUCINATIONS = (
    "you", "thank you for watching", "thanks for watching", "thank you for watching and see you next time",
    "please subscribe", "subscribe", "like and subscribe", "see you next time", "see you in the next video",
    "subtitles by the amara org community", "transcribed by", "uh", "um", "hmm", "mm", "mhm", "ah", "oh", "so",
    "bye", "beep", "music", "applause", "silence", "sous-titrage st' 501", "sous-titres realises par",
    "untertitel im auftrag des zdf", "ご視聴ありがとうございました", "продолжение следует",
)
_HALLUCINATION_SET = frozenset(normalize(w) for w in _HALLUCINATIONS)


def is_noise(text: str) -> bool:
    """True if the transcript is empty or a known Whisper hallucination."""
    s = normalize(clean(text))
    return not s or s in _HALLUCINATION_SET


LANGUAGES = {
    "en": "English", "es": "Spanish", "fr": "French", "de": "German", "pt": "Portuguese", "ar": "Arabic",
    "hi": "Hindi", "zh": "Chinese", "ja": "Japanese", "ko": "Korean", "ru": "Russian", "it": "Italian",
    "nl": "Dutch", "pl": "Polish", "tr": "Turkish", "uk": "Ukrainian",
}


def normalize_language(code: str | None) -> str:
    s = (code or "").strip().lower().replace("_", "-")
    if s in ("", "auto", "detect"):
        return ""
    s = s.split("-", 1)[0]
    if not re.fullmatch(r"[a-z]{2,3}", s):
        raise ValueError(f"unknown language {code!r}: use an ISO 639-1 code such as es, fr or pt-BR, or auto")
    return s


def language_name(code: str) -> str:
    return LANGUAGES.get(code, code)

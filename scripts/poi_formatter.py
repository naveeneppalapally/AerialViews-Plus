#!/usr/bin/env python3
"""Format raw YouTube titles into concise, factual Apple-TV-style POI labels."""

from __future__ import annotations

import re
import unicodedata

# Small-caps Unicode block used in clickbait YouTube titles (e.g., "NORWAY ɴ", "Lugano ʜ")
_SMALL_CAPS_CHARS = "ᴀʙᴄᴅᴇғɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡʏᴢ"
_SMALL_CAPS_MAP = str.maketrans(_SMALL_CAPS_CHARS, "abcdefghijklmnopqrstuvwyz")

_PRESERVE_ACRONYMS = {"ISS", "USA", "UK", "US", "NYC", "LA", "UAE", "TV", "NZ"}
_LOWERCASE_JOINERS = {"and", "or", "of", "in", "on", "at", "by", "for", "to", "from", "with", "the", "over", "under", "near", "into"}

_INVISIBLE_RE = re.compile(r"[\u200B-\u200D\uFEFF\uFE0E\uFE0F]+")
# Strip emojis / flag regional indicators / pictographs while preserving Latin accented letters.
_EMOJI_RE = re.compile(
    r"[\U0001F1E0-\U0001F1FF\U0001F300-\U0001FAFF\u2600-\u27BF\u2300-\u23FF]+",
)
_STRAY_SMALL_CAPS_RE = re.compile(r"(?:^|\s)[ᴀʙᴄᴅᴇғɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡʏᴢ]+(?=\s|$)")
_HASHTAG_RE = re.compile(r"#\w+\b")
_CAMERA_RE = re.compile(
    r",?\s*(?:filmed\s+on|shot\s+on|captured\s+with)\s+[^|—–/]+|"
    r"\b(?:dji\s+(?:mini|mavic|air|avata|inspire|osmo|action|pocket)(?:\s+\w+){0,3}|mavic\s+\d(?:\s+pro)?|"
    r"gopro(?:\s+hero\s*\d*)?|sony\s+a7\w*|red\s+v[-\s]?raptor|fpv\s+drone)\b",
    re.I,
)
_PARENS_NOISE_RE = re.compile(
    r"[\(\[][^)\]]*(?:4k|5k|6k|8k|12k|16k|uhd|hdr|dolby|oled|no\s+sound|no\s+music|no\s+ads|no\s+talk|"
    r"filmed\s+on|shot\s+on|real\s+time|realtime|remastered|loop|hz|demo|special\s+tv|minute|min|hour|hr|drone|footage)[^)\]]*[\)\]]",
    re.I,
)
_RES_FPS_RE = re.compile(
    r"\b(?:in\s+)?(?:\d+\s*k\s+)?(?:video\s+)?ultra\s*hd\b|"
    r"\b(?:in\s+)?(?:2|4|5|6|8|12|16)\s*k(?:\s*(?:hdr\d*\+?|uhd|dolby\s*vision))?\b|"
    r"\buhd(?:\s*hdr)?\b|\bhdr\d*\+?\b|\bdolby\s*vision\b|\boled(?:\s+(?:tv|display))?(?:\s+(?:test|demo|showcase))?\b|"
    r"\b(?:24|25|30|50|60|120|240)\s*(?:fps|p)\b",
    re.I,
)
_DURATION_PREFIX_RE = re.compile(
    r"^(?:(?:one|two|three|four|five|six|seven|eight|nine|ten|\d+)\s+(?:hours?|hrs?|minutes?|mins?)\s+(?:to\s+yourself|of)\b\s*[|—–\-•~:\s]*)",
    re.I,
)
_PROMO_PHRASES_RE = re.compile(
    r"\b(?:"
    r"the\s+most\s+(?:beautiful|stunning|scenic|amazing|breathtaking|incredible|spectacular)\s+(?:places?|views?|cities?|coastlines?|spots?)(?:\s+in)?|"
    r"most\s+(?:beautiful|stunning|scenic|amazing|breathtaking|incredible|spectacular)(?:\s+(?:places?|views?|cities?|coastlines?))?|"
    r"as\s+you['’]?ve\s+never\s+seen\s+it|you['’]?ll\s+want\s+to\s+explore|"
    r"hidden\s+gems\s*(?:&|and)?\s*(?:wonders)?|beyond\s+the\s+tourist\s+trail|"
    r"vistas\s+incr[ií]veis(?:\s+de\s+drone(?:\s+em)?)?|"
    r"to\s+escape\s+daily\s+life|visual\s+(?:journey|escape|symphony)|virtual\s+(?:walk|tour|drive)|"
    r"a\s+(?:quiet|ultimate|magical|breathtaking|peaceful|relaxing)?\s*escape(?:\s+into\s+nature)?|"
    r"no\s+(?:ads(?:\s+mid-video)?|talk(?:ing)?|music|sound|ai)|"
    r"with\s+(?:interesting\s+facts|real\s+(?:nature\s+)?sounds?|natural\s+sounds?|calm(?:ing)?\s+music|"
    r"relaxing\s+(?:piano|music|sounds?)|peaceful\s+music|epic\s+tunes|nature\s+sounds?)|"
    r"for\s+(?:deep\s+sleep|sleep|study|focus|meditation|relaxation|stress\s+relief|yoga|anxiety|calm|zen)|"
    r"relaxing\s+(?:nature\s+sounds|wildlife\s+film|animal\s+video|drone\s+film|scenery|music|piano|film|video)|"
    r"(?:calming|soothing|peaceful|healing|gentle|ambient)\s+(?:nature\s+|forest\s+|ocean\s+|winter\s+|piano\s+)?(?:music|sounds?|ambience|film)|"
    r"cinematic\s+(?:drone|aerial|nature|wildlife)?\s*(?:journey|experience|film|footage|tour|video|flight|views?)|"
    r"(?:a\s+)?drone\s+experience(?:\s+with\s+epic\s+tunes)?|"
    r"drone\s+(?:footage|views?|tour|journey|experience|reel|video)|aerial\s+(?:footage|views?|tour|journey|film|video)|"
    r"flying\s+over\s+(?:the\s+)?|soaring\s+over\s+(?:the\s+)?|from\s+above|"
    r"screen\s*saver|tv\s*demo|special\s+tv\s+demo|display\s+test|tv\s+art|stock\s+footage|"
    r"remastered|compilation|real\s+time|unseen\s+views?|real\s+iss\s+views?"
    r")\b",
    re.I,
)
_TRAIL_WORDS_RE = re.compile(
    r"\b(?:stunning|amazing|breathtaking|incredible|spectacular|unbelievable|magical|wonderful|"
    r"ultimate|relaxing|calming|soothing|healing|peaceful|meditation|sleep|zen|piano|music|"
    r"scenic|cinematic|footage|video|videos|film|subscribe|demo|showcase|premiere)\b",
    re.I,
)
_SERIES_YEAR_RE = re.compile(
    r"(?:[-—–]\s*)?(?:Africa\s+)?#\d+\b|(?:[-—–]\s*)?(?:Ep|Episode|Part|Pt)\.?\s*\d+\b|\b(?:in\s+)?20[12]\d\b",
    re.I,
)
_EMPTY_BRACKETS_RE = re.compile(r"\(\s*[,&+\-/\s]*\)|\[\s*[,&+\-/\s]*\]")
_TRAILING_JOINER_RE = re.compile(r"[,:\-&/!+\s]+$|\s+(?:in|of|with|and|or|&|for|by|to|the|a|an|at|on|em)$", re.I)
_LEADING_JOINER_RE = re.compile(r"^[,:\-&/!+\s]+|^(?:in|of|with|and|or|&|for|by|to|at|on)\s+", re.I)
_MULTI_SPACE_RE = re.compile(r"\s+")
_GENERIC_NOISE_CLAUSES = {
    "drone",
    "cinematic",
    "cinematic drone",
    "drone footage",
    "aerial",
    "aerial footage",
    "drone tour",
    "aerial tour",
    "timelapse",
    "time-lapse",
    "travel",
    "nature",
    "scenic",
    "real time",
    "loop",
    "fpv",
}


def _smart_word_case(word: str, is_first: bool) -> str:
    if not word:
        return word
    # Preserve apostrophes/hyphens internally cleanly while fixing ALL-CAPS tokens
    letters = re.sub(r"[^A-Za-z]", "", word)
    if letters and letters.upper() in _PRESERVE_ACRONYMS and word.isupper():
        return letters.upper() + word[len(letters) :] if word.isalpha() else word
    low = word.lower()
    if not is_first and low in _LOWERCASE_JOINERS:
        return low
    if word.isupper() and len(letters) > 1:
        # Handle hyphenated words or apostrophes gracefully (e.g. DUNN'S -> Dunn's)
        parts = word.split("-")
        fixed = []
        for idx, p in enumerate(parts):
            fixed.append(p[:1].upper() + p[1:].lower() if p else p)
        return "-".join(fixed)
    return word


def _fix_capitalization(text: str) -> str:
    words = text.split(" ")
    return " ".join(_smart_word_case(w, idx == 0 or words[idx - 1] in ("-", "–")) for idx, w in enumerate(words))


def _dedupe_clauses(clauses: list[str]) -> list[str]:
    kept: list[str] = []
    for c in clauses:
        clow = c.lower()
        if any(clow == k.lower() for k in kept):
            continue
        # Skip a clause if an already-kept clause strictly contains it or vice-versa when trivial
        kept.append(c)
    return kept


def needs_poi_rewrite(title: str) -> bool:
    """Return True if a title looks noisy, promotional, truncated, or contains non-ASCII clutter."""
    if not title or not title.strip():
        return True
    if "—" in title or len(title) > 55:
        return True
    if _EMOJI_RE.search(title) or _HASHTAG_RE.search(title) or _RES_FPS_RE.search(title) or _PROMO_PHRASES_RE.search(title):
        return True
    if any(ch in title for ch in _SMALL_CAPS_CHARS) or " | " in title or " : " in title:
        return True
    if title.endswith((" in", " of", " em", " the", " and", " &", ":", "-")):
        return True
    # Check ALL-CAPS words > 3 letters that are not acronyms
    for w in re.findall(r"\b[A-Z]{4,}\b", title):
        if w not in _PRESERVE_ACRONYMS:
            return True
    return False


def format_poi_title(raw_title: str) -> str:
    """Transform a YouTube video title into a concise, factual Apple-TV-style POI title."""
    original = (raw_title or "").strip()
    if not original:
        return ""

    text = unicodedata.normalize("NFC", original)
    text = _INVISIBLE_RE.sub(" ", text)
    text = _STRAY_SMALL_CAPS_RE.sub(" ", text)
    text = text.translate(_SMALL_CAPS_MAP)
    text = _EMOJI_RE.sub(" ", text)
    text = _HASHTAG_RE.sub(" ", text)
    text = text.replace("™", "").replace("®", "").replace("：", ": ").replace("｜", " | ")
    text = text.replace("—", " - ").replace("–", " - ")

    for rx in (_PARENS_NOISE_RE, _CAMERA_RE, _DURATION_PREFIX_RE, _RES_FPS_RE, _PROMO_PHRASES_RE, _SERIES_YEAR_RE):
        text = rx.sub(" ", text)
    text = re.sub(r"['’]s(?=\s*(?:$|[|•~⎸:/\-]))", "", text)

    # Remove standalone promotional adjectives only when other meaningful words remain
    stripped_adj = _TRAIL_WORDS_RE.sub(" ", text)
    if len(re.sub(r"[^A-Za-z0-9]", "", stripped_adj)) >= 4:
        text = stripped_adj

    text = _EMPTY_BRACKETS_RE.sub(" ", text)
    text = re.sub(r"\s*:\s*(?=[|\-]|$)", " ", text)

    raw_clauses = re.split(r"\s*[|•~⎸/]+\s*|\s+-\s+", text)
    cleaned_clauses: list[str] = []
    for part in raw_clauses:
        c = _EMPTY_BRACKETS_RE.sub(" ", part)
        c = re.sub(r"\s*:\s+", ": ", c)
        c = _MULTI_SPACE_RE.sub(" ", c).strip(" ,.-:&/!+|")
        prev = None
        while prev != c:
            prev = c
            c = _TRAILING_JOINER_RE.sub("", _LEADING_JOINER_RE.sub("", c)).strip(" ,.-:&/!+|")
        if len(c) > 2 and c.lower() not in _GENERIC_NOISE_CLAUSES:
            cleaned_clauses.append(_fix_capitalization(c))

    cleaned_clauses = _dedupe_clauses(cleaned_clauses)
    if not cleaned_clauses:
        fallback = original.replace("—", " - ").replace("–", " - ")
        fallback = _MULTI_SPACE_RE.sub(" ", fallback).strip(" ,.-:&/!+|")
        return _fix_capitalization(fallback)

    result = " - ".join(cleaned_clauses[:2])
    if len(result) > 60 and len(cleaned_clauses) >= 2:
        result = cleaned_clauses[0]
    result = _MULTI_SPACE_RE.sub(" ", result).strip(" ,.-:&/!+|")
    return result

# Copyright © 2025 Ed Nutting
# SPDX-License-Identifier: MIT
# See LICENSE file for details

"""
Script parsing module that handles three representations of script text:
1. Raw tokens - tokens as they appear in rendered HTML (after Markdown processing)
2. Speakable words - words as they would be spoken (with punctuation expanded)
3. HTML rendering - with word indices mapping back to raw tokens

This ensures the speech tracker and UI highlighting stay in sync even when
punctuation is spoken aloud (e.g., "&" as "and", "<" as "less than").
"""

import re
from dataclasses import dataclass, field
from functools import lru_cache
from html import escape as html_escape
from html.parser import HTMLParser

import markdown

from .number_expander import get_number_expansions, is_number_token

# Regex to match YAML frontmatter: starts at beginning of string with ---,
# followed by any content, closed by --- on its own line.
_FRONTMATTER_RE = re.compile(r'\A---[ \t]*\r?\n(.*?\r?\n)?---[ \t]*\r?\n', re.DOTALL)


def strip_frontmatter(text: str) -> str:
    """Remove YAML frontmatter from the beginning of a Markdown document.

    Frontmatter is delimited by ``---`` on the first line and a closing
    ``---`` on its own line.  Everything between (and including) these
    delimiters is stripped so that it is not rendered or spoken.
    """
    return _FRONTMATTER_RE.sub('', text)

# A camera mark: "[camera: Wide]" (a camera's name in multicam), "[camera: 2]" (its number there) or "[camera: auto]", straight before
# the words it belongs to. While multicam's Auto chooses the live camera, it cuts there when the reader gets to those words. It is
# never read, counted or matched: in the HTML it is an element with nothing in it, which the screens draw a label in.
# "[language: Spanish]" says that what comes next, to the end of the paragraph or "[language: English]", is in another language,
# whose words the recogniser doesn't have (other_language.py).
# "[lights: Thunderstorm]" brings on a look saved in multicam, "[lights: blue]" or "[lights: breathe on Shelf]" what multicam reads in it, "[lights: Thunderstorm, 4 seconds]" over that long, and "[flash]" is one
# burst of light that goes back to how it was.
SCRIPT_MARK = re.compile(r"\[[ \t]*(?:(?:camera|language|lights)[ \t]*:[ \t]*([^\[\]\n]{1,120}?)|flash)[ \t]*\](?!\()", re.IGNORECASE)
_SECONDS = re.compile(r"^(.+?)[ \t]*,[ \t]*(?:over[ \t]+)?(\d{1,3}(?:\.\d+)?)[ \t]*(?:s|secs?|seconds?)$", re.IGNORECASE)
LONGEST_FADE = 60.0     # seconds, as multicam has it


@dataclass(frozen=True)
class LightMark:
    """What the lights do at a word: a look by its name, or a colour or an animation as multicam reads it, coming over some seconds, or one flash (no name)."""
    at: int
    look: str = ""
    seconds: float = 0.0


def light_mark(at: int, said: str) -> LightMark:
    """From what is typed after "lights:"."""
    m = _SECONDS.match(said)
    return LightMark(at, m.group(1), min(LONGEST_FADE, float(m.group(2)))) if m else LightMark(at, said)
_HELD = re.compile("\ue000(\\d+)\ue001")       # stands in for one while Markdown is at work


def strip_camera_marks(text: str) -> str:
    """The script without its marks, for a camera, a language or the lights."""
    return SCRIPT_MARK.sub("", text)


# Punctuation that gets spoken as words
# Maps punctuation strings to a list of possible spoken forms
# Each form is itself a list of words (to handle multi-word expansions)
# The FIRST entry is the "primary" expansion used for position tracking
# Note: Characters like # * _ are excluded because they're typically
# used for Markdown formatting and don't appear in rendered output
PUNCTUATION_EXPANSIONS: dict[str, list[list[str]]] = {
    "&": [["and"], ["ampersand"]],
    "<": [["less", "than"]],
    ">": [["greater", "than"]],
    "<=": [["less", "than", "or", "equal"]],
    ">=": [["greater", "than", "or", "equal"]],
    "/": [["slash"],
          ["or"],
          ["forward", "slash"],
          ["divide"],
          ["divided", "by"],
          ["divides"],
          ["over"]
          ],
    "\\": [["backslash"], ["back", "slash"]],
    "~": [["approximately"], ["tilde"], ["about"]],
    "@": [["at"]],
    "+": [["plus"]],
    "-": [["minus"], ["dash"], ["hyphen"]],
    "=": [["equals"], ["equal"], ["is"]],
    "%": [["percent"]],
    "^": [
        ["caret"], ["to", "the", "power"], ["to", "the", "power", "of"],
        ["xor"], ["ex", "or"], ["exor"], ["exo"], ["x", "or"]
    ],
    "|": [["pipe"], ["or"]],
    "*": [["times"], ["multiply"], ["multiplied"]],
}

# Punctuation that should be silently dropped (not spoken)
# These are punctuation marks that don't get vocalized
SILENT_PUNCTUATION: frozenset[str] = frozenset([
    ',', '.', '!', '?', ';', ':', '"', "'", '(', ')', '[', ']', '{', '}',
    '—', '–', '…', '"', '"', ''', ''', '«', '»',
])


@dataclass
class RawToken:
    """A token as it appears in the rendered HTML output."""
    text: str  # Original text (e.g., "&", "hello", "don't")
    index: int  # Position in the raw token list

    def __repr__(self) -> str:
        return f"RawToken({self.index}: '{self.text}')"


@dataclass
class SpeakableWord:
    """A word as it would be spoken.

    For expandable tokens (numbers, punctuation), this represents the ENTIRE token
    with a single position. The tracker handles matching variable-length expansions
    dynamically by filtering possible expansions as words are spoken.
    """
    text: str  # The spoken/normalized form (e.g., "and" for "&", "dont" for "don't")
    raw_token_index: int  # Maps back to the RawToken that produced this
    # True if this is an expandable token (number/punctuation)
    is_expansion: bool = False
    # For expandable tokens, store all possible expansions for dynamic matching
    all_expansions: list[list[str]] = field(default_factory=list)
    # True if this word comes from a header (h1, h2, h3, etc.)
    is_header: bool = False

    def __repr__(self) -> str:
        if self.is_expansion:
            return (f"SpeakableWord('{self.text}' -> raw[{self.raw_token_index}] "
                    f"expansions={len(self.all_expansions)})")
        return f"SpeakableWord('{self.text}' -> raw[{self.raw_token_index}])"


@dataclass
class ParsedScript:
    """Complete parsed representation of a script."""
    raw_text: str  # Original script text
    raw_tokens: list[RawToken]  # Tokens as they appear in rendered HTML
    speakable_words: list[SpeakableWord]  # Words as spoken (for matching)
    # Map raw_token_index -> speakable_word indices
    raw_to_speakable: dict[int, list[int]]
    # Map speakable_word_index -> raw_token_index
    speakable_to_raw: dict[int, int]
    # Camera marks: the raw token each stands before, and what it says
    camera_marks: list[tuple[int, str]] = field(default_factory=list)
    # Languages: the raw token each begins at, and its name ("" where the paragraph of one ends)
    languages: list[tuple[int, str]] = field(default_factory=list)
    # What the lights do, and the raw token each stands before
    light_marks: list[LightMark] = field(default_factory=list)

    @property
    def total_raw_tokens(self) -> int:
        """Return the total number of raw tokens in the script."""
        return len(self.raw_tokens)

    @property
    def total_speakable_words(self) -> int:
        """Return the total number of speakable words in the script."""
        return len(self.speakable_words)

    def get_raw_token(self, speakable_index: int) -> RawToken | None:
        """Get the raw token that produced a given speakable word."""
        if speakable_index < 0 or speakable_index >= len(self.speakable_words):
            return None
        raw_idx = self.speakable_to_raw.get(speakable_index)
        if raw_idx is None or raw_idx >= len(self.raw_tokens):
            return None
        return self.raw_tokens[raw_idx]


@lru_cache(maxsize=512)
def normalize_word(word: str) -> str:
    """Normalize a word for matching (lowercase, strip punctuation).

    This is used for comparing spoken words to script words.
    Cached with LRU cache (maxsize=512) for performance.
    """
    return re.sub(r'[^\w\s]', '', word.lower()).strip()


def strip_surrounding_punctuation(token: str) -> str:
    """Strip leading and trailing punctuation from a token.

    This preserves internal punctuation (like commas in "1,000" or periods in "3.14")
    but removes surrounding quotes, commas, periods, etc.

    Examples:
        "1100," -> "1100"
        '"hello"' -> "hello"
        "100." -> "100"
        "1,000" -> "1,000" (comma preserved - it's internal)
        "3.14" -> "3.14" (period preserved - it's internal)
    """
    # Strip leading punctuation (quotes, brackets, etc.)
    while token and token[0] in '"\'"([{<':
        token = token[1:]
    # Strip trailing punctuation (quotes, commas, periods, brackets, etc.)
    while token and token[-1] in '"\'".,;:!?)]}>\'"':
        token = token[:-1]
    return token


def should_expand_punctuation(token: str) -> bool:
    """Check if a token should be expanded to spoken words.

    Returns the PRIMARY expansion (first in the list) or None if no expansion needed.
    The primary expansion is used for position tracking in the speakable words list.
    """
    # Check if the entire token is a punctuation character
    stripped = token.strip()
    return len(stripped) > 0 and stripped in PUNCTUATION_EXPANSIONS


def get_all_expansions(token: str) -> list[list[str]] | None:
    """Get all possible spoken expansions for a punctuation or number token.

    Returns a list of all possible expansions (each is a list of words),
    or None if the token has no expansions.

    Example: get_all_expansions("/") returns [["slash"], ["or"], ["forward", "slash"]]
    Example: get_all_expansions("100") returns [["one", "hundred"], ["a", "hundred"], ...]
    """
    # Check punctuation first
    stripped = token.strip()
    if len(stripped) > 0 and stripped in PUNCTUATION_EXPANSIONS:
        return PUNCTUATION_EXPANSIONS[stripped]

    # Check for number expansions
    number_expansions = get_number_expansions(stripped)
    if number_expansions:
        return number_expansions

    return None


def get_expansion_first_words(token: str) -> list[str] | None:
    """Get the first word of each possible expansion for a punctuation token.

    This is useful for matching - if a spoken word matches any of these,
    it could be the start of an expansion for this token.

    Example: get_expansion_first_words("/") returns ["slash", "or", "forward"]
    """
    expansions = get_all_expansions(token)
    if expansions is None:
        return None
    return [exp[0] for exp in expansions]


def is_silent_punctuation(token: str) -> bool:
    """Check if a token is punctuation that should be silently dropped."""
    stripped = token.strip()
    # All characters must be silent punctuation
    return all(c in SILENT_PUNCTUATION for c in stripped) if stripped else True


def preprocess_periods(token: str) -> list[str]:
    """Preprocess a token to handle periods correctly.

    Rules:
    1. Multiple periods (2+) are condensed to a single period
    2. Leading periods are stripped
    3. Trailing periods are stripped
    4. Internal periods cause the token to be split
    5. Standalone periods are preserved as "." (represents the word "dot")

    Args:
        token: Token to preprocess

    Returns:
        List of sub-tokens after period handling

    Examples:
        "hello.world" -> ["hello", ".", "world"]
        ".hello" -> ["hello"]
        "hello." -> ["hello"]
        "..." -> ["."]
        "...." -> ["."]
        "a.b.c" -> ["a", ".", "b", ".", "c"]
        "." -> ["."]
    """
    if not token or not token.strip():
        return []

    # First, condense multiple periods to a single period
    import re
    condensed = re.sub(r'\.{2,}', '.', token)

    # Check if it's just a standalone period after condensing
    if condensed == '.':
        return ['.']

    # Strip leading and trailing periods
    stripped = condensed.strip('.')

    # If nothing left after stripping, the token was all periods (already handled above)
    if not stripped:
        return ['.']

    # Split on remaining internal periods
    if '.' not in stripped:
        # No internal periods
        return [stripped]

    # Split on periods and insert period tokens between parts
    parts = stripped.split('.')
    result: list[str] = []
    for i, part in enumerate(parts):
        if part:  # Skip empty parts
            result.append(part)
        if i < len(parts) - 1:  # Add period between parts (not after last)
            result.append('.')

    return result if result else []


def preprocess_token_for_punctuation(token: str) -> list[str]:
    """Preprocess a token to add spaces around expandable punctuation.

    This handles cases like "2^3" where the ^ is embedded in the token.
    When punctuation is already surrounded by spaces, tokens are naturally
    split. This function ensures embedded punctuation is also split.

    Exceptions:
    - Minus (-) is preserved when part of negative numbers
    - Forward slash (/) is preserved as it may be part of unit names
    - Tokens that match known number patterns (e.g., "25%", "$100", "3.14") are not split
    - Periods are handled specially (see preprocess_periods) but preserved in numbers

    Args:
        token: Token to preprocess

    Returns:
        List of sub-tokens after splitting on embedded punctuation

    Examples:
        "2^3" -> ["2", "^", "3"]
        "x^n" -> ["x", "^", "n"]
        "2^-3" -> ["2", "^", "-3"]
        "-100" -> ["-100"]  (minus preserved)
        "100GB/s" -> ["100GB/s"]  (slash preserved)
        "25%" -> ["25%"]  (known number pattern, preserved)
        "3.14" -> ["3.14"]  (decimal number, preserved)
        "hello.world" -> ["hello", ".", "world"]  (period handling)
    """
    if not token or not token.strip():
        return []

    # Check if token is a number pattern FIRST - if so, don't process periods
    stripped = strip_surrounding_punctuation(token)
    if is_number_token(stripped) or is_number_token(token.strip()):
        # This is a number token - skip period processing
        return _preprocess_token_for_other_punctuation(token)

    # Not a number, so handle periods specially
    period_processed = preprocess_periods(token)

    # If period processing split the token or returned a standalone period, process each part
    if len(period_processed) > 1 or (len(period_processed) == 1 and period_processed[0] == '.'):
        # Process each non-period part recursively for other punctuation
        result: list[str] = []
        for part in period_processed:
            if part == '.':
                # Keep standalone periods as-is
                result.append('.')
            else:
                # Process for other punctuation
                sub_results = _preprocess_token_for_other_punctuation(part)
                result.extend(sub_results)
        return result

    # No period splitting needed, process the single token
    return _preprocess_token_for_other_punctuation(period_processed[0] if period_processed else token)


def _preprocess_token_for_other_punctuation(token: str) -> list[str]:
    """Helper function to process token for non-period punctuation.

    This is the original preprocess_token_for_punctuation logic,
    extracted so it can be called after period preprocessing.
    """
    if not token or not token.strip():
        return []

    # Check if this token is a known number pattern - if so, don't split it
    # Strip surrounding punctuation first for detection
    stripped = strip_surrounding_punctuation(token)
    if is_number_token(stripped):
        # This is a recognized number pattern - keep it intact
        return [token]

    # Also check if the whole token (with surrounding punct) is a number pattern
    if is_number_token(token.strip()):
        return [token]

    # Get punctuation characters that should be split out
    # Exclude minus and forward slash as requested
    split_punctuation = set(PUNCTUATION_EXPANSIONS.keys()) - {'-', '/'}

    # Build a list of sub-tokens by splitting on punctuation
    result: list[str] = []
    current: str = ""

    i = 0
    while i < len(token):
        char = token[i]

        # Check if this is a multi-character operator we should split
        # (e.g., "<=", ">=")
        found_multi_char = False
        for punct in split_punctuation:
            if len(punct) > 1 and token[i:i+len(punct)] == punct:
                # Found a multi-character punctuation
                if current:
                    result.append(current)
                    current = ""
                result.append(punct)
                i += len(punct)
                found_multi_char = True
                break

        if found_multi_char:
            continue

        # Check single-character punctuation
        if char in split_punctuation:
            # Split out the punctuation
            if current:
                result.append(current)
                current = ""
            result.append(char)
            i += 1
        else:
            # Regular character, accumulate
            current += char
            i += 1

    # Add any remaining content
    if current:
        result.append(current)

    return result if result else [token]


class HTMLTextExtractor(HTMLParser):
    """Extract text content from HTML, preserving word boundaries and header context."""

    def __init__(self) -> None:
        super().__init__()
        self.tokens: list[str] = []
        self.is_header_tokens: list[bool] = []  # Track if each token is from a header
        self.in_header: bool = False  # Track if we're currently inside a header tag
        self.camera_marks: list[tuple[int, str]] = []   # the word each stands before, and its camera
        self.languages: list[tuple[int, str]] = []
        self.light_marks: list[LightMark] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Track when we enter a header tag."""
        if tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            self.in_header = True
        elif tag == "span":
            camera = dict(attrs).get("data-camera")
            if camera:
                self.camera_marks.append((len(self.tokens), camera))
            language = dict(attrs).get("data-language")
            if language:
                self.languages.append((len(self.tokens), language))
            lights = dict(attrs).get("data-lights")
            if lights:
                self.light_marks.append(light_mark(len(self.tokens), lights))
            if "data-flash" in dict(attrs):
                self.light_marks.append(LightMark(len(self.tokens)))

    def handle_endtag(self, tag: str) -> None:
        """Track when we exit a header tag."""
        if tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            self.in_header = False
        if tag in ('p', 'li', 'td', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6') and self.languages and self.languages[-1][1]:
            self.languages.append((len(self.tokens), ""))

    def handle_data(self, data: str) -> None:
        """Extract words from text content."""
        # Split on whitespace to get individual words
        words: list[str] = data.split()
        for word in words:
            if word.strip():
                self.tokens.append(word)
                self.is_header_tokens.append(self.in_header)


def render_markdown(text: str) -> str:
    """
    A script as HTML. Markdown's formatting works; HTML typed into the
    script does not: "<Enter>" is shown as typed and read as a word, and a
    tag in a script cannot run anything on the screens. (A script comes
    from a file, a paste or Drive, and is shown on every screen.)
    """
    md = markdown.Markdown(extensions=['nl2br', 'sane_lists'])
    md.preprocessors.deregister('html_block')
    md.inlinePatterns.deregister('html')
    marks: list[tuple[str, str]] = []

    def hold(m: re.Match[str]) -> str:
        said = m.group(0).lstrip("[ \t").lower()
        kind = next(k for k in ("camera", "language", "lights", "flash") if said.startswith(k))
        marks.append((kind, re.sub(r"\\([*_`\\])", r"\1", m.group(1) or "Flash")))      # typed on the remote, those come escaped
        return f"\ue000{len(marks) - 1}\ue001"

    out = md.convert(SCRIPT_MARK.sub(hold, re.sub("[\ue000\ue001]", "", text)))
    if not marks:
        return out

    def mark(m: re.Match[str]) -> str:
        kind, name = marks[int(m.group(1))]
        return f'<span class="{kind}-mark" data-{kind}="{html_escape(name, quote=True)}" contenteditable="false"></span>'
    # One inside a tag (a link's title) is no place to cut at
    return "".join(_HELD.sub("" if part.startswith("<") else mark, part) for part in re.split(r"(<[^>]*>)", out))


def parse_script(text: str, rendered_html: str | None = None) -> ParsedScript:
    """Parse script into raw tokens and speakable words.

    If rendered_html is provided, tokens are extracted from the HTML content
    (this is the preferred mode as it matches what appears in the UI).
    Otherwise, tokens are extracted from the raw text.

    Args:
        text: The raw script text
        rendered_html: Optional pre-rendered HTML (from Markdown processing)

    Returns:
        ParsedScript with all representations and mappings
    """
    raw_tokens: list[RawToken] = []
    speakable_words: list[SpeakableWord] = []
    raw_to_speakable: dict[int, list[int]] = {}
    speakable_to_raw: dict[int, int] = {}

    # Extract tokens from HTML if provided, otherwise from raw text
    tokens: list[str]
    is_header_flags: list[bool]
    camera_marks: list[tuple[int, str]] = []
    languages: list[tuple[int, str]] = []
    light_marks: list[LightMark] = []
    if rendered_html:
        extractor: HTMLTextExtractor = HTMLTextExtractor()
        extractor.feed(rendered_html)
        tokens = extractor.tokens
        is_header_flags = extractor.is_header_tokens
        camera_marks = extractor.camera_marks
        languages = extractor.languages
        light_marks = extractor.light_marks
    else:
        # Fallback to raw text parsing (no header detection)
        tokens = []
        is_header_flags = []
        for line in strip_camera_marks(text).split('\n'):
            for word in line.split():
                if word.strip():
                    tokens.append(word)
                    is_header_flags.append(False)

    raw_index: int = 0
    speakable_index: int = 0

    for token_idx, token in enumerate(tokens):
        is_header: bool = is_header_flags[token_idx] if token_idx < len(is_header_flags) else False
        if not token.strip():
            continue

        # Create raw token (keep original token for HTML mapping)
        raw_token: RawToken = RawToken(
            text=token,
            index=raw_index
        )
        raw_tokens.append(raw_token)
        raw_to_speakable[raw_index] = []

        # Preprocess token to split out embedded punctuation for speakable words
        # (e.g., "2^3" becomes ["2", "^", "3"])
        # This only affects speakable words, not raw tokens
        sub_tokens = preprocess_token_for_punctuation(token)

        # Process each sub-token to create speakable words
        for sub_token in sub_tokens:
            if not sub_token.strip():
                continue

            # Check for punctuation expansion
            expansion = should_expand_punctuation(sub_token)

            # Strip surrounding punctuation for number detection
            # e.g., "1100," -> "1100", '"100"' -> "100"
            stripped_token: str = strip_surrounding_punctuation(sub_token)

            if expansion:
                # Punctuation token - create ONE speakable word with all expansions
                # Get all possible expansions for dynamic matching
                all_exps: list[list[str]
                               ] | None = get_all_expansions(sub_token)
                assert all_exps is not None
                sw: SpeakableWord = SpeakableWord(
                    text="<expansion>",
                    raw_token_index=raw_index,
                    is_expansion=True,
                    all_expansions=all_exps,
                    is_header=is_header
                )
                speakable_words.append(sw)
                raw_to_speakable[raw_index].append(speakable_index)
                speakable_to_raw[speakable_index] = raw_index
                speakable_index += 1
            elif is_number_token(stripped_token):
                # Number token - create ONE speakable word with all expansions
                # The tracker handles matching variable-length expansions dynamically
                number_expansions: list[list[str]] | None = get_number_expansions(
                    stripped_token)
                if number_expansions:
                    sw: SpeakableWord = SpeakableWord(
                        text="<numeric expansion>",
                        raw_token_index=raw_index,
                        is_expansion=True,
                        all_expansions=number_expansions,
                        is_header=is_header
                    )
                    speakable_words.append(sw)
                    raw_to_speakable[raw_index].append(speakable_index)
                    speakable_to_raw[speakable_index] = raw_index
                    speakable_index += 1
                else:
                    # Fallback: treat as normal word (shouldn't happen)
                    normalized: str = normalize_word(sub_token)
                    if normalized:
                        sw: SpeakableWord = SpeakableWord(
                            text=normalized,
                            raw_token_index=raw_index,
                            is_expansion=False,
                            is_header=is_header
                        )
                        speakable_words.append(sw)
                        raw_to_speakable[raw_index].append(speakable_index)
                        speakable_to_raw[speakable_index] = raw_index
                        speakable_index += 1
            elif is_silent_punctuation(sub_token):
                # Pure punctuation - no speakable word, but still a raw token
                # (raw_to_speakable[raw_index] remains empty list)
                pass
            else:
                # Normal word - normalize and add
                normalized: str = normalize_word(sub_token)
                if normalized:  # Skip if normalizes to empty
                    sw: SpeakableWord = SpeakableWord(
                        text=normalized,
                        raw_token_index=raw_index,
                        is_expansion=False,
                        is_header=is_header
                    )
                    speakable_words.append(sw)
                    raw_to_speakable[raw_index].append(speakable_index)
                    speakable_to_raw[speakable_index] = raw_index
                    speakable_index += 1

        raw_index += 1

    return ParsedScript(
        raw_text=text,
        raw_tokens=raw_tokens,
        speakable_words=speakable_words,
        raw_to_speakable=raw_to_speakable,
        speakable_to_raw=speakable_to_raw,
        camera_marks=camera_marks,
        languages=languages,
        light_marks=light_marks,
    )


def get_speakable_word_list(parsed: ParsedScript) -> list[str]:
    """Get list of speakable words (for tracker matching)."""
    return [sw.text for sw in parsed.speakable_words]


def speakable_to_raw_index(parsed: ParsedScript, speakable_idx: int) -> int:
    """Convert a speakable word index to a raw token index.

    This is used when the tracker matches at speakable_idx and we need
    to highlight the corresponding raw token in the UI.

    When speakable_idx is past the end (i.e., script is complete),
    returns len(raw_tokens) to indicate "past the end".
    """
    if speakable_idx < 0:
        return 0
    if speakable_idx >= len(parsed.speakable_words):
        # Past the end - return count of raw tokens (past-the-end index)
        return len(parsed.raw_tokens)
    return parsed.speakable_to_raw.get(speakable_idx, 0)

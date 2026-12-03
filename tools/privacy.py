import re
import unicodedata

ABSOLUTE_PATH = re.compile(r"""[a-z]:[/\\]|\\\\|(?<![\w:/\\])(?:~?/|\\(?=\w))""", re.I | re.ASCII)


def read_text(path):
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return ""


def redactor(home, cfg):
    terms = sorted({" ".join(unicodedata.normalize("NFKC", value).split())
                    for value in [*cfg["guard"]["sensitiveTerms"], cfg["identity"].get("callUser", ""), *read_text(home/"denylist.txt").splitlines()]
                    if value.strip()}, key=len, reverse=True)
    pattern = re.compile("|".join(map(re.escape, terms)), re.I) if terms else None
    folded = [term.casefold() for term in terms]

    def clean(text, limit=60):
        if not isinstance(text, str):
            return ""
        text = " ".join(unicodedata.normalize("NFKC", text).split())
        if match := ABSOLUTE_PATH.search(text):
            # A path may contain spaces. Drop the rest of the line after its start.
            text = text[:match.start()] + "<PATH>"
        if pattern:
            text = pattern.sub("[REDACTED]", text)
            if any(term in text.casefold() for term in folded):
                return "[REDACTED]"
        return text[:limit]

    return clean

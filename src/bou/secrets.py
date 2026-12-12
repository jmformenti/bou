"""Replace credentials with [SECRET:type]. The original stays intact in raw/."""
import re

_KEY = r"[\w-]*(?:password|passwd|pwd|contrasenya|contraseña|secret|token|api[_-]?key|access[_-]?key)"
_PLACEHOLDER = re.compile(r"(?i)^(string|str|none|null|true|false|undefined|required|optional|password|secret|token|changeme|example.*|x+|\*+|\.+|<.*|\$.*|\{.*|\[.*)$")

# Order matters: known formats first, generic ones last.
PATTERNS = [
    ("private-key", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----.*?(?:-----END (?:[A-Z]+ )*PRIVATE KEY-----|\Z)", re.S)),
    ("jwt", re.compile(r"\beyJ[\w-]{10,}\.[\w-]{10,}(?:\.[\w-]*)?")),
    ("github", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{30,})")),
    ("gitlab", re.compile(r"\bglpat-[\w-]{18,}")),
    ("anthropic", re.compile(r"\bsk-ant-[\w-]{20,}")),
    ("api-key", re.compile(r"\bsk-[\w-]{24,}")),
    ("aws", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("google", re.compile(r"\b(?:AIza[\w-]{35}|ya29\.[\w-]{20,}|GOCSPX-[\w-]{20,})")),
    ("slack", re.compile(r"\bxox[abprs]-[\w-]{15,}")),
    ("huggingface", re.compile(r"\bhf_[A-Za-z0-9]{30,}")),
    ("npm", re.compile(r"\bnpm_[A-Za-z0-9]{30,}")),
    ("pypi", re.compile(r"\bpypi-[\w-]{40,}")),
    ("telegram", re.compile(r"\b\d{8,10}:[\w-]{35}\b")),
]
_URL = re.compile(r"\b([a-z][a-z0-9+.-]{1,15}://[^\s:/@\"'\\]*:)([^\s/@\"'\\]{3,})(@)", re.I)
_AUTH = re.compile(r"\b((?:bearer|basic)\s+)([A-Za-z0-9+/_.=-]{16,})", re.I)
_QUOTED = re.compile(rf"(?i)({_KEY}\\?[\"']?\s*[:=]\s*\\?[\"'])([^\"'\\\n]{{6,}})(\\?[\"'])")
_BARE = re.compile(rf"(?i)({_KEY}\\?[\"']?\s*[:=]\s*)([A-Za-z0-9_\-/+=.!@#%&*]{{8,}})")


# Written by a person in a sentence: "password: abc123", "credentials: admin / abc123"
_PROSE = re.compile(
    r"(?i)(\b(?:password|passwd|pwd|contrasenya|contraseña|clau)\b\s*(?:[:=]|\bés\b|\bes\b|\bis\b)\s*[\"'`]?)"
    r"(?!\[SECRET)(?=[^\s\"'`,;]*\d)(?=[^\s\"'`,;]*[a-z])([^\s\"'`,;()]{5,})")
_VALUE = r"(?!\[SECRET)(?=[^\s/]*\d)(?=[^\s/]*[a-z])([^\s/,;()\"'`]{5,})(?![^\s]*/)"
_PAIR = re.compile(
    # "credentials: bob / abc123", and "admin/abc123" with the usual account names
    r"(?i)(\b(?:credencials|credenciales|credentials|login|user|usuari|usuario)\b[^\n/]{0,20}?:?\s*[\w.@-]{2,40} / "
    r"|(?<![\w/.-])(?:admin|root)[`\"']? ?/ ?[`\"']?)" + _VALUE)


def _generic(m: re.Match) -> str:
    value, tail = m[2], m[3] if m.re.groups > 2 else ""
    if _PLACEHOLDER.match(value) or " " in value:
        return m[0]
    if not tail and not (re.search(r"\d", value) and re.search(r"[A-Za-z]", value)):
        return m[0]  # unquoted is usually code: token = request.headers
    return f"{m[1]}[SECRET:credential]{tail}"


def redact(text: str) -> str:
    for name, rx in PATTERNS:
        text = rx.sub(f"[SECRET:{name}]", text)
    text = _URL.sub(lambda m: m[0] if _PLACEHOLDER.match(m[2]) else f"{m[1]}[SECRET:url]{m[3]}", text)
    text = _AUTH.sub(lambda m: f"{m[1]}[SECRET:auth-header]" if re.search(r"\d", m[2]) else m[0], text)
    found = set()

    def person(m: re.Match) -> str:
        found.add(m[2])
        return f"{m[1]}[SECRET:credential]"

    text = _PAIR.sub(person, _PROSE.sub(person, text))
    # Once known, hide it however it is written in the rest of the conversation
    for value in found:
        text = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", "[SECRET:credential]", text)
    return _BARE.sub(_generic, _QUOTED.sub(_generic, text))

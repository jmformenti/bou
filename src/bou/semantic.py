"""Optional search by meaning (needs the `semantic` extra). It is on as long as vectors.db exists, which
`bou embed` creates. vectors.db is disposable. It holds one vector per chunk of index.db, and no text."""
import hashlib
import importlib.util
import os
import sqlite3
import threading
import time
import urllib.request
from contextlib import closing
from pathlib import Path

from .config import BouError, Config

REPO = "https://huggingface.co/onnx-community/Qwen3-Embedding-0.6B-ONNX/resolve/{revision}/"
REVISION = "c25a394dd583836952667c12f008335071b3f43d"
FILES = {  # path in the repository -> sha256
    "onnx/model_q4.onnx": "8be554b37368134c3f38613c6f6ad0b7bb5f3a6465ab87574dbc0dcf24daa428",
    "tokenizer.json": "def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a",
}
# Part of every key: change it whenever the same text would give another vector
MODEL = "qwen3-embedding-0.6b-onnx-q4"
QUERY = "Instruct: Retrieve relevant documents for the given query\nQuery: {}"
END = 151643  # <|endoftext|>: the model puts the meaning of the whole text in its last token
MAX_TOKENS = 2048
IDLE = 600  # seconds without searches until the MCP server frees the model
INSTALL = "uv tool install --editable '.[semantic]'"

_lock = threading.RLock()
_model = None
_timer: threading.Timer | None = None
_failure = ""


def model_dir() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "bou" / MODEL


def installed() -> bool:
    return all(importlib.util.find_spec(m) for m in ("onnxruntime", "tokenizers", "numpy"))


def warning(cfg: Config) -> str:
    """Why searches go by words only although there are vectors."""
    if not cfg.vectors.exists():
        return ""
    if not installed():
        return f"⚠ Searching by words only: the semantic extra is not installed. Run: {INSTALL}"
    if not all((model_dir() / Path(f).name).exists() for f in FILES):
        return "⚠ Searching by words only: the model is missing. Run: bou embed"
    return f"⚠ Searching by words only: {_failure}" if _failure else ""


def download() -> None:
    for name, sha in FILES.items():
        target = model_dir() / Path(name).name
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        print(f"Downloading {target.name}…", flush=True)
        tmp, digest = target.with_suffix(".tmp"), hashlib.sha256()
        try:
            with urllib.request.urlopen(REPO.format(revision=REVISION) + name, timeout=60) as r, tmp.open("wb") as f:
                while block := r.read(1 << 20):
                    digest.update(block)
                    f.write(block)
        except OSError as e:
            raise BouError(f"Could not download the model: {e}") from None
        if digest.hexdigest() != sha:
            tmp.unlink()
            raise BouError(f"{name} is not the expected file (wrong sha256).")
        os.replace(tmp, target)


class Model:
    def __init__(self):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.np = np
        self.tokenizer = Tokenizer.from_file(str(model_dir() / "tokenizer.json"))
        self.session = ort.InferenceSession(str(model_dir() / "model_q4.onnx"), providers=["CPUExecutionProvider"])
        self.past = {i.name: np.zeros((1, i.shape[1], 0, i.shape[3]), np.float32)
                     for i in self.session.get_inputs() if i.name.startswith("past_key_values")}

    def __call__(self, text: str) -> bytes:
        """Unit vector, as float32."""
        np = self.np
        ids = np.array([self.tokenizer.encode(text, add_special_tokens=False).ids[: MAX_TOKENS - 1] + [END]], np.int64)
        out = self.session.run(["last_hidden_state"], {
            "input_ids": ids, "attention_mask": np.ones_like(ids), "position_ids": np.arange(ids.shape[1])[None], **self.past})
        v = out[0][0, -1].astype(np.float32)
        return (v / np.linalg.norm(v)).tobytes()


def _release() -> None:
    global _model
    with _lock:
        _model = None


def _encode(text: str) -> bytes:
    """Loads the model the first time, and frees it after a while without use."""
    global _model, _timer
    with _lock:
        if _timer:
            _timer.cancel()
        _model = _model or Model()
        vector = _model(text)
        _timer = threading.Timer(IDLE, _release)
        _timer.daemon = True
        _timer.start()
        return vector


def _chunks(db: sqlite3.Connection, where: str = "1", args=()) -> list[tuple[sqlite3.Row, bytes, str]]:
    """(chunk, key, text to embed), latest documents first."""
    out = []
    for r in db.execute(f"""SELECT c.id, c.doc, c.line, fts.title, fts.body FROM chunks c JOIN fts ON fts.rowid = c.id
                            JOIN docs d ON d.id = c.doc WHERE {where} ORDER BY d.updated DESC, c.doc, c.id""", args):
        text = f"{r['title']}\n{r['body']}"
        out.append((r, hashlib.sha256(f"{MODEL}\n{text}".encode()).digest()[:16], text))
    return out


def _open(cfg: Config) -> sqlite3.Connection:
    db = sqlite3.connect(cfg.vectors, timeout=30)
    db.execute("CREATE TABLE IF NOT EXISTS vectors(key BLOB PRIMARY KEY, vector BLOB) WITHOUT ROWID")
    return db


def _known(cfg: Config) -> dict[bytes, bytes]:
    with closing(_open(cfg)) as db:
        return dict(db.execute("SELECT key, vector FROM vectors"))


def pending(cfg: Config, index: sqlite3.Connection) -> tuple[int, int]:
    """(chunks without a vector, chunks)."""
    known, keys = _known(cfg), {key for _, key, _ in _chunks(index)}
    return len(keys - known.keys()), len(keys)


def embed(cfg: Config, index: sqlite3.Connection) -> int:
    """Compute the missing vectors, latest conversations first. It can be interrupted: the next run goes on."""
    if not installed():
        raise BouError(f"The semantic extra is not installed. Run: {INSTALL}")
    download()
    model = Model()  # before creating vectors.db, which turns the search on
    texts = {key: text for _, key, text in _chunks(index)}
    with closing(_open(cfg)) as db:
        known = {r[0] for r in db.execute("SELECT key FROM vectors")}
        missing = [k for k in texts if k not in known]
        shown = time.monotonic()
        for n, key in enumerate(missing, 1):
            with db:
                db.execute("INSERT INTO vectors VALUES (?, ?)", (key, model(texts[key])))
            if time.monotonic() - shown > 60:
                shown = time.monotonic()
                print(f"{n}/{len(missing)}", flush=True)
        if texts:  # an index being rebuilt may look empty
            with db:
                db.executemany("DELETE FROM vectors WHERE key = ?", [(k,) for k in known - texts.keys()])
    return len(missing)


def rank(cfg: Config, index: sqlite3.Connection, query: str, where: str, args, limit: int) -> list[sqlite3.Row]:
    """The closest chunk of each document, closest first. Empty if the search by meaning is off or fails."""
    global _failure
    if not cfg.vectors.exists() or (warning(cfg) and not _failure):
        return []
    try:
        known = _known(cfg)
        found = [(r, known[key]) for r, key, _ in _chunks(index, where, args) if key in known]
        if not found:
            return []
        import numpy as np

        vectors = np.frombuffer(b"".join(v for _, v in found), np.float32).reshape(len(found), -1)
        scores = vectors @ np.frombuffer(_encode(QUERY.format(query)), np.float32)
        _failure = ""
    except Exception as e:  # whatever happens here, the search by words must go on
        _failure = f"{type(e).__name__}: {e}"
        return []
    best: dict[int, sqlite3.Row] = {}
    for i in np.argsort(-scores, kind="stable"):
        best.setdefault(found[i][0]["doc"], found[i][0])
        if len(best) == limit:
            break
    return list(best.values())

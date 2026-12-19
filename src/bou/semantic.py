"""Optional search by meaning (needs the `semantic` extra), on with `[semantic] enabled = true`. Its vectors
are in vectors.db, which is disposable: one vector per chunk of index.db, and no text.

Searches share one copy of the model: the first one starts a process that keeps it loaded (`python -m bou.semantic`)
and stops by itself when nobody asks for a while. If that fails, each process loads its own."""
import fcntl
import hashlib
import importlib.util
import os
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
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
IDLE = 600  # seconds without searches until the model is freed
WAIT = 20  # seconds to wait for a model process that is starting
INSTALL = "uv tool install --reinstall 'bou-memory[semantic]'"

_lock = threading.RLock()
_model = None
_timer: threading.Timer | None = None
_failure = ""
_started = -float("inf")


def model_dir() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "bou" / MODEL


def installed() -> bool:
    return all(importlib.util.find_spec(m) for m in ("onnxruntime", "tokenizers", "numpy"))


def ready() -> str:
    """What is missing, if anything."""
    return "" if installed() else f"the semantic extra is not installed. Run: {INSTALL}"


def warning(cfg: Config) -> str:
    """Why searches go by words only although the search by meaning is on."""
    if not cfg.semantic or not cfg.vectors.exists():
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


SUN_PATH = 104  # bytes a socket's path may take, its final NUL included: 104 on macOS, 108 on Linux


def socket_path() -> Path:
    """Only for this user: /run/user/<uid> is private. The model's name is in it, so a process of an older bou is never asked.
    A path too long for a socket (macOS has no XDG_RUNTIME_DIR, and its cache folder can be long) is replaced by a
    short one, named after it, in a folder of this user's own in the temporary folder."""
    if runtime := os.environ.get("XDG_RUNTIME_DIR"):
        path = Path(runtime) / f"bou-{MODEL}.sock"
    else:
        path = model_dir() / "server.sock"
    if len(os.fsencode(path)) < SUN_PATH:
        return path
    return _short_dir() / f"{hashlib.sha256(os.fsencode(path)).hexdigest()[:16]}.sock"


def _short_dir() -> Path:
    return Path(tempfile.gettempdir()) / f"bou-{os.getuid()}"


def _prepare(path: Path) -> None:
    """Create the socket's folder. The short one is in a shared folder, so it must be this user's alone."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check(path)


def _check(path: Path) -> None:
    if path.parent != _short_dir():
        return
    st = path.parent.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise OSError(f"{path.parent} is not private to this user")


def _ask(path: Path, text: str) -> bytes:
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(30)
        s.connect(str(path))
        s.sendall(text.encode())
        s.shutdown(socket.SHUT_WR)
        vector = b"".join(iter(lambda: s.recv(1 << 16), b""))
    if not vector:
        raise OSError("the model process did not answer")
    return vector


def _start() -> None:
    """Start the model process, detached: it outlives the session that started it."""
    _prepare(socket_path())
    model_dir().mkdir(parents=True, exist_ok=True)
    with (model_dir() / "server.log").open("ab") as log:
        # Through `spawn`, which exits at once: the process does not stay as a child of this one
        subprocess.run([sys.executable, "-m", "bou.semantic", "spawn"], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=log, check=False, timeout=30)


def serve(path: Path, idle: float = IDLE, model=None) -> None:
    """Answer each connection with the vector of the text it sends, until nobody asks for `idle` seconds."""
    _prepare(path)
    with open(f"{path}.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return  # another one is already running or starting
        model = model or Model()  # before listening: nobody waits for a half-loaded model
        path.unlink(missing_ok=True)
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(path))
            path.chmod(0o600)
            server.listen()
            server.settimeout(idle)
            try:
                while True:
                    try:
                        conn, _ = server.accept()
                    except TimeoutError:
                        return
                    with conn:
                        try:
                            conn.settimeout(30)
                            conn.sendall(model(b"".join(iter(lambda: conn.recv(1 << 16), b"")).decode()))
                        except Exception as e:  # that client falls back to its own model
                            print(f"{type(e).__name__}: {e}", file=sys.stderr, flush=True)
            finally:
                path.unlink(missing_ok=True)


def _shared(text: str) -> bytes | None:
    """The vector from the shared model process, starting it if needed. None if it is not available."""
    global _started
    path = socket_path()
    try:
        _check(path)  # never ask, nor start, a process in a folder someone else could have made
    except FileNotFoundError:
        pass  # not made yet
    except OSError:
        return None
    try:
        return _ask(path, text)
    except OSError:
        pass
    if time.monotonic() - _started < 60:  # it failed a moment ago: do not wait again on every search
        return None
    _started = time.monotonic()
    try:
        _start()
    except (OSError, subprocess.SubprocessError):
        return None
    while time.monotonic() - _started < WAIT:
        time.sleep(0.1)
        try:
            return _ask(path, text)
        except OSError:
            pass
    return None


def _release() -> None:
    global _model
    with _lock:
        _model = None


def _encode(text: str) -> bytes:
    if (vector := _shared(text)) is not None:
        return vector
    return _local(text)


def _local(text: str) -> bytes:
    """This process's own model: loaded the first time, and freed after a while without use."""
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
    if not cfg.semantic:
        raise BouError("The search by meaning is off. Turn it on in the settings: [semantic] enabled = true")
    if not installed():
        raise BouError(f"The semantic extra is not installed. Run: {INSTALL}")
    texts = {key: text for _, key, text in _chunks(index)}
    with closing(_open(cfg)) as db:
        known = {r[0] for r in db.execute("SELECT key FROM vectors")}
        missing = [k for k in texts if k not in known]
        if missing:  # loading the model takes time and memory: only when there is something to do
            download()
            model = Model()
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
    if not cfg.semantic or not cfg.vectors.exists() or (warning(cfg) and not _failure):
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


if __name__ == "__main__":
    if sys.argv[1:] == ["spawn"]:
        subprocess.Popen([sys.executable, "-m", "bou.semantic"], start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=sys.stderr, close_fds=True)
    else:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # so that it removes its socket
        serve(socket_path())

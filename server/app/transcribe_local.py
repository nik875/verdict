"""On-device speech to text for the mic (faster-whisper): the clip never leaves this computer.

faster-whisper is optional (requirements-local.txt, installed by deploy/local/install.sh only); the hosted server uses
OpenAI. The model loads on first use and is dropped after IDLE_SECONDS without one, so it doesn't hold ~1 GB of RAM all
day. $WHISPER_MODEL picks it (default small.en); $WHISPER_DIR is where it is stored (default: the Hugging Face cache).
"""
import io
import os
import threading
import time

IDLE_SECONDS = 600
DEFAULT_MODEL = 'small.en'


def model_name() -> str:
    return os.environ.get('WHISPER_MODEL', '').strip() or DEFAULT_MODEL


def model_dir() -> str | None:
    return os.environ.get('WHISPER_DIR', '').strip() or None


def available() -> bool:
    try:
        import faster_whisper  # noqa: F401
        return True
    except ImportError:
        return False


def model_present(name: str | None = None, cache_dir: str | None = None) -> bool:
    """Is the model already on disk (no download)?"""
    try:
        from faster_whisper.utils import download_model
        download_model(name or model_name(), local_files_only=True, cache_dir=cache_dir or model_dir())
        return True
    except Exception:
        return False


def download(name: str | None = None) -> str:
    """Fetch the model into $WHISPER_DIR (install.sh calls this; a no-op when it is already there)."""
    from faster_whisper.utils import download_model
    return download_model(name or model_name(), cache_dir=model_dir())


class LocalEngine:
    def __init__(self, idle: float = IDLE_SECONDS, clock=time.monotonic):
        self.idle, self.clock = idle, clock
        self.lock = threading.Lock()
        self.model = None
        self.name = None
        self.last = 0.0
        self.timer = None

    def _load(self):
        name = model_name()
        if self.model is not None and self.name == name:
            return
        self.model = None
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            raise RuntimeError('on-device transcription needs faster-whisper (re-run the installer, or set '
                               'OPENAI_API_KEY to use OpenAI instead)')
        try:
            self.model = WhisperModel(name, device='cpu', compute_type='int8', download_root=model_dir())
        except Exception as e:
            raise RuntimeError(f'could not load the speech model {name!r}: {e}')
        self.name = name

    def transcribe(self, audio: bytes, hint: str = '') -> str:
        with self.lock:
            self._load()
            try:
                segs, _ = self.model.transcribe(io.BytesIO(audio), language='en', vad_filter=True,
                                                initial_prompt=hint[:800] or None)
                text = ' '.join(s.text.strip() for s in segs).strip()
            except Exception as e:
                raise RuntimeError(f'transcription failed: {e}')
            self.last = self.clock()
            self._arm()
            return text

    def _arm(self):
        if self.timer: self.timer.cancel()
        self.timer = threading.Timer(self.idle + 1, self.reap)
        self.timer.daemon = True
        self.timer.start()

    def reap(self):
        """Drop the model if it has been idle long enough (the timer calls this; tests call it directly)."""
        with self.lock:
            if self.model is not None and self.clock() - self.last >= self.idle:
                self.model = None
                self.name = None


ENGINE = LocalEngine()


def transcribe(audio: bytes, hint: str = '') -> str:
    return ENGINE.transcribe(audio, hint)

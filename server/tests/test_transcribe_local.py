"""Mic engine selection and the on-device engine (faster-whisper faked: no model, no download)."""
import sys
import types

import pytest

from app import transcribe as T
from app import transcribe_local as L
from app.live.check import mic_check

pytestmark = pytest.mark.no_data


class Seg:
    def __init__(self, text): self.text = text


class FakeModel:
    loads = []

    def __init__(self, name, **kw):
        FakeModel.loads.append((name, kw))
        self.calls = []

    def transcribe(self, audio, **kw):
        self.calls.append(kw)
        data = audio.read()
        if data == b'bad': raise ValueError('cannot decode')
        return iter([Seg(' hello '), Seg('world ')]), None


@pytest.fixture
def fake(monkeypatch, tmp_path):
    FakeModel.loads = []
    mod = types.ModuleType('faster_whisper')
    mod.WhisperModel = FakeModel
    monkeypatch.setitem(sys.modules, 'faster_whisper', mod)
    monkeypatch.setattr(T, 'KEY_FILE', str(tmp_path / 'no-key.txt'))
    for k in ('TRANSCRIBE', 'OPENAI_API_KEY', 'WHISPER_MODEL', 'WHISPER_DIR'): monkeypatch.delenv(k, raising=False)
    now = [0.0]
    eng = L.LocalEngine(idle=600, clock=lambda: now[0])
    monkeypatch.setattr(L, 'ENGINE', eng)
    yield eng, now
    if eng.timer: eng.timer.cancel()


def test_default_is_openai_with_a_key_else_local_else_error(fake, monkeypatch):
    assert T.engine({'OPENAI_API_KEY': 'sk-x'}) == 'openai'
    assert T.engine({}) == 'local'                    # faster_whisper importable (faked)
    assert T.engine({'TRANSCRIBE': 'openai'}) == 'openai' and T.engine({'TRANSCRIBE': 'local', 'OPENAI_API_KEY': 'k'}) == 'local'
    with pytest.raises(RuntimeError, match='must be local or openai'): T.engine({'TRANSCRIBE': 'cloud'})
    monkeypatch.setattr(L, 'available', lambda: False)
    with pytest.raises(RuntimeError, match='OPENAI_API_KEY'): T.engine({})


def test_local_transcribe_passes_hint_and_strips(fake, monkeypatch):
    eng, _ = fake
    monkeypatch.setenv('TRANSCRIBE', 'local')
    monkeypatch.setenv('WHISPER_DIR', '/models')
    assert T.transcribe(b'clip', 'audio/webm;codecs=opus', 'People: Siobhan') == 'hello world'
    (name, kw), = FakeModel.loads
    assert name == 'small.en' and kw['download_root'] == '/models' and kw['compute_type'] == 'int8'
    call = eng.model.calls[0]
    assert call['language'] == 'en' and call['vad_filter'] is True and call['initial_prompt'] == 'People: Siobhan'


def test_model_loads_lazily_once_and_unloads_when_idle(fake, monkeypatch):
    eng, now = fake
    monkeypatch.setenv('WHISPER_MODEL', 'small')
    assert FakeModel.loads == [] and eng.model is None
    eng.transcribe(b'a'); eng.transcribe(b'b')
    assert len(FakeModel.loads) == 1 and FakeModel.loads[0][0] == 'small'
    now[0] = 599; eng.reap(); assert eng.model is not None
    now[0] = 601; eng.reap(); assert eng.model is None
    eng.transcribe(b'c'); assert len(FakeModel.loads) == 2


def test_errors_become_runtime_errors(fake, monkeypatch):
    eng, _ = fake
    with pytest.raises(RuntimeError, match='transcription failed: cannot decode'): eng.transcribe(b'bad')
    monkeypatch.setattr(FakeModel, '__init__', lambda self, *a, **k: (_ for _ in ()).throw(OSError('no disk')))
    eng.model = None
    with pytest.raises(RuntimeError, match='could not load the speech model'): eng.transcribe(b'x')
    monkeypatch.setitem(sys.modules, 'faster_whisper', None)
    with pytest.raises(RuntimeError, match='needs faster-whisper'): eng.transcribe(b'x')


def test_check_line_matches_the_engine(fake, monkeypatch):
    got = []
    line = lambda state, what, detail: got.append((state, detail))
    mic_check({'OPENAI_API_KEY': 'k'}, line); assert got[-1][0] == 'ok' and 'OpenAI' in got[-1][1]
    mic_check({'TRANSCRIBE': 'openai'}, line); assert got[-1][0] == 'warn' and 'OPENAI_API_KEY' in got[-1][1]
    monkeypatch.setattr(L, 'model_present', lambda name, d=None: False)
    mic_check({'TRANSCRIBE': 'local'}, line); assert got[-1][0] == 'warn' and 'not downloaded' in got[-1][1]
    monkeypatch.setattr(L, 'model_present', lambda name, d=None: True)
    mic_check({'TRANSCRIBE': 'local', 'WHISPER_MODEL': 'small'}, line)
    assert got[-1][0] == 'ok' and 'small' in got[-1][1] and 'stays on this computer' in got[-1][1]
    monkeypatch.setattr(L, 'available', lambda: False)
    mic_check({'TRANSCRIBE': 'local'}, line); assert got[-1][0] == 'warn' and 'not installed' in got[-1][1]

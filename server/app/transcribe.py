"""Speech to text for the mic: the PWA's recorded clip goes to OpenAI's transcription API.

The key comes from $OPENAI_API_KEY or, failing that, the gitignored OPENAI_API_KEY.txt at the repo root.
"""
import os
import re

import httpx

from .identity import ROOT

URL = 'https://api.openai.com/v1/audio/transcriptions'
MODEL = os.environ.get('OPENAI_TRANSCRIBE_MODEL', 'gpt-4o-transcribe')
FALLBACK = 'whisper-1'
KEY_FILE = os.path.join(ROOT, 'OPENAI_API_KEY.txt')
EXT = {'audio/webm': 'webm', 'audio/ogg': 'ogg', 'audio/mp4': 'm4a', 'audio/mpeg': 'mp3', 'audio/wav': 'wav', 'audio/x-wav': 'wav'}


def key():
    k = os.environ.get('OPENAI_API_KEY', '').strip()
    if not k and os.path.exists(KEY_FILE):
        with open(KEY_FILE) as f: k = f.read().strip()
    if not k: raise RuntimeError('no OpenAI key: set OPENAI_API_KEY or create OPENAI_API_KEY.txt')
    return k


def _post(audio: bytes, base: str, model: str, hint: str) -> str:
    data = {'model': model, 'language': 'en', 'response_format': 'json', 'temperature': '0'}
    if hint: data['prompt'] = hint[:800]
    r = httpx.post(URL, headers={'Authorization': f'Bearer {key()}'}, data=data,
                   files={'file': (f'clip.{EXT.get(base, "webm")}', audio, base)}, timeout=60)
    if r.status_code != 200:
        try: msg = r.json()['error']['message']
        except Exception: msg = r.text[:200]
        raise RuntimeError(f'transcription failed ({r.status_code}): {msg}')
    return r.json().get('text', '').strip()


def foreign(text: str) -> bool:
    """Mostly letters outside the Latin alphabet: the model drifted into another language despite language=en."""
    letters = [ch for ch in text if ch.isalpha()]
    return bool(letters) and sum(not ('a' <= ch.lower() <= 'z' or '\u00c0' <= ch <= '\u024f') for ch in letters) > len(letters) * .3


def _norm(s: str) -> str:
    return ' '.join(re.sub(r'[^a-z0-9 ]+', ' ', s.lower()).split())


def echo(text: str, hint: str) -> bool:
    """On silence or noise the model returns (part of) the hint instead of speech, or a stray label like "context:"."""
    t = _norm(text)
    return not t or (bool(hint) and f' {t} ' in f' {_norm(hint)} ') or (len(t.split()) == 1 and text.rstrip().endswith(':'))


def transcribe(audio: bytes, mime: str, hint: str = '') -> str:
    """Return the text of one clip, in English, or '' when nothing was said. `hint` (names, card title) helps the model
    spell people and projects right."""
    base = (mime or 'audio/webm').split(';')[0].strip()
    text = _post(audio, base, MODEL, hint)
    if foreign(text):   # whisper-1 holds to language=en; one retry there, and never hand on text Chris can't read
        text = _post(audio, base, FALLBACK, hint)
        if foreign(text): return ''
    return '' if echo(text, hint) else text

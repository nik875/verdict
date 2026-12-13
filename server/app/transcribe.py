"""Speech to text for the mic: the PWA's recorded clip goes to OpenAI's transcription API.

The key comes from $OPENAI_API_KEY or, failing that, the gitignored OPENAI_API_KEY.txt at the repo root.
"""
import os

import httpx

from .identity import ROOT

URL = 'https://api.openai.com/v1/audio/transcriptions'
MODEL = os.environ.get('OPENAI_TRANSCRIBE_MODEL', 'gpt-4o-transcribe')
KEY_FILE = os.path.join(ROOT, 'OPENAI_API_KEY.txt')
EXT = {'audio/webm': 'webm', 'audio/ogg': 'ogg', 'audio/mp4': 'm4a', 'audio/mpeg': 'mp3', 'audio/wav': 'wav', 'audio/x-wav': 'wav'}


def key():
    k = os.environ.get('OPENAI_API_KEY', '').strip()
    if not k and os.path.exists(KEY_FILE):
        with open(KEY_FILE) as f: k = f.read().strip()
    if not k: raise RuntimeError('no OpenAI key: set OPENAI_API_KEY or create OPENAI_API_KEY.txt')
    return k


def transcribe(audio: bytes, mime: str, hint: str = '') -> str:
    """Return the text of one clip. `hint` (names, card title) helps the model spell people and projects right."""
    base = (mime or 'audio/webm').split(';')[0].strip()
    data = {'model': MODEL, 'language': 'en', 'response_format': 'json'}
    if hint: data['prompt'] = hint[:800]
    r = httpx.post(URL, headers={'Authorization': f'Bearer {key()}'}, data=data,
                   files={'file': (f'clip.{EXT.get(base, "webm")}', audio, base)}, timeout=60)
    if r.status_code != 200:
        try: msg = r.json()['error']['message']
        except Exception: msg = r.text[:200]
        raise RuntimeError(f'transcription failed ({r.status_code}): {msg}')
    return r.json().get('text', '').strip()

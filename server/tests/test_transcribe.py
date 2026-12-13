"""Guards on the speech-to-text output: wrong language, and the hint echoed back on silence."""
import pytest

from app import transcribe as T

pytestmark = pytest.mark.no_data
HINT = 'About: Move the vendor demo. People: Chris, Dana Lee.'


def test_foreign():
    assert T.foreign('Скажи ей, что пятница подходит') and T.foreign('告诉她星期五可以')
    assert not T.foreign('Tell her Friday works.') and not T.foreign('Tell René ça va, 10:00') and not T.foreign('')


def test_echo():
    assert T.echo('About: Move the vendor demo.', HINT) and T.echo('Move the vendor demo.', HINT)
    assert T.echo('context:', HINT) and T.echo('  ', HINT)
    assert not T.echo('Tell Dana Lee Friday works.', HINT) and not T.echo('Yes.', HINT)


def test_retry_in_english_then_give_up(monkeypatch):
    seen = []
    def fake(outs):
        it = iter(outs)
        return lambda audio, base, model, hint: (seen.append(model), next(it))[1]
    monkeypatch.setattr(T, '_post', fake(['Скажи ей да', 'Tell her yes.']))
    assert T.transcribe(b'x', 'audio/webm', HINT) == 'Tell her yes.' and seen == [T.MODEL, T.FALLBACK]
    monkeypatch.setattr(T, '_post', fake(['Скажи ей да', 'Скажи ей да']))
    assert T.transcribe(b'x', 'audio/webm', HINT) == ''
    monkeypatch.setattr(T, '_post', fake(['About: Move the vendor demo.']))
    assert T.transcribe(b'x', 'audio/webm', HINT) == ''

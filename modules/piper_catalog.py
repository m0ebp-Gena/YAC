"""Pinned catalog of Piper models for YAC's supported languages."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import tempfile
from urllib.request import urlopen

BASE = 'https://huggingface.co/rhasspy/piper-voices/resolve/e9c8a39444359388adaa94255becb37a5a2b8e51/'
QUALITY_CODES = {'x_low': 'x', 'low': 'l', 'medium': 'm', 'high': 'h'}
DEFAULT_VOICES = {
    'en': 'en_US-ryan-low',
    'de': 'de_DE-kerstin-low',
    'es': 'es_ES-mls_10246-low',
    'pl': 'pl_PL-mls_6892-low',
}
DEFAULT_RATE = 125

# Speaker descriptions come from the Piper model cards or their source datasets.
VOICE_GENDERS = {
    'de_DE-thorsten': 'male',  # Thorsten-Voice/TV-44kHz-Full
    'de_DE-thorsten_emotional': 'male',
    'en_GB-alan': 'male',  # Mycroft Mimic 3 apope_low
    'en_GB-cori': 'female',  # brycebeattie.com/files/tts/
    'en_GB-jenny_dioco': 'female',
    'en_GB-northern_english_male': 'male',  # OpenSLR 83
    'en_GB-southern_english_female': 'female',
    'en_US-bryce': 'male',
    'en_US-hfc_female': 'female',  # Piper Hi-Fi Captain model cards
    'en_US-hfc_male': 'male',
    'en_US-john': 'male',
    'en_US-kristin': 'female',
    'en_US-ljspeech': 'female',
    'en_US-norman': 'male',
    'en_US-ryan': 'male',  # RyanSpeech, arXiv:2106.08468
    'pl_PL-bass': 'male',  # Piper bass model card
}


def gender(model, speaker=None):
    family = model.stem.rsplit('-', 1)[0]
    if family == 'es_ES-sharvard':
        # The SHARVARD model card documents speaker 0 (M) and speaker 1 (F).
        return {None: 'mixed', 0: 'male', 1: 'female'}.get(speaker)
    return VOICE_GENDERS.get(family)


@dataclass(frozen=True)
class Voice:
    name: str
    path: str
    files: tuple

    @property
    def locale(self):
        return self.path.split('/')[1]

    @property
    def short_name(self):
        quality = self.path.rsplit('/', 2)[-2]
        return f'{self.name} {QUALITY_CODES[quality]}'

    @property
    def size_mb(self):
        return sum(size for size, _ in self.files) / 1_000_000


# Metadata is a snapshot of voices.json at the pinned revision.
with Path(__file__).with_name('piper_catalog_data.json').open(encoding='utf-8') as stream:
    CATALOG = {key: Voice(*values) for key, values in json.load(stream).items()}


def fetch(path, target, size, checksum):
    digest = hashlib.md5(usedforsecurity=False)
    length = 0
    with urlopen(BASE + path, timeout=15) as response, target.open('wb') as output:
        while chunk := response.read(128 * 1024):
            length += len(chunk)
            if length > size:
                raise ValueError('Voice file exceeds its published size')
            digest.update(chunk)
            output.write(chunk)
    if length != size or digest.hexdigest() != checksum:
        raise ValueError('Voice download did not match the published file')


def install(voice, folder):
    folder.mkdir(parents=True, exist_ok=True)
    model = folder / Path(voice.path).name
    config = model.with_suffix('.onnx.json')
    card = model.with_suffix('.MODEL_CARD')
    if model.is_file() and config.is_file():
        return model
    with tempfile.TemporaryDirectory(prefix='.voice-', dir=folder) as directory:
        stage = Path(directory)
        sources = (voice.path, voice.path + '.json', voice.path.rsplit('/', 1)[0] + '/MODEL_CARD')
        targets = (model, config, card)
        for source, target, (size, checksum) in zip(sources, targets, voice.files):
            fetch(source, stage / target.name, size, checksum)
        created = []
        try:
            # Publish the model last so an interrupted download never appears in the chooser.
            for target in (config, card, model):
                if target.exists():
                    if target != model and target.read_bytes() == (stage / target.name).read_bytes():
                        continue
                    raise FileExistsError(target)
                target.hardlink_to(stage / target.name)
                created.append(target)
        except OSError:
            for target in reversed(created):
                target.unlink()
            raise
    return model

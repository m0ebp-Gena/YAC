"""Offline upgrade checks for the shared digital voice download."""
import hashlib
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

import update_yac
from modules import freedv_update as voice


class VoiceUpdateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.folder = self.root / 'freedv'
        self.folder.mkdir()
        self.target = 'linux-arm64'
        self.enterContext(patch.object(voice, 'engine_target', return_value=self.target))
        self.name = voice.asset_name(self.target)

    def metadata(self, name):
        prefix = 'https://github.com/' + update_yac.REPOSITORY + '/releases/download/v001-test/'
        return {'assets': [{'name': n, 'browser_download_url': prefix + n}
                           for n in (name, name + '.sha256')]}

    def test_christmas_archive_cannot_be_mistaken_for_the_combined_download(self):
        legacy = 'yac-freedv-' + self.target + '.zip'
        self.assertNotEqual(legacy, self.name)
        self.assertIsNone(voice.offer(self.root, self.metadata(legacy)))
        release = self.metadata(self.name)
        self.assertIsNotNone(voice.offer(self.root, release))
        for name in voice.files(self.target):
            path = self.folder / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b'installed')
        marker = self.folder / '.yac-bundle'
        marker.write_text(voice.bundle_id(release['assets'][0]))
        self.assertIsNone(voice.offer(self.root, release))
        (self.folder / 'horizon' / 'mondrian.bin').unlink()
        self.assertIsNotNone(voice.offer(self.root, release))

    def test_incomplete_horizon_download_preserves_working_freedv(self):
        previous = self.folder / voice.LIBRARIES[self.target][0]
        previous.write_bytes(b'previous receiver')
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as archive:
            for name in voice.files(self.target):
                if name != 'horizon/nora2.bin':
                    archive.writestr(name, b'incomplete')
        release = self.metadata(self.name)
        package = voice.offer(self.root, release)
        digest = hashlib.sha256(data.getvalue()).hexdigest()
        with patch.object(update_yac, 'fetch', side_effect=[
                data.getvalue(), (digest + '  ' + self.name).encode('ascii')]), \
                self.assertRaises(ValueError):
            voice.install(self.root, *package)
        self.assertEqual(previous.read_bytes(), b'previous receiver')
        self.assertEqual(list(self.folder.iterdir()), [previous])

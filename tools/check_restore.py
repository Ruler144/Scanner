"""Check a synthetic v1 snapshot against two trusted local images without mounting host data."""
import argparse
import os
import re
import subprocess

# The fixture runs as the image's service account in a fresh, networkless container.
# Only synthetic WAV and SQLite bytes travel between invocations via pipes.
FIXTURE = r"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import wave

from radio.archive import Archive
from radio.model import Channel, Clip

step = sys.argv[1]
assert os.geteuid() == os.getegid() == 18765
os.umask(0o077)
root = Path('/data')
assert not any(root.iterdir())
if step == 'upgrade':
    from radio.roots import validate_root
    validate_root(root, 'demo', initialize=True)

folder = root / 'demo' / 'archive'
database = folder / 'index.sqlite3'
if step != 'save':
    snapshot = json.loads(sys.stdin.buffer.read(1 << 20))
    key = snapshot['id']
    assert re.fullmatch('[0-9a-f]{32}', key)
    folder.mkdir(mode=0o700, parents=True)
    for name, path in [('db', database), ('wav', folder / (key + '.wav'))]:
        path.write_bytes(base64.b64decode(snapshot[name], validate=True))

pcm = b'\x84\x00\x7c\x49' * 800  # Fixed PCM16LE fixture across both images.
assert len(pcm) == 3200 and any(pcm)
start = 1780000000.125
archive = Archive(folder.parent, 'demo', 16 << 20, 0)
if step == 'save':
    channel = Channel(kind='trunked', system='Synthetic', name='Unit', talkgroup='12')
    key = archive.save(Clip(start, channel, (), pcm))
    archive.bookmark(key, True)
row, = archive.search()
assert row['id'] == key and row['start'] == start
assert row['bookmarked'] and row['talkgroup'] == '12'
wav = archive.path(key)
with wave.open(str(wav)) as stream:
    assert stream.getframerate() == 8000 and stream.readframes(1600) == pcm
if step == 'upgrade':
    archive.save(Clip(start + 1, Channel(), (), pcm))
    assert len(archive.search()) == 2
archive.close()
db = sqlite3.connect(database)
assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)
db.close()
for path in root.rglob('*'):
    assert path.stat().st_mode & 0o777 == (0o700 if path.is_dir() else 0o600)
digest = hashlib.sha256(wav.read_bytes()).hexdigest()
if step == 'save':
    print(json.dumps(dict(id=key, sha=digest, db=base64.b64encode(database.read_bytes()).decode(),
                          wav=base64.b64encode(wav.read_bytes()).decode())))
else:
    assert digest == snapshot['sha']
"""


def check(image, step, fixture=b''):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9./:@_-]*', image):
        raise ValueError('Use a local image tag or digest')
    env = {k: v for k, v in os.environ.items() if k not in {
        "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH"
    }}
    args = [
        'docker', '--host=unix:///var/run/docker.sock', 'run', '-i', '--rm', '--pull=never',
        '--network=none', '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges',
        '--tmpfs', '/data:uid=18765,gid=18765,mode=0700,size=32m,noexec,nodev,nosuid',
        '--pids-limit=80', '--memory=384m', '--cpus=1', '--entrypoint=python',
        image, '-E', '-B', '-c', FIXTURE, step,
    ]
    return subprocess.run(args, input=fixture, stdout=subprocess.PIPE, env=env,
                          timeout=90, check=True).stdout


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('previous', help='local ed4d76e image')
    parser.add_argument('candidate', help='local image under test')
    args = parser.parse_args()
    original = check(args.previous, 'save')
    check(args.candidate, 'upgrade', original)
    check(args.previous, 'restore', original)
    print('Verified synthetic archive upgrade and rollback.')

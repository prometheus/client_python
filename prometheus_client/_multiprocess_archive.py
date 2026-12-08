from contextlib import contextmanager
import json
import os
from pathlib import Path
from tempfile import mkdtemp
from uuid import uuid4

from .mmap_dict import _write_all_values_to_file, MmapedDict

_METRIC_TYPES = ('counter', 'histogram', 'summary')
_MANIFEST = '.prometheus-archive.json'
_ARCHIVE_PREFIX = '.prometheus-archive-'
_PENDING_ID = '_retired_'


@contextmanager
def _lock(directory, *, exclusive):
    import fcntl

    with (directory / '.prometheus-archive.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield


def _manifest(directory):
    try:
        return json.loads((directory / _MANIFEST).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {'archive': None, 'sources': {}}


def _file_identity(path):
    stat = path.stat()
    return [stat.st_ino, stat.st_ctime_ns]


def _was_archived(path, sources):
    identity = sources.get(path.name)
    if identity is not None:
        try:
            return _file_identity(path) == identity
        except FileNotFoundError:
            return False
    return False


def _cleanup(directory, manifest):
    for name in manifest['sources']:
        path = directory / name
        if _was_archived(path, manifest['sources']):
            path.unlink()
    for generation in directory.glob(f'{_ARCHIVE_PREFIX}*'):
        if generation.name != manifest['archive']:
            for path in generation.glob('*.db'):
                path.unlink()
            generation.rmdir()


def _write_archive_file(target, inputs):
    totals = {}
    for path in inputs:
        for key, value, _, _ in MmapedDict.read_all_values_from_file(str(path)):
            totals[key] = totals.get(key, 0.0) + value
    _write_all_values_to_file(target, ((key, value, 0.0) for key, value in totals.items()))


def _compact_files(directory, previous, files):
    if not files:
        return 0

    sources = {path.name: _file_identity(path) for path in files}
    generation = Path(mkdtemp(prefix=_ARCHIVE_PREFIX, dir=directory))
    for metric_type in _METRIC_TYPES:
        archive_name = f'{metric_type}_archive.db'
        inputs = []
        if previous['archive']:
            archived = directory / previous['archive'] / archive_name
            if archived.is_file():
                inputs.append(archived)
        inputs.extend(path for path in files if path.name.startswith(f'{metric_type}_'))
        if inputs:
            _write_archive_file(generation / archive_name, inputs)

    # Publish the totals and consumed files together before deleting originals.
    manifest = {'archive': generation.name, 'sources': sources}
    pending = directory / '.prometheus-archive.pending'
    with pending.open('w', encoding='utf-8') as output:
        json.dump(manifest, output)
        output.flush()
        os.fsync(output.fileno())
    pending.replace(directory / _MANIFEST)
    _cleanup(directory, manifest)
    return len(files)


def compact_process_files(directory, pid):
    directory = Path(directory)
    with _lock(directory, exclusive=True):
        previous = _manifest(directory)
        retired = []
        generation_id = uuid4().hex
        for metric_type in _METRIC_TYPES:
            path = directory / f'{metric_type}_{pid}.db'
            target = directory / f'{metric_type}{_PENDING_ID}{generation_id}.db'
            try:
                # Retired files still match the collector's glob, but a new
                # process reusing the PID will open a different filename.
                retired.append(path.rename(target))
            except FileNotFoundError:
                continue
        _cleanup(directory, previous)
        _compact_files(directory, previous, retired)


def retry_retired_files(directory):
    directory = Path(directory)
    with _lock(directory, exclusive=True):
        previous = _manifest(directory)
        _cleanup(directory, previous)
        retired = [
            path
            for metric_type in _METRIC_TYPES
            for path in sorted(directory.glob(f'{metric_type}{_PENDING_ID}*.db'))
        ]
        return _compact_files(directory, previous, retired)


@contextmanager
def collect_compacted_files(directory):
    directory = Path(directory)
    with _lock(directory, exclusive=False):
        manifest = _manifest(directory)
        files = [
            str(path) for path in directory.glob('*.db')
            if not _was_archived(path, manifest['sources'])
        ]
        if manifest['archive']:
            files.extend(str(path) for path in (directory / manifest['archive']).glob('*.db'))
        yield files

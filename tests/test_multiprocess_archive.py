import errno
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import skipUnless, TestCase
from unittest.mock import patch

from prometheus_client import _multiprocess_archive
from prometheus_client.mmap_dict import mmap_key, MmapedDict
from prometheus_client.multiprocess import (
    mark_process_dead, MultiProcessCollector, retry_failed_compactions,
)


def _samples(metrics):
    return {
        (sample.name, tuple(sorted(sample.labels.items()))): sample.value
        for metric in metrics
        for sample in metric.samples
    }


@skipUnless(os.name == 'posix', 'Prometheus archival uses POSIX file locks')
class PrometheusArchiveTests(TestCase):
    def setUp(self):
        tempdir = TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        self.directory = Path(tempdir.name)

    def _write(self, metric_type, pid, entries):
        path = self.directory / f'{metric_type}_{pid}.db'
        metrics = MmapedDict(str(path))
        try:
            for family, name, labels, value in entries:
                key = mmap_key(family, name, tuple(labels), tuple(labels.values()), 'test metric')
                metrics.write_value(key, value, 0)
        finally:
            metrics.close()

    def _populate(self, pid, count):
        self._write('counter', pid, [('requests', 'requests_total', {'view': 'profile'}, count)])
        self._write('histogram', pid, [
            ('duration', 'duration_bucket', {'le': '1.0'}, count),
            ('duration', 'duration_bucket', {'le': '+Inf'}, 1),
            ('duration', 'duration_sum', {}, count + 2.5),
        ])
        self._write('summary', pid, [
            ('payload', 'payload_count', {}, count),
            ('payload', 'payload_sum', {}, count * 2),
        ])

    def _stock(self):
        return _samples(MultiProcessCollector(None, path=str(self.directory)).collect())

    def _archived(self):
        return _samples(MultiProcessCollector(None, path=str(self.directory), compact=True).collect())

    def test_archives_reaped_workers_and_preserves_metric_samples(self):
        self._populate(10, 4)
        self._populate(20, 7)
        self._populate(30, 2)
        self._write('gauge_all', 10, [('queued', 'queued', {}, 8)])
        expected = self._stock()

        for pid in (10, 20, 10):
            mark_process_dead(pid, path=str(self.directory), compact=True)
            self.assertEqual(self._archived(), expected)

        self.assertEqual(
            {path.name for path in self.directory.glob('*.db')},
            {'counter_30.db', 'histogram_30.db', 'summary_30.db', 'gauge_all_10.db'},
        )
        self.assertEqual(len(list(self.directory.glob('.prometheus-archive-*/*.db'))), 3)

    def test_interruption_after_publish_does_not_double_count(self):
        self._populate(10, 4)
        self._populate(20, 7)
        expected = self._stock()
        original_cleanup = _multiprocess_archive._cleanup

        def interrupted_cleanup(directory, manifest):
            if manifest['sources']:
                raise OSError('interrupted after publishing')
            original_cleanup(directory, manifest)

        with patch.object(_multiprocess_archive, '_cleanup', side_effect=interrupted_cleanup):
            with self.assertRaises(OSError):
                mark_process_dead(10, path=str(self.directory), compact=True)

        self.assertEqual(len(list(self.directory.glob('counter_retired_*.db'))), 1)
        self.assertEqual(self._archived(), expected)
        self.assertEqual(retry_failed_compactions(str(self.directory)), 0)
        self.assertEqual(list(self.directory.glob('counter_retired_*.db')), [])
        self.assertEqual(self._archived(), expected)

    def test_failed_archive_remains_visible_and_is_retried_without_reused_pid(self):
        self._populate(10, 4)
        self._populate(20, 7)
        expected = self._stock()
        directory = str(self.directory)
        mark_process_dead(10, path=directory, compact=True)

        with patch.object(_multiprocess_archive.os, 'fsync', side_effect=OSError(errno.ENOSPC, 'disk full')):
            with self.assertRaises(OSError):
                mark_process_dead(20, path=directory, compact=True)
            self.assertEqual(self._archived(), expected)
            with self.assertRaises(OSError):
                retry_failed_compactions(directory)
            self.assertEqual(self._archived(), expected)

        self.assertEqual(len(list(self.directory.glob('*_retired_*.db'))), 3)
        self.assertFalse((self.directory / 'counter_20.db').exists())
        # A new worker with the same PID writes a fresh file while the old
        # worker's snapshot waits to be recovered.
        self._populate(20, 2)
        reused_pid_samples = self._archived()
        command = [sys.executable, '-m', 'prometheus_client.multiprocess_recovery', directory]
        self.assertIn('Compacted 3 retired metric files', subprocess.check_output(command, text=True))

        self.assertEqual(self._archived(), reused_pid_samples)
        self.assertTrue((self.directory / 'counter_20.db').is_file())
        self.assertEqual(retry_failed_compactions(directory), 0)

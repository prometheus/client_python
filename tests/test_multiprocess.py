import glob
import math
import os
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest import mock
import warnings

from prometheus_client import mmap_dict, values
from prometheus_client.core import (
    CollectorRegistry, Counter, Exemplar, Gauge, Histogram, Sample, Summary,
)
from prometheus_client.multiprocess import (
    mark_process_dead, MultiProcessCollector,
)
from prometheus_client.openmetrics.exposition import \
    generate_latest as openmetrics_generate_latest
from prometheus_client.values import (
    get_value_class, MultiProcessValue, MutexValue,
)


class TestMultiProcessDeprecation(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.mkdtemp()

    def tearDown(self):
        os.environ.pop('prometheus_multiproc_dir', None)
        os.environ.pop('PROMETHEUS_MULTIPROC_DIR', None)
        values.close_all_multiprocess_files()
        values.ValueClass = MutexValue
        shutil.rmtree(self.tempdir)

    def test_deprecation_warning(self):
        os.environ['prometheus_multiproc_dir'] = self.tempdir
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            values.ValueClass = get_value_class()
            registry = CollectorRegistry()
            collector = MultiProcessCollector(registry)
            Counter('c', 'help', registry=None)

            assert os.environ['PROMETHEUS_MULTIPROC_DIR'] == self.tempdir
            if os.name != 'nt':
                assert len(w) == 1
                assert issubclass(w[-1].category, DeprecationWarning)
                assert "PROMETHEUS_MULTIPROC_DIR" in str(w[-1].message)
            else:
                assert len(w) == 0

    def test_mark_process_dead_respects_lowercase(self):
        os.environ['prometheus_multiproc_dir'] = self.tempdir
        # Just test that this does not raise with a lowercase env var. The
        # logic is tested elsewhere.
        mark_process_dead(123)

    def test_mark_process_dead_noop_when_path_unset(self):
        os.environ.pop('prometheus_multiproc_dir', None)
        os.environ.pop('PROMETHEUS_MULTIPROC_DIR', None)
        mark_process_dead(123)


class TestMultiProcess(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.mkdtemp()
        os.environ['PROMETHEUS_MULTIPROC_DIR'] = self.tempdir
        values.ValueClass = MultiProcessValue(lambda: 123)
        self.registry = CollectorRegistry(support_collectors_without_names=True)
        self.collector = MultiProcessCollector(self.registry)

    @property
    def _value_class(self):
        return

    def tearDown(self):
        del os.environ['PROMETHEUS_MULTIPROC_DIR']
        values.close_all_multiprocess_files()
        values.ValueClass = MutexValue
        shutil.rmtree(self.tempdir)

    def test_counter_adds(self):
        c1 = Counter('c', 'help', registry=None)
        values.ValueClass = MultiProcessValue(lambda: 456)
        c2 = Counter('c', 'help', registry=None)
        self.assertEqual(0, self.registry.get_sample_value('c_total'))
        c1.inc(1)
        c2.inc(2)
        self.assertEqual(3, self.registry.get_sample_value('c_total'))

    def test_summary_adds(self):
        s1 = Summary('s', 'help', registry=None)
        values.ValueClass = MultiProcessValue(lambda: 456)
        s2 = Summary('s', 'help', registry=None)
        self.assertEqual(0, self.registry.get_sample_value('s_count'))
        self.assertEqual(0, self.registry.get_sample_value('s_sum'))
        s1.observe(1)
        s2.observe(2)
        self.assertEqual(2, self.registry.get_sample_value('s_count'))
        self.assertEqual(3, self.registry.get_sample_value('s_sum'))

    def test_histogram_adds(self):
        h1 = Histogram('h', 'help', registry=None)
        values.ValueClass = MultiProcessValue(lambda: 456)
        h2 = Histogram('h', 'help', registry=None)
        self.assertEqual(0, self.registry.get_sample_value('h_count'))
        self.assertEqual(0, self.registry.get_sample_value('h_sum'))
        self.assertEqual(0, self.registry.get_sample_value('h_bucket', {'le': '5.0'}))
        h1.observe(1)
        h2.observe(2)
        self.assertEqual(2, self.registry.get_sample_value('h_count'))
        self.assertEqual(3, self.registry.get_sample_value('h_sum'))
        self.assertEqual(2, self.registry.get_sample_value('h_bucket', {'le': '5.0'}))

    def test_histogram_nan(self):
        h1 = Histogram('h', 'help', registry=None)
        values.ValueClass = MultiProcessValue(lambda: 456)
        h2 = Histogram('h', 'help', registry=None)
        h1.observe(float('nan'))
        h2.observe(2)

        self.assertEqual(1, self.registry.get_sample_value('h_bucket', {'le': '5.0'}))
        self.assertEqual(2, self.registry.get_sample_value('h_bucket', {'le': '+Inf'}))
        self.assertEqual(2, self.registry.get_sample_value('h_count'))
        self.assertTrue(math.isnan(self.registry.get_sample_value('h_sum')))

    def test_histogram_negative_buckets(self):
        h1 = Histogram('h', 'help', labelnames=['l'], buckets=[-1, 0, 1], registry=None)
        values.ValueClass = MultiProcessValue(lambda: 456)
        h2 = Histogram('h', 'help', labelnames=['l'], buckets=[-1, 0, 1], registry=None)
        h1.labels('x').observe(-0.5)
        h2.labels('x').observe(2)

        self.assertEqual(1, self.registry.get_sample_value('h_bucket', {'l': 'x', 'le': '0.0'}))
        self.assertEqual(2, self.registry.get_sample_value('h_bucket', {'l': 'x', 'le': '+Inf'}))
        self.assertEqual(2, self.registry.get_sample_value('h_count', {'l': 'x'}))
        self.assertEqual(1.5, self.registry.get_sample_value('h_sum', {'l': 'x'}))
        # OpenMetrics 1.0 doesn't allow _sum with negative buckets, or _count without _sum. 2.0 has both.
        om_1_0 = openmetrics_generate_latest(self.registry, version='1.0.0')
        self.assertNotIn(b'h_sum', om_1_0)
        self.assertNotIn(b'h_count', om_1_0)
        om_2_0 = openmetrics_generate_latest(self.registry, version='2.0.0')
        self.assertIn(b'h_sum{l="x"} 1.5', om_2_0)
        self.assertIn(b'h_count{l="x"} 2.0', om_2_0)

    def test_gauge_all(self):
        g1 = Gauge('g', 'help', registry=None)
        values.ValueClass = MultiProcessValue(lambda: 456)
        g2 = Gauge('g', 'help', registry=None)
        self.assertEqual(0, self.registry.get_sample_value('g', {'pid': '123'}))
        self.assertEqual(0, self.registry.get_sample_value('g', {'pid': '456'}))
        g1.set(1)
        g2.set(2)
        mark_process_dead(123)
        self.assertEqual(1, self.registry.get_sample_value('g', {'pid': '123'}))
        self.assertEqual(2, self.registry.get_sample_value('g', {'pid': '456'}))

    def test_gauge_liveall(self):
        g1 = Gauge('g', 'help', registry=None, multiprocess_mode='liveall')
        values.ValueClass = MultiProcessValue(lambda: 456)
        g2 = Gauge('g', 'help', registry=None, multiprocess_mode='liveall')
        self.assertEqual(0, self.registry.get_sample_value('g', {'pid': '123'}))
        self.assertEqual(0, self.registry.get_sample_value('g', {'pid': '456'}))
        g1.set(1)
        g2.set(2)
        self.assertEqual(1, self.registry.get_sample_value('g', {'pid': '123'}))
        self.assertEqual(2, self.registry.get_sample_value('g', {'pid': '456'}))
        values.close_all_multiprocess_files()
        mark_process_dead(123, os.environ['PROMETHEUS_MULTIPROC_DIR'])
        self.assertEqual(None, self.registry.get_sample_value('g', {'pid': '123'}))
        self.assertEqual(2, self.registry.get_sample_value('g', {'pid': '456'}))

    def test_gauge_min(self):
        g1 = Gauge('g', 'help', registry=None, multiprocess_mode='min')
        values.ValueClass = MultiProcessValue(lambda: 456)
        g2 = Gauge('g', 'help', registry=None, multiprocess_mode='min')
        self.assertEqual(0, self.registry.get_sample_value('g'))
        g1.set(1)
        g2.set(2)
        self.assertEqual(1, self.registry.get_sample_value('g'))

    def test_gauge_livemin(self):
        g1 = Gauge('g', 'help', registry=None, multiprocess_mode='livemin')
        values.ValueClass = MultiProcessValue(lambda: 456)
        g2 = Gauge('g', 'help', registry=None, multiprocess_mode='livemin')
        self.assertEqual(0, self.registry.get_sample_value('g'))
        g1.set(1)
        g2.set(2)
        self.assertEqual(1, self.registry.get_sample_value('g'))
        values.close_all_multiprocess_files()
        mark_process_dead(123, os.environ['PROMETHEUS_MULTIPROC_DIR'])
        self.assertEqual(2, self.registry.get_sample_value('g'))

    def test_gauge_max(self):
        g1 = Gauge('g', 'help', registry=None, multiprocess_mode='max')
        values.ValueClass = MultiProcessValue(lambda: 456)
        g2 = Gauge('g', 'help', registry=None, multiprocess_mode='max')
        self.assertEqual(0, self.registry.get_sample_value('g'))
        g1.set(1)
        g2.set(2)
        self.assertEqual(2, self.registry.get_sample_value('g'))

    def test_gauge_livemax(self):
        g1 = Gauge('g', 'help', registry=None, multiprocess_mode='livemax')
        values.ValueClass = MultiProcessValue(lambda: 456)
        g2 = Gauge('g', 'help', registry=None, multiprocess_mode='livemax')
        self.assertEqual(0, self.registry.get_sample_value('g'))
        g1.set(2)
        g2.set(1)
        self.assertEqual(2, self.registry.get_sample_value('g'))
        values.close_all_multiprocess_files()
        mark_process_dead(123, os.environ['PROMETHEUS_MULTIPROC_DIR'])
        self.assertEqual(1, self.registry.get_sample_value('g'))

    def test_gauge_sum(self):
        g1 = Gauge('g', 'help', registry=None, multiprocess_mode='sum')
        values.ValueClass = MultiProcessValue(lambda: 456)
        g2 = Gauge('g', 'help', registry=None, multiprocess_mode='sum')
        self.assertEqual(0, self.registry.get_sample_value('g'))
        g1.set(1)
        g2.set(2)
        self.assertEqual(3, self.registry.get_sample_value('g'))
        values.close_all_multiprocess_files()
        mark_process_dead(123, os.environ['PROMETHEUS_MULTIPROC_DIR'])
        self.assertEqual(3, self.registry.get_sample_value('g'))

    def test_gauge_livesum(self):
        g1 = Gauge('g', 'help', registry=None, multiprocess_mode='livesum')
        values.ValueClass = MultiProcessValue(lambda: 456)
        g2 = Gauge('g', 'help', registry=None, multiprocess_mode='livesum')
        self.assertEqual(0, self.registry.get_sample_value('g'))
        g1.set(1)
        g2.set(2)
        self.assertEqual(3, self.registry.get_sample_value('g'))
        values.close_all_multiprocess_files()
        mark_process_dead(123, os.environ['PROMETHEUS_MULTIPROC_DIR'])
        self.assertEqual(2, self.registry.get_sample_value('g'))

    def test_gauge_mostrecent(self):
        g1 = Gauge('g', 'help', registry=None, multiprocess_mode='mostrecent')
        values.ValueClass = MultiProcessValue(lambda: 456)
        g2 = Gauge('g', 'help', registry=None, multiprocess_mode='mostrecent')
        # Give each set() a distinct timestamp so the result doesn't depend on
        # clock resolution or the order the .db files are read in.
        with mock.patch('prometheus_client.metrics.time.time', side_effect=[1.0, 2.0]):
            g2.set(2)
            g1.set(1)
        self.assertEqual(1, self.registry.get_sample_value('g'))
        values.close_all_multiprocess_files()
        mark_process_dead(123, os.environ['PROMETHEUS_MULTIPROC_DIR'])
        self.assertEqual(1, self.registry.get_sample_value('g'))

    def test_gauge_livemostrecent(self):
        g1 = Gauge('g', 'help', registry=None, multiprocess_mode='livemostrecent')
        values.ValueClass = MultiProcessValue(lambda: 456)
        g2 = Gauge('g', 'help', registry=None, multiprocess_mode='livemostrecent')
        # Give each set() a distinct timestamp so the result doesn't depend on
        # clock resolution or the order the .db files are read in.
        with mock.patch('prometheus_client.metrics.time.time', side_effect=[1.0, 2.0]):
            g2.set(2)
            g1.set(1)
        self.assertEqual(1, self.registry.get_sample_value('g'))
        values.close_all_multiprocess_files()
        mark_process_dead(123, os.environ['PROMETHEUS_MULTIPROC_DIR'])
        self.assertEqual(2, self.registry.get_sample_value('g'))

    def test_gauge_mostrecent_never_set(self):
        # A child created but never set() has a stored timestamp of 0. It must
        # still be reported as 0, like every other gauge mode, rather than
        # dropped from collection because 0 is not strictly greater than the
        # default timestamp of 0.
        Gauge('g', 'help', registry=None, multiprocess_mode='mostrecent')
        values.ValueClass = MultiProcessValue(lambda: 456)
        Gauge('g', 'help', registry=None, multiprocess_mode='mostrecent')
        self.assertEqual(0, self.registry.get_sample_value('g'))

    def test_namespace_subsystem(self):
        c1 = Counter('c', 'help', registry=None, namespace='ns', subsystem='ss')
        c1.inc(1)
        self.assertEqual(1, self.registry.get_sample_value('ns_ss_c_total'))

    def test_counter_across_forks(self):
        pid = 0
        values.ValueClass = MultiProcessValue(lambda: pid)
        c1 = Counter('c', 'help', registry=None)
        self.assertEqual(0, self.registry.get_sample_value('c_total'))
        c1.inc(1)
        c1.inc(1)
        pid = 1
        c1.inc(1)
        self.assertEqual(3, self.registry.get_sample_value('c_total'))
        self.assertEqual(1, c1._value.get())

    def test_initialization_detects_pid_change(self):
        pid = 0
        values.ValueClass = MultiProcessValue(lambda: pid)

        # can not inspect the files cache directly, as it's a closure, so we
        # check for the actual files themselves
        def files():
            fs = os.listdir(os.environ['PROMETHEUS_MULTIPROC_DIR'])
            fs.sort()
            return fs

        c1 = Counter('c1', 'c1', registry=None)
        self.assertEqual(files(), ['counter_0.db'])
        c2 = Counter('c2', 'c2', registry=None)
        self.assertEqual(files(), ['counter_0.db'])
        pid = 1
        c3 = Counter('c3', 'c3', registry=None)
        self.assertEqual(files(), ['counter_0.db', 'counter_1.db'])

    def test_collect(self):
        pid = 0
        values.ValueClass = MultiProcessValue(lambda: pid)
        labels = {i: i for i in 'abcd'}

        def add_label(key, value):
            l = labels.copy()
            l[key] = value
            return l

        c = Counter('c', 'help', labelnames=labels.keys(), registry=None)
        g = Gauge('g', 'help', labelnames=labels.keys(), registry=None)
        h = Histogram('h', 'help', labelnames=labels.keys(), registry=None)

        c.labels(**labels).inc(1)
        g.labels(**labels).set(1)
        h.labels(**labels).observe(1)

        pid = 1

        c.labels(**labels).inc(1)
        g.labels(**labels).set(1)
        h.labels(**labels).observe(5)

        metrics = {m.name: m for m in self.collector.collect()}

        self.assertEqual(
            metrics['c'].samples, [Sample('c_total', labels, 2.0)]
        )
        metrics['g'].samples.sort(key=lambda x: x[1]['pid'])
        self.assertEqual(metrics['g'].samples, [
            Sample('g', add_label('pid', '0'), 1.0),
            Sample('g', add_label('pid', '1'), 1.0),
        ])

        expected_histogram = [
            Sample('h_sum', labels, 6.0),
            Sample('h_bucket', add_label('le', '0.005'), 0.0),
            Sample('h_bucket', add_label('le', '0.01'), 0.0),
            Sample('h_bucket', add_label('le', '0.025'), 0.0),
            Sample('h_bucket', add_label('le', '0.05'), 0.0),
            Sample('h_bucket', add_label('le', '0.075'), 0.0),
            Sample('h_bucket', add_label('le', '0.1'), 0.0),
            Sample('h_bucket', add_label('le', '0.25'), 0.0),
            Sample('h_bucket', add_label('le', '0.5'), 0.0),
            Sample('h_bucket', add_label('le', '0.75'), 0.0),
            Sample('h_bucket', add_label('le', '1.0'), 1.0),
            Sample('h_bucket', add_label('le', '2.5'), 1.0),
            Sample('h_bucket', add_label('le', '5.0'), 2.0),
            Sample('h_bucket', add_label('le', '7.5'), 2.0),
            Sample('h_bucket', add_label('le', '10.0'), 2.0),
            Sample('h_bucket', add_label('le', '+Inf'), 2.0),
            Sample('h_count', labels, 2.0),
        ]

        self.assertEqual(metrics['h'].samples, expected_histogram)

    def test_collect_histogram_ordering(self):
        pid = 0
        values.ValueClass = MultiProcessValue(lambda: pid)
        labels = {i: i for i in 'abcd'}

        def add_label(key, value):
            l = labels.copy()
            l[key] = value
            return l

        h = Histogram('h', 'help', labelnames=['view'], registry=None)

        h.labels(view='view1').observe(1)

        pid = 1

        h.labels(view='view1').observe(5)
        h.labels(view='view2').observe(1)

        metrics = {m.name: m for m in self.collector.collect()}

        expected_histogram = [
            Sample('h_sum', {'view': 'view1'}, 6.0),
            Sample('h_bucket', {'view': 'view1', 'le': '0.005'}, 0.0),
            Sample('h_bucket', {'view': 'view1', 'le': '0.01'}, 0.0),
            Sample('h_bucket', {'view': 'view1', 'le': '0.025'}, 0.0),
            Sample('h_bucket', {'view': 'view1', 'le': '0.05'}, 0.0),
            Sample('h_bucket', {'view': 'view1', 'le': '0.075'}, 0.0),
            Sample('h_bucket', {'view': 'view1', 'le': '0.1'}, 0.0),
            Sample('h_bucket', {'view': 'view1', 'le': '0.25'}, 0.0),
            Sample('h_bucket', {'view': 'view1', 'le': '0.5'}, 0.0),
            Sample('h_bucket', {'view': 'view1', 'le': '0.75'}, 0.0),
            Sample('h_bucket', {'view': 'view1', 'le': '1.0'}, 1.0),
            Sample('h_bucket', {'view': 'view1', 'le': '2.5'}, 1.0),
            Sample('h_bucket', {'view': 'view1', 'le': '5.0'}, 2.0),
            Sample('h_bucket', {'view': 'view1', 'le': '7.5'}, 2.0),
            Sample('h_bucket', {'view': 'view1', 'le': '10.0'}, 2.0),
            Sample('h_bucket', {'view': 'view1', 'le': '+Inf'}, 2.0),
            Sample('h_count', {'view': 'view1'}, 2.0),
            Sample('h_sum', {'view': 'view2'}, 1.0),
            Sample('h_bucket', {'view': 'view2', 'le': '0.005'}, 0.0),
            Sample('h_bucket', {'view': 'view2', 'le': '0.01'}, 0.0),
            Sample('h_bucket', {'view': 'view2', 'le': '0.025'}, 0.0),
            Sample('h_bucket', {'view': 'view2', 'le': '0.05'}, 0.0),
            Sample('h_bucket', {'view': 'view2', 'le': '0.075'}, 0.0),
            Sample('h_bucket', {'view': 'view2', 'le': '0.1'}, 0.0),
            Sample('h_bucket', {'view': 'view2', 'le': '0.25'}, 0.0),
            Sample('h_bucket', {'view': 'view2', 'le': '0.5'}, 0.0),
            Sample('h_bucket', {'view': 'view2', 'le': '0.75'}, 0.0),
            Sample('h_bucket', {'view': 'view2', 'le': '1.0'}, 1.0),
            Sample('h_bucket', {'view': 'view2', 'le': '2.5'}, 1.0),
            Sample('h_bucket', {'view': 'view2', 'le': '5.0'}, 1.0),
            Sample('h_bucket', {'view': 'view2', 'le': '7.5'}, 1.0),
            Sample('h_bucket', {'view': 'view2', 'le': '10.0'}, 1.0),
            Sample('h_bucket', {'view': 'view2', 'le': '+Inf'}, 1.0),
            Sample('h_count', {'view': 'view2'}, 1.0),
        ]

        self.assertEqual(metrics['h'].samples, expected_histogram)

    def test_restrict(self):
        pid = 0
        values.ValueClass = MultiProcessValue(lambda: pid)
        labels = {i: i for i in 'abcd'}

        def add_label(key, value):
            l = labels.copy()
            l[key] = value
            return l

        c = Counter('c', 'help', labelnames=labels.keys(), registry=None)
        g = Gauge('g', 'help', labelnames=labels.keys(), registry=None)

        c.labels(**labels).inc(1)
        g.labels(**labels).set(1)

        pid = 1

        c.labels(**labels).inc(1)
        g.labels(**labels).set(1)

        metrics = {m.name: m for m in self.registry.restricted_registry(['c_total']).collect()}

        self.assertEqual(metrics.keys(), {'c'})

        self.assertEqual(
            metrics['c'].samples, [Sample('c_total', labels, 2.0)]
        )

    def test_collect_preserves_help(self):
        pid = 0
        values.ValueClass = MultiProcessValue(lambda: pid)
        labels = {i: i for i in 'abcd'}

        c = Counter('c', 'c help', labelnames=labels.keys(), registry=None)
        g = Gauge('g', 'g help', labelnames=labels.keys(), registry=None)
        h = Histogram('h', 'h help', labelnames=labels.keys(), registry=None)

        c.labels(**labels).inc(1)
        g.labels(**labels).set(1)
        h.labels(**labels).observe(1)

        pid = 1

        c.labels(**labels).inc(1)
        g.labels(**labels).set(1)
        h.labels(**labels).observe(5)

        metrics = {m.name: m for m in self.collector.collect()}

        self.assertEqual(metrics['c'].documentation, 'c help')
        self.assertEqual(metrics['g'].documentation, 'g help')
        self.assertEqual(metrics['h'].documentation, 'h help')

    def test_merge_no_accumulate(self):
        pid = 0
        values.ValueClass = MultiProcessValue(lambda: pid)
        labels = {i: i for i in 'abcd'}

        def add_label(key, value):
            l = labels.copy()
            l[key] = value
            return l

        h = Histogram('h', 'help', labelnames=labels.keys(), registry=None)
        h.labels(**labels).observe(1)
        pid = 1
        h.labels(**labels).observe(5)

        path = os.path.join(os.environ['PROMETHEUS_MULTIPROC_DIR'], '*.db')
        files = glob.glob(path)
        metrics = {
            m.name: m for m in self.collector.merge(files, accumulate=False)
        }

        expected_histogram = [
            Sample('h_sum', labels, 6.0),
            Sample('h_bucket', add_label('le', '0.005'), 0.0),
            Sample('h_bucket', add_label('le', '0.01'), 0.0),
            Sample('h_bucket', add_label('le', '0.025'), 0.0),
            Sample('h_bucket', add_label('le', '0.05'), 0.0),
            Sample('h_bucket', add_label('le', '0.075'), 0.0),
            Sample('h_bucket', add_label('le', '0.1'), 0.0),
            Sample('h_bucket', add_label('le', '0.25'), 0.0),
            Sample('h_bucket', add_label('le', '0.5'), 0.0),
            Sample('h_bucket', add_label('le', '0.75'), 0.0),
            Sample('h_bucket', add_label('le', '1.0'), 1.0),
            Sample('h_bucket', add_label('le', '2.5'), 0.0),
            Sample('h_bucket', add_label('le', '5.0'), 1.0),
            Sample('h_bucket', add_label('le', '7.5'), 0.0),
            Sample('h_bucket', add_label('le', '10.0'), 0.0),
            Sample('h_bucket', add_label('le', '+Inf'), 0.0),
        ]

        self.assertEqual(metrics['h'].samples, expected_histogram)

    def test_missing_gauge_file_during_merge(self):
        # These files don't exist, just like if mark_process_dead(9999999) had been
        # called during self.collector.collect(), after the glob found it
        # but before the merge actually happened.
        # This should not raise and return no metrics
        self.assertFalse(self.collector.merge([
            os.path.join(self.tempdir, 'gauge_liveall_9999999.db'),
            os.path.join(self.tempdir, 'gauge_livesum_9999999.db'),
        ]))

    def test_uninitialized_file_during_merge(self):
        # This file exists but is still zero bytes, just like a file created by
        # MmapedDict.__init__ that has not been truncated to its initial size
        # yet, or one left behind by a process that died in that window.
        # This should not raise and return no metrics
        empty_file = os.path.join(self.tempdir, 'counter_9999999.db')
        open(empty_file, 'wb').close()

        self.assertFalse(self.collector.merge([empty_file]))

    def test_uninitialized_file_does_not_hide_other_metrics(self):
        # A single unreadable file must not take the whole collection with it,
        # as an empty file can be left behind indefinitely: it is named after a
        # pid that never comes back, so nothing cleans it up.
        c = Counter('c', 'help', registry=None)
        c.inc(1)
        open(os.path.join(self.tempdir, 'counter_9999999.db'), 'wb').close()

        self.assertEqual(1, self.registry.get_sample_value('c_total'))

    def test_counter_exemplar(self):
        c1 = Counter('c', 'help', registry=None)
        values.ValueClass = MultiProcessValue(lambda: 456)
        c2 = Counter('c', 'help', registry=None)
        c1.inc(1, exemplar={'trace_id': 'one'})
        c2.inc(2, exemplar={'trace_id': 'two'})
        self.assertEqual({'trace_id': 'one'}, c1._value.get_exemplar().labels)
        (metric,) = self.collector.collect()
        (sample,) = [s for s in metric.samples if s.name == 'c_total']
        self.assertEqual(3, sample.value)
        self.assertEqual({'trace_id': 'two'}, sample.exemplar.labels)
        self.assertEqual(2, sample.exemplar.value)

    def test_counter_exemplar_newest_wins(self):
        c1 = Counter('c', 'help', ['l'], registry=None)
        values.ValueClass = MultiProcessValue(lambda: 456)
        c2 = Counter('c', 'help', ['l'], registry=None)
        with mock.patch('time.time', return_value=100.0):
            c2.labels('a').inc(exemplar={'trace_id': 'older'})
        with mock.patch('time.time', return_value=200.0):
            c1.labels('a').inc(exemplar={'trace_id': 'newer'})
        with mock.patch('time.time', return_value=50.0):
            c2.labels('b').inc(exemplar={'trace_id': 'only'})
        exemplars = {
            s.labels['l']: s.exemplar
            for m in self.collector.collect() for s in m.samples if s.name == 'c_total'
        }
        self.assertEqual(Exemplar({'trace_id': 'newer'}, 1, 200.0), exemplars['a'])
        self.assertEqual(Exemplar({'trace_id': 'only'}, 1, 50.0), exemplars['b'])

    def test_counter_without_exemplar(self):
        c1 = Counter('c', 'help', registry=None)
        c1.inc()
        self.assertEqual([], glob.glob(os.path.join(self.tempdir, '*.exemplars')))
        (metric,) = self.collector.collect()
        self.assertIsNone(metric.samples[0].exemplar)

    def test_histogram_exemplar(self):
        h1 = Histogram('h', 'help', buckets=[1, 5], registry=None)
        values.ValueClass = MultiProcessValue(lambda: 456)
        h2 = Histogram('h', 'help', buckets=[1, 5], registry=None)
        with mock.patch('time.time', return_value=10.0):
            h1.observe(0.5, {'trace_id': 'small'})
            h1.observe(3, {'trace_id': 'old'})
        with mock.patch('time.time', return_value=20.0):
            h2.observe(4, {'trace_id': 'new'})
        h2.observe(7)
        (metric,) = self.collector.collect()
        exemplars = {
            s.labels['le']: s.exemplar for s in metric.samples if s.name == 'h_bucket'}
        self.assertEqual(Exemplar({'trace_id': 'small'}, 0.5, 10.0), exemplars['1.0'])
        self.assertEqual(Exemplar({'trace_id': 'new'}, 4, 20.0), exemplars['5.0'])
        self.assertIsNone(exemplars['+Inf'])
        self.assertEqual(3, self.registry.get_sample_value('h_bucket', {'le': '5.0'}))
        self.assertEqual(4, self.registry.get_sample_value('h_count'))

    def test_exemplar_in_openmetrics_output(self):
        c = Counter('c', 'help', registry=None)
        c.inc(exemplar={'trace_id': 'abc'})
        with mock.patch('time.time', return_value=1.5):
            c.inc(exemplar={'trace_id': 'abd'})
        output = openmetrics_generate_latest(self.registry).decode()
        self.assertIn('c_total 2.0 # {trace_id="abd"} 1.0 1.5\n', output)

    def test_exemplar_file_does_not_grow(self):
        c = Counter('c', 'help', registry=None)
        c.inc(exemplar={'trace_id': 'first'})
        path = os.path.join(self.tempdir, 'counter_123.exemplars')
        size = os.path.getsize(path)
        used = mmap_dict._unpack_integer(open(path, 'rb').read(8), 0)[0]
        for i in range(500):
            c.inc(exemplar={'trace_id': 'trace-%d' % i})
        self.assertEqual(size, os.path.getsize(path))
        self.assertEqual(used, mmap_dict._unpack_integer(open(path, 'rb').read(8), 0)[0])
        (metric,) = self.collector.collect()
        self.assertEqual({'trace_id': 'trace-499'}, metric.samples[0].exemplar.labels)

    def test_exemplar_with_non_ascii_labels(self):
        labels = {'name': '\u00e9\u00e8\u4e2d\u6587' * 10, 'esc': '"\\\n'}
        h = Histogram('h', 'help', buckets=[1], registry=None)
        h.observe(0.5, labels)
        (metric,) = self.collector.collect()
        (sample,) = [s for s in metric.samples if s.name == 'h_bucket' and s.labels['le'] == '1.0']
        self.assertEqual(labels, sample.exemplar.labels)

    def test_exemplar_with_maximum_size_labels(self):
        labels = {'a': '\x01' * 127}
        c = Counter('c', 'help', registry=None)
        c.inc(exemplar=labels)
        (metric,) = self.collector.collect()
        self.assertEqual(labels, metric.samples[0].exemplar.labels)

    def test_exemplar_across_forks(self):
        pid = 0
        values.ValueClass = MultiProcessValue(lambda: pid)
        c1 = Counter('c', 'help', registry=None)
        c1.inc(exemplar={'trace_id': 'parent'})
        pid = 1
        self.assertIsNone(c1._value.get_exemplar())
        c1.inc(exemplar={'trace_id': 'child'})
        self.assertEqual(
            ['counter_0.exemplars', 'counter_1.exemplars'],
            sorted(f for f in os.listdir(self.tempdir) if f.endswith('.exemplars')))
        (metric,) = self.collector.collect()
        self.assertEqual({'trace_id': 'child'}, metric.samples[0].exemplar.labels)

    def test_merge_with_exemplar_files(self):
        c = Counter('c', 'help', registry=None)
        c.inc(exemplar={'trace_id': 'abc'})
        files = glob.glob(os.path.join(self.tempdir, '*'))
        (metric,) = self.collector.merge(files)
        self.assertEqual({'trace_id': 'abc'}, metric.samples[0].exemplar.labels)
        (metric,) = self.collector.merge([f for f in files if f.endswith('.db')])
        self.assertIsNone(metric.samples[0].exemplar)

    def test_merge_with_path_objects(self):
        pid = 0
        values.ValueClass = MultiProcessValue(lambda: pid)
        c = Counter('c', 'help', registry=None)
        c.inc(1)
        pid = 1
        c.inc(2, exemplar={'trace_id': 'abc'})
        for accumulate in (True, False):
            files = Path(self.tempdir).glob('*')
            (metric,) = self.collector.merge(files, accumulate=accumulate)
            self.assertEqual(3, metric.samples[0].value)
            self.assertEqual({'trace_id': 'abc'}, metric.samples[0].exemplar.labels)
            (metric,) = self.collector.merge(Path(self.tempdir).glob('*.db'), accumulate=accumulate)
            self.assertEqual(3, metric.samples[0].value)
            self.assertIsNone(metric.samples[0].exemplar)

    def test_missing_exemplar_file_during_merge(self):
        c = Counter('c', 'help', registry=None)
        c.inc(exemplar={'trace_id': 'abc'})
        files = glob.glob(os.path.join(self.tempdir, '*'))
        files.append(os.path.join(self.tempdir, 'counter_999.exemplars'))
        (metric,) = self.collector.merge(files)
        self.assertEqual({'trace_id': 'abc'}, metric.samples[0].exemplar.labels)

    def test_collect_ignores_foreign_db_files(self):
        pid = 0
        values.ValueClass = MultiProcessValue(lambda: pid)
        c = Counter('c', 'help', registry=None)
        g = Gauge('g', 'help', registry=None, multiprocess_mode='livesum')
        c.inc(1)
        g.set(2)
        # Process identifiers do not have to be integers.
        pid = 'worker_1'
        c.inc(1)
        g.set(3)

        # Other .db files in the directory, some named like metric files.
        # None of them can be parsed as a metric file.
        sqlite_header = b'SQLite format 3\x00' + b'\x00' * 4080
        for name in ('app.db', 'cache_0.db', 'counter.db', 'gauge_unknown_0.db'):
            with open(os.path.join(self.tempdir, name), 'wb') as f:
                f.write(sqlite_header)

        self.assertEqual(2, self.registry.get_sample_value('c_total'))
        self.assertEqual(5, self.registry.get_sample_value('g'))

    def test_remove_clear_warning(self):
        os.environ['PROMETHEUS_MULTIPROC_DIR'] = self.tempdir
        with warnings.catch_warnings(record=True) as w:
            values.ValueClass = get_value_class()
            registry = CollectorRegistry()
            collector = MultiProcessCollector(registry)
            counter = Counter('c', 'help', labelnames=['label'], registry=None)
            counter.labels('label').inc()
            counter.remove('label')
            counter.clear()
            assert os.environ['PROMETHEUS_MULTIPROC_DIR'] == self.tempdir
            assert issubclass(w[0].category, UserWarning)
            assert "Removal of labels has not been implemented" in str(w[0].message)
            assert issubclass(w[-1].category, UserWarning)
            assert "Clearing labels has not been implemented" in str(w[-1].message)
    
    def test_child_name_is_built_once_with_namespace_subsystem_unit(self):
        """
        Repro for #1035:
        In multiprocess mode, child metrics must NOT rebuild the full name
        (namespace/subsystem/unit) a second time. The exported family name should
        be built once, and Counter samples should use "<family>_total".
        """
        from prometheus_client import Counter

        class CustomCounter(Counter):
            def __init__(
                self, 
                name, 
                documentation, 
                labelnames=(),
                namespace="mydefaultnamespace", 
                subsystem="mydefaultsubsystem",
                unit="", 
                registry=None, 
                _labelvalues=None
            ):
                # Intentionally provide non-empty defaults to trigger the bug path.
                super().__init__(
                    name=name, 
                    documentation=documentation,
                    labelnames=labelnames, 
                    namespace=namespace,
                    subsystem=subsystem, 
                    unit=unit, 
                    registry=registry,
                    _labelvalues=_labelvalues)

        # Create a Counter with explicit namespace/subsystem/unit
        c = CustomCounter(
            name='m',
            documentation='help',
            labelnames=('status', 'method'),
            namespace='ns',
            subsystem='ss',
            unit='seconds',   # avoid '_total_total' confusion
            registry=None,    # not registered in local registry in multiprocess mode
        )

        # Create two labeled children
        c.labels(status='200', method='GET').inc()
        c.labels(status='404', method='POST').inc()

        # Collect from the multiprocess collector initialized in setUp()
        metrics = {m.name: m for m in self.collector.collect()}

        # Family name should be built once (no '_total' in family name)
        expected_family = 'ns_ss_m_seconds'
        self.assertIn(expected_family, metrics, f"missing family {expected_family}")

        # Counter samples must use '<family>_total'
        mf = metrics[expected_family]
        sample_names = {s.name for s in mf.samples}
        self.assertTrue(
            all(name == expected_family + '_total' for name in sample_names),
            f"unexpected sample names: {sample_names}"
        )

        # Ensure no double-built prefix sneaks in (the original bug)
        bad_prefix = 'mydefaultnamespace_mydefaultsubsystem_'
        all_names = {mf.name, *sample_names}
        self.assertTrue(
            all(not n.startswith(bad_prefix) for n in all_names),
            f"found double-built name(s): {[n for n in all_names if n.startswith(bad_prefix)]}"
        )

    def test_child_preserves_parent_context_for_subclasses(self):
        """
        Ensure child metrics preserve parent's namespace/subsystem/unit information
        so that subclasses can correctly use these parameters in their logic.
        """
        class ContextAwareCounter(Counter):
            def __init__(self,
                         name,
                         documentation,
                         labelnames=(),
                         namespace="",
                         subsystem="",
                         unit="",
                         **kwargs):
                self.context = {
                    'namespace': namespace,
                    'subsystem': subsystem,
                    'unit': unit
                }
                super().__init__(name, documentation,
                                 labelnames=labelnames,
                                 namespace=namespace,
                                 subsystem=subsystem,
                                 unit=unit,
                                 **kwargs)

        parent = ContextAwareCounter('m', 'help',
                                     labelnames=['status'],
                                     namespace='prod',
                                     subsystem='api',
                                     unit='seconds',
                                     registry=None)

        child = parent.labels(status='200')

        # Verify that child retains parent's context
        self.assertEqual(child.context['namespace'], 'prod')
        self.assertEqual(child.context['subsystem'], 'api')
        self.assertEqual(child.context['unit'], 'seconds')


class TestMmapedDict(unittest.TestCase):
    def setUp(self):
        fd, self.tempfile = tempfile.mkstemp()
        os.close(fd)
        self.d = mmap_dict.MmapedDict(self.tempfile)

    def test_process_restart(self):
        self.d.write_value('abc', 123.0, 987.0)
        self.d.close()
        self.d = mmap_dict.MmapedDict(self.tempfile)
        self.assertEqual((123, 987.0), self.d.read_value('abc'))
        self.assertEqual([('abc', 123.0, 987.0)], list(self.d.read_all_values()))

    def test_expansion(self):
        key = 'a' * mmap_dict._INITIAL_MMAP_SIZE
        self.d.write_value(key, 123.0, 987.0)
        self.assertEqual([(key, 123.0, 987.0)], list(self.d.read_all_values()))

    def test_multi_expansion(self):
        key = 'a' * mmap_dict._INITIAL_MMAP_SIZE * 4
        self.d.write_value('abc', 42.0, 987.0)
        self.d.write_value(key, 123.0, 876.0)
        self.d.write_value('def', 17.0, 765.0)
        self.assertEqual(
            [('abc', 42.0, 987.0), (key, 123.0, 876.0), ('def', 17.0, 765.0)],
            list(self.d.read_all_values()))

    def test_corruption_detected(self):
        self.d.write_value('abc', 42.0, 987.0)
        # corrupt the written data
        self.d._m[8:16] = b'somejunk'
        with self.assertRaises(RuntimeError):
            list(self.d.read_all_values())

    def test_read_all_values_from_empty_file(self):
        # A reader can observe the file in the window between __init__ creating
        # it and truncating it to _INITIAL_MMAP_SIZE, and a process dying in
        # that window leaves it empty for good. Either way it holds no values,
        # so it should read as empty rather than failing to unpack a header
        # that was never written.
        fd, empty_file = tempfile.mkstemp()
        os.close(fd)
        try:
            self.assertEqual([], list(mmap_dict.MmapedDict.read_all_values_from_file(empty_file)))
        finally:
            os.unlink(empty_file)

    def test_read_all_values_from_file_with_truncated_contents(self):
        # Only a wholly empty file is tolerated: a file claiming to hold more
        # than it does is corrupt, and should still be reported as such.
        fd, short_file = tempfile.mkstemp()
        os.close(fd)
        try:
            with open(short_file, 'wb') as outfp:
                outfp.write(mmap_dict._pack_integer_func(100))
            with self.assertRaises(struct.error):
                list(mmap_dict.MmapedDict.read_all_values_from_file(short_file))
        finally:
            os.unlink(short_file)

    def tearDown(self):
        self.d.close()
        os.unlink(self.tempfile)


class TestMmapedExemplarDict(unittest.TestCase):
    def setUp(self):
        fd, self.tempfile = tempfile.mkstemp()
        os.close(fd)
        self.d = mmap_dict.MmapedExemplarDict(self.tempfile)

    def tearDown(self):
        self.d.close()
        os.unlink(self.tempfile)

    def read(self):
        return list(mmap_dict.MmapedExemplarDict.read_all_exemplars_from_file(self.tempfile))

    def test_write_and_replace(self):
        self.d.write_exemplar('abc', {'a': 'b'}, 1.5, 100.0)
        self.assertEqual([('abc', {'a': 'b'}, 1.5, 100.0)], self.read())
        self.d.write_exemplar('abc', {'c': 'd'}, 2.5, 200.0)
        self.assertEqual([('abc', {'c': 'd'}, 2.5, 200.0)], self.read())

    def test_missing_timestamp(self):
        self.d.write_exemplar('abc', {'a': 'b'}, 1.5, None)
        self.assertEqual([('abc', {'a': 'b'}, 1.5, None)], self.read())

    def test_process_restart(self):
        self.d.write_exemplar('abc', {'a': 'b'}, 1.5, 100.0)
        self.d.write_exemplar('def', {'c': 'd'}, 2.5, 200.0)
        self.d.close()
        self.d = mmap_dict.MmapedExemplarDict(self.tempfile)
        self.d.write_exemplar('abc', {'a': 'z'}, 3.5, 300.0)
        self.assertEqual(
            [('abc', {'a': 'z'}, 3.5, 300.0), ('def', {'c': 'd'}, 2.5, 200.0)],
            self.read())

    def test_expansion(self):
        count = mmap_dict._INITIAL_MMAP_SIZE // 100
        for i in range(count):
            self.d.write_exemplar('key-%d' % i, {'i': str(i)}, float(i), float(i))
        self.assertEqual(count, len(self.read()))
        self.assertEqual(('key-%d' % (count - 1), {'i': str(count - 1)}, count - 1.0, count - 1.0), self.read()[-1])

    def test_too_large_labels(self):
        with self.assertRaises(ValueError):
            self.d.write_exemplar('abc', {'a': 'b' * mmap_dict._EXEMPLAR_LABELS_SIZE}, 1.0, 1.0)
        self.assertEqual([], self.read())

    def test_entry_being_written_is_skipped(self):
        self.d.write_exemplar('abc', {'a': 'b'}, 1.5, 100.0)
        self.d.write_exemplar('def', {'c': 'd'}, 2.5, 200.0)
        pos = self.d._positions['abc']
        self.d._m[pos:pos + 8] = mmap_dict._pack_long(3)
        self.assertEqual([('def', {'c': 'd'}, 2.5, 200.0)], self.read())
        # The next write completes the interrupted one.
        self.d.write_exemplar('abc', {'a': 'z'}, 3.5, 300.0)
        self.assertEqual(2, len(self.read()))

    def test_reserved_entry_without_exemplar_is_skipped(self):
        self.d._init_entry('abc')
        self.assertEqual([], self.read())

    def test_read_from_empty_file(self):
        fd, empty_file = tempfile.mkstemp()
        os.close(fd)
        try:
            self.assertEqual([], list(mmap_dict.MmapedExemplarDict.read_all_exemplars_from_file(empty_file)))
        finally:
            os.unlink(empty_file)

    def test_corruption_detected(self):
        self.d.write_exemplar('abc', {'a': 'b'}, 1.5, 100.0)
        self.d._m[8:16] = b'somejunk'
        with self.assertRaises(RuntimeError):
            self.read()


class TestUnsetEnv(unittest.TestCase):
    def setUp(self):
        self.registry = CollectorRegistry()
        fp, self.tmpfl = tempfile.mkstemp()
        os.close(fp)

    def test_unset_syncdir_env(self):
        self.assertRaises(
            ValueError, MultiProcessCollector, self.registry)

    def test_file_syncpath(self):
        registry = CollectorRegistry()
        self.assertRaises(
            ValueError, MultiProcessCollector, registry, self.tmpfl)

    def tearDown(self):
        os.remove(self.tmpfl)

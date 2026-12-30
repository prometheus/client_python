import asyncio
from concurrent.futures import ThreadPoolExecutor
import inspect
import math
import os
from threading import Barrier, Event
import time
import unittest
from unittest.mock import patch

import pytest

from prometheus_client import metrics
from prometheus_client.core import (
    CollectorRegistry, Counter, CounterMetricFamily, DuplicateTimeseries, Enum,
    Gauge, GaugeHistogramMetricFamily, GaugeMetricFamily, Histogram,
    HistogramMetricFamily, Info, InfoMetricFamily, Metric, Sample,
    StateSetMetricFamily, Summary, SummaryMetricFamily, UntypedMetricFamily,
)
from prometheus_client.decorator import getargspec
from prometheus_client.exposition import generate_latest
from prometheus_client.metrics import _get_use_created
from prometheus_client.validation import (
    disable_legacy_validation, enable_legacy_validation,
)


def assert_not_observable(fn, *args, **kwargs):
    """
    Assert that a function call falls with a ValueError exception containing
    'missing label values'
    """

    try:
        fn(*args, **kwargs)
    except ValueError as e:
        assert 'missing label values' in str(e)
        return

    assert False, "Did not raise a 'missing label values' exception"


class TestCounter(unittest.TestCase):
    def setUp(self):
        self.registry = CollectorRegistry()
        self.counter = Counter('c_total', 'help', registry=self.registry)

    def test_increment(self):
        self.assertEqual(0, self.registry.get_sample_value('c_total'))
        self.counter.inc()
        self.assertEqual(1, self.registry.get_sample_value('c_total'))
        self.counter.inc(7)
        self.assertEqual(8, self.registry.get_sample_value('c_total'))

    def test_reset(self):
        self.counter.inc()
        self.assertNotEqual(0, self.registry.get_sample_value('c_total'))
        created = self.registry.get_sample_value('c_created')
        time.sleep(0.05)
        self.counter.reset()        
        self.assertEqual(0, self.registry.get_sample_value('c_total'))
        created_after_reset = self.registry.get_sample_value('c_created')
        self.assertLess(created, created_after_reset)       

    def test_reset_clears_exemplar(self):
        self.counter.inc(2, exemplar={'trace_id': 'old'})
        self.assertEqual({'trace_id': 'old'}, self.counter.collect()[0].samples[0].exemplar.labels)
        self.counter.reset()
        self.assertIsNone(self.counter.collect()[0].samples[0].exemplar)
        self.counter.inc(exemplar={'trace_id': 'new'})
        self.assertEqual({'trace_id': 'new'}, self.counter.collect()[0].samples[0].exemplar.labels)

    def test_repr(self):
        self.assertEqual(repr(self.counter), "prometheus_client.metrics.Counter(c)")

    def test_clear_without_labels_is_noop(self):
        self.counter.inc()
        self.assertEqual(1, self.registry.get_sample_value('c_total'))
        self.counter.clear()  # should not raise
        self.assertEqual(1, self.registry.get_sample_value('c_total'))

    def test_negative_increment_raises(self):
        self.assertRaises(ValueError, self.counter.inc, -1)

    def test_function_decorator(self):
        @self.counter.count_exceptions(ValueError)
        def f(r):
            if r:
                raise ValueError
            else:
                raise TypeError

        self.assertEqual((["r"], None, None, None), getargspec(f))

        try:
            f(False)
        except TypeError:
            pass
        self.assertEqual(0, self.registry.get_sample_value('c_total'))

        try:
            f(True)
        except ValueError:
            pass
        self.assertEqual(1, self.registry.get_sample_value('c_total'))

    def test_block_decorator(self):
        with self.counter.count_exceptions():
            pass
        self.assertEqual(0, self.registry.get_sample_value('c_total'))

        raised = False
        try:
            with self.counter.count_exceptions():
                raise ValueError
        except:
            raised = True
        self.assertTrue(raised)
        self.assertEqual(1, self.registry.get_sample_value('c_total'))

    def test_async_function_decorator(self):
        @self.counter.count_exceptions(ValueError)
        async def f(r):
            await asyncio.sleep(0)
            if r:
                raise ValueError
            else:
                raise TypeError

        self.assertTrue(inspect.iscoroutinefunction(f))
        self.assertEqual((["r"], None, None, None), getargspec(f))

        with self.assertRaises(TypeError):
            asyncio.run(f(False))
        self.assertEqual(0, self.registry.get_sample_value('c_total'))

        with self.assertRaises(ValueError):
            asyncio.run(f(True))
        self.assertEqual(1, self.registry.get_sample_value('c_total'))

    def test_count_exceptions_not_observable(self):
        counter = Counter('counter', 'help', labelnames=('label',), registry=self.registry)
        assert_not_observable(counter.count_exceptions)

    def test_inc_not_observable(self):
        """.inc() must fail if the counter is not observable."""

        counter = Counter('counter', 'help', labelnames=('label',), registry=self.registry)
        assert_not_observable(counter.inc)

    def test_reset_not_observable(self):
        """.reset() must fail if the counter is not observable."""

        counter = Counter('counter', 'help', labelnames=('label',), registry=self.registry)
        assert_not_observable(counter.reset)

    def test_exemplar_invalid_label_name(self):
        with LegacyValidationContextManager():
            self.assertRaises(ValueError, self.counter.inc, exemplar={':o)': 'smile'})
            self.assertRaises(ValueError, self.counter.inc, exemplar={'1': 'number'})
        self.counter.inc(exemplar={':o)': 'smile'})
        self.counter.inc(exemplar={'1': 'number'})

    def test_exemplar_unicode(self):
        # 128 characters should not raise, even using characters larger than 1 byte.
        self.counter.inc(exemplar={
            'abcdefghijklmnopqrstuvwxyz': '26+16 characters',
            'x123456': '7+15 characters',
            'zyxwvutsrqponmlkjihgfedcba': '26+16 characters',
            'unicode': '7+15 chars    平',
        })

    def test_exemplar_too_long(self):
        # 129 characters should fail.
        with self.assertRaisesRegex(ValueError, 'Exemplar labels have 129 UTF-8 characters'):
            self.counter.inc(exemplar={
                'abcdefghijklmnopqrstuvwxyz': '26+16 characters',
                'x1234567': '8+15 characters',
                'zyxwvutsrqponmlkjihgfedcba': '26+16 characters',
                'y123456': '7+15 characters',
            })


class TestDisableCreated(unittest.TestCase):
    def setUp(self):
        self.registry = CollectorRegistry()
        os.environ['PROMETHEUS_DISABLE_CREATED_SERIES'] = 'True'
        metrics._use_created = _get_use_created()

    def tearDown(self):
        os.environ.pop('PROMETHEUS_DISABLE_CREATED_SERIES', None)
        metrics._use_created = _get_use_created()

    def test_counter(self):
        counter = Counter('c_total', 'help', registry=self.registry)
        counter.inc()
        self.assertEqual(None, self.registry.get_sample_value('c_created'))

    def test_histogram(self):
        histogram = Histogram('h', 'help', registry=self.registry)
        histogram.observe(3.2)
        self.assertEqual(None, self.registry.get_sample_value('h_created'))

    def test_summary(self):
        summary = Summary('s', 'help', registry=self.registry)
        summary.observe(8.2)
        self.assertEqual(None, self.registry.get_sample_value('s_created'))


class TestGauge(unittest.TestCase):
    def setUp(self):
        self.registry = CollectorRegistry()
        self.gauge = Gauge('g', 'help', registry=self.registry)
        self.gauge_with_label = Gauge('g2', 'help', labelnames=("label1",), registry=self.registry)

    def test_repr(self):
        self.assertEqual(repr(self.gauge), "prometheus_client.metrics.Gauge(g)")

    def test_gauge(self):
        self.assertEqual(0, self.registry.get_sample_value('g'))
        self.gauge.inc()
        self.assertEqual(1, self.registry.get_sample_value('g'))
        self.gauge.dec(3)
        self.assertEqual(-2, self.registry.get_sample_value('g'))
        self.gauge.set(9)
        self.assertEqual(9, self.registry.get_sample_value('g'))

    def test_inc_not_observable(self):
        """.inc() must fail if the gauge is not observable."""

        assert_not_observable(self.gauge_with_label.inc)

    def test_dec_not_observable(self):
        """.dec() must fail if the gauge is not observable."""

        assert_not_observable(self.gauge_with_label.dec)

    def test_set_not_observable(self):
        """.set() must fail if the gauge is not observable."""

        assert_not_observable(self.gauge_with_label.set, 1)

    def test_inprogress_function_decorator(self):
        self.assertEqual(0, self.registry.get_sample_value('g'))

        @self.gauge.track_inprogress()
        def f():
            self.assertEqual(1, self.registry.get_sample_value('g'))

        self.assertEqual(([], None, None, None), getargspec(f))

        f()
        self.assertEqual(0, self.registry.get_sample_value('g'))

    def test_inprogress_async_function_decorator(self):
        self.assertEqual(0, self.registry.get_sample_value('g'))

        @self.gauge.track_inprogress()
        async def f():
            await asyncio.sleep(0)
            self.assertEqual(1, self.registry.get_sample_value('g'))

        self.assertTrue(inspect.iscoroutinefunction(f))
        self.assertEqual(([], None, None, None), getargspec(f))

        asyncio.run(f())
        self.assertEqual(0, self.registry.get_sample_value('g'))

    def test_async_decorators_on_cancellation(self):
        timer = Histogram('duration', 'help', registry=self.registry)
        cancelled = Counter('cancelled', 'help', registry=self.registry)

        @cancelled.count_exceptions(asyncio.CancelledError)
        @self.gauge.track_inprogress()
        @timer.time()
        async def f(started):
            started.set()
            await asyncio.Event().wait()

        async def main():
            started = asyncio.Event()
            task = asyncio.create_task(f(started))
            await asyncio.wait_for(started.wait(), timeout=5)
            self.assertEqual(1, self.registry.get_sample_value('g'))
            self.assertEqual(0, self.registry.get_sample_value('duration_count'))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        asyncio.run(main())
        self.assertEqual(0, self.registry.get_sample_value('g'))
        self.assertEqual(1, self.registry.get_sample_value('duration_count'))
        self.assertEqual(1, self.registry.get_sample_value('cancelled_total'))

    def test_inprogress_block_decorator(self):
        self.assertEqual(0, self.registry.get_sample_value('g'))
        with self.gauge.track_inprogress():
            self.assertEqual(1, self.registry.get_sample_value('g'))
        self.assertEqual(0, self.registry.get_sample_value('g'))

    def test_gauge_function(self):
        x = {}
        self.gauge.set_function(lambda: len(x))
        self.assertEqual(0, self.registry.get_sample_value('g'))
        self.gauge.inc()
        self.assertEqual(0, self.registry.get_sample_value('g'))
        x['a'] = None
        self.assertEqual(1, self.registry.get_sample_value('g'))

    def test_set_function_not_observable(self):
        """.set_function() must fail if the gauge is not observable."""

        assert_not_observable(self.gauge_with_label.set_function, lambda: 1)

    def test_time_function_decorator(self):
        self.assertEqual(0, self.registry.get_sample_value('g'))

        @self.gauge.time()
        def f():
            time.sleep(.001)

        self.assertEqual(([], None, None, None), getargspec(f))

        f()
        self.assertNotEqual(0, self.registry.get_sample_value('g'))

    def test_time_async_function_decorator(self):
        self.assertEqual(0, self.registry.get_sample_value('g'))

        @self.gauge.time()
        async def f():
            await asyncio.sleep(.05)

        self.assertTrue(inspect.iscoroutinefunction(f))
        self.assertEqual(([], None, None, None), getargspec(f))

        asyncio.run(f())
        self.assertLess(.04, self.registry.get_sample_value('g'))

    def test_function_decorator_multithread(self):
        self.assertEqual(0, self.registry.get_sample_value('g'))
        workers = 2
        pool = ThreadPoolExecutor(max_workers=workers)

        @self.gauge.time()
        def f(duration):
            time.sleep(duration)

        expected_duration = 1
        pool.submit(f, expected_duration)
        time.sleep(0.7 * expected_duration)
        pool.submit(f, expected_duration * 2)
        time.sleep(expected_duration)

        rounding_coefficient = 0.9
        adjusted_expected_duration = expected_duration * rounding_coefficient
        self.assertLess(adjusted_expected_duration, self.registry.get_sample_value('g'))
        pool.shutdown(wait=True)

    def test_time_block_decorator(self):
        self.assertEqual(0, self.registry.get_sample_value('g'))
        with self.gauge.time():
            time.sleep(.001)
        self.assertNotEqual(0, self.registry.get_sample_value('g'))

    def test_time_block_decorator_with_label(self):
        value = self.registry.get_sample_value
        self.assertEqual(None, value('g2', {'label1': 'foo'}))
        # Use a fake clock: on platforms with a coarse timer resolution
        # (e.g. DEC Alpha) the real elapsed time of this empty block can
        # be exactly 0, which made this test fail spuriously.
        with patch('prometheus_client.context_managers.default_timer',
                   side_effect=[100.0, 100.5]):
            with self.gauge_with_label.time() as metric:
                metric.labels('foo')
        self.assertEqual(0.5, value('g2', {'label1': 'foo'}))

    def test_track_in_progress_not_observable(self):
        g = Gauge('test', 'help', labelnames=('label',), registry=self.registry)
        assert_not_observable(g.track_inprogress)

    def test_timer_not_observable(self):
        g = Gauge('test', 'help', labelnames=('label',), registry=self.registry)

        def manager():
            with g.time():
                pass

        assert_not_observable(manager)


class TestSummary(unittest.TestCase):
    def setUp(self):
        self.registry = CollectorRegistry()
        self.summary = Summary('s', 'help', registry=self.registry)
        self.summary_with_labels = Summary('s_with_labels', 'help', labelnames=("label1",), registry=self.registry)

    def test_repr(self):
        self.assertEqual(repr(self.summary), "prometheus_client.metrics.Summary(s)")

    def test_summary(self):
        self.assertEqual(0, self.registry.get_sample_value('s_count'))
        self.assertEqual(0, self.registry.get_sample_value('s_sum'))
        self.summary.observe(10)
        self.assertEqual(1, self.registry.get_sample_value('s_count'))
        self.assertEqual(10, self.registry.get_sample_value('s_sum'))

    def test_summary_not_observable(self):
        """.observe() must fail if the Summary is not observable."""
        assert_not_observable(self.summary_with_labels.observe, 1)

    def test_function_decorator(self):
        self.assertEqual(0, self.registry.get_sample_value('s_count'))

        @self.summary.time()
        def f():
            pass

        self.assertEqual(([], None, None, None), getargspec(f))

        f()
        self.assertEqual(1, self.registry.get_sample_value('s_count'))

    def test_function_decorator_multithread(self):
        self.assertEqual(0, self.registry.get_sample_value('s_count'))
        summary2 = Summary('s2', 'help', registry=self.registry)

        workers = 3
        duration = 0.1
        pool = ThreadPoolExecutor(max_workers=workers)

        @self.summary.time()
        def f():
            time.sleep(duration / 2)
            # Testing that different instances of timer do not interfere
            summary2.time()(lambda: time.sleep(duration / 2))()

        jobs = workers * 3
        for i in range(jobs):
            pool.submit(f)
        pool.shutdown(wait=True)

        self.assertEqual(jobs, self.registry.get_sample_value('s_count'))

        rounding_coefficient = 0.9
        total_expected_duration = jobs * duration * rounding_coefficient
        self.assertLess(total_expected_duration, self.registry.get_sample_value('s_sum'))
        self.assertLess(total_expected_duration / 2, self.registry.get_sample_value('s2_sum'))

    def test_function_decorator_reentrancy(self):
        self.assertEqual(0, self.registry.get_sample_value('s_count'))

        iterations = 2
        sleep = 0.1

        @self.summary.time()
        def f(i=1):
            time.sleep(sleep)
            if i == iterations:
                return
            f(i + 1)

        f()

        self.assertEqual(iterations, self.registry.get_sample_value('s_count'))

        # Arithmetic series with d == a_1
        total_expected_duration = sleep * (iterations ** 2 + iterations) / 2
        rounding_coefficient = 0.9
        total_expected_duration *= rounding_coefficient
        self.assertLess(total_expected_duration, self.registry.get_sample_value('s_sum'))

    def test_async_function_decorator(self):
        self.assertEqual(0, self.registry.get_sample_value('s_count'))

        @self.summary.time()
        async def f(duration):
            await asyncio.sleep(duration)

        self.assertTrue(inspect.iscoroutinefunction(f))
        self.assertEqual((["duration"], None, None, None), getargspec(f))

        async def main():
            # Overlapping calls must each be timed by their own timer.
            await asyncio.gather(f(.05), f(.1))

        asyncio.run(main())
        self.assertEqual(2, self.registry.get_sample_value('s_count'))
        self.assertLess(.15 * .9, self.registry.get_sample_value('s_sum'))

    def test_block_decorator(self):
        self.assertEqual(0, self.registry.get_sample_value('s_count'))
        with self.summary.time():
            pass
        self.assertEqual(1, self.registry.get_sample_value('s_count'))

    def test_block_decorator_with_label(self):
        value = self.registry.get_sample_value
        self.assertEqual(None, value('s_with_labels_count', {'label1': 'foo'}))
        with self.summary_with_labels.time() as metric:
            metric.labels('foo')
        self.assertEqual(1, value('s_with_labels_count', {'label1': 'foo'}))

    def test_timer_duration_exposed(self):
        with self.summary.time() as t:
            time.sleep(0.01)
        self.assertIsNotNone(t.duration)
        self.assertGreater(t.duration, 0)
        recorded_sum = self.registry.get_sample_value('s_sum')
        self.assertEqual(t.duration, recorded_sum)

    def test_timer_not_observable(self):
        s = Summary('test', 'help', labelnames=('label',), registry=self.registry)

        def manager():
            with s.time():
                pass

        assert_not_observable(manager)


class TestHistogram(unittest.TestCase):
    def setUp(self):
        self.registry = CollectorRegistry()
        self.histogram = Histogram('h', 'help', registry=self.registry)
        self.labels = Histogram('hl', 'help', ['l'], registry=self.registry)

    def test_repr(self):
        self.assertEqual(repr(self.histogram), "prometheus_client.metrics.Histogram(h)")
        self.assertEqual(repr(self.labels), "prometheus_client.metrics.Histogram(hl)")

    def test_histogram(self):
        self.assertEqual(0, self.registry.get_sample_value('h_bucket', {'le': '1.0'}))
        self.assertEqual(0, self.registry.get_sample_value('h_bucket', {'le': '2.5'}))
        self.assertEqual(0, self.registry.get_sample_value('h_bucket', {'le': '5.0'}))
        self.assertEqual(0, self.registry.get_sample_value('h_bucket', {'le': '+Inf'}))
        self.assertEqual(0, self.registry.get_sample_value('h_count'))
        self.assertEqual(0, self.registry.get_sample_value('h_sum'))

        self.histogram.observe(2)
        self.assertEqual(0, self.registry.get_sample_value('h_bucket', {'le': '1.0'}))
        self.assertEqual(1, self.registry.get_sample_value('h_bucket', {'le': '2.5'}))
        self.assertEqual(1, self.registry.get_sample_value('h_bucket', {'le': '5.0'}))
        self.assertEqual(1, self.registry.get_sample_value('h_bucket', {'le': '+Inf'}))
        self.assertEqual(1, self.registry.get_sample_value('h_count'))
        self.assertEqual(2, self.registry.get_sample_value('h_sum'))

        self.histogram.observe(2.5)
        self.assertEqual(0, self.registry.get_sample_value('h_bucket', {'le': '1.0'}))
        self.assertEqual(2, self.registry.get_sample_value('h_bucket', {'le': '2.5'}))
        self.assertEqual(2, self.registry.get_sample_value('h_bucket', {'le': '5.0'}))
        self.assertEqual(2, self.registry.get_sample_value('h_bucket', {'le': '+Inf'}))
        self.assertEqual(2, self.registry.get_sample_value('h_count'))
        self.assertEqual(4.5, self.registry.get_sample_value('h_sum'))

        self.histogram.observe(float("inf"))
        self.assertEqual(0, self.registry.get_sample_value('h_bucket', {'le': '1.0'}))
        self.assertEqual(2, self.registry.get_sample_value('h_bucket', {'le': '2.5'}))
        self.assertEqual(2, self.registry.get_sample_value('h_bucket', {'le': '5.0'}))
        self.assertEqual(3, self.registry.get_sample_value('h_bucket', {'le': '+Inf'}))
        self.assertEqual(3, self.registry.get_sample_value('h_count'))
        self.assertEqual(float("inf"), self.registry.get_sample_value('h_sum'))

    def test_histogram_nan(self):
        self.histogram.observe(2)
        self.histogram.observe(float('nan'))
        self.histogram.observe(3)

        self.assertEqual(0, self.registry.get_sample_value('h_bucket', {'le': '1.0'}))
        self.assertEqual(1, self.registry.get_sample_value('h_bucket', {'le': '2.5'}))
        self.assertEqual(2, self.registry.get_sample_value('h_bucket', {'le': '5.0'}))
        self.assertEqual(3, self.registry.get_sample_value('h_bucket', {'le': '+Inf'}))
        self.assertEqual(3, self.registry.get_sample_value('h_count'))
        self.assertTrue(math.isnan(self.registry.get_sample_value('h_sum')))

    def test_histogram_not_observable(self):
        """.observe() must fail if the Summary is not observable."""
        assert_not_observable(self.labels.observe, 1)

    def test_setting_buckets(self):
        h = Histogram('h', 'help', registry=None, buckets=[0, 1, 2])
        self.assertEqual([0.0, 1.0, 2.0, float("inf")], h._upper_bounds)

        h = Histogram('h', 'help', registry=None, buckets=[0, 1, 2, float("inf")])
        self.assertEqual([0.0, 1.0, 2.0, float("inf")], h._upper_bounds)

        self.assertRaises(ValueError, Histogram, 'h', 'help', registry=None, buckets=[])
        self.assertRaises(ValueError, Histogram, 'h', 'help', registry=None, buckets=[float("inf")])
        self.assertRaises(ValueError, Histogram, 'h', 'help', registry=None, buckets=[3, 1])
        self.assertRaises(ValueError, Histogram, 'h', 'help', registry=None, buckets=[1, 1, 2])
        self.assertRaises(ValueError, Histogram, 'h', 'help', registry=None, buckets=[1, '1.0'])
        self.assertRaises(ValueError, Histogram, 'h', 'help', registry=None, buckets=[1, float("inf"), float("inf")])
        self.assertRaises(ValueError, Histogram, 'h', 'help', registry=None, buckets=[1, float("nan")])
        self.assertRaises(ValueError, Histogram, 'h', 'help', registry=None, buckets=[float("nan")])

    def test_labels(self):
        with self.assertRaisesRegex(ValueError, 'Reserved label metric name: le'):
            Histogram('h', 'help', registry=None, labelnames=['le'])

        self.labels.labels('a').observe(2)
        self.assertEqual(0, self.registry.get_sample_value('hl_bucket', {'le': '1.0', 'l': 'a'}))
        self.assertEqual(1, self.registry.get_sample_value('hl_bucket', {'le': '2.5', 'l': 'a'}))
        self.assertEqual(1, self.registry.get_sample_value('hl_bucket', {'le': '5.0', 'l': 'a'}))
        self.assertEqual(1, self.registry.get_sample_value('hl_bucket', {'le': '+Inf', 'l': 'a'}))
        self.assertEqual(1, self.registry.get_sample_value('hl_count', {'l': 'a'}))
        self.assertEqual(2, self.registry.get_sample_value('hl_sum', {'l': 'a'}))

    def test_function_decorator(self):
        self.assertEqual(0, self.registry.get_sample_value('h_count'))
        self.assertEqual(0, self.registry.get_sample_value('h_bucket', {'le': '+Inf'}))

        @self.histogram.time()
        def f():
            pass

        self.assertEqual(([], None, None, None), getargspec(f))

        f()
        self.assertEqual(1, self.registry.get_sample_value('h_count'))
        self.assertEqual(1, self.registry.get_sample_value('h_bucket', {'le': '+Inf'}))

    def test_async_function_decorator(self):
        self.assertEqual(0, self.registry.get_sample_value('h_count'))

        @self.histogram.time()
        async def f():
            await asyncio.sleep(.05)

        self.assertTrue(inspect.iscoroutinefunction(f))
        self.assertEqual(([], None, None, None), getargspec(f))

        asyncio.run(f())
        self.assertEqual(1, self.registry.get_sample_value('h_count'))
        self.assertEqual(0, self.registry.get_sample_value('h_bucket', {'le': '0.025'}))
        self.assertLess(.04, self.registry.get_sample_value('h_sum'))

    def test_function_decorator_multithread(self):
        self.assertEqual(0, self.registry.get_sample_value('h_count'))
        workers = 3
        duration = 0.1
        pool = ThreadPoolExecutor(max_workers=workers)

        @self.histogram.time()
        def f():
            time.sleep(duration)

        jobs = workers * 3
        for i in range(jobs):
            pool.submit(f)
        pool.shutdown(wait=True)

        self.assertEqual(jobs, self.registry.get_sample_value('h_count'))

        rounding_coefficient = 0.9
        total_expected_duration = jobs * duration * rounding_coefficient
        self.assertLess(total_expected_duration, self.registry.get_sample_value('h_sum'))

    def test_block_decorator(self):
        self.assertEqual(0, self.registry.get_sample_value('h_count'))
        self.assertEqual(0, self.registry.get_sample_value('h_bucket', {'le': '+Inf'}))
        with self.histogram.time():
            pass
        self.assertEqual(1, self.registry.get_sample_value('h_count'))
        self.assertEqual(1, self.registry.get_sample_value('h_bucket', {'le': '+Inf'}))

    def test_block_decorator_with_label(self):
        value = self.registry.get_sample_value
        self.assertEqual(None, value('hl_count', {'l': 'a'}))
        self.assertEqual(None, value('hl_bucket', {'le': '+Inf', 'l': 'a'}))
        with self.labels.time() as metric:
            metric.labels('a')
        self.assertEqual(1, value('hl_count', {'l': 'a'}))
        self.assertEqual(1, value('hl_bucket', {'le': '+Inf', 'l': 'a'}))

    def test_exemplar_invalid_legacy_label_name(self):
        with LegacyValidationContextManager():
            self.assertRaises(ValueError, self.histogram.observe, 3.0, exemplar={':o)': 'smile'})
            self.assertRaises(ValueError, self.histogram.observe, 3.0, exemplar={'1': 'number'})
        
    def test_exemplar_invalid_label_name(self):
        self.histogram.observe(3.0, exemplar={':o)': 'smile'})
        self.histogram.observe(3.0, exemplar={'1': 'number'})

    def test_exemplar_too_long(self):
        # 129 characters in total should fail.
        with self.assertRaisesRegex(ValueError, 'Exemplar labels have 129 UTF-8 characters'):
            self.histogram.observe(1.0, exemplar={
                'abcdefghijklmnopqrstuvwxyz': '26+16 characters',
                'x1234567': '8+15 characters',
                'zyxwvutsrqponmlkjihgfedcba': '26+16 characters',
                'y123456': '7+15 characters',
            })


class TestInfo(unittest.TestCase):
    def setUp(self):
        self.registry = CollectorRegistry()
        self.info = Info('i', 'help', registry=self.registry)
        self.labels = Info('il', 'help', ['l'], registry=self.registry)

    def test_repr(self):
        self.assertEqual(repr(self.info), "prometheus_client.metrics.Info(i)")
        self.assertEqual(repr(self.labels), "prometheus_client.metrics.Info(il)")

    def test_info(self):
        self.assertEqual(1, self.registry.get_sample_value('i_info', {}))
        self.info.info({'a': 'b', 'c': 'd'})
        self.assertEqual(None, self.registry.get_sample_value('i_info', {}))
        self.assertEqual(1, self.registry.get_sample_value('i_info', {'a': 'b', 'c': 'd'}))

    def test_info_not_observable(self):
        """.info() must fail if the Info metric is not observable."""

        assert_not_observable(self.labels.info, {'a': 'b'})

    def test_labels(self):
        self.assertRaises(ValueError, self.labels.labels('a').info, {'l': ''})
        self.assertRaises(ValueError, self.labels.labels('a').info, {'il': None})

        self.labels.labels('a').info({'foo': 'bar'})
        self.assertEqual(1, self.registry.get_sample_value('il_info', {'l': 'a', 'foo': 'bar'}))


class TestEnum(unittest.TestCase):
    def setUp(self):
        self.registry = CollectorRegistry()
        self.enum = Enum('e', 'help', states=['a', 'b', 'c'], registry=self.registry)
        self.labels = Enum('el', 'help', ['l'], states=['a', 'b', 'c'], registry=self.registry)

    def test_enum(self):
        self.assertEqual(1, self.registry.get_sample_value('e', {'e': 'a'}))
        self.assertEqual(0, self.registry.get_sample_value('e', {'e': 'b'}))
        self.assertEqual(0, self.registry.get_sample_value('e', {'e': 'c'}))

        self.enum.state('b')
        self.assertEqual(0, self.registry.get_sample_value('e', {'e': 'a'}))
        self.assertEqual(1, self.registry.get_sample_value('e', {'e': 'b'}))
        self.assertEqual(0, self.registry.get_sample_value('e', {'e': 'c'}))

        self.assertRaises(ValueError, self.enum.state, 'd')
        self.assertRaises(ValueError, Enum, 'e', 'help', registry=None)

    def test_labels(self):
        self.labels.labels('a').state('c')
        self.assertEqual(0, self.registry.get_sample_value('el', {'l': 'a', 'el': 'a'}))
        self.assertEqual(0, self.registry.get_sample_value('el', {'l': 'a', 'el': 'b'}))
        self.assertEqual(1, self.registry.get_sample_value('el', {'l': 'a', 'el': 'c'}))
        self.assertRaises(ValueError, self.labels.state, 'a')

    def test_overlapping_labels(self):
        with pytest.raises(ValueError):
            Enum('e', 'help', registry=None, labelnames=['e'])

    def test_duplicate_states(self):
        registry = CollectorRegistry()
        with self.assertRaisesRegex(ValueError, r"^Duplicate states for Enum metric e: \['a'\]$"):
            Enum('e', 'help', states=['a', 'b', 'a'], registry=registry)
        self.assertEqual(list(registry.collect()), [])

    def test_failed_init_does_not_pollute_registry(self):
        registry = CollectorRegistry()
        # A validation failure in __init__ must not leave a half-built collector
        # registered: otherwise the name stays permanently taken and any later
        # scrape of the registry crashes on the missing _states attribute.
        with pytest.raises(ValueError):
            Enum('task_state', 'help', states=None, registry=registry)
        with pytest.raises(ValueError):
            Enum('task_state', 'help', states=['a'], labelnames=['task_state'], registry=registry)
        # The name is still free, so a correct definition registers and scrapes.
        Enum('task_state', 'help', states=['a', 'b'], registry=registry)
        self.assertEqual(1, registry.get_sample_value('task_state', {'task_state': 'a'}))

    def test_prefixed_name_does_not_overlap_labels(self):
        for namespace, subsystem in [('app', ''), ('', 'worker'), ('app', 'worker')]:
            with self.subTest(namespace=namespace, subsystem=subsystem):
                registry = CollectorRegistry()
                name = '_'.join(part for part in (namespace, subsystem, 'state') if part)
                with self.assertRaisesRegex(ValueError, 'Overlapping labels'):
                    Enum('state', 'help', namespace=namespace, subsystem=subsystem,
                         labelnames=[name], states=['a', 'b'], registry=registry)
                self.assertEqual([], list(registry.collect()))

                metric = Enum('state', 'help', namespace=namespace, subsystem=subsystem,
                              labelnames=['tenant'], states=['a', 'b'], registry=registry)
                metric.labels('one').state('a')
                metric.labels('two').state('b')
                self.assertEqual(1, registry.get_sample_value(name, {'tenant': 'one', name: 'a'}))
                self.assertEqual(1, registry.get_sample_value(name, {'tenant': 'two', name: 'b'}))


class TestMetricWrapper(unittest.TestCase):
    def setUp(self):
        self.registry = CollectorRegistry()
        self.counter = Counter('c_total', 'help', labelnames=['l'], registry=self.registry)
        self.two_labels = Counter('two', 'help', labelnames=['a', 'b'], registry=self.registry)

    def test_child(self):
        self.counter.labels('x').inc()
        self.assertEqual(1, self.registry.get_sample_value('c_total', {'l': 'x'}))
        self.two_labels.labels('x', 'y').inc(2)
        self.assertEqual(2, self.registry.get_sample_value('two_total', {'a': 'x', 'b': 'y'}))

    def test_existing_child_during_other_child_creation(self):
        started = Event()
        release = Event()

        class SlowCounter(Counter):
            def _metric_init(self):
                if self._labelvalues == ('slow',):
                    started.set()
                    if not release.wait(timeout=10):
                        raise RuntimeError('Child creation was not released')
                super()._metric_init()

        counter = SlowCounter('slow', 'help', ['l'], registry=self.registry)
        existing = counter.labels('existing')
        with ThreadPoolExecutor(max_workers=2) as pool:
            creating = pool.submit(counter.labels, 'slow')
            try:
                self.assertTrue(started.wait(timeout=5))
                lookup = pool.submit(counter.labels, 'existing')
                self.assertIs(existing, lookup.result(timeout=5))
            finally:
                release.set()
            self.assertIs(creating.result(timeout=5), counter.labels('slow'))

    def test_concurrent_child_creation_and_updates(self):
        barrier = Barrier(8)

        def increment():
            barrier.wait(timeout=5)
            child = self.counter.labels('shared')
            for _ in range(100):
                self.counter.labels(l='shared').inc()
            return child

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(increment) for _ in range(8)]
            children = [future.result(timeout=5) for future in futures]

        self.assertTrue(all(child is children[0] for child in children))
        self.assertEqual(800, self.registry.get_sample_value('c_total', {'l': 'shared'}))

    def test_recreate_child_after_removal(self):
        for remove in (lambda: self.counter.remove('x'), self.counter.clear,
                       lambda: self.counter.remove_by_labels({'l': 'x'})):
            original = self.counter.labels('x')
            original.inc()
            remove()
            replacement = self.counter.labels('x')
            self.assertIsNot(original, replacement)
            self.assertIs(replacement, self.counter.labels(l='x'))
            self.assertEqual(0, self.registry.get_sample_value('c_total', {'l': 'x'}))

    def test_remove(self):
        self.counter.labels('x').inc()
        self.counter.labels('y').inc(2)
        self.assertEqual(1, self.registry.get_sample_value('c_total', {'l': 'x'}))
        self.assertEqual(2, self.registry.get_sample_value('c_total', {'l': 'y'}))
        self.counter.remove('x')
        self.assertEqual(None, self.registry.get_sample_value('c_total', {'l': 'x'}))
        self.assertEqual(2, self.registry.get_sample_value('c_total', {'l': 'y'}))

    def test_clear(self):
        self.counter.labels('x').inc()
        self.counter.labels('y').inc(2)
        self.assertEqual(1, self.registry.get_sample_value('c_total', {'l': 'x'}))
        self.assertEqual(2, self.registry.get_sample_value('c_total', {'l': 'y'}))
        self.counter.clear()
        self.assertEqual(None, self.registry.get_sample_value('c_total', {'l': 'x'}))
        self.assertEqual(None, self.registry.get_sample_value('c_total', {'l': 'y'}))

    def test_incorrect_label_count_raises(self):
        self.assertRaises(ValueError, self.counter.labels)
        self.assertRaises(ValueError, self.counter.labels, 'a', 'b')
        self.assertRaises(ValueError, self.counter.remove)
        self.assertRaises(ValueError, self.counter.remove, 'a', 'b')

    def test_labels_on_labels(self):
        with pytest.raises(ValueError):
            self.counter.labels('a').labels('b')

    def test_labels_coerced_to_string(self):
        self.counter.labels(None).inc()
        self.counter.labels(l=None).inc()
        self.assertEqual(2, self.registry.get_sample_value('c_total', {'l': 'None'}))

        self.counter.remove(None)
        self.assertEqual(None, self.registry.get_sample_value('c_total', {'l': 'None'}))

    def test_remove_by_labels(self):
        from prometheus_client import Counter

        c = Counter('c2', 'help', ['tenant', 'endpoint'], registry=self.registry)
        c.labels('acme', '/').inc()
        c.labels('acme', '/checkout').inc()
        c.labels('globex', '/').inc()

        ret = c.remove_by_labels({'tenant': 'acme'})
        self.assertIsNone(ret)

        self.assertIsNone(self.registry.get_sample_value('c2_total', {'tenant': 'acme', 'endpoint': '/'}))
        self.assertIsNone(self.registry.get_sample_value('c2_total', {'tenant': 'acme', 'endpoint': '/checkout'}))
        self.assertEqual(1, self.registry.get_sample_value('c2_total', {'tenant': 'globex', 'endpoint': '/'}))


    def test_remove_by_labels_invalid_label_name(self):
        from prometheus_client import Counter
        c = Counter('c3', 'help', ['tenant', 'endpoint'], registry=self.registry)
        c.labels('acme', '/').inc()
        with self.assertRaises(ValueError):
            c.remove_by_labels({'badkey': 'x'})


    def test_remove_by_labels_empty_is_noop(self):
        from prometheus_client import Counter
        c = Counter('c4', 'help', ['tenant', 'endpoint'], registry=self.registry)
        c.labels('acme', '/').inc()

        ret = c.remove_by_labels({})
        self.assertIsNone(ret)
        # Ensure the series is still present
        self.assertEqual(1, self.registry.get_sample_value('c4_total', {'tenant': 'acme', 'endpoint': '/'}))
        
    def test_non_string_labels_raises(self):
        class Test:
            __str__ = None

        self.assertRaises(TypeError, self.counter.labels, Test())
        self.assertRaises(TypeError, self.counter.labels, l=Test())

    def test_namespace_subsystem_concatenated(self):
        c = Counter('c_total', 'help', namespace='a', subsystem='b', registry=self.registry)
        c.inc()
        self.assertEqual(1, self.registry.get_sample_value('a_b_c_total'))

    def test_labels_by_kwarg(self):
        self.counter.labels(l='x').inc()
        self.assertEqual(1, self.registry.get_sample_value('c_total', {'l': 'x'}))
        self.assertRaises(ValueError, self.counter.labels, l='x', m='y')
        self.assertRaises(ValueError, self.counter.labels, m='y')
        self.assertRaises(ValueError, self.counter.labels)
        self.two_labels.labels(a='x', b='y').inc()
        self.assertEqual(1, self.registry.get_sample_value('two_total', {'a': 'x', 'b': 'y'}))
        self.assertRaises(ValueError, self.two_labels.labels, a='x', b='y', c='z')
        self.assertRaises(ValueError, self.two_labels.labels, a='x', c='z')
        self.assertRaises(ValueError, self.two_labels.labels, b='y', c='z')
        self.assertRaises(ValueError, self.two_labels.labels, c='z')
        self.assertRaises(ValueError, self.two_labels.labels)
        self.assertRaises(ValueError, self.two_labels.labels, {'a': 'x'}, b='y')

    def test_invalid_legacy_names_raise(self):
        with LegacyValidationContextManager():
            self.assertRaises(ValueError, Counter, '', 'help')
            self.assertRaises(ValueError, Counter, '^', 'help')
            self.assertRaises(ValueError, Counter, '', 'help', namespace='&')
            self.assertRaises(ValueError, Counter, '', 'help', subsystem='(')
            self.assertRaises(ValueError, Counter, 'c_total', '', labelnames=['^'])
            self.assertRaises(ValueError, Counter, 'c_total', '', labelnames=['a:b'])
            self.assertRaises(ValueError, Counter, 'c_total', '', labelnames=['__reserved'])
            self.assertRaises(ValueError, Summary, 'c_total', '', labelnames=['quantile'])

    def test_invalid_names_raise(self):
        self.assertRaises(ValueError, Counter, '', 'help')
        self.assertRaises(ValueError, Counter, '', 'help', namespace='&')
        self.assertRaises(ValueError, Counter, '', 'help', subsystem='(')
        self.assertRaises(ValueError, Counter, 'c_total', '', labelnames=['__reserved'])
        with self.assertRaisesRegex(ValueError, 'Reserved label metric name: quantile'):
            Summary('c_total', '', labelnames=['quantile'])

    def test_duplicate_labelnames_raise_before_registration(self):
        # Repeated names would collapse distinct label sets on export.
        for metric_type in (Counter, Gauge, Summary, Histogram, Info, Enum):
            sequence_types = (list, tuple) if metric_type is Enum else (list, tuple, iter)
            for sequence_type in sequence_types:
                with self.subTest(metric_type=metric_type, sequence_type=sequence_type):
                    registry = CollectorRegistry()
                    kwargs = {'states': ['ready']} if metric_type is Enum else {}
                    with self.assertRaisesRegex(ValueError, r"^Duplicate label names: \['a'\]$"):
                        metric_type(
                            'duplicate_labels', 'help',
                            labelnames=sequence_type(['a', 'a']),
                            registry=registry, **kwargs,
                        )
                    self.assertEqual(list(registry.collect()), [])

    def test_duplicate_labelnames_error_lists_only_duplicates(self):
        for labelnames, expected in (
            (['b', 'a', 'b', 'unique', 'a', 'b'], ['a', 'b']),
            (['a', 'a', 'a'], ['a']),
            (['β', 'unique', 'β'], ['β']),
        ):
            with self.subTest(labelnames=labelnames):
                registry = CollectorRegistry()
                with self.assertRaises(ValueError) as error:
                    Counter('duplicate_labels', 'help', iter(labelnames), registry=registry)
                self.assertEqual(str(error.exception), f'Duplicate label names: {expected!r}')
                self.assertEqual(list(registry.collect()), [])

    def test_empty_labelname_raises(self):
        # The exposition would contain {="value"}, which no parser accepts.
        for metric_type in (Counter, Gauge, Summary, Histogram, Info, Enum):
            with self.subTest(metric_type=metric_type):
                registry = CollectorRegistry()
                kwargs = {'states': ['ready']} if metric_type is Enum else {}
                with self.assertRaisesRegex(ValueError, '^label name cannot be empty$'):
                    metric_type('empty_label', 'help', labelnames=[''], registry=registry, **kwargs)
                self.assertEqual(list(registry.collect()), [])

    def test_empty_exemplar_labelname_raises(self):
        counter = Counter('empty_exemplar', 'help', registry=self.registry)
        with self.assertRaisesRegex(ValueError, '^label name cannot be empty$'):
            counter.inc(exemplar={'': 'abc'})

    def test_unique_labelnames_iterator(self):
        # Valid one-shot label iterables still preserve both names.
        counter = Counter('iter_labels', 'help', iter(['a', 'b']), registry=self.registry)
        counter.labels('x', 'y').inc()
        self.assertEqual(
            self.registry.get_sample_value('iter_labels_total', {'a': 'x', 'b': 'y'}), 1,
        )

    def test_empty_labels_list(self):
        Histogram('h', 'help', [], registry=self.registry)
        self.assertEqual(0, self.registry.get_sample_value('h_sum'))

    def test_unit_appended(self):
        Histogram('h', 'help', [], registry=self.registry, unit="seconds")
        self.assertEqual(0, self.registry.get_sample_value('h_seconds_sum'))

    def test_unit_notappended(self):
        Histogram('h_seconds', 'help', [], registry=self.registry, unit="seconds")
        self.assertEqual(0, self.registry.get_sample_value('h_seconds_sum'))

    def test_no_units_for_info_enum(self):
        self.assertRaises(ValueError, Info, 'foo', 'help', unit="x")
        self.assertRaises(ValueError, Enum, 'foo', 'help', unit="x")

    def test_name_cleanup_before_unit_append(self):
        c = Counter('b_total', 'help', unit="total", labelnames=['l'], registry=self.registry)
        self.assertEqual(c._name, 'b_total')


class TestMetricFamilies(unittest.TestCase):
    def setUp(self):
        self.registry = CollectorRegistry()

    def custom_collector(self, metric_family):
        class CustomCollector:
            def collect(self):
                return [metric_family]

        self.registry.register(CustomCollector())

    def test_untyped(self):
        self.custom_collector(UntypedMetricFamily('u', 'help', value=1))
        self.assertEqual(1, self.registry.get_sample_value('u', {}))

    def test_untyped_labels(self):
        cmf = UntypedMetricFamily('u', 'help', labels=['a', 'c'])
        cmf.add_metric(['b', 'd'], 2)
        self.custom_collector(cmf)
        self.assertEqual(2, self.registry.get_sample_value('u', {'a': 'b', 'c': 'd'}))

    def test_untyped_unit(self):
        self.custom_collector(UntypedMetricFamily('u', 'help', value=1, unit='unit'))
        self.assertEqual(1, self.registry.get_sample_value('u_unit', {}))

    def test_counter(self):
        self.custom_collector(CounterMetricFamily('c_total', 'help', value=1))
        self.assertEqual(1, self.registry.get_sample_value('c_total', {}))

    def test_counter_utf8(self):
        self.custom_collector(CounterMetricFamily('my.metric', 'help', value=1))
        self.assertEqual(1, self.registry.get_sample_value('my.metric_total', {}))

    def test_counter_total(self):
        self.custom_collector(CounterMetricFamily('c_total', 'help', value=1))
        self.assertEqual(1, self.registry.get_sample_value('c_total', {}))

    def test_counter_labels(self):
        cmf = CounterMetricFamily('c_total', 'help', labels=['a', 'c_total'])
        cmf.add_metric(['b', 'd'], 2)
        self.custom_collector(cmf)
        self.assertEqual(2, self.registry.get_sample_value('c_total', {'a': 'b', 'c_total': 'd'}))

    def test_counter_exemplars_oneline(self):
        cmf = CounterMetricFamily('c_total', 'help', value=23, exemplar={"bob": "osbourne"})
        self.custom_collector(cmf)
        sample = [c.samples for c in self.registry.collect()][0][0]
        self.assertDictEqual({"bob": "osbourne"}, sample.exemplar)

    def test_counter_exemplars_add(self):
        cmf = CounterMetricFamily('c_total', 'help')
        cmf.add_metric([], 12, exemplar={"bob": "osbourne"}, created=23)
        self.custom_collector(cmf)
        total_sample, created_sample = [c.samples for c in self.registry.collect()][0]
        self.assertEqual("c_created", created_sample.name)
        self.assertDictEqual({"bob": "osbourne"}, total_sample.exemplar)
        self.assertIsNone(created_sample.exemplar)

    def test_gauge(self):
        self.custom_collector(GaugeMetricFamily('g', 'help', value=1))
        self.assertEqual(1, self.registry.get_sample_value('g', {}))

    def test_gauge_labels(self):
        cmf = GaugeMetricFamily('g', 'help', labels=['a'])
        cmf.add_metric(['b'], 2)
        self.custom_collector(cmf)
        self.assertEqual(2, self.registry.get_sample_value('g', {'a': 'b'}))

    def test_summary(self):
        self.custom_collector(SummaryMetricFamily('s', 'help', count_value=1, sum_value=2))
        self.assertEqual(1, self.registry.get_sample_value('s_count', {}))
        self.assertEqual(2, self.registry.get_sample_value('s_sum', {}))

    def test_summary_labels(self):
        cmf = SummaryMetricFamily('s', 'help', labels=['a'])
        cmf.add_metric(['b'], count_value=1, sum_value=2)
        self.custom_collector(cmf)
        self.assertEqual(1, self.registry.get_sample_value('s_count', {'a': 'b'}))
        self.assertEqual(2, self.registry.get_sample_value('s_sum', {'a': 'b'}))

    def test_histogram(self):
        self.custom_collector(HistogramMetricFamily('h', 'help', buckets=[('0', 1), ('+Inf', 2)], sum_value=3))
        self.assertEqual(1, self.registry.get_sample_value('h_bucket', {'le': '0'}))
        self.assertEqual(2, self.registry.get_sample_value('h_bucket', {'le': '+Inf'}))
        self.assertEqual(2, self.registry.get_sample_value('h_count', {}))
        self.assertEqual(3, self.registry.get_sample_value('h_sum', {}))

    def test_histogram_labels(self):
        cmf = HistogramMetricFamily('h', 'help', labels=['a'])
        cmf.add_metric(['b'], buckets=[('0', 1), ('+Inf', 2)], sum_value=3)
        self.custom_collector(cmf)
        self.assertEqual(1, self.registry.get_sample_value('h_bucket', {'a': 'b', 'le': '0'}))
        self.assertEqual(2, self.registry.get_sample_value('h_bucket', {'a': 'b', 'le': '+Inf'}))
        self.assertEqual(2, self.registry.get_sample_value('h_count', {'a': 'b'}))
        self.assertEqual(3, self.registry.get_sample_value('h_sum', {'a': 'b'}))

    def test_gaugehistogram(self):
        self.custom_collector(GaugeHistogramMetricFamily('h', 'help', buckets=[('0', 1), ('+Inf', 2)]))
        self.assertEqual(1, self.registry.get_sample_value('h_bucket', {'le': '0'}))
        self.assertEqual(2, self.registry.get_sample_value('h_bucket', {'le': '+Inf'}))

    def test_gaugehistogram_labels(self):
        cmf = GaugeHistogramMetricFamily('h', 'help', labels=['a'])
        cmf.add_metric(['b'], buckets=[('0', 1), ('+Inf', 2)], gsum_value=3)
        self.custom_collector(cmf)
        self.assertEqual(1, self.registry.get_sample_value('h_bucket', {'a': 'b', 'le': '0'}))
        self.assertEqual(2, self.registry.get_sample_value('h_bucket', {'a': 'b', 'le': '+Inf'}))
        self.assertEqual(2, self.registry.get_sample_value('h_gcount', {'a': 'b'}))
        self.assertEqual(3, self.registry.get_sample_value('h_gsum', {'a': 'b'}))

    def test_info(self):
        self.custom_collector(InfoMetricFamily('i', 'help', value={'a': 'b'}))
        self.assertEqual(1, self.registry.get_sample_value('i_info', {'a': 'b'}))

    def test_info_labels(self):
        cmf = InfoMetricFamily('i', 'help', labels=['a'])
        cmf.add_metric(['b'], {'c': 'd'})
        self.custom_collector(cmf)
        self.assertEqual(1, self.registry.get_sample_value('i_info', {'a': 'b', 'c': 'd'}))

    def test_stateset(self):
        self.custom_collector(StateSetMetricFamily('s', 'help', value={'a': True, 'b': True, }))
        self.assertEqual(1, self.registry.get_sample_value('s', {'s': 'a'}))
        self.assertEqual(1, self.registry.get_sample_value('s', {'s': 'b'}))

    def test_stateset_labels(self):
        cmf = StateSetMetricFamily('s', 'help', labels=['foo'])
        cmf.add_metric(['bar'], {'a': False, 'b': False, })
        self.custom_collector(cmf)
        self.assertEqual(0, self.registry.get_sample_value('s', {'foo': 'bar', 's': 'a'}))
        self.assertEqual(0, self.registry.get_sample_value('s', {'foo': 'bar', 's': 'b'}))

    def test_labels_coerced_to_string(self):
        umf = UntypedMetricFamily('u', 'help', labels=['a'])
        umf.add_metric([1], 2)
        self.custom_collector(umf)
        self.assertEqual(2, self.registry.get_sample_value('u', {'a': '1'}))

        cmf = CounterMetricFamily('c', 'help', labels=['a'])
        cmf.add_metric([1], 2, created=3)
        self.custom_collector(cmf)
        self.assertEqual(2, self.registry.get_sample_value('c_total', {'a': '1'}))
        self.assertEqual(3, self.registry.get_sample_value('c_created', {'a': '1'}))

        gmf = GaugeMetricFamily('g', 'help', labels=['a'])
        gmf.add_metric([1], 2)
        self.custom_collector(gmf)
        self.assertEqual(2, self.registry.get_sample_value('g', {'a': '1'}))

        smf = SummaryMetricFamily('s', 'help', labels=['a'])
        smf.add_metric([1], count_value=1, sum_value=2)
        self.custom_collector(smf)
        self.assertEqual(1, self.registry.get_sample_value('s_count', {'a': '1'}))
        self.assertEqual(2, self.registry.get_sample_value('s_sum', {'a': '1'}))

        hmf = HistogramMetricFamily('h', 'help', labels=['a'])
        hmf.add_metric([1], buckets=[('0', 1), ('+Inf', 2)], sum_value=3)
        self.custom_collector(hmf)
        self.assertEqual(1, self.registry.get_sample_value('h_bucket', {'a': '1', 'le': '0'}))
        self.assertEqual(2, self.registry.get_sample_value('h_count', {'a': '1'}))
        self.assertEqual(3, self.registry.get_sample_value('h_sum', {'a': '1'}))

        ghmf = GaugeHistogramMetricFamily('gh', 'help', labels=['a'])
        ghmf.add_metric([1], buckets=[('0', 1), ('+Inf', 2)], gsum_value=3)
        self.custom_collector(ghmf)
        self.assertEqual(1, self.registry.get_sample_value('gh_bucket', {'a': '1', 'le': '0'}))
        self.assertEqual(2, self.registry.get_sample_value('gh_gcount', {'a': '1'}))
        self.assertEqual(3, self.registry.get_sample_value('gh_gsum', {'a': '1'}))

        imf = InfoMetricFamily('i', 'help', labels=['a'])
        imf.add_metric([1], {'c': 2})
        self.custom_collector(imf)
        self.assertEqual(1, self.registry.get_sample_value('i_info', {'a': '1', 'c': '2'}))

        ssf = StateSetMetricFamily('ss', 'help', labels=['a'])
        ssf.add_metric([1], {3: True})
        self.custom_collector(ssf)
        self.assertEqual(1, self.registry.get_sample_value('ss', {'a': '1', 'ss': '3'}))

        self.assertIn(b'g{a="1"} 2.0', generate_latest(self.registry))

    def test_bad_constructors(self):
        self.assertRaises(ValueError, UntypedMetricFamily, 'u', 'help', value=1, labels=[])
        self.assertRaises(ValueError, UntypedMetricFamily, 'u', 'help', value=1, labels=['a'])

        self.assertRaises(ValueError, CounterMetricFamily, 'c_total', 'help', value=1, labels=[])
        self.assertRaises(ValueError, CounterMetricFamily, 'c_total', 'help', value=1, labels=['a'])

        self.assertRaises(ValueError, GaugeMetricFamily, 'g', 'help', value=1, labels=[])
        self.assertRaises(ValueError, GaugeMetricFamily, 'g', 'help', value=1, labels=['a'])

        self.assertRaises(ValueError, SummaryMetricFamily, 's', 'help', sum_value=1)
        self.assertRaises(ValueError, SummaryMetricFamily, 's', 'help', count_value=1)
        self.assertRaises(ValueError, SummaryMetricFamily, 's', 'help', count_value=1, labels=['a'])
        self.assertRaises(ValueError, SummaryMetricFamily, 's', 'help', sum_value=1, labels=['a'])
        self.assertRaises(ValueError, SummaryMetricFamily, 's', 'help', count_value=1, sum_value=1, labels=['a'])

        self.assertRaises(ValueError, HistogramMetricFamily, 'h', 'help', sum_value=1)
        self.assertRaises(KeyError, HistogramMetricFamily, 'h', 'help', buckets={})
        self.assertRaises(ValueError, HistogramMetricFamily, 'h', 'help', sum_value=1, labels=['a'])
        self.assertRaises(ValueError, HistogramMetricFamily, 'h', 'help', buckets={}, labels=['a'])
        self.assertRaises(ValueError, HistogramMetricFamily, 'h', 'help', buckets={}, sum_value=1, labels=['a'])
        self.assertRaises(KeyError, HistogramMetricFamily, 'h', 'help', buckets={}, sum_value=1)

        self.assertRaises(ValueError, InfoMetricFamily, 'i', 'help', value={}, labels=[])
        self.assertRaises(ValueError, InfoMetricFamily, 'i', 'help', value={}, labels=['a'])

        self.assertRaises(ValueError, StateSetMetricFamily, 's', 'help', value={'a': True}, labels=[])
        self.assertRaises(ValueError, StateSetMetricFamily, 's', 'help', value={'a': True}, labels=['a'])

    def test_labelnames(self):
        cmf = UntypedMetricFamily('u', 'help', labels=iter(['a']))
        self.assertEqual(('a',), cmf._labelnames)
        cmf = CounterMetricFamily('c_total', 'help', labels=iter(['a']))
        self.assertEqual(('a',), cmf._labelnames)
        gmf = GaugeMetricFamily('g', 'help', labels=iter(['a']))
        self.assertEqual(('a',), gmf._labelnames)
        smf = SummaryMetricFamily('s', 'help', labels=iter(['a']))
        self.assertEqual(('a',), smf._labelnames)
        hmf = HistogramMetricFamily('h', 'help', labels=iter(['a']))
        self.assertEqual(('a',), hmf._labelnames)


class TestCollectorRegistry(unittest.TestCase):
    def test_duplicate_metrics_raises(self):
        registry = CollectorRegistry()
        Counter('c_total', 'help', registry=registry)
        self.assertRaises(DuplicateTimeseries, Counter, 'c_total', 'help', registry=registry)
        self.assertRaises(DuplicateTimeseries, Gauge, 'c_total', 'help', registry=registry)
        self.assertRaises(DuplicateTimeseries, Gauge, 'c_created', 'help', registry=registry)

        Gauge('g_created', 'help', registry=registry)
        self.assertRaises(DuplicateTimeseries, Gauge, 'g_created', 'help', registry=registry)
        self.assertRaises(DuplicateTimeseries, Counter, 'g', 'help', registry=registry)

        Summary('s', 'help', registry=registry)
        self.assertRaises(DuplicateTimeseries, Summary, 's', 'help', registry=registry)
        self.assertRaises(DuplicateTimeseries, Gauge, 's_created', 'help', registry=registry)
        self.assertRaises(DuplicateTimeseries, Gauge, 's_sum', 'help', registry=registry)
        self.assertRaises(DuplicateTimeseries, Gauge, 's_count', 'help', registry=registry)
        # We don't currently expose quantiles, but let's prevent future
        # clashes anyway.
        self.assertRaises(DuplicateTimeseries, Gauge, 's', 'help', registry=registry)

        Histogram('h', 'help', registry=registry)
        self.assertRaises(DuplicateTimeseries, Histogram, 'h', 'help', registry=registry)
        # Clashes aggaint various suffixes.
        self.assertRaises(DuplicateTimeseries, Summary, 'h', 'help', registry=registry)
        self.assertRaises(DuplicateTimeseries, Gauge, 'h_count', 'help', registry=registry)
        self.assertRaises(DuplicateTimeseries, Gauge, 'h_sum', 'help', registry=registry)
        self.assertRaises(DuplicateTimeseries, Gauge, 'h_bucket', 'help', registry=registry)
        self.assertRaises(DuplicateTimeseries, Gauge, 'h_created', 'help', registry=registry)
        # The name of the histogram itself is also taken.
        self.assertRaises(DuplicateTimeseries, Gauge, 'h', 'help', registry=registry)

        Info('i', 'help', registry=registry)
        self.assertRaises(DuplicateTimeseries, Gauge, 'i_info', 'help', registry=registry)

    def test_registration_reports_all_conflicts_without_reserving_names(self):
        registry = CollectorRegistry()
        Gauge('s_count', 'help', registry=registry)
        Gauge('s_sum', 'help', registry=registry)

        with self.assertRaises(DuplicateTimeseries) as error:
            Summary('s', 'help', registry=registry)
        self.assertEqual(error.exception.duplicates, {'s_count', 's_sum'})

        # Neither of the other names should have been reserved by the failed registration.
        Gauge('s', 'help', registry=registry)
        Gauge('s_created', 'help', registry=registry)

    def test_unregister_works(self):
        registry = CollectorRegistry()
        s = Summary('s', 'help', registry=registry)
        self.assertRaises(DuplicateTimeseries, Gauge, 's_count', 'help', registry=registry)
        registry.unregister(s)
        Gauge('s_count', 'help', registry=registry)

    def test_unregister_removes_no_names_collector(self):
        registry = CollectorRegistry(support_collectors_without_names=True)

        class NamelessCollector:
            def collect(self):
                return [GaugeMetricFamily('foo', 'help', value=42)]

        collector = NamelessCollector()
        registry.register(collector)
        registry.unregister(collector)
        # A nameless collector must be removed from the collectors-without-names
        # list too, otherwise a restricted registry keeps collecting it after it
        # was unregistered.
        self.assertEqual([], list(registry.restricted_registry(['foo']).collect()))

    def test_register_no_names_collector_twice(self):
        registry = CollectorRegistry(support_collectors_without_names=True)

        class NamelessCollector:
            def collect(self):
                return [GaugeMetricFamily('foo', 'help', value=42)]

        collector = NamelessCollector()
        restricted = registry.restricted_registry(['foo'])
        registry.register(collector)
        registry.register(collector)
        self.assertEqual(1, len(list(registry.collect())))
        self.assertEqual(1, len(list(restricted.collect())))
        registry.unregister(collector)
        self.assertEqual([], list(registry.collect()))
        self.assertEqual([], list(restricted.collect()))
        registry.register(collector)
        self.assertEqual(1, len(list(restricted.collect())))
        registry.unregister(collector)
        self.assertEqual([], list(restricted.collect()))

    def custom_collector(self, metric_family, registry):
        class CustomCollector:
            def collect(self):
                return [metric_family]

        registry.register(CustomCollector())

    def test_autodescribe_disabled_by_default(self):
        registry = CollectorRegistry()
        self.custom_collector(CounterMetricFamily('c_total', 'help', value=1), registry)
        self.custom_collector(CounterMetricFamily('c_total', 'help', value=1), registry)

        registry = CollectorRegistry(auto_describe=True)
        self.custom_collector(CounterMetricFamily('c_total', 'help', value=1), registry)
        self.assertRaises(ValueError, self.custom_collector, CounterMetricFamily('c_total', 'help', value=1), registry)

    def test_restricted_registry(self):
        registry = CollectorRegistry()
        Counter('c_total', 'help', registry=registry)
        Summary('s', 'help', registry=registry).observe(7)

        m = Metric('s', 'help', 'summary')
        m.samples = [Sample('s_sum', {}, 7)]
        self.assertEqual([m], list(registry.restricted_registry(['s_sum']).collect()))

    def test_restricted_registry_adds_new_metrics(self):
        registry = CollectorRegistry()
        Counter('c_total', 'help', registry=registry)

        restricted_registry = registry.restricted_registry(['s_sum'])

        Summary('s', 'help', registry=registry).observe(7)
        m = Metric('s', 'help', 'summary')
        m.samples = [Sample('s_sum', {}, 7)]

        self.assertEqual([m], list(restricted_registry.collect()))

    def test_restricted_registry_preserves_unit(self):
        registry = CollectorRegistry()
        Summary('s', 'help', unit='seconds', registry=registry).observe(7)

        m = Metric('s_seconds', 'help', 'summary', unit='seconds')
        m.samples = [Sample('s_seconds_sum', {}, 7)]
        self.assertEqual([m], list(registry.restricted_registry(['s_seconds_sum']).collect()))

    def test_target_info_injected(self):
        registry = CollectorRegistry(target_info={'foo': 'bar'})
        self.assertEqual(1, registry.get_sample_value('target_info', {'foo': 'bar'}))

    def test_target_info_duplicate_detected(self):
        registry = CollectorRegistry(target_info={'foo': 'bar'})
        self.assertRaises(ValueError, Info, 'target', 'help', registry=registry)

        registry.set_target_info({})
        i = Info('target', 'help', registry=registry)
        registry.set_target_info({})
        self.assertRaises(ValueError, Info, 'target', 'help', registry=registry)
        self.assertRaises(ValueError, registry.set_target_info, {'foo': 'bar'})
        registry.unregister(i)
        registry.set_target_info({'foo': 'bar'})

    def test_target_info_restricted_registry(self):
        registry = CollectorRegistry(target_info={'foo': 'bar'})
        Summary('s', 'help', registry=registry).observe(7)

        m = Metric('s', 'help', 'summary')
        m.samples = [Sample('s_sum', {}, 7)]
        self.assertEqual([m], list(registry.restricted_registry(['s_sum']).collect()))

        m = Metric('target', 'Target metadata', 'info')
        m.samples = [Sample('target_info', {'foo': 'bar'}, 1)]
        self.assertEqual([m], list(registry.restricted_registry(['target_info']).collect()))

    def test_restricted_registry_collects_registered_target_info(self):
        registry = CollectorRegistry()
        Info('target', 'help', registry=registry).info({'foo': 'bar'})

        m = Metric('target', 'help', 'info')
        m.samples = [Sample('target_info', {'foo': 'bar'}, 1)]
        self.assertEqual([m], list(registry.restricted_registry(['target_info']).collect()))

    def test_restricted_registry_does_not_call_extra(self):
        from unittest.mock import MagicMock
        registry = CollectorRegistry()
        mock_collector = MagicMock()
        mock_collector.describe.return_value = [Metric('foo', 'help', 'summary')]
        registry.register(mock_collector)
        Summary('s', 'help', registry=registry).observe(7)

        m = Metric('s', 'help', 'summary')
        m.samples = [Sample('s_sum', {}, 7)]
        self.assertEqual([m], list(registry.restricted_registry(['s_sum']).collect()))
        mock_collector.collect.assert_not_called()

    def test_restricted_registry_ignore_no_names_collectors(self):
        from unittest.mock import MagicMock
        registry = CollectorRegistry()
        mock_collector = MagicMock()
        mock_collector.describe.return_value = []
        registry.register(mock_collector)
        self.assertEqual(list(registry.restricted_registry(['metric']).collect()), [])
        mock_collector.collect.assert_not_called()

    def test_restricted_registry_collects_no_names_collectors(self):
        from unittest.mock import MagicMock
        registry = CollectorRegistry(support_collectors_without_names=True)
        mock_collector = MagicMock()
        mock_collector.describe.return_value = []
        registry.register(mock_collector)
        self.assertEqual(list(registry.restricted_registry(['metric']).collect()), [])
        mock_collector.collect.assert_called()

    def test_restricted_registry_does_not_yield_while_locked(self):
        registry = CollectorRegistry(target_info={'foo': 'bar'})
        Summary('s', 'help', registry=registry).observe(7)

        m = Metric('s', 'help', 'summary')
        m.samples = [Sample('s_sum', {}, 7)]
        self.assertEqual([m], list(registry.restricted_registry(['s_sum']).collect()))

        m = Metric('target', 'Target metadata', 'info')
        m.samples = [Sample('target_info', {'foo': 'bar'}, 1)]
        for _ in registry.restricted_registry(['target_info', 's_sum']).collect():
            self.assertFalse(registry._lock.locked())


class LegacyValidationContextManager:
    def __enter__(self):
        enable_legacy_validation()

    def __exit__(self, exc_type, exc_value, exc_tb):
        disable_legacy_validation()


if __name__ == '__main__':
    unittest.main()

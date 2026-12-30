#!/usr/bin/env python

from fractions import Fraction
from io import StringIO
import math
from sys import maxunicode
from typing import Callable

from ..samples import Timestamp
from ..utils import floatToGoString, parse_version
from ..validation import (
    _is_valid_legacy_labelname, _is_valid_legacy_metric_name,
)

CONTENT_TYPE_LATEST = 'application/openmetrics-text; version=1.0.0; charset=utf-8'
"""Content type of the latest OpenMetrics 1.0 text format"""
CONTENT_TYPE_LATEST_2_0 = 'application/openmetrics-text; version=2.0.0; charset=utf-8'
"""Content type of the OpenMetrics 2.0 text format"""
ESCAPING_HEADER_TAG = 'escaping'


# TODO: remove once every metric type is supported by _generate_latest_2_0, so
# that version 2.0.0 is chosen by content negotiation alone.
_openmetrics_2_enabled = False

ALLOWUTF8 = 'allow-utf-8'
UNDERSCORES = 'underscores'
DOTS = 'dots'
VALUES = 'values'


def _is_valid_exemplar_metric(metric, sample):
    if metric.type == 'counter' and sample.name.endswith('_total'):
        return True
    if metric.type == 'gaugehistogram' and sample.name.endswith('_bucket'):
        return True
    if metric.type == 'histogram' and (sample.name.endswith('_bucket') or sample.name == metric.name):
        return True
    return False


def _compose_exemplar_string(metric, sample, exemplar, escaping=UNDERSCORES):
    """Constructs an exemplar string."""
    if not _is_valid_exemplar_metric(metric, sample):
        raise ValueError(f"Metric {metric.name} has exemplars, but is not a histogram bucket or counter")
    labels = '{{{0}}}'.format(','.join(
        ['{}="{}"'.format(
            escape_label_name(k, escaping), v.replace('\\', r'\\').replace('\n', r'\n').replace('"', r'\"'))
            for k, v in sorted(exemplar.labels.items())]))
    if exemplar.timestamp is not None:
        exemplarstr = ' # {} {} {}'.format(
            labels,
            floatToGoString(exemplar.value),
            exemplar.timestamp,
        )
    else:
        exemplarstr = ' # {} {}'.format(
            labels,
            floatToGoString(exemplar.value),
        )

    return exemplarstr


def _is_negative_bound(le):
    try:
        return float(le) < 0
    except (TypeError, ValueError):
        # Write a malformed custom bucket out as is instead of failing the scrape.
        return False


def generate_latest(registry, escaping=UNDERSCORES, version="1.0.0"):
    '''Returns the metrics from the registry in latest text format as a string.'''
    if _openmetrics_2_enabled and parse_version(version) == (2, 0, 0):
        return _generate_latest_2_0(registry, escaping)
    return _generate_latest_1_0(registry, escaping, version)


def _point_key(sample):
    """Identify a point of a series by its labels and its timestamp.

    The bucket label is left out of a bucket, so a point's Sum and its buckets
    compare equal. It is only left out for a bucket, so a metric which carries
    a label named "le" keeps it.
    """
    labels = sample.labels.items()
    if sample.name.endswith('_bucket'):
        labels = [(k, v) for k, v in labels if k != 'le']
    return (frozenset(labels), _timestamp_key(sample.timestamp))


def _timestamp_key(timestamp):
    """Return a hashable form of a timestamp which keeps it exact.

    A Timestamp is not hashable, and turning it into a float would collapse two
    instants which differ only in their nanoseconds. A Fraction keeps the exact
    value, and makes a float and a Timestamp of the same instant compare equal.
    """
    if timestamp is None:
        return None
    if isinstance(timestamp, Timestamp):
        return Fraction(timestamp.sec * 10**9 + timestamp.nsec, 10**9)
    # The exported value is the decimal text, so the key has to be that same
    # decimal rather than the binary approximation of the float.
    return Fraction(str(timestamp))


def _generate_latest_1_0(registry, escaping, version):
    output = []
    for metric in registry.collect():
        try:
            mname = metric.name
            output.append('# HELP {} {}\n'.format(
                escape_metric_name(mname, escaping), _escape(metric.documentation, ALLOWUTF8, _is_legacy_labelname_rune)))
            output.append(f'# TYPE {escape_metric_name(mname, escaping)} {metric.type}\n')
            if metric.unit:
                output.append(f'# UNIT {escape_metric_name(mname, escaping)} {metric.unit}\n')
            # OpenMetrics 1.0 doesn't allow _sum on a histogram with negative
            # buckets, and only allows _count when there's a _sum. A Sum is
            # counter-like, so it must not be NaN or negative either, and a
            # GaugeHistogram's Gsum must not be NaN, nor negative without a
            # negative bucket bound to explain it. A MetricPoint whose Sum cannot
            # be written out loses the Count that has to accompany it.
            # The sets hold points, not just labels: a custom collector can
            # return two points of the same series in one scrape, and the one
            # which can be written out must not be dropped because the other
            # cannot.
            omitted_sum_points = set()
            negative_bound_points = set()
            if parse_version(version) < (2, 0, 0):
                for s in metric.samples:
                    if s.name == mname + '_bucket' and _is_negative_bound(s.labels.get('le')):
                        negative_bound_points.add(_point_key(s))
                for s in metric.samples:
                    key = _point_key(s)
                    if s.name == mname + '_sum' and (math.isnan(s.value) or s.value < 0):
                        omitted_sum_points.add(key)
                    elif s.name == mname + '_gsum' and (
                            math.isnan(s.value) or (s.value < 0 and key not in negative_bound_points)):
                        omitted_sum_points.add(key)
                if metric.type == 'histogram':
                    omitted_sum_points |= negative_bound_points
            for s in metric.samples:
                if (omitted_sum_points
                        and s.name in (mname + '_sum', mname + '_count', mname + '_gsum', mname + '_gcount')
                        and _point_key(s) in omitted_sum_points):
                    continue
                if escaping == ALLOWUTF8 and not _is_valid_legacy_metric_name(s.name):
                    labelstr = escape_metric_name(s.name, escaping)
                    if s.labels:
                        labelstr += ','
                else:
                    labelstr = ''

                if s.labels:
                    items = sorted(s.labels.items())
                    # Label values always support UTF-8
                    labelstr += ','.join(
                        ['{}="{}"'.format(
                            escape_label_name(k, escaping), _escape(v, ALLOWUTF8, _is_legacy_labelname_rune))
                            for k, v in items])
                if labelstr:
                    labelstr = "{" + labelstr + "}"
                if s.exemplar:
                    exemplarstr = _compose_exemplar_string(metric, s, s.exemplar, escaping)
                else:
                    exemplarstr = ''
                timestamp = ''
                if s.timestamp is not None:
                    timestamp = f' {s.timestamp}'
                
                # Skip native histogram samples entirely if version < 2.0.0
                if s.native_histogram and parse_version(version) < (2, 0, 0):
                    continue
                
                native_histogram = ''
                negative_spans = ''
                negative_deltas = ''
                positive_spans = ''
                positive_deltas = ''
                     
                if s.native_histogram:
                    # Initialize basic nh template
                    nh_sample_template = '{{count:{},sum:{},schema:{},zero_threshold:{},zero_count:{}'

                    args = [
                        s.native_histogram.count_value,
                        s.native_histogram.sum_value,
                        s.native_histogram.schema,
                        s.native_histogram.zero_threshold,
                        s.native_histogram.zero_count,
                    ]
                  
                    # If there are neg spans, append them and the neg deltas to the template and args
                    if s.native_histogram.neg_spans:
                        negative_spans = ','.join([f'{ns[0]}:{ns[1]}' for ns in s.native_histogram.neg_spans])
                        negative_deltas = ','.join(str(nd) for nd in s.native_histogram.neg_deltas)
                        nh_sample_template += ',negative_spans:[{}]'
                        args.append(negative_spans)
                        nh_sample_template += ',negative_deltas:[{}]'
                        args.append(negative_deltas)

                    # If there are pos spans, append them and the pos spans to the template and args
                    if s.native_histogram.pos_spans:
                        positive_spans = ','.join([f'{ps[0]}:{ps[1]}' for ps in s.native_histogram.pos_spans])
                        positive_deltas = ','.join(f'{pd}' for pd in s.native_histogram.pos_deltas)
                        nh_sample_template += ',positive_spans:[{}]'
                        args.append(positive_spans)
                        nh_sample_template += ',positive_deltas:[{}]'
                        args.append(positive_deltas)                       
                                                  
                    # Add closing brace
                    nh_sample_template += '}}'

                    # Format the template with the args
                    native_histogram = nh_sample_template.format(*args)
                    
                    if s.native_histogram.nh_exemplars:
                        for nh_ex in s.native_histogram.nh_exemplars:
                            nh_exemplarstr = _compose_exemplar_string(metric, s, nh_ex, escaping)
                            exemplarstr += nh_exemplarstr

                value = ''
                if s.native_histogram:
                    value = native_histogram
                elif s.value is not None:
                    value = floatToGoString(s.value)
                if (escaping != ALLOWUTF8) or _is_valid_legacy_metric_name(s.name):
                    output.append('{}{} {}{}{}\n'.format(
                        _escape_sample_name(s.name, mname, metric.type, escaping),
                        labelstr,
                        value,
                        timestamp,
                        exemplarstr
                    ))
                else:
                    output.append('{} {}{}{}\n'.format(
                        labelstr,
                        value,
                        timestamp,
                        exemplarstr
                    ))
        except Exception as exception:
            exception.args = (exception.args or ('',)) + (metric,)
            raise

    output.append('# EOF\n')
    return ''.join(output).encode('utf-8')


# OpenMetrics 2.0 requires the family name to equal the sample name, while
# metric.name omits the suffix these types add to their samples.
_FAMILY_NAME_SUFFIXES_2_0 = {'counter': '_total', 'info': '_info'}


def _generate_latest_2_0(registry, escaping):
    """EXPERIMENTAL: targets OpenMetrics 2.0 and may change without notice."""
    formatters = {
        'counter': _format_counter_2_0,
        'gauge': _format_simple_samples_2_0,
        'summary': _format_summary_2_0,
        'histogram': _format_histogram_2_0,
        'gaugehistogram': _format_gaugehistogram_2_0,
        'unknown': _format_simple_samples_2_0,
        'info': _format_simple_samples_2_0,
        'stateset': _format_stateset_2_0,
    }
    output = []
    for metric in registry.collect():
        try:
            family_name = metric.name + _FAMILY_NAME_SUFFIXES_2_0.get(metric.type, '')
            output.append(_format_metadata_2_0(metric, family_name, escaping))
            output.append(formatters[metric.type](metric, family_name, escaping))
        except Exception as exception:
            exception.args = (exception.args or ('',)) + (metric,)
            raise
    output.append('# EOF\n')
    return ''.join(output).encode('utf-8')


def _format_metadata_2_0(metric, family_name, escaping):
    """Formats the TYPE, UNIT and HELP lines, in the order OpenMetrics 2.0 recommends."""
    escaped_name = escape_metric_name(family_name, escaping)
    output = [f'# TYPE {escaped_name} {metric.type}\n']
    if metric.unit:
        output.append(f'# UNIT {escaped_name} {metric.unit}\n')
    output.append('# HELP {} {}\n'.format(
        escaped_name, _escape(metric.documentation, ALLOWUTF8, _is_legacy_labelname_rune)))
    return ''.join(output)


def _format_simple_samples_2_0(metric, family_name, escaping):
    """Formats the samples of a type that has neither start timestamps nor exemplars.

    OpenMetrics 2.0 only allows exemplars on counters and histograms, and says
    to drop invalid exemplars rather than fail the exposition, so any exemplar
    on these samples is left out.
    """
    return ''.join(_format_sample_2_0(family_name, s, escaping) for s in metric.samples)


def _format_sample_2_0(family_name, sample, escaping):
    """Formats a sample as ``name{labels} value [timestamp]``, named after its family as OpenMetrics 2.0 requires."""
    line = f'{_format_name_and_labels_2_0(family_name, sample.labels, escaping)} {floatToGoString(sample.value)}'
    if sample.timestamp is not None:
        line += f' {sample.timestamp}'
    return line + '\n'


def _format_name_and_labels_2_0(name, labels, escaping):
    """Formats ``name{labels}``, or ``{"name",labels}`` when the name has to be quoted."""
    escaped_name = escape_metric_name(name, escaping)
    items = [
        '{}="{}"'.format(escape_label_name(k, escaping), _escape(v, ALLOWUTF8, _is_legacy_labelname_rune))
        for k, v in sorted(labels.items())
    ]
    if escaped_name.startswith('"'):
        return '{' + ','.join([escaped_name] + items) + '}'
    if items:
        return escaped_name + '{' + ','.join(items) + '}'
    return escaped_name


def _format_counter_2_0(metric, family_name, escaping):
    raise NotImplementedError('OpenMetrics 2.0 does not support counter metrics yet')


def _format_summary_2_0(metric, family_name, escaping):
    raise NotImplementedError('OpenMetrics 2.0 does not support summary metrics yet')


def _format_histogram_2_0(metric, family_name, escaping):
    raise NotImplementedError('OpenMetrics 2.0 does not support histogram metrics yet')


def _format_gaugehistogram_2_0(metric, family_name, escaping):
    raise NotImplementedError('OpenMetrics 2.0 does not support gaugehistogram metrics yet')


def _format_stateset_2_0(metric, family_name, escaping):
    raise NotImplementedError('OpenMetrics 2.0 does not support stateset metrics yet')


def escape_metric_name(s: str, escaping: str = UNDERSCORES) -> str:
    """Escapes the metric name and puts it in quotes iff the name does not
    conform to the legacy Prometheus character set.
    """
    if len(s) == 0:
        return s
    if escaping == ALLOWUTF8:
        if not _is_valid_legacy_metric_name(s):
            return '"{}"'.format(_escape(s, escaping, _is_legacy_metric_rune))
        return _escape(s, escaping, _is_legacy_metric_rune)
    elif escaping == UNDERSCORES:
        if _is_valid_legacy_metric_name(s):
            return s
        return _escape(s, escaping, _is_legacy_metric_rune)
    elif escaping == DOTS:
        return _escape(s, escaping, _is_legacy_metric_rune)
    elif escaping == VALUES:
        if _is_valid_legacy_metric_name(s):
            return s
        return _escape(s, escaping, _is_legacy_metric_rune)
    return s


# Metric types whose samples append a suffix such as _bucket to the metric name.
_SUFFIXED_SAMPLE_TYPES = ('histogram', 'gaugehistogram', 'summary', 'counter', 'info')


def _escape_sample_name(name: str, metric_name: str, metric_type: str, escaping: str) -> str:
    """Escapes a sample name, keeping the OpenMetrics suffix as is.

    Only the metric name is escaped, as in the Go client, so that under the
    DOTS and VALUES schemes the samples still belong to the metric named in
    # TYPE: my_metric_bucket becomes my__metric_bucket, not my__metric__bucket.
    """
    if (escaping != ALLOWUTF8 and metric_type in _SUFFIXED_SAMPLE_TYPES
            and name != metric_name and name.startswith(metric_name)):
        return escape_metric_name(metric_name, escaping) + name[len(metric_name):]
    return escape_metric_name(name, escaping)


def escape_label_name(s: str, escaping: str = UNDERSCORES) -> str:
    """Escapes the label name and puts it in quotes iff the name does not
    conform to the legacy Prometheus character set.
    """
    if len(s) == 0:
        return s
    if escaping == ALLOWUTF8:
        if not _is_valid_legacy_labelname(s):
            return '"{}"'.format(_escape(s, escaping, _is_legacy_labelname_rune))
        return _escape(s, escaping, _is_legacy_labelname_rune)
    elif escaping == UNDERSCORES:
        if _is_valid_legacy_labelname(s):
            return s
        return _escape(s, escaping, _is_legacy_labelname_rune)
    elif escaping == DOTS:
        return _escape(s, escaping, _is_legacy_labelname_rune)
    elif escaping == VALUES:
        if _is_valid_legacy_labelname(s):
            return s
        return _escape(s, escaping, _is_legacy_labelname_rune)
    return s


def _escape(s: str, escaping: str, valid_rune_fn: Callable[[str, int], bool]) -> str:
    """Performs backslash escaping on backslash, newline, and double-quote characters.

    valid_rune_fn takes the input character and its index in the containing string."""
    if escaping == ALLOWUTF8:
        return s.replace('\\', r'\\').replace('\n', r'\n').replace('"', r'\"')
    elif escaping == UNDERSCORES:
        escaped = StringIO()
        for i, b in enumerate(s):
            if valid_rune_fn(b, i):
                escaped.write(b)
            else:
                escaped.write('_')
        return escaped.getvalue()
    elif escaping == DOTS:
        escaped = StringIO()
        for i, b in enumerate(s):
            if b == '_':
                escaped.write('__')
            elif b == '.':
                escaped.write('_dot_')
            elif valid_rune_fn(b, i):
                escaped.write(b)
            else:
                escaped.write('__')
        return escaped.getvalue()
    elif escaping == VALUES:
        escaped = StringIO()
        escaped.write("U__")
        for i, b in enumerate(s):
            if b == '_':
                escaped.write("__")
            elif valid_rune_fn(b, i):
                escaped.write(b)
            elif not _is_valid_utf8(b):
                escaped.write("_FFFD_")
            else:
                escaped.write('_')
                escaped.write(format(ord(b), 'x'))
                escaped.write('_')
        return escaped.getvalue()
    return s


def _is_legacy_metric_rune(b: str, i: int) -> bool:
    return _is_legacy_labelname_rune(b, i) or b == ':'


def _is_legacy_labelname_rune(b: str, i: int) -> bool:
    if len(b) != 1:
        raise ValueError("Input 'b' must be a single character.")
    return (
        ('a' <= b <= 'z')
        or ('A' <= b <= 'Z')
        or (b == '_')
        or ('0' <= b <= '9' and i > 0)
    )


_SURROGATE_MIN = 0xD800
_SURROGATE_MAX = 0xDFFF


def _is_valid_utf8(s: str) -> bool:
    if 0 <= ord(s) < _SURROGATE_MIN:
        return True
    if _SURROGATE_MAX < ord(s) <= maxunicode:
        return True
    return False

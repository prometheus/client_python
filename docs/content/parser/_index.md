---
title: Parser
weight: 6
---

The Python client supports parsing the Prometheus text format.
This is intended for advanced use cases where you have servers
exposing Prometheus metrics and need to get them into some other
system.

```python
from prometheus_client.parser import text_string_to_metric_families
for family in text_string_to_metric_families(u"my_gauge 1.0\n"):
  for sample in family.samples:
    print("Name: {0} Labels: {1} Value: {2}".format(*sample))
```

## API Reference

### `prometheus_client.parser.text_string_to_metric_families(text)`

Parses Prometheus text exposition format from a string and yields `Metric` objects.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `text` | `str` | required | Metrics in Prometheus text exposition format. |

### `prometheus_client.parser.text_fd_to_metric_families(fd)`

Parses Prometheus text exposition format from a text file-like object and yields `Metric` objects.

This parser is more permissive than the Prometheus Go parser, so successful parsing does not
guarantee strict compliance with the specification. Counter metric names ending in `_total` have
`_total` stripped from `Metric.name`, while sample names retain `_total` (adding `_total` if
missing).

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `fd` | `TextIO` | required | Text file-like object yielding lines in Prometheus text exposition format. |

### `prometheus_client.openmetrics.parser.text_string_to_metric_families(text)`

Parses OpenMetrics 1.0 text format from a string and yields `Metric` objects.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `text` | `str` | required | Metrics in OpenMetrics 1.0 text format. |

### `prometheus_client.openmetrics.parser.text_fd_to_metric_families(fd)`

Parses OpenMetrics 1.0 text format from a text file-like object and yields `Metric` objects.

Unlike the Prometheus text parser, the OpenMetrics parser enforces stricter format rules: input
must end with `# EOF`, blank lines are rejected, and `# UNIT`, `_created` timestamps, exemplars
(on counter `_total` and histogram/gaugehistogram `_bucket` samples), `info`, `stateset`,
`gaugehistogram`, and native histograms are supported.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `fd` | `TextIO` | required | Text file-like object yielding lines in OpenMetrics 1.0 text format. |

### `Metric` and `Sample` attributes

Each yielded `Metric` exposes:

| Attribute | Type | Description |
|-----------|------|-------------|
| `name` | `str` | Metric family name. |
| `documentation` | `str` | Help text from `# HELP`. |
| `type` | `str` | Metric type (`'counter'`, `'gauge'`, `'summary'`, `'histogram'`, `'gaugehistogram'`, `'unknown'`, `'info'`, or `'stateset'`). |
| `unit` | `str` | Optional metric unit from `# UNIT` (empty string if unset). |
| `samples` | `List[Sample]` | Parsed samples belonging to the family. |

Each `Sample` is a `NamedTuple` with the following fields:

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `name` | `str` | required | Sample name including any suffix (e.g. `'_total'`, `'_bucket'`). |
| `labels` | `Dict[str, str]` | required | Label key-value pairs for the sample. |
| `value` | `float` | required | Numeric sample value. |
| `timestamp` | `Optional[Union[float, Timestamp]]` | `None` | Optional sample timestamp. |
| `exemplar` | `Optional[Exemplar]` | `None` | Optional exemplar attached to the sample. |
| `native_histogram` | `Optional[NativeHistogram]` | `None` | Optional experimental native histogram payload. |

### Examples

Parsing Prometheus text format from a file-like stream:

```python
import io
from prometheus_client.parser import text_fd_to_metric_families

payload = """# HELP http_requests_total Total HTTP requests.
# TYPE http_requests_total counter
http_requests_total{method="GET"} 42
"""

for family in text_fd_to_metric_families(io.StringIO(payload)):
    print(family.name, family.type)
    for sample in family.samples:
        print(sample.name, sample.labels, sample.value)
```

Parsing OpenMetrics 1.0 text format:

```python
from prometheus_client.openmetrics.parser import text_string_to_metric_families

payload = """# HELP app_requests Total requests.
# TYPE app_requests counter
app_requests_total{method="GET"} 7
# EOF
"""

for family in text_string_to_metric_families(payload):
    print(family.name, family.type)
    for sample in family.samples:
        print(sample.name, sample.labels, sample.value)
```
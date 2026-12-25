---
title: Graphite
weight: 1
---

Metrics are pushed over TCP in the Graphite plaintext format.

```python
from prometheus_client.bridge.graphite import GraphiteBridge

gb = GraphiteBridge(('graphite.your.org', 2003))
# Push once.
gb.push()
# Push every 10 seconds in a daemon thread.
gb.start(10.0)
```

Graphite [tags](https://grafana.com/blog/2018/01/11/graphite-1.1-teaching-an-old-dog-new-tricks/) are also supported.

```python
from prometheus_client.bridge.graphite import GraphiteBridge

gb = GraphiteBridge(('graphite.your.org', 2003), tags=True)
c = Counter('my_requests_total', 'HTTP Failures', ['method', 'endpoint'])
c.labels('get', '/').inc()
gb.push()
```

## API Reference

### `GraphiteBridge(address, registry=REGISTRY, timeout_seconds=30, tags=False)`

Pushes metrics from a registry to a Graphite Carbon plaintext TCP receiver (imported from
`prometheus_client.bridge.graphite`). Characters outside `[a-zA-Z0-9_-]` in metric names and
labels are replaced with `_`.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `address` | `Tuple[str, int]` | required | `(host, port)` TCP address of the Graphite plaintext receiver. |
| `registry` | `Collector` | `REGISTRY` | Registry to collect metrics from. |
| `timeout_seconds` | `float` | `30` | Socket connection timeout in seconds. |
| `tags` | `bool` | `False` | If `True`, format labels as Graphite 1.1+ tags (`;k=v`, omitting labels with empty values) instead of dot-separated path segments (`.k.v`). Pass as a keyword argument (an internal parameter precedes it in `__init__`). |

### `GraphiteBridge.push(prefix='')`

Collects metrics from the registry and pushes them once over TCP in Graphite plaintext format.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `prefix` | `str` | `''` | Optional prefix prepended to each metric name. A trailing `.` is added automatically when non-empty. |

### `GraphiteBridge.start(interval=60.0, prefix='')`

Starts a background daemon thread that calls `push(prefix=prefix)` immediately and then every
`interval` seconds. Exceptions raised during a push are logged and pushing continues on
subsequent intervals.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `interval` | `float` | `60.0` | Interval between pushes in seconds. |
| `prefix` | `str` | `''` | Optional prefix passed to `push()`. |

```python
from prometheus_client import CollectorRegistry, Gauge
from prometheus_client.bridge.graphite import GraphiteBridge

registry = CollectorRegistry()
g = Gauge('app_temperature_celsius', 'Current temperature', ['location'], registry=registry)
g.labels(location='server_room').set(22.5)

gb = GraphiteBridge(('graphite.your.org', 2003), registry=registry, timeout_seconds=10, tags=True)
gb.push(prefix='prod')
```
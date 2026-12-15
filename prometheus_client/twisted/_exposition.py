from twisted.internet import reactor
from twisted.web.wsgi import WSGIResource

from .. import exposition, REGISTRY
from ..registry import Collector


class MetricsResource(WSGIResource):
    """Twisted resource that serves metrics from a registry.

    This is a real ``WSGIResource`` subclass so it can be subclassed
    further, as Twisted resources are designed to be.
    """

    def __init__(self, registry: Collector = REGISTRY) -> None:
        super().__init__(
            reactor, reactor.getThreadPool(), exposition.make_wsgi_app(registry)
        )

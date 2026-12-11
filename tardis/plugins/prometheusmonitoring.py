from ..configuration.configuration import Configuration
from ..interfaces.plugin import Plugin
from ..interfaces.state import State
from ..interfaces.siteadapter import ResourceStatus
from ..utilities.attributedict import AttributeDict

import logging
from aiohttp import web
from prometheus_client import CollectorRegistry, Gauge
from prometheus_client.aiohttp import make_aiohttp_handler

logger = logging.getLogger("cobald.runtime.tardis.plugins.prometheusmonitoring")

METRICS_PATH = "/metrics"


class PrometheusMonitoring(Plugin):
    """
    The :py:class:`~.PrometheusMonitoring`
    implements an interface to monitor the state of the Drones using Prometheus.
    """

    def __init__(self):
        config = Configuration().Plugins.PrometheusMonitoring

        self._port = config.port
        self._addr = config.addr

        self._svr_started = False
        self._runner = None
        self._drones = {}

        # use a dedicated registry instead of the global default one, so that
        # the metrics of this plugin are isolated and can be created repeatedly
        self._registry = CollectorRegistry()

        self._gauges = {
            ResourceStatus.Booting: Gauge(
                "booting", "Booting drones", registry=self._registry
            ),
            ResourceStatus.Running: Gauge(
                "running", "Running drones", registry=self._registry
            ),
            ResourceStatus.Stopped: Gauge(
                "stopped", "Stopped drones", registry=self._registry
            ),
            ResourceStatus.Deleted: Gauge(
                "deleted", "Deleted drones", registry=self._registry
            ),
            ResourceStatus.Error: Gauge(
                "error", "Drones in error state", registry=self._registry
            ),
        }

    async def start(self):
        app = web.Application()
        app.router.add_get(METRICS_PATH, make_aiohttp_handler(self._registry))
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, host=self._addr, port=self._port)
        await site.start()
        logger.debug(
            f"Serving Prometheus metrics on "
            f"http://{self._addr}:{self._port}{METRICS_PATH}"
        )
        self._svr_started = True

    async def notify(self, state: State, resource_attributes: AttributeDict) -> None:
        """
        Update Prometheus metrics at every state change

        :param state: New state of the Drone
        :type state: State
        :param resource_attributes: Contains all meta-data of the Drone (created and
            updated timestamps, dns name, unique id, site_name, machine_type, etc.)
        :type resource_attributes: AttributeDict
        :return: None
        """
        if not self._svr_started:
            await self.start()

        logger.debug(f"Drone: {str(resource_attributes)} has changed state to {state}")

        if resource_attributes.drone_uuid in self._drones:
            old_status = self._drones[resource_attributes.drone_uuid]
            self._gauges[old_status].dec()

        new_status = resource_attributes.resource_status
        self._drones[resource_attributes.drone_uuid] = new_status

        self._gauges[new_status].inc()

        if new_status == ResourceStatus.Deleted:
            self._drones.pop(resource_attributes.drone_uuid, None)

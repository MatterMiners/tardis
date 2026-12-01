from cobald.daemon import service
from cobald.daemon.plugins import yaml_tag

from uvicorn.config import Config
from uvicorn.server import Server

import asyncio


@service(flavour=asyncio)
@yaml_tag(eager=True)
class RestService(object):
    def __init__(
        self,
        user_db_url: str,
        development: bool = False,
        **fast_api_args,
    ):
        if "log_config" not in fast_api_args:
            fast_api_args["log_config"] = None

        self._config = Config("tardis.rest.app.main:app", **fast_api_args)
        self._user_db_url = user_db_url
        self._development = development

    @property
    def user_db_url(self) -> str:
        return self._user_db_url

    @property
    def development(self) -> bool:
        return self._development

    async def run(self) -> None:
        server = Server(config=self._config)
        await server.serve()

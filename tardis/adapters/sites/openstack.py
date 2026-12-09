from asyncopenstackclient import AuthPassword
from asyncopenstackclient import NovaClient
from simple_rest_client.exceptions import AuthError
from simple_rest_client.exceptions import ClientError
from aiohttp import ClientConnectionError
from aiohttp import ContentTypeError
from pydantic import model_validator

from tardis.exceptions.tardisexceptions import TardisAuthError
from tardis.exceptions.tardisexceptions import TardisDroneCrashed
from tardis.exceptions.tardisexceptions import TardisError
from tardis.exceptions.tardisexceptions import TardisTimeout
from tardis.exceptions.tardisexceptions import TardisResourceStatusUpdateFailed
from tardis.interfaces.siteadapter import ResourceStatus
from tardis.interfaces.siteadapter import SiteAdapter
from tardis.interfaces.siteadapter import SiteAdapterBaseModel
from tardis.interfaces.siteadapter import HttpUrlStr
from tardis.utilities.attributedict import AttributeDict
from tardis.utilities.staticmapping import StaticMapping


from asyncio import TimeoutError
from contextlib import contextmanager
from functools import partial
from typing import Optional

import logging

logger = logging.getLogger("cobald.runtime.tardis.adapters.sites.openstack")


PASSWORD_OPTIONS = (
    "username",
    "password",
    "project_name",
    "user_domain_name",
    "project_domain_name",
)
APPLICATION_CREDENTIAL_OPTIONS = (
    "application_credential_id",
    "application_credential_secret",
)


def _all_set(configuration, options: tuple[str, ...]) -> bool:
    return all(getattr(configuration, option) is not None for option in options)


class OpenStackAdapterConfigurationModel(SiteAdapterBaseModel):
    """
    pydantic model for the input validation of the OpenStack site adapter
    configuration. Either all password options or all application credential
    options have to be set.
    """

    auth_url: HttpUrlStr
    username: Optional[str] = None
    password: Optional[str] = None
    project_name: Optional[str] = None
    user_domain_name: Optional[str] = None
    project_domain_name: Optional[str] = None
    application_credential_id: Optional[str] = None
    application_credential_secret: Optional[str] = None

    @model_validator(mode="after")
    def validate_authentication(self) -> "OpenStackAdapterConfigurationModel":
        if not (
            _all_set(self, PASSWORD_OPTIONS)
            or _all_set(self, APPLICATION_CREDENTIAL_OPTIONS)
        ):
            raise ValueError(
                "OpenStackAdapter requires either all of "
                f"{', '.join(PASSWORD_OPTIONS)} or all of "
                f"{', '.join(APPLICATION_CREDENTIAL_OPTIONS)} to be set."
            )
        return self


class OpenStackAdapter(SiteAdapter):
    _configuration_validation_model = OpenStackAdapterConfigurationModel

    def __init__(self, machine_type: str, site_name: str):
        self._machine_type = machine_type
        self._site_name = site_name

        # password authentication takes precedence, as before the validation
        if _all_set(self.configuration, PASSWORD_OPTIONS):
            used_options, ignored_options = (
                PASSWORD_OPTIONS,
                APPLICATION_CREDENTIAL_OPTIONS,
            )
        else:
            used_options, ignored_options = (
                APPLICATION_CREDENTIAL_OPTIONS,
                PASSWORD_OPTIONS,
            )

        ignored_options = [
            option
            for option in ignored_options
            if self.configuration[option] is not None
        ]
        if ignored_options:
            logger.warning(
                f"The configuration of site {self.site_name} contains options for "
                "both password and application credential authentication. "
                f"Using {', '.join(used_options)}, ignoring "
                f"{', '.join(ignored_options)}."
            )

        auth = AuthPassword(
            auth_url=self.configuration.auth_url,
            **{option: self.configuration[option] for option in used_options},
        )

        self.nova = NovaClient(session=auth)

        key_translator = StaticMapping(
            remote_resource_uuid="id", drone_uuid="name", resource_status="status"
        )

        translator_functions = StaticMapping(
            status=lambda x, translator=StaticMapping(
                BUILD=ResourceStatus.Booting,
                ACTIVE=ResourceStatus.Running,
                SHUTOFF=ResourceStatus.Stopped,
                ERROR=ResourceStatus.Error,
            ): translator[x],
        )

        self.handle_response = partial(
            self.handle_response,
            key_translator=key_translator,
            translator_functions=translator_functions,
        )

    async def deploy_resource(
        self, resource_attributes: AttributeDict
    ) -> AttributeDict:
        specs = dict(name=resource_attributes.drone_uuid)
        specs.update(self.machine_type_configuration)
        await self.nova.init_api(timeout=60)
        response = await self.nova.servers.create(server=specs)
        logger.debug(f"{self.site_name} servers create returned {response}")
        return self.handle_response(response["server"])

    async def resource_status(
        self, resource_attributes: AttributeDict
    ) -> AttributeDict:
        await self.nova.init_api(timeout=60)
        response = await self.nova.servers.get(resource_attributes.remote_resource_uuid)
        logger.debug(f"{self.site_name} servers get returned {response}")
        return self.handle_response(response["server"])

    async def stop_resource(self, resource_attributes: AttributeDict) -> None:
        await self.nova.init_api(timeout=60)
        params = {"os-stop": None}
        response = await self.nova.servers.run_action(
            resource_attributes.remote_resource_uuid, **params
        )
        logger.debug(f"{self.site_name} servers stop returned {response}")

    async def terminate_resource(self, resource_attributes: AttributeDict) -> None:
        await self.nova.init_api(timeout=60)
        response = await self.nova.servers.force_delete(
            resource_attributes.remote_resource_uuid
        )
        logger.debug(f"{self.site_name} servers terminate returned {response}")

    @contextmanager
    def handle_exceptions(self):
        try:
            yield
        except TimeoutError as te:
            raise TardisTimeout from te
        except AuthError as ae:
            raise TardisAuthError from ae
        except ContentTypeError as cte:
            logger.warning("OpenStack: content Type Error")
            raise TardisResourceStatusUpdateFailed from cte
        except ClientError as ce:
            logger.warning("REST client error")
            raise TardisDroneCrashed from ce
        except ClientConnectionError as cde:
            logger.warning("Connection reset error")
            raise TardisResourceStatusUpdateFailed from cde
        except Exception as ex:
            raise TardisError from ex

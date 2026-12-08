from asyncopenstackclient import AuthPassword
from asyncopenstackclient import NovaClient
from simple_rest_client.exceptions import AuthError
from simple_rest_client.exceptions import ClientError
from aiohttp import ClientConnectionError
from aiohttp import ContentTypeError
from pydantic import ConfigDict, model_validator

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
from typing import ClassVar, Optional

import logging

logger = logging.getLogger("cobald.runtime.tardis.adapters.sites.openstack")


class OpenStackAdapterConfigurationModel(SiteAdapterBaseModel):
    """
    pydantic model for the input validation of the OpenStack site adapter
    configuration. Either password or application credential authentication
    has to be configured, but not both. Unknown options are rejected.
    """

    auth_url: HttpUrlStr
    username: Optional[str] = None
    password: Optional[str] = None
    project_name: Optional[str] = None
    user_domain_name: Optional[str] = None
    project_domain_name: Optional[str] = None
    application_credential_id: Optional[str] = None
    application_credential_secret: Optional[str] = None

    model_config = ConfigDict(extra="forbid")

    password_options: ClassVar[tuple[str, ...]] = (
        "username",
        "password",
        "project_name",
        "user_domain_name",
        "project_domain_name",
    )
    application_credential_options: ClassVar[tuple[str, ...]] = (
        "application_credential_id",
        "application_credential_secret",
    )

    @model_validator(mode="after")
    def validate_authentication(self) -> "OpenStackAdapterConfigurationModel":
        def is_complete(options: tuple[str, ...]) -> bool:
            return all(getattr(self, option) is not None for option in options)

        def is_empty(options: tuple[str, ...]) -> bool:
            return all(getattr(self, option) is None for option in options)

        use_password = is_complete(self.password_options) and is_empty(
            self.application_credential_options
        )
        use_application_credential = is_complete(
            self.application_credential_options
        ) and is_empty(self.password_options)

        if not (use_password or use_application_credential):
            raise ValueError(
                "OpenStackAdapter requires either all of "
                f"{', '.join(self.password_options)} or all of "
                f"{', '.join(self.application_credential_options)} to be set, "
                "but not both."
            )
        return self


class OpenStackAdapter(SiteAdapter):
    _configuration_validation_model = OpenStackAdapterConfigurationModel

    def __init__(self, machine_type: str, site_name: str):
        self._machine_type = machine_type
        self._site_name = site_name

        if self.configuration.application_credential_id is None:
            auth = AuthPassword(
                auth_url=self.configuration.auth_url,
                username=self.configuration.username,
                password=self.configuration.password,
                project_name=self.configuration.project_name,
                user_domain_name=self.configuration.user_domain_name,
                project_domain_name=self.configuration.project_domain_name,
            )
        else:
            auth = AuthPassword(
                auth_url=self.configuration.auth_url,
                application_credential_id=self.configuration.application_credential_id,
                application_credential_secret=self.configuration.application_credential_secret,  # noqa B950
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

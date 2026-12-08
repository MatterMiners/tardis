from tardis.interfaces.siteadapter import SiteAdapter
from tardis.utilities.attributedict import AttributeDict

from unittest import TestCase
from unittest.mock import patch
from pydantic import ValidationError

import asyncio
import logging


class TestSiteAdapter(TestCase):
    mock_config_patcher = None

    @classmethod
    def setUpClass(cls):
        cls.mock_config_patcher = patch("tardis.interfaces.siteadapter.Configuration")
        cls.mock_config = cls.mock_config_patcher.start()

    @classmethod
    def tearDownClass(cls):
        cls.mock_config_patcher.stop()

    @patch.multiple(SiteAdapter, __abstractmethods__=set())
    def setUp(self) -> None:
        self.config = self.mock_config.return_value
        self.config.Sites = [
            AttributeDict(name="TestSite", adapter="TestSite", quota=1)
        ]
        self.config.TestSite = AttributeDict(
            MachineTypes=["TestMachineType"],
            MachineMetaData=AttributeDict(
                TestMachineType=AttributeDict(Cores=128, Memory=512, Disk=100)
            ),
            MachineTypeConfiguration=AttributeDict(
                TestMachineType=AttributeDict(test_id="abc123")
            ),
        )
        self.site_adapter = SiteAdapter()
        self.site_adapter._site_name = "TestSite"
        self.site_adapter._machine_type = "TestMachineType"

    def tearDown(self) -> None:
        SiteAdapter.refresh_configuration()

    def test_configuration(self):
        self.assertEqual(self.site_adapter.configuration, self.config.TestSite)
        self.assertIsInstance(self.site_adapter.configuration, AttributeDict)
        self.assertIsInstance(
            self.site_adapter.configuration.MachineMetaData.TestMachineType,
            AttributeDict,
        )

        # the validated configuration is cached
        self.config.TestSite.unknown_option = "abc"
        self.assertNotIn("unknown_option", self.site_adapter.configuration)

        # options unknown to the validation model are passed on with a warning
        SiteAdapter.refresh_configuration()
        self.config.TestSite.other_unknown_option = 123
        with self.assertLogs(
            logger="cobald.runtime.tardis.interfaces.site", level=logging.WARNING
        ) as logs:
            self.assertEqual(self.site_adapter.configuration.unknown_option, "abc")
        self.assertEqual(
            logs.output,
            [
                "WARNING:cobald.runtime.tardis.interfaces.site:The configuration of "
                "site TestSite contains options unknown to the SiteAdapter: "
                "other_unknown_option, unknown_option. Please check for typos."
            ],
        )

    def test_configuration_validation_hides_input(self):
        # site configurations contain secrets, validation errors must not
        # contain the input values
        self.config.TestSite.api_secret = "VerySecret"

        def assert_secret_hidden():
            SiteAdapter.refresh_configuration()
            with self.assertRaises(ValidationError) as context:
                # noinspection PyStatementEffect
                self.site_adapter.configuration
            self.assertNotIn("VerySecret", str(context.exception))
            self.assertNotIn("input_value", str(context.exception))

        # error of a single field
        machine_types = self.config.TestSite.MachineTypes
        self.config.TestSite.MachineTypes = "VerySecret"
        assert_secret_hidden()
        self.config.TestSite.MachineTypes = machine_types

        # error of the whole configuration
        self.config.TestSite.MachineTypes = machine_types + ["UnknownMachineType"]
        assert_secret_hidden()

    def test_configuration_without_unknown_options(self):
        with self.assertNoLogs(
            logger="cobald.runtime.tardis.interfaces.site", level=logging.WARNING
        ):
            # noinspection PyStatementEffect
            self.site_adapter.configuration

    def test_configuration_validation(self):
        def assert_invalid(message):
            SiteAdapter.refresh_configuration()
            with self.assertRaisesRegex(ValidationError, message):
                # noinspection PyStatementEffect
                self.site_adapter.configuration

        for config_block in (
            "MachineTypes",
            "MachineTypeConfiguration",
            "MachineMetaData",
        ):
            value = self.config.TestSite.pop(config_block)
            assert_invalid(config_block)
            self.config.TestSite[config_block] = value

        # each MachineType needs a MachineTypeConfiguration and MachineMetaData
        self.config.TestSite.MachineTypes.append("UnknownMachineType")
        assert_invalid(
            "You have to specify MachineTypeConfiguration for MachineType "
            "UnknownMachineType"
        )
        self.config.TestSite.MachineTypeConfiguration.UnknownMachineType = None
        assert_invalid(
            "You have to specify MachineMetaData for MachineType UnknownMachineType"
        )
        # an empty MachineTypeConfiguration is allowed
        self.config.TestSite.MachineMetaData.UnknownMachineType = AttributeDict(
            Cores=1, Memory=2
        )
        SiteAdapter.refresh_configuration()
        self.assertIsNone(
            self.site_adapter.configuration.MachineTypeConfiguration.UnknownMachineType
        )

        machine_meta_data = self.config.TestSite.MachineMetaData.TestMachineType
        for entry in ("Cores", "Memory"):
            value = machine_meta_data.pop(entry)
            assert_invalid(f"MachineMetaData.TestMachineType.{entry}")
            machine_meta_data[entry] = value

        # Disk and further resources are optional, but have to be numbers
        for entry, invalid_value in (
            ("Cores", 1.5),
            ("Cores", "128"),
            ("Cores", True),
            ("Memory", "512"),
            ("Disk", "100"),
            ("Foo", None),
        ):
            value = machine_meta_data.get(entry)
            machine_meta_data[entry] = invalid_value
            assert_invalid(f"MachineMetaData.TestMachineType.{entry}")
            machine_meta_data[entry] = value
        del machine_meta_data["Foo"]

        machine_meta_data.Memory = 0.5
        del machine_meta_data["Disk"]
        SiteAdapter.refresh_configuration()
        self.assertEqual(
            self.site_adapter.machine_meta_data, AttributeDict(Cores=128, Memory=0.5)
        )

    def test_deploy_resource(self):
        with self.assertRaises(NotImplementedError):
            asyncio.run(self.site_adapter.deploy_resource(dict()))

    def test_drone_environment(self):
        self.site_adapter._machine_type = "TestMachineType"

        self.assertEqual(
            AttributeDict(Cores=128, Memory=524288, Disk=104857600, Uuid="test-123"),
            self.site_adapter.drone_environment(
                drone_uuid="test-123",
                meta_data_translation_mapping=AttributeDict(
                    Cores=1,
                    Memory=1024,
                    Disk=1024 * 1024,
                ),
            ),
        )

        with (
            self.assertLogs(
                logger="cobald.runtime.tardis.utilities.utils", level=logging.CRITICAL
            ),
            self.assertRaises(KeyError),
        ):
            self.site_adapter.drone_environment(
                drone_uuid="test-123",
                meta_data_translation_mapping=AttributeDict(
                    Memory=1024,
                    Disk=1024 * 1024,
                ),
            )

    def test_drone_heartbeat_interval(self):
        self.assertEqual(self.site_adapter.drone_heartbeat_interval, 60)

        # lru_cache needs to be cleared before manipulating site configuration
        # noinspection PyUnresolvedReferences
        SiteAdapter.site_configuration.fget.cache_clear()

        self.config.Sites[0]["drone_heartbeat_interval"] = 10
        self.assertEqual(self.site_adapter.drone_heartbeat_interval, 10)

        # noinspection PyUnresolvedReferences
        SiteAdapter.site_configuration.fget.cache_clear()

        self.config.Sites[0]["drone_heartbeat_interval"] = 0
        self.assertEqual(self.site_adapter.drone_heartbeat_interval, 0)

        for invalid_value in (-1, None, 1.5):
            # noinspection PyUnresolvedReferences
            SiteAdapter.site_configuration.fget.cache_clear()

            self.config.Sites[0]["drone_heartbeat_interval"] = invalid_value
            with self.assertRaises(ValidationError):
                # noinspection PyStatementEffect
                self.site_adapter.drone_heartbeat_interval

    def test_drone_minimum_lifetime(self):
        self.assertEqual(self.site_adapter.drone_minimum_lifetime, None)

        # lru_cache needs to be cleared before manipulating site configuration
        # noinspection PyUnresolvedReferences
        SiteAdapter.site_configuration.fget.cache_clear()

        self.config.Sites[0]["drone_minimum_lifetime"] = 10
        self.assertEqual(self.site_adapter.drone_minimum_lifetime, 10)

        # noinspection PyUnresolvedReferences
        SiteAdapter.site_configuration.fget.cache_clear()

        for invalid_value in (-1, 0, 1.5):
            # noinspection PyUnresolvedReferences
            SiteAdapter.site_configuration.fget.cache_clear()

            self.config.Sites[0]["drone_minimum_lifetime"] = invalid_value
            with self.assertRaises(ValidationError):
                # noinspection PyStatementEffect
                self.site_adapter.drone_minimum_lifetime

    def test_drone_uuid(self):
        self.assertEqual(
            "testsite-test123", self.site_adapter.drone_uuid(uuid="test123")
        )

    def test_handle_exception(self):
        with self.assertRaises(NotImplementedError):
            self.site_adapter.handle_exceptions()

    def test_handle_response_matching(self):
        test_response = {"test": 123}
        test_key_translator = {"new_test": "test"}
        test_translator_functions = {"test": str}

        self.assertEqual(
            self.site_adapter.handle_response(
                test_response, test_key_translator, test_translator_functions
            ),
            AttributeDict(new_test="123"),
        )

        self.assertEqual(
            self.site_adapter.handle_response(
                test_response,
                test_key_translator,
                test_translator_functions,
                additional="test123",
            ),
            AttributeDict(new_test="123", additional="test123"),
        )

    def test_handle_response_non_matching(self):
        test_response = {"other_test": 123}
        test_key_translator = {"new_test": "test"}
        test_translator_functions = {"test": str}

        self.assertEqual(
            self.site_adapter.handle_response(
                test_response, test_key_translator, test_translator_functions
            ),
            AttributeDict(),
        )

        self.assertEqual(
            self.site_adapter.handle_response(
                test_response,
                test_key_translator,
                test_translator_functions,
                additional="test123",
            ),
            AttributeDict(additional="test123"),
        )

    def test_machine_meta_data(self):
        self.assertEqual(
            self.site_adapter.machine_meta_data,
            AttributeDict(Cores=128, Memory=512, Disk=100),
        )

        # noinspection PyUnresolvedReferences
        del self.site_adapter._machine_type

        with self.assertRaises(AttributeError):
            # noinspection PyStatementEffect
            self.site_adapter.machine_meta_data

    def test_machine_type(self):
        self.assertEqual(self.site_adapter.machine_type, "TestMachineType")

        # noinspection PyUnresolvedReferences
        del self.site_adapter._machine_type

        with self.assertRaises(AttributeError):
            # noinspection PyStatementEffect
            self.site_adapter.machine_type

    def test_machine_type_configuration(self):
        self.assertEqual(
            self.site_adapter.machine_type_configuration,
            AttributeDict(test_id="abc123"),
        )

        # noinspection PyUnresolvedReferences
        del self.site_adapter._machine_type

        with self.assertRaises(AttributeError):
            # noinspection PyStatementEffect
            self.site_adapter.machine_type_configuration

    def test_resource_status(self):
        with self.assertRaises(NotImplementedError):
            asyncio.run(self.site_adapter.resource_status(dict()))

    def test_site_configuration(self):
        self.assertEqual(
            self.site_adapter.site_configuration,
            AttributeDict(
                name="TestSite",
                adapter="TestSite",
                quota=1,
                drone_minimum_lifetime=None,
                drone_heartbeat_interval=60,
            ),
        )

        # noinspection PyUnresolvedReferences
        SiteAdapter.site_configuration.fget.cache_clear()

        # negative quotas are allowed and interpreted as infinity by the
        # pool factory
        self.config.Sites[0]["quota"] = -1

        self.assertEqual(
            self.site_adapter.site_configuration,
            AttributeDict(
                name="TestSite",
                adapter="TestSite",
                quota=-1,
                drone_minimum_lifetime=None,
                drone_heartbeat_interval=60,
            ),
        )

        # noinspection PyUnresolvedReferences
        SiteAdapter.site_configuration.fget.cache_clear()

        del self.config.Sites[0]["quota"]

        with self.assertRaises(ValidationError):
            # noinspection PyStatementEffect
            self.site_adapter.site_configuration

        # noinspection PyUnresolvedReferences
        SiteAdapter.site_configuration.fget.cache_clear()

        self.config.Sites[0]["quota"] = 1
        self.config.Sites[0]["extra"] = "Should fail!"

        with self.assertRaises(ValidationError):
            # noinspection PyStatementEffect
            self.site_adapter.site_configuration

        # noinspection PyUnresolvedReferences
        SiteAdapter.site_configuration.fget.cache_clear()

        del self.config.Sites[0]["extra"]

        for invalid_quota in (0, None, 1.5):
            # noinspection PyUnresolvedReferences
            SiteAdapter.site_configuration.fget.cache_clear()

            self.config.Sites[0]["quota"] = invalid_quota
            with self.assertRaises(ValidationError):
                # noinspection PyStatementEffect
                self.site_adapter.site_configuration

    def test_site_name(self):
        self.assertEqual(self.site_adapter.site_name, "TestSite")
        del self.site_adapter._site_name

        with self.assertRaises(AttributeError):
            # noinspection PyStatementEffect
            self.site_adapter.site_name

    def test_stop_resource(self):
        with self.assertRaises(NotImplementedError):
            asyncio.run(self.site_adapter.stop_resource(dict()))

    def test_terminate_resource(self):
        with self.assertRaises(NotImplementedError):
            asyncio.run(self.site_adapter.terminate_resource(dict()))

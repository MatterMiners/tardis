from tardis.rest.service import RestService

from unittest import TestCase
from unittest.mock import patch, AsyncMock

import asyncio


class TestRestService(TestCase):
    def setUp(self) -> None:
        self.rest_service = RestService(
            user_db_url="sqlite+aiosqlite:///file::memory:?mode=memory&cache=shared&uri=true"
        )

    @patch("tardis.rest.service.Server")
    def test_run(self, mocked_server):
        mocked_server().serve = AsyncMock()

        mocked_server.reset_mock()

        asyncio.run(self.rest_service.run())
        mocked_server.assert_called_with(config=self.rest_service._config)
        mocked_server().serve.assert_awaited_once_with()

    def test_user_db_property(self):
        self.assertEqual(
            self.rest_service.user_db_url,
            "sqlite+aiosqlite:///file::memory:?mode=memory&cache=shared&uri=true",
        )

    def test_development_property(self):
        self.assertFalse(self.rest_service.development)

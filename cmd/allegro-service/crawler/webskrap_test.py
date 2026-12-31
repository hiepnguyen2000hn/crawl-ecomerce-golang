import asyncio
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from webskrap import ErrorCode, WebSkrapError
import fetch_webskrap as backend


class WebSkrapAdapterTest(unittest.TestCase):
    def test_library_solver_enabled_with_separate_proxy_credentials(self):
        args=SimpleNamespace(headed=True,channel='chrome',profile='',timeout_seconds=60)
        config=backend.session_config(args,'http://example-user:example-pass@proxy.example:8080')
        self.assertTrue(config.solve_datadome)
        self.assertFalse(config.headless)
        self.assertEqual(config.proxy.server,'http://proxy.example:8080')
        self.assertEqual(config.proxy.username,'example-user')
        self.assertTrue(config.geoip)
        self.assertFalse(config.ignore_https_errors)

    def test_unavailable_configured_pool_never_becomes_direct(self):
        args=SimpleNamespace(proxy='',proxy_file='',proxy_api_key='test-key',fresh_proxy=True)
        with patch.object(backend,'fetch_webshare_proxies',return_value=[]):
            with self.assertRaises(ValueError):backend.choose_proxy(args)

    def test_missing_proxy_file_is_an_error(self):
        args=SimpleNamespace(proxy='',proxy_file='/nonexistent-proxy-file',proxy_api_key='',fresh_proxy=False)
        with self.assertRaises(ValueError):backend.choose_proxy(args)


class WebSkrapNavigationTest(unittest.IsolatedAsyncioTestCase):
    async def test_settle_uses_native_solver_and_checks_resulting_page(self):
        page=Mock();page.goto=AsyncMock(return_value={'status':403})
        recorder=Mock(events=[('Network.responseReceived',{'type':'Document','response':{'url':'https://allegro.pl/listing?private=value','status':200}})])
        diagnostic={'documents':[]}
        with patch.object(backend,'record_documents',return_value=recorder), \
             patch.object(backend,'settle',new=AsyncMock(return_value={'status':200,'headers':{}})) as settle, \
             patch.object(backend,'raise_for_challenge',new=AsyncMock()) as check:
            status=await backend.navigate(page,'https://allegro.pl/listing',SimpleNamespace(navigation_timeout_ms=60000),diagnostic)
        self.assertEqual(status,200)
        self.assertTrue(settle.call_args.kwargs['solve_datadome'])
        self.assertEqual(check.call_args.args[2],200)
        self.assertEqual(diagnostic['documents'][0],{'host':'allegro.pl','path':'/listing','status':200})
        recorder.stop.assert_called_once()

    async def test_library_refusal_propagates_and_recorder_is_stopped(self):
        page=Mock();page.goto=AsyncMock(return_value={'status':403})
        recorder=Mock(events=[])
        error=WebSkrapError('blocked',code=ErrorCode.BLOCKED)
        with patch.object(backend,'record_documents',return_value=recorder), \
             patch.object(backend,'settle',new=AsyncMock(side_effect=error)):
            with self.assertRaises(WebSkrapError):
                await backend.navigate(page,'https://allegro.pl/listing',SimpleNamespace(navigation_timeout_ms=60000),{'documents':[]})
        recorder.stop.assert_called_once()


if __name__=='__main__':unittest.main()

"""用模拟的 Docker 客户端覆盖进程调用、取消清理和输出边界。"""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from app.tools.base import ToolError
from app.tools.docker_sandbox import IMAGE, run_docker


def process(output: bytes, returncode=0):
    client = Mock()
    client.stdout = asyncio.StreamReader()
    client.stdout.feed_data(output)
    client.stdout.feed_eof()
    client.stdin.drain = AsyncMock()
    client.returncode = returncode
    client.wait = AsyncMock(return_value=returncode)
    client.communicate = AsyncMock()
    return client


class DockerTest(unittest.IsolatedAsyncioTestCase):
    async def test_local_only_payload_passed_by_stdin(self):
        client = process(b'{"result":3}')
        with patch("asyncio.create_subprocess_exec", return_value=client) as spawn:
            self.assertEqual(await run_docker("len(rows)", [{"x": "secret"}]), 3)
        args = spawn.await_args.args
        for option in ("--network=none", "--read-only", "--pull=never", "--cap-drop=ALL",
                       "--memory=384m", "--pids-limit=32", "--security-opt=no-new-privileges=true",
                       "--user=65534:65534", "--cpus=1", IMAGE):
            self.assertIn(option, args)
        self.assertFalse(any("secret" in arg or "len(rows)" in arg or "mount" in arg for arg in args))
        self.assertEqual(json.loads(client.stdin.write.call_args.args[0]), {"code": "len(rows)", "rows": [{"x": "secret"}]})

    async def test_no_unsafe_fallback_or_untrusted_exception(self):
        with patch("asyncio.create_subprocess_exec", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(ToolError, "未执行代码"):
                await run_docker("len(rows)", [])
        for payload in (b'{"error":"secret"}', b"secret", b'{"result":1,"extra":"secret"}'):
            with patch("asyncio.create_subprocess_exec", return_value=process(payload)):
                with self.assertRaises(ToolError) as error:
                    await run_docker("0", [])
                self.assertNotIn("secret", str(error.exception))

    async def test_cancellation_and_output_limit_remove_only_the_launched_container(self):
        for cancel in (True, False):
            client = process(b"x" * 17000, None)
            if cancel:
                client.stdin.drain.side_effect = asyncio.CancelledError
                client.communicate.side_effect = BrokenPipeError
            with patch("asyncio.create_subprocess_exec", side_effect=[client, process(b"")]) as spawn:
                with self.assertRaises(asyncio.CancelledError if cancel else ToolError):
                    await run_docker("0", [])
            client.kill.assert_called_once()
            launch, cleanup = spawn.await_args_list
            name = launch.args[launch.args.index("--name") + 1]
            self.assertRegex(name, r"^insightagent-[0-9a-f]{32}$")
            self.assertEqual(cleanup.args[-3:], ("rm", "--force", name))

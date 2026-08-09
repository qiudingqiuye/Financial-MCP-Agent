import unittest
import threading
import time

import baostock.common.context as bs_context

from src import utils


class BaostockTimeoutTests(unittest.TestCase):
    def test_login_sets_timeout_on_the_connected_socket(self):
        class FakeSocket:
            timeout = None

            def settimeout(self, value):
                self.timeout = value

        class LoginResult:
            error_code = "0"
            error_msg = "success"

        fake_socket = FakeSocket()
        original_connect = utils.bs_socket_utils.SocketUtil.connect
        original_login = utils.bs.login

        def fake_connect(_instance):
            bs_context.default_socket = fake_socket

        def fake_login():
            utils.bs_socket_utils.SocketUtil().connect()
            return LoginResult()

        try:
            utils.bs_socket_utils.SocketUtil.connect = fake_connect
            utils.bs.login = fake_login

            result = utils._login_with_socket_timeout()

            self.assertEqual(result.error_code, "0")
            self.assertEqual(fake_socket.timeout, utils.BAOSTOCK_SOCKET_TIMEOUT_SECONDS)
            self.assertIs(utils.bs_socket_utils.SocketUtil.connect, fake_connect)
        finally:
            utils.bs_socket_utils.SocketUtil.connect = original_connect
            utils.bs.login = original_login
            if hasattr(bs_context, "default_socket"):
                del bs_context.default_socket

    def test_send_timeout_closes_the_stalled_socket(self):
        released = threading.Event()

        class FakeSocket:
            closed = False

            def shutdown(self, _how):
                released.set()

            def close(self):
                self.closed = True
                released.set()

        fake_socket = FakeSocket()
        original_timeout = utils.BAOSTOCK_SOCKET_TIMEOUT_SECONDS
        bs_context.default_socket = fake_socket

        def stalled_send(_message):
            released.wait(1)
            return "late response"

        try:
            utils.BAOSTOCK_SOCKET_TIMEOUT_SECONDS = 0.01
            started = time.monotonic()

            result = utils._run_baostock_send_with_timeout(stalled_send, "request")

            self.assertIsNone(result)
            self.assertLess(time.monotonic() - started, 0.5)
            self.assertTrue(fake_socket.closed)
        finally:
            utils.BAOSTOCK_SOCKET_TIMEOUT_SECONDS = original_timeout
            if hasattr(bs_context, "default_socket"):
                del bs_context.default_socket


if __name__ == "__main__":
    unittest.main()

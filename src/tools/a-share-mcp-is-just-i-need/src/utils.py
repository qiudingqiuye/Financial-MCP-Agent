# Utility functions, including the Baostock login context manager and logging setup
import baostock as bs
import os
import sys
import logging
import socket
import threading
from contextlib import contextmanager
import baostock.common.contants as bs_constants
import baostock.common.context as bs_context
import baostock.util.socketutil as bs_socket_utils
from .data_source_interface import LoginError

# --- Logging Setup ---
def setup_logging(level=logging.INFO):
    """Configures basic logging for the application."""
    logging.basicConfig(
        level=level,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )
    # Optionally silence logs from dependencies if they are too verbose
    # logging.getLogger("mcp").setLevel(logging.WARNING)

# Get a logger instance for this module (optional, but good practice)
logger = logging.getLogger(__name__)

BAOSTOCK_SOCKET_TIMEOUT_SECONDS = float(os.getenv("BAOSTOCK_SOCKET_TIMEOUT_SECONDS", "8"))
BAOSTOCK_SERVER_IP = os.getenv("BAOSTOCK_SERVER_IP", "114.94.20.73")
_BAOSTOCK_CONTEXT_LOCK = threading.RLock()


def _login_with_socket_timeout():
    """Apply the configured timeout to Baostock's actual connected socket."""
    original_connect = bs_socket_utils.SocketUtil.connect

    def connect_with_timeout(instance):
        original_connect(instance)
        active_socket = getattr(bs_context, "default_socket", None)
        if active_socket is not None:
            active_socket.settimeout(BAOSTOCK_SOCKET_TIMEOUT_SECONDS)

    bs_socket_utils.SocketUtil.connect = connect_with_timeout
    try:
        return bs.login()
    finally:
        bs_socket_utils.SocketUtil.connect = original_connect


def _run_baostock_send_with_timeout(original_send, message):
    """Bound one Baostock request by a total deadline, not just socket idle time."""
    completed = threading.Event()
    outcome = {}

    def invoke():
        try:
            outcome["result"] = original_send(message)
        except BaseException as exc:
            outcome["error"] = exc
        finally:
            completed.set()

    worker = threading.Thread(target=invoke, daemon=True)
    worker.start()
    if not completed.wait(BAOSTOCK_SOCKET_TIMEOUT_SECONDS):
        active_socket = getattr(bs_context, "default_socket", None)
        if active_socket is not None:
            try:
                active_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                active_socket.close()
            except OSError:
                pass
        logger.warning(
            "Baostock request exceeded %.1f seconds; closed the stalled socket.",
            BAOSTOCK_SOCKET_TIMEOUT_SECONDS,
        )
        return None

    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("result")

# --- Baostock Context Manager ---
@contextmanager
def baostock_login_context():
    """Context manager to handle Baostock login and logout, suppressing stdout messages."""
    _BAOSTOCK_CONTEXT_LOCK.acquire()
    previous_timeout = socket.getdefaulttimeout()
    previous_server_ip = bs_constants.BAOSTOCK_SERVER_IP
    original_send = bs_socket_utils.send_msg
    socket.setdefaulttimeout(BAOSTOCK_SOCKET_TIMEOUT_SECONDS)
    bs_constants.BAOSTOCK_SERVER_IP = BAOSTOCK_SERVER_IP
    bs_socket_utils.send_msg = lambda message: _run_baostock_send_with_timeout(
        original_send, message
    )
    try:
        # Redirect stdout to suppress login/logout messages
        original_stdout_fd = sys.stdout.fileno()
        saved_stdout_fd = os.dup(original_stdout_fd)
        devnull_fd = os.open(os.devnull, os.O_WRONLY)

        os.dup2(devnull_fd, original_stdout_fd)
        os.close(devnull_fd)
        try:
            logger.debug("Attempting Baostock login...")
            lg = _login_with_socket_timeout()
            logger.debug(f"Login result: code={lg.error_code}, msg={lg.error_msg}")
        finally:
            # Restore stdout even when Baostock login raises or times out.
            os.dup2(saved_stdout_fd, original_stdout_fd)
            os.close(saved_stdout_fd)

        if lg.error_code != '0':
            # Log error before raising
            logger.error(f"Baostock login failed: {lg.error_msg}")
            raise LoginError(f"Baostock login failed: {lg.error_msg}")

        logger.info("Baostock login successful.")
        try:
            yield  # API calls happen here
        finally:
            # Redirect stdout again for logout
            original_stdout_fd = sys.stdout.fileno()
            saved_stdout_fd = os.dup(original_stdout_fd)
            devnull_fd = os.open(os.devnull, os.O_WRONLY)

            os.dup2(devnull_fd, original_stdout_fd)
            os.close(devnull_fd)
            try:
                logger.debug("Attempting Baostock logout...")
                bs.logout()
                logger.debug("Logout completed.")
            finally:
                # Restore stdout
                os.dup2(saved_stdout_fd, original_stdout_fd)
                os.close(saved_stdout_fd)
                logger.info("Baostock logout successful.")
    finally:
        bs_socket_utils.send_msg = original_send
        bs_constants.BAOSTOCK_SERVER_IP = previous_server_ip
        socket.setdefaulttimeout(previous_timeout)
        _BAOSTOCK_CONTEXT_LOCK.release()

# You can add other utility functions or classes here if needed

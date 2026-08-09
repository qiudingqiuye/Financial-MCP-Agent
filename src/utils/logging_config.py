import logging
import os
from typing import Optional


SUCCESS_ICON = "[OK]"
ERROR_ICON = "[ERROR]"
WAIT_ICON = "[...]"


def setup_logger(name: str, log_dir: Optional[str] = None) -> logging.Logger:
    """Create a console logger and, when possible, a file logger."""
    logging.getLogger().setLevel(logging.DEBUG)

    for noisy_logger in (
        "transformers",
        "accelerate",
        "torch",
        "huggingface_hub",
        "requests",
        "urllib3",
        "langchain",
        "langgraph",
        "openai",
    ):
        logging.getLogger(noisy_logger).setLevel(logging.WARNING)

    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    if logger.handlers:
        return logger

    formatter = logging.Formatter(
        "%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    if log_dir is None:
        log_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "logs",
        )

    try:
        os.makedirs(log_dir, exist_ok=True)
        log_file = os.path.join(log_dir, f"{name}.log")
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except OSError as exc:
        logger.warning("File logging disabled for %s: %s", name, exc)

    return logger

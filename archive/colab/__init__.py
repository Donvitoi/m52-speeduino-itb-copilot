"""Zero Trust Colab offload bridge over Tailscale WireGuard + Bearer Auth."""

from .offload_client import (
    ChatResult,
    ColabConfig,
    ColabOffloadClient,
    load_colab_config,
    mask_secret,
)

__all__ = [
    "ChatResult",
    "ColabConfig",
    "ColabOffloadClient",
    "load_colab_config",
    "mask_secret",
]

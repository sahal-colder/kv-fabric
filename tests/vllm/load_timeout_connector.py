"""Integration-test fault injection: expire loads without breaking publication."""
from kvfabric_vllm.connector import KVFabricConnector


class LoadTimeoutConnector(KVFabricConnector):
    def __init__(self, *args, **kwargs):
        # Open the real Worker with its normal RPC/publication timeout first.
        super().__init__(*args, **kwargs)
        self._load_ms = 1

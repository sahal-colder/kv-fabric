"""Live shared KV cache client. No local SSD ownership or restart snapshots."""
import ctypes as C
import json
import os
import time


class SharedStore:
    LOOKUP, PUT, GET = 64, 65, 66

    def __init__(self, lib, spec, options):
        self.lib = lib
        self.endpoint = options["endpoint"].encode()
        self.timeout = int(options.get("timeout_ms", 1000))
        if not 1 <= self.timeout <= 30000:
            raise ValueError("shared_store.timeout_ms must be 1..30000")
        self.client = (C.c_ubyte * 16).from_buffer_copy(os.urandom(16))
        self.space = (C.c_ubyte * 32)()
        self.bytes = spec.layers * spec.layer_bytes
        if self.bytes % 4096 or not 0 < self.bytes <= 1024 * 1024:
            raise ValueError("shared KV pages must be 4 KiB aligned and at most 1 MiB")
        lib.kvf_vllm_namespace.argtypes = [C.c_void_p, C.c_void_p]
        lib.kvf_vllm_namespace.restype = C.c_int
        if lib.kvf_vllm_namespace(C.byref(spec), self.space):
            raise ValueError("invalid shared KV namespace")
        lib.kvf_cache_call.argtypes = [C.c_char_p, C.c_int, C.c_void_p, C.c_void_p,
            C.c_uint32, C.c_void_p, C.c_size_t, C.c_uint32, C.c_void_p, C.POINTER(C.c_size_t)]
        lib.kvf_cache_call.restype = C.c_int
        lib.kvf_cache_stats.argtypes = [C.c_char_p, C.c_uint32, C.c_void_p, C.c_size_t,
                                       C.POINTER(C.c_size_t)]
        lib.kvf_cache_stats.restype = C.c_int

        self.context = C.c_void_p()
        mode = options.get("transport", "reuse")
        flags = {"oneshot": 0, "connection": 1, "buffers": 2, "reuse": 3}.get(mode)
        if flags is None:
            raise ValueError("shared_store.transport must be oneshot, connection, buffers or reuse")
        network = options.get("network", "tcp")
        if network not in ("tcp", "rdma"):
            raise ValueError("shared_store.network must be tcp or rdma")
        self.network = network
        if network == "rdma" and not hasattr(lib, "kvf_cache_client_create_transport"):
            raise ValueError("this library lacks shared-cache RDMA support")
        if hasattr(lib, "kvf_cache_client_create"):
            lib.kvf_cache_client_create.argtypes = [C.c_char_p, C.c_uint, C.c_uint, C.POINTER(C.c_void_p)]
            lib.kvf_cache_client_create.restype = C.c_int
            lib.kvf_cache_client_call.argtypes = [C.c_void_p] + lib.kvf_cache_call.argtypes[1:]
            lib.kvf_cache_client_call.restype = C.c_int
            lib.kvf_cache_client_destroy.argtypes = [C.c_void_p]
            lib.kvf_cache_client_destroy.restype = None
            lib.kvf_cache_client_stats.argtypes = [C.c_void_p, C.c_void_p, C.c_size_t, C.POINTER(C.c_size_t)]
            lib.kvf_cache_client_stats.restype = C.c_int
            if network == "rdma":
                create = lib.kvf_cache_client_create_transport
                create.argtypes = [C.c_char_p, C.c_uint, C.c_uint, C.c_int, C.POINTER(C.c_void_p)]
                create.restype = C.c_int
                lib.kvf_cache_stats_transport.argtypes = [C.c_char_p, C.c_int] + lib.kvf_cache_stats.argtypes[1:]
                lib.kvf_cache_stats_transport.restype = C.c_int
                status = create(self.endpoint, flags, 4, 1, C.byref(self.context))
            else:
                status = lib.kvf_cache_client_create(self.endpoint, flags, 4, C.byref(self.context))
            if status:
                raise ValueError(f"invalid or unavailable shared cache transport/endpoint (status {status})")
        elif mode != "oneshot":
            # Old frozen binaries are retained for the measured baseline.
            raise ValueError("this library requires shared_store.transport=oneshot")

    def close(self):
        if self.context:
            self.lib.kvf_cache_client_destroy(self.context)
            self.context = C.c_void_p()

    def client_stats(self):
        if not self.context:
            return None
        data, size = C.create_string_buffer(4096), C.c_size_t()
        if self.lib.kvf_cache_client_stats(self.context, data, len(data), C.byref(size)):
            raise RuntimeError("shared client stats failed")
        return json.loads(data.raw[:size.value])

    def _call(self, *args):
        if self.context:
            return self.lib.kvf_cache_client_call(self.context, *args)
        return self.lib.kvf_cache_call(self.endpoint, *args)

    def stats(self):
        data = C.create_string_buffer(8192)
        size = C.c_size_t()
        if self.network == "rdma":
            status = self.lib.kvf_cache_stats_transport(self.endpoint, 1, self.timeout, data, len(data), C.byref(size))
        else:
            status = self.lib.kvf_cache_stats(self.endpoint, self.timeout, data, len(data), C.byref(size))
        if status == 1:
            raise ValueError("shared_store.endpoint must be an IPv4 address and port")
        if status:
            raise OSError(f"shared KV service status {status}")
        return json.loads(data.raw[:size.value])

    def lookup(self, hashes, first, pages, timeout_ms):
        deadline, matched = time.monotonic() + timeout_ms / 1000, 0
        while matched < pages:
            timeout = max(0, int((deadline-time.monotonic())*1000))
            if not timeout:
                break
            found = C.c_size_t()
            count = min(64, pages-matched)
            status = self._call(self.LOOKUP, self.client, self.space,
                self.bytes, C.byref(hashes, (first+matched+1)*32), count, timeout, None, C.byref(found))
            if status:
                break
            matched += found.value
            if found.value < count:
                break
        return matched

    def transfer(self, hashes, first, pages, pointer, timeout_ms):
        return self._call(self.PUT if timeout_ms is None else self.GET,
            self.client, self.space, self.bytes, C.byref(hashes, (first+1)*32), pages,
            self.timeout if timeout_ms is None else timeout_ms, pointer, None)

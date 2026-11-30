"""Framed TCP serving against the real Nano-VLLM engine and KV-Fabric directory."""

import argparse
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import tempfile
import threading
import time

from test_remote_inference import Child, PAGE, Proxy, SOURCE, TARGET, exact, fixtures

PROMPT, DELTA, DONE, ERROR = range(1, 5)
ACQUIRE_BATCH = 16
ENV = dict(os.environ, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", LC_ALL="C")


def packet(kind, payload=b""):
    return struct.pack("!IB", len(payload) + 1, kind) + payload


def connect(server):
    ip, port = server.endpoint.split(":")
    return socket.create_connection((ip, int(port)), timeout=5)


def result(sock):
    pieces = []
    while True:
        length, kind = struct.unpack("!IB", exact(sock, 5))
        assert 1 <= length <= 65536
        payload = exact(sock, length - 1)
        if kind == DELTA:
            assert payload
            pieces.append(payload)
            continue
        assert kind in (DONE, ERROR), kind
        assert sock.recv(1) == b""
        return kind, payload, pieces


def request(server, prompt):
    with connect(server) as sock:
        sock.sendall(packet(PROMPT, prompt.encode()))
        kind, payload, pieces = result(sock)
    assert kind == DONE and not payload, (kind, payload)
    return b"".join(pieces)


def eventually(predicate):
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition did not become true")


def trace(server):
    return os.pread(server.errors.fileno(), 65536, 0).decode(errors="replace")


def local(base, backend):
    baseline = subprocess.check_output([*base, "-i", TARGET], env=ENV, timeout=10, stderr=subprocess.DEVNULL)
    assert baseline.startswith(TARGET.encode()) and baseline.endswith(b"\n")
    expected = baseline[len(TARGET):-1]
    serving = [*base, "--tcp-listen", "127.0.0.1:0", "--tcp-backend", backend]
    with Child(serving, directory=True, env=ENV) as server, connect(server) as fragmented:
        assert f"tcp_backend={backend}\n" in trace(server)
        frame = packet(PROMPT, TARGET.encode())
        fragmented.sendall(frame[:2])
        with connect(server) as unrelated:
            unrelated.sendall(packet(DELTA))
            kind, error, pieces = result(unrelated)
            assert kind == ERROR and b"PROMPT" in error and not pieces
        fragmented.sendall(frame[2:7])
        fragmented.sendall(frame[7:])
        kind, payload, pieces = result(fragmented)
        assert kind == DONE and not payload and len(pieces) > 1
        generated = b"".join(pieces)
        # The CLI also renders the prompt and filters terminal control bytes.
        visible = bytes(c for c in generated if (c >= 32 and c != 127) or c in (9, 10))
        assert visible == expected, (visible, expected)

        assert request(server, TARGET) == generated
        cold, warm = re.findall(r"tcp_request=done reused=(\d+) prefilled=(\d+)", trace(server))
        assert int(cold[0]) == 0 and int(warm[0]) > 0
        assert int(warm[0]) + int(warm[1]) == int(cold[1]), trace(server)
        with connect(server) as too_long:
            too_long.sendall(packet(PROMPT, b"x" * 210))
            kind, error, pieces = result(too_long)
            assert kind == ERROR and b"context" in error and not pieces
        with connect(server) as incomplete:
            incomplete.sendall(frame[:7])
            assert request(server, TARGET) == generated
            server.process.terminate()
            assert incomplete.recv(1) == b""
            assert server.process.wait(timeout=5) == 0
        return generated, int(cold[1])


class PauseFirstAcquire(Proxy):
    def __init__(self, target):
        super().__init__(target)
        self.arrived = threading.Event()
        self.release = threading.Event()
        self.opcodes = []

    def fault(self, opcode):
        self.opcodes.append(opcode)
        if opcode == ACQUIRE_BATCH and not self.arrived.is_set():
            self.arrived.set()
            self.release.wait(timeout=12)
        return "pass"


def remote(base, args, expected, cold_prefill):
    serving = [*base, "--tcp-listen", "127.0.0.1:0", "--tcp-backend", args.backend,
               "--remote-kv", "--kv-prefetch-timeout", "8000"]
    with Child([args.directory, "--listen", "127.0.0.1:0"], directory=True, env=ENV) as directory:
        control = [args.control, "--control", directory.endpoint]
        target = int(directory.endpoint.rsplit(":", 1)[1])
        with Child([*serving, "--kv-control-endpoint", directory.endpoint, "--kv-worker-name", "tcp-publisher"],
                   directory=True, env=ENV) as producer:
            request(producer, SOURCE)
            eventually(lambda: b" pages=5 " in subprocess.check_output([*control, "stats"], timeout=2))
            with PauseFirstAcquire(target) as proxy:
                command = [*serving, "--kv-control-endpoint", proxy.endpoint, "--kv-worker-name", "tcp-consumer"]
                with Child(command, directory=True, env=ENV) as consumer, connect(consumer) as queued:
                    try:
                        with connect(consumer) as cancelled:
                            cancelled.sendall(packet(PROMPT, TARGET.encode()))
                            assert proxy.arrived.wait(4), (proxy.opcodes, trace(consumer))
                            queued.sendall(packet(PROMPT, TARGET.encode()))
                            with connect(consumer) as invalid:
                                invalid.sendall(packet(DELTA))
                                assert result(invalid)[0] == ERROR
                        eventually(lambda: "tcp_request=cancelled" in trace(consumer))
                    finally:
                        proxy.release.set()
                    kind, payload, pieces = result(queued)
                    assert kind == DONE and not payload and b"".join(pieces) == expected
                    metrics = trace(consumer)
                    match = re.search(r"tcp_request=done reused=0 prefilled=(\d+) remote_prefill_skipped_tokens=(\d+)", metrics)
                    assert match, metrics
                    prefilled, reused = map(int, match.groups())
                    assert reused == 20 and prefilled + reused == cold_prefill, metrics


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cli", action="append", required=True)
    parser.add_argument("--directory", required=True)
    parser.add_argument("--control", required=True)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--backend", choices=("reactor", "proactor", "ntyco"), default="reactor")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="nano-tcp-") as work:
        model, tokenizer = fixtures(Path(work))
        for binary in args.cli:
            base = [binary, model, "-z", tokenizer, "--device", args.device, "-n", "8", "-t", "0", "--ignore-eos",
                    "--block-size", str(PAGE), "--trace"]
            try:
                expected, cold_prefill = local(base, args.backend)
            except RuntimeError as exc:
                unavailable = ("Operation not permitted", "Function not implemented", "Operation not supported")
                if args.backend == "proactor" and any(f"\nproactor: {error}\n" in str(exc) for error in unavailable):
                    print(exc)
                    raise SystemExit(77) from None
                raise
            remote(base, args, expected, cold_prefill)
            print(f"{Path(binary).name}/{args.backend}: framing, streaming, local and remote KV reuse, cancellation passed")


if __name__ == "__main__":
    main()

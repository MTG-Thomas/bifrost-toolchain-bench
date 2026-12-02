#!/usr/bin/env python3
"""Editor (language server) benchmark: TypeScript 5.9 tsserver vs TypeScript 7 LSP.

For one client file, measures what a developer waits for in the editor:
  * open: time from opening the file in a fresh server to its semantic
    diagnostics (includes loading the whole project).
  * edit: time from a one-line edit to refreshed semantic diagnostics.
  * peak RSS of the server process (VmHWM).

TS 5.9 is driven through tsserver's own protocol (what VS Code uses today);
TS 7 through LSP (`tsc --lsp --stdio`), pulling diagnostics with
textDocument/diagnostic.

Usage:
  editor_bench.py --client DIR --ts7 PATH --out results.jsonl [--reps N] [--file REL]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

EDIT = "\n// editor bench edit\n"


def read_message(stream) -> dict | None:
    header = b""
    while not header.endswith(b"\r\n\r\n"):
        chunk = stream.read(1)
        if not chunk:
            return None
        header += chunk
    length = next(int(line.split(b":")[1]) for line in header.split(b"\r\n")
                  if line.lower().startswith(b"content-length"))
    body = b""
    while len(body) < length:
        body += stream.read(length - len(body))
    return json.loads(body)


def vm_status(pid: int) -> dict:
    out = {}
    try:
        for line in open(f"/proc/{pid}/status"):
            if line.startswith(("VmHWM", "VmRSS")):
                key, value = line.split(":")
                out[key] = round(int(value.split()[0]) / 1024, 1)
    except OSError:
        pass
    return out


def tsserver(client: str, rel: str) -> dict:
    path = os.path.join(client, rel)
    text = open(path).read()
    proc = subprocess.Popen(["node", os.path.join(client, "node_modules/typescript/lib/tsserver.js"),
                             "--disableAutomaticTypingAcquisition"], cwd=client,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    seq = 0

    def send(command: str, arguments: dict) -> int:
        nonlocal seq
        seq += 1
        proc.stdin.write((json.dumps({"seq": seq, "type": "request", "command": command,
                                      "arguments": arguments}) + "\n").encode())
        proc.stdin.flush()
        return seq

    def wait_semantic(timeout: float) -> float | None:
        start = time.perf_counter()
        while time.perf_counter() - start < timeout:
            msg = read_message(proc.stdout)
            if msg is None:
                return None
            if msg.get("type") == "event" and msg.get("event") == "semanticDiag" \
                    and os.path.samefile(msg["body"]["file"], path):
                return time.perf_counter()
        return None

    t0 = time.perf_counter()
    send("open", {"file": path, "projectRootPath": client})
    send("geterr", {"files": [path], "delay": 0})
    t_open = wait_semantic(600)
    lines = text.split("\n")
    t1 = time.perf_counter()
    send("change", {"file": path, "line": len(lines), "offset": len(lines[-1]) + 1,
                    "endLine": len(lines), "endOffset": len(lines[-1]) + 1, "insertString": EDIT})
    send("geterr", {"files": [path], "delay": 0})
    t_edit = wait_semantic(300)
    mem = vm_status(proc.pid)
    proc.kill()
    proc.wait()
    return {"open_s": None if t_open is None else round(t_open - t0, 3),
            "edit_s": None if t_edit is None else round(t_edit - t1, 3), **mem}


def ts7_lsp(client: str, rel: str, ts7: str) -> dict:
    path = os.path.join(client, rel)
    uri = "file://" + path
    text = open(path).read()
    proc = subprocess.Popen([ts7, "--lsp", "--stdio"], cwd=client, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def write(obj: dict) -> None:
        body = json.dumps(obj).encode()
        proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        proc.stdin.flush()

    def wait_response(request_id: int, timeout: float) -> tuple[float | None, dict | None]:
        start = time.perf_counter()
        while time.perf_counter() - start < timeout:
            msg = read_message(proc.stdout)
            if msg is None:
                return None, None
            if "method" in msg and "id" in msg:  # server -> client request
                items = msg.get("params", {}).get("items", [])
                result = [None] * len(items) if msg["method"] == "workspace/configuration" else None
                write({"jsonrpc": "2.0", "id": msg["id"], "result": result})
            elif msg.get("id") == request_id:
                return time.perf_counter(), msg
        return None, None

    root = "file://" + client
    write({"jsonrpc": "2.0", "id": 1, "method": "initialize",
           "params": {"processId": os.getpid(), "rootUri": root,
                      "workspaceFolders": [{"uri": root, "name": "client"}],
                      "capabilities": {"textDocument": {"diagnostic": {}, "publishDiagnostics": {},
                                                        "synchronization": {}}}}})
    t0 = time.perf_counter()
    wait_response(1, 120)
    write({"jsonrpc": "2.0", "method": "initialized", "params": {}})
    write({"jsonrpc": "2.0", "method": "textDocument/didOpen",
           "params": {"textDocument": {"uri": uri, "languageId": "typescriptreact", "version": 1, "text": text}}})
    write({"jsonrpc": "2.0", "id": 2, "method": "textDocument/diagnostic", "params": {"textDocument": {"uri": uri}}})
    t_open, first = wait_response(2, 600)
    t1 = time.perf_counter()
    write({"jsonrpc": "2.0", "method": "textDocument/didChange",
           "params": {"textDocument": {"uri": uri, "version": 2}, "contentChanges": [{"text": text + EDIT}]}})
    write({"jsonrpc": "2.0", "id": 3, "method": "textDocument/diagnostic", "params": {"textDocument": {"uri": uri}}})
    t_edit, second = wait_response(3, 300)
    mem = vm_status(proc.pid)
    proc.kill()
    proc.wait()
    ok = bool(first and "result" in first and second and "result" in second)
    return {"open_s": None if t_open is None else round(t_open - t0, 3),
            "edit_s": None if t_edit is None else round(t_edit - t1, 3), "responses_ok": ok, **mem}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--client", required=True)
    parser.add_argument("--ts7", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--file", default="src/pages/ROIReports.tsx")
    args = parser.parse_args()
    client = os.path.abspath(args.client)
    failures = 0
    with open(args.out, "a", buffering=1) as sink:
        for rep in range(1, args.reps + 1):
            order = ["ts7.0", "ts5.9"] if rep % 2 == 0 else ["ts5.9", "ts7.0"]
            for tool in order:
                load = float(open("/proc/loadavg").read().split()[0])
                result = tsserver(client, args.file) if tool == "ts5.9" else ts7_lsp(client, args.file, os.path.abspath(args.ts7))
                valid = result.get("open_s") is not None and result.get("edit_s") is not None \
                    and result.get("responses_ok", True)
                failures += not valid
                rec = {"scenario": "editor", "tool": tool, "rep": rep, "file": args.file,
                       "load1_before": load, "valid": valid, **result}
                sink.write(json.dumps(rec) + "\n")
                print(json.dumps(rec), flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

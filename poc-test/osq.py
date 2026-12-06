#!/usr/bin/env python3
"""Tiny HTTPS/basic-auth helper for the QUERY_COMPLETED POC node (nodeD, :9220).

Used by the setup and case-runner scripts. Ignores the demo self-signed cert.
"""
import json
import os
import ssl
import urllib.request
import urllib.error

# POC admin password: required, no default. Export before running the harness.
ADMIN_PW = os.environ.get("POC_ADMIN_PASSWORD")
if not ADMIN_PW:
    raise SystemExit("set POC_ADMIN_PASSWORD (POC admin password; no default)")

BASE = "https://127.0.0.1:9220"
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE


def req(method, path, body=None, user="admin", pw=ADMIN_PW, headers=None, timeout=120):
    url = BASE + path
    data = None
    if body is not None:
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
    r = urllib.request.Request(url, data=data, method=method)
    r.add_header("Content-Type", "application/json")
    auth = __import__("base64").b64encode(f"{user}:{pw}".encode()).decode()
    r.add_header("Authorization", "Basic " + auth)
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, context=CTX, timeout=timeout) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except Exception as e:
        return -1, str(e)


def ppl(query, user="admin", pw=ADMIN_PW, wlm_group=None, fmt="jdbc", timeout=120):
    headers = {}
    if wlm_group:
        headers["workloadGroupId"] = wlm_group
    return req("POST", f"/_plugins/_ppl?format={fmt}", {"query": query},
               user=user, pw=pw, headers=headers, timeout=timeout)


if __name__ == "__main__":
    import sys
    print(req("GET", "/_cluster/health"))

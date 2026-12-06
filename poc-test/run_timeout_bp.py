#!/usr/bin/env python3
"""Re-run timeout cleanly (idle node) and attempt backpressure. Updates /tmp/poc_cases.json."""
import json
import os
import time
import uuid
from osq import req, ppl

NODELOG = "/home/jiallian/workplace/wlm-audit-build/nodeD-boot.log"
HEAVY = "source=heavy | join left=a right=b ON a.grp=b.grp heavy | sort a.val | head 5"


def log_offset():
    return os.path.getsize(NODELOG) if os.path.exists(NODELOG) else 0


def emitter_lines_since(offset):
    out = []
    with open(NODELOG, "rb") as f:
        f.seek(offset)
        for ln in f.read().decode(errors="replace").splitlines():
            if "QueryCompletedAuditEmitter" in ln and "QUERY_COMPLETED:" in ln:
                out.append(ln.split("] ", 2)[-1])
    return out


def find_records(rid, tries=25, sleep=1.0):
    for _ in range(tries):
        st, resp = req("POST", "/security-auditlog*/_search?size=20",
                       {"query": {"match": {"audit_request_id": rid}}, "sort": [{"@timestamp": "asc"}]})
        try:
            hits = [h["_source"] for h in json.loads(resp)["hits"]["hits"]]
        except Exception:
            hits = []
        qc = [h for h in hits if h.get("audit_category") == "QUERY_COMPLETED"]
        arrival = [h for h in hits if h.get("audit_category") == "AUTHENTICATED"]
        if qc:
            return qc, bool(arrival), bool(arrival and qc[0].get("audit_request_id") == rid)
        time.sleep(sleep)
    return [], False, False


def post_ppl(query, rid, timeout=120):
    return req("POST", "/_plugins/_ppl?format=jdbc", {"query": query},
               headers={"X-Request-Id": rid}, timeout=timeout)


def rec(name, http, resp, rid, off, note):
    qc, arrival, ids_match = find_records(rid)
    r = {"case": name, "query": HEAVY, "http_status": http, "response_snippet": (resp or "")[:300],
         "query_completed_count": len(qc), "arrival_record_present": arrival,
         "audit_request_id": rid, "ids_match_arrival": ids_match,
         "record": qc[0] if qc else None, "emitter_log": emitter_lines_since(off), "note": note}
    print(f"[{name}] HTTP {http} qc={len(qc)} ids_match={ids_match} "
          f"fd={qc[0].get('audit_request_failure_details') if qc else None}")
    return r


def main():
    out = []
    # timeout, idle
    req("PUT", "/_cluster/settings", {"transient": {"plugins.ppl.query.timeout": "1s"}})
    time.sleep(1)
    rid = "poctmo" + uuid.uuid4().hex[:14]
    off = log_offset()
    st, resp = post_ppl(HEAVY, rid)
    out.append(rec("timeout", st, resp, rid, off, "plugins.ppl.query.timeout=1s, idle node"))
    req("PUT", "/_cluster/settings", {"transient": {"plugins.ppl.query.timeout": "300s"}})

    # backpressure attempt: enforce search backpressure with low thresholds, run heavy
    req("PUT", "/_cluster/settings", {"transient": {
        "search_backpressure.mode": "enforced",
        "search_backpressure.search_task.cpu_time_millis_threshold": 1,
        "search_backpressure.search_shard_task.cpu_time_millis_threshold": 1,
        "search_backpressure.search_task.total_heap_bytes_threshold": "1b",
        "search_backpressure.search_shard_task.total_heap_bytes_threshold": "1b",
    }})
    time.sleep(1)
    rid = "pocbp" + uuid.uuid4().hex[:14]
    off = log_offset()
    st, resp = post_ppl(HEAVY, rid, timeout=60)
    bp = rec("backpressure", st, resp, rid, off, "search_backpressure enforced, low thresholds")
    out.append(bp)
    req("PUT", "/_cluster/settings", {"transient": {"search_backpressure.mode": "monitor_only"}})

    # merge, replacing any prior timeout entry
    path = "/tmp/poc_cases.json"
    existing = json.load(open(path)) if os.path.exists(path) else []
    existing = [c for c in existing if c["case"] not in ("timeout", "backpressure")]
    existing.extend(out)
    json.dump(existing, open(path, "w"), indent=2)
    print("updated", path)


if __name__ == "__main__":
    main()

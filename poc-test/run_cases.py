#!/usr/bin/env python3
"""Runs the QUERY_COMPLETED POC cases on nodeD and collects, per case:
HTTP status, the QUERY_COMPLETED record count and JSON, whether the arrival
(AUTHENTICATED) record shares audit_request_id, and the emitter's classification
signal from the node log. Writes /tmp/poc_cases.json."""
import json
import time
import threading
import uuid
import sys
from osq import req, ppl

NODELOG = "/home/jiallian/workplace/wlm-audit-build/nodeD-boot.log"
WLM_GROUP = None  # filled from the workload group lookup
RESULTS = []


def log_offset():
    try:
        return __import__("os").path.getsize(NODELOG)
    except OSError:
        return 0


def emitter_lines_since(offset):
    out = []
    try:
        with open(NODELOG, "rb") as f:
            f.seek(offset)
            for ln in f.read().decode(errors="replace").splitlines():
                if "QueryCompletedAuditEmitter" in ln and "QUERY_COMPLETED:" in ln:
                    out.append(ln.split("] ", 2)[-1])
    except OSError:
        pass
    return out


def find_records(rid, tries=12, sleep=1.0):
    """Return (query_completed_records, arrival_present, ids_match)."""
    for _ in range(tries):
        st, resp = req("POST", "/security-auditlog*/_search?size=20",
                       {"query": {"match": {"audit_request_id": rid}},
                        "sort": [{"@timestamp": "asc"}]})
        try:
            hits = [h["_source"] for h in json.loads(resp)["hits"]["hits"]]
        except Exception:
            hits = []
        qc = [h for h in hits if h.get("audit_category") == "QUERY_COMPLETED"]
        arrival = [h for h in hits if h.get("audit_category") == "AUTHENTICATED"]
        if qc or arrival:
            ids_match = bool(qc and arrival and qc[0].get("audit_request_id") == arrival[0].get("audit_request_id") == rid)
            return qc, bool(arrival), ids_match
        time.sleep(sleep)
    return [], False, False


def run_case(name, query, user="admin", pw="AdminPoc123!", wlm=None, rid=None,
             expect_zero=False, timeout=120):
    rid = rid or ("poc-" + uuid.uuid4().hex[:16])
    off = log_offset()
    st, resp = ppl(query, user=user, pw=pw, wlm_group=wlm,
                   fmt="jdbc", timeout=timeout)
    time.sleep(2)
    qc, arrival, ids_match = find_records(rid if False else rid, tries=1) if False else ([], False, False)
    # correlate by rid via X-Request-Id header instead (deterministic)
    return name, st, resp, off, rid


# --- helper that sends X-Request-Id for deterministic correlation ---
def case(name, query, user="admin", pw="AdminPoc123!", wlm=None, expect_zero=False,
         timeout=120, headers_extra=None):
    rid = "poc" + uuid.uuid4().hex[:18]
    off = log_offset()
    h = {"X-Request-Id": rid}
    if wlm:
        h["workloadGroupId"] = wlm
    if headers_extra:
        h.update(headers_extra)
    st, resp = req("POST", "/_plugins/_ppl?format=jdbc", {"query": query},
                   user=user, pw=pw, headers=h, timeout=timeout)
    time.sleep(2.5)
    qc, arrival, ids_match = find_records(rid)
    sig = emitter_lines_since(off)
    rec = {
        "case": name, "query": query, "user": user, "wlm_group": wlm,
        "http_status": st,
        "response_snippet": resp[:300],
        "query_completed_count": len(qc),
        "arrival_record_present": arrival,
        "audit_request_id": rid,
        "ids_match_arrival": ids_match,
        "record": qc[0] if qc else None,
        "emitter_log": sig,
    }
    RESULTS.append(rec)
    print(f"[{name}] HTTP {st} qc_count={len(qc)} arrival={arrival} ids_match={ids_match} "
          f"type/source={(qc[0].get('audit_request_failure_details') if qc else None)}")
    return rec


def main():
    global WLM_GROUP
    st, resp = req("GET", "/_wlm/workload_group/ppl_demo")
    try:
        WLM_GROUP = json.loads(resp)["workload_groups"][0]["_id"]
    except Exception:
        try:
            WLM_GROUP = json.loads(resp)["_id"]
        except Exception:
            WLM_GROUP = None
    print("workload group id:", WLM_GROUP)

    # 1 success
    case("success", "source=wlmtest | where status=500 | head 5")
    # 2 join (several searches, still one record)
    case("join", "source=wlmtest | join left=l right=r ON l.host=r.host wlm_owners | head 3")
    # 3 analysis error (bad field)
    case("analysis_error", "source=wlmtest | stats count() by nonexistent_field")
    # 4 empty fold
    case("empty_fold", "source=wlmtest | where 1=2 | head 5")
    # 5 denial: PPL perm, no index perm
    case("denial_no_index", "source=wlmtest | head 3", user="pplprobe", pw="pplprobe123")
    # 6 denial: no PPL perm (expect zero records)
    case("denial_no_ppl", "source=wlmtest | head 3", user="noppl", pw="noppl123", expect_zero=True)

    with open("/tmp/poc_cases.json", "w") as f:
        json.dump(RESULTS, f, indent=2)
    print("wrote /tmp/poc_cases.json")


if __name__ == "__main__":
    main()

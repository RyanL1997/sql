#!/usr/bin/env python3
"""Hard QUERY_COMPLETED cases: WLM rejection/cancellation, user cancel, timeout,
backpressure. Appends to /tmp/poc_cases.json."""
import json
import os
import time
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from osq import req, ppl

NODELOG = "/home/jiallian/workplace/wlm-audit-build/nodeD-boot.log"
HEAVY = "source=heavy | join left=a right=b ON a.grp=b.grp heavy | sort a.val | head 5"
RESULTS = []


def log_offset():
    try:
        return os.path.getsize(NODELOG)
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


def find_records(rid, tries=15, sleep=1.0):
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
            ids_match = bool(qc and arrival and qc[0].get("audit_request_id") == rid)
            return qc, bool(arrival), ids_match
        time.sleep(sleep)
    return [], False, False


def record(name, query, http, resp, rid, off, note=""):
    qc, arrival, ids_match = find_records(rid)
    rec = {
        "case": name, "query": query, "http_status": http,
        "response_snippet": (resp or "")[:300],
        "query_completed_count": len(qc),
        "arrival_record_present": arrival,
        "audit_request_id": rid,
        "ids_match_arrival": ids_match,
        "record": qc[0] if qc else None,
        "emitter_log": emitter_lines_since(off),
        "note": note,
    }
    RESULTS.append(rec)
    fd = qc[0].get("audit_request_failure_details") if qc else None
    print(f"[{name}] HTTP {http} qc={len(qc)} ids_match={ids_match} fd={fd} {note}")
    return rec


def post_ppl(query, rid, wlm=None, user="admin", pw="AdminPoc123!", timeout=120):
    h = {"X-Request-Id": rid}
    if wlm:
        h["workloadGroupId"] = wlm
    return req("POST", "/_plugins/_ppl?format=jdbc", {"query": query},
               user=user, pw=pw, headers=h, timeout=timeout)


def wlm_group_id():
    st, resp = req("GET", "/_wlm/workload_group/ppl_demo")
    try:
        return json.loads(resp)["workload_groups"][0]["_id"]
    except Exception:
        return json.loads(resp).get("_id")


def case_wlm(group):
    """Fire concurrent heavy queries tagged to the group; capture a 429 and a 500."""
    n = 16
    rids = ["pocwlm" + uuid.uuid4().hex[:14] for _ in range(n)]
    off = log_offset()
    results = {}

    def fire(i):
        st, resp = post_ppl(HEAVY, rids[i], wlm=group, timeout=120)
        results[i] = (st, resp)

    with ThreadPoolExecutor(max_workers=n) as ex:
        list(ex.map(fire, range(n)))
    time.sleep(3)
    codes = {}
    for i, (st, resp) in results.items():
        codes[st] = codes.get(st, 0) + 1
    print("WLM concurrent HTTP codes:", codes)
    # rejection: a 429
    rej = next((i for i, (st, _) in results.items() if st == 429), None)
    # cancellation: a 500 (admitted then cancelled)
    can = next((i for i, (st, _) in results.items() if st == 500), None)
    if rej is not None:
        st, resp = results[rej]
        record("wlm_rejection", HEAVY, st, resp, rids[rej], off,
               note=f"1 of {n} concurrent; codes={codes}")
    else:
        RESULTS.append({"case": "wlm_rejection", "http_status": None,
                        "note": f"no 429 observed; codes={codes}", "query_completed_count": None})
        print("[wlm_rejection] no 429 observed; codes=", codes)
    if can is not None:
        st, resp = results[can]
        record("wlm_cancellation", HEAVY, st, resp, rids[can], off,
               note=f"1 of {n} concurrent; codes={codes}")
    else:
        RESULTS.append({"case": "wlm_cancellation", "http_status": None,
                        "note": f"no 500 observed; codes={codes}", "query_completed_count": None})
        print("[wlm_cancellation] no mid-flight 500 observed; codes=", codes)


def case_user_cancel():
    rid = "poccancel" + uuid.uuid4().hex[:12]
    off = log_offset()
    holder = {}

    def fire():
        holder["r"] = post_ppl(HEAVY, rid, timeout=120)

    t = threading.Thread(target=fire)
    t.start()
    # poll for the ppl task and cancel it
    cancelled = False
    deadline = time.time() + 15
    while time.time() < deadline and not cancelled:
        st, resp = req("GET", "/_tasks?actions=cluster:admin/opensearch/ppl&detailed=true")
        try:
            nodes = json.loads(resp).get("nodes", {})
            for nid, nd in nodes.items():
                for tid, td in nd.get("tasks", {}).items():
                    if td.get("action") == "cluster:admin/opensearch/ppl" and td.get("cancellable"):
                        req("POST", f"/_tasks/{tid}/_cancel")
                        cancelled = True
                        print("cancelled task", tid)
                        break
        except Exception:
            pass
        if not cancelled:
            time.sleep(0.2)
    t.join()
    st, resp = holder.get("r", (None, ""))
    record("user_cancel", HEAVY, st, resp, rid, off,
           note=f"cancel issued via _tasks/_cancel (cancelled={cancelled})")


def case_timeout():
    # set ppl timeout to 1s
    req("PUT", "/_cluster/settings", {"transient": {"plugins.ppl.query.timeout": "1s"}})
    time.sleep(1)
    rid = "poctimeout" + uuid.uuid4().hex[:11]
    off = log_offset()
    st, resp = post_ppl(HEAVY, rid, timeout=120)
    record("timeout", HEAVY, st, resp, rid, off, note="plugins.ppl.query.timeout=1s")
    # reset
    req("PUT", "/_cluster/settings", {"transient": {"plugins.ppl.query.timeout": "300s"}})


def main():
    group = wlm_group_id()
    print("workload group:", group)
    # default timeout for WLM + cancel
    req("PUT", "/_cluster/settings", {"transient": {"plugins.ppl.query.timeout": "300s"}})
    case_user_cancel()
    case_wlm(group)
    case_timeout()
    # merge into existing results file
    path = "/tmp/poc_cases.json"
    existing = []
    if os.path.exists(path):
        existing = json.load(open(path))
    existing.extend(RESULTS)
    json.dump(existing, open(path, "w"), indent=2)
    print("appended", len(RESULTS), "cases to", path)


if __name__ == "__main__":
    main()

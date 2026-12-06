#!/usr/bin/env python3
"""Create the test indices and a workload group for the QUERY_COMPLETED POC."""
import json
import random
from osq import req

random.seed(7)


def bulk(index, docs):
    lines = []
    for d in docs:
        lines.append(json.dumps({"index": {"_index": index}}))
        lines.append(json.dumps(d))
    body = "\n".join(lines) + "\n"
    st, resp = req("POST", "/_bulk?refresh=wait_for", body)
    errs = json.loads(resp).get("errors") if st == 200 else resp
    print(f"bulk {index}: HTTP {st} errors={errs} docs={len(docs)}")


def recreate(index, mapping):
    req("DELETE", "/" + index)
    st, resp = req("PUT", "/" + index, {"settings": {"number_of_shards": 2, "number_of_replicas": 0},
                                        "mappings": {"properties": mapping}})
    print(f"create {index}: HTTP {st}")


# wlmtest: small, for success / analysis error / empty fold / denial
recreate("wlmtest", {"host": {"type": "keyword"}, "status": {"type": "integer"},
                     "latency": {"type": "double"}})
docs = []
for i in range(2000):
    docs.append({"host": f"host{i % 10}", "status": random.choice([200, 200, 200, 500, 404]),
                 "latency": round(random.random() * 1000, 2)})
bulk("wlmtest", docs)

# wlm_owners: for join
recreate("wlm_owners", {"host": {"type": "keyword"}, "owner": {"type": "keyword"}})
bulk("wlm_owners", [{"host": f"host{i}", "owner": f"team{i % 3}"} for i in range(10)])

# heavy: large + high-cardinality key, for cancel / timeout / WLM load
recreate("heavy", {"k": {"type": "keyword"}, "val": {"type": "double"}, "grp": {"type": "keyword"}})
N = 30000
for start in range(0, N, 5000):
    batch = [{"k": f"k{start + j}", "val": round(random.random() * 1e6, 3), "grp": f"g{(start + j) % 50}"}
             for j in range(min(5000, N - start))]
    bulk("heavy", batch)

# Workload group with a tiny cpu/memory limit so a heavy query breaches it.
req("DELETE", "/_wlm/workload_group/ppl_demo")
st, resp = req("PUT", "/_wlm/workload_group", {
    "name": "ppl_demo",
    "resiliency_mode": "enforced",
    "resource_limits": {"cpu": 0.001, "memory": 0.001},
})
print("create workload group:", st, resp)

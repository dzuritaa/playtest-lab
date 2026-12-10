"""Loopback-only, synthetic E6 HTTP load. Never run against a real deployment."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import math
from pathlib import Path
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import uuid


def stats(samples):
    values = sorted(samples)
    return {"count": len(values), "p95_ms": round(values[max(0, math.ceil(len(values) * .95) - 1)], 2) if values else None,
            "max_ms": round(max(values), 2) if values else None}


def event(sequence):
    elapsed = (sequence - 1) * 1000 if sequence > 2 else 0
    kind, phase, data = "time_checkpoint", "playing", {"reason": "periodic"}
    if sequence == 1: kind, phase, data = "run_started", "placing", {"difficulty": "normal", "seed": "e6-synthetic", "ruleset": "alignment-1"}
    if sequence == 2: kind, phase, data = "session_started", "placing", {"mode": "new"}
    if sequence == 3: kind, data = "starting_region_selected", {"region": "africa"}
    return {"event_id": str(uuid.uuid4()), "sequence": sequence, "type": kind, "phase": phase, "game_month": 0,
            "clock": {"elapsed_ms": elapsed, "simulation_ms": 0, "planning_ms": elapsed, "background_ms": 0, "excluded_ms": 0}, "data": data}


def packet(scope, ids, start):
    return {"schema_version": "1.0", "adapter": "awakening-1", "collection_id": scope["collection_id"], "build_id": scope["build_id"], "round_id": scope["round_id"],
            **ids, "batch_id": str(uuid.uuid4()), "participation_version": "playtests-v1", "coverage": "from_start", "events": [event(i) for i in range(start, start + 32)]}


def main(base, fixture, phase, output):
    parsed = urlsplit(base)
    if parsed.hostname != "127.0.0.1" or parsed.scheme != "http" or parsed.username or parsed.path not in ("", "/"):
        raise SystemExit("Only an explicit HTTP loopback fixture service is allowed.")
    meta = json.loads(Path(fixture).read_text())
    cookie = meta["cookie_name"] + "=" + meta["session_cookie"]
    def request(path, body=None, auth=False):
        headers = {"Content-Type": "application/json"} if body is not None else {}
        if auth: headers["Cookie"] = cookie
        req = Request(base.rstrip("/") + path, data=json.dumps(body).encode() if body is not None else None, headers=headers)
        start = time.perf_counter()
        try:
            with urlopen(req, timeout=60) as response:
                if response.geturl() != req.full_url:
                    raise RuntimeError("Unexpected redirect; verify the isolated session/signing configuration.")
                status, data = response.status, response.read()
        except HTTPError as response:
            status, data = response.code, response.read()
        return status, data, (time.perf_counter() - start) * 1000
    if phase == "normal":
        targets = {"home": "/", "catalog": "/clases-maestras/", "login": meta["login_url"], "health": "/healthz/", "ready": "/readyz/"}
        baseline = {}
        for name, path in targets.items():
            request(path); request(path)  # Warm the route before measuring baseline.
            samples = [request(path) for _ in range(10)]
            assert all(status == 200 for status, _, _ in samples), name
            baseline[name] = stats([latency for _, _, latency in samples])
        stop = threading.Event(); critical = {name: [] for name in targets}; failures = []
        def probe_pages():
            items = list(targets.items()); index = 0
            while not stop.is_set():
                name, path = items[index % len(items)]; index += 1
                try:
                    status, _, latency = request(path); critical[name].append(latency)
                    if status != 200: failures.append(status)
                except Exception: failures.append("network")
                stop.wait(.25)
        worker = threading.Thread(target=probe_pages); worker.start()
        ids = [{"run_id": str(uuid.uuid4()), "session_id": str(uuid.uuid4()), "tester_id": str(uuid.uuid4())} for _ in range(9)]
        latencies=[]; statuses=[]; bodies=[]
        started=time.perf_counter()
        try:
            for wave in range(3):
                if wave: time.sleep(max(0, wave * 20 - (time.perf_counter() - started)))
                packets=[packet(meta, identity, wave * 32 + 1) for identity in ids]; bodies=packets
                with ThreadPoolExecutor(max_workers=9) as pool:
                    responses=list(pool.map(lambda body:request('/api/playtests/v1/batches/',body),packets))
                statuses += [status for status,_,_ in responses];latencies += [latency for _,_,latency in responses]
            retry=request('/api/playtests/v1/batches/',bodies[0]);assert retry[0]==200
            changed=json.loads(json.dumps(bodies[0]));changed['events'][-1]['data']['reason']='before_save'
            conflict=request('/api/playtests/v1/batches/',changed);assert conflict[0]==409
            review=request(meta['review_url'],auth=True);assert review[0]==200
        finally:
            stop.set();worker.join(timeout=65)
        normal=stats(latencies)
        page_stats={name:stats(values) for name,values in critical.items()}
        passed=(all(status==201 for status in statuses) and normal['p95_ms']<=750 and not failures and
                all(row['p95_ms']<=500 and row['p95_ms']<=baseline[name]['p95_ms']+200 for name,row in page_stats.items()))
        result={"phase":"normal","scope":"local Gunicorn/PostgreSQL only","clients":9,"batches_per_client":3,"events_per_batch":32,"wave_interval_seconds":20,
                "budgets":{"post_p95_ms":750,"critical_p95_ms":500,"critical_delta_ms":200},"post":normal,"statuses":dict(Counter(statuses)),
                "baseline_pages":baseline,"loaded_pages":page_stats,"page_errors":failures,"retry_status":retry[0],"conflict_status":conflict[0],"private_round_ms":round(review[2],2),"passed":passed}
        meta['load_run_ids']=[identity['run_id'] for identity in ids];Path(fixture).write_text(json.dumps(meta))
    elif phase == "review":
        reviews = [request(meta['edge']['review_url'], auth=True) for _ in range(3)]
        latencies = stats([latency for _, _, latency in reviews])
        passed = all(status == 200 for status, _, _ in reviews) and latencies['p95_ms'] <= 5000
        result = {'phase': 'quota_review_final_image', 'stored_events': 500000,
                  'statuses': dict(Counter(status for status, _, _ in reviews)),
                  'private_round': latencies, 'budget_p95_ms': 5000, 'passed': passed}
    else:
        scope=meta['edge'];identity={key:scope[key] for key in ('run_id','session_id','tester_id')}
        last=packet(scope,identity,19969)
        status,_,post_ms=request('/api/playtests/v1/batches/',last)
        assert status==201,status
        # A new run must exceed the retained project event cap, without data insertion.
        extra=packet(scope,{key:str(uuid.uuid4()) for key in identity},1)
        quota=request('/api/playtests/v1/batches/',extra);assert quota[0]==429
        reviews=[request(scope['review_url'],auth=True) for _ in range(3)]
        latencies=stats([latency for _,_,latency in reviews])
        passed=(all(status==200 for status,_,_ in reviews) and post_ms<=2000 and latencies['p95_ms']<=5000)
        result={'phase':'quota_edge','stored_events':500000,'run_event_cap':20000,'last_append_ms':round(post_ms,2),'retained_quota_status':quota[0],
                'private_round':latencies,'budgets':{'max_run_append_ms':2000,'max_round_review_p95_ms':5000},'passed':passed}
    Path(output).write_text(json.dumps(result,indent=2));print(json.dumps(result));return passed


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url',required=True);parser.add_argument('--fixture',required=True)
    parser.add_argument('--phase',choices=['normal','edge','review'],default='normal');parser.add_argument('--output',required=True)
    args=parser.parse_args()
    raise SystemExit(0 if main(args.base_url,args.fixture,args.phase,args.output) else 1)

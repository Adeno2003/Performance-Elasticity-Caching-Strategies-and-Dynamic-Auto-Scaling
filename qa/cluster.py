"""Check cache sharing and observe the real HPA in the dedicated Minikube demo."""
import json
from pathlib import Path
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "qa-output"
OUT.mkdir(exist_ok=True)
SCOPE = ["kubectl", "--context", "elasticity", "-n", "shelf-lab"]
KEY = "catalog:v1:4827"


def kube(*args, stdin=None):
    return subprocess.check_output([*SCOPE, *args], input=stdin, text=True, timeout=45).strip()


def kjson(*args):
    return json.loads(kube("get", *args, "-o", "json"))


def cluster_state():
    hpa = kjson("hpa", "catalog").get("status") or {}
    metrics = hpa.get("currentMetrics") or []
    cpu = next((m.get("resource", {}).get("current", {}).get("averageUtilization")
                for m in metrics if m.get("resource", {}).get("name") == "cpu"), None)
    deployment = kjson("deploy", "catalog")
    return {"cpu_pct": cpu, "desired": deployment["spec"]["replicas"],
            "ready": deployment["status"].get("readyReplicas", 0)}


def log(label, value):
    print(label, json.dumps(value), flush=True)


def ttl():
    return int(kube("exec", "deployment/redis", "--", "redis-cli", "TTL", KEY))


def probe_cache():
    pods = [p for p in kjson("pods", "-l", "app=catalog")["items"]
            if not p["metadata"].get("deletionTimestamp") and
            any(c.get("type") == "Ready" and c.get("status") == "True"
                for c in p["status"].get("conditions", []))]
    assert len(pods) == 2
    pods.sort(key=lambda p:p["metadata"]["name"])
    ip1, ip2 = [p["status"]["podIP"] for p in pods]
    kube("exec", "deployment/redis", "--", "redis-cli", "DEL", KEY)
    # Measure only HTTP time in the cluster; kubectl launch latency is outside the sample.
    probe = """
import json,sys,time
from urllib.request import urlopen
rows=[]
for ip in sys.argv[1:]:
    start=time.perf_counter()
    with urlopen('http://'+ip+':8080/api/data/4827',timeout=5) as res:
        data=json.load(res)
        rows.append(dict(ms=round((time.perf_counter()-start)*1000,2),code=res.status,cache=res.headers['X-Cache'],pod=res.headers['X-Pod'],data=data))
print(json.dumps(rows))
"""
    cold, hot = json.loads(kube("exec", "-i", pods[0]["metadata"]["name"], "--",
                                "python", "-", ip1, ip2, stdin=probe))
    assert cold["code"] == hot["code"] == 200 and cold["pod"] != hot["pod"]
    assert cold["cache"] == "MISS" and hot["cache"] == "HIT"
    assert cold["data"] == hot["data"] and cold["ms"] >= 500 and hot["ms"] < 15, (cold,hot)
    first = ttl()
    time.sleep(2)
    second = ttl()
    assert 0 < second < first <= 60, (first, second)
    result = {"miss":cold, "hit":hot, "ttl_seconds":[first,second]}
    log("CACHE", result)
    return result


def wait_for_idle_metrics():
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        state = cluster_state()
        if state["cpu_pct"] is not None and state["cpu_pct"] < 50 and state["desired"] == state["ready"] == 2:
            return state
        time.sleep(5)
    raise AssertionError("Metrics did not settle at the two-pod baseline")


def scale_test():
    start = time.monotonic()
    def elapsed():return round(time.monotonic()-start,1)
    samples = []
    baseline = wait_for_idle_metrics()
    start = time.monotonic()
    samples.append(dict(seconds=0, **baseline))
    log("BASELINE", baseline)
    kube("apply", "-f", str(ROOT/"qa/load-job.yaml"))
    reached_six = False
    completed_at = None
    try:
        while elapsed() < 380:
            state = dict(seconds=elapsed(), **cluster_state())
            samples.append(state)
            log("HPA", state)
            reached_six |= state["ready"] == 6
            job = kjson("job", "shelf-load")["status"]
            if job.get("failed"):
                raise AssertionError("Load job failed: "+kube("logs", "job/shelf-load"))
            if job.get("succeeded") and completed_at is None:
                completed_at = state["seconds"]
            if completed_at is not None and state["ready"] == state["desired"] == 2:
                break
            time.sleep(5)
        assert max(x["cpu_pct"] or 0 for x in samples) > 50
        assert reached_six and completed_at is not None, samples[-4:]
        assert samples[-1]["desired"] == samples[-1]["ready"] == 2
        # The stabilization window is based on recent recommendations, not the Job exit time.
        # Count the hold from the last sample with CPU sufficient to sustain six replicas.
        high = [x for x in samples if x["ready"] == x["desired"] == 6 and (x["cpu_pct"] or 0) >= 50]
        assert high
        first_drop = next(x for x in samples if x["seconds"]>high[-1]["seconds"] and x["desired"] < 6)
        hold = round(first_drop["seconds"]-high[-1]["seconds"],1)
        cooldown = kjson("hpa","catalog")["spec"]["behavior"]["scaleDown"]["stabilizationWindowSeconds"]
        assert cooldown == 60 and hold >= cooldown-15, (cooldown, hold)
        totals = json.loads(kube("logs","job/shelf-load").splitlines()[-1])
        assert totals["errors"] == 0 and totals["MISS"] > 0
        summary = {"min":2,"max_ready":6,"back_to":2,"peak_cpu_pct":max(x["cpu_pct"] or 0 for x in samples),
                   "job_complete_at_s":completed_at,"observed_hold_s":hold,"baseline_again_at_s":samples[-1]["seconds"],
                   "configured_window_s":cooldown,"load":totals}
        log("SCALING",summary)
        return summary
    finally:
        (OUT/"hpa-timeline.json").write_text(json.dumps(samples,indent=2)+"\n")


def final_checks():
    assert ttl() == -2, "The original cache key should have expired"
    records = kjson("pods", "-l", "app=catalog")["items"]
    restarts = sum(c["restartCount"] for p in records for c in p["status"]["containerStatuses"])
    assert restarts == 0
    response = kube("exec", "deployment/catalog", "--", "python", "-c",
                    "import urllib.request as u; r=u.urlopen('http://catalog:8080/api/data/4827'); print(r.status,r.headers['X-Cache'])")
    assert response == "200 MISS", response
    app_log = kube("logs", "-l", "app=catalog", "--tail=-1")
    assert "Redis unavailable" not in app_log and "Traceback" not in app_log
    result = {"ttl_after_expiry":-2, "next_read":response,"surviving_web_pod_restarts":restarts}
    log("FINAL",result)
    return result


if __name__ == "__main__":
    wait_for_idle_metrics()
    cache = probe_cache()
    scaling = scale_test()
    final = final_checks()
    (OUT/"results.json").write_text(json.dumps({"cache":cache,"scaling":scaling,"final":final},indent=2)+"\n")

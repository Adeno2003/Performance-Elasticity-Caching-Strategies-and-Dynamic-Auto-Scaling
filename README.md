# Shelf Lookup

Shelf Lookup shows how a shared cache and extra application pods handle different kinds of traffic. Looking up an item for the first time takes at least half a second. Looking up the same item again can use its saved result, even if a different pod answers. When many different items arrive together, Kubernetes can start more pods automatically.

## Try the cache with Docker

Install Docker Desktop with Linux containers and start it. From the repository folder, run:

```sh
docker compose up --build -d --wait
docker compose ps
```

Open **http://127.0.0.1:8080**, enter **42** and click **Look up item** twice. The first lookup of a fresh item shows **MISS**. The second shows **HIT**. Both show the same inventory record. The page displays the elapsed browser time and the name of the instance that answered. Press **F12 → Network → Fetch/XHR** to compare the responses and their `X-Cache` and `X-Pod` headers.

| What I want to check | Command from the project folder |
| --- | --- |
| Response headers, body and status | `curl -i http://127.0.0.1:8080/api/data/42` (on Windows use `curl.exe`) |
| Seconds left on the saved record | `docker compose exec -T redis redis-cli TTL catalog:v1:42` |
| The saved JSON record | `docker compose exec -T redis redis-cli GET catalog:v1:42` |
| Process health and cache readiness | Open `/healthz` and `/readyz` on the same address. Readiness checks the Redis connection. |

Run the TTL command twice a few seconds apart. A positive number means the key will expire. A cache hit leaves the deadline unchanged. After the key expires, Redis returns **-2** for its TTL and the next lookup is a new **MISS**. Use a fresh item number if an earlier lookup already warmed the cache. The sample inventory is deterministic, so a fresh read may return the same item details.

Compose runs one web container and one Redis container for a quick cache demonstration. For the autoscaling test below, stop Compose with `docker compose down` and use Minikube.

## Architecture

```mermaid
flowchart TD
    Client["Browser or in-cluster load job"] --> Service["Catalog Service"]
    Service --> Pods["Catalog deployment · 2 to 6 pods"]
    Pods -->|"GET item key"| Redis["Shared Redis cache"]
    Redis -->|"Cached record"| Pods
    Pods -->|"On miss"| Origin["Simulated inventory read in the pod"]
    Origin -->|"Save with 60-second expiry"| Redis
    Metrics["Metrics Server"] -->|"Pod CPU samples"| HPA["Horizontal Pod Autoscaler"]
    HPA -->|"Adjust replica count"| Pods
```

**Cache-aside** means the application checks Redis before it does the slow work. For a miss, the app simulates a 500 ms inventory lookup, computes a record revision, saves the JSON with `SET ... EX 60` and returns HTTP 200 with `X-Cache: MISS`. On a hit, it reads the existing JSON and sends `X-Cache: HIT`. Browser caching is disabled so each click reaches the server. Two simultaneous misses for the same key may both calculate the same record. Cached records are disposable. Redis has a 48 MiB memory cap and can evict less recently used entries under pressure.

**Scale-out** adds copies of the web app. The Kubernetes Service routes new connections to ready pods. Each pod requests **50m CPU and 64 MiB of memory** and has limits of **300m and 128 MiB**. The HPA targets average CPU usage of **50% of the request**, or about **25m per pod**. A hit does little work. A burst of fresh IDs exercises the slower path and raises CPU usage.

**Scale-in** removes extra pods after the burst. The policy keeps a 60-second history of recent replica recommendations when scaling down. A brief quiet period can therefore leave all six replicas running. Metrics sampling, controller checks and pod termination affect the exact time the count returns to two.

## Start Kubernetes and enable metrics

Prerequisites: Docker, Minikube, kubectl, Python 3.10+ for the QA runner and a machine that can give Minikube two CPUs and 3.2 GB of memory. The following commands use a dedicated local profile named `elasticity`. Run them once to create the lab.

```sh
minikube start -p elasticity --driver=docker --cpus=2 --memory=3200 --kubernetes-version=v1.34.0
minikube -p elasticity addons enable metrics-server
kubectl --context elasticity -n kube-system rollout status deployment/metrics-server --timeout=180s
kubectl --context elasticity wait --for=condition=Available apiservice/v1beta1.metrics.k8s.io --timeout=180s
docker build -t shelf-lookup:v1 .
docker pull redis:7.2.17-alpine
minikube -p elasticity image load shelf-lookup:v1
minikube -p elasticity image load redis:7.2.17-alpine
kubectl --context elasticity create namespace shelf-lab
kubectl --context elasticity -n shelf-lab apply -f k8s/
kubectl --context elasticity -n shelf-lab rollout status deployment/redis --timeout=120s
kubectl --context elasticity -n shelf-lab rollout status deployment/catalog --timeout=120s
kubectl --context elasticity -n shelf-lab get hpa,pods
```

The initial CPU value can show `<unknown>` while Metrics Server collects its first samples. Wait for a numeric value and two ready app pods before starting the load test. To open the dashboard, run `kubectl --context elasticity -n shelf-lab port-forward service/catalog 8081:8080`, then open **http://127.0.0.1:8081**. Port-forwarding attaches to one pod. The load job sends traffic through the in-cluster Service so requests reach multiple pods.

### Watch the replicas change

In one terminal, watch the CPU target and replica count:

```sh
kubectl --context elasticity -n shelf-lab get hpa catalog -w
```

In a second terminal, start the load job. It uses ten clients, a fixed two-minute time limit, a 3,000-request cap and fresh item IDs. The client always calls this lab’s `catalog` Service. The job stops on its own.

```sh
kubectl --context elasticity -n shelf-lab apply -f qa/load-job.yaml
kubectl --context elasticity -n shelf-lab top pods
kubectl --context elasticity -n shelf-lab get pods -l app=catalog
kubectl --context elasticity -n shelf-lab logs -f job/shelf-load
```

Watch for CPU above the 50% target, the replica count rising, then a delay before it returns to two. To inspect a key from the Kubernetes dashboard, run `kubectl --context elasticity -n shelf-lab exec deployment/redis -- redis-cli TTL catalog:v1:42`.

### Reproduce the complete QA run

Once the previous load job finishes, delete that completed job and wait for the two-pod baseline. Then run the automation from the project folder:

```sh
kubectl --context elasticity -n shelf-lab delete job shelf-load --ignore-not-found
python qa/cluster.py
```

On Windows, use `py` if that is your Python command. The runner measures two different pods reading the same key, follows the real HPA, inspects expiry and checks the app logs. It writes a time series and test results under `qa-output/`. For the separate browser check, start Compose, clear only the browser fixture key with `docker compose exec -T redis redis-cli DEL catalog:v1:92743`, install Playwright (`python -m pip install playwright==1.58.0` and `python -m playwright install chromium`), and run `python qa/browser.py`.

To finish, press Ctrl+C in the watch or port-forward terminals. Use `minikube stop -p elasticity` to pause the cluster. To remove this lab cluster and its temporary cache, use `minikube delete -p elasticity`.

## Configuration review

| Check | Decision |
| --- | --- |
| Same data across replicas | Every pod uses the same Redis Service and versioned item keys. The QA test sends a cold read to one pod and repeats the read on another. |
| Expiration | The value and its 60-second lifetime are written in one Redis command. A read does not reset the TTL. |
| Usable CPU measurements | Each web container requests CPU. The target percentage is relative to that request. Metrics Server supplies the readings. |
| Predictable scale-down | The first HPA draft specified limits and a CPU target but left scale-down behavior to cluster defaults. The final manifest makes its 60-second stabilization window and per-period limits explicit. |
| Cache availability | Readiness depends on Redis; liveness checks the web process independently. Redis is a single cache instance in this local lab. More web pods do not remove that dependency. |

[Lookup implementation](app/server.py) · [Web and Service settings](k8s/catalog.yaml) · [Cache settings](k8s/redis.yaml) · [Autoscaling policy](k8s/hpa.yaml) · [Load job](qa/load-job.yaml)

## Measured results

The following values came from [the passing Minikube and Chromium run](https://github.com/Adeno2003/Performance-Elasticity-Caching-Strategies-and-Dynamic-Auto-Scaling/actions/runs/48908643115). Times are single-run measurements.

| Check | Observed result |
| --- | --- |
| First lookup from pod A | Item 4827 (“Pencils”) returned HTTP 200 and `X-Cache: MISS` in **602.84 ms**. |
| Repeat lookup from pod B | The same item and revision returned HTTP 200 and `X-Cache: HIT` in **1.47 ms**. The two responses had different `X-Pod` headers. |
| Expiration | Redis reported **60 s**, then **58 s**, then **-2** after expiry. The next lookup returned **200 MISS** and repopulated the cache. |
| Browser | Chromium showed **544.0 ms** for a miss and **14.3 ms** for a hit. Both returned HTTP 200 with the expected cache header. The browser reported **0 console or page errors**. |
| Load and scale-up | The test started with **2 ready pods at 2% CPU**. The job sent **2,123** fresh item lookups with **0 request errors**. CPU peaked at **226% of the CPU request**, above the 50% target. **6 pods** were ready at **56.8 s**. |
| Cooldown and recovery | The job was marked complete at **129 s**. The observed gap from the last high-CPU sample at six replicas to the first lower desired count was **51.4 s**. The configured recommendation window was **60 s**. At **278 s** the app was back at **2 ready pods**. |
| Health after recovery | Both remaining web pods had **0 restarts**. Their logs passed the Redis connection and traceback checks. |

The [test evidence](https://github.com/Adeno2003/Performance-Elasticity-Caching-Strategies-and-Dynamic-Auto-Scaling/actions/runs/48908643115/artifacts/16588311606) includes the timestamped replica counts, latency results, browser screenshot and cluster logs.

#!/usr/bin/env python3
"""Generate the "Immich Performance" Grafana dashboard ConfigMap for home-ops.

Sources: Immich's own telemetry (job=immich, one endpoint per process), the
immich-exporter queue gauges, cAdvisor/kube-state-metrics and Traefik. Library
contents live in the separate "Immich Library" dashboard.

Run `python3 scripts/monitoring/gen_immich_performance_dashboard.py` from anywhere;
it rewrites kubernetes/apps/monitoring/immich/dashboard-performance.yaml in place.
"""
import json
import os

DS = {"type": "prometheus", "uid": "${datasource}"}
DATASOURCE_VAR = {
    "name": "datasource", "label": "Datasource", "type": "datasource",
    "query": "prometheus",
    "current": {"selected": False, "text": "Prometheus", "value": "prometheus"},
    "hide": 0, "includeAll": False, "multi": False, "options": [],
    "refresh": 1, "regex": "", "skipUrlSync": False,
}
OUT = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "..", "kubernetes", "apps", "monitoring",
    "immich", "dashboard-performance.yaml"))

NS = 'namespace="immich"'
SERVER = f'{NS}, pod=~"immich-immich-server-.*", container="app"'
ML = f'{NS}, pod=~"immich-immich-machine-learning-.*", container="app"'
WEB = 'exported_service=~"immich-immich-server-.*", protocol!="websocket"'
MEM = "container_memory_working_set_bytes"
LIMIT = 'kube_pod_container_resource_limits{resource="memory", %s}'

GREEN = {"color": "green", "value": None}
ANY_RED = [GREEN, {"color": "red", "value": 1}]
ANY_YELLOW = [GREEN, {"color": "yellow", "value": 1}]

# Immich puts the operation in the metric name, so each one is its own query.
PROCESSING = [
    ("Face detection", "machine_learning_repository_detect_faces"),
    ("Smart search", "machine_learning_repository_encode_image"),
    ("Text recognition", "machine_learning_repository_ocr"),
    ("Thumbnail", "media_repository_generate_thumbnail"),
    ("Image decoding", "media_repository_decode_image"),
]
DB_STORAGE = [
    ("DB: session lookup", "session_repository_get_by_token"),
    ("DB: thumbnail lookup", "asset_repository_get_for_thumbnail"),
    ("DB: similar faces", "search_repository_search_faces"),
    ("DB: save photo details", "asset_repository_upsert_exif"),
    ("Storage: file check", "storage_repository_stat"),
    ("Storage: file move", "storage_repository_rename"),
]


def by_name(pattern, label):
    """Select metrics by name and turn the variable part of the name into a label."""
    return (f'label_replace({{__name__=~"{pattern}", {NS}}}, '
            f'"{label}", "$1", "__name__", "{pattern}")')


def avg(op):
    m = f"immich_{op}_duration"
    return f"sum(rate({m}_sum{{{NS}}}[5m])) / sum(rate({m}_count{{{NS}}}[5m]))"


def p95(op):
    return (f"histogram_quantile(0.95, sum by (le) "
            f"(rate(immich_{op}_duration_bucket{{{NS}}}[5m])))")


def targets(*pairs, table=False):
    out = []
    for i, (legend, expr) in enumerate(pairs):
        t = {"refId": chr(65 + i), "datasource": DS, "expr": expr, "editorMode": "code",
             "instant": table, "range": not table}
        if legend:
            t["legendFormat"] = legend
        if table:
            t["format"] = "table"
        out.append(t)
    return out


panels = []


def add(kind, title, x, y, w, h, **kw):
    panels.append({"id": len(panels) + 1, "type": kind, "title": title,
                   "gridPos": {"x": x, "y": y, "w": w, "h": h}, **kw})


def row(title, y):
    add("row", title, 0, y, 24, 1, collapsed=False, panels=[])


def stat(title, x, y, expr, steps, desc, unit="short", mappings=None, w=3):
    add("stat", title, x, y, w, 4, description=desc, datasource=DS,
        fieldConfig={"defaults": {
            "unit": unit, "color": {"mode": "thresholds"}, "mappings": mappings or [],
            "thresholds": {"mode": "absolute", "steps": steps}}, "overrides": []},
        options={"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                 "colorMode": "value", "graphMode": "none", "textMode": "auto",
                 "justifyMode": "auto"},
        targets=targets((None, expr)))


def ts(title, x, y, w, series, unit, desc, h=8, overrides=None, stack=False, maxv=None):
    defaults = {
        "unit": unit, "min": 0, "color": {"mode": "palette-classic"},
        "thresholds": {"mode": "absolute", "steps": [GREEN]},
        "custom": {"drawStyle": "line", "lineInterpolation": "linear", "lineWidth": 2,
                   "fillOpacity": 25 if stack else 0, "spanNulls": False,
                   "showPoints": "auto", "pointSize": 4,
                   "stacking": {"mode": "normal" if stack else "none", "group": "A"},
                   "axisPlacement": "auto", "axisColorMode": "text",
                   "scaleDistribution": {"type": "linear"}}}
    if maxv is not None:
        defaults["max"] = maxv
    add("timeseries", title, x, y, w, h, description=desc, datasource=DS,
        fieldConfig={"defaults": defaults, "overrides": overrides or []},
        options={"tooltip": {"mode": "multi", "sort": "desc"},
                 "legend": {"displayMode": "table", "placement": "bottom",
                            "showLegend": True, "calcs": ["lastNotNull", "max"]}},
        targets=targets(*series))


def color(name, value, dashed=False):
    props = [{"id": "color", "value": {"mode": "fixed", "fixedColor": value}}]
    if dashed:
        props.append({"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [8, 8]}})
    return {"matcher": {"id": "byName", "options": name}, "properties": props}


UP_DOWN = [{"type": "value", "options": {
    "0": {"text": "Down", "color": "red", "index": 0},
    "1": {"text": "Up", "color": "green", "index": 1}}}]
YES_NO = [{"type": "value", "options": {
    "0": {"text": "No", "color": "green", "index": 0},
    "1": {"text": "Yes", "color": "red", "index": 1}}}]
UP_STEPS = [{"color": "red", "value": None}, {"color": "green", "value": 1}]

# ------------------------------------------------------------------- status
row("Status", 0)
stat("API", 0, 1, f'max(up{{job="immich", {NS}, endpoint="metrics-api"}}) or vector(0)',
     UP_STEPS, "Whether Prometheus can scrape the API process.", mappings=UP_DOWN)
stat("Job worker", 3, 1,
     f'max(up{{job="immich", {NS}, endpoint="metrics-jobs"}}) or vector(0)',
     UP_STEPS, "Whether Prometheus can scrape the job worker process.", mappings=UP_DOWN)
stat("Memory used", 6, 1,
     f"100 * max({MEM}{{{SERVER}}}) / max({LIMIT % SERVER})",
     [GREEN, {"color": "yellow", "value": 70}, {"color": "red", "value": 90}],
     "Server container memory as a share of its limit. The API and job worker share it, "
     "so reaching 100% kills both.", unit="percent")
stat("Restarts (24h)", 9, 1,
     f"sum(increase(kube_pod_container_status_restarts_total{{{SERVER}}}[24h]))",
     ANY_RED, "Server container restarts in the last 24 hours.")
stat("Last exit was OOM", 12, 1,
     f'max(kube_pod_container_status_last_terminated_reason{{reason="OOMKilled", {SERVER}}})'
     " or vector(0)",
     ANY_RED, "Whether the server container's most recent exit was an out-of-memory kill. "
     "Resets when the pod is replaced.", mappings=YES_NO)
stat("Jobs waiting", 15, 1, 'sum(immich_job_queue{state="waiting"})', [GREEN],
     "Jobs waiting across every queue. Large numbers are normal after a bulk upload or a "
     "full re-run.")
stat("Failed jobs in queues", 18, 1, 'sum(immich_job_queue{state="failed"})', ANY_YELLOW,
     "Failed jobs Immich is still holding in its queues. These stay until cleared in the "
     "admin page.")
stat("Server errors (1h)", 21, 1,
     f'sum(increase(traefik_service_requests_total{{{WEB}, code=~"5.."}}[1h])) or vector(0)',
     ANY_YELLOW, "Web requests answered with a 5xx error in the last hour.")

# ------------------------------------------------------------- memory and CPU
row("Memory and CPU", 5)
PROC_COLORS = [color("API", "blue"), color("Job worker", "orange"),
               color("Container total", "purple"), color("Limit", "red", dashed=True)]
ts("Server memory", 0, 6, 9, [
    ("API", f'max(process_memory_usage{{{NS}, endpoint="metrics-api"}})'),
    ("Job worker", f'max(process_memory_usage{{{NS}, endpoint="metrics-jobs"}})'),
    ("Container total", f"max({MEM}{{{SERVER}}})"),
    ("Limit", f"max({LIMIT % SERVER})")], "bytes",
   "Each Immich process beside the container total and its limit. The two processes don't "
   "add up to the total: it also counts child processes such as ffmpeg and file cache.",
   overrides=PROC_COLORS)
ts("Server CPU", 9, 6, 7, [
    ("API", f'sum(rate(process_cpu_time_total{{{NS}, endpoint="metrics-api"}}[5m]))'),
    ("Job worker",
     f'sum(rate(process_cpu_time_total{{{NS}, endpoint="metrics-jobs"}}[5m]))'),
    ("Container total",
     f"sum(rate(container_cpu_usage_seconds_total{{{SERVER}}}[5m]))")], "short",
   "CPU cores in use.", overrides=PROC_COLORS)
ts("Machine learning memory", 16, 6, 8, [
    ("Memory", f"max({MEM}{{{ML}}})"),
    ("Limit", f"max({LIMIT % ML})")], "bytes",
   "The machine learning pod runs separately, so running out here doesn't take the API "
   "down.", overrides=[color("Memory", "green"), color("Limit", "red", dashed=True)])

# ----------------------------------------------------------------- job queues
row("Job queues", 14)
ts("Jobs waiting", 0, 15, 8, [
    ("{{queue}}", 'max by (queue) (immich_job_queue{state="waiting"}) > 0')], "short",
   "Empty queues are hidden. Starts on 2 January 2027, when the exporter was added.")
ts("Jobs running", 8, 15, 8, [
    ("{{queue}}",
     f'max by (queue) ({by_name("immich_queues_(.*)_active", "queue")}) > 0')], "short",
   "Idle queues are hidden. The ceiling is the concurrency set in Immich's admin page.")
ts("Jobs finished per minute", 16, 15, 8, [
    ("{{queue}}",
     "60 * sum by (queue) (rate("
     f'{by_name("immich_queues_(.*)_completed_total", "queue")}[5m:1m])) > 0')], "short",
   "Queues with nothing finishing are hidden.")


def results(outcome):
    return f'sum by (job_type) ({by_name(f"immich_jobs_(.*)_{outcome}_total", "job_type")})'


add("table", "Job results since the last restart", 0, 23, 24, 9, datasource=DS,
    description="Failures first. A blank cell means that outcome hasn't happened since "
                "the server last restarted.",
    fieldConfig={"defaults": {"unit": "short", "custom": {"align": "auto"}}, "overrides": [
        {"matcher": {"id": "byName", "options": "Failed"}, "properties": [
            {"id": "thresholds", "value": {"mode": "absolute", "steps": ANY_RED}},
            {"id": "color", "value": {"mode": "thresholds"}},
            {"id": "custom.cellOptions", "value": {"type": "color-text"}}]}]},
    options={"showHeader": True, "cellHeight": "sm",
             "sortBy": [{"displayName": "Failed", "desc": True}]},
    targets=targets((None, results("failed")), (None, results("success")),
                    (None, results("skipped")), table=True),
    transformations=[
        {"id": "merge", "options": {}},
        {"id": "organize", "options": {
            "excludeByName": {"Time": True},
            "indexByName": {"job_type": 0, "Value #A": 1, "Value #B": 2, "Value #C": 3},
            "renameByName": {"job_type": "Job", "Value #A": "Failed",
                             "Value #B": "Succeeded", "Value #C": "Skipped"}}}])

# ------------------------------------------------------------ processing time
row("Processing time", 32)
IDLE = " Gaps mean nothing ran."
CAP = " Immich's top bucket is 10 seconds, so slower work still shows as 10 seconds."
ts("Average time per photo", 0, 33, 12, [(n, avg(op)) for n, op in PROCESSING], "ms",
   "Average duration over 5 minutes." + IDLE)
ts("Slowest 5% (p95)", 12, 33, 12, [(n, p95(op)) for n, op in PROCESSING], "ms",
   "95% finish faster than this." + CAP + IDLE)

# --------------------------------------------------------------- web requests
row("Web requests", 41)
ts("Requests per second", 0, 42, 8, [
    ("{{class}}",
     "sum by (class) (label_replace("
     f"rate(traefik_service_requests_total{{{WEB}}}[5m]), "
     '"class", "${1}xx", "code", "([1-5]).."))')], "reqps",
   "Requests through Traefik, by response type. Calls made inside the cluster aren't "
   "included.", stack=True, overrides=[
       color("2xx", "green"), color("3xx", "blue"), color("4xx", "yellow"),
       color("5xx", "red")])
ts("Server error rate", 8, 42, 8, [
    ("5xx",
     f'100 * (sum(rate(traefik_service_requests_total{{{WEB}, code=~"5.."}}[5m])) '
     f"or vector(0)) / sum(rate(traefik_service_requests_total{{{WEB}}}[5m]))")],
   "percent", "Share of requests answered with a 5xx error.",
   overrides=[color("5xx", "red")])


def web_q(q):
    return (f"histogram_quantile({q}, sum by (le) "
            f"(rate(traefik_service_request_duration_seconds_bucket{{{WEB}}}[5m])))")


ts("Response time", 16, 42, 8,
   [("Median", web_q(0.5)), ("p95", web_q(0.95)), ("p99", web_q(0.99))], "s",
   "Estimated from Traefik's buckets (0.1, 0.3, 1.2 and 5 seconds), so treat it as a "
   "trend. Includes uploads and video, which are slow by nature. Anything over 5 seconds "
   "shows as 5.")

# ------------------------------------------------------- database and storage
row("Database and storage", 50)
INSIDE = " Timed inside Immich, so waiting for a free connection counts too."
ts("Average time", 0, 51, 12, [(n, avg(op)) for n, op in DB_STORAGE], "ms",
   "Average duration over 5 minutes." + INSIDE + IDLE)
ts("Slowest 5% (p95)", 12, 51, 12, [(n, p95(op)) for n, op in DB_STORAGE], "ms",
   "95% finish faster than this." + INSIDE + CAP + IDLE)


def link(title, url):
    return {"title": title, "url": url, "type": "link", "icon": "dashboard",
            "targetBlank": False, "includeVars": False, "keepTime": True, "tags": [],
            "asDropdown": False, "tooltip": ""}


def check():
    """Catch layout and query mistakes Grafana only reports in the browser."""
    ids = [p["id"] for p in panels]
    assert len(ids) == len(set(ids))
    cells = set()
    for p in panels:
        g = p["gridPos"]
        assert g["x"] + g["w"] <= 24, p["title"]
        mine = {(x, y) for x in range(g["x"], g["x"] + g["w"])
                for y in range(g["y"], g["y"] + g["h"])}
        assert not mine & cells, f"overlap: {p['title']}"
        cells |= mine
        refs = [t["refId"] for t in p.get("targets", [])]
        assert len(refs) == len(set(refs)), p["title"]


check()
dash = {
    "annotations": {"list": []}, "editable": True, "graphTooltip": 1,
    "schemaVersion": 39, "version": 1, "uid": "immich-performance",
    "title": "Immich Performance", "tags": ["immich", "photos", "performance"],
    "time": {"from": "now-6h", "to": "now"}, "refresh": "1m",
    "links": [link("Immich Library", "/d/immich-library"),
              link("Postgres", "/d/postgres-cluster?var-cluster=immich-postgres")],
    "templating": {"list": [DATASOURCE_VAR]}, "panels": panels,
}
body = "\n".join("    " + ln for ln in json.dumps(dash, indent=2).splitlines())
doc = (
    "---\n"
    "# Generated by scripts/monitoring/gen_immich_performance_dashboard.py. Edit the\n"
    "# generator, not this file.\n"
    "apiVersion: v1\n"
    "kind: ConfigMap\n"
    "metadata:\n"
    "  name: immich-performance-dashboard\n"
    "  namespace: monitoring\n"
    "  labels:\n"
    "    grafana_dashboard: \"1\"\n"
    "data:\n"
    "  immich-performance.json: |\n"
    f"{body}\n"
)
with open(OUT, "w") as f:
    f.write(doc)
print("wrote", OUT, f"({len(panels)} panels)")

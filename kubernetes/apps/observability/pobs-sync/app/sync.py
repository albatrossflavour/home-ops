"""Keep this cluster's Puppet Observability alert rules and boards current.

Nightly, straight into the cluster with no pull request (Tony's call,
2026-12-01). POBS is the source of truth for both, so git would only hold a
copy that goes stale, as the boards did from September to December 2026.

Alerts: the PrometheusRule the POBS daemon composes for this estate (R1168),
checked with promtool, then server-side applied as one object per rule group.
Objects for groups POBS no longer sends are deleted once the rest are applied.

Boards: every board on the lab's dashboard node, read through its anonymous
Grafana API, put through boards.py's guarded conversion, and written as one
ConfigMap each for Grafana's sidecar, in the "Puppet" folder. Boards that have
gone from the dashboard node are deleted, but only after a run that read and
converted boards without a fetch error, so an outage never empties the folder.
A board boards.py refuses keeps the copy it already has.

Any failure exits non-zero, which KubeJobFailed reports. Stdlib only.
"""

import json
import os
import re
import ssl
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# -I keeps the script's own directory off sys.path; boards.py sits beside it.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import boards

ALERTS_URL = os.environ.get(
    "POBS_ENDPOINT",
    "https://puppet.lab.albatrossflavour.com:10051/api/v1/alerts/prometheusrule",
)
LABELS = os.environ.get("POBS_LABELS", "prometheus=kube-prometheus,role=alert-rules")
GRAFANA = os.environ.get("BOARDS_GRAFANA", "https://dashboard.lab.albatrossflavour.com")
TLS_DIR = os.environ.get("TLS_DIR", "/tls")
PROMTOOL = os.environ.get("PROMTOOL", "/tools/promtool")
NAMESPACE = os.environ.get("NAMESPACE", "observability")
FOLDER = os.environ.get("BOARDS_FOLDER", "Puppet")
DRY_RUN = os.environ.get("DRY_RUN") == "1"
MANAGER = "pobs-sync"
# The dashboard node's datasource UIDs, mapped back onto the variables
# boards.py has a policy for. Anything else fails that board.
DATASOURCES = {
    "pobs-prometheus": "DS_PROMETHEUS",
    "pobs-loki": "DS_LOKI",
    "pobs-changes": "DS_YESOREYERAM_INFINITY_DATASOURCE",
}
BUILTIN_DATASOURCES = {"-- Grafana --", "grafana", "-- Mixed --", "-- Dashboard --"}
# Fewer boards than this from a clean read means something is wrong upstream,
# so nothing is deleted.
MIN_BOARDS = 10

SA = "/var/run/secrets/kubernetes.io/serviceaccount"


def lab_context():
    """TLS to the lab: the Puppet CA, plus the client cert POBS's API asks for."""
    ctx = ssl.create_default_context(cafile=f"{TLS_DIR}/ca.crt")
    ctx.load_cert_chain(f"{TLS_DIR}/tls.crt", f"{TLS_DIR}/tls.key")
    return ctx


def get(url, ctx):
    with urllib.request.urlopen(url, context=ctx, timeout=60) as r:
        return r.read()


def kube(method, path, body=None, content_type="application/json"):
    with open(f"{SA}/token") as f:
        token = f.read()
    req = urllib.request.Request(
        f"https://kubernetes.default.svc{path}",
        method=method,
        data=body.encode() if isinstance(body, str) else body,
        headers={"Authorization": f"Bearer {token}", "Content-Type": content_type},
    )
    ctx = ssl.create_default_context(cafile=f"{SA}/ca.crt")
    with urllib.request.urlopen(req, context=ctx, timeout=60) as r:
        return json.load(r)


def apply(path, body):
    """Server-side apply; YAML and JSON bodies both work."""
    if DRY_RUN:
        print(f"dry run: would apply {path}")
        return
    kube(
        "PATCH",
        f"{path}?fieldManager={MANAGER}&force=true",
        body,
        "application/apply-patch+yaml",
    )


# ----------------------------------------------------------------- alerts


def rules_document(prometheusrule):
    """The rule groups as a plain rules file promtool accepts.

    The writer emits `spec:` at column 0 with everything under it indented two
    spaces, so dropping the envelope is a dedent, not a YAML parse.
    """
    lines = prometheusrule.decode().splitlines()
    start = lines.index("spec:") + 1
    body = lines[start:]
    assert all(not ln or ln.startswith("  ") for ln in body), (
        "unexpected layout under spec:"
    )
    return "\n".join(ln[2:] for ln in body) + "\n"


def split_groups(prometheusrule, name):
    """One PrometheusRule per rule group, as {object name: YAML}."""
    head, body = prometheusrule.decode().split("\nspec:\n  groups:\n")
    groups = re.split(r"^(?=  - name: )", body, flags=re.MULTILINE)
    assert groups.pop(0) == "", "unexpected layout under groups:"
    objects = {}
    for group in groups:
        group_name = re.match(r"  - name: (\S+)\n", group).group(1)
        suffix = re.sub(r"[^a-z0-9-]+", "-", group_name.removeprefix("pobs-").lower())
        obj = f"{name}-{suffix.strip('-')}"
        assert obj not in objects, f"two rule groups map to {obj}"
        meta = head.replace(f"\n  name: {name}\n", f"\n  name: {obj}\n")
        objects[obj] = f"{meta}\nspec:\n  groups:\n{group}"
    assert objects, "no rule groups"
    return objects


def sync_alerts(ctx):
    if os.environ.get("RULES_FILE"):
        rule = Path(os.environ["RULES_FILE"]).read_bytes()
    else:
        rule = get(f"{ALERTS_URL}?{urllib.parse.urlencode({'labels': LABELS})}", ctx)
    name = re.search(r"^  name: (\S+)$", rule.decode(), re.MULTILINE).group(1)
    with tempfile.NamedTemporaryFile(
        "w", suffix=".yaml", dir="/tmp", delete=False
    ) as f:
        f.write(rules_document(rule))
    subprocess.run([PROMTOOL, "check", "rules", f.name], check=True)
    # The operator refuses a PrometheusRule over 512 KiB, which the whole set is.
    path = f"/apis/monitoring.coreos.com/v1/namespaces/{NAMESPACE}/prometheusrules"
    objects = split_groups(rule, name)
    for obj, body in objects.items():
        apply(f"{path}/{obj}", body)
    print(f"alerts: {len(objects)} rule groups applied")
    for item in kube("GET", path)["items"]:
        stale = item["metadata"]["name"]
        if stale not in objects and (stale == name or stale.startswith(f"{name}-")):
            print(f"alerts: {stale} not in the current rules, deleting")
            if not DRY_RUN:
                kube("DELETE", f"{path}/{stale}")


# ----------------------------------------------------------------- boards


def to_variables(board, name):
    """Point the board's real datasource UIDs back at boards.py's variables."""
    text = json.dumps(board)
    for uid in set(re.findall(r'"uid": "([^"$]*)"', text)) | set(
        re.findall(r'"datasource": "([^"$]*)"', text)
    ):
        if uid in DATASOURCES or uid in BUILTIN_DATASOURCES or not uid:
            continue
        # Panel and board UIDs live under "uid" too, so only refuse one that a
        # datasource reference actually uses.
        if (
            re.search(r'"datasource": \{[^{}]*"uid": "' + re.escape(uid) + '"', text)
            or f'"datasource": "{uid}"' in text
        ):
            raise boards.BoardError(
                f"{name}: datasource {uid} has no policy here; add it to DATASOURCES"
            )
    for uid, var in DATASOURCES.items():
        text = text.replace(f'"{uid}"', '"${' + var + '}"')
    return json.loads(text)


def configmap_name(uid):
    return "pobs-board-" + re.sub(r"[^a-z0-9-]+", "-", uid.lower()).strip("-")[:200]


def fetch_boards(ctx):
    found = json.loads(get(f"{GRAFANA}/api/search?type=dash-db&limit=5000", ctx))
    for hit in found:
        yield (
            hit["uid"],
            json.loads(get(f"{GRAFANA}/api/dashboards/uid/{hit['uid']}", ctx))[
                "dashboard"
            ],
        )


def sync_boards(ctx):
    written, refused, failed = set(), set(), []
    for uid, board in fetch_boards(ctx):
        board.pop("id", None)
        board.pop("version", None)
        try:
            board = to_variables(board, uid)
            path = Path(f"/tmp/{uid}.json")
            path.write_text(json.dumps(board))
            board, stats = boards.process(
                path, boards.DEFAULT_DROP, boards.DEFAULT_VARS, boards.DEFAULT_UID
            )
            if stats["dropped"] and stats["after"] < boards.MIN_PANELS:
                print(
                    f"boards: {uid} skipped, {stats['after']} panels left after dropping Loki and Infinity"
                )
                continue
        except boards.BoardError as e:
            refused.add(configmap_name(uid))
            failed.append(str(e))
            continue
        name = configmap_name(uid)
        cm = {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {
                "name": name,
                "namespace": NAMESPACE,
                "labels": {
                    "grafana_dashboard": "1",
                    "app.kubernetes.io/managed-by": MANAGER,
                },
                "annotations": {"grafana_folder": FOLDER},
            },
            "data": {f"{name}.json": json.dumps(board, separators=(",", ":"))},
        }
        apply(f"/api/v1/namespaces/{NAMESPACE}/configmaps/{name}", json.dumps(cm))
        written.add(name)
    print(f"boards: {len(written)} written, {len(failed)} refused")
    for reason in failed:
        print(f"boards: refused {reason}")

    if len(written) < MIN_BOARDS:
        raise SystemExit(f"boards: only {len(written)} converted, so nothing deleted")
    existing = kube(
        "GET",
        f"/api/v1/namespaces/{NAMESPACE}/configmaps?labelSelector=app.kubernetes.io/managed-by%3D{MANAGER}",
    )
    for item in existing["items"]:
        stale = item["metadata"]["name"]
        if stale in refused:
            print(f"boards: {stale} kept at its last good copy")
        elif stale not in written:
            print(f"boards: {stale} gone from the dashboard node, deleting")
            if not DRY_RUN:
                kube("DELETE", f"/api/v1/namespaces/{NAMESPACE}/configmaps/{stale}")
    return not failed


def main():
    ctx = lab_context()
    ok = True
    try:
        sync_alerts(ctx)
    except Exception as e:  # noqa: BLE001 - report and carry on to the boards
        print(f"alerts: FAILED {e}", file=sys.stderr)
        ok = False
    try:
        ok = sync_boards(ctx) and ok
    except Exception as e:  # noqa: BLE001
        print(f"boards: FAILED {e}", file=sys.stderr)
        ok = False
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()

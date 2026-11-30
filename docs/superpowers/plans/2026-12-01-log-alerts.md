# Log Pattern Paging Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Page through the existing Alertmanager when a machine hangs on its storage, using two LogsQL rules evaluated by `vmalert` against VictoriaLogs.

**Architecture:** A new Flux app `kubernetes/apps/observability/vmalert-logs/` runs the `victoria-metrics-alert` chart with `-rule.defaultRuleType=vlogs`, its datasource pointed at VictoriaLogs and its notifier at Alertmanager. The rules live in the HelmRelease values. A ServiceMonitor and one Prometheus rule catch vmalert itself failing.

**Tech Stack:** Flux, Helm chart `oci://ghcr.io/victoriametrics/helm-charts/victoria-metrics-alert` 0.54.0 (vmalert v1.157.0), VictoriaLogs v1.55.0, kube-prometheus-stack Alertmanager.

**Spec:** `/Users/tgreen/Brain/projects/backup-report.md`, section "Paging" (approved 2026-12-01).

## Global Constraints

- Two rules only to start: kernel `blocked for more than`, and NFS `not responding`. Add more only when something real slips through
- Sources: Talos (fields `node`, `app=kernel`), the Proxmox hosts and PBS (journald, fields `_HOSTNAME`, `SYSLOG_IDENTIFIER=kernel`). Hostnames differ by source, so each rule builds one `host` label with `format "<_HOSTNAME><node><hostname>" as host`
- Alerts go to the existing Alertmanager (`http://kube-prometheus-stack-alertmanager.observability.svc:9093`) with `severity: critical`, which its default route sends to Pushover
- Datasource `http://victoria-logs.observability.svc:9428`
- Checked against Prometheus on 2026-12-01: no existing alert covers hung tasks or NFS timeouts. `ProxmoxStorageDown` can fire for the same event, as the effect rather than the cause; both page, which is accepted
- Follow the repo's app layout (see `victoria-logs/`: `ks.yaml`, `repositories/`, `app/`), and add both ks files to `kubernetes/apps/observability/kustomization.yaml`
- Commit straight to `main` like the rest of this repo's homelab work. Commit messages through `~/.claude/skills/tony-voice/voicecheck.py`, no Claude attribution trailers
- No secrets: nothing here needs one

## Review Focus

- A rule whose query returns nothing because a field name is wrong looks exactly like a quiet night. Each rule's LogsQL is proven against the real 2026-12-01 03:49 event before it ships
- One hang logs many lines across a few minutes; it must page once per host, not once per line
- vmalert down, or its queries erroring, must itself alert, or the paging silently stops
- The synthetic test line must not leave an alert firing afterwards

---

### Task 1: Prove the two queries against the 03:49 event

**Files:** none (queries are carried into Task 2)

- [ ] **Step 1:** Run each rule's query over the window `_time:[2026-11-30T16:45:00Z, 2026-11-30T16:55:00Z]` against `http://192.168.8.26:9428/select/logsql/query`:
  - Hung task: `"blocked for more than" | format "<_HOSTNAME><node><hostname>" as host | stats by (host) count() as lines`
  - NFS: `"nfs:" "not responding" | format "<_HOSTNAME><node><hostname>" as host | stats by (host) count() as lines`

  Expected: the hung-task query returns `host=pbs`; the NFS query returns at least `host=aching`. A row with an empty `host` means a source with a different hostname field: find it and add it to `format`.
- [ ] **Step 2:** Run both over `_time:24h` before 16:45 that day. Expected: nothing, or only the 23:50 line on 2026-11-29 for NFS. Anything else is noise to look at before it pages.

### Task 2: vmalert app with the rules

**Files:**

- Create: `kubernetes/apps/observability/vmalert-logs/ks.yaml`, `repositories/{ks.yaml,kustomization.yaml,ocirepository.yaml}`, `app/{kustomization.yaml,helmrelease.yaml,prometheusrule.yaml}`
- Modify: `kubernetes/apps/observability/kustomization.yaml`

**Interfaces:**

- HelmRelease values: `server.datasource.url`, `server.notifier.alertmanager.url`, `server.extraArgs: {rule.defaultRuleType: vlogs}`, `server.config.alerts.groups` with one group `log-patterns`, `interval: 1m`, and the two rules:
  - `HostHungOnStorage`: expr `_time:5m <hung-task query from Task 1>`, labels `severity: critical`, summary naming `{{ $labels.host }}`, description saying the kernel blocked a task for over 2 minutes, usually NFS to Luggage, and pointing at `hostname:... OR node:...` in VictoriaLogs
  - `NfsServerNotResponding`: same shape with the NFS query
  - Both `for: 0s`; a page per `host`, because `stats by (host)` gives one series per host
- `serviceMonitor.enabled: true`
- `app/prometheusrule.yaml`: `VmalertLogsDown` (`up{job=~".*vmalert.*"} == 0` for 10m) and `VmalertLogsRuleErrors` (`increase(vmalert_execution_errors_total[15m]) > 0`), both `severity: critical`. Use the job label the ServiceMonitor actually produces

- [ ] **Step 1:** Write the files, then `kubectl kustomize kubernetes/apps/observability/vmalert-logs/app` and `flux-local` or `kustomize build` the observability tree. Expected: renders with no errors.
- [ ] **Step 2:** Commit and push, reconcile `vmalert-logs-repositories` then `vmalert-logs`. Expected: HelmRelease Ready, pod Running.
- [ ] **Step 3:** `kubectl -n observability port-forward` to vmalert and read `/api/v1/rules`. Expected: both rules, `health: ok`, no `lastError`. Prometheus target for vmalert is up.

### Task 3: End-to-end page, then clean up

- [ ] **Step 1:** Tell Tony a test page is coming. Write one line to VictoriaLogs' jsonline endpoint (Content-Type `application/stream+json`): `{"_msg":"INFO: task test-page:1 blocked for more than 122 seconds. (synthetic test, ignore)","hostname":"vmalert-test","_time":"<now>"}` with `_stream_fields=hostname`.
- [ ] **Step 2:** Expected: within 2 minutes vmalert shows `HostHungOnStorage{host="vmalert-test"}` firing, Alertmanager has it, and Tony confirms the Pushover page. Then, after 5 minutes, it resolves on its own. If it doesn't resolve, find out why before finishing.
- [ ] **Step 3:** Update the vault: `projects/backup-report.md` "Paging" section (built, rule names, home-ops commit), `projects/central-logging.md` (phase 2 paging done), `research/backups.md` "How you'd know it broke" (the two log pages). Lint from `~/Brain`.

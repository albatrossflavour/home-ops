# Central logging implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One VictoriaLogs store in the cluster that receives logs from Luggage, the Proxmox hosts, PBS, Ponder, the three piholes, UniFi, the six Talos nodes, and every pod, kept 90 days and searchable in its own UI and in Grafana.

**Architecture:** VictoriaLogs single node in `observability`, on a static NFS PV from Luggage volume1. Syslog and journald arrive on a LoadBalancer at `192.168.8.26`. A Vector DaemonSet ships pod logs and receives each Talos node's JSON log stream on a hostPort, so every node sends to its own local Vector.

**Tech Stack:** Flux, the official `victoria-logs-single` and `vector` Helm charts as OCIRepositories, Cilium LB IPAM, topf for Talos 1.14, Grafana's `victoriametrics-logs-datasource` plugin, kube-prometheus-stack.

**Spec:** `~/Brain/projects/central-logging.md` (approved 2026-11-30).

## Global Constraints

- Retention `-retentionPeriod=90d`
- Storage: NFS `192.168.1.22:/volume2/apps/syslog` (the `apps` share's existing export, `192.168.8.0/24`, all_squash to 1024). Static PV `victoria-logs-vol2` and PVC like `kubernetes/apps/observability/thanos/app/pvc.yaml`, 50Gi, `Retain`
- Syslog and journald address `192.168.8.26`, set with the `io.cilium/lb-ipam-ips` annotation. Ping it immediately before the first apply; if it answers, stop and pick another
- Syslog on UDP and TCP 514 at the Service, an unprivileged port in the pod
- The UI only on the `internal` ingress class, as `logs.${SECRET_DOMAIN}`
- Not on Ceph unless the Task 1 NFS test fails
- Logs are not backed up: no volsync, no Backrest
- Images pinned by digest, as everywhere else in home-ops
- Nothing secret in home-ops (public repo)
- Commit messages in Tony's voice through `~/.claude/skills/tony-voice/voicecheck.py`, no Claude attribution lines, pushed straight to `main`
- Talos changes through topf only (`kubernetes/bootstrap/talos/topf`), one node at a time with `task talos:maintenance:apply-config`, workers first, control-plane etcd followers next, the leader last, checking each node is Ready and etcd healthy before the next

## Review Focus

1. Syslog timestamps in the wrong zone: Luggage, the piholes, and UniFi send local time (AEDT) without an offset in RFC 3164. Expect entries to show at the real time, not 11 hours off. Pinned in Task 2 and Task 6 by comparing a fresh test line's `_time` with `date -u`
2. UDP syslog dropping silently. Expect TCP where the sender supports it. Pinned in Task 2 (Luggage on TCP) and Task 6
3. A Talos node booting before its Vector pod is up loses those boot logs. Expect that, and accept it: the design doesn't ask for boot logs. Recorded in Task 4's notes, no test
4. The NFS volume filling. Expect the alert at 85% before VictoriaLogs stops accepting writes. Pinned in Task 8 by checking the rule expression returns the PVC's usage
5. Stream-field cardinality: making every pod or every syslog `procid` its own stream bloats the index. Expect streams per source host and app, not per process. Pinned in Task 2 and Task 3 by checking the stream count after a day stays in the hundreds

---

### Task 1: VictoriaLogs on NFS, and the NFS test

**Files:**

- Create: `kubernetes/apps/observability/victoria-logs/ks.yaml`, `.../repositories/{ks.yaml,kustomization.yaml,ocirepository.yaml}`, `.../app/{kustomization.yaml,helmrelease.yaml,pvc.yaml}`
- Modify: `kubernetes/apps/observability/kustomization.yaml` (add `./victoria-logs/ks.yaml`)

**Interfaces:**

- Produces: Service `victoria-logs-server` (or the chart's actual name, record it) on port 9428 in `observability`. HTTP ingest at `/insert/jsonline`, query at `/select/logsql/query`, UI at `/select/vmui/`

Steps:

- [x] **Step 1:** Tony created `apps/syslog` (`/volume2/apps/syslog`), covered by the `apps` export
- [ ] **Step 2:** Write the files. Layout copies `thanos/` (separate `-repositories` Kustomization, `dependsOn` it). OCIRepository `oci://ghcr.io/victoriametrics/helm-charts/victoria-logs-single`, latest chart tag at build time. Values: `server.retentionPeriod: 90d` (check the chart version's key name), `server.persistentVolume.existingClaim: victoria-logs-vol2`, ingress on class `internal` with the `external-dns.alpha.kubernetes.io/target: internal.${SECRET_DOMAIN}` annotation the thanos release uses. PV `victoria-logs-vol2`, NFS `192.168.1.22:/volume2/apps/syslog`, with a header comment saying why NFS, and that it moves with `apps` to volume1 as a fresh PV (two lines, pointing at the spec)
- [ ] **Step 3:** `kubectl kustomize kubernetes/apps/observability/victoria-logs/app | flux envsubst | kubectl apply -n observability --dry-run=server -f -`, expecting no errors
- [ ] **Step 4:** Commit, push, `flux reconcile ks victoria-logs -n flux-system --with-source`. Expect the pod Ready
- [ ] **Step 5 (the NFS test):** post 1,000 test lines to `/insert/jsonline` tagged `_stream_fields=test`, restart the pod, then query `{test="nfs-check"} | count()`. Expect 1000 after the restart, and `kubectl logs` shows no `fsync`, `flock`, or `cannot` errors. If it fails, change the PV to a `ceph-block` PVC, rerun, and tell Tony before carrying on

### Task 2: Syslog in, Luggage first

**Files:**

- Create: `kubernetes/apps/observability/victoria-logs/app/service-syslog.yaml`
- Modify: `.../app/helmrelease.yaml` (syslog listener args), `.../app/kustomization.yaml`

**Interfaces:**

- Consumes: Task 1's pod and labels
- Produces: `192.168.8.26` with UDP and TCP 514 (syslog) and TCP 9428 (HTTP ingest for journald), DNS `syslog.${SECRET_DOMAIN}` through external-dns

Steps:

- [ ] **Step 1:** Add listener args via `server.extraArgs`: `syslog.listenAddr.tcp: ":5514"`, `syslog.listenAddr.udp: ":5514"`, and a stream-fields setting of `hostname,app_name` (JSON-array syntax per the chart version). If the version supports a syslog timezone flag, set it to `Australia/Sydney` for RFC 3164 senders
- [ ] **Step 2:** LoadBalancer Service with `io.cilium/lb-ipam-ips: "192.168.8.26"`, ports 514/UDP and 514/TCP to 5514, 9428/TCP to 9428. Ping `192.168.8.26` first and stop if it answers
- [ ] **Step 3:** Dry-run, commit, push, reconcile. Expect `kubectl -n observability get svc` to show `192.168.8.26`
- [ ] **Step 4:** From hex: `logger -n 192.168.8.26 -P 514 -T "syslog-check $(date +%s)"`, then query `"syslog-check"`. Expect one hit with `_time` within a minute of `date -u`
- [ ] **Step 5:** Tony points Luggage's Log Center at `192.168.8.26`, TCP 514, IETF format. Expect Luggage lines within five minutes, with `_time` matching real time (Review Focus 1)

### Task 3: Vector for pod logs and the Talos receiver

**Files:**

- Create: `kubernetes/apps/observability/vector/{ks.yaml,repositories/...,app/{kustomization.yaml,helmrelease.yaml}}`
- Modify: `kubernetes/apps/observability/kustomization.yaml`

**Interfaces:**

- Consumes: Task 1's `/insert/jsonline` at `http://<victoria-logs service>.observability.svc:9428`
- Produces: on every node, hostPort TCP 6050 (Talos service logs, JSON lines) and TCP 6051 (Talos kernel logs, JSON lines), for Task 4

Steps:

- [ ] **Step 1:** Vector chart as an Agent DaemonSet, tolerating the control-plane taint if one exists. Sources: `kubernetes_logs`; `socket` TCP 6050 and 6051 with `json` decoding, tagging `source=talos-service` and `source=talos-kernel` and the node name. One sink to VictoriaLogs' `/insert/jsonline` with `_stream_fields` of namespace, pod's app label, container (pods) and node, source (Talos). Not per pod name (Review Focus 5)
- [ ] **Step 2:** Check Cilium allows hostPorts with `kubeProxyReplacement: true`. If not, use `hostNetwork: true` and bind the two sockets to the node IP
- [ ] **Step 3:** Dry-run, commit, push, reconcile. Expect six Vector pods Ready
- [ ] **Step 4:** Query `{namespace="observability"} | count()` over five minutes. Expect a non-zero count. After a day, `/select/logsql/streams` should list hundreds of streams, not thousands
- [ ] **Step 5:** From a node's network, `nc -z 192.168.8.11 6050` (via a debug pod on the host network). Expect it to connect

### Task 4: Talos node logs

**Files:**

- Create: `kubernetes/bootstrap/talos/topf/all/27-logging.yaml.tpl`

**Interfaces:**

- Consumes: Task 3's hostPorts 6050 and 6051 on `{{ .Node.IP }}`

Steps:

- [ ] **Step 1:** Write the patch for Talos 1.14: service logs as `machine.logging.destinations` with `endpoint: tcp://{{ .Node.IP }}:6050`, `format: json_lines`, and kernel logs as a `KmsgLogConfig` document to `tcp://{{ .Node.IP }}:6051`. Check both against the 1.14 config reference first, since 1.14 moved many settings into separate documents
- [ ] **Step 2:** `cd kubernetes/bootstrap/talos/topf && SOPS_AGE_KEY_FILE=../../../../age.key topf apply --dry-run`. Expect a diff on all six nodes adding only the logging settings
- [ ] **Step 3:** Commit and push, and let the `Talhelper` CI check pass (it runs `talosctl validate`)
- [ ] **Step 4:** Apply one node at a time with `task talos:maintenance:apply-config node=<host> ip=<ip>`: workers `wuffles` (`.13`) and the other two workers first, then control-plane followers, the etcd leader last. After each: node `Ready`, `talosctl etcd status` healthy, and the node's logs arrive (`{node="<host>",source="talos-service"}` non-zero within two minutes)
- [ ] **Step 5:** Note in the spec's log: boot logs from before Vector starts on a node aren't captured (Review Focus 3)

### Task 5: Proxmox hosts and PBS

**Files:**

- Modify: `~/Brain/research/proxmox.md` (record what was installed and where, since nothing manages these hosts)

Steps:

- [ ] **Step 1:** Confirm VictoriaLogs' journald ingest path (`/insert/journald`) in the deployed version. If it isn't there, use `apt install rsyslog` with a forward to `192.168.8.26:514` TCP instead, and skip Step 2
- [ ] **Step 2:** On `ankh` first: `apt install systemd-journal-remote`, set `URL=http://192.168.8.26:9428/insert/journald` in `/etc/systemd/journal-upload.conf`, enable `systemd-journal-upload`. Expect `{hostname="ankh"}` lines within two minutes. Then `morpork`, `stolat`, and PBS the same way
- [ ] **Step 3:** Record each host's change in `research/proxmox.md`

### Task 6: Ponder, the piholes, and UniFi

Steps:

- [ ] **Step 1:** Find what manages Ponder's `/etc/rsyslog.d` (Puppet or chezmoi; check both). Add a forward file there, `*.* @@192.168.8.26:514`, and apply through that tool. Expect `{hostname="ponder"}` lines
- [ ] **Step 2:** On each pihole (`192.168.9.2` to `.4`): the same forward file in `/etc/rsyslog.d/`, then `systemctl restart rsyslog`. Expect lines from all three, with `_time` matching real time (Review Focus 1)
- [ ] **Step 3:** Tony sets the UniFi controller's remote syslog to `192.168.8.26`, port 514. Expect UniFi lines within ten minutes

### Task 7: Grafana

**Files:**

- Modify: `kubernetes/apps/observability/grafana/app/helmrelease.yaml` (the `plugins:` list near line 510, and the `datasources:` block near line 88)

Steps:

- [ ] **Step 1:** Add `victoriametrics-logs-datasource` to `plugins:`, and a data source named `VictoriaLogs`, type `victoriametrics-logs-datasource`, uid `victorialogs`, URL `http://<victoria-logs service>.observability.svc:9428`
- [ ] **Step 2:** Dry-run, commit, push, reconcile. In Grafana Explore, pick `VictoriaLogs` and run `* | limit 10`. Expect ten lines

### Task 8: Watching the watcher

**Files:**

- Create: `kubernetes/apps/observability/victoria-logs/app/prometheusrule.yaml`
- Modify: `.../app/helmrelease.yaml` (the chart's ServiceMonitor switch), `.../app/kustomization.yaml`

Steps:

- [ ] **Step 1:** Turn on the chart's ServiceMonitor. Check `vl_rows_ingested_total` appears in Prometheus
- [ ] **Step 2:** Rules: `VictoriaLogsDown` (no `up` for the target for 5m), `VictoriaLogsNoIngest` (`increase(vl_rows_ingested_total[30m]) == 0`), `VictoriaLogsVolumeFilling` (the PVC's `kubelet_volume_stats_used_bytes / kubelet_volume_stats_capacity_bytes > 0.85` for 15m; if NFS PVCs report no kubelet stats, use Luggage's node-exporter on `/volume1` at 85% instead and say so in the rule's description). Check metric names against what Step 1 shows before writing them
- [ ] **Step 3:** Run each expression in Prometheus. Expect `VictoriaLogsDown` and `NoIngest` to return nothing, and the volume expression to return the current fraction (Review Focus 4)
- [ ] **Step 4:** Commit, push, reconcile. Expect the rules loaded with no evaluation errors

### Task 9: Close out

Steps:

- [ ] **Step 1:** Update `~/Brain/projects/central-logging.md` (status, what was built, commit hashes, anything changed from the design) and `research/luggage.md` (Log Center now forwards, `syslog` share due for deletion a week after Task 2 Step 5)
- [ ] **Step 2:** A week after Luggage starts forwarding, Tony stops Log Center's local archive and deletes the `syslog` share

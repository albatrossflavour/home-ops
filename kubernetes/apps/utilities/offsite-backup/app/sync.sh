#!/bin/sh
# Copy the NAS MinIO's buckets to Backblaze B2, object for object, through
# MinIO's S3 API. MinIO's on-disk format (a directory per object with xl.meta)
# is useless without a MinIO to read it, so copying /volume2/k3sminio at the
# file level would not give a usable offsite copy. This copies the objects
# themselves, so the copy in B2 is a normal bucket again.
#
# volsync isn't copied here: its offsite ReplicationSources write straight to
# B2 (templates/volsync/offsite.yaml). This covers what volsync can't:
# CloudNativePG's barman backups, the terraform and resume buckets, and hex's
# restic repo on the NAS MinIO.
#
# `rclone sync` mirrors deletions, so barman's retention cleanup is mirrored too
# and B2 doesn't grow without bound. The undo
# for anything going wrong at the source is the B2 bucket's lifecycle rule
# keeping prior versions for 30 days. That rule is not optional.
#
# Remotes come from RCLONE_CONFIG_* environment variables (see the
# ExternalSecret): nasminio (Luggage's MinIO, read-only offsite-reader user),
# b2, offsite (alias for the bucket), and offsitecrypt (rclone crypt over
# offsite:crypt).
set -u

flags="--fast-list --transfers 8 --checkers 16 --stats-one-line --stats 5m --log-level INFO"
failed=0

copy_bucket() {
  echo "== $(date -u +%FT%TZ) $1 -> $2"
  # shellcheck disable=SC2086
  rclone sync "$1" "$2" $flags || { echo "!! $1 failed"; failed=1; }
}

# hex's restic repo is already encrypted, so it goes as-is and stays directly
# restorable: restic -r s3:https://<b2 s3 endpoint>/<bucket>/nasminio/hex
copy_bucket nasminio:hex offsite:nasminio/hex
copy_bucket nasminio:resume offsite:k3sminio/resume

# Not encrypted at rest. Terraform state carries secrets, CNPG backups carry
# whole databases.
# CloudNativePG has backed up to the NAS MinIO since 2026-11-30. The B2 path
# keeps its old k3sminio/ prefix so nothing had to be uploaded again.
copy_bucket nasminio:cloudnative-pg offsitecrypt:k3sminio/cloudnative-pg
copy_bucket nasminio:terraform offsitecrypt:k3sminio/terraform

# Deliberately not copied: thanos (about 196 GB of metrics that can be
# regrown), and both MinIOs' volsync buckets (volsync goes to B2 itself).

echo "== $(date -u +%FT%TZ) done, failed=$failed"

# Bucket usage for the Offsite backups board. B2's S3 API has no size call, so
# this lists the bucket (about 55k objects, 30s). Failure here never fails the job.
size_of() {
  rclone size "$@" --fast-list --json 2>/dev/null |
    sed -n 's/.*"count":\([0-9]*\),"bytes":\([0-9]*\).*/\1 \2/p'
}
metrics=/tmp/b2-metrics.txt
: > "$metrics"
for prefix in $(rclone lsf offsite: --dirs-only 2>/dev/null | tr -d /); do
  # shellcheck disable=SC2046 # splitting "count bytes" is the point
  set -- $(size_of "offsite:$prefix")
  [ $# -eq 2 ] || continue
  echo "offsite_b2_objects{prefix=\"$prefix\"} $1" >> "$metrics"
  echo "offsite_b2_bytes{prefix=\"$prefix\"} $2" >> "$metrics"
done
# Old versions held by the 30-day lifecycle rule are billed too.
# shellcheck disable=SC2046
set -- $(size_of offsite: --s3-versions)
[ $# -eq 2 ] && echo "offsite_b2_billed_bytes $2" >> "$metrics"
echo "offsite_b2_size_timestamp_seconds $(date +%s)" >> "$metrics"
wget -q -O- --post-file="$metrics" \
  http://cert-expiry-pushgateway.kube-system.svc.cluster.local:9091/metrics/job/offsite-backup >/dev/null ||
  echo "!! pushing B2 sizes failed"
cat "$metrics"

exit "$failed"

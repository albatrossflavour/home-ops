# Talos service logs (machined, kubelet, etcd, containerd...) go to the Vector
# pod on this same node, on hostPort 6050 (kubernetes/apps/observability/vector).
# Boot logs from before Vector starts on the node are not captured.
machine:
  logging:
    destinations:
      - endpoint: tcp://{{ .Node.IP }}:6050/
        format: json_lines

# Kernel messages (NFS "not responding", disk I/O errors) aren't part of the
# service log stream above; they need their own sink, to Vector's hostPort 6051.
apiVersion: v1alpha1
kind: KmsgLogConfig
name: vector
url: tcp://{{ .Node.IP }}:6051/

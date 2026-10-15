# lowmem: same machines and links as hetero-4, but memory limits small enough that
# the model no longer fits in the cluster's RAM. Weights stream from disk, which is
# the case where prompt pipelining risks disk contention (prima.cpp's reason for
# processing one micro-batch at a time).

model     = "Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf"
model_url = "https://huggingface.co/bartowski/Meta-Llama-3.1-8B-Instruct-GGUF/resolve/main/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf"

nodes = [
  { name = "desktop", instance = "m7i-flex.large", ram_limit = "1536m", cpus = 2, disk_mbps = 400, net_delay_ms = 3, net_mbit = 610 },
  { name = "laptop1", instance = "m7i-flex.large", ram_limit = "1g", cpus = 2, disk_mbps = 250, net_delay_ms = 5, net_mbit = 500 },
  { name = "laptop2", instance = "c7i-flex.large", ram_limit = "1g", cpus = 2, disk_mbps = 200, net_delay_ms = 5, net_mbit = 450 },
  { name = "phone", instance = "t3.small", ram_limit = "768m", cpus = 1, disk_mbps = 125, net_delay_ms = 7, net_mbit = 320 },
]

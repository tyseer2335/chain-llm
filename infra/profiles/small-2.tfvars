# small-2: cheapest working cluster, for checking that the AWS setup works
# (~$0.10/hour while running). Two nodes and a small model that downloads in seconds.

model     = "qwen2.5-1.5b-instruct-q4_k_m.gguf"
model_url = "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf"

nodes = [
  { name = "desktop", instance = "c7i-flex.large", ram_limit = "3g", cpus = 2, disk_mbps = 250, net_delay_ms = 3, net_mbit = 610 },
  { name = "phone", instance = "t3.small", ram_limit = "1g", cpus = 1, disk_mbps = 125, net_delay_ms = 7, net_mbit = 320 },
]

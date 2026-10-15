# hetero-4: default cluster for dev and prod.
#
# Four nodes loosely modelled on the paper's home cluster (one desktop, two laptops,
# one phone). Instance types are the ones AWS Free Plan accounts may launch
# (aws ec2 describe-instance-types --filters Name=free-tier-eligible,Values=true):
#   m7i-flex.large  2 vCPU, 8 GiB     c7i-flex.large  2 vCPU, 4 GiB     t3.small  2 vCPU, 2 GiB
# "flex" and t3 instances guarantee only part of their CPU when busy for long, so
# repeat measurements and report variance. The limits below make the nodes differ
# more, like home devices. Links follow the paper's Wi-Fi measurements
# (3-7 ms latency, 320-610 Mbps). Rank 0 (first entry) is the master.
#
#   ram_limit     container memory limit (page cache counts, so low limits force the
#                 model's weights to stream from disk)
#   cpus          container CPU limit
#   disk_mbps     disk read limit; EBS throughput is provisioned to match
#   net_delay_ms  added delay on ring traffic this node sends
#   net_mbit      bandwidth cap on ring traffic this node sends

model     = "Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf"
model_url = "https://huggingface.co/bartowski/Meta-Llama-3.1-8B-Instruct-GGUF/resolve/main/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf"

nodes = [
  { name = "desktop", instance = "m7i-flex.large", ram_limit = "6g", cpus = 2, disk_mbps = 400, net_delay_ms = 3, net_mbit = 610 },
  { name = "laptop1", instance = "m7i-flex.large", ram_limit = "5g", cpus = 2, disk_mbps = 250, net_delay_ms = 5, net_mbit = 500 },
  { name = "laptop2", instance = "c7i-flex.large", ram_limit = "3g", cpus = 2, disk_mbps = 200, net_delay_ms = 5, net_mbit = 450 },
  { name = "phone", instance = "t3.small", ram_limit = "1g", cpus = 1, disk_mbps = 125, net_delay_ms = 7, net_mbit = 320 },
]

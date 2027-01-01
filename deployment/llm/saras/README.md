# llm (saras): the local RAG and image endpoint

VM 220 `llm` on saras (Ubuntu 24.04) owns the RTX 3060 (12 GB) by PCIe
passthrough and serves the Obsidian vault chat and embeddings through
[llama-swap](https://github.com/mostlygeek/llama-swap) in front of llama.cpp's
`llama-server`. It listens on port 8080, reachable on the tailnet only (ufw),
and litellm on gliese routes `local-saras`, `local-saras-embed`,
`local-saras-image` and `local-saras-image-qwen` to it. Images come from stable-diffusion.cpp's `sd-server`,
behind the same llama-swap.

| File | Installed as |
| ---- | ------------ |
| `llama-swap.yaml` | `/etc/llama-swap/config.yaml` (llama-swap reloads it on change) |
| `llama-swap.service` | the systemd unit, as user `llm` |
| `models.yml` | the model files, pinned to a Hugging Face commit and sha256 |
| `nvidia-smi-textfile*` | GPU power, P-state and VRAM for node_exporter, every 15 s |

Apply with `make configure-llm-host` (`playbooks/configure-llm-host.yml`).

## Models

`chat` and `embed` stay loaded (`ttl: 0`, preloaded at start). The image models
load on demand and unload after 2 minutes without use:

- **chat**: Qwen3.5-9B Q6_K, 48k context, q8_0 KV cache, thinking off.
- **embed**: Qwen3-Embedding-0.6B Q8_0, 1024 dimensions, 4 slots of 2048 tokens.
- **image**: FLUX.3 Klein Q6_K, 16 steps.
- **image-qwen**: Qwen-Image-2.1 Turbo Q6_K, 8 steps.

`chat` and `embed` together use about 9.5 GiB of the 12 GiB. To change a model, add it to
`models.yml`, change `llama-swap.yaml`, and run the playbook. A new embedding
model needs a full re-index of the vault in Copilot.

## Why these models (measured 2026-12-26, llama.cpp b13468)

Prefill and generation (`llama-bench`, flash attention, q8_0 KV):

| Model | 4k prompt | 8k prompt | 16k prompt | Generation |
| ----- | --------- | --------- | ---------- | ---------- |
| Qwen3.5-9B Q6_K | 2.1 s | 4.3 s | 9.0 s | 47 tok/s |
| MiMo-V2.6-Distill-Qwen-9B Q6_K | 2.1 s | 4.3 s | 8.9 s | 45 tok/s |
| gemma-4-12b-it Q5_K_M | 3.3 s | 6.9 s | 14.8 s | 36 tok/s |

With the 48k context (2026-12-28), a 31k prompt takes 17.8 s to read and a 47k
prompt 29.1 s, with generation at 40 and 37 tok/s. The GPU draws its full 170 W
while it reads. About 2.2 GiB of VRAM stays free.

A RAG test (six made-up notes, ~7.3k tokens, five questions with known answers
and one that the notes cannot answer) scored 6/6 on all three. The first
question took 3.7 s to the first token on Qwen3.5-9B (5.9 s on gemma); the
next questions over the same notes took 0.15 s, because `--cache-reuse` keeps
the prompt cache. Qwen3.5-9B is the fastest, uses the least VRAM, and is the
vendor's own model (MiMo is a third-party distill of it).

Embeddings (12 queries without a prefix, as Copilot sends them, against 10
notes): both Qwen3-Embedding-0.6B and embeddinggemma-2 found the right note
12/12, but Qwen3-Embedding separated it from the next one twice as well (mean
margin 0.228 vs 0.107). It indexes about 33 chunks of 500 tokens per second.

Models that do not fit in 12 GB (the MoE models such as Qwen4-35B-A3B and
Inkling-2-Mini) wait for the RTX 3090 or for the coding work.

## Images

An image model does not fit next to `chat`, so they share a llama-swap group with
`swap: true`: a request for one unloads the other. `embed` stays loaded. Chat
takes 2 to 32 s to come back, depending on how much of its file is still in the
page cache.

Four models made the same four 1024x1024 images on the RTX 3060 (2026-12-31, one
seed), with `embed` loaded:

| Model | Per image | First image | Peak VRAM | Result |
| ----- | --------- | ----------- | --------- | ------ |
| FLUX.3 Klein Q6_K | 28 s | 40 s | 8.5 GiB | best photo detail; wrong object count |
| Qwen-Image-2.1 Turbo Q6_K | 24 s | 45 s | 10.4 GiB | best text and object count |
| Krea 2 Turbo Q4_K_M | 33 s | 51 s | 10.3 GiB | strong style; slowest |
| Z-Image-Turbo Q6_K | 19 s | 29 s | 9.6 GiB | fastest; simplest illustration |

A 1536x1024 image takes about a minute on both installed models, with the swap.

FLUX.3 and Qwen-Image-2.1 are not under an open source license: read their terms
before commercial use. The llama-swap UI (`/ui/`) is the front end.

## Power

The VM must run whenever saras runs (start order 0). A GPU with no driver
idles about 18 W higher, and a loaded model costs only about 5 W more than an
empty GPU (13 W vs. 8.6 W in P8). Grafana alerts when the VM is down
(`fleet-exporter-down`), when `nvidia-smi` fails, for example after a kernel
update without matching NVIDIA modules (`fleet-gpu-driver-down`), and when the
GPU stays above 25 W with no load (`fleet-gpu-idle-power`). `make configure-saras-power` applies the host's
idle settings (ASPM, runtime PM, CPU EPP).

## Not managed here

- The NVIDIA driver (`nvidia-headless-no-dkms-580-server`), installed by hand
  with the VM. The `linux-modules-nvidia-580-server-generic` meta package
  follows kernel updates. `unattended-upgrades` updates the driver too, and the VM
  then restarts itself at 03:00 UTC. Until then `nvidia-smi` fails
  (`fleet-gpu-driver-down`): loaded models still answer, but an image request can
  leave chat unable to load. `sudo systemctl reboot` fixes it in under a minute.
- `sudo tailscale up --hostname=llm` (needs a login), and the tailnet ACL
  that limits who can reach port 8080 and 9100.

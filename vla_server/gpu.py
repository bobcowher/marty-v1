"""Pick the inference card by name. torch's default CUDA order can differ from nvidia-smi's
(on lab, cuda:1 was once the 3060 while nvidia-smi -i 1 was the 3090), so the server pins
the card by PCI order before torch loads and checks the name torch reports."""
import os
import subprocess


def pick_gpu(name, smi_csv):
    """Index of the first card whose name contains `name`, from
    `nvidia-smi --query-gpu=index,name --format=csv,noheader` output."""
    cards = [line.split(',', 1) for line in smi_csv.strip().splitlines() if ',' in line]
    for index, card in cards:
        if name in card:
            return int(index)
    raise ValueError(f"no GPU named {name!r}; found: {', '.join(c.strip() for _, c in cards)}")


def use_gpu(name):
    """Make the named card torch's only cuda:0. Call before torch is imported."""
    smi = subprocess.run(['nvidia-smi', '--query-gpu=index,name', '--format=csv,noheader'],
                         capture_output=True, text=True, check=True).stdout
    os.environ['CUDA_DEVICE_ORDER'] = 'PCI_BUS_ID'
    os.environ['CUDA_VISIBLE_DEVICES'] = str(pick_gpu(name, smi))


def check_gpu(name):
    """After loading: refuse to serve on any card but the named one."""
    import torch
    got = torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'no CUDA'
    if name not in got:
        raise SystemExit(f"wanted the {name}, torch is on {got}: refusing to start")
    return got

#!/usr/bin/env python3
"""
create_vm.py — Creates the Claude agent team VM on Proxmox.

Steps:
  1. Downloads Ubuntu 24.04 cloud image to Proxmox (if not already there)
  2. Creates VM with cloud-init (sets user, static IP, installs Claude Code)
  3. Imports cloud image as root disk
  4. Starts VM and waits for SSH to be available

Usage:
    pip install proxmoxer requests python-dotenv paramiko
    python scripts/create_vm.py
"""

import json
import os
import sys
import time
import subprocess
from pathlib import Path

try:
    from proxmoxer import ProxmoxAPI
    from dotenv import load_dotenv
    import paramiko
except ImportError:
    print("Installing required packages...")
    subprocess.check_call([sys.executable, "-m", "pip", "install",
                           "proxmoxer", "requests", "python-dotenv", "paramiko"])
    from proxmoxer import ProxmoxAPI
    from dotenv import load_dotenv
    import paramiko

# ─── Load config ──────────────────────────────────────────────────────────────
env_path = Path(__file__).parent.parent / ".env"
if not env_path.exists():
    print("ERROR: .env not found. Copy .env.example to .env and fill in values.")
    sys.exit(1)

load_dotenv(env_path)

PROXMOX_HOST   = os.getenv("PROXMOX_HOST", "192.168.1.252")
PROXMOX_PORT   = int(os.getenv("PROXMOX_PORT", 8006))
PROXMOX_USER   = os.getenv("PROXMOX_USER", "root@pam")
TOKEN_NAME     = os.getenv("PROXMOX_TOKEN_NAME")
TOKEN_VALUE    = os.getenv("PROXMOX_TOKEN_VALUE")
VM_ID          = int(os.getenv("VM_ID", 200))
VM_NAME        = os.getenv("VM_NAME", "claude-agent-team")
VM_CORES       = int(os.getenv("VM_CORES", 8))
VM_RAM_MB      = int(os.getenv("VM_RAM_MB", 16384))
VM_DISK_GB     = int(os.getenv("VM_DISK_GB", 200))
VM_BRIDGE      = os.getenv("VM_BRIDGE", "vmbr0")
VM_STORAGE     = os.getenv("VM_STORAGE", "local-lvm")
VM_ISO_STORAGE = os.getenv("VM_ISO_STORAGE", "local")
VM_IP          = os.getenv("VM_IP", "192.168.1.248")
VM_GATEWAY     = os.getenv("VM_GATEWAY", "192.168.1.254")
VM_SSH_USER    = os.getenv("VM_SSH_USER", "claude")
VM_SSH_PASS    = os.getenv("VM_SSH_PASSWORD")

UBUNTU_IMG_URL  = "https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img"
UBUNTU_IMG_NAME = "noble-server-cloudimg-amd64.img"

for var, name in [(TOKEN_NAME, "PROXMOX_TOKEN_NAME"),
                  (TOKEN_VALUE, "PROXMOX_TOKEN_VALUE"),
                  (VM_SSH_PASS, "VM_SSH_PASSWORD")]:
    if not var:
        print(f"ERROR: {name} is not set in .env")
        sys.exit(1)

# Set at download time, read at import time
_image_format = "raw"
_proxmox_root_pass = ""


# ─── SSH helpers ──────────────────────────────────────────────────────────────

def get_proxmox_ssh() -> paramiko.SSHClient:
    global _proxmox_root_pass
    if not _proxmox_root_pass:
        import getpass
        _proxmox_root_pass = getpass.getpass("Proxmox root SSH password: ")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        PROXMOX_HOST, port=22, username="root",
        password=_proxmox_root_pass,
        look_for_keys=False,
        allow_agent=False,
        timeout=15,
    )
    return client


def ssh_run(client: paramiko.SSHClient, cmd: str, show: bool = True) -> str:
    if show:
        print(f"  $ {cmd}")
    _, stdout, stderr = client.exec_command(cmd)
    exit_code = stdout.channel.recv_exit_status()
    out = stdout.read().decode().strip()
    err = stderr.read().decode().strip()
    if out and show:
        print(f"    {out}")
    if exit_code != 0 and err:
        raise RuntimeError(f"Command failed (exit {exit_code}): {err}")
    return out


# ─── Proxmox API helpers ──────────────────────────────────────────────────────

def connect():
    print(f"Connecting to Proxmox {PROXMOX_HOST}:{PROXMOX_PORT}...")
    prox = ProxmoxAPI(
        PROXMOX_HOST, port=PROXMOX_PORT, user=PROXMOX_USER,
        token_name=TOKEN_NAME, token_value=TOKEN_VALUE, verify_ssl=False,
    )
    node = prox.nodes.get()[0]["node"]
    print(f"  Connected. Using node: {node}")
    return prox, node


def wait_for_task(prox, node, task_id, timeout=600):
    start = time.time()
    while time.time() - start < timeout:
        status = prox.nodes(node).tasks(task_id).status.get()
        if status["status"] == "stopped":
            if status.get("exitstatus") != "OK":
                raise RuntimeError(f"Proxmox task failed: {status.get('exitstatus')}")
            return
        time.sleep(3)
    raise TimeoutError(f"Task {task_id} timed out after {timeout}s")


# ─── Steps ────────────────────────────────────────────────────────────────────

def _download_locally(dest: Path):
    """Download the Ubuntu cloud image on this machine using urllib."""
    import urllib.request
    print(f"  Downloading {UBUNTU_IMG_URL}")
    def progress(count, block, total):
        done = count * block
        if total > 0:
            pct = min(done * 100 // total, 100)
            print(f"    {pct}% ({done // 1024 // 1024} / {total // 1024 // 1024} MB)\r",
                  end="", flush=True)
    urllib.request.urlretrieve(UBUNTU_IMG_URL, str(dest), reporthook=progress)
    print()


def download_image(prox, node):
    """Download Ubuntu cloud image to Proxmox, verify it is valid."""
    global _image_format

    iso_path = f"/var/lib/vz/template/iso/{UBUNTU_IMG_NAME}"
    client = get_proxmox_ssh()
    try:
        def image_info():
            raw = client.exec_command(
                f"qemu-img info --output=json {iso_path} 2>/dev/null || echo MISSING"
            )[1].read().decode().strip()
            if not raw or "MISSING" in raw:
                return None
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return None

        info = image_info()
        needs_download = (info is None) or (info.get("virtual-size", 0) == 0)

        if needs_download:
            if info is not None:
                print("  Existing image has zero virtual-size — re-downloading.")
            else:
                print("  Image not found on Proxmox host.")
            ssh_run(client, f"rm -f {iso_path}", show=False)

            # Try downloading directly on Proxmox first
            ssh_run(client,
                "grep -q '8.8.8.8' /etc/resolv.conf || echo 'nameserver 8.8.8.8' >> /etc/resolv.conf",
                show=False)
            _, _, wget_err = client.exec_command(
                f"wget --no-verbose -O {iso_path} {UBUNTU_IMG_URL} 2>&1"
            )
            wget_exit = wget_err.channel.recv_exit_status()

            if wget_exit != 0:
                # Proxmox has no internet — download on this machine and upload via SFTP
                print("  Proxmox cannot reach internet. Downloading on this machine and uploading...")
                local_path = Path(__file__).parent.parent / UBUNTU_IMG_NAME
                _download_locally(local_path)
                print(f"  Uploading to Proxmox (this will take a few minutes)...")
                sftp = client.open_sftp()
                sftp.put(str(local_path), iso_path,
                         callback=lambda done, total: print(
                             f"    {done // 1024 // 1024} / {total // 1024 // 1024} MB\r",
                             end="", flush=True))
                sftp.close()
                local_path.unlink(missing_ok=True)
                print()

            size = client.exec_command(f"stat -c%s {iso_path}")[1].read().decode().strip()
            if not size or size == "0":
                raise RuntimeError("Image upload/download produced an empty file.")
            info = image_info()

        _image_format = info.get("format", "raw")
        vsize = info.get("virtual-size", 0)
        print(f"  Image OK: format={_image_format}, virtual-size={vsize:,} bytes")
    finally:
        client.close()


def create_vm(prox, node):
    existing = [v["vmid"] for v in prox.nodes(node).qemu.get()]
    if VM_ID in existing:
        raise RuntimeError(
            f"VM {VM_ID} already exists. Delete it first:\n"
            f"  ssh root@{PROXMOX_HOST} \"qm destroy {VM_ID} --purge\""
        )

    print(f"Creating VM {VM_ID} ({VM_NAME})...")
    prox.nodes(node).qemu.post(
        vmid=VM_ID,
        name=VM_NAME,
        cores=VM_CORES,
        memory=VM_RAM_MB,
        cpu="host",
        net0=f"virtio,bridge={VM_BRIDGE}",
        scsihw="virtio-scsi-pci",
        ostype="l26",
        agent="enabled=1",
        ide2=f"{VM_STORAGE}:cloudinit",
        ipconfig0=f"ip={VM_IP}/24,gw={VM_GATEWAY}",
        ciuser=VM_SSH_USER,
        cipassword=VM_SSH_PASS,
        nameserver="1.1.1.1",
        serial0="socket",
        vga="serial0",
    )
    print(f"  VM {VM_ID} created.")


def import_disk():
    """Import cloud image as VM root disk and attach cloud-init userdata snippet."""
    print("Importing cloud image as VM root disk...")
    client = get_proxmox_ssh()
    try:
        iso_path = f"/var/lib/vz/template/iso/{UBUNTU_IMG_NAME}"
        ssh_run(client, f"qm importdisk {VM_ID} {iso_path} {VM_STORAGE} --format {_image_format}")
        ssh_run(client, f"qm set {VM_ID} --scsi0 {VM_STORAGE}:vm-{VM_ID}-disk-0")
        ssh_run(client, f"qm set {VM_ID} --boot order=scsi0")
        ssh_run(client, f"qm resize {VM_ID} scsi0 +{VM_DISK_GB}G")

        # Write cloud-init userdata snippet (installs Claude Code on first boot)
        snippet_dir  = "/var/lib/vz/snippets"
        snippet_name = f"{VM_NAME}-userdata.yaml"
        has_snippets = client.exec_command(
            f"test -d {snippet_dir} && echo yes"
        )[1].read().decode().strip() == "yes"

        if has_snippets:
            sftp = client.open_sftp()
            with sftp.file(f"{snippet_dir}/{snippet_name}", "wb") as f:
                f.write(cloud_init_userdata().encode("utf-8"))
            sftp.close()
            ssh_run(client, f"qm set {VM_ID} --cicustom 'user=local:snippets/{snippet_name}'")
            print("  Cloud-init userdata attached.")
        else:
            print("  WARNING: Snippets storage not enabled.")
            print("  Proxmox UI: Datacenter → Storage → local → Edit → Content → check Snippets")
            print("  VM will boot but Claude Code won't be auto-installed.")
    finally:
        client.close()
    print("  Disk import complete.")


def cloud_init_userdata() -> str:
    return f"""#cloud-config
hostname: {VM_NAME}
manage_etc_hosts: true
ssh_pwauth: true

users:
  - name: {VM_SSH_USER}
    sudo: ALL=(ALL) NOPASSWD:ALL
    shell: /bin/bash
    lock_passwd: false
    plain_text_passwd: '{VM_SSH_PASS}'

package_update: true
package_upgrade: true
packages:
  - curl
  - git
  - tmux
  - build-essential
  - unzip
  - ufw
  - qemu-guest-agent
  - python3-pip
  - python3-venv

write_files:
  - path: /home/{VM_SSH_USER}/.claude.json
    owner: {VM_SSH_USER}:{VM_SSH_USER}
    permissions: '0644'
    content: |
      {{
        "env": {{
          "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS": "1"
        }},
        "teammateMode": "in-process"
      }}
  - path: /home/{VM_SSH_USER}/start-team.sh
    owner: {VM_SSH_USER}:{VM_SSH_USER}
    permissions: '0755'
    content: |
      #!/bin/bash
      SESSION="agent-team"
      if tmux has-session -t $SESSION 2>/dev/null; then
        tmux attach -t $SESSION
      else
        tmux new-session -d -s $SESSION -n "claude"
        tmux send-keys -t $SESSION:claude "cd ~/projects && claude" Enter
        tmux attach -t $SESSION
      fi

runcmd:
  - systemctl enable --now qemu-guest-agent
  - curl -fsSL https://deb.nodesource.com/setup_20.x | bash -
  - apt-get install -y nodejs
  - npm install -g @anthropic-ai/claude-code
  - mkdir -p /home/{VM_SSH_USER}/projects
  - ufw allow 22/tcp
  - ufw --force enable

final_message: "VM provisioning complete. Claude Code is ready."
"""


def start_vm(prox, node):
    print(f"Starting VM {VM_ID}...")
    task = prox.nodes(node).qemu(VM_ID).status.start.post()
    wait_for_task(prox, node, task)
    print("  VM started. Waiting for cloud-init (~3 minutes)...")
    time.sleep(180)


def wait_for_ssh(retries=15, delay=20):
    print(f"Waiting for SSH on {VM_IP}:22...")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    for attempt in range(1, retries + 1):
        try:
            client.connect(VM_IP, port=22, username=VM_SSH_USER,
                           password=VM_SSH_PASS,
                           look_for_keys=False, allow_agent=False, timeout=10)
            _, stdout, _ = client.exec_command("claude --version")
            version = stdout.read().decode().strip()
            client.close()
            print(f"  SSH OK. Claude Code: {version}")
            return True
        except Exception as e:
            print(f"  Attempt {attempt}/{retries}: {e}. Retrying in {delay}s...")
            time.sleep(delay)
    return False


def cleanup(prox, node):
    """Destroy partially-created VM so the next run starts clean."""
    try:
        existing = [v["vmid"] for v in prox.nodes(node).qemu.get()]
        if VM_ID not in existing:
            return
        print(f"\nCleaning up: destroying VM {VM_ID}...")
        client = get_proxmox_ssh()
        try:
            ssh_run(client, f"qm stop {VM_ID} 2>/dev/null; qm destroy {VM_ID} --purge", show=False)
            print(f"  VM {VM_ID} removed.")
        finally:
            client.close()
    except Exception as ce:
        print(f"  Cleanup failed: {ce}")
        print(f"  Run manually: ssh root@{PROXMOX_HOST} \"qm destroy {VM_ID} --purge\"")


def main():
    prox, node = connect()
    try:
        download_image(prox, node)
        create_vm(prox, node)
        import_disk()
        start_vm(prox, node)
    except Exception:
        cleanup(prox, node)
        raise

    if wait_for_ssh():
        print(f"""
╔═══════════════════════════════════════════════════════╗
║  VM ready!                                            ║
║                                                       ║
║  SSH:    ssh {VM_SSH_USER}@{VM_IP}                   ║
║  Start:  ~/start-team.sh                             ║
║                                                       ║
║  Next: ssh in, run 'claude' to authenticate,         ║
║  then ~/start-team.sh to launch the agent team.      ║
╚═══════════════════════════════════════════════════════╝
""")
    else:
        print(f"""
VM started but SSH is not yet reachable at {VM_IP}.
Check the Proxmox console (VM {VM_ID} → Console) for cloud-init progress.
Cloud-init log: /var/log/cloud-init-output.log
""")


if __name__ == "__main__":
    main()

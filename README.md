# claude-agent-team

Automated Proxmox VM deployment for a [Claude Code](https://claude.ai/code) agent team.

Provisions an Ubuntu 24.04 VM via the Proxmox API, installs Claude Code with agent teams enabled, and configures it to be ready for use as a remote AI workspace.

## What it does

- Creates a VM on Proxmox using the REST API and SSH
- Downloads the Ubuntu 24.04 cloud image (handles Proxmox hosts without internet by downloading locally and uploading via SFTP)
- Provisions the VM with cloud-init: Node.js, Claude Code, tmux, firewall
- Waits for SSH availability and confirms Claude Code is installed

## Requirements

- Python 3.10+
- A Proxmox host with `local-lvm` storage and Snippets enabled on `local` storage
- Proxmox API token with Administrator role

## Setup

**1. Create a Proxmox API token**

In the Proxmox web UI (`https://<host>:8006`):
- Datacenter → Permissions → API Tokens → Add
- User: `root@pam`, Token ID: `claude-deploy`, uncheck "Privilege Separation"
- Datacenter → Permissions → Add → API Token Permission: path `/`, role `Administrator`, propagate ✓

**2. Enable Snippets on local storage**

Datacenter → Storage → `local` → Edit → Content → check **Snippets**

**3. Configure**

```bash
cp .env.example .env
# Fill in PROXMOX_TOKEN_VALUE, VM_IP, VM_GATEWAY, VM_SSH_PASSWORD
```

**4. Deploy**

```bash
pip install proxmoxer requests python-dotenv paramiko
python scripts/deploy.py
```

The script will prompt for the Proxmox root SSH password once (used for disk import and image download).

## After deployment

```bash
ssh claude@<VM_IP>
claude          # authenticate with your Anthropic account (opens browser)
~/start-team.sh # launch Claude agent team in tmux
```

## Project structure

```
scripts/
├── deploy.py      # entry point
└── create_vm.py   # VM creation logic
```

## .env reference

| Variable | Description |
|----------|-------------|
| `PROXMOX_HOST` | IP of your Proxmox host |
| `PROXMOX_TOKEN_NAME` | API token ID (e.g. `claude-deploy`) |
| `PROXMOX_TOKEN_VALUE` | API token secret |
| `VM_IP` | Static IP to assign to the VM |
| `VM_GATEWAY` | Your network gateway |
| `VM_SSH_PASSWORD` | Password for the `claude` user on the VM |
| `VM_STORAGE` | Proxmox storage pool for VM disk (default: `local-lvm`) |

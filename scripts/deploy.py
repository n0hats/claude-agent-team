#!/usr/bin/env python3
"""
deploy.py — Creates the VM and installs Claude Code on it.
Runs on Windows, Mac, or Linux.

Usage (from the claude/ directory):
    python scripts/deploy.py
"""

import os
import sys
import subprocess
from pathlib import Path

ROOT_DIR = Path(__file__).parent.parent
ENV_FILE = ROOT_DIR / ".env"

# ─── Check .env ───────────────────────────────────────────────────────────────
if not ENV_FILE.exists():
    print("ERROR: .env not found.")
    print(f"  Copy {ROOT_DIR / '.env.example'}  →  {ENV_FILE}")
    print("  Then fill in PROXMOX_TOKEN_VALUE and VM_SSH_PASSWORD.")
    sys.exit(1)

# Load .env manually (avoid dependency before pip install)
env_vars = {}
with open(ENV_FILE) as f:
    for line in f:
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, val = line.partition("=")
            env_vars[key.strip()] = val.split("#")[0].strip()

missing = [k for k in ("PROXMOX_TOKEN_VALUE", "VM_SSH_PASSWORD") if not env_vars.get(k)]
if missing:
    print("ERROR: Missing required values in .env:")
    for k in missing:
        print(f"  {k}")
    sys.exit(1)

# ─── Install dependencies ─────────────────────────────────────────────────────
print("==> Installing Python dependencies...")
subprocess.check_call(
    [sys.executable, "-m", "pip", "install", "-q",
     "proxmoxer", "requests", "python-dotenv", "paramiko"]
)

# ─── Run VM creation ──────────────────────────────────────────────────────────
print("\n==> Creating VM on Proxmox...")
result = subprocess.run(
    [sys.executable, str(ROOT_DIR / "scripts" / "create_vm.py")],
    cwd=str(ROOT_DIR)
)

if result.returncode != 0:
    print("\nVM creation failed. Check the output above for details.")
    sys.exit(result.returncode)

vm_ip   = env_vars.get("VM_IP", "192.168.1.248")
vm_user = env_vars.get("VM_SSH_USER", "claude")

print(f"""
==> Done. Next steps:

  1. SSH into the VM:
       ssh {vm_user}@{vm_ip}

  2. Authenticate Claude Code (opens a browser):
       claude

  3. Launch the agent team:
       ~/start-team.sh
""")

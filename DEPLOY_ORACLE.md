# IntraCrypto on Oracle Cloud

The app runs on an Ubuntu server and stays private: it listens only inside the server, and you open it from your PC through SSH.

**Do not open port 5050 to the internet.** The app has no login. Anyone who reached it could start runs, change your Delta keys and send testnet orders.

## 1. Create the server (Oracle Cloud console)

1. Sign up at https://cloud.oracle.com. Choose **India West (Mumbai)** or **India South (Hyderabad)** as the home region (it cannot be changed later).
2. **Compute > Instances > Create instance**
   - Name: `intracrypto`
   - Image: **Canonical Ubuntu 24.04**
   - Shape: **Ampere, VM.Standard.A1.Flex**, 1 OCPU and 6 GB (check it is marked *Always Free-eligible*). If Oracle says "out of capacity", try later or use `VM.Standard.E2.1.Micro`.
   - Networking: keep the default new network, with **a public IPv4 address**
   - SSH keys: **Generate a key pair** and download the private key
3. Create, then copy the **public IP address**.
4. Leave the firewall rules as they are. Only SSH (port 22) is needed.

## 2. Connect from your Windows PC

Move the key to `C:\Users\<you>\.ssh\oracle.key`, then in PowerShell (replace `SERVER_IP`):

```powershell
icacls "$env:USERPROFILE\.ssh\oracle.key" /inheritance:r /grant:r "$($env:USERNAME):(R)"
```

```powershell
ssh -i "$env:USERPROFILE\.ssh\oracle.key" ubuntu@SERVER_IP
```

## 3. Install the app (on the server)

```bash
sudo apt update && sudo apt install -y git python3-venv
git clone https://github.com/vijaypremsmnm/IntraCrypto.git
cd IntraCrypto
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## 4. Keep it running (on the server)

Paste the whole block:

```bash
sudo tee /etc/systemd/system/intracrypto.service >/dev/null <<'EOF'
[Unit]
Description=IntraCrypto
After=network-online.target
Wants=network-online.target

[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu/IntraCrypto
ExecStart=/home/ubuntu/IntraCrypto/.venv/bin/python app.py
Restart=always
RestartSec=5
# a restart of the page's server leaves a paper / testnet run going
KillMode=process

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now intracrypto
curl -s http://localhost:5050/api/config | head -c 100; echo
```

The last line should print text starting with `{`.

## 5. Open it

On your PC, run this and leave the window open:

```powershell
ssh -i "$env:USERPROFILE\.ssh\oracle.key" -N -L 5050:localhost:5050 ubuntu@SERVER_IP
```

Then open http://localhost:5050. If IntraCrypto is also running on your PC on port 5050, use `-L 5051:localhost:5050` and open http://localhost:5051.

Closing this window only closes your view. A run on the server keeps going.

## 6. First use

- **Backtest tab > Download minute data** (the server starts with no price history).
- For testnet orders: in Delta's testnet API settings, allow the server's public IP on the key, then enter the key on the Settings tab. Make the IP a **reserved public IP** (Instance > attached VNIC > IP addresses) so it does not change.
- Browser settings (lots, times, locks) are saved per browser and address, so set them again here.
- Do not run testnet orders from your PC and the server at the same time on one account: each would find positions it does not know and halt.

## Daily operations (on the server)

| Task | Command |
|---|---|
| Status | `systemctl status intracrypto` |
| Logs | `journalctl -u intracrypto -n 100` |
| Update to the latest code | `cd ~/IntraCrypto && git pull && .venv/bin/pip install -r requirements.txt && sudo systemctl restart intracrypto` |
| Back up data | `tar czf ~/intracrypto-data.tgz -C ~/IntraCrypto data` (contains your API keys: keep it private) |

After an update, press **Restart** on the page so a running paper / testnet run uses the new code.

A server reboot ends a run: open the page and press **Start** again. Check the Delta account too if a testnet straddle was open.

Oracle may reclaim idle Always Free servers on free-tier accounts. Upgrading the account to Pay As You Go prevents that; Always Free resources are still not charged.

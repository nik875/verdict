# Deploying Verdict

One DigitalOcean droplet (Ubuntu 24.04, 2 GB), Caddy for HTTPS, uvicorn under systemd. The site runs live mode:
the sign-in page, the setup screens and the real Slack and Google connectors (fill in their variables in
`verdict.env`; see `../README.md`). Never set `DEV=1` here: dev mode has no sign-in.

## Once

1. **Droplet:** Ubuntu 24.04, your SSH key. Note its IP.
2. **DNS:** an `A` record `verdict.kalidasu.com → <IP>`. (Proxy off, if the domain is on Cloudflare, so Caddy can get
   its certificate.)
3. **On the droplet**, as root:
   ```
   apt update && apt install -y python3-venv caddy rsync
   ufw allow OpenSSH && ufw allow 80 && ufw allow 443 && ufw --force enable
   useradd --system --home /opt/verdict --shell /usr/sbin/nologin verdict
   mkdir -p /opt/verdict /etc/verdict
   ```
4. **Config**, from your laptop at the repo root:
   ```
   scp server/deploy/Caddyfile root@<IP>:/etc/caddy/Caddyfile
   scp server/deploy/verdict.service root@<IP>:/etc/systemd/system/
   scp server/deploy/verdict.env.example root@<IP>:/etc/verdict/verdict.env   # then fill in SESSION_SECRET on the VM
   ```
5. **Accounts** (right before going live). On your laptop:
   ```
   cd server && .venv/bin/python -m app.auth chris builder > /tmp/users.htpasswd   # prints each password once
   scp /tmp/users.htpasswd root@<IP>:/etc/verdict/users.htpasswd && rm /tmp/users.htpasswd
   ```
   Then on the VM: `chown root:verdict /etc/verdict/* && chmod 640 /etc/verdict/*`.
6. **First deploy and start:**
   ```
   HACKATHON_DATA=/path/to/data server/deploy/deploy.sh root@<IP>
   ssh root@<IP> 'systemctl daemon-reload && systemctl enable --now verdict && systemctl reload caddy'
   ```
7. Open `https://verdict.kalidasu.com`: the sign-in page.

## Every update

```
server/deploy/deploy.sh root@<IP>
```

It copies the working tree, installs requirements, restarts, and checks `/login` answers. A restart takes a couple of
seconds and replays the simulation from `SIM_START`; nobody is signed out.

Logs: `ssh root@<IP> journalctl -u verdict -f`. Add or remove an account: edit `/etc/verdict/users.htpasswd`; no
restart needed.

When the demo is over, destroy the droplet (a powered-off droplet still bills).

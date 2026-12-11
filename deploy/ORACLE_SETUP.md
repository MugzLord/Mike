# Run Mug-Off on Oracle Cloud (Always Free)

This gets the bot online 24/7 for free on an Oracle Cloud server.
Set aside about 30–45 minutes. You only do steps 1–6 once.

You'll need:
- Your **Discord bot token** (Discord Developer Portal → your app → Bot → Reset Token)
- Your **OpenAI API key** (platform.openai.com → API keys)
- A debit/credit card (Oracle only uses it to check you're real; Always Free costs nothing)

---

## 1. Sign up for Oracle Cloud

1. Go to **oracle.com/cloud/free** and click **Start for free**.
2. Fill in your details and verify your email.
3. **Home region:** pick one close to you (e.g. UK South (London)). You can't change it later.
4. Add your card. Oracle may place a small temporary hold to verify it; it's released.
5. Finish sign-up and log in. It can take a few minutes for the account to be ready.

> ⚠️ **Do not click "Upgrade to Pay As You Go".** Stay on the free tier and you'll never be charged.
> Anything marked **"Always Free-eligible"** is safe.

## 2. Create the server (VM)

1. In the Oracle console, click the ☰ menu → **Compute** → **Instances** → **Create instance**.
2. **Name:** `mugoff`
3. **Image and shape** → click **Edit**:
   - **Image:** click **Change image** → **Canonical Ubuntu** → pick **24.04** → Select.
   - **Shape:** click **Change shape**, then either:
     - **Ampere** → `VM.Standard.A1.Flex` with **1 OCPU, 6 GB memory** (best), or
     - **Specialty and previous generation** → `VM.Standard.E2.1.Micro` (smaller, but plenty for this bot).
   - Make sure it says **Always Free-eligible**.
4. **Networking:** leave the defaults (it creates a network and gives a public IP).
5. **Add SSH keys:** choose **Generate a key pair for me** and click
   **Save private key**. Keep this file safe (e.g. move it to your Documents folder).
   It will be called something like `ssh-key-2026-12-11.key`.
6. Click **Create**. Wait until the status turns green **RUNNING**.
7. On the instance page, copy the **Public IP address** (e.g. `141.147.12.34`).

> If you get **"Out of capacity"** for Ampere, try the E2.1.Micro shape instead,
> or try Ampere again later.

The bot only makes outgoing connections, so you **don't** need to open any ports.

## 3. Connect to the server (SSH)

Replace `YOUR-KEY-FILE` and `YOUR-IP` below with your own.

**Windows** – open **PowerShell** (Start menu → type PowerShell):
```powershell
cd $HOME\Documents
ssh -i .\YOUR-KEY-FILE.key ubuntu@YOUR-IP
```
If it complains the key permissions are "too open", run this once, then try again:
```powershell
icacls .\YOUR-KEY-FILE.key /inheritance:r /grant:r "$($env:USERNAME):(R)"
```

**Mac** – open **Terminal**:
```bash
cd ~/Documents
chmod 600 YOUR-KEY-FILE.key
ssh -i YOUR-KEY-FILE.key ubuntu@YOUR-IP
```

Type `yes` when asked "Are you sure you want to continue connecting?".
You're in when the prompt looks like `ubuntu@mugoff:~$`.
Everything from now on is typed into this window.

## 4. Download the bot

```bash
sudo apt-get update && sudo apt-get install -y git
git clone https://github.com/MugzLord/Mike.git mugoff
cd mugoff
```

If the repo is private, GitHub will ask for a username and password. Use your
GitHub username, and for the password a **personal access token**
(github.com → Settings → Developer settings → Personal access tokens → Fine-grained →
give it read access to the `Mike` repo's Contents).

## 5. Run the setup script

```bash
bash deploy/setup.sh
```

It installs Python, installs the bot's packages, then asks you for:
- `DISCORD_TOKEN` – paste it (you won't see it as you paste, that's normal), press Enter
- `OPENAI_API_KEY` – same
- Your Discord user ID (optional, press Enter to skip)

Pasting in PowerShell/Terminal: **right-click** (Windows) or **Cmd+V** (Mac).

At the end it starts the bot and shows a status that should say **active (running)**.
Check Discord: the bot should be online. 🎉

Your secrets are saved in `~/mugoff/.env`, readable only by you. Never commit that file.

## 6. Bring over your old scores (optional)

Season wins and pronouns live in a file called `mugoff.db`.

**Getting it from Railway:** if Railway still lets you open the service, use the
Railway CLI (`railway ssh`) or the service's shell to download `mugoff.db`. If the
service is fully stopped, or it never had a **Volume** attached, the file is
probably gone (Railway wipes files on every redeploy without a volume), and the bot
will simply start fresh.

**Copying it to the server** – on your own computer (not in the SSH window), in the
folder where `mugoff.db` and your key are:
```bash
scp -i YOUR-KEY-FILE.key mugoff.db ubuntu@YOUR-IP:~/mugoff/mugoff.db
```
Then, in the SSH window:
```bash
sudo systemctl restart mugoff
```

---

## Everyday stuff

**Update the bot after a change is merged on GitHub:**
```bash
ssh -i YOUR-KEY-FILE.key ubuntu@YOUR-IP
cd ~/mugoff
bash deploy/update.sh
```

**See what the bot is doing / errors (Ctrl+C to stop watching):**
```bash
sudo journalctl -u mugoff -f
```

**Stop / start / restart:**
```bash
sudo systemctl stop mugoff
sudo systemctl start mugoff
sudo systemctl restart mugoff
```

**Change a token:** `nano ~/mugoff/.env`, edit, Ctrl+O, Enter, Ctrl+X, then
`sudo systemctl restart mugoff`.

**Back up scores:** from your own computer:
```bash
scp -i YOUR-KEY-FILE.key ubuntu@YOUR-IP:~/mugoff/mugoff.db ./mugoff-backup.db
```

## Good to know

- The bot restarts itself if it crashes, and starts automatically if the server reboots.
- Oracle can **stop** Always Free servers it considers idle for a week. If the bot
  goes offline, log in to the Oracle console → Compute → Instances → your instance →
  **Start**. The bot comes back on its own.
- Ubuntu 24.04 ships Python 3.12, so the Python 3.13 `audioop` issue doesn't affect
  this server.

# Submit on GitHub + Render

## 1. Push the project to a new public repo

Extract the source ZIP. In the project directory, open your terminal:

```bash
git init
git add .
git commit -m "Build Twiggy Genie commerce, MCP and agent"
git branch -M main
```

Create a fresh **public**, empty repository named `twiggy-genie` in your GitHub account. Do not initialize it with a README (already included). Replace YOUR_USERNAME below:

```bash
git remote add origin https://github.com/YOUR_USERNAME/twiggy-genie.git
git push -u origin main
```

Alternatively if GitHub CLI is installed:

```bash
gh auth login
gh repo create twiggy-genie --public --source=. --remote=origin --push
```

Never paste account passwords, GitHub access tokens or LLM API keys in chat or commit them. Git authentication is done in your own terminal or browser.

## 2. Create a Render web service

1. Open https://dashboard.render.com and sign in using your GitHub account.
2. Create a new Web Service, connect your public `twiggy-genie` repository and choose the `main` branch.
3. Pick Docker as the runtime. Root directory is the repo root; Dockerfile is `Dockerfile`. No custom start command is required.
4. Health check path: `/api/health`. Leave optional LLM env vars unset if you have no key.
5. Deploy. Copy the resulting HTTPS service URL. The app uses the Render external URL automatically; if MCP receives host-validation errors set `PUBLIC_URL` explicitly to exactly that HTTPS URL (without trailing `/mcp`) and redeploy.
6. For persistent state, attach a supported persistent disk to `/app/state` and set `TWIGGY_DB=/app/state/twiggy.db`. Without a disk, the database can be reset on service restarts. Choose a paid disk only if you want to pay; the no-cost demonstration path uses fresh evaluator users.

## 3. Verify before submission

Set your actual public URL:

```bash
export URL=https://YOUR-SERVICE.onrender.com
curl -fsS "$URL/api/health"
python scripts/mcp_smoke.py "$URL"
python scripts/evaluate.py --url "$URL" --output deployed_eval_report.json
```

Then open the HTTPS URL in a browser:
- Create a demo profile with vegetarian/peanut allergy/Bengaluru.
- Ask for spicy food under ₹300 in 30 minutes.
- Verify trace, cart, preview, explicit yes, and tracking.
- Test quantity change, mild swap, a high-total second confirmation, and group link from another browser tab.
- Test speech on a browser supporting speech recognition.

If the host is asleep or service startup is slow, wait for health before re-running. Check Render deploy logs if any error appears.

## 4. Submission fields

- Repository URL: `https://github.com/YOUR_USERNAME/twiggy-genie`
- Live application: `https://YOUR-SERVICE.onrender.com`
- MCP endpoint: `https://YOUR-SERVICE.onrender.com/mcp`
- Evaluator token endpoint: `POST https://YOUR-SERVICE.onrender.com/api/eval/token`

Use the actual URLs, not these placeholders. A publicly accessible deployed service is not considered verified until the smoke script runs against it successfully.

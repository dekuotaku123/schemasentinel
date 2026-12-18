# Deployment: hosted app, model on a laptop

SchemaSentinel can be hosted publicly while the language model keeps running on your own laptop. The hosted app works on its own
(deterministic analysis and the sandbox are inside the container). Live mode uses the laptop's model only while **both** hold:

1. the laptop is online (`scripts\llm_online.ps1` is running), and
2. the **LLM switch** on `/admin` is ON.

When the switch is OFF, the server sends no request of any kind to the model, not even a status check.

```
Visitors ──HTTPS──▶ Render (Docker: API + UI + sandbox) ──▶ Neon (PostgreSQL, app database)
                          │
                          └──HTTPS + password──▶ Tailscale Funnel ──▶ llm_gateway.py (laptop, 127.0.0.1:11500) ──▶ Ollama (127.0.0.1:11434)
```

Ollama is never published. The gateway accepts only requests carrying the shared password and forwards only `/api/tags`,
`/api/version`, `/api/chat`, `/api/generate` and `/api/show` (no pulls, pushes or deletes).

## One-time setup

| Step | Where | What |
|---|---|---|
| 1 | [neon.tech](https://neon.tech) | Create a project (PostgreSQL 16). Copy the connection string (`postgresql://...?sslmode=require`). |
| 2 | Laptop | `winget install Tailscale.Tailscale`, sign in, then run `scripts\llm_online.ps1` once. If it prints a link, open it to enable Funnel, then run it again. Note the `https://<laptop>.<tailnet>.ts.net` address it prints. |
| 3 | [render.com](https://render.com) | New → Blueprint → choose this GitHub repository (it reads `render.yaml`). Fill in the four secrets below. |
| 4 | Browser | Open `https://<your-app>.onrender.com/admin`, sign in with `SS_ADMIN_TOKEN`. |

Secrets on Render:

| Variable | Value |
|---|---|
| `DATABASE_URL` | the Neon connection string |
| `SS_ADMIN_TOKEN` | a long random password for `/admin` |
| `OLLAMA_BASE_URL` | the `https://<laptop>.<tailnet>.ts.net` address |
| `OLLAMA_AUTH_TOKEN` | exactly the laptop's `SS_LLM_GATEWAY_TOKEN` (in its `.env`) |

The image sets the rest: `SS_LLM_ENABLED=0` (switch starts OFF), `SS_EXPOSE_LLM_URL=0` (laptop address never shown),
`AGENT_MODE=deterministic`, and the sandbox uses the PostgreSQL 16 binaries inside the image.

## Every demo

1. Laptop: start Ollama, run `scripts\llm_online.ps1` (leave the window open).
2. `/admin`: switch the LLM **ON**.
3. Afterwards: switch it **OFF**, then close the `llm_online.ps1` window (that also removes the Funnel).

## Things to know

* **Render free plan:** the service sleeps after 15 minutes without visitors; the first visit after that takes about a minute.
  Open the site a minute before you present. CPU is limited (0.1 CPU), so analyses are slower than on a laptop.
* **Live mode is slow** with a 4B model on a laptop: a full live investigation takes several minutes. Use deterministic mode for
  quick demos and run one live analysis to show the model's explanations.
* **One process:** the container runs a single API process on purpose (the switch and job queue live in it).
* **Public site, no visitor login:** anyone with the URL can run analyses (against the bundled demo repository only; the sandbox
  is a throw-away database inside the container). Only `/admin` is password-protected.
* Every push to `main` redeploys automatically.

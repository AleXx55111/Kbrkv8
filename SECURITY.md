# Security

## What LogFix does to protect data
- **Read-only.** Every agent tool only reads. LogFix never restarts, changes, deploys, re-runs or pushes anything. Fixes are proposals a person reviews.
- **Secrets at rest** (cloud keys, tokens, API keys) are encrypted with `LOGFIX_SECRET_KEY` (Fernet). Keep that key in the environment / Key Vault, not on the data disk.
- **Sign-in**: single sign-on with OpenID Connect (Microsoft Entra ID, Keycloak, Okta...), so multi-factor login and conditional access come from your identity provider. Local passwords are PBKDF2-hashed, with lockout after repeated failures, and can be limited to one emergency admin (`LOGFIX_LOCAL_LOGIN=admin-only`).
- **Roles**: viewer < analyst < admin, enforced on every API route. Team agents need admin approval (four-eyes when more than one admin exists).
- **PII and secret masking** in two places: when data comes in, and again on every request to the AI model (see Administration > Privacy). Pattern-based: it does not find names, street addresses or free text, and cannot read images (images to the AI can be switched off).
- **Prompt-injection defence**: log lines, files and tool output are passed to the model as data inside tags, with fixed rules that come before any agent instructions.
- **Webhooks** (GitHub, Grafana) need an HMAC signature; duplicate deliveries are ignored.
- **HTTP headers**: CSP, X-Frame-Options, nosniff, no-referrer, Permissions-Policy, HSTS behind HTTPS.
- **Audit log** of sign-ins, setting changes, approvals, deletions, exports and backups (CSV export for your SIEM).
- **Backups**: SQLite online backup, daily by default, optional copy to Azure Blob Storage.
- **Production mode** (`LOGFIX_ENV=production`) refuses to start without `LOGFIX_SECRET_KEY` and `LOGFIX_JWT_SECRET`.
- **Supply chain**: `.github/workflows/security.yml` runs tests, pip-audit, bandit, npm audit, gitleaks and a Trivy image scan; Dependabot proposes updates.

## Not done yet (be honest with clients)
- No independent penetration test and no SOC 2 / ISO 27001 certification.
- One database per deployment (SQLite). Run **one deployment per client**; there is no multi-tenant isolation inside one deployment.
- PII masking is pattern-based (see above).
- Connectors were tested against simulated APIs; the AWS path has also been used with real CloudWatch logs.

## Reporting a problem
Email the maintainer named in your contract. Do not open a public issue for security problems.

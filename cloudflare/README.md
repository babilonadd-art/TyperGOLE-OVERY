# BTTS DUBLE — Cloudflare Free backend

This backend is designed for a small private read-only audience. It uses Cloudflare Workers + D1 and has no Supabase dependency. It does not place bets and does not send push notifications.

## Cloudflare resources (Free only)

1. Create a Cloudflare account and stay on the **Workers Free** plan. Do not enable paid Workers, paid D1, or Workers Paid.
2. Create a D1 database named `btts-duble`.
3. Copy the database ID into `cloudflare/wrangler.toml` in place of `SET_AFTER_CREATING_D1`.
4. From the repository root, install Wrangler locally or use `npx wrangler`:
   - `npx wrangler d1 migrations apply btts-duble --remote --config cloudflare/wrangler.toml`
   - `npx wrangler secret put ADMIN_EMAIL --config cloudflare/wrangler.toml`
   - `npx wrangler secret put ADMIN_PASSWORD --config cloudflare/wrangler.toml`
   - `npx wrangler secret put SESSION_SECRET --config cloudflare/wrangler.toml` (use a long random value)
   - `npx wrangler secret put FEED_PUBLISH_TOKEN --config cloudflare/wrangler.toml` (use a different long random value)
   - `npx wrangler deploy --config cloudflare/wrangler.toml`
5. Add GitHub Actions secret `CLOUDFLARE_API_URL` (the deployed Worker URL) and `CLOUDFLARE_FEED_PUBLISH_TOKEN` (same value as the Worker secret).
6. The BTTS workflow posts the sanitized feed to the private Worker endpoint. The app reads it only after login.

## Access model

- The administrator signs in with `ADMIN_EMAIL` and `ADMIN_PASSWORD` secrets.
- In the app, the administrator creates a one-time invitation. The API returns an invite code; share it privately with the matching e-mail address. There is no email-sending service configured, so the app must not claim an email was sent.
- A friend registers using that e-mail, the invite code and a password of at least 10 characters.
- The administrator can revoke a member by e-mail. Revocation blocks subsequent logins; already-issued sessions expire within 7 days.
- Passwords are stored as PBKDF2-SHA256 hashes with individual random salts. Session tokens are HMAC-signed and expire after 7 days. The publish token and admin credentials must never be embedded in the APK.

## Data flow

GitHub Actions bot -> `POST /internal/publish` with bearer publish token -> D1 row -> authenticated `GET /api/feed` -> Android app.

The public GitHub repository must not contain credentials. Do not publish a public JSON feed containing private picks. Cloudflare Free has finite quotas; this setup is intended for a small audience and does not guarantee unlimited usage or zero downtime.

## Current limitations

- No push notifications (Firebase not configured).
- Invitation delivery is manual: copy the generated code and send it privately.
- This folder provides the API and D1 schema. The Android client still needs its Supabase client replaced with the Cloudflare login/feed API before the app is ready to use.

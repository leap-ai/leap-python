# Security Policy

## Reporting a vulnerability

Do not open a public GitHub issue for a security vulnerability.

Use GitHub's **Report a vulnerability** button under the **Security** tab of this repository, or email `support@mail.tryleap.ai`.

## Key and request safety

- **No cross-origin key leakage:** Every authenticated request sets `follow_redirects=False` and refuses 3xx redirects so `x-api-key` is never forwarded to another host.
- **No credentials on storage hops:** Direct `PUT` uploads (`uploads.upload_media`) and `generations.download_output` never send `x-api-key` or `Authorization`.
- **HTTPS base URLs:** `base_url` refuses plaintext `http://` for non-loopback hosts and rejects embedded URL credentials.
- **Safe idempotency & retries:** `POST /v1/generations` and `POST /v1/batches` attach a UUID `idempotency-key` automatically; non-idempotent `POST`, `PATCH`, and `DELETE` calls are never retried.
- **Constant-time Standard Webhooks verification:** `verify_webhook_signature` signs exact raw bytes (BOM-safe), checks `hmac.compare_digest`, supports rotated secrets, and validates timestamp tolerance strictly.

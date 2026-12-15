# Runbook: rotating backend secrets

**Audience:** the operator deploying or maintaining the Velo backend.
**Related:** `docs/deployment/environment.md` (variables and rules).

## Background: compromised material
Two items were committed to this repository's history. They must be treated as **public**:

- **The development RSA key pair.** It was the default `JWT_PRIVATE_KEY` and `JWT_PUBLIC_KEY` in `backend/app/config.py` before Stage 1.
- **The ride-token secret `dev_ride_secret_change_before_deploy`.**

Stage 1 removes both from the source. The history is not rewritten, so the key text remains in old commits, and the Gitleaks full-history report flags it.

**Rules:**
- Never configure either item in any environment.
- Every environment that ever ran with them, including any shared dev or staging server, must rotate. See the procedures below.
- The startup validator refuses the known ride secret in staging and production.
- The old JWT key is rejected by construction. Every token must carry the configured `kid`, and must verify against the configured public key.

Record each rotation (date, environment, new `JWT_KEY_ID`, operator) in `docs/release/stage1-checklist.md`. Do not record anything as rotated until it actually has been.

---

## 1. JWT signing key (access tokens)
**Effect:** every access token in circulation becomes invalid at once, and clients get 401. The runbook also revokes refresh tokens, so every user logs in again. Plan the rotation for a maintenance window.

1. **Generate a new key pair** on a trusted machine. Never use the old one.
   ```bash
   openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out jwt_private.pem
   openssl rsa -in jwt_private.pem -pubout -out jwt_public.pem
   ```
2. **Install the keys** on the host as `/etc/velo/jwt_private.pem` and `/etc/velo/jwt_public.pem`, owned by root, mode `0400`, and mounted read-only into the backend container.
3. **Set the configuration:**
   - `JWT_PRIVATE_KEY_FILE=/etc/velo/jwt_private.pem`
   - `JWT_PUBLIC_KEY_FILE=/etc/velo/jwt_public.pem`
   - a **new** `JWT_KEY_ID`, for example `2026-12-k2`. Never reuse a previous id.
   - Remove any inline `JWT_PRIVATE_KEY` or `JWT_PUBLIC_KEY`.
4. **Revoke all refresh tokens** in the same window, so no session survives the rotation:
   ```sql
   UPDATE refresh_tokens SET revoked = true WHERE revoked = false;
   ```
5. **Restart the backend.** Startup fails closed if the keys are missing, malformed, mismatched or shorter than 2048 bits, or if `JWT_KEY_ID` is empty.
6. **Verify:**
   - The startup log shows the new `jwt_key_id`.
   - A token issued before the rotation now returns 401 `AUTH_INVALID_TOKEN`.
   - A fresh login succeeds.
7. **Destroy every copy of the old private key** outside the secret store, including laptops, CI variables and old `.env` files.

There is no dual-key acceptance window. Only the one configured key is accepted.

## 2. Ride-token secret
**Effect:** legacy ride JWTs (`ride_token` values without the `rt2_` prefix) signed with the old secret are rejected. Current opaque `rt2_` tokens are unaffected, because they are looked up by digest. In Stage 1, `/rides/confirm` is disabled anyway (`HARDWARE_ENABLED=false`).

1. Generate a new secret: `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
2. Install it as `/etc/velo/ride_token_secret` (mode `0400`), and provide it to the backend as `RIDE_TOKEN_SECRET`.
3. Restart. Startup fails in staging and production if the secret is shorter than 32 bytes or is a known development value.
4. Verify that a ride token signed with the old secret returns 401 `RIDE_TOKEN_INVALID`. The test `backend/tests/core/test_ride_token_secret.py` covers this.

## 3. Database and Redis credentials
1. Create the new password in PostgreSQL (`ALTER ROLE velo PASSWORD '…'`), or in Redis (`requirepass` or ACL).
2. Update `DATABASE_URL` or `REDIS_URL` in the secret store. URL-encode special characters.
3. Restart the backend and confirm it is healthy.
4. Remove the old password.

Staging and production refuse `postgres:postgres` and a Redis URL without credentials.

## 4. Firebase service account
1. In the Google Cloud console, create a new key for the service account.
2. Install it at `FIREBASE_SERVICE_ACCOUNT_PATH` (mode `0400`) and restart.
3. Verify that login works, then delete the old key in the console.

## 5. Razorpay secrets
Not applicable to Stage 1: `PAYMENTS_PROVIDER=razorpay` is refused. When real payments are enabled in a later stage, rotate the secrets in the Razorpay dashboard and update `RAZORPAY_KEY_SECRET` and `RAZORPAY_WEBHOOK_SECRET` together.

## Local development
- **No action is needed for a fresh checkout.** Leave the JWT keys and `RIDE_TOKEN_SECRET` unset, and development gets ephemeral values.
- **If your local `backend/.env` contains a JWT key pair,** make sure it is not the historically committed one. If in doubt, delete those lines.
- **Tests** generate their own key pair and ride secret per session, in `backend/tests/conftest.py`, and never use the keys or ride secret from your `.env`.

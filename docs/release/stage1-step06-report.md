# Stage 1, step 6 report: refresh-token rotation (S-H10, backend)

**Plan step:** refresh `consume()`, the grace-window trade-off, and the refresh part of migration `_0003`.
**Gate:** refresh PostgreSQL tests. **Met.**

## Results

| Check | Result |
|---|---|
| SQLite suite | **402 passed**, 25 skipped (the PostgreSQL tests) |
| PostgreSQL suite (`-m postgres`) | **25 passed**, including the new concurrent-refresh test |
| Ruff | No new findings in step-6 files. The remaining hits in touched files were already present: the `schemas.py` import order, the `User` F821 in `models/refresh_token.py`, and `tests/auth/test_router.py`. |
| Migration head | **`20261212_0003`**. It currently holds only the refresh part; step 7 adds the invariants to the same file. |

## What was done, and how

### Atomic consume ([auth/repository.py](../../backend/app/auth/repository.py))
`RefreshTokenRepository.consume(token_hash, device_id, now)` is one statement:

```sql
UPDATE refresh_tokens SET revoked = true, rotated_at = :now
WHERE token_hash = :h AND revoked = false AND expires_at > :now
  AND (device_id IS NULL OR device_id = :device)
RETURNING *
```

It can succeed only once per token, so a token never rotates twice. **Before:** a separate find, revoke and create allowed a double rotation. `find_by_hash` now bypasses the identity map.

### Classification ([auth/service.py](../../backend/app/auth/service.py))
When consume succeeds, the user is checked and the new token is created **in the same family and transaction**. The device ID is carried forward, or bound now if the old token was unbound.

If the user is deactivated, the request fails and `get_db()` rolls back, so the token is not consumed.

When consume matches no row:

| Case | Result |
|---|---|
| Not found | `AUTH_REFRESH_INVALID` |
| Bound token, `X-Device-Id` missing | `AUTH_REFRESH_INVALID`; the family is **not** revoked. **Before:** the device check was skipped when the header was missing (the binding bypass). |
| Bound token, different device | Family revoked, `REFRESH_DEVICE_MISMATCH` audited, **explicit commit**, `AUTH_REFRESH_REUSE` |
| Unrevoked but expired | `AUTH_REFRESH_EXPIRED` |
| Rotated ≤ `REFRESH_REUSE_GRACE_SECONDS` ago, same device | `AUTH_REFRESH_REUSE`, family kept, no tokens issued |
| Any other revoked token (outside the window, or revoked by logout) | Family revoked, `REFRESH_TOKEN_REUSE` audited, **explicit commit**, `AUTH_REFRESH_REUSE` |

### Model and migration
- `RefreshToken.rotated_at` (nullable). This is set only by a successful rotation, never by logout or family revocation.
- An index on `family_id`.
- New [20261212_0003_domain_invariants.py](../../backend/alembic/versions/20261212_0003_domain_invariants.py) adds the column and `ix_refresh_tokens_family_id`, with a downgrade.

### Router ([auth/router.py](../../backend/app/auth/router.py))
- All `except AppException` wrappers are removed (login, refresh, me, update-me).
- This is safe now because family revocation commits explicitly. The step-5 deviation is resolved.
- The unused `HTTPException` import is removed.

### Documentation
- **[ADR-004](../decisions/ADR-004-stage1-simulation-and-funds.md) §7:** the consume statement, the classification table, and the grace trade-off. The window only skips family revocation; it never allows a second rotation or issues tokens. Its cost is that a same-device-ID replay within 10 s triggers no revocation. `0` disables it.
- **[docs/api/common.md](../api/common.md):** the rotation rules for clients.

### Tests
**New [test_refresh_rotation.py](../../backend/tests/auth/test_refresh_rotation.py) (11 tests):**
- one successor per rotation, with `rotated_at` set;
- replay within the grace window → 401, no token issued, the winner's token still works;
- replay after the window → 401, the family (including the winner's token) is revoked and audited;
- replay from another device inside the window still revokes;
- a bound token without the header → `AUTH_REFRESH_INVALID`, the session still usable;
- wrong device → the revocation **persists** despite the rollback;
- expired → `AUTH_REFRESH_EXPIRED`;
- an unbound token still rotates;
- replaying a logged-out token revokes the family;
- a deactivated user's token is not consumed;
- grace `0` disables the window.

**New PostgreSQL [test_refresh_pg.py](../../backend/tests/pg/test_refresh_pg.py):**
- 5 concurrent refreshes give **exactly 1 success and 4 `AUTH_REFRESH_REUSE`**;
- **2 tokens in total** (the login token plus one successor), so the tokens issued per parent is ≤ 1;
- the family survives, because the losers were inside the window, and the winner's token rotates again.

**Updated:**
- `tests/auth/test_router.py`: the two "reuse revokes the entire family" tests now set the grace to 0, so they keep testing the out-of-window rule.
- `tests/pg/test_migrations_stage1.py`: the fresh-upgrade test now expects head `20261212_0003`.

## Deviations
1. **Unbound tokens get the grace window too.** "Same device" counts when both the stored and the presented device IDs are absent. Without this, a legacy client without `X-Device-Id` would log itself out on concurrent refreshes. The Flutter app always sends the header, so bound tokens are the normal case. The cost is the same as the documented grace trade-off.
2. **Logout-revoked tokens.** Replaying a token revoked by logout (`rotated_at` NULL) revokes the family, as replays did before. The plan's table folds this into "Otherwise".
3. **New audit actions:** `REFRESH_TOKEN_REUSE` and `REFRESH_DEVICE_MISMATCH`.
4. **The Flutter single-flight interceptor** (the client part of S-H10) is in plan step 8, as sequenced.

## Not verified
- Client behaviour under concurrent 401s (step 8 adds the Flutter test).

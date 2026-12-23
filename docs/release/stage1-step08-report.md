# Stage 1, step 8 report: Flutter logging and single-flight refresh (S-H12; S-H10 client)

**Plan step:** remove every `print`; add a logger; set `avoid_print`; make the refresh interceptor single-flight.
**Gate:** `flutter test`. **Met.**

## Results

| Check | Baseline | Now |
|---|---|---|
| `flutter analyze` | 10 issues: 8 × `avoid_print`, `prefer_initializing_formals`, `unused_import` | **2 issues**, both already in the baseline: `prefer_initializing_formals` in `test/ride_tracking_screen_test.dart`, and an unused import in `test/widget_test.dart` |
| `flutter test` | 52 passed | **61 passed** (9 new) |
| `print` calls in `lib/` | 8 (one printed the access token) | **0**, enforced as an analyzer **error** and by a test |

The backend is unchanged in this step.

## What was done, and how

### Credential leak removed (S-H12)
- **[auth_providers.dart](../../scooter/lib/features/auth/presentation/providers/auth_providers.dart):** `checkSession()` used to print `TOKEN = $token`, the raw access token, plus four other debug lines. It now uses `AppLogger` and never mentions the token value. The function body is also re-indented.
- **[main.dart](../../scooter/lib/main.dart):** the two Firebase start-up `print`s now go through `AppLogger.debug`.

### [lib/core/logging/app_logger.dart](../../scooter/lib/core/logging/app_logger.dart) (new)
- Logs only in debug builds (`kDebugMode`). Release builds log nothing.
- Every message, and any attached error, is redacted first. It replaces:
  - `Bearer …` values;
  - JWT-shaped strings (`eyJ….….…`);
  - ride QR tokens (`rt2_…`);
  - any `*token*` key/value pair (JSON or `key=value`).
- Output uses `debugPrint`, which the lint allows.

### Lint ([analysis_options.yaml](../../scooter/analysis_options.yaml))
- `avoid_print: true` is set explicitly.
- `analyzer: errors: avoid_print: error` is **stricter than the plan**: a stray `print` now fails `flutter analyze` instead of showing as info.

### Single-flight refresh ([token_interceptor.dart](../../scooter/lib/core/network/token_interceptor.dart))
- **Before:** an `_isRefreshing` bool **dropped** concurrent 401s. Requests that failed while a refresh was running were never retried, and when the refresh succeeded they still surfaced as errors.
- **Now** a `Completer<bool>? _refreshInFlight` is shared:
  - Every 401 that isn't from the refresh call itself awaits the **same** refresh future.
  - On success, each request is retried **once**, guarded by `extra['retried']`, so a retry that gets 401 again is not retried.
  - On failure, `clearSession()` and `onSessionExpired()` run **once** for that refresh.
- **The refresh call goes out without `Authorization`**; the interceptor removes it for the refresh path. `X-Device-Id` is still sent, as the backend's device binding requires.
- **Extra:** a request sent with an older token after another refresh already finished is retried with the current token, without starting another refresh. That avoids a needless second rotation, which the backend's rotate-at-most-once rule would refuse anyway.

### Tests
- **[test/security/no_sensitive_logging_test.dart](../../scooter/test/security/no_sensitive_logging_test.dart):**
  - a static scan finds no `print(` in `lib/`;
  - no `debugPrint`/`AppLogger` call interpolates a `token`, `password` or `secret` variable;
  - `AppLogger.redact` handles bearer tokens and JWTs, token key/value pairs, and `rt2_` QR tokens, and leaves ordinary text unchanged.
- **[test/network/token_interceptor_test.dart](../../scooter/test/network/token_interceptor_test.dart):** uses a fake `HttpClientAdapter` (the refresh answers after 50 ms so the 401s overlap) and an in-memory storage.
  - **Three concurrent 401s → one refresh call, then one retry each**, all 200, and the new token is stored.
  - The refresh request carries no `Authorization` header.
  - **A failed refresh → one refresh call, one session expiry, one `clearSession`**, and all three requests fail.
  - A request already marked `retried` is not refreshed or retried again.

## Deviations
1. **`avoid_print` is raised to an analyzer error** (stricter than the plan).
2. **The interceptor reuses an already-refreshed token** (the "Extra" above). The plan doesn't mention it; it keeps an older request from triggering a second rotation.
3. **The no-sensitive-logging test is a source scan.** It can't prove a token never reaches a log through an indirect variable name; the logger's redaction is the runtime safeguard.

## Not verified
- On a device: no emulator or physical-device run was made. The tests run under `flutter test` only.

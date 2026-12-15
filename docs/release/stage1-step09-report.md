# Stage 1, step 9 report: Flutter wallet and simulator (S-H05/S-H06 client)

**Plan step:**
- split wallet balances;
- a simulated top-up notifier and screen;
- paise models;
- simulate-unlock UI;
- demo badges.

**Gate:** `flutter analyze` and `flutter test`. **Met.**

## Results

| Check | Step 8 | Now |
|---|---|---|
| `flutter analyze` | 2 issues, both in the baseline | **2 issues**, the same baseline ones (`prefer_initializing_formals` and an unused import in tests) |
| `flutter test` | 61 passed | **78 passed** (17 new) |

App code no longer references `/wallet/topup`, `topUp()` or `razorpay_flutter`.

## What was done, and how

### Exact money ([lib/core/utils/money.dart](../../scooter/lib/core/utils/money.dart))
- **`formatPaise(int)`** formats integer paise exactly, using integer division and Indian digit grouping, for example `₹1,23,456.78`.
- **`parseRupeesToPaise(String)`** parses user input with a regex into integer paise, **without ever going through a double**. More than 2 decimals, signs, separators or anything else returns null; nothing is rounded.
- **`paiseFromLegacyRupees(num)`** is used only as a fallback when the server omits the `*_paise` fields.

### Models
- **`Wallet`:**
  - `realBalancePaise` and `simulatedBalancePaise`;
  - `balancePaise` is the aggregate, for display only;
  - the legacy `balance` getter stays, derived from paise;
  - on an older server without fund fields, the legacy balance becomes demo credit.
- **`WalletTransaction`:**
  - `amountPaise`, `balanceAfterPaise` (the aggregate) and `fundBalanceAfterPaise`;
  - `fundType` (REAL or SIMULATED), with `isDemo`;
  - new sources: `simulatedTopup`, `legacyOpeningBalance` and `legacyTopup`;
  - falls back to the rupee fields when paise fields are missing.
- **`Ride`:** `farePaise` (with a fallback), `acceptedFarePaise`, `activationSource`, and `isSimulated`.
- **`RideToken`:** `unlockMode`, defaulting to HARDWARE if missing, and `isSimulated`.
- **`FareQuote`:** `farePaise`, `fundingFundType`, `walletBalancePaise` (fund-specific), and `paidFromDemoCredit`.
- **New `SimulatedOrder`.**
- **`RazorpayOrder`** now uses `amountPaise`.

### Data layer
- **`WalletRemoteDataSource`, `WalletRepository` and the implementation:**
  - `topUp` is **removed**;
  - `createRazorpayOrder(int amountPaise)` is kept but unused;
  - new: `createSimulatedOrder`, `confirmSimulatedOrder` (returns `SimulatedConfirmation{order, wallet}`), and `getSimulatedOrder`.
- **`RideRepository.simulateUnlock(rideId)`**: `POST /rides/{id}/simulate-unlock`.
- **`ApiConstants`:** `walletTopup` is removed and `simulatedOrders` is added.

### [SimulatedTopUpNotifier](../../scooter/lib/features/wallet/presentation/providers/simulated_topup_notifier.dart)
- **States:** Idle → Creating → Confirming → **Credited**, or Failed.
- **In-flight guard:** taps while a request is running are ignored, so a double tap creates one order.
- **Retries use the same order:**
  - After a failed or interrupted confirm, the order is kept.
  - `retry()`, or submitting the same amount again, confirms **the same order ID**.
  - An order that is EXPIRED or not found is dropped, so the next attempt creates a fresh one.
- **"Credited" only from the server:** the Credited state is entered only when the server returns `status == CREDITED`. A PENDING response counts as a failure, which can be retried.
- On success it refreshes the wallet. The provider is `autoDispose`, so it resets when the screen closes.

### Screens and widgets
- **[RechargeScreen](../../scooter/lib/features/wallet/presentation/screens/recharge_screen.dart):**
  - Razorpay is removed.
  - A **persistent "DEMO CREDIT — simulated, not real money" banner**.
  - Quick amounts are in paise; custom text goes through `parseRupeesToPaise`.
  - A "Retry confirming the same order" action.
  - The success view says "Demo credit added … not real money".
- **[BalanceCard](../../scooter/lib/core/widgets/balance_card.dart):** "Real balance" and "Demo credit (simulated)" as separate lines, with the total as a secondary line.
- **Wallet screen:** uses the split card; the button reads "Add Demo Credit".
- **[TransactionTile](../../scooter/lib/core/widgets/transaction_tile.dart):** `formatPaise`, a **Demo** badge on SIMULATED rows, and titles and icons for the new sources.
- **New [demo_badge.dart](../../scooter/lib/core/widgets/demo_badge.dart):** `DemoBadge` and `DemoCreditBanner`.
- **[QrUnlockScreen](../../scooter/lib/features/ride/presentation/screens/qr_unlock_screen.dart):**
  - When `unlock_mode=SIMULATED`, there is **no QR**. Instead, a "Demo ride" badge, a note that no scooter is physically unlocked, and a **"Start demo ride (simulated)"** button. The button calls `simulateUnlock` (guarded against double taps) and then goes to the active ride.
  - The HARDWARE path is unchanged.
  - The pre-ride fare line adds "· paid from demo credit". A fund-specific "may not cover this fare" warning comes from the server's `sufficient_balance`.
- **[RideTrackingScreen](../../scooter/lib/features/ride/presentation/screens/ride_tracking_screen.dart):**
  - a "Demo ride" badge in the app bar for SIMULATED rides;
  - the balance warning names the fund ("demo credit" or "wallet balance").

### Tests (17 new)
- **[money_paise_test.dart](../../scooter/test/money_paise_test.dart):** exact formatting, parsing, and rejection without rounding.
- **[stage1_models_test.dart](../../scooter/test/stage1_models_test.dart):**
  - split funds, and the legacy fallback;
  - paise, fund type and the new sources on transactions, and the legacy fallback;
  - ride `isSimulated` and `farePaise`;
  - token `unlockMode`, and its default;
  - quote fund fields.
- **[simulated_topup_notifier_test.dart](../../scooter/test/simulated_topup_notifier_test.dart):**
  - a double submit gives 1 create;
  - a failed confirm is retried with the **same order ID**;
  - resubmitting the same amount reuses the order;
  - a PENDING server response is **not** credited;
  - an expired order is dropped, and the next attempt creates a new one.
- **[demo_labels_test.dart](../../scooter/test/demo_labels_test.dart):**
  - the balance card's separate real and demo lines, with exact amounts;
  - the Demo badge appears on demo rows only;
  - the recharge screen always shows the banner and has no Razorpay.
- **Test fakes** now implement `simulateUnlock` and the simulated-order methods.

## Deviations
1. **The `razorpay_flutter` package stays in `pubspec.yaml`,** unused by app code. Removing a dependency is left to Stage 3, where Razorpay is either rebuilt or dropped. The plan only required no Razorpay in the recharge flow.
2. **No widget test drives the QR screen's simulated path end to end.** That screen depends on router, dock and quote providers. The path is covered by the model test (`unlock_mode`), the repository method, and the backend tests of `simulate-unlock`. It needs a manual check on a device; see the step 11 smoke list.
3. **A changed amount abandons the earlier pending order.** If the user submits a different amount after a failure, a new order is created. The old PENDING order expires on the server and counts toward the daily cap until then.
4. **The demo-credit button label** changed from "Add Money" to "Add Demo Credit", which makes it explicit.

## Not verified
- No device or emulator run. Manual smoke steps are in the step 11 checklist.

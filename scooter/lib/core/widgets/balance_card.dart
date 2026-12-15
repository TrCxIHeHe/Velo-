import 'package:flutter/material.dart';
import 'package:scooter/core/utils/money.dart';

/// Card — Balance (Figma `3:15` / "08 · Wallet"), Stage 1 split funds.
///
/// Real money and demo credit are separate lines that never mix; the total
/// is shown only as a secondary line.
class BalanceCard extends StatelessWidget {
  const BalanceCard({
    super.key,
    required this.realBalancePaise,
    required this.simulatedBalancePaise,
    required this.currency,
  });

  final int realBalancePaise;
  final int simulatedBalancePaise;
  final String currency;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final onPrimary = scheme.onPrimary;
    TextStyle label(double size) =>
        TextStyle(fontSize: size, fontWeight: FontWeight.w500, color: onPrimary);

    Widget line(String title, int paise, Key key) => Row(
          mainAxisAlignment: MainAxisAlignment.spaceBetween,
          children: [
            Text(title, style: label(14)),
            Text(
              formatPaise(paise, currency),
              key: key,
              style: TextStyle(fontSize: 22, fontWeight: FontWeight.w700, color: onPrimary),
            ),
          ],
        );

    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 24),
      decoration: BoxDecoration(color: scheme.primary, borderRadius: BorderRadius.circular(20)),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          line('Real balance', realBalancePaise, const Key('real-balance')),
          const SizedBox(height: 12),
          line('Demo credit (simulated)', simulatedBalancePaise, const Key('demo-balance')),
          const SizedBox(height: 14),
          Text(
            'Total ${formatPaise(realBalancePaise + simulatedBalancePaise, currency)} · '
            'demo credit is not real money',
            key: const Key('total-balance'),
            style: TextStyle(fontSize: 12, color: onPrimary.withValues(alpha: 0.85)),
          ),
        ],
      ),
    );
  }
}

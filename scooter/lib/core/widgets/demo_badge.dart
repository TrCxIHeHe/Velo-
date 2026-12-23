import 'package:flutter/material.dart';

/// Small "Demo" pill for simulated money and simulated rides.
class DemoBadge extends StatelessWidget {
  const DemoBadge({super.key, this.label = 'Demo'});

  final String label;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
      decoration: BoxDecoration(
        color: scheme.tertiaryContainer,
        borderRadius: BorderRadius.circular(999),
      ),
      child: Text(
        label,
        style: TextStyle(
          fontSize: 11,
          fontWeight: FontWeight.w600,
          color: scheme.onTertiaryContainer,
        ),
      ),
    );
  }
}

/// Persistent banner stating that the money on screen is not real.
class DemoCreditBanner extends StatelessWidget {
  const DemoCreditBanner({super.key});

  static const String text = 'DEMO CREDIT — simulated, not real money';

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Container(
      key: const Key('demo-credit-banner'),
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
      decoration: BoxDecoration(
        color: scheme.tertiaryContainer,
        borderRadius: BorderRadius.circular(12),
      ),
      child: Row(
        children: [
          Icon(Icons.science_outlined, color: scheme.onTertiaryContainer),
          const SizedBox(width: 12),
          Expanded(
            child: Text(
              text,
              style: TextStyle(fontWeight: FontWeight.w700, color: scheme.onTertiaryContainer),
            ),
          ),
        ],
      ),
    );
  }
}

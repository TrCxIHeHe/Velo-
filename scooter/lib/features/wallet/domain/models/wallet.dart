import 'package:scooter/core/utils/money.dart';

/// A wallet holds two isolated funds (integer paise):
/// [realBalancePaise] (real money; 0 in Stage 1) and [simulatedBalancePaise]
/// (demo credit, never real money). The aggregate is display-only.
class Wallet {
  const Wallet({
    required this.id,
    required this.userId,
    required this.realBalancePaise,
    required this.simulatedBalancePaise,
    required this.currency,
    required this.updatedAt,
  });

  final String id;
  final String userId;
  final int realBalancePaise;
  final int simulatedBalancePaise;
  final String currency;
  final DateTime updatedAt;

  int get balancePaise => realBalancePaise + simulatedBalancePaise;

  /// Legacy rupee view of the aggregate (display only).
  double get balance => balancePaise / 100;

  factory Wallet.fromJson(Map<String, dynamic> json) {
    final legacyAggregate = paiseFromLegacyRupees(json['balance'] as num? ?? 0);
    return Wallet(
      id: json['id'] as String,
      userId: json['user_id'] as String,
      realBalancePaise: (json['real_balance_paise'] as num?)?.toInt() ?? 0,
      // An older server without fund fields: everything was demo credit.
      simulatedBalancePaise:
          (json['simulated_balance_paise'] as num?)?.toInt() ??
          (json['balance_paise'] as num?)?.toInt() ??
          legacyAggregate,
      currency: json['currency'] as String,
      updatedAt: DateTime.parse(json['updated_at'] as String),
    );
  }
}

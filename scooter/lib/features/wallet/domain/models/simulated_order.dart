/// A simulated top-up order: DEMO CREDIT, never real money.
class SimulatedOrder {
  const SimulatedOrder({
    required this.orderId,
    required this.amountPaise,
    required this.currency,
    required this.status,
    required this.expiresAt,
    this.creditedAt,
  });

  final String orderId;
  final int amountPaise;
  final String currency;

  /// PENDING | CREDITED | EXPIRED | CANCELLED (server-owned).
  final String status;
  final DateTime expiresAt;
  final DateTime? creditedAt;

  bool get isCredited => status == 'CREDITED';
  bool get isPending => status == 'PENDING';

  factory SimulatedOrder.fromJson(Map<String, dynamic> json) => SimulatedOrder(
        orderId: json['order_id'] as String,
        amountPaise: (json['amount_paise'] as num).toInt(),
        currency: json['currency'] as String,
        status: json['status'] as String,
        expiresAt: DateTime.parse(json['expires_at'] as String),
        creditedAt: json['credited_at'] == null
            ? null
            : DateTime.parse(json['credited_at'] as String),
      );
}

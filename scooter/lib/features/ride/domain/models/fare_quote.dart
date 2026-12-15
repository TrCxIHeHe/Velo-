/// Server-calculated fare for the selected directed dock pair.
/// Before a ride exists, this is the quote the user accepts for QR issuance.
class FareQuote {
  const FareQuote({
    this.rideId,
    required this.originDockId,
    required this.destinationDockId,
    required this.fareAmount,
    required this.currency,
    required this.pricingStrategy,
    this.walletBalance,
    this.sufficientBalance,
    this.farePaise,
    this.fundingFundType,
    this.walletBalancePaise,
  });

  final String? rideId;
  final String originDockId;
  final String destinationDockId;
  final double fareAmount;
  final String currency;
  final String pricingStrategy;
  /// Legacy: the wallet aggregate in rupees (display only).
  final double? walletBalance;

  /// Computed by the server against [walletBalancePaise] only (the fund this
  /// trip would be paid from), never against the aggregate.
  final bool? sufficientBalance;
  final int? farePaise;

  /// SIMULATED (demo docks) or REAL.
  final String? fundingFundType;
  final int? walletBalancePaise;

  bool get paidFromDemoCredit => fundingFundType == 'SIMULATED';

  factory FareQuote.fromJson(Map<String, dynamic> json) => FareQuote(
    rideId: json['ride_id'] as String?,
    originDockId: json['origin_dock_id'] as String,
    destinationDockId: json['destination_dock_id'] as String,
    fareAmount: (json['fare_amount'] as num).toDouble(),
    currency: json['currency'] as String,
    pricingStrategy: json['pricing_strategy'] as String,
    walletBalance: (json['wallet_balance'] as num?)?.toDouble(),
    sufficientBalance: json['sufficient_balance'] as bool?,
    farePaise: (json['fare_paise'] as num?)?.toInt(),
    fundingFundType: json['funding_fund_type'] as String?,
    walletBalancePaise: (json['wallet_balance_paise'] as num?)?.toInt(),
  );
}

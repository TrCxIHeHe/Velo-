import 'package:scooter/core/utils/money.dart';
import 'package:scooter/core/utils/server_time.dart';

class Ride {
  const Ride({
    required this.id,
    required this.userId,
    required this.startDockId,
    required this.status,
    required this.fareCurrency,
    required this.createdAt,
    this.vehicleId,
    this.endDockId,
    this.plannedEndDockId,
    this.startedAt,
    this.endedAt,
    this.durationSeconds,
    this.fareAmount,
    this.farePaise,
    this.acceptedFarePaise,
    this.activationSource,
    this.pricingStrategy,
  });

  final String id;
  final String userId;
  final String? vehicleId;
  final String startDockId;
  final String? endDockId;
  final String? plannedEndDockId;
  final String status;

  /// All timestamps are UTC instants (see [parseServerTimestamp]).
  final DateTime? startedAt;
  final DateTime? endedAt;
  final int? durationSeconds;

  /// Final fare as persisted by the server — never computed on the client.
  final double? fareAmount;

  /// Authoritative fare in integer paise (falls back to [fareAmount] on an
  /// older server).
  final int? farePaise;
  final int? acceptedFarePaise;

  /// HARDWARE | SIMULATED | LEGACY; null until activated.
  final String? activationSource;
  final String fareCurrency;
  final String? pricingStrategy;
  final DateTime createdAt;

  bool get isActive => status == 'ACTIVE';

  /// A demo ride: activated by the simulator, no physical unlock happened,
  /// paid from demo credit.
  bool get isSimulated => activationSource == 'SIMULATED';

  factory Ride.fromJson(Map<String, dynamic> json) => Ride(
    id: json['id'] as String,
    userId: json['user_id'] as String,
    vehicleId: json['vehicle_id'] as String?,
    startDockId: json['start_dock_id'] as String,
    endDockId: json['end_dock_id'] as String?,
    plannedEndDockId: json['planned_end_dock_id'] as String?,
    status: json['status'] as String,
    startedAt: parseServerTimestampOrNull(json['started_at']),
    endedAt: parseServerTimestampOrNull(json['ended_at']),
    durationSeconds: (json['duration_seconds'] as num?)?.toInt(),
    fareAmount: (json['fare_amount'] as num?)?.toDouble(),
    farePaise: (json['fare_paise'] as num?)?.toInt() ??
        (json['fare_amount'] == null ? null : paiseFromLegacyRupees(json['fare_amount'] as num)),
    acceptedFarePaise: (json['accepted_fare_paise'] as num?)?.toInt(),
    activationSource: json['activation_source'] as String?,
    fareCurrency: json['fare_currency'] as String,
    pricingStrategy: json['pricing_strategy'] as String?,
    createdAt: parseServerTimestamp(json['created_at'] as String),
  );
}

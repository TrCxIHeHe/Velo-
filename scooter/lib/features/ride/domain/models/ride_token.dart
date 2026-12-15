class RideToken {
  const RideToken({
    required this.rideToken,
    required this.rideId,
    required this.expiresInSeconds,
    this.unlockMode = 'HARDWARE',
  });

  final String rideToken;
  final String rideId;
  final int expiresInSeconds;

  /// SIMULATED: demo dock — the owner starts the ride with
  /// POST /rides/{id}/simulate-unlock (no QR, no physical unlock).
  /// HARDWARE: the dock scans the QR.
  final String unlockMode;

  bool get isSimulated => unlockMode == 'SIMULATED';

  factory RideToken.fromJson(Map<String, dynamic> json) => RideToken(
        rideToken: json['ride_token'] as String,
        rideId: json['ride_id'] as String,
        expiresInSeconds: json['expires_in_seconds'] as int,
        unlockMode: json['unlock_mode'] as String? ?? 'HARDWARE',
      );
}

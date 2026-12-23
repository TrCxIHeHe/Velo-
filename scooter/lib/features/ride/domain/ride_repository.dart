import 'package:scooter/features/ride/domain/models/fare_quote.dart';
import 'package:scooter/features/ride/domain/models/ride.dart';
import 'package:scooter/features/ride/domain/models/ride_token.dart';

abstract interface class RideRepository {
  Future<Ride> getRide(String id);
  Future<Ride?> getActiveRide();
  Future<RideToken> requestToken(String dockId, {String? destinationDockId});
  Future<Ride> cancelRide(String rideId);
  Future<Ride> simulateUnlock(String rideId);
  Future<Ride> endRide(String rideId, String dockId);
  Future<FareQuote> getFareQuote(String rideId, String destinationDockId);
  Future<FareQuote> acceptFareQuote(String rideId, String destinationDockId);
  Future<FareQuote> getPreRideFareQuote(
    String originDockId,
    String destinationDockId,
  );
}

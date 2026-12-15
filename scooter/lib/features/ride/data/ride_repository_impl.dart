import 'package:scooter/features/ride/data/ride_remote_datasource.dart';
import 'package:scooter/features/ride/domain/models/fare_quote.dart';
import 'package:scooter/features/ride/domain/models/ride.dart';
import 'package:scooter/features/ride/domain/models/ride_token.dart';
import 'package:scooter/features/ride/domain/ride_repository.dart';

class RideRepositoryImpl implements RideRepository {
  const RideRepositoryImpl(this._remote);

  final RideRemoteDataSource _remote;

  @override
  Future<Ride> getRide(String id) => _remote.getRide(id);

  @override
  Future<Ride?> getActiveRide() => _remote.getActiveRide();

  @override
  Future<RideToken> requestToken(String dockId, {String? destinationDockId}) =>
      _remote.requestToken(dockId, destinationDockId: destinationDockId);

  @override
  Future<Ride> cancelRide(String rideId) => _remote.cancelRide(rideId);

  @override
  Future<Ride> simulateUnlock(String rideId) => _remote.simulateUnlock(rideId);

  @override
  Future<Ride> endRide(String rideId, String dockId) =>
      _remote.endRide(rideId, dockId);

  @override
  Future<FareQuote> getFareQuote(String rideId, String destinationDockId) =>
      _remote.getFareQuote(rideId, destinationDockId);

  @override
  Future<FareQuote> acceptFareQuote(String rideId, String destinationDockId) =>
      _remote.acceptFareQuote(rideId, destinationDockId);

  @override
  Future<FareQuote> getPreRideFareQuote(
    String originDockId,
    String destinationDockId,
  ) => _remote.getPreRideFareQuote(originDockId, destinationDockId);
}

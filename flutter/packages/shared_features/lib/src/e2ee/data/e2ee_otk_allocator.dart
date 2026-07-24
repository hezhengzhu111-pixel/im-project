/// A freshly generated one-time pre-key batch whose identifiers have been
/// remapped into the current device's monotonically increasing ID space.
class E2eeAllocatedOtkBatch {
  const E2eeAllocatedOtkBatch({
    required this.privatePairs,
    required this.publicKeys,
    required this.publishedIds,
  });

  final List<Map<String, dynamic>> privatePairs;
  final List<Map<String, dynamic>> publicKeys;
  final List<int> publishedIds;
}

/// Assigns stable, non-repeating IDs to fresh X3DH one-time pre-keys.
///
/// The Rust bridge generates standalone batches starting at ID 1. Reusing
/// those IDs when replenishing an existing device makes an inbound handshake
/// ambiguous because the local vault can contain different private keys with
/// the same ID. This allocator remaps a fresh batch above every ID previously
/// published by the device while preserving the private/public key pairing.
class E2eeOtkAllocator {
  const E2eeOtkAllocator._();

  static const int maxPreKeyId = 0x7fffffff;

  static E2eeAllocatedOtkBatch allocate({
    required List<Map<String, dynamic>> freshPrivatePairs,
    required List<Map<String, dynamic>> freshPublicKeys,
    required Iterable<int> existingPrivateIds,
    required Iterable<int> publishedIds,
  }) {
    if (freshPrivatePairs.length != freshPublicKeys.length) {
      throw const FormatException(
        'E2EE OTK private/public batch length mismatch',
      );
    }

    final publicByGeneratedId = <int, Map<String, dynamic>>{};
    for (final publicKey in freshPublicKeys) {
      final generatedId = _readId(publicKey);
      if (publicByGeneratedId.containsKey(generatedId)) {
        throw const FormatException('E2EE OTK public IDs must be unique');
      }
      publicByGeneratedId[generatedId] = publicKey;
    }

    final allocatedPrivate = <Map<String, dynamic>>[];
    final allocatedPublic = <Map<String, dynamic>>[];
    final knownIds = <int>{...existingPrivateIds, ...publishedIds};
    var nextId = knownIds.isEmpty
        ? 1
        : knownIds.reduce((left, right) => left > right ? left : right) + 1;

    for (final privatePair in freshPrivatePairs) {
      final generatedId = _readId(privatePair);
      final publicKey = publicByGeneratedId.remove(generatedId);
      if (publicKey == null) {
        throw const FormatException(
          'E2EE OTK private/public IDs do not match',
        );
      }
      if (nextId <= 0 || nextId > maxPreKeyId) {
        throw StateError('E2EE OTK ID space exhausted');
      }

      allocatedPrivate.add({...privatePair, 'id': nextId});
      allocatedPublic.add({...publicKey, 'id': nextId});
      knownIds.add(nextId);
      nextId += 1;
    }

    if (publicByGeneratedId.isNotEmpty) {
      throw const FormatException(
        'E2EE OTK private/public IDs do not match',
      );
    }

    final allPublishedIds = knownIds.toList()..sort();
    return E2eeAllocatedOtkBatch(
      privatePairs: allocatedPrivate,
      publicKeys: allocatedPublic,
      publishedIds: allPublishedIds,
    );
  }

  static int _readId(Map<String, dynamic> entry) {
    final id = entry['id'];
    if (id is! int || id <= 0 || id > maxPreKeyId) {
      throw const FormatException('E2EE OTK ID is invalid');
    }
    return id;
  }
}

import 'dart:convert';

import 'package:crypto/crypto.dart';
import 'package:im_core/core.dart';
import 'package:im_shared_features/e2ee.dart';

/// Desktop implementation of [E2eeSessionStore] using secure storage.
///
/// Stores E2EE ratchet session states as v3 envelope JSON strings.
/// Uses OS-level secure storage (Keychain on macOS, libsecret on
/// Linux, Windows Credential Manager on Windows) instead of
/// SharedPreferences, ensuring session states are never written
/// to plaintext files.
class DesktopSessionStore implements E2eeSessionStore {
  DesktopSessionStore({
    required String accountId,
    required SecureStoragePort storage,
  })  : _storage = storage,
        _namespace = sha256.convert(utf8.encode(accountId)).toString() {
    if (accountId.trim().isEmpty) {
      throw ArgumentError.value(accountId, 'accountId', 'must not be empty');
    }
  }

  final SecureStoragePort _storage;
  final String _namespace;

  static const _sessionStateEnvelopeVersion = 3;
  static const _sessionStateAlgorithm = 'rust-x25519-x3dh-dr-v1';
  static const _kPrefix = 'e2ee_session_';
  static const _indexKey = 'e2ee_session_index';

  @override
  Future<void> init() async {
    // FlutterSecureStorage requires no explicit initialisation.
  }

  // -------------------------------------------------------------------------
  // Save session (v3 envelope)
  // -------------------------------------------------------------------------

  @override
  Future<void> saveSession({
    required String sessionId,
    required String stateBase64,
    required String localDeviceId,
    required String remoteUserId,
    required String remoteDeviceId,
    String direction = 'outbound',
  }) async {
    if (sessionId.isEmpty) {
      throw Exception('E2EE session requires sessionId');
    }
    if (localDeviceId.isEmpty) {
      throw Exception('E2EE session requires localDeviceId');
    }
    if (remoteDeviceId.isEmpty) {
      throw Exception('E2EE session requires remoteDeviceId');
    }

    final resolvedRemoteUserId =
        remoteUserId.isNotEmpty ? remoteUserId : remoteDeviceId;
    if (resolvedRemoteUserId.isEmpty) {
      throw Exception('E2EE session requires remoteUserId');
    }

    final timestamp = DateTime.now().millisecondsSinceEpoch;
    final remoteUserIdHash = _fingerprint(resolvedRemoteUserId);

    final envelope = {
      'version': _sessionStateEnvelopeVersion,
      'algorithm': _sessionStateAlgorithm,
      'userId': localDeviceId,
      'localDeviceId': localDeviceId,
      'sessionId': sessionId,
      'remoteUserIdHash': remoteUserIdHash,
      'remoteDeviceId': remoteDeviceId,
      'createdAt': timestamp,
      'updatedAt': timestamp,
      'state': stateBase64,
      'direction': direction,
    };

    final storageKey = _sessionStorageKey(
      sessionId,
      localDeviceId,
      remoteDeviceId,
    );
    await _storage.write(storageKey, jsonEncode(envelope));
    final index = await _readIndex();
    index.removeWhere((entry) => entry['key'] == storageKey);
    index.add({
      'key': storageKey,
      'sessionId': sessionId,
      'localDeviceId': localDeviceId,
      'remoteDeviceId': remoteDeviceId,
    });
    await _writeIndex(index);
  }

  // -------------------------------------------------------------------------
  // Get session (with v3 envelope validation)
  // -------------------------------------------------------------------------

  @override
  Future<String?> getSession({
    required String sessionId,
    required String localDeviceId,
    required String remoteUserId,
    required String remoteDeviceId,
  }) async {
    final raw = await _storage.read(
      _sessionStorageKey(sessionId, localDeviceId, remoteDeviceId),
    );
    if (raw == null) return null;

    try {
      final stored = jsonDecode(raw) as Map<String, dynamic>;

      // Validate v3 envelope
      if (stored['version'] != _sessionStateEnvelopeVersion) {
        return null;
      }
      if (stored['algorithm'] != _sessionStateAlgorithm) {
        return null;
      }

      // Validate context
      final storedUserId = stored['userId'] as String? ?? '';
      final storedLocalDeviceId = stored['localDeviceId'] as String? ?? '';
      final storedSessionId = stored['sessionId'] as String? ?? '';
      final storedRemoteDeviceId = stored['remoteDeviceId'] as String? ?? '';
      final storedRemoteUserIdHash =
          stored['remoteUserIdHash'] as String? ?? '';

      final resolvedRemoteUserId =
          remoteUserId.isNotEmpty ? remoteUserId : remoteDeviceId;

      if (storedUserId != localDeviceId) return null;
      if (storedLocalDeviceId != localDeviceId) {
        return null;
      }
      if (storedSessionId != sessionId) return null;
      if (storedRemoteDeviceId != remoteDeviceId) {
        return null;
      }

      final expectedHash = _fingerprint(resolvedRemoteUserId);
      if (storedRemoteUserIdHash != expectedHash) {
        return null;
      }

      return stored['state'] as String?;
    } catch (_) {
      return null;
    }
  }

  // -------------------------------------------------------------------------
  // Find session by local device (fallback)
  // -------------------------------------------------------------------------

  @override
  Future<SessionLookupResult?> findSessionByLocalDevice({
    required String sessionId,
    required String localDeviceId,
  }) async {
    final entries = await _readIndex();
    for (final entry in entries) {
      if (entry['sessionId'] != sessionId ||
          entry['localDeviceId'] != localDeviceId) {
        continue;
      }
      final storageKey = entry['key'];
      if (storageKey == null) continue;
      final raw = await _storage.read(storageKey);
      if (raw == null) continue;
      try {
        final stored = jsonDecode(raw) as Map<String, dynamic>;
        if (stored['version'] != _sessionStateEnvelopeVersion ||
            stored['userId'] != localDeviceId ||
            stored['localDeviceId'] != localDeviceId ||
            stored['sessionId'] != sessionId) {
          continue;
        }
        final stateBase64 = stored['state'] as String?;
        final remoteDeviceId = stored['remoteDeviceId'] as String? ?? '';
        if (stateBase64 == null || stateBase64.isEmpty) continue;
        return SessionLookupResult(
          stateBase64: stateBase64,
          remoteDeviceId: remoteDeviceId,
        );
      } catch (_) {
        continue;
      }
    }
    return null;
  }

  // -------------------------------------------------------------------------
  // Delete / Clear
  // -------------------------------------------------------------------------

  @override
  Future<void> deleteSession(String sessionId) async {
    final index = await _readIndex();
    final toDelete = index
        .where((entry) => entry['sessionId'] == sessionId)
        .toList();
    for (final entry in toDelete) {
      final storageKey = entry['key'];
      if (storageKey != null) await _storage.delete(storageKey);
    }
    index.removeWhere((entry) => entry['sessionId'] == sessionId);
    await _writeIndex(index);
  }

  @override
  Future<void> clearAll() async {
    final index = await _readIndex();
    for (final entry in index) {
      final storageKey = entry['key'];
      if (storageKey != null) await _storage.delete(storageKey);
    }
    await _storage.delete(_scopedKey(_indexKey));
  }

  @override
  void dispose() {
    // FlutterSecureStorage does not require
    // explicit disposal.
  }

  // -------------------------------------------------------------------------
  // Helpers
  // -------------------------------------------------------------------------

  static String _fingerprint(String input) {
    final bytes = utf8.encode(input);
    final digest = sha256.convert(bytes);
    return digest.toString().substring(0, 16);
  }

  String _sessionStorageKey(
    String sessionId,
    String localDeviceId,
    String remoteDeviceId,
  ) {
    final fingerprint = sha256
        .convert(utf8.encode('$sessionId\u0000$localDeviceId\u0000$remoteDeviceId'))
        .toString();
    return _scopedKey('$_kPrefix$fingerprint');
  }

  String _scopedKey(String key) => 'e2ee:account:$_namespace:$key';

  Future<List<Map<String, String>>> _readIndex() async {
    final raw = await _storage.read(_scopedKey(_indexKey));
    if (raw == null || raw.isEmpty) return [];
    try {
      final decoded = jsonDecode(raw) as List<dynamic>;
      return decoded
          .whereType<Map<Object?, Object?>>()
          .map((entry) => entry.map(
                (key, value) => MapEntry(key.toString(), value.toString()),
              ))
          .toList();
    } catch (_) {
      return [];
    }
  }

  Future<void> _writeIndex(List<Map<String, String>> index) async {
    await _storage.write(_scopedKey(_indexKey), jsonEncode(index));
  }
}

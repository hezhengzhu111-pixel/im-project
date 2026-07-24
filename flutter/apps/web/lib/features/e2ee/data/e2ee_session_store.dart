import 'dart:convert';

import 'package:crypto/crypto.dart';
import 'package:im_core/core.dart';
import 'package:im_shared_features/e2ee.dart' as shared;

typedef SessionLookupResult = shared.SessionLookupResult;

/// Account-scoped encrypted Web storage for ratchet session state.
///
/// Values and the per-account index are written through
/// [SecureStoragePort], which uses Web Crypto in production HTTPS contexts.
/// The unowned legacy global IndexedDB database is not auto-migrated.
class E2eeSessionStore implements shared.E2eeSessionStore {
  E2eeSessionStore({
    required String accountId,
    required SecureStoragePort storage,
  })  : _storage = storage,
        _namespace = _accountNamespace(accountId);

  final SecureStoragePort _storage;
  final String _namespace;

  static const _sessionStateEnvelopeVersion = 3;
  static const _sessionStateAlgorithm = 'rust-x25519-x3dh-dr-v1';

  String get _indexKey => '$_namespace:session_index';

  @override
  Future<void> init() async {
    await _readIndex();
  }

  @override
  Future<void> saveSession({
    required String sessionId,
    required String stateBase64,
    required String localDeviceId,
    required String remoteUserId,
    required String remoteDeviceId,
    String direction = 'outbound',
  }) async {
    if (sessionId.isEmpty ||
        stateBase64.isEmpty ||
        localDeviceId.isEmpty ||
        remoteUserId.isEmpty ||
        remoteDeviceId.isEmpty) {
      throw const FormatException('E2EE session context is incomplete');
    }
    final timestamp = DateTime.now().millisecondsSinceEpoch;
    final storageKey = _sessionKey(
      sessionId,
      localDeviceId,
      remoteDeviceId,
    );
    final envelope = <String, dynamic>{
      'version': _sessionStateEnvelopeVersion,
      'algorithm': _sessionStateAlgorithm,
      'localDeviceId': localDeviceId,
      'sessionId': sessionId,
      'remoteUserIdHash': _fingerprint(remoteUserId),
      'remoteDeviceId': remoteDeviceId,
      'createdAt': timestamp,
      'updatedAt': timestamp,
      'state': stateBase64,
      'direction': direction,
    };
    await _storage.write(storageKey, jsonEncode(envelope));
    final index = await _readIndex();
    if (index.add(storageKey)) {
      await _writeIndex(index);
    }
  }

  @override
  Future<String?> getSession({
    required String sessionId,
    required String localDeviceId,
    required String remoteUserId,
    required String remoteDeviceId,
  }) async {
    final raw = await _storage.read(
      _sessionKey(sessionId, localDeviceId, remoteDeviceId),
    );
    if (raw == null) return null;
    final envelope = _decodeEnvelope(raw);
    if (!_matches(
      envelope,
      sessionId: sessionId,
      localDeviceId: localDeviceId,
      remoteUserId: remoteUserId,
      remoteDeviceId: remoteDeviceId,
    )) {
      return null;
    }
    final state = envelope['state'];
    return state is String && state.isNotEmpty ? state : null;
  }

  @override
  Future<SessionLookupResult?> findSessionByLocalDevice({
    required String sessionId,
    required String localDeviceId,
  }) async {
    final index = await _readIndex();
    for (final storageKey in index) {
      final raw = await _storage.read(storageKey);
      if (raw == null) continue;
      final envelope = _decodeEnvelope(raw);
      if (envelope['version'] != _sessionStateEnvelopeVersion ||
          envelope['algorithm'] != _sessionStateAlgorithm ||
          envelope['sessionId'] != sessionId ||
          envelope['localDeviceId'] != localDeviceId) {
        continue;
      }
      final state = envelope['state'];
      final remoteDeviceId = envelope['remoteDeviceId'];
      if (state is String &&
          state.isNotEmpty &&
          remoteDeviceId is String &&
          remoteDeviceId.isNotEmpty) {
        return SessionLookupResult(
          stateBase64: state,
          remoteDeviceId: remoteDeviceId,
        );
      }
    }
    return null;
  }

  @override
  Future<void> deleteSession(String sessionId) async {
    final index = await _readIndex();
    final remaining = <String>{};
    for (final storageKey in index) {
      final raw = await _storage.read(storageKey);
      if (raw == null) continue;
      final envelope = _decodeEnvelope(raw);
      if (envelope['sessionId'] == sessionId) {
        await _storage.delete(storageKey);
      } else {
        remaining.add(storageKey);
      }
    }
    await _writeIndex(remaining);
  }

  @override
  Future<void> clearAll() async {
    final index = await _readIndex();
    for (final storageKey in index) {
      await _storage.delete(storageKey);
    }
    await _storage.delete(_indexKey);
  }

  @override
  void dispose() {}

  Future<Set<String>> _readIndex() async {
    final raw = await _storage.read(_indexKey);
    if (raw == null || raw.isEmpty) return <String>{};
    try {
      final decoded = jsonDecode(raw);
      if (decoded is! List) {
        throw const FormatException('Invalid E2EE session index');
      }
      final keys = decoded.whereType<String>().toSet();
      if (keys.length != decoded.length ||
          keys.any((key) => !key.startsWith('$_namespace:session:'))) {
        throw const FormatException('Invalid E2EE session index');
      }
      return keys;
    } on FormatException {
      rethrow;
    } catch (_) {
      throw const FormatException('Invalid E2EE session index');
    }
  }

  Future<void> _writeIndex(Set<String> index) {
    final ordered = index.toList()..sort();
    return _storage.write(_indexKey, jsonEncode(ordered));
  }

  Map<String, dynamic> _decodeEnvelope(String raw) {
    try {
      final decoded = jsonDecode(raw);
      if (decoded is! Map) {
        throw const FormatException('Invalid E2EE session envelope');
      }
      return decoded.map((key, value) => MapEntry('$key', value));
    } on FormatException {
      rethrow;
    } catch (_) {
      throw const FormatException('Invalid E2EE session envelope');
    }
  }

  static bool _matches(
    Map<String, dynamic> envelope, {
    required String sessionId,
    required String localDeviceId,
    required String remoteUserId,
    required String remoteDeviceId,
  }) {
    return envelope['version'] == _sessionStateEnvelopeVersion &&
        envelope['algorithm'] == _sessionStateAlgorithm &&
        envelope['sessionId'] == sessionId &&
        envelope['localDeviceId'] == localDeviceId &&
        envelope['remoteDeviceId'] == remoteDeviceId &&
        envelope['remoteUserIdHash'] == _fingerprint(remoteUserId);
  }

  String _sessionKey(
    String sessionId,
    String localDeviceId,
    String remoteDeviceId,
  ) {
    final digest = sha256.convert(
      utf8.encode('$sessionId\u0000$localDeviceId\u0000$remoteDeviceId'),
    );
    return '$_namespace:session:$digest';
  }

  static String _fingerprint(String value) {
    return sha256.convert(utf8.encode(value)).toString();
  }

  static String _accountNamespace(String accountId) {
    final normalized = accountId.trim();
    if (normalized.isEmpty) {
      throw ArgumentError.value(accountId, 'accountId', 'must not be empty');
    }
    return 'im:e2ee:web:${sha256.convert(utf8.encode(normalized))}';
  }
}
